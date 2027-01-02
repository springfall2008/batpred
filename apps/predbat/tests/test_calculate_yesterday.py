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
Unit tests for Output.calculate_yesterday().

Covered scenarios
-----------------
1. Early-exit when savings_last_updated is in the current plan slot; a run once a slot
   has ended (test 1b) or the day has rolled over (tests 4 and 4b) is not skipped.
2. Basic run with no car: function runs, key dashboard entities are published
   and all state attributes are correctly restored afterwards.
3. Car-slot subtraction: when car_charging_slots has a slot covering some
   steps, the load at those steps is zeroed out in yesterday_load_step before
   it is handed to the Prediction.  Steps outside the slot are unaffected.
4. State is fully restored after the car-slot variant as well.
"""

import copy
from datetime import datetime, timedelta

import pytz
from zoneinfo import ZoneInfo

import const
from const import PREDICT_STEP, EXPORT_MODE_FREEZE, CHARGE_STATE_PRECEDENCE, EXPORT_STATE_PRECEDENCE
from utils import export_mode_of, dp2
from output import yesterday_slot_is_exporting, split_status_warning, more_active_slot_status
from tests.test_infra import reset_rates, reset_inverter
from tests.test_octopus_dispatch_hold import _dispatch

UTC = pytz.UTC

# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------

FLAT_LOAD_KWH = 0.1  # kWh per 5-min step returned by the step_data_history mock
FLAT_PV_KWH = 0.05  # kWh per 5-min step


def _make_constant_history(value, now_utc, days=2):
    """Return a minimal history list (one point 2 days ago) so that
    minute_data will fill the entire 2-day window with *value*."""
    two_days_ago = now_utc - timedelta(days=days)
    return [[{"state": str(value), "last_updated": two_days_ago.strftime("%Y-%m-%dT%H:%M:%S+00:00"), "attributes": {"p/kWh": "0.0"}}]]


def _make_mock_step_data(pv_today_ref):
    """Return a callable that replaces step_data_history.

    * Returns zeros when *item* is None (pv-zero variant).
    * Returns FLAT_PV_KWH when *item* is the same object as pv_today_ref.
    * Returns FLAT_LOAD_KWH for any other non-None item (load).
    """

    def _mock(item, minutes_now, forward, step=5, scale_today=1.0, scale_fixed=1.0, **kwargs):
        if item is None:
            return {minute: 0.0 for minute in range(0, 24 * 60, 5)}
        elif item is pv_today_ref:
            return {minute: FLAT_PV_KWH for minute in range(0, 24 * 60, 5)}
        else:
            return {minute: FLAT_LOAD_KWH for minute in range(0, 24 * 60, 5)}

    return _mock


def _make_mock_run_prediction(captured):
    """Return a callable that replaces run_prediction.

    Saves a deep-copy of self.prediction.load_minutes_step into *captured*
    (a list) so the test can inspect the values that were passed in.
    Returns a fixed 11-tuple representing a modest baseline cost (500p).
    """

    FIXED_METRIC = 500  # pence
    FIXED_IMPORT_BATTERY = 1.0
    FIXED_IMPORT_HOUSE = 5.0
    FIXED_EXPORT = 0.5
    FIXED_SOC_MIN = 3.0
    FIXED_FINAL_SOC = 5.0
    FIXED_SOC_MIN_MIN = 120
    FIXED_CYCLE = 2.0
    FIXED_METRIC_KEEP = 0
    FIXED_IBOOST = 0.0
    FIXED_CARBON = 0

    def _run_prediction_mock(self_pb, charge_limit, charge_window, export_window, export_limits, pv10, end_record, save=None, step=5):
        # Capture the load_minutes_step at this call
        if hasattr(self_pb, "prediction") and self_pb.prediction is not None:
            captured.append(copy.deepcopy(self_pb.prediction.load_minutes_step))
        # Also copy the SoC-related attributes so compute_metric works
        self_pb.predict_soc = {}
        self_pb.predict_soc_best = {}
        self_pb.predict_metric_best = {}
        return (
            FIXED_METRIC,
            FIXED_IMPORT_BATTERY,
            FIXED_IMPORT_HOUSE,
            FIXED_EXPORT,
            FIXED_SOC_MIN,
            FIXED_FINAL_SOC,
            FIXED_SOC_MIN_MIN,
            FIXED_CYCLE,
            FIXED_METRIC_KEEP,
            FIXED_IBOOST,
            FIXED_CARBON,
        )

    return _run_prediction_mock


# ---------------------------------------------------------------------------
# Fixture helpers
# ---------------------------------------------------------------------------


def _setup_base(my_predbat, minutes_now=360):
    """Set up the minimum predbat state needed for calculate_yesterday.

    Uses a fixed reference time of 2024-10-04T06:00:00 UTC so that
    minute 0 = midnight and minutes_now=360 = 06:00.
    """
    reset_inverter(my_predbat)
    reset_rates(my_predbat, 20, 5)  # 20p import, 5p export (flat all day)

    now_utc = datetime(2024, 10, 4, 6, 0, 0, tzinfo=UTC)
    midnight_utc = datetime(2024, 10, 4, 0, 0, 0, tzinfo=UTC)

    my_predbat.now_utc = now_utc
    my_predbat.midnight_utc = midnight_utc
    my_predbat.minutes_now = minutes_now

    # Replicate rate_import_no_io so history_to_future_rates can be called
    my_predbat.rate_import_no_io = my_predbat.rate_import.copy()

    # Savings config
    my_predbat.calculate_savings_max_charge_slots = 0  # skip charge-window search
    my_predbat.savings_last_updated = None

    # Battery state
    my_predbat.soc_kw = 5.0
    my_predbat.soc_max = 10.0
    my_predbat.reserve = 0.5

    # Misc state that calculate_yesterday saves/restores
    my_predbat.cost_today_sofar = 0.0
    my_predbat.import_today_now = 0.0
    my_predbat.export_today_now = 0.0
    my_predbat.pv_today_now = 0.0
    my_predbat.carbon_today_sofar = 0
    my_predbat.carbon_enable = False
    my_predbat.car_charging_hold = False
    my_predbat.iboost_energy_subtract = False
    my_predbat.load_minutes_now = 0.0
    my_predbat.plan_debug = False
    my_predbat.rate_import_replicated = {}
    my_predbat.rate_export_replicated = {}
    my_predbat.predict_soc_best = {}
    my_predbat.predict_metric_best = {}
    my_predbat.predict_soc = {}
    my_predbat.savings_total_soc = 0.0
    my_predbat.num_cars = 0

    # step_data_history needs load_minutes / pv_today objects; we mock the
    # method so the actual values don't matter – just give unique refs.
    my_predbat.load_minutes = {}
    my_predbat.pv_today = {}

    return now_utc


def _make_history_mock(my_predbat, now_utc, cost_value=100.0, soc_value=5.0):
    """Return a function that replaces get_history_wrapper."""

    cost_hist = _make_constant_history(cost_value, now_utc)
    soc_hist = _make_constant_history(soc_value, now_utc)

    prefix = my_predbat.prefix

    def _get_history_wrapper(entity_id, days=30, required=True, tracked=True):
        if entity_id == prefix + ".cost_today":
            return cost_hist
        elif entity_id == prefix + ".soc_kw_h0":
            return soc_hist
        elif entity_id in (prefix + ".status", prefix + ".cost_today_car"):
            return None  # optional – returning None is handled gracefully
        return None

    return _get_history_wrapper


def _make_recording_step_data(pv_today_ref, my_predbat, forecast_minutes_snapshots):
    """Like _make_mock_step_data, but also records self.forecast_minutes at
    the moment of each call, so a test can verify it was already widened
    before yesterday_load_step/yesterday_pv_step are built (issue #4418:
    step_data_history() only fills offsets up to forecast_minutes, so a
    late minutes_now needs forecast_minutes widened *before* these calls,
    not just later when the "yesterday" plan_html is rendered)."""

    def _mock(item, minutes_now, forward, step=5, scale_today=1.0, scale_fixed=1.0, **kwargs):
        forecast_minutes_snapshots.append(my_predbat.forecast_minutes)
        if item is None:
            return {minute: 0.0 for minute in range(0, 24 * 60, step)}
        elif item is pv_today_ref:
            return {minute: FLAT_PV_KWH for minute in range(0, 24 * 60, step)}
        else:
            return {minute: FLAT_LOAD_KWH for minute in range(0, 24 * 60, step)}

    return _mock


def _apply_mocks(my_predbat, now_utc, cost_value=100.0, soc_value=5.0):
    """Apply all mocks and return the captured-load list."""
    captured_load_steps = []

    my_predbat.step_data_history = _make_mock_step_data(my_predbat.pv_today)
    my_predbat.get_history_wrapper = _make_history_mock(my_predbat, now_utc, cost_value, soc_value)
    my_predbat.plan_write_debug = lambda *a, **kw: ("", {})
    my_predbat.publish_html_plan = lambda *a, **kw: ("", {})

    original_run_pred = my_predbat.run_prediction
    mock_run_pred = _make_mock_run_prediction(captured_load_steps)
    my_predbat.run_prediction = lambda *a, **kw: mock_run_pred(my_predbat, *a, **kw)

    return captured_load_steps, original_run_pred


def _restore_methods(my_predbat, original_run_pred, original_step_data=None, original_get_history=None):
    """Undo monkey-patches applied by _apply_mocks."""
    my_predbat.run_prediction = original_run_pred
    # Remove the remaining lambdas so subsequent tests start clean
    if hasattr(my_predbat.__class__, "step_data_history"):
        # Restore the bound method by deleting the instance override
        try:
            del my_predbat.step_data_history
        except AttributeError:
            pass
    if hasattr(my_predbat.__class__, "get_history_wrapper"):
        try:
            del my_predbat.get_history_wrapper
        except AttributeError:
            pass
    if hasattr(my_predbat.__class__, "plan_write_debug"):
        try:
            del my_predbat.plan_write_debug
        except AttributeError:
            pass
    if hasattr(my_predbat.__class__, "publish_html_plan"):
        try:
            del my_predbat.publish_html_plan
        except AttributeError:
            pass


# ---------------------------------------------------------------------------
# Test functions
# ---------------------------------------------------------------------------


def _test_early_exit(my_predbat, failed):
    """Test 1: Early-exit when savings_last_updated is in the current plan slot."""
    print("calculate_yesterday: Test 1 – early-exit when timestamp is in the current slot")
    now_utc = _setup_base(my_predbat)

    # 06:25 now, updated at 06:10 - both count towards the 06:05-06:35 history slot (one run past the boundary)
    my_predbat.now_utc = now_utc + timedelta(minutes=25)
    my_predbat.savings_last_updated = now_utc + timedelta(minutes=10)

    # Make sure dashboard_item is NOT called by asserting that the savings
    # entity is absent before the call (it might or might not exist from a
    # previous test run; we just confirm the function returns without running).
    original_ts = my_predbat.savings_last_updated

    my_predbat.calculate_yesterday()

    # savings_last_updated must not have been updated (early return happened)
    if my_predbat.savings_last_updated != original_ts:
        print("ERROR: savings_last_updated was changed despite fresh timestamp")
        failed = True

    # Reset for next test, including the clock moved above on the shared fixture
    my_predbat.now_utc = now_utc
    my_predbat.savings_last_updated = None
    return failed


def _test_rebuild_after_slot_ends(my_predbat, failed):
    """Test 1b: A run once the slot of the last update has ended is not skipped, however recent the update.

    The plan history shows each slot from what actually happened, so rebuilding as soon as a slot ends keeps the
    last finished slot on show; the hourly rebuild this replaced left up to an hour of slots in no view.
    """
    print("calculate_yesterday: Test 1b – rebuilt once the last update's slot has ended")
    now_utc = _setup_base(my_predbat)

    # Updated at 05:50, ten minutes ago but towards the 05:35-06:05 history slot; the 06:00 run is still in it
    # (it waits a run so its own cost_today write is recorded), so move on to the 06:05 run
    my_predbat.savings_last_updated = now_utc - timedelta(minutes=10)
    # Mocked first, so a broken early exit fails here rather than running for real on the shared fixture
    captured_load, original_run_pred = _apply_mocks(my_predbat, now_utc + timedelta(minutes=5))
    my_predbat.calculate_yesterday()
    if my_predbat.savings_last_updated != now_utc - timedelta(minutes=10):
        print("ERROR: the run at the slot boundary should wait a run before rebuilding")
        failed = True
    now_utc = now_utc + timedelta(minutes=5)
    my_predbat.now_utc = now_utc
    my_predbat.minutes_now = 365

    my_predbat.calculate_yesterday()

    if my_predbat.savings_last_updated != now_utc:
        print("ERROR: calculate_yesterday did not rebuild once the slot had ended: savings_last_updated {}".format(my_predbat.savings_last_updated))
        failed = True

    _restore_methods(my_predbat, original_run_pred)
    my_predbat.now_utc = now_utc - timedelta(minutes=5)
    my_predbat.minutes_now = 360
    my_predbat.savings_last_updated = None
    return failed


def _test_history_slot(my_predbat, failed):
    """Test 1c: history_slot() follows plan_interval_minutes, one run late, and the published refresh interval matches."""
    print("calculate_yesterday: Test 1c – history slots follow plan_interval_minutes")
    _setup_base(my_predbat)
    saved = (my_predbat.plan_interval_minutes, my_predbat.calculate_plan_every)
    try:
        my_predbat.plan_interval_minutes = 15
        my_predbat.calculate_plan_every = 10
        base = datetime(2024, 10, 4, 6, 0, 0, tzinfo=UTC)
        # 06:05-06:19 is one 15-minute history slot, 06:20 starts the next; 00:00 still counts towards yesterday
        if my_predbat.history_slot(base + timedelta(minutes=5)) != my_predbat.history_slot(base + timedelta(minutes=19)):
            print("ERROR: 06:05 and 06:19 should be the same 15-minute history slot")
            failed = True
        if my_predbat.history_slot(base + timedelta(minutes=19)) == my_predbat.history_slot(base + timedelta(minutes=20)):
            print("ERROR: 06:20 should start a new 15-minute history slot")
            failed = True
        if my_predbat.history_slot(datetime(2024, 10, 5, 0, 0, 0, tzinfo=UTC)) != my_predbat.history_slot(datetime(2024, 10, 4, 23, 50, 0, tzinfo=UTC)):
            print("ERROR: the midnight run should still count towards the last slot of the day before")
            failed = True
        # When the clocks go back, 01:00-01:59 happens twice: the first and second 01:35 are an hour apart and
        # must be separate slots, or with an hourly re-plan the second is skipped and the history goes two hours
        # without a rebuild. Both ways a local time can be built: pytz (as update_time does) and zoneinfo (fold).
        london = pytz.timezone("Europe/London")
        first = datetime(2024, 10, 27, 0, 35, 0, tzinfo=UTC).astimezone(london)
        second = datetime(2024, 10, 27, 1, 35, 0, tzinfo=UTC).astimezone(london)
        if first.strftime("%H:%M") != "01:35" or second.strftime("%H:%M") != "01:35":
            print("ERROR: test setup - expected both instants to read 01:35 local, got {} and {}".format(first, second))
            failed = True
        if my_predbat.history_slot(first) == my_predbat.history_slot(second):
            print("ERROR: the first and second 01:35 on the autumn clock change should be different history slots (pytz)")
            failed = True
        london_zi = ZoneInfo("Europe/London")
        if my_predbat.history_slot(first.astimezone(london_zi)) == my_predbat.history_slot(second.astimezone(london_zi)):
            print("ERROR: the first and second 01:35 on the autumn clock change should be different history slots (zoneinfo)")
            failed = True
        # The run that crosses back to 01:00 GMT waits one run as normal: 01:02 GMT counts towards the slot before it
        # (00:30 UTC onwards, the BST 01:30 slot), not a slot of its own
        if my_predbat.history_slot(datetime(2024, 10, 27, 1, 2, 0, tzinfo=UTC).astimezone(london)) != my_predbat.history_slot(datetime(2024, 10, 27, 0, 57, 0, tzinfo=UTC).astimezone(london)):
            print("ERROR: 01:02 GMT should still count towards the slot that ended at the clock change")
            failed = True
        # A 15-minute slot, the 5-minute run it waits and a 10-minute re-plan interval
        if my_predbat.history_refresh_minutes() != 30:
            print("ERROR: history_refresh_minutes {} should be a slot, a run and a re-plan interval".format(my_predbat.history_refresh_minutes()))
            failed = True
    finally:
        my_predbat.plan_interval_minutes, my_predbat.calculate_plan_every = saved
    return failed


def _test_basic_no_car(my_predbat, failed):
    """Test 2: Basic run (no car) – entities published, state restored."""
    print("calculate_yesterday: Test 2 – basic run, no car")
    now_utc = _setup_base(my_predbat)

    # Snapshot state that must be restored
    rate_import_before = my_predbat.rate_import.copy()
    rate_export_before = my_predbat.rate_export.copy()
    soc_kw_before = my_predbat.soc_kw
    soc_max_before = my_predbat.soc_max
    minutes_now_before = my_predbat.minutes_now
    midnight_utc_before = my_predbat.midnight_utc
    forecast_minutes_before = my_predbat.forecast_minutes
    num_cars_before = my_predbat.num_cars

    captured_load, original_run_pred = _apply_mocks(my_predbat, now_utc, cost_value=100.0, soc_value=5.0)
    # An export series left by a simulation run, which the History replay must not show as the recorded day's export
    export_series_before = {minute: minute / 30.0 for minute in range(0, 48 * 60, 5)}
    my_predbat.predict_export_best = export_series_before
    export_series_at_replay = []
    my_predbat.publish_html_plan = lambda *a, **kw: (export_series_at_replay.append(dict(my_predbat.predict_export_best)), ("", {}))[1]

    my_predbat.calculate_yesterday()

    # --- State restoration checks ---
    if my_predbat.predict_export_best is not export_series_before:
        print("ERROR: predict_export_best was not restored")
        failed = True
    if export_series_at_replay != [{}]:
        print("ERROR: the History replay should render with no export series, got {} renders, series sizes {}".format(len(export_series_at_replay), [len(series) for series in export_series_at_replay]))
        failed = True
    if my_predbat.rate_import != rate_import_before:
        print("ERROR: rate_import was not restored")
        failed = True
    if my_predbat.rate_export != rate_export_before:
        print("ERROR: rate_export was not restored")
        failed = True
    if my_predbat.soc_kw != soc_kw_before:
        print("ERROR: soc_kw was not restored (expected {}, got {})".format(soc_kw_before, my_predbat.soc_kw))
        failed = True
    if my_predbat.soc_max != soc_max_before:
        print("ERROR: soc_max was not restored (expected {}, got {})".format(soc_max_before, my_predbat.soc_max))
        failed = True
    if my_predbat.minutes_now != minutes_now_before:
        print("ERROR: minutes_now was not restored (expected {}, got {})".format(minutes_now_before, my_predbat.minutes_now))
        failed = True
    if my_predbat.midnight_utc != midnight_utc_before:
        print("ERROR: midnight_utc was not restored")
        failed = True
    if my_predbat.forecast_minutes != forecast_minutes_before:
        print("ERROR: forecast_minutes was not restored")
        failed = True
    if my_predbat.num_cars != num_cars_before:
        print("ERROR: num_cars was not restored")
        failed = True

    # --- Timestamp check ---
    if not my_predbat.savings_last_updated:
        print("ERROR: savings_last_updated was not set after calculate_yesterday")
        failed = True
    else:
        age = my_predbat.now_utc - my_predbat.savings_last_updated
        if age > timedelta(seconds=5):
            print("ERROR: savings_last_updated is too old: {}".format(age))
            failed = True

    # --- Entity publication checks ---
    prefix = my_predbat.prefix
    for entity_suffix in (".cost_yesterday", ".savings_yesterday_predbat", ".savings_yesterday_pvbat"):
        entity_id = prefix + entity_suffix
        state = my_predbat.get_state_wrapper(entity_id)
        if state is None:
            print("ERROR: entity {} was not published".format(entity_id))
            failed = True

    # --- The plan history views carry how long they may go between rebuilds, for the web page's stale check ---
    for entity_suffix in (".cost_yesterday", ".savings_yesterday_predbat"):
        history_json = my_predbat.get_state_wrapper(prefix + entity_suffix, attribute="json")
        if not isinstance(history_json, dict) or history_json.get("refresh_minutes") != my_predbat.history_refresh_minutes():
            print("ERROR: {} json should carry refresh_minutes {}, got {}".format(entity_suffix, my_predbat.history_refresh_minutes(), history_json.get("refresh_minutes") if isinstance(history_json, dict) else history_json))
            failed = True

    # --- run_prediction was called (once for baseline, once for no-pvbat) ---
    if len(captured_load) < 2:
        print("ERROR: run_prediction should have been called at least twice, got {} captures".format(len(captured_load)))
        failed = True

    _restore_methods(my_predbat, original_run_pred)
    my_predbat.savings_last_updated = None
    return failed


def _test_adjusted_saving_kept_for_metrics(my_predbat, failed):
    """The Metrics card's PredBat saving (savings_today_predbat_adjusted) is the adjusted saving savings_yesterday_predbat publishes (#6513)."""
    print("calculate_yesterday: Test – adjusted saving kept for the Metrics card")
    now_utc = _setup_base(my_predbat)

    # The battery ends the day fuller (8 kWh) than the baseline prediction (5 kWh), so the adjusted saving differs from the real one
    _, original_run_pred = _apply_mocks(my_predbat, now_utc, cost_value=100.0, soc_value=8.0)

    # Sentinel so a value left by an earlier run cannot pass
    my_predbat.savings_today_predbat_adjusted = None

    my_predbat.calculate_yesterday()

    prefix = my_predbat.prefix
    published_state = my_predbat.get_state_wrapper(prefix + ".savings_yesterday_predbat")
    published_adjusted = my_predbat.get_state_wrapper(prefix + ".savings_yesterday_predbat", attribute="saving_adjusted")
    published_real = my_predbat.get_state_wrapper(prefix + ".savings_yesterday_predbat", attribute="saving_real")
    kept = my_predbat.savings_today_predbat_adjusted

    if kept is None or published_adjusted is None or dp2(kept) != published_adjusted or dp2(kept) != published_state:
        print("ERROR: savings_today_predbat_adjusted should match savings_yesterday_predbat {} (saving_adjusted {}), got {}".format(published_state, published_adjusted, kept))
        failed = True
    if published_adjusted == published_real:
        print("ERROR: fixture should make the adjusted saving ({}) differ from the real one ({})".format(published_adjusted, published_real))
        failed = True
    if my_predbat.savings_today_predbat is None or dp2(my_predbat.savings_today_predbat) != published_real:
        print("ERROR: savings_today_predbat should stay the real saving {}, got {}".format(published_real, my_predbat.savings_today_predbat))
        failed = True

    _restore_methods(my_predbat, original_run_pred)
    my_predbat.savings_last_updated = None
    return failed


def _test_forecast_minutes_widened_before_step_data(my_predbat, failed):
    """Regression test for #4418.

    step_data_history() only fills in offsets up to
    self.forecast_minutes + plan_interval_minutes. The "History" view needs
    a full "yesterday" (24h) plus "today so far" up to minutes_now, i.e.
    offsets up to 24*60 + minutes_now. If forecast_minutes is not widened
    to at least that *before* yesterday_load_step/yesterday_pv_step are
    built, any offset beyond the live plan's normal horizon silently reads
    back as zero load/PV for the rest of the day (reproduced live with
    forecast_plan_hours=30 i.e. forecast_minutes=1800, minutes_now=910 -
    Load kWh read 0 from ~06:00 onward every day in the History tab).

    Uses a late minutes_now (910, i.e. 15:10) with a forecast_minutes
    (1800) too small to cover 24*60 + minutes_now (2350) unless widened
    first, matching the real-world reproduction.
    """
    print("calculate_yesterday: Test – forecast_minutes widened before yesterday_load_step/yesterday_pv_step (#4418)")
    now_utc = _setup_base(my_predbat, minutes_now=910)
    my_predbat.forecast_minutes = 1800

    forecast_minutes_snapshots = []
    my_predbat.step_data_history = _make_recording_step_data(my_predbat.pv_today, my_predbat, forecast_minutes_snapshots)
    my_predbat.get_history_wrapper = _make_history_mock(my_predbat, now_utc)
    my_predbat.plan_write_debug = lambda *a, **kw: ("", {})
    my_predbat.publish_html_plan = lambda *a, **kw: ("", {})
    original_run_pred = my_predbat.run_prediction
    my_predbat.run_prediction = lambda *a, **kw: _make_mock_run_prediction([])(my_predbat, *a, **kw)

    my_predbat.calculate_yesterday()

    required_minutes = 24 * 60 + 910
    if not forecast_minutes_snapshots:
        print("ERROR: step_data_history was never called")
        failed = True
    elif forecast_minutes_snapshots[0] < required_minutes:
        print("ERROR: forecast_minutes was only {} at the first step_data_history call, needed >= {} " "(yesterday_load_step/yesterday_pv_step built before widening)".format(forecast_minutes_snapshots[0], required_minutes))
        failed = True
    elif any(snap < required_minutes for snap in forecast_minutes_snapshots):
        print("ERROR: forecast_minutes dropped below {} partway through the step_data_history calls: {}".format(required_minutes, forecast_minutes_snapshots))
        failed = True

    if my_predbat.forecast_minutes != 1800:
        print("ERROR: forecast_minutes was not restored to its original value (expected 1800, got {})".format(my_predbat.forecast_minutes))
        failed = True

    _restore_methods(my_predbat, original_run_pred)
    my_predbat.savings_last_updated = None
    return failed


def _test_car_slot_subtraction(my_predbat, failed):
    """Test 3: Car-slot subtraction and car_charging_soc handling.

    A single car with a 2-hour IOG slot from minute 60 to 180 (kWh=2.4,
    in_car_slot returns 1.2 kW = 0.1 kWh per 5-min step).  The
    step_data_history mock returns FLAT_LOAD_KWH (0.1 kWh) for every step.

    After the fix (kW → kWh/step conversion):
      - Inside-slot steps: max(0.1 - 1.2 * 5/60, 0) = max(0.0, 0) = 0.0
      - Outside-slot steps: unchanged at FLAT_LOAD_KWH

    Also verifies that car_charging_soc is zeroed during the simulation so
    a car that is already at its limit does not block energy, and is restored
    afterwards.
    """
    print("calculate_yesterday: Test 3 – car-slot load subtraction")
    now_utc = _setup_base(my_predbat)

    # Enable one car but do NOT configure octopus_intelligent_slot, so
    # calculate_yesterday will NOT re-run load_octopus_slots; it will use
    # whatever we put in car_charging_slots directly.
    my_predbat.num_cars = 1
    # Slot: minute 60..180, 2.4 kWh total over 2 hours → 1.2 kW = 0.1 kWh/step
    car_slot = {"start": 60, "end": 180, "kwh": 2.4, "average": 20}
    my_predbat.car_charging_slots[0] = [car_slot]
    car_charging_slots_before = copy.deepcopy(my_predbat.car_charging_slots)

    # Simulate the car being fully charged (at its limit) so that without the
    # car_charging_soc=0 fix the prediction would add 0 energy.
    my_predbat.car_charging_soc = [80.0, 0.0, 0.0, 0.0]
    my_predbat.car_charging_limit = [80.0, 100.0, 100.0, 100.0]
    car_charging_soc_before = list(my_predbat.car_charging_soc)

    # octopus_intelligent_slot not configured → entity_id_list is empty
    # so the re-load loop in calculate_yesterday is skipped
    my_predbat.args["octopus_intelligent_slot"] = None

    # car_charging_energy must be a dict (not None) so the non-octopus scan
    # in yesterday_reconstruct_car_slots doesn't crash.  No energy in sensor
    # means no extra slots will be synthesised beyond the one set above.
    my_predbat.car_charging_energy = {}

    # Also set octopus_slots for car 0 (used if re-load happened; harmless here)
    my_predbat.octopus_slots = [[]]

    captured_load, original_run_pred = _apply_mocks(my_predbat, now_utc, cost_value=100.0, soc_value=5.0)

    my_predbat.calculate_yesterday()

    # --- Verify car load subtraction via the captured load_minutes_step ---
    if len(captured_load) < 1:
        print("ERROR: run_prediction was not called – cannot inspect load step")
        failed = True
    else:
        # The first captured load_minutes_step is from the baseline run.
        load_step = captured_load[0]

        # Inside-slot steps: max(0.1 kWh - 1.2 kW * 5/60, 0) = max(0.0, 0) = 0.0
        for inside_min in (60, 90, 120, 150, 175):
            step_min = (inside_min // 5) * 5
            val = load_step.get(step_min, -1)
            if val != 0.0:
                print("ERROR: step {} (inside car slot) should be 0.0 but got {}".format(step_min, val))
                failed = True

        # Outside-slot steps should remain at FLAT_LOAD_KWH
        for outside_min in (0, 5, 55, 180, 300):
            step_min = (outside_min // 5) * 5
            val = load_step.get(step_min, -1)
            if val != FLAT_LOAD_KWH:
                print("ERROR: step {} (outside car slot) should be {} but got {}".format(step_min, FLAT_LOAD_KWH, val))
                failed = True

    # --- car_charging_soc must be restored to the pre-call value ---
    if my_predbat.car_charging_soc != car_charging_soc_before:
        print("ERROR: car_charging_soc was not restored (expected {}, got {})".format(car_charging_soc_before, my_predbat.car_charging_soc))
        failed = True

    # --- State restoration checks for car-specific attributes ---
    if my_predbat.car_charging_slots != car_charging_slots_before:
        print("ERROR: car_charging_slots was not restored after calculate_yesterday")
        failed = True

    if my_predbat.num_cars != 1:
        # num_cars should be restored too
        print("ERROR: num_cars was not restored (expected 1, got {})".format(my_predbat.num_cars))
        failed = True

    # Clean up for next test
    my_predbat.num_cars = 0
    my_predbat.car_charging_slots[0] = []
    my_predbat.car_charging_soc = [0, 0, 0, 0]
    my_predbat.car_charging_limit = [100.0, 100.0, 100.0, 100.0]
    _restore_methods(my_predbat, original_run_pred)
    my_predbat.savings_last_updated = None
    return failed


def _test_car_outside_clamp_savings(my_predbat, failed):
    """Run both real savings predictions. The charger is metered separately from the house."""
    print("calculate_yesterday: independently metered EV charging in both comparisons")

    def replay(with_meter, pv, unused_slot=False):
        """Return both savings and the simulated car charge for the no-battery comparison."""
        pb = copy.copy(my_predbat)
        pb.args = dict(my_predbat.args, octopus_intelligent_slot=None)
        pb.rate_import = {}
        pb.rate_export = {}
        pb.car_charging_slots = [[]]
        now = _setup_base(pb)
        _apply_mocks(pb, now, soc_value=0)
        del pb.run_prediction  # Use the real prediction on this copy, including the grid balance.
        pb.soc_max = pb.soc_kw = pb.reserve = 0
        pb.num_cars = 1
        pb.car_energy_reported_load = False
        # The dispatch just before yesterday used the allowance for the following morning.
        pb.args["octopus_slot_max"] = 1
        pb.args["octopus_slot_low_rate"] = True
        pb.octopus_slots = [[_dispatch(pb, -1470, -1440), _dispatch(pb, -1440, -1410)]]
        pb.car_charging_soc = [0.5]
        pb.car_charging_limit = [0.5]  # Both sessions together exceed the current charge limit
        pb.car_charging_loss = 0.9
        pb.rate_import = {m: 20 if m < -720 else 10 for m in range(-1440, 0)}
        pb.rate_import_no_io = pb.rate_import.copy()
        pb.rate_export = dict.fromkeys(pb.rate_import, 5)
        pb.rate_max_base = 30
        # Half a kWh in each of yesterday's first and last steps. Exclude the session just after midnight today.
        pb.car_charging_energy = {}
        if unused_slot:
            pb.car_charging_slots = [[{"start": 0, "end": 30, "kwh": 3.5, "octopus": True, "average": 45}]]
        if with_meter:
            total = 0
            for m in range(-1440, pb.minutes_now + 1):
                pb.car_charging_energy[pb.minutes_now - m] = total
                if not unused_slot and (m < -1435 or -5 <= m < 5):
                    total += 0.1
        pb.step_data_history = lambda item, *a, **kw: {m: pv if item is pb.pv_today and m in (0, 1435) else 0 for m in range(0, 1440, PREDICT_STEP)}
        pb.calculate_yesterday()
        return (pb.savings_today_predbat, pb.savings_today_pvbat), pb.prediction.final_car_soc[0]

    # The first step pays 30p/kWh over cap. Surplus used by the car costs the lost 5p/kWh export.
    for pv, expected in [(0, 20), (0.25, 12.5), (0.75, 5)]:
        before, _ = replay(False, pv)
        after, _ = replay(True, pv)
        delta = [dp2(a - b) for a, b in zip(after, before)]
        if delta != [expected, 20]:
            print("ERROR: outside-clamp EV cost with {} kWh PV, expected [{}, 20] pence, got {}".format(pv, expected, delta))
            failed = True

    # A flat meter supersedes even a priced slot. Without a meter the same slot must still be simulated.
    baseline, _ = replay(False, 0)
    idle, idle_charge = replay(True, 0, unused_slot=True)
    _, modelled_charge = replay(False, 0, unused_slot=True)
    if idle != baseline or idle_charge != 0 or modelled_charge != 0.5:
        print("ERROR: unused EV slot gave savings {} vs {}, metered charge {} and unmetered charge {}".format(idle, baseline, idle_charge, modelled_charge))
        failed = True

    # A missing opening reading is not a charge. An in-clamp meter must never be added separately.
    pb = copy.copy(my_predbat)
    pb.num_cars = 1
    pb.octopus_slots = []
    pb.car_energy_reported_load = False
    pb.car_charging_energy = {pb.minutes_now + 1: 500.0, pb.minutes_now: 500.0}
    if pb.yesterday_car_outside_clamp(1440) != {}:
        print("ERROR: opening charger reading counted as energy")
        failed = True
    pb.car_energy_reported_load = True
    pb.car_charging_energy[pb.minutes_now] += 0.1
    if pb.yesterday_car_outside_clamp(1440) is not None:
        print("ERROR: charger included in house load would be counted twice")
        failed = True
    return failed


def _test_yesterday_car_cap_idle(my_predbat, failed):
    """Yesterday morning shares a cap with the previous evening, even late today."""
    pb = copy.copy(my_predbat)
    pb.args = dict(my_predbat.args, octopus_slot_max=12, octopus_slot_low_rate=True)
    pb.num_cars = 1
    pb.car_energy_reported_load = False
    pb.dynamic_load_car_sensors = {0: "binary_sensor.charging"}
    pb.rate_min_base, pb.rate_max_base = 7, 30
    pb.io_adjusted = {}
    pb.midnight_utc = datetime(2024, 10, 4, tzinfo=UTC)
    # Of the 18:00-21:00 dispatch two nights ago, only ten minutes counted. That leaves
    # room under the six-hour cap for both 00:30-05:00 and 09:00-10:00 yesterday.
    pb.octopus_slots = [[_dispatch(pb, a, b) for a, b in [(-1800, -1620), (-1410, -1140), (-900, -840), (540, 600)]]]
    pb.octopus_cap_runs = [[pb.midnight_utc.timestamp() + m * 60 for m in (-1790, -1620)]]
    pb.octopus_cap_last = None
    pb.octopus_cap_reading = lambda: False
    for now in (720, 1380):
        pb.minutes_now = now
        pb.now_utc_real = pb.now_utc = pb.midnight_utc + timedelta(minutes=now)
        pb.octopus_cap_record(pb.now_utc_real, save=False)
        pb.octopus_cap_idle = pb.octopus_cap_idle_load()
        pb.octopus_cap_idle_midnight = pb.midnight_utc
        pb.rate_import = pb.rate_add_io_slots(0, dict.fromkeys(range(-2880, 1440), 30), pb.octopus_slots[0])
        # Isolate the last 7 kWh of yesterday's charge in the metered history.
        pb.car_charging_energy = {now - m: 7 * min(60, max(0, m + 900)) / 60 for m in range(-1440, now + 1)}
        steps = pb.yesterday_car_outside_clamp(1440)
        cost = dp2(sum(price for _, price in steps.values()))
        if cost != 49 or pb.rate_import[540] != 7:
            print("ERROR: at minute {}, yesterday's car cost was {}p and today's dispatch rate was {}p/kWh".format(now, cost, pb.rate_import[540]))
            failed = True
    return failed


def _test_car_slot_from_energy_sensor(my_predbat, failed):
    """Test: car-slot subtraction via the car_charging_energy sensor (non-octopus path).

    No octopus_intelligent_slot is configured and car_charging_slots starts empty.
    The car_charging_energy sensor records 1.5 kWh in the 30-minute window
    starting at minute 600 of yesterday.  yesterday_reconstruct_car_slots should
    synthesise a slot for that window and subtract the corresponding kWh from the
    load step data before handing it to the Prediction.

    Slot: start=600, end=630, kwh=1.5 → load rate = 1.5/0.5h = 3.0 kW
    Subtraction per 5-min step: 3.0 * 5/60 = 0.25 kWh > FLAT_LOAD_KWH (0.1)
    Expected inside-slot value: max(0.1 - 0.25, 0) = 0.0

    Also verifies that car_charging_slots and car_charging_soc are fully
    restored to their pre-call values after calculate_yesterday returns.
    """
    print("calculate_yesterday: Test – car-slot subtraction via energy sensor (non-octopus)")
    now_utc = _setup_base(my_predbat)  # minutes_now = 360

    my_predbat.num_cars = 1
    # Start with no pre-set car slots; the sensor path should add one.
    my_predbat.car_charging_slots[0] = []
    car_charging_slots_before = copy.deepcopy(my_predbat.car_charging_slots)

    # Car is fully charged – without the car_charging_soc=0 fix the Prediction
    # would add 0 energy for the car.
    my_predbat.car_charging_soc = [80.0, 0.0, 0.0, 0.0]
    my_predbat.car_charging_limit = [80.0, 100.0, 100.0, 100.0]
    car_charging_soc_before = list(my_predbat.car_charging_soc)

    # No octopus slot configured → entity_id_list is empty, octopus path skipped.
    my_predbat.args["octopus_intelligent_slot"] = None
    my_predbat.octopus_slots = [[], [], [], []]
    my_predbat.octopus_intelligent_consider_full = False

    # calculate_yesterday fakes self.minutes_now to 0, but car_charging_energy is
    # indexed in minutes before the REAL now, so the lookup is
    #   minute_previous = real_minutes_now + 1440 - minute      (#5004)
    # Record the session at plan-axis minute 600 (yesterday 10:00) and derive its
    # sensor index from that, rather than hardcoding the faked-axis value.
    real_minutes_now = my_predbat.minutes_now  # 360
    # Use a session AFTER the real clock time so the broken lookup lands on a
    # plan minute the reconstruction loop actually visits.  With the session at
    # 60 the buggy index (1380) sits past the sensor's step edge, so the bug
    # merely drops the slot and no ghost band exists to assert on.
    car_session_minute = 600
    plan_iv = my_predbat.plan_interval_minutes  # 30
    # An incrementing kWh sensor that accrues ONLY across the session window:
    # flat 1.5 at older indices, ramping down through the window, 0 after it.
    # Bounding it this way means a mis-indexed lookup reads a genuinely
    # different band rather than silently summing to zero.
    session_start_index = real_minutes_now + 24 * 60 - car_session_minute
    session_end_index = session_start_index - plan_iv
    my_predbat.car_charging_energy = {}
    for k in range(0, 24 * 60 + real_minutes_now + plan_iv + 1):
        if k > session_start_index:
            value = 0.0
        elif k <= session_end_index:
            value = 1.5
        else:
            value = 1.5 * (session_start_index - k) / plan_iv
        my_predbat.car_charging_energy[k] = value

    captured_load, original_run_pred = _apply_mocks(my_predbat, now_utc, cost_value=100.0, soc_value=5.0)

    my_predbat.calculate_yesterday()

    # --- Verify load subtraction via the captured load_minutes_step ---
    if len(captured_load) < 1:
        print("ERROR: run_prediction was not called – cannot inspect load step")
        failed = True
    else:
        load_step = captured_load[0]
        slot_end = car_session_minute + plan_iv

        # Inside-slot steps: max(0.1 - 3.0*5/60, 0) = max(0.1 - 0.25, 0) = 0.0
        for inside_min in range(car_session_minute, slot_end, PREDICT_STEP):
            val = load_step.get(inside_min, -1)
            if abs(val) > 1e-9:
                print("ERROR: step {} (inside energy-sensor slot) should be 0.0 but got {}".format(inside_min, val))
                failed = True

        # The bug (#5004) read the faked minutes_now (0) instead of the real one,
        # so for plan minute m it computed sensor index 1440 - m instead of
        # real_minutes_now + 1440 - m.  The session's data therefore surfaced at
        # the plan minute whose buggy index matches the session's real index:
        # 1440 - m = real_minutes_now + 1440 - car_session_minute, i.e.
        # m = car_session_minute - real_minutes_now, painting a ghost slot
        # real_minutes_now EARLIER on the plan axis.  Assert that band is clean.
        ghost_minute = car_session_minute - real_minutes_now
        for ghost_step in range(ghost_minute, ghost_minute + plan_iv, PREDICT_STEP):
            val = load_step.get(ghost_step, None)
            if val is not None and abs(val - FLAT_LOAD_KWH) > 1e-9:
                print("ERROR: step {} is outside the real session but was altered: {} (#5004 ghost band)".format(ghost_step, val))
                failed = True

        # Outside-slot steps should be unchanged at FLAT_LOAD_KWH.
        for outside_min in [0, 5, 55, 300, slot_end, slot_end + 5]:
            val = load_step.get(outside_min, -1)
            if abs(val - FLAT_LOAD_KWH) > 1e-9:
                print("ERROR: step {} (outside energy-sensor slot) should be {} but got {}".format(outside_min, FLAT_LOAD_KWH, val))
                failed = True

    # --- State restoration checks ---
    if my_predbat.car_charging_soc != car_charging_soc_before:
        print("ERROR: car_charging_soc was not restored (expected {}, got {})".format(car_charging_soc_before, my_predbat.car_charging_soc))
        failed = True
    if my_predbat.car_charging_slots != car_charging_slots_before:
        print("ERROR: car_charging_slots was not restored after calculate_yesterday")
        failed = True
    if my_predbat.num_cars != 1:
        print("ERROR: num_cars was not restored (expected 1, got {})".format(my_predbat.num_cars))
        failed = True

    # Clean up for next test
    my_predbat.num_cars = 0
    my_predbat.car_charging_slots[0] = []
    my_predbat.car_charging_soc = [0, 0, 0, 0]
    my_predbat.car_charging_limit = [100.0, 100.0, 100.0, 100.0]
    my_predbat.car_charging_energy = {}
    _restore_methods(my_predbat, original_run_pred)
    my_predbat.savings_last_updated = None
    return failed


def _test_early_exit_respects_day_rollover(my_predbat, failed):
    """Test 4: Early-exit is NOT triggered if savings_last_updated was from
    a previous day (the same time of day yesterday is a different slot)."""
    print("calculate_yesterday: Test 4 – early-exit skipped when date rolls over")
    now_utc = _setup_base(my_predbat)

    # Timestamp from yesterday, five minutes into the same time-of-day slot - a different slot,
    # so the early-return condition should NOT fire.
    my_predbat.savings_last_updated = (now_utc - timedelta(days=1)) + timedelta(minutes=5)

    captured_load, original_run_pred = _apply_mocks(my_predbat, now_utc)

    my_predbat.calculate_yesterday()

    # Function should have run fully – savings_last_updated should be now_utc
    if not my_predbat.savings_last_updated:
        print("ERROR: savings_last_updated not set (function may not have run)")
        failed = True
    else:
        if my_predbat.savings_last_updated.date() != now_utc.date():
            print("ERROR: savings_last_updated date does not match now_utc.date()")
            failed = True

    _restore_methods(my_predbat, original_run_pred)
    my_predbat.savings_last_updated = None
    return failed


def _test_midnight_replan_rebuilds(my_predbat, failed):
    """Test 4b: The forced midnight re-plan rebuilds, although the one-run wait counts 00:00 towards yesterday's last slot.

    Otherwise, with an hourly re-plan, the *_yesterday sensors would go on showing the day before yesterday until 01:00.
    """
    print("calculate_yesterday: Test 4b – the midnight re-plan rebuilds")
    _setup_base(my_predbat)
    saved = (my_predbat.now_utc, my_predbat.plan_interval_minutes)
    # No cost_today history: a run that gets past the early exit records the attempt and stops, so the probe is cheap
    my_predbat.get_history_wrapper = lambda *args, **kwargs: None
    try:
        my_predbat.plan_interval_minutes = 30
        my_predbat.savings_last_updated = datetime(2024, 10, 4, 23, 40, 0, tzinfo=UTC)
        # Same slot and same day still waits
        my_predbat.now_utc = datetime(2024, 10, 4, 23, 55, 0, tzinfo=UTC)
        my_predbat.calculate_yesterday()
        if my_predbat.savings_last_updated != datetime(2024, 10, 4, 23, 40, 0, tzinfo=UTC):
            print("ERROR: 23:55 is in the same history slot as 23:40 and should not rebuild")
            failed = True
        my_predbat.now_utc = datetime(2024, 10, 5, 0, 0, 0, tzinfo=UTC)
        my_predbat.calculate_yesterday()
        if my_predbat.savings_last_updated != my_predbat.now_utc:
            print("ERROR: the midnight re-plan should rebuild for the day just ended: savings_last_updated {}".format(my_predbat.savings_last_updated))
            failed = True
    finally:
        my_predbat.now_utc, my_predbat.plan_interval_minutes = saved
        del my_predbat.get_history_wrapper
        my_predbat.savings_last_updated = None
    return failed


# ---------------------------------------------------------------------------
# Entry point registered in TEST_REGISTRY
# ---------------------------------------------------------------------------


def _test_reconstruct_car_slots(my_predbat, failed):
    """Tests for yesterday_reconstruct_car_slots called directly.

    Three sub-scenarios:
    5a  Non-octopus path: energy detected in car_charging_energy sensor causes
        a slot to be synthesised in car_charging_slots and the matching steps
        to be zeroed in yesterday_load_step.
    5b  No-duplicate guard: when a slot already covers the period, a second
        slot is not appended.
    5c  Octopus re-load path: when octopus_intelligent_slot is configured,
        load_octopus_slots is called and replaces car_charging_slots for that
        car.
    """
    # unit_test.py hands the same PredBat instance to every registry test, so any
    # config these subcases change has to be put back exactly as it was found.
    # Snapshot BEFORE the first subcase mutates anything: taking these later
    # (e.g. at 5g) would capture 5d-5f's own values and leak them onward.
    entry_reported_load = my_predbat.car_energy_reported_load
    entry_charging_loss = my_predbat.car_charging_loss
    entry_octopus_arg = my_predbat.args.get("octopus_intelligent_slot", None)

    # -----------------------------------------------------------------------
    # 5a – non-octopus slot synthesised from car_charging_energy
    # -----------------------------------------------------------------------
    print("calculate_yesterday: Test 5a – non-octopus slot synthesised from sensor")

    _setup_base(my_predbat, minutes_now=0)  # minutes_now=0 as faked by calculate_yesterday
    my_predbat.num_cars = 1
    my_predbat.car_charging_slots = [[] for _ in range(4)]
    my_predbat.octopus_intelligent_consider_full = False
    my_predbat.octopus_slots = [[], [], [], []]
    my_predbat.args["octopus_intelligent_slot"] = None

    # With minutes_now=0 the formula is: minute_previous = 0 + 1440 - minute.
    # For start_minute=60 the inner loop scans minutes 60-89 (indices 1380-1351).
    # An incrementing kWh sensor is monotonically non-decreasing going forward in
    # time (= decreasing index).  Setting data[k]=1.2 for indices 1351-1380 and
    # 0 for indices >1380 means the sensor jumped from 0 to 1.2 kWh at minute 60.
    # The telescoping sum data[1351]-data[1381] = 1.2-0 = 1.2 kWh for the window.
    plan_iv = my_predbat.plan_interval_minutes
    win_start_idx = 24 * 60 - 60  # minute_previous for start_minute=60, minutes_now=0
    win_end_idx = win_start_idx - plan_iv  # exclusive lower bound of the window
    my_predbat.car_charging_energy = {k: 1.2 for k in range(win_end_idx, win_start_idx + 1)}

    end_record = 24 * 60  # 1440 minutes
    yesterday_load_step = {m: FLAT_LOAD_KWH for m in range(0, end_record, PREDICT_STEP)}

    my_predbat.yesterday_reconstruct_car_slots(end_record, yesterday_load_step, 0)

    # Exactly one slot should have been added
    slots = my_predbat.car_charging_slots[0]
    if len(slots) != 1:
        print("ERROR 5a: expected 1 synthesised slot, got {}".format(len(slots)))
        failed = True
    else:
        slot = slots[0]
        if slot.get("start") != 60:
            print("ERROR 5a: slot start should be 60, got {}".format(slot.get("start")))
            failed = True
        if slot.get("end") != 60 + my_predbat.plan_interval_minutes:
            print("ERROR 5a: slot end should be {}, got {}".format(60 + my_predbat.plan_interval_minutes, slot.get("end")))
            failed = True
        # With car_energy_reported_load=True, the slot kwh is capped to load_reported
        # * car_charging_loss.  load_reported = plan_iv/PREDICT_STEP * FLAT_LOAD_KWH
        # = 6 * 0.1 = 0.6 kWh; car_charging_loss=1.0 → expected kwh = 0.6.
        load_steps_in_slot = plan_iv // PREDICT_STEP
        expected_slot_kwh = load_steps_in_slot * FLAT_LOAD_KWH * my_predbat.car_charging_loss
        if abs(slot.get("kwh", -1) - expected_slot_kwh) > 1e-9:
            print("ERROR 5a: slot kwh should be {}, got {}".format(expected_slot_kwh, slot.get("kwh")))
            failed = True
        if slot.get("octopus") is not False:
            print("ERROR 5a: synthesised slot should have octopus=False, got {}".format(slot.get("octopus")))
            failed = True

    # Steps inside the slot [60, 90) should be zeroed out.
    # slot kwh adjusted to 0.6 → rate = 0.6/0.5h = 1.2 kW; 1.2*5/60 = 0.1 kWh/step = FLAT_LOAD_KWH → max(0.1-0.1,0)=0.0
    slot_end = 60 + my_predbat.plan_interval_minutes
    for inside_min in range(60, slot_end, PREDICT_STEP):
        val = yesterday_load_step.get(inside_min, -1)
        if abs(val) > 1e-9:
            print("ERROR 5a: step {} inside slot should be 0.0, got {}".format(inside_min, val))
            failed = True

    # Steps outside the slot should be unchanged.
    for outside_min in [0, 5, 55, slot_end, slot_end + 5, 300]:
        val = yesterday_load_step.get(outside_min, -1)
        if abs(val - FLAT_LOAD_KWH) > 1e-9:
            print("ERROR 5a: step {} outside slot should be {}, got {}".format(outside_min, FLAT_LOAD_KWH, val))
            failed = True

    # -----------------------------------------------------------------------
    # 5b – no duplicate slot when period already covered
    # -----------------------------------------------------------------------
    print("calculate_yesterday: Test 5b – no duplicate slot when period already covered")

    _setup_base(my_predbat, minutes_now=0)
    my_predbat.num_cars = 1
    existing_slot = {"start": 60, "end": 60 + my_predbat.plan_interval_minutes, "kwh": 5.0, "octopus": True}
    my_predbat.car_charging_slots = [[existing_slot], [], [], []]
    my_predbat.octopus_intelligent_consider_full = False
    my_predbat.octopus_slots = [[], [], [], []]
    my_predbat.args["octopus_intelligent_slot"] = None
    my_predbat.car_charging_energy = {k: 1.2 for k in range(0, 1381)}  # same energy as 5a

    yesterday_load_step = {m: FLAT_LOAD_KWH for m in range(0, end_record, PREDICT_STEP)}
    my_predbat.yesterday_reconstruct_car_slots(end_record, yesterday_load_step, 0)

    if len(my_predbat.car_charging_slots[0]) != 1:
        print("ERROR 5b: expected 1 slot (no duplicate), got {}".format(len(my_predbat.car_charging_slots[0])))
        failed = True
    else:
        if my_predbat.car_charging_slots[0][0] is not existing_slot:
            print("ERROR 5b: the existing slot object should be unchanged")
            failed = True

    # -----------------------------------------------------------------------
    # 5c – octopus re-load path replaces car_charging_slots
    # -----------------------------------------------------------------------
    print("calculate_yesterday: Test 5c – octopus re-load path calls load_octopus_slots")

    _setup_base(my_predbat, minutes_now=0)
    my_predbat.num_cars = 1
    my_predbat.car_charging_slots = [[], [], [], []]
    my_predbat.octopus_intelligent_consider_full = False
    # A raw octopus slot dict as stored in self.octopus_slots
    raw_octopus_slot = {"start": "01:00", "end": "02:00", "charge_in_kwh": 5.0, "source": "intelligent-dispatches"}
    my_predbat.octopus_slots = [[raw_octopus_slot], [], [], []]
    my_predbat.args["octopus_intelligent_slot"] = "sensor.octopus_intelligent_slot"
    my_predbat.car_charging_energy = {}

    returned_slots = [{"start": 60, "end": 120, "kwh": 5.0, "average": 10, "octopus": True}]
    load_octopus_calls = []

    original_load_octopus_slots = my_predbat.load_octopus_slots

    def _mock_load_octopus_slots(car_n, raw_slots, consider_full):
        load_octopus_calls.append((car_n, raw_slots, consider_full))
        return returned_slots

    my_predbat.load_octopus_slots = _mock_load_octopus_slots

    yesterday_load_step = {m: FLAT_LOAD_KWH for m in range(0, end_record, PREDICT_STEP)}
    my_predbat.yesterday_reconstruct_car_slots(end_record, yesterday_load_step, 0)

    my_predbat.load_octopus_slots = original_load_octopus_slots

    if not load_octopus_calls:
        print("ERROR 5c: load_octopus_slots was not called")
        failed = True
    else:
        car_n, raw, consider = load_octopus_calls[0]
        if car_n != 0:
            print("ERROR 5c: load_octopus_slots called with car_n={}, expected 0".format(car_n))
            failed = True
        if raw != [raw_octopus_slot]:
            print("ERROR 5c: load_octopus_slots called with wrong raw_slots: {}".format(raw))
            failed = True

    if my_predbat.car_charging_slots[0] != returned_slots:
        print("ERROR 5c: car_charging_slots[0] should be the value returned by load_octopus_slots, got {}".format(my_predbat.car_charging_slots[0]))
        failed = True

    # Restore
    my_predbat.num_cars = 0
    my_predbat.car_charging_slots = [[] for _ in range(4)]
    my_predbat.car_charging_energy = {}

    # -----------------------------------------------------------------------
    # 5d – slot cancelled when historical load is far too low to support it
    # -----------------------------------------------------------------------
    print("calculate_yesterday: Test 5d – slot cancelled when load < 10% of slot drain")

    _setup_base(my_predbat, minutes_now=0)
    my_predbat.num_cars = 1
    my_predbat.car_energy_reported_load = True
    my_predbat.car_charging_loss = 1.0
    my_predbat.octopus_intelligent_consider_full = False
    my_predbat.octopus_slots = [[], [], [], []]
    my_predbat.args["octopus_intelligent_slot"] = None
    my_predbat.car_charging_energy = {}

    plan_iv = my_predbat.plan_interval_minutes  # 30
    # A slot claiming 3.0 kWh → kwh_drain = 3.0 kWh; needs load ≥ 0.3 kWh to survive.
    # Provide only 0.01 kWh per step → load_reported = 6 * 0.01 = 0.06 kWh.
    # 0.06 * 10 = 0.6 < 3.0 → slot should be cancelled (kwh set to 0).
    TINY_LOAD = 0.01
    cancelled_slot = {"start": 60, "end": 60 + plan_iv, "kwh": 3.0, "octopus": True}
    my_predbat.car_charging_slots = [[cancelled_slot], [], [], []]

    yesterday_load_step_5d = {m: TINY_LOAD for m in range(0, end_record, PREDICT_STEP)}
    my_predbat.yesterday_reconstruct_car_slots(end_record, yesterday_load_step_5d, 0)

    # The slot kwh should have been zeroed out.
    if cancelled_slot.get("kwh") != 0:
        print("ERROR 5d: slot kwh should be 0 after cancellation, got {}".format(cancelled_slot.get("kwh")))
        failed = True

    # Because kwh=0, subtract_amount=0 → load values should be completely unchanged.
    for m in range(60, 60 + plan_iv, PREDICT_STEP):
        val = yesterday_load_step_5d.get(m, -1)
        if abs(val - TINY_LOAD) > 1e-9:
            print("ERROR 5d: step {} load should be unchanged at {}, got {}".format(m, TINY_LOAD, val))
            failed = True

    # -----------------------------------------------------------------------
    # 5e – slot kwh adjusted down (not cancelled) when load is low but > 10%
    # -----------------------------------------------------------------------
    print("calculate_yesterday: Test 5e – slot kwh adjusted down when load between 10% and 100% of drain")

    _setup_base(my_predbat, minutes_now=0)
    my_predbat.num_cars = 1
    my_predbat.car_energy_reported_load = True
    my_predbat.car_charging_loss = 1.0
    my_predbat.octopus_intelligent_consider_full = False
    my_predbat.octopus_slots = [[], [], [], []]
    my_predbat.args["octopus_intelligent_slot"] = None
    my_predbat.car_charging_energy = {}

    plan_iv = my_predbat.plan_interval_minutes  # 30
    # Slot claims 2.4 kWh → kwh_drain = 2.4; load = 6 * 0.2 = 1.2 kWh.
    # 1.2 * 10 = 12.0 ≥ 2.4 → adjusted: slot["kwh"] = 1.2 * 1.0 = 1.2 kWh.
    # Subtraction: 1.2 kWh / 0.5 h = 2.4 kW; 2.4 * 5/60 = 0.2 kWh/step.
    # After subtraction: max(0.2 - 0.2, 0) = 0.0 inside slot.
    MEDIUM_LOAD = 0.2
    adjusted_slot = {"start": 60, "end": 60 + plan_iv, "kwh": 2.4, "octopus": True}
    my_predbat.car_charging_slots = [[adjusted_slot], [], [], []]

    yesterday_load_step_5e = {m: MEDIUM_LOAD for m in range(0, end_record, PREDICT_STEP)}
    my_predbat.yesterday_reconstruct_car_slots(end_record, yesterday_load_step_5e, 0)

    expected_adj_kwh = (plan_iv // PREDICT_STEP) * MEDIUM_LOAD * my_predbat.car_charging_loss  # 6 * 0.2 * 1.0 = 1.2
    if abs(adjusted_slot.get("kwh", -1) - expected_adj_kwh) > 1e-9:
        print("ERROR 5e: slot kwh should be {} after adjustment, got {}".format(expected_adj_kwh, adjusted_slot.get("kwh")))
        failed = True

    # Inside-slot steps should be zeroed (subtract_amount == MEDIUM_LOAD).
    for m in range(60, 60 + plan_iv, PREDICT_STEP):
        val = yesterday_load_step_5e.get(m, -1)
        if abs(val) > 1e-9:
            print("ERROR 5e: step {} inside slot should be 0.0, got {}".format(m, val))
            failed = True

    # Outside-slot steps should be unchanged.
    for m in [0, 5, 55, 60 + plan_iv, 60 + plan_iv + 5]:
        val = yesterday_load_step_5e.get(m, -1)
        if abs(val - MEDIUM_LOAD) > 1e-9:
            print("ERROR 5e: step {} outside slot should be {}, got {}".format(m, MEDIUM_LOAD, val))
            failed = True

    # -----------------------------------------------------------------------
    # 5f – two cars in the same window; car 0 is satisfied, car 1 is scaled
    # -----------------------------------------------------------------------
    print("calculate_yesterday: Test 5f – two cars; car 0 full, car 1 scaled down by residual load")

    _setup_base(my_predbat, minutes_now=0)
    my_predbat.num_cars = 2
    my_predbat.car_energy_reported_load = True
    my_predbat.car_charging_loss = 1.0
    my_predbat.octopus_intelligent_consider_full = False
    my_predbat.octopus_slots = [[], [], [], []]
    my_predbat.args["octopus_intelligent_slot"] = None
    my_predbat.car_charging_energy = {}

    plan_iv = my_predbat.plan_interval_minutes  # 30 minutes → 6 steps
    # Load: 0.2 kWh/step × 6 steps = 1.2 kWh total in the window.
    # Car 0: kwh=0.6, kwh_drain=0.6 → load 1.2 ≥ 0.6 → no scaling.
    #   subtract: 0.6/0.5h × 5/60 = 0.1 kWh/step → residual = 0.1 kWh/step.
    # Car 1: kwh=0.9, kwh_drain=0.9 → load 6×0.1=0.6 < 0.9.
    #   0.6×10=6.0 ≥ 0.9 → adjusted to 0.6 kWh.
    #   subtract: 0.6/0.5h × 5/60 = 0.1 kWh/step → residual = 0.0.
    TWO_CAR_LOAD = 0.2
    slot_car0 = {"start": 60, "end": 60 + plan_iv, "kwh": 0.6, "octopus": True}
    slot_car1 = {"start": 60, "end": 60 + plan_iv, "kwh": 0.9, "octopus": True}
    my_predbat.car_charging_slots = [[slot_car0], [slot_car1], [], []]

    yesterday_load_step_5f = {m: TWO_CAR_LOAD for m in range(0, end_record, PREDICT_STEP)}
    my_predbat.yesterday_reconstruct_car_slots(end_record, yesterday_load_step_5f, 0)

    # Car 0 should be unchanged (load was sufficient).
    if abs(slot_car0.get("kwh", -1) - 0.6) > 1e-9:
        print("ERROR 5f: car 0 slot kwh should remain 0.6, got {}".format(slot_car0.get("kwh")))
        failed = True

    # Car 1 should be scaled down to the residual load × car_charging_loss = 0.6.
    expected_car1_kwh = 0.6
    if abs(slot_car1.get("kwh", -1) - expected_car1_kwh) > 1e-9:
        print("ERROR 5f: car 1 slot kwh should be {} after scaling, got {}".format(expected_car1_kwh, slot_car1.get("kwh")))
        failed = True

    # Both cars have subtracted their full amounts → inside-slot load should be 0.
    for m in range(60, 60 + plan_iv, PREDICT_STEP):
        val = yesterday_load_step_5f.get(m, -1)
        if abs(val) > 1e-9:
            print("ERROR 5f: step {} inside slot should be 0.0, got {}".format(m, val))
            failed = True

    # Outside-slot steps should be completely unchanged.
    for m in [0, 5, 55, 60 + plan_iv, 60 + plan_iv + 5]:
        val = yesterday_load_step_5f.get(m, -1)
        if abs(val - TWO_CAR_LOAD) > 1e-9:
            print("ERROR 5f: step {} outside slot should be {}, got {}".format(m, TWO_CAR_LOAD, val))
            failed = True

    # Restore
    my_predbat.num_cars = 0
    my_predbat.car_charging_slots = [[] for _ in range(4)]
    my_predbat.car_charging_energy = {}

    # -----------------------------------------------------------------------
    print("calculate_yesterday: Test 5g - reconstruction follows the passed minutes_now, not the faked one (#5004)")

    _setup_base(my_predbat, minutes_now=0)

    my_predbat.num_cars = 1
    my_predbat.car_energy_reported_load = True
    my_predbat.car_charging_loss = 1.0
    my_predbat.octopus_intelligent_consider_full = False
    my_predbat.octopus_slots = [[], [], [], []]
    my_predbat.args["octopus_intelligent_slot"] = None
    my_predbat.car_charging_slots = [[], [], [], []]

    # self.minutes_now is 0 (as calculate_yesterday leaves it), but the caller
    # passes the real value - the session must be found on the real axis.
    real_minutes_now = 360
    session_start = 600
    session_index = real_minutes_now + 24 * 60 - session_start
    my_predbat.car_charging_energy = {k: 1.5 for k in range(0, session_index + 1)}

    yesterday_load_step_5g = {m: 0.2 for m in range(0, end_record, PREDICT_STEP)}
    my_predbat.yesterday_reconstruct_car_slots(end_record, yesterday_load_step_5g, real_minutes_now)

    slots_5g = my_predbat.car_charging_slots[0]
    if len(slots_5g) != 1:
        print("ERROR 5g: expected exactly 1 reconstructed slot, got {}: {}".format(len(slots_5g), slots_5g))
        failed = True
    elif slots_5g[0]["start"] != session_start:
        print("ERROR 5g: slot should start at {} (the real axis), got {} - reconstruction read the faked minutes_now".format(session_start, slots_5g[0]["start"]))
        failed = True

    # -----------------------------------------------------------------------
    print("calculate_yesterday: Test 5h - car_energy_reported_load False takes no subtraction")

    _setup_base(my_predbat, minutes_now=0)
    my_predbat.num_cars = 1
    # The charger is outside the CT clamp, so its energy was never in the load
    # figures and must NOT be subtracted from them (config.py car_energy_reported_load).
    my_predbat.car_energy_reported_load = False
    my_predbat.car_charging_loss = 1.0
    my_predbat.octopus_intelligent_consider_full = False
    my_predbat.octopus_slots = [[], [], [], []]
    my_predbat.args["octopus_intelligent_slot"] = None
    my_predbat.car_charging_energy = {}

    UNREPORTED_LOAD = 0.2
    slot_5h = {"start": 60, "end": 60 + plan_iv, "kwh": 0.6, "octopus": True}
    my_predbat.car_charging_slots = [[slot_5h], [], [], []]

    yesterday_load_step_5h = {m: UNREPORTED_LOAD for m in range(0, end_record, PREDICT_STEP)}
    my_predbat.yesterday_reconstruct_car_slots(end_record, yesterday_load_step_5h, 0)

    # The slot keeps its full energy - no capping against the load.
    if abs(slot_5h.get("kwh", -1) - 0.6) > 1e-9:
        print("ERROR 5h: slot kwh should be untouched at 0.6, got {}".format(slot_5h.get("kwh")))
        failed = True

    # Every load step, inside the slot included, is left alone.
    for m in range(0, 60 + 2 * plan_iv, PREDICT_STEP):
        val = yesterday_load_step_5h.get(m, -1)
        if abs(val - UNREPORTED_LOAD) > 1e-9:
            print("ERROR 5h: step {} should be unchanged at {}, got {} - subtraction ran with car_energy_reported_load False".format(m, UNREPORTED_LOAD, val))
            failed = True

    # -----------------------------------------------------------------------
    # 5i - a session today (past midnight, before the real minutes_now) is
    # reconstructed when end_record is widened to reach it, and is not when
    # end_record stops at yesterday midnight (#5004 follow-up: the merged fix
    # widened yesterday_load_step to cover today-so-far, but left the
    # reconstruction loop capped at 24*60, so today's sessions stayed in the
    # raw load band until the next day's run rolled them into "yesterday").
    # -----------------------------------------------------------------------
    print("calculate_yesterday: Test 5i - a today session is only reconstructed when end_record reaches it (#5004 follow-up)")

    _setup_base(my_predbat, minutes_now=0)
    my_predbat.num_cars = 1
    my_predbat.car_energy_reported_load = True
    my_predbat.car_charging_loss = 1.0
    my_predbat.octopus_intelligent_consider_full = False
    my_predbat.octopus_slots = [[], [], [], []]
    my_predbat.args["octopus_intelligent_slot"] = None

    real_minutes_now = 360
    # Plan-axis minute 1500 = 1440 (midnight) + 60 = today 01:00, well inside the
    # 24*60 + real_minutes_now axis calculate_yesterday builds yesterday_load_step over.
    today_session_start = 1500
    session_index = real_minutes_now + 24 * 60 - today_session_start
    my_predbat.car_charging_energy = {k: 1.5 for k in range(0, session_index + 1)}
    full_axis_end = 24 * 60 + real_minutes_now

    # Bare end_record (yesterday only) must NOT reach the today session.
    my_predbat.car_charging_slots = [[], [], [], []]
    yesterday_load_step_5i_narrow = {m: 0.2 for m in range(0, full_axis_end, PREDICT_STEP)}
    my_predbat.yesterday_reconstruct_car_slots(end_record, yesterday_load_step_5i_narrow, real_minutes_now)
    if my_predbat.car_charging_slots[0]:
        print("ERROR 5i: bare end_record={} should not reach today's session at {}, got slots {}".format(end_record, today_session_start, my_predbat.car_charging_slots[0]))
        failed = True
    if abs(yesterday_load_step_5i_narrow.get(today_session_start, -1) - 0.2) > 1e-9:
        print("ERROR 5i: load at today's session should be untouched with bare end_record, got {}".format(yesterday_load_step_5i_narrow.get(today_session_start)))
        failed = True

    # Widened end_record (matching calculate_yesterday's fixed call) DOES reach it.
    my_predbat.car_charging_slots = [[], [], [], []]
    yesterday_load_step_5i_wide = {m: 0.2 for m in range(0, full_axis_end, PREDICT_STEP)}
    my_predbat.yesterday_reconstruct_car_slots(full_axis_end, yesterday_load_step_5i_wide, real_minutes_now)
    slots_5i = my_predbat.car_charging_slots[0]
    if len(slots_5i) != 1:
        print("ERROR 5i: widened end_record={} should reconstruct today's session, got {} slots: {}".format(full_axis_end, len(slots_5i), slots_5i))
        failed = True
    elif slots_5i[0]["start"] != today_session_start:
        print("ERROR 5i: reconstructed slot should start at {}, got {}".format(today_session_start, slots_5i[0]["start"]))
        failed = True
    if yesterday_load_step_5i_wide.get(today_session_start, -1) >= 0.2:
        print("ERROR 5i: load at today's session should have been reduced by the reconstructed slot, got {}".format(yesterday_load_step_5i_wide.get(today_session_start)))
        failed = True

    # -----------------------------------------------------------------------
    # 5j - the last bucket must not read past end_record into wrapped (yesterday)
    # data when minutes_now isn't a multiple of plan_interval_minutes (Copilot
    # review on #5048: minutes_now is only rounded to PREDICT_STEP - 5 minutes -
    # not to the 30-minute plan interval, so end_record = minutes_now + 24*60 is
    # not generally a bucket boundary. The unclamped inner loop then scans a few
    # minutes past the real "now", where get_historical_base's minute_previous
    # goes negative and get_from_incrementing() wraps it by +24*60 - silently
    # reading yesterday's data at roughly the same clock time and miscounting it
    # into today's final, still-in-progress bucket).
    # -----------------------------------------------------------------------
    print("calculate_yesterday: Test 5j - the final bucket does not wrap into yesterday when minutes_now is not 30-aligned (#5048 review)")

    _setup_base(my_predbat, minutes_now=0)
    my_predbat.num_cars = 1
    my_predbat.car_energy_reported_load = True
    my_predbat.car_charging_loss = 1.0
    my_predbat.octopus_intelligent_consider_full = False
    my_predbat.octopus_slots = [[], [], [], []]
    my_predbat.args["octopus_intelligent_slot"] = None
    my_predbat.car_charging_slots = [[], [], [], []]

    plan_iv = my_predbat.plan_interval_minutes  # 30
    real_minutes_now_5j = 365  # 06:05 - a multiple of PREDICT_STEP (5) but not of plan_iv (30)
    full_axis_end_5j = 24 * 60 + real_minutes_now_5j  # 1805, the real "now" on this axis
    last_bucket_start_5j = (full_axis_end_5j // plan_iv) * plan_iv  # 1800 - the bucket end_record sits inside

    # An incrementing sensor that steps up well before "now" - inside the wrapped-index range
    # the unclamped last bucket [1800, 1830) would read for minute_previous < 0 - and is flat
    # (unchanged) from there through the rest of the axis, i.e. genuinely nothing charged today.
    my_predbat.car_charging_energy = {k: (3.0 if k <= 1425 else 0.0) for k in range(0, full_axis_end_5j + 60)}

    my_predbat.yesterday_reconstruct_car_slots(full_axis_end_5j, {}, real_minutes_now_5j)

    ghost_slots = [slot for slot in my_predbat.car_charging_slots[0] if slot["start"] == last_bucket_start_5j]
    if ghost_slots:
        print("ERROR 5j: the in-progress final bucket [{}, {}) should not have a slot yet (nothing has happened there), got {}".format(last_bucket_start_5j, last_bucket_start_5j + plan_iv, ghost_slots))
        failed = True

    # Restore everything 5g/5h/5i/5j changed, including the flags the earlier
    # sub-cases leave set on the shared instance.
    my_predbat.car_energy_reported_load = entry_reported_load
    my_predbat.car_charging_loss = entry_charging_loss
    my_predbat.args["octopus_intelligent_slot"] = entry_octopus_arg
    my_predbat.num_cars = 0
    my_predbat.car_charging_slots = [[] for _ in range(4)]
    my_predbat.car_charging_energy = {}

    return failed


def _test_reconstruct_car_slots_called_with_widened_end_record(my_predbat, failed):
    """calculate_yesterday must call yesterday_reconstruct_car_slots with end_record widened by
    minutes_now, not the bare yesterday-only end_record (#5004 follow-up).

    Test 5i above pins the function's own behaviour at both widths directly; this pins the call
    site itself, so a future call-site regression (end_record passed bare again) is caught even
    though yesterday_reconstruct_car_slots' own defaults would still look correct in isolation.
    """
    print("calculate_yesterday: Test - yesterday_reconstruct_car_slots is called with end_record + minutes_now (#5004 follow-up)")

    now_utc = _setup_base(my_predbat)  # minutes_now = 360
    my_predbat.num_cars = 0
    my_predbat.car_charging_energy = {}

    # Fix (Copilot review on #5048): expected was previously read from my_predbat.minutes_now
    # AFTER calculate_yesterday() returns, but that call fakes minutes_now to 0 during execution
    # and only restores it at the end - so a regression breaking both the call site and the
    # restore together would make captured_end_record[0] and expected drift identically and pass
    # vacuously (confirmed by reverting both at once). Capture the real value up front instead.
    real_minutes_now = my_predbat.minutes_now
    captured_end_record = []
    captured_minutes_now = []
    real_reconstruct = my_predbat.yesterday_reconstruct_car_slots

    def fake_reconstruct(end_record, yesterday_load_step, minutes_now):
        captured_end_record.append(end_record)
        captured_minutes_now.append(minutes_now)
        return real_reconstruct(end_record, yesterday_load_step, minutes_now)

    my_predbat.yesterday_reconstruct_car_slots = fake_reconstruct
    captured_load, original_run_pred = _apply_mocks(my_predbat, now_utc, cost_value=100.0, soc_value=5.0)
    try:
        my_predbat.calculate_yesterday()
    finally:
        my_predbat.yesterday_reconstruct_car_slots = real_reconstruct
        _restore_methods(my_predbat, original_run_pred)

    expected = 24 * 60 + real_minutes_now
    if not captured_end_record:
        print("ERROR: yesterday_reconstruct_car_slots was not called")
        failed = True
    else:
        if captured_minutes_now[0] != real_minutes_now:
            print("ERROR: calculate_yesterday called yesterday_reconstruct_car_slots with minutes_now={}, expected the real {} - it read the faked value instead".format(captured_minutes_now[0], real_minutes_now))
            failed = True
        if captured_end_record[0] != expected:
            print("ERROR: calculate_yesterday called yesterday_reconstruct_car_slots with end_record={}, expected {} (24*60 + real minutes_now)".format(captured_end_record[0], expected))
            failed = True

    my_predbat.savings_last_updated = None
    if not failed:
        print("PASS")
    return failed


def _test_soc_not_mutated_and_override_passed(my_predbat, failed):
    """Test: base soc_kw/soc_max are never mutated during calculate_yesterday,
    and Prediction instances receive the correct overridden SOC values.

    Verifies the race-condition fix (PR #3909):
    - self.soc_kw stays at its original value throughout the call.
    - The baseline Prediction receives soc_kw=soc_yesterday (from history).
    - The no-battery/PV Prediction receives soc_kw=0, soc_max=0.
    """
    print("calculate_yesterday: Test – soc_kw not mutated, Prediction override values verified")
    now_utc = _setup_base(my_predbat)

    # Record the values that must NOT change during calculate_yesterday
    original_soc_kw = my_predbat.soc_kw  # 5.0
    original_soc_max = my_predbat.soc_max  # 10.0

    # soc_yesterday is read from the HA entity prefix+".savings_total_soc".
    # No entity is registered in the test dummy store, so get_state_wrapper
    # returns the default 0.0 → soc_yesterday == 0.0.
    expected_soc_yesterday = 0.0

    # Capture (base_soc_kw, prediction_soc_kw, prediction_soc_max) for each
    # run_prediction call so we can verify both properties simultaneously.
    captured_soc = []  # list of (base_soc_kw, base_soc_max, pred_soc_kw, pred_soc_max)

    def _mock_run_prediction(self_pb, charge_limit, charge_window, export_window, export_limits, pv10, end_record, save=None, step=5):
        """Capture base and Prediction SOC values at the time of each call."""
        pred = getattr(self_pb, "prediction", None)
        captured_soc.append(
            (
                self_pb.soc_kw,
                self_pb.soc_max,
                pred.soc_kw if pred else None,
                pred.soc_max if pred else None,
            )
        )
        self_pb.predict_soc = {}
        self_pb.predict_soc_best = {}
        self_pb.predict_metric_best = {}
        return (500, 1.0, 5.0, 0.5, 3.0, 5.0, 120, 2.0, 0, 0.0, 0)

    captured_load, original_run_pred = _apply_mocks(my_predbat, now_utc)
    # Override the run_prediction mock with one that also captures SOC state.
    my_predbat.run_prediction = lambda *a, **kw: _mock_run_prediction(my_predbat, *a, **kw)

    my_predbat.calculate_yesterday()

    # --- Base object SOC must never have changed ---
    if my_predbat.soc_kw != original_soc_kw:
        print("ERROR: soc_kw was mutated (final value {}, expected {})".format(my_predbat.soc_kw, original_soc_kw))
        failed = True
    if my_predbat.soc_max != original_soc_max:
        print("ERROR: soc_max was mutated (final value {}, expected {})".format(my_predbat.soc_max, original_soc_max))
        failed = True

    if len(captured_soc) < 2:
        print("ERROR: run_prediction should have been called at least twice, got {} captures".format(len(captured_soc)))
        failed = True
    else:
        # Every call: base soc_kw/soc_max must equal the original values.
        for idx, (base_soc, base_max, _pred_soc, _pred_max) in enumerate(captured_soc):
            if base_soc != original_soc_kw:
                print("ERROR: call {}: base soc_kw was mutated to {} (expected {})".format(idx, base_soc, original_soc_kw))
                failed = True
            if base_max != original_soc_max:
                print("ERROR: call {}: base soc_max was mutated to {} (expected {})".format(idx, base_max, original_soc_max))
                failed = True

        # First run_prediction call: baseline simulation uses soc_yesterday.
        _, _, pred_soc_0, pred_max_0 = captured_soc[0]
        if pred_soc_0 != expected_soc_yesterday:
            print("ERROR: first Prediction soc_kw should be {} (soc_yesterday), got {}".format(expected_soc_yesterday, pred_soc_0))
            failed = True
        if pred_max_0 != original_soc_max:
            print("ERROR: first Prediction soc_max should be {} (unchanged), got {}".format(original_soc_max, pred_max_0))
            failed = True

        # Find the no-battery/PV run: it is the call where the Prediction was
        # constructed with soc_kw=0, soc_max=0.  It is the last distinct call
        # (after the baseline runs).  Scan from the end backwards.
        no_bat_call = None
        for idx in range(len(captured_soc) - 1, -1, -1):
            _, _, pred_soc, pred_max = captured_soc[idx]
            if pred_soc == 0 and pred_max == 0:
                no_bat_call = idx
                break

        if no_bat_call is None:
            print("ERROR: no run_prediction call found where Prediction had soc_kw=0, soc_max=0 (no-battery sim)")
            failed = True

    _restore_methods(my_predbat, original_run_pred)
    my_predbat.savings_last_updated = None
    return failed


def _make_counting_run_pred(counter_list):
    """Factory: create a run_prediction mock that increments counter_list[0] on each call."""

    def _mock(self_pb, *args, **kwargs):
        """Mock run_prediction that counts invocations and clears soc arrays."""
        counter_list[0] += 1
        self_pb.predict_soc = {}
        self_pb.predict_soc_best = {}
        self_pb.predict_metric_best = {}
        return (500, 1.0, 5.0, 0.5, 3.0, 5.0, 120, 2.0, 0, 0.0, 0)

    return _mock


def _test_soc_kw_h0_fallback(my_predbat, failed):
    """Test: calculate_yesterday does NOT return early when soc_kw_h0 HA history is
    unavailable; it falls back to soc_kwh_history (in-memory) if populated, and to
    soc_yesterday (from savings_total_soc) when both sources are absent.

    Covers the regression introduced in v8.39.4 where missing soc_kw_h0 HA history
    (possible in cost-optimised operation or after a fresh install) caused the entire
    calculate_yesterday run to be skipped every cycle, leaving savings_* entities
    stuck in 'unavailable'.
    """
    print("calculate_yesterday: Test – soc_kw_h0 fallback when HA history unavailable")
    now_utc = _setup_base(my_predbat)
    prefix = my_predbat.prefix

    # History mock that provides cost_today but NOT soc_kw_h0
    def _history_no_soc(entity_id, days=30, required=True, tracked=True):
        if entity_id == prefix + ".cost_today":
            return _make_constant_history(100.0, now_utc)
        return None  # soc_kw_h0 returns None

    # --- sub-case A: soc_kwh_history empty, soc_kw_h0 HA history missing ---
    # Ensure soc_kwh_history is empty (the default after reset)
    my_predbat.soc_kwh_history = {}

    my_predbat.get_history_wrapper = _history_no_soc
    my_predbat.step_data_history = _make_mock_step_data(my_predbat.pv_today)
    my_predbat.plan_write_debug = lambda *a, **kw: ("", {})
    my_predbat.publish_html_plan = lambda *a, **kw: ("", {})
    original_run_pred = my_predbat.run_prediction

    ran_count = [0]
    my_predbat.run_prediction = lambda *a, **kw: _make_counting_run_pred(ran_count)(my_predbat, *a, **kw)

    my_predbat.calculate_yesterday()

    if ran_count[0] == 0:
        print("ERROR: calculate_yesterday returned early (ran_count=0); should continue with fallback soc values")
        failed = True
    else:
        print("Sub-case A passed: calculate_yesterday ran {} prediction(s) despite missing soc_kw_h0 HA history".format(ran_count[0]))

    _restore_methods(my_predbat, original_run_pred)
    my_predbat.savings_last_updated = None

    # --- sub-case B: soc_kwh_history populated, soc_kw_h0 HA history missing ---
    # Populate soc_kwh_history directly (as fetch.py would have done)
    minutes_back = my_predbat.minutes_now + 1
    my_predbat.soc_kwh_history = {minutes_back: 7.5}

    my_predbat.get_history_wrapper = _history_no_soc  # still returns None for soc_kw_h0
    my_predbat.step_data_history = _make_mock_step_data(my_predbat.pv_today)
    my_predbat.plan_write_debug = lambda *a, **kw: ("", {})
    my_predbat.publish_html_plan = lambda *a, **kw: ("", {})
    original_run_pred = my_predbat.run_prediction
    ran_count_b = [0]
    my_predbat.run_prediction = lambda *a, **kw: _make_counting_run_pred(ran_count_b)(my_predbat, *a, **kw)

    my_predbat.calculate_yesterday()

    if ran_count_b[0] == 0:
        print("ERROR: calculate_yesterday returned early in sub-case B (ran_count=0)")
        failed = True
    elif not my_predbat.savings_last_updated:
        print("ERROR: sub-case B: savings_last_updated was not set after calculate_yesterday")
        failed = True
    else:
        print("Sub-case B passed: calculate_yesterday ran {} prediction(s) using in-memory soc_kwh_history".format(ran_count_b[0]))

    _restore_methods(my_predbat, original_run_pred)
    my_predbat.savings_last_updated = None
    my_predbat.soc_kwh_history = {}
    return failed


def _test_cross_charging_reconstructed_as_both_windows(my_predbat, failed):
    """Regression for PR #4466, through the real calculate_yesterday() reconstruction path.

    A whole history of "Cross-charging" status must rebuild BOTH charge windows and export
    windows for the "yesterday" plan. Before the fix the slot search tested only
    "exporting" in slot_status, and "Cross-charging" contains "charging" but not "exporting",
    so every cross-charging minute was reconstructed as charge-only and the export side was
    silently lost.

    The reconstructed windows live on self.charge_window_best/self.export_window_best only
    between the fake-window block and the restore at the end of calculate_yesterday, so they
    are captured from inside the publish_html_plan mock, which is called in that window.
    """
    print("calculate_yesterday: Test - Cross-charging history rebuilds both charge and export windows (#4466)")
    now_utc = _setup_base(my_predbat)
    prefix = my_predbat.prefix

    status_hist = _make_constant_history("Cross-charging", now_utc)

    def _history_with_cross_charging(entity_id, days=30, required=True, tracked=True):
        if entity_id == prefix + ".cost_today":
            return _make_constant_history(100.0, now_utc)
        elif entity_id == prefix + ".soc_kw_h0":
            return _make_constant_history(5.0, now_utc)
        elif entity_id == prefix + ".status":
            return status_hist
        return None

    captured = {}

    def _capture_publish_html_plan(*args, **kwargs):
        captured["charge_window_best"] = copy.deepcopy(my_predbat.charge_window_best)
        captured["export_window_best"] = copy.deepcopy(my_predbat.export_window_best)
        captured["export_limits_best"] = copy.deepcopy(my_predbat.export_limits_best)
        return ("", {})

    my_predbat.step_data_history = _make_mock_step_data(my_predbat.pv_today)
    my_predbat.get_history_wrapper = _history_with_cross_charging
    my_predbat.plan_write_debug = lambda *a, **kw: ("", {})
    my_predbat.publish_html_plan = _capture_publish_html_plan
    original_run_pred = my_predbat.run_prediction
    my_predbat.run_prediction = lambda *a, **kw: _make_mock_run_prediction([])(my_predbat, *a, **kw)

    my_predbat.calculate_yesterday()

    if "charge_window_best" not in captured:
        print("ERROR: publish_html_plan was never called - could not observe the reconstructed windows")
        failed = True
    else:
        # The charge side was already correct before the fix ("cross-charging" contains "charging").
        if not captured["charge_window_best"]:
            print("ERROR: a Cross-charging history should rebuild charge windows, got none")
            failed = True
        # The export side is what the fix restores.
        if not captured["export_window_best"]:
            print("ERROR: a Cross-charging history should rebuild export windows too, got none " "(the export half of cross-charging was dropped)")
            failed = True
        # Every rebuilt export window needs a matching limit, or the plan pairs them up wrongly.
        if len(captured["export_window_best"]) != len(captured["export_limits_best"]):
            print("ERROR: rebuilt {} export windows but {} export limits - they must stay in step".format(len(captured["export_window_best"]), len(captured["export_limits_best"])))
            failed = True
        # A window is only rebuilt if it covers real time. Asserting the list is merely non-empty
        # let a list of zero-width windows count as a fix for years - see the dedicated test below.
        empty = [window for window in captured["export_window_best"] if window["start"] >= window["end"]]
        if empty:
            print("ERROR: {} rebuilt export windows cover no time at all, e.g. {!r}".format(len(empty), empty[0]))
            failed = True

    _restore_methods(my_predbat, original_run_pred)
    my_predbat.savings_last_updated = None
    return failed


def _test_slot_status_read_at_the_right_minute(my_predbat, failed):
    """The status for a plan minute must be read from that minute, not its mirror image (#4843).

    predbat_status is keyed by minutes AGO, so the status for plan-minute (minute + slot_offset)
    lives at (minute_offset - slot_offset). The lookup used to ADD slot_offset instead, which agrees
    only at slot_offset == 15 - the slot midpoint - and reflects about it everywhere else, walking
    each slot from its latest minute to its earliest and attributing every status to the wrong
    minute.

    Exports for exactly five minutes at plan-minutes 1205-1210, deliberately off-centre in the
    1200-1230 slot. Read correctly that is found at slot_offset 5-10 and the window starts at 1200
    (offset 5 pulls the start back by 5). Read mirrored it is found at slot_offset 20-24 instead and
    the window starts at 1220 - twenty minutes after the export actually happened.
    """
    print("calculate_yesterday: Test - a slot's status is read at the matching minute, not its mirror (#4843)")
    now_utc = _setup_base(my_predbat)
    prefix = my_predbat.prefix

    # minutes_now=360 and end_record=1440, so the reconstruction covers 1800 minutes ending now and
    # plan-minute m is (1800 - m) minutes ago.
    export_from_plan_minute = 1205
    export_to_plan_minute = 1210
    start = now_utc - timedelta(minutes=1800)
    status_points = []
    for step in range(0, 1800, 5):
        exporting = export_from_plan_minute <= step < export_to_plan_minute
        stamp = start + timedelta(minutes=step)
        status_points.append({"state": "Exporting" if exporting else "Demand", "last_updated": stamp.strftime("%Y-%m-%dT%H:%M:%S+00:00"), "attributes": {"p/kWh": "0.0"}})
    status_hist = [status_points]

    def _history_with_one_export(entity_id, days=30, required=True, tracked=True):
        if entity_id == prefix + ".cost_today":
            return _make_constant_history(100.0, now_utc)
        elif entity_id == prefix + ".soc_kw_h0":
            return _make_constant_history(5.0, now_utc)
        elif entity_id == prefix + ".status":
            return status_hist
        return None

    captured = {}

    def _capture_publish_html_plan(*args, **kwargs):
        captured["export_window_best"] = copy.deepcopy(my_predbat.export_window_best)
        return ("", {})

    my_predbat.step_data_history = _make_mock_step_data(my_predbat.pv_today)
    my_predbat.get_history_wrapper = _history_with_one_export
    my_predbat.plan_write_debug = lambda *a, **kw: ("", {})
    my_predbat.publish_html_plan = _capture_publish_html_plan
    original_run_pred = my_predbat.run_prediction
    my_predbat.run_prediction = lambda *a, **kw: _make_mock_run_prediction([])(my_predbat, *a, **kw)

    my_predbat.calculate_yesterday()

    windows = captured.get("export_window_best")
    if not windows:
        print("ERROR: a five minute Exporting history should rebuild one export window, got none")
        failed = True
    elif len(windows) != 1:
        print("ERROR: expected exactly one rebuilt export window, got {}: {}".format(len(windows), windows))
        failed = True
    elif windows[0]["start"] != 1200:
        print("ERROR: export at plan-minutes {}-{} rebuilt as starting at {} - the status was read from the mirror-image minute within the slot".format(export_from_plan_minute, export_to_plan_minute, windows[0]["start"]))
        failed = True

    _restore_methods(my_predbat, original_run_pred)
    my_predbat.savings_last_updated = None
    return failed


def _test_recorded_hold_for_car_minutes(my_predbat, failed):
    """The actual-history table's car icon comes from the recorded "Hold for car" status (#5147 review).

    That table shows measured SoC, so the car icon must follow what happened rather than the model.
    calculate_yesterday() passes publish_html_plan() the plan minutes whose status was "Hold for car",
    mapped from minutes-ago the same way as the charge/export reconstruction: plan-minute m is
    (1800 - m) minutes ago here. Holds for plan-minutes 1205-1209, deliberately off-centre in its slot.
    """
    print("calculate_yesterday: Test - recorded Hold for car minutes are passed to the actual-history table (#5147)")
    now_utc = _setup_base(my_predbat)
    prefix = my_predbat.prefix

    start = now_utc - timedelta(minutes=1800)
    status_points = []
    for step in range(0, 1800, 5):
        stamp = start + timedelta(minutes=step)
        status_points.append({"state": "Hold for car" if 1205 <= step < 1210 else "Demand", "last_updated": stamp.strftime("%Y-%m-%dT%H:%M:%S+00:00"), "attributes": {"p/kWh": "0.0"}})
    status_hist = [status_points]

    def _history_with_one_hold(entity_id, days=30, required=True, tracked=True):
        """Return the recorded history calculate_yesterday() asks for, with one short Hold for car."""
        if entity_id == prefix + ".cost_today":
            return _make_constant_history(100.0, now_utc)
        elif entity_id == prefix + ".soc_kw_h0":
            return _make_constant_history(5.0, now_utc)
        elif entity_id == prefix + ".status":
            return status_hist
        return None

    captured = {}

    def _capture_publish_html_plan(*args, **kwargs):
        """Record the car_hold_minutes the actual-history table is rendered with."""
        captured["car_hold_minutes"] = kwargs.get("car_hold_minutes")
        return ("", {})

    my_predbat.step_data_history = _make_mock_step_data(my_predbat.pv_today)
    my_predbat.get_history_wrapper = _history_with_one_hold
    my_predbat.plan_write_debug = lambda *a, **kw: ("", {})
    my_predbat.publish_html_plan = _capture_publish_html_plan
    original_run_pred = my_predbat.run_prediction
    my_predbat.run_prediction = lambda *a, **kw: _make_mock_run_prediction([])(my_predbat, *a, **kw)

    my_predbat.calculate_yesterday()

    hold = captured.get("car_hold_minutes")
    if hold is None:
        print("ERROR: the actual-history table was rendered without car_hold_minutes")
        failed = True
    elif hold != set(range(1205, 1210)):
        print("ERROR: recorded Hold for car at plan-minutes 1205-1209 mapped to {}".format(sorted(hold)[:10]))
        failed = True

    _restore_methods(my_predbat, original_run_pred)
    my_predbat.savings_last_updated = None
    return failed


def _test_more_active_slot_status(my_predbat, failed):
    """Unit tests for the slot-status collapse rule (#4843).

    Statuses arrive lower-cased and must be matched exactly, not by substring - "freeze exporting"
    contains "exporting", so a substring test would rank every export sub-state as a full export.
    """
    print("calculate_yesterday: Test - more_active_slot_status ranking (#4843)")

    checks = [
        # (current, candidate, precedence, expected, why)
        ("", "freeze exporting", EXPORT_STATE_PRECEDENCE, "freeze exporting", "first status seen is always taken"),
        ("freeze exporting", "exporting", EXPORT_STATE_PRECEDENCE, "exporting", "a real export beats a freeze seen earlier"),
        ("exporting", "freeze exporting", EXPORT_STATE_PRECEDENCE, "exporting", "the #4840 case - a later freeze must not erase the export"),
        ("hold exporting", "freeze exporting", EXPORT_STATE_PRECEDENCE, "freeze exporting", "freeze beats hold"),
        ("freeze exporting", "hold exporting", EXPORT_STATE_PRECEDENCE, "freeze exporting", "hold does not beat freeze"),
        ("exporting", "exporting", EXPORT_STATE_PRECEDENCE, "exporting", "equal states keep the incumbent"),
        ("exporting", "demand", EXPORT_STATE_PRECEDENCE, "exporting", "an unranked status never wins"),
        ("freeze exporting", "cross-charging", EXPORT_STATE_PRECEDENCE, "cross-charging", "cross-charging outranks every sub-state"),
        ("cross-charging", "exporting", EXPORT_STATE_PRECEDENCE, "cross-charging", "cross-charging is not displaced by a plain export"),
        ("freeze charging", "charging", CHARGE_STATE_PRECEDENCE, "charging", "same rule applies on the charge side"),
        ("charging", "hold charging", CHARGE_STATE_PRECEDENCE, "charging", "charge side keeps the most active too"),
    ]
    for current, candidate, precedence, expected, why in checks:
        result = more_active_slot_status(current, candidate, precedence)
        if result != expected:
            print("ERROR: more_active_slot_status({!r}, {!r}) should be {!r} got {!r} - {}".format(current, candidate, expected, result, why))
            failed = True

    return failed


def _test_mixed_slot_keeps_most_active_state(my_predbat, failed):
    """Regression for #4843, through the real calculate_yesterday() reconstruction path.

    A 30-minute slot can hold more than one state - Predbat re-runs every few minutes and a manual
    override can land on any minute - but the reconstruction emits a single window for it. It used
    to assign unconditionally as it scanned, so whichever state the walk happened to visit LAST won
    and a real force export could be collapsed to a freeze, regardless of how much of the slot each
    state actually held. The cell must instead show whichever state dominated the slot's minutes.

    The history here freezes for exactly the first half of every slot and force exports for exactly
    the second - a dead-even split, so neither state dominates on minutes alone and the choice falls
    to the most-active tie-break, which favours the real export over the freeze. Every rebuilt window
    must come back as a real export target rather than a freeze, and must be marked as
    having held more than one state.
    """
    print("calculate_yesterday: Test - a slot holding two equally-sized states keeps the more active one (#4843)")
    now_utc = _setup_base(my_predbat)
    prefix = my_predbat.prefix

    # Walk back 2 days at 5-minute resolution, freezing for the first half of each half-hour slot
    # and force exporting for the second - a dead-even 15/15 split, so the tie-break decides.
    start = now_utc - timedelta(days=2)
    status_points = []
    for step in range(0, 2 * 24 * 60, 5):
        stamp = start + timedelta(minutes=step)
        state = "Freeze exporting" if (stamp.hour * 60 + stamp.minute) % 30 < 15 else "Exporting"
        status_points.append({"state": state, "last_updated": stamp.strftime("%Y-%m-%dT%H:%M:%S+00:00"), "attributes": {"p/kWh": "0.0"}})
    status_hist = [status_points]

    def _history_with_split_slots(entity_id, days=30, required=True, tracked=True):
        if entity_id == prefix + ".cost_today":
            return _make_constant_history(100.0, now_utc)
        elif entity_id == prefix + ".soc_kw_h0":
            return _make_constant_history(5.0, now_utc)
        elif entity_id == prefix + ".status":
            return status_hist
        return None

    captured = {}

    def _capture_publish_html_plan(*args, **kwargs):
        captured["export_window_best"] = copy.deepcopy(my_predbat.export_window_best)
        captured["export_limits_best"] = copy.deepcopy(my_predbat.export_limits_best)
        return ("", {})

    my_predbat.step_data_history = _make_mock_step_data(my_predbat.pv_today)
    my_predbat.get_history_wrapper = _history_with_split_slots
    my_predbat.plan_write_debug = lambda *a, **kw: ("", {})
    my_predbat.publish_html_plan = _capture_publish_html_plan
    original_run_pred = my_predbat.run_prediction
    my_predbat.run_prediction = lambda *a, **kw: _make_mock_run_prediction([])(my_predbat, *a, **kw)

    my_predbat.calculate_yesterday()

    if "export_limits_best" not in captured:
        print("ERROR: publish_html_plan was never called - could not observe the reconstructed windows")
        failed = True
    elif not captured["export_window_best"]:
        print("ERROR: an Exporting history should rebuild export windows, got none")
        failed = True
    else:
        frozen = [limit for limit in captured["export_limits_best"] if export_mode_of(limit) == EXPORT_MODE_FREEZE]
        if frozen:
            print("ERROR: {} of {} rebuilt export slots came back as freeze - on a dead-even split the tie-break should favour the real export".format(len(frozen), len(captured["export_limits_best"])))
            failed = True
        if len(captured["export_window_best"]) != len(captured["export_limits_best"]):
            print("ERROR: rebuilt {} export windows but {} export limits - they must stay in step".format(len(captured["export_window_best"]), len(captured["export_limits_best"])))
            failed = True
        unmarked = [window for window in captured["export_window_best"] if len(window.get("mixed", [])) < 2]
        if unmarked:
            print("ERROR: {} of {} rebuilt export slots held two states but were not marked as mixed".format(len(unmarked), len(captured["export_window_best"])))
            failed = True
        # A rebuilt limit has to be a real export instruction, not the bare SoC percentage this used
        # to append. A bare number still decodes through the legacy compatibility path, so every
        # mode assertion above passes either way - but only for targets below 99, where the packed
        # encoding's reserved values begin: a slot that ended at 99% would read back as a freeze and
        # one at 100% as an idle window, dropping it from the History view.
        bare = [limit for limit in captured["export_limits_best"] if not isinstance(limit, tuple)]
        if bare:
            print("ERROR: {} of {} rebuilt export limits are bare numbers rather than (mode, target, power) instructions: {!r}".format(len(bare), len(captured["export_limits_best"]), bare))
            failed = True

    _restore_methods(my_predbat, original_run_pred)
    my_predbat.savings_last_updated = None
    return failed


def _test_short_export_inside_a_freeze_slot(my_predbat, failed):
    """The reporter's own slot from #4840: freeze, a short force export, then freeze again.

    Predbat replanned five minutes into the 17:00-17:30 slot and started force exporting, and the
    reporter manually overrode it back to freeze export twelve minutes later - so the export sat in
    the middle of the slot with a freeze either side: 18 minutes of freeze against 12 of export.

    The window boundaries cannot express it - export_start_minute latches on the first state that is
    any kind of export, and "Freeze exporting" counts, so the window spans the whole slot rather than
    the twelve minutes that actually exported. And a slot carries one headline state, so
    freeze/export/freeze collapses to one. Freeze genuinely held the slot for longer, so it is the
    dominant state and the correct headline; what must not happen is the twelve minutes of export
    vanishing with no trace, so the window must still be marked as having held more than one state.

    This is a deliberate change from the slot's old headline of "export": the old rule showed
    whichever state ranked more *active*, which meant a brief force export could outrank a freeze
    that held most of the slot. The reporter's actual complaint was that the export disappeared with
    no record of it anywhere, not that freeze was shown - and that is what the "mixed" marker now
    guarantees, regardless of which state ends up as the headline.
    """
    print("calculate_yesterday: Test - a short export between two freezes in one slot (#4840)")
    now_utc = _setup_base(my_predbat)
    prefix = my_predbat.prefix

    # minutes_now=360 and end_record=1440, so plan-minute m is (1800 - m) minutes ago. Put the slot
    # at plan-minutes 1200-1230 and force export for 1205-1217, freeze exporting either side.
    slot_start = 1200
    start = now_utc - timedelta(minutes=1800)
    status_points = []
    for step in range(0, 1800, 1):
        if slot_start <= step < slot_start + 30:
            state = "Exporting" if 5 <= (step - slot_start) < 17 else "Freeze exporting"
        else:
            state = "Demand"
        stamp = start + timedelta(minutes=step)
        status_points.append({"state": state, "last_updated": stamp.strftime("%Y-%m-%dT%H:%M:%S+00:00"), "attributes": {"p/kWh": "0.0"}})
    status_hist = [status_points]

    def _history_with_short_export(entity_id, days=30, required=True, tracked=True):
        if entity_id == prefix + ".cost_today":
            return _make_constant_history(100.0, now_utc)
        elif entity_id == prefix + ".soc_kw_h0":
            return _make_constant_history(5.0, now_utc)
        elif entity_id == prefix + ".status":
            return status_hist
        return None

    captured = {}

    def _capture_publish_html_plan(*args, **kwargs):
        captured["export_window_best"] = copy.deepcopy(my_predbat.export_window_best)
        captured["export_limits_best"] = copy.deepcopy(my_predbat.export_limits_best)
        return ("", {})

    my_predbat.step_data_history = _make_mock_step_data(my_predbat.pv_today)
    my_predbat.get_history_wrapper = _history_with_short_export
    my_predbat.plan_write_debug = lambda *a, **kw: ("", {})
    my_predbat.publish_html_plan = _capture_publish_html_plan
    original_run_pred = my_predbat.run_prediction
    my_predbat.run_prediction = lambda *a, **kw: _make_mock_run_prediction([])(my_predbat, *a, **kw)

    my_predbat.calculate_yesterday()

    windows = captured.get("export_window_best")
    limits = captured.get("export_limits_best")
    if not windows:
        print("ERROR: a freeze/export/freeze slot should rebuild an export window, got none")
        failed = True
    elif len(windows) != 1:
        print("ERROR: expected exactly one rebuilt export window for the slot, got {}: {}".format(len(windows), windows))
        failed = True
    else:
        if export_mode_of(limits[0]) != EXPORT_MODE_FREEZE:
            print("ERROR: freeze held 18 of the slot's 30 minutes against 12 for export and should be the dominant headline state, got a real export target instead")
            failed = True
        if sorted(windows[0].get("mixed", [])) != ["exporting", "freeze exporting"]:
            print("ERROR: a slot holding both a freeze and a force export should be marked with both so the export is not lost, got {!r}".format(windows[0].get("mixed")))
            failed = True

    _restore_methods(my_predbat, original_run_pred)
    my_predbat.savings_last_updated = None
    return failed


def _test_full_edge_state_counts_toward_the_dominant_tally(my_predbat, failed):
    """A state occupying a full 5-minute slot edge is a real state, not edge noise (#4843 follow-up).

    calculate_yesterday() ignores a slot's first/last 5 minutes when they don't hold one state
    throughout - that guards against Predbat's reported status lagging a slot boundary by a minute or
    two while it catches up to a replan. But a status occupying the *whole* edge window is
    indistinguishable from a genuine replan landing right at the boundary, so it must still count: it
    should show up in "mixed" even when it does not dominate the slot, rather than being silently
    discarded just for sitting in the trimmed part of the scan.

    The slot here force exports for its first 5 minutes exactly, then freeze exports for the
    remaining 25 - freeze dominates on minutes, but the export must still be visible in "mixed".
    """
    print("calculate_yesterday: Test - a state holding a full slot edge counts, not just interior minutes (#4843)")
    now_utc = _setup_base(my_predbat)
    prefix = my_predbat.prefix

    slot_start = 1200
    start = now_utc - timedelta(minutes=1800)
    status_points = []
    for step in range(0, 1800, 1):
        if slot_start <= step < slot_start + 30:
            state = "Exporting" if (step - slot_start) < 5 else "Freeze exporting"
        else:
            state = "Demand"
        stamp = start + timedelta(minutes=step)
        status_points.append({"state": state, "last_updated": stamp.strftime("%Y-%m-%dT%H:%M:%S+00:00"), "attributes": {"p/kWh": "0.0"}})
    status_hist = [status_points]

    def _history_with_edge_export(entity_id, days=30, required=True, tracked=True):
        if entity_id == prefix + ".cost_today":
            return _make_constant_history(100.0, now_utc)
        elif entity_id == prefix + ".soc_kw_h0":
            return _make_constant_history(5.0, now_utc)
        elif entity_id == prefix + ".status":
            return status_hist
        return None

    captured = {}

    def _capture_publish_html_plan(*args, **kwargs):
        captured["export_window_best"] = copy.deepcopy(my_predbat.export_window_best)
        captured["export_limits_best"] = copy.deepcopy(my_predbat.export_limits_best)
        return ("", {})

    my_predbat.step_data_history = _make_mock_step_data(my_predbat.pv_today)
    my_predbat.get_history_wrapper = _history_with_edge_export
    my_predbat.plan_write_debug = lambda *a, **kw: ("", {})
    my_predbat.publish_html_plan = _capture_publish_html_plan
    original_run_pred = my_predbat.run_prediction
    my_predbat.run_prediction = lambda *a, **kw: _make_mock_run_prediction([])(my_predbat, *a, **kw)

    my_predbat.calculate_yesterday()

    windows = captured.get("export_window_best")
    limits = captured.get("export_limits_best")
    if not windows:
        print("ERROR: an export that fully occupies the slot's first 5 minutes should still rebuild an export window, got none")
        failed = True
    elif export_mode_of(limits[0]) != EXPORT_MODE_FREEZE:
        print("ERROR: freeze held 25 of the slot's 30 minutes and should be the dominant headline state")
        failed = True
    elif sorted(windows[0].get("mixed", [])) != ["exporting", "freeze exporting"]:
        print("ERROR: the 5 minutes of real export at the slot edge should still show up in mixed, got {!r}".format(windows[0].get("mixed")))
        failed = True

    _restore_methods(my_predbat, original_run_pred)
    my_predbat.savings_last_updated = None
    return failed


def _test_brief_edge_blip_is_not_counted(my_predbat, failed):
    """A one-minute status blip at a slot's edge must not be treated as a real state (#4843 follow-up).

    Only the slot's very first minute briefly reports "Exporting" - a leftover echo of the previous
    slot's status before Predbat's real status for this slot, "Charging", takes over. That single
    minute does not hold the whole first-5-minutes edge window, so it must be discarded as noise
    rather than spawning a spurious export window or appearing in the charge window's "mixed" list.
    """
    print("calculate_yesterday: Test - a one-minute status blip at a slot edge is discarded, not counted (#4843)")
    now_utc = _setup_base(my_predbat)
    prefix = my_predbat.prefix

    slot_start = 1200
    start = now_utc - timedelta(minutes=1800)
    status_points = []
    for step in range(0, 1800, 1):
        if slot_start <= step < slot_start + 30:
            state = "Exporting" if step == slot_start else "Charging"
        else:
            state = "Demand"
        stamp = start + timedelta(minutes=step)
        status_points.append({"state": state, "last_updated": stamp.strftime("%Y-%m-%dT%H:%M:%S+00:00"), "attributes": {"p/kWh": "0.0"}})
    status_hist = [status_points]

    def _history_with_edge_blip(entity_id, days=30, required=True, tracked=True):
        if entity_id == prefix + ".cost_today":
            return _make_constant_history(100.0, now_utc)
        elif entity_id == prefix + ".soc_kw_h0":
            return _make_constant_history(5.0, now_utc)
        elif entity_id == prefix + ".status":
            return status_hist
        return None

    captured = {}

    def _capture_publish_html_plan(*args, **kwargs):
        captured["export_window_best"] = copy.deepcopy(my_predbat.export_window_best)
        captured["charge_window_best"] = copy.deepcopy(my_predbat.charge_window_best)
        return ("", {})

    my_predbat.step_data_history = _make_mock_step_data(my_predbat.pv_today)
    my_predbat.get_history_wrapper = _history_with_edge_blip
    my_predbat.plan_write_debug = lambda *a, **kw: ("", {})
    my_predbat.publish_html_plan = _capture_publish_html_plan
    original_run_pred = my_predbat.run_prediction
    my_predbat.run_prediction = lambda *a, **kw: _make_mock_run_prediction([])(my_predbat, *a, **kw)

    my_predbat.calculate_yesterday()

    export_windows = captured.get("export_window_best") or []
    charge_windows = captured.get("charge_window_best") or []
    if export_windows:
        print("ERROR: a one-minute Exporting blip at the slot edge should not rebuild an export window, got {}".format(export_windows))
        failed = True
    if not charge_windows:
        print("ERROR: the slot should still rebuild a charge window from its 29 Charging minutes, got none")
        failed = True
    elif charge_windows[0].get("mixed"):
        print("ERROR: the one-minute blip should not appear in the charge window's mixed list, got {!r}".format(charge_windows[0].get("mixed")))
        failed = True

    _restore_methods(my_predbat, original_run_pred)
    my_predbat.savings_last_updated = None
    return failed


def _test_edge_only_state_still_gets_real_window_bounds(my_predbat, failed):
    """A state that holds a slot edge and nothing else must still get real window bounds (#4872).

    The dominant-state tally trusts a slot's first/last 5 minutes when they hold one state
    throughout, but the scan that works out where the window starts and ends only ever walked the
    slot's interior minutes. A state living *only* in a trusted edge was therefore counted by the
    tally - producing a charge or export window - while the scan never saw it, so the window was
    appended with start/end still None. in_charge_window() then compared an int against None:

        TypeError: '>=' not supported between instances of 'int' and 'NoneType'

    which took down the whole update_pred() cycle, not just the History view. Both edges are
    covered here: one slot charges for exactly its first 5 minutes, a later one exports for exactly
    its last 5 minutes, and each must be rebuilt with bounds that lie inside its own slot.
    """
    print("calculate_yesterday: Test - a state holding only a slot edge still gets real window bounds (#4872)")
    now_utc = _setup_base(my_predbat)
    prefix = my_predbat.prefix

    charge_slot_start = 1200
    export_slot_start = 1260
    start = now_utc - timedelta(minutes=1800)
    status_points = []
    for step in range(0, 1800, 1):
        state = "Demand"
        if charge_slot_start <= step < charge_slot_start + 5:
            state = "Charging"
        elif export_slot_start + 25 <= step < export_slot_start + 30:
            state = "Exporting"
        stamp = start + timedelta(minutes=step)
        status_points.append({"state": state, "last_updated": stamp.strftime("%Y-%m-%dT%H:%M:%S+00:00"), "attributes": {"p/kWh": "0.0"}})
    status_hist = [status_points]

    def _history_with_edge_only_states(entity_id, days=30, required=True, tracked=True):
        if entity_id == prefix + ".cost_today":
            return _make_constant_history(100.0, now_utc)
        elif entity_id == prefix + ".soc_kw_h0":
            return _make_constant_history(5.0, now_utc)
        elif entity_id == prefix + ".status":
            return status_hist
        return None

    captured = {}

    def _capture_publish_html_plan(*args, **kwargs):
        captured["charge_window_best"] = copy.deepcopy(my_predbat.charge_window_best)
        captured["export_window_best"] = copy.deepcopy(my_predbat.export_window_best)
        return ("", {})

    my_predbat.step_data_history = _make_mock_step_data(my_predbat.pv_today)
    my_predbat.get_history_wrapper = _history_with_edge_only_states
    my_predbat.plan_write_debug = lambda *a, **kw: ("", {})
    my_predbat.publish_html_plan = _capture_publish_html_plan
    original_run_pred = my_predbat.run_prediction
    my_predbat.run_prediction = lambda *a, **kw: _make_mock_run_prediction([])(my_predbat, *a, **kw)

    my_predbat.calculate_yesterday()

    for label, windows, slot_start in (
        ("charge", captured.get("charge_window_best") or [], charge_slot_start),
        ("export", captured.get("export_window_best") or [], export_slot_start),
    ):
        if len(windows) != 1:
            print("ERROR: a state holding a full slot edge should rebuild exactly one {} window, got {}".format(label, windows))
            failed = True
            continue
        window = windows[0]
        if window["start"] is None or window["end"] is None:
            print("ERROR: the {} window was rebuilt with unset bounds {!r}, which crashes in_charge_window()".format(label, window))
            failed = True
        elif not (window["start"] < window["end"]):
            print("ERROR: the {} window bounds are not ordered: {!r}".format(label, window))
            failed = True

    # The bounds must also survive the real in_charge_window()/in_window scan rather than merely
    # being non-None, since that is where the reported crash landed.
    charge_windows = captured.get("charge_window_best") or []
    if charge_windows and charge_windows[0]["start"] is not None:
        if my_predbat.in_charge_window(charge_windows[0:1], charge_windows[0]["start"]) != 0:
            print("ERROR: the rebuilt charge window does not contain its own start minute: {!r}".format(charge_windows[0]))
            failed = True

    _restore_methods(my_predbat, original_run_pred)
    my_predbat.savings_last_updated = None
    return failed


def _test_cross_charging_export_window_covers_the_slot(my_predbat, failed):
    """A cross-charging slot's export window must cover the slot, not collapse to zero width (#4466).

    Cross-charging charges and exports at the same time, so calculate_yesterday() detects both sides
    at the same minute of the slot. The charge/export handoff - "whichever side starts second ends
    the one that started first" - then closed the export window at its own start minute, giving
    {"start": N, "end": N}. Such a window is in the list but covers no time: in_charge_window()'s
    "start <= minute < end" can never be true for it, so it renders as nothing and contributes
    nothing to the simulated cost. The export half of cross-charging was therefore still missing from
    the History view even after #4466 restored it to the list, because
    _test_cross_charging_reconstructed_as_both_windows only asserted the list was non-empty.

    Starting at the same minute is an overlap, not a handoff: both sides must run the whole slot.
    """
    print("calculate_yesterday: Test - a Cross-charging slot's export window covers the whole slot (#4466)")
    now_utc = _setup_base(my_predbat)
    prefix = my_predbat.prefix

    status_hist = _make_constant_history("Cross-charging", now_utc)

    def _history_with_cross_charging(entity_id, days=30, required=True, tracked=True):
        if entity_id == prefix + ".cost_today":
            return _make_constant_history(100.0, now_utc)
        elif entity_id == prefix + ".soc_kw_h0":
            return _make_constant_history(5.0, now_utc)
        elif entity_id == prefix + ".status":
            return status_hist
        return None

    captured = {}

    def _capture_publish_html_plan(*args, **kwargs):
        captured["charge_window_best"] = copy.deepcopy(my_predbat.charge_window_best)
        captured["export_window_best"] = copy.deepcopy(my_predbat.export_window_best)
        return ("", {})

    my_predbat.step_data_history = _make_mock_step_data(my_predbat.pv_today)
    my_predbat.get_history_wrapper = _history_with_cross_charging
    my_predbat.plan_write_debug = lambda *a, **kw: ("", {})
    my_predbat.publish_html_plan = _capture_publish_html_plan
    original_run_pred = my_predbat.run_prediction
    my_predbat.run_prediction = lambda *a, **kw: _make_mock_run_prediction([])(my_predbat, *a, **kw)

    my_predbat.calculate_yesterday()

    export_windows = captured.get("export_window_best") or []
    charge_windows = captured.get("charge_window_best") or []
    interval = my_predbat.plan_interval_minutes

    if not export_windows:
        print("ERROR: a Cross-charging history should rebuild export windows, got none")
        failed = True
    else:
        # Cross-charging holds every minute, so each side should cover a full slot, and the two
        # sides should line up with each other rather than one being a sliver of the other.
        wrong = [window for window in export_windows if (window["end"] - window["start"]) != interval]
        if wrong:
            print("ERROR: {} of {} Cross-charging export windows do not cover their whole {}-minute slot, e.g. {!r}".format(len(wrong), len(export_windows), interval, wrong[0]))
            failed = True
        if charge_windows and export_windows[0] != charge_windows[0]:
            print("ERROR: Cross-charging runs both sides over the same minutes, but the first export window {!r} does not match the first charge window {!r}".format(export_windows[0], charge_windows[0]))
            failed = True

    # A zero-width window is invisible to the scan that renders the plan, which is what made the
    # missing export half so hard to spot - check through the real lookup, not just the bounds.
    if export_windows:
        window = export_windows[0]
        if my_predbat.in_charge_window(export_windows[0:1], window["start"]) != 0:
            print("ERROR: the rebuilt Cross-charging export window {!r} is invisible to in_charge_window()".format(window))
            failed = True

    _restore_methods(my_predbat, original_run_pred)
    my_predbat.savings_last_updated = None
    return failed


def _test_missing_cost_today_history(my_predbat, failed):
    """Test: no recorded history for predbat.cost_today (issue #4583).

    Everything calculate_yesterday computes is anchored on yesterday's recorded cost, so when Home
    Assistant has no history for predbat.cost_today it must give up *before* the expensive
    step_data_history()/rate-scan work rather than after it, and must not repeat that work - and its
    warning - on every 10 minute cycle. The reporter's 30 hour log carried 188 copies of it.
    """
    print("calculate_yesterday: Test - missing cost_today history bails out early and throttles")
    now_utc = _setup_base(my_predbat)

    step_calls = []
    original_run_pred = my_predbat.run_prediction

    def _counting_step_data(*args, **kwargs):
        """Record that the yesterday step data was built, which shouldn't happen here."""
        step_calls.append(args)
        return {}

    history_calls = []

    def _no_history(entity_id, days=30, required=True, tracked=True):
        """Mimic Home Assistant recording none of the predbat.* entities."""
        history_calls.append(entity_id)
        return None

    my_predbat.step_data_history = _counting_step_data
    my_predbat.get_history_wrapper = _no_history
    my_predbat.savings_last_updated = None
    # 06:05, the first run counting towards the 06:05-06:35 history slot
    my_predbat.now_utc = now_utc + timedelta(minutes=5)

    my_predbat.calculate_yesterday()

    if step_calls:
        print("ERROR: calculate_yesterday built the yesterday step data {} times with no cost_today history to use it with".format(len(step_calls)))
        failed = True

    if my_predbat.savings_last_updated is None:
        print("ERROR: calculate_yesterday did not record the attempt, so it will redo this work every cycle")
        failed = True

    # A second call ten minutes later, in the same slot, must early-exit rather than fetching and warning all over again
    history_calls.clear()
    my_predbat.now_utc = now_utc + timedelta(minutes=15)

    my_predbat.calculate_yesterday()

    if history_calls:
        print("ERROR: calculate_yesterday retried within the same slot, fetching {}".format(history_calls))
        failed = True

    my_predbat.now_utc = now_utc
    _restore_methods(my_predbat, original_run_pred)
    my_predbat.savings_last_updated = None
    return failed


def _test_carbon_yesterday(my_predbat, failed):
    """Test: with carbon_enable on, carbon_yesterday is read back from predbat.carbon_today's
    own history (#2830) the same way cost_yesterday reads predbat.cost_today, and published as
    predbat.carbon_yesterday. With carbon_enable off, neither is computed nor published."""
    print("calculate_yesterday: Test - carbon_yesterday read back from carbon_today history")
    now_utc = _setup_base(my_predbat)
    my_predbat.carbon_enable = True

    carbon_hist = _make_constant_history(456.0, now_utc)
    base_history = _make_history_mock(my_predbat, now_utc, cost_value=100.0, soc_value=5.0)

    def _get_history_wrapper(entity_id, days=30, required=True, tracked=True):
        if entity_id == my_predbat.prefix + ".carbon_today":
            return carbon_hist
        return base_history(entity_id, days=days, required=required, tracked=tracked)

    captured_load, original_run_pred = _apply_mocks(my_predbat, now_utc, cost_value=100.0, soc_value=5.0)
    my_predbat.get_history_wrapper = _get_history_wrapper

    my_predbat.calculate_yesterday()

    if my_predbat.carbon_yesterday != 456.0:
        print("ERROR: carbon_yesterday should be 456.0, got {}".format(my_predbat.carbon_yesterday))
        failed = True

    entity_id = my_predbat.prefix + ".carbon_yesterday"
    state = my_predbat.get_state_wrapper(entity_id)
    if state != 456.0:
        print("ERROR: entity {} should be 456.0, got {}".format(entity_id, state))
        failed = True

    _restore_methods(my_predbat, original_run_pred)
    my_predbat.savings_last_updated = None
    my_predbat.ha_interface.dummy_items.pop(entity_id, None)

    # Now with carbon_enable off - carbon_yesterday must not be recomputed from the (still
    # present) mock history, and the entity must not be published.
    my_predbat.carbon_enable = False
    my_predbat.carbon_yesterday = 0.0
    captured_load, original_run_pred = _apply_mocks(my_predbat, now_utc, cost_value=100.0, soc_value=5.0)
    my_predbat.get_history_wrapper = _get_history_wrapper

    my_predbat.calculate_yesterday()

    if my_predbat.carbon_yesterday != 0.0:
        print("ERROR: carbon_yesterday should stay 0.0 with carbon_enable off, got {}".format(my_predbat.carbon_yesterday))
        failed = True
    if my_predbat.get_state_wrapper(entity_id) is not None:
        print("ERROR: entity {} should not be published with carbon_enable off".format(entity_id))
        failed = True

    _restore_methods(my_predbat, original_run_pred)
    my_predbat.savings_last_updated = None
    return failed


def _test_clock_change_reads_yesterday_final_value(my_predbat, failed):
    """GH#5760: on a clock-change day cost_yesterday is read at yesterday's last minute, not an hour off it.

    minute_data() keys history by real elapsed time while minutes_now counts wall-clock minutes, so the two differ by the
    change. Autumn: the lookup used to land an hour into today and publish today's early cost as yesterday's. Spring: it
    landed an hour before yesterday ended and dropped yesterday's last write. now_utc, midnight_utc and minutes_now are
    built as update_time() builds them, from a Europe/London clock.
    """
    print("calculate_yesterday: Test - cost_yesterday read at yesterday's final minute on a clock-change day (GH#5760)")
    london = pytz.timezone("Europe/London")
    local_tz_before = my_predbat.local_tz
    my_predbat.local_tz = london
    entity_id = my_predbat.prefix + ".cost_yesterday"

    def _stamp(when_utc):
        """Format a UTC time as Home Assistant history stamps it."""
        return when_utc.strftime("%Y-%m-%dT%H:%M:%S+00:00")

    cases = [
        # (label, wall-clock now in London, [(UTC time, cost_today value)], expected yesterday, the value the wall-clock lookup read)
        # Autumn 2026: clocks go back at 02:00 BST. Yesterday ended 1087.25 at 23:59 BST (22:59 UTC); at 00:59 BST today read 47.47
        ("autumn", datetime(2026, 10, 25, 2, 0), [(datetime(2026, 10, 24, 12, 0), 500.0), (datetime(2026, 10, 24, 22, 59), 1087.25), (datetime(2026, 10, 24, 23, 0), 10.0), (datetime(2026, 10, 24, 23, 59), 47.47)], 1087.25, 47.47),
        # Spring 2027: clocks go forward at 01:00 GMT. Yesterday's last write was 910.0 at 23:30 GMT; at 22:59 GMT it read 900.0
        ("spring", datetime(2027, 3, 28, 3, 0), [(datetime(2027, 3, 27, 12, 0), 500.0), (datetime(2027, 3, 27, 22, 59), 900.0), (datetime(2027, 3, 27, 23, 30), 910.0), (datetime(2027, 3, 28, 0, 0), 5.0)], 910.0, 900.0),
    ]
    # A History cost row and what it reads on the view's axis (the read is 4 minutes into the row). Autumn: the axis starts at
    # 00:00 UTC on the 24th, so row 1379 is 22:59 UTC and reads 23:03, after the 23:00 UTC midnight reset (10.0; shifted by the
    # correction it would read 22:03, 500.0). Spring: the axis starts at 23:00 UTC on the 26th, so row 1379 is 21:59 UTC on
    # the 27th and reads 22:03 (500.0; shifted it would read 23:03, 900.0). The spring view's first hour is the 26th's last, and
    # with no history before 12:00 on the 27th the 26th reads 500.0 too: its total is carried across the 27th's midnight at row
    # 60, so every later spring row reads 500.0 more
    axis_checks = [(1379, 10.0), (1379, 1000.0)]
    # And where yesterday's total starts being added (cost_today resets at local midnight, row 1440 + the change): autumn row
    # 1380 is 23:00 UTC, local midnight, and is pinned to yesterday's total 1087.25 (today's running total is 0 at its midnight);
    # spring row 1440 is still yesterday (23:00 UTC on the 27th, reading 900.0 with nothing added) and row 1500 is local midnight (910.0)
    midnight_checks = [[(1380, 1087.25)], [(1440, 1400.0), (1500, 1410.0)]]
    try:
        for (label, wall_now, points, expected, wrong), (axis_row, axis_value), midnight_rows in zip(cases, axis_checks, midnight_checks):
            now_utc_base = _setup_base(my_predbat)
            now_local = london.normalize(london.localize(wall_now))
            my_predbat.now_utc = now_local
            my_predbat.midnight_utc = now_local.replace(hour=0, minute=0, second=0, microsecond=0)
            my_predbat.minutes_now = int((now_local - my_predbat.midnight_utc).total_seconds() / 60)
            history = [[{"state": str(value), "last_updated": _stamp(when), "attributes": {"p/kWh": "0.0"}} for when, value in points]]
            base_history = _make_history_mock(my_predbat, now_local)

            def _get_history_wrapper(entity_id, days=30, required=True, tracked=True, history=history, base_history=base_history):
                """Return the canned history for the entity under test."""
                if entity_id == my_predbat.prefix + ".cost_today":
                    return history
                return base_history(entity_id, days=days, required=required, tracked=tracked)

            captured_load, original_run_pred = _apply_mocks(my_predbat, now_local)
            my_predbat.get_history_wrapper = _get_history_wrapper
            replayed = {}
            my_predbat.replay_history_day = lambda **kw: (replayed.update(kw), ("", {}))[1]
            my_predbat.calculate_yesterday()
            my_predbat.__dict__.pop("replay_history_day", None)
            state = my_predbat.get_state_wrapper(entity_id)
            # The History view's cost array stays on its own wall-clock axis (row m is midnight_utc - 1 day + m), aligned with the
            # load, rates and status rows: only the yesterday total takes the clock-change correction
            cost_array = replayed.get("cost_array", {})
            if cost_array.get(axis_row) != axis_value:
                print("ERROR: {} clock change: History cost row {} should read {} (on the view's own axis), got {}".format(label, axis_row, axis_value, cost_array.get(axis_row)))
                failed = True
            if state != expected:
                print("ERROR: {} clock change: cost_yesterday should be {} (yesterday's final value), got {}{}".format(label, expected, state, " - the wall-clock lookup's value" if state == wrong else ""))
                failed = True
            for row, row_value in midnight_rows:
                if cost_array.get(row) != row_value:
                    print("ERROR: {} clock change: History cost row {} should read {} (yesterday's total added from local midnight's row), got {}".format(label, row, row_value, cost_array.get(row)))
                    failed = True
            _restore_methods(my_predbat, original_run_pred)
            my_predbat.savings_last_updated = None
            my_predbat.ha_interface.dummy_items.pop(entity_id, None)
            my_predbat.now_utc = now_utc_base

        # No clock change since midnight: no correction
        _setup_base(my_predbat)
        my_predbat.now_utc = london.localize(datetime(2026, 10, 26, 2, 0))
        if my_predbat.clock_change_minutes_today() != 0:
            print("ERROR: clock_change_minutes_today should be 0 on a day without a change, got {}".format(my_predbat.clock_change_minutes_today()))
            failed = True
        for wall, expected_change in ((datetime(2026, 10, 25, 2, 0), -60), (datetime(2026, 10, 25, 0, 30), 0), (datetime(2027, 3, 28, 3, 0), 60), (datetime(2027, 3, 28, 0, 30), 0)):
            my_predbat.now_utc = london.normalize(london.localize(wall))
            if my_predbat.clock_change_minutes_today() != expected_change:
                print("ERROR: clock_change_minutes_today at {} should be {}, got {}".format(my_predbat.now_utc, expected_change, my_predbat.clock_change_minutes_today()))
                failed = True

    finally:
        my_predbat.local_tz = local_tz_before
        my_predbat.__dict__.pop("replay_history_day", None)
    _setup_base(my_predbat)
    return failed


def _test_yesterday_slot_is_exporting(my_predbat, failed):
    """Test: yesterday_slot_is_exporting() recognises Cross-charging as export activity.

    Regression for PR #4466: the "yesterday" plan reconstruction classified a historical
    predbat.status slot as exporting purely via "exporting" in slot_status. "Cross-charging"
    contains "charging" but not "exporting", so a genuine cross-charging slot was silently
    dropped from the export side, only ever showing up as a charge window.
    """
    print("calculate_yesterday: Test - yesterday_slot_is_exporting recognises Cross-charging")

    cases = [
        ("exporting", True),
        ("freeze exporting", True),
        ("cross-charging", True),
        ("charging", False),
        ("freeze charging", False),
        ("demand", False),
        ("hold for car", False),
    ]
    for slot_status, expected in cases:
        result = yesterday_slot_is_exporting(slot_status)
        if result != expected:
            print("ERROR: yesterday_slot_is_exporting({!r}) should be {}, got {}".format(slot_status, expected, result))
            failed = True

    return failed


def _test_split_status_warning(my_predbat, failed):
    """Test: split_status_warning() keeps real states and blanks out warnings and errors.

    A warning pinned on the status sensor was read by substring: "car_charging_soc" contains
    "charging", so a day of force exports was rebuilt as charge holds.
    """
    print("calculate_yesterday: Test - split_status_warning drops warnings and errors, keeps real states")

    cases = [
        ("Exporting", "Exporting"),
        ("Hold charging", "Hold charging"),
        ("Freeze exporting", "Freeze exporting"),
        ("Demand", "Demand"),
        ("Warn: Return bad float value unavailable from car_charging_soc", ""),
        ("Warn: Inverter 0 set_charge_window: No entity_id for charge_start_time to write 00:00", ""),
        ("Error: Inverter 0 unable to read Export window - no source is configured", ""),
        ("Error: Complete run status Exporting with component errors: gecloud", "Exporting"),
        ("Error: Complete run status Hold charging with component errors: fox", "Hold charging"),
        ("Warn: Return bad float value unavailable from car_charging_soc [Exporting]", "Exporting"),
        ("Error: Inverter 0 unable to read Export window [Freeze exporting, Hold for car]", "Freeze exporting, Hold for car"),
        ("Warn - Unable to fetch data from sensor.outdoor_temperature", ""),
        ("Warn - Unable to fetch data from sensor.outdoor_temperature [Exporting]", "Exporting"),
        # The run's state can carry brackets of its own, so the suffix is matched by balance
        ("Warn: Return bad float value unavailable from car_charging_soc [Demand [Freeze exporting]]", "Demand [Freeze exporting]"),
        ("Warn: Return bad float value unavailable from car_charging_soc [Charging [Alert]]", "Charging [Alert]"),
        # A warning that ends in brackets of its own, with no state after it, has no state
        ("Warn: Bad windows [1, 2]", ""),
        ("Warn: Unknown entities ['sensor.a', 'sensor.b']", ""),
        ("Error: Some components failed to start (phase 1)", ""),
        ("Warn: Bad windows [1, 2] [Hold charging]", "Hold charging"),
        # An unbalanced tail is not a state either
        ("Warn: truncated text ]", ""),
    ]
    for status, expected in cases:
        result = split_status_warning(status)[0]
        if result != expected:
            print("ERROR: split_status_warning({!r}) state should be {!r}, got {!r}".format(status, expected, result))
            failed = True

    # The warning half is what flags the History slot, so every form must hand one back
    warning_cases = [
        ("Exporting", ""),
        ("Warn - Unable to fetch data from sensor.outdoor_temperature", "Warn - Unable to fetch data from sensor.outdoor_temperature"),
        ("Warn - Unable to fetch data from sensor.outdoor_temperature [Exporting]", "Warn - Unable to fetch data from sensor.outdoor_temperature"),
        ("Warn: Return bad float value unavailable from car_charging_soc [Exporting]", "Warn: Return bad float value unavailable from car_charging_soc"),
        ("Warn: Return bad float value unavailable from car_charging_soc [Demand [Freeze exporting]]", "Warn: Return bad float value unavailable from car_charging_soc"),
        # Brackets that are not a state stay part of the warning
        ("Warn: Bad windows [1, 2]", "Warn: Bad windows [1, 2]"),
        ("Warn: Bad windows [1, 2] [Hold charging]", "Warn: Bad windows [1, 2]"),
    ]
    for status, expected in warning_cases:
        result = split_status_warning(status)[1]
        if result != expected:
            print("ERROR: split_status_warning({!r}) warning should be {!r}, got {!r}".format(status, expected, result))
            failed = True

    # Every run state execute.py can write must come back out from behind a warning, or History shows
    # those slots as no state while the warning lasts. A RUN_STATE_* name missing from RUN_STATE_NAMES
    # is the drift this catches; the qualified forms are the ones execute.py builds from the names.
    run_states = [value for key, value in vars(const).items() if key.startswith("RUN_STATE_") and key != "RUN_STATE_NAMES"]
    qualified = [
        const.RUN_STATE_DEMAND + " (Holiday)",
        const.RUN_STATE_READ_ONLY + " (Axle)",
        const.RUN_STATE_DEMAND + " [" + const.RUN_STATE_FREEZE_EXPORTING + "]",
        const.RUN_STATE_FREEZE_EXPORTING + ", " + const.RUN_STATE_HOLD_FOR_CAR,
        const.RUN_STATE_CHARGING + ", " + const.RUN_STATE_HOLD_FOR_IBOOST,
        const.RUN_STATE_CHARGING + " [Alert]",
    ]
    for run_state in run_states + qualified:
        status = "Warn: Return bad float value unavailable from car_charging_soc [" + run_state + "]"
        result = split_status_warning(status)[0]
        if result != run_state:
            print("ERROR: run state {!r} behind a warning should read back as itself, got {!r} - is it in RUN_STATE_NAMES?".format(run_state, result))
            failed = True

    return failed


def _reconstruct_windows_from_status(my_predbat, status_for_stamp):
    """Run calculate_yesterday() against a predbat.status history built by status_for_stamp and
    return the charge and export windows it hands to publish_html_plan().

    status_for_stamp(stamp) returns a list of (seconds_offset, state) points for the 5-minute cycle
    starting at stamp.
    """
    now_utc = _setup_base(my_predbat)
    prefix = my_predbat.prefix

    start = now_utc - timedelta(days=2)
    status_points = []
    for step in range(0, 2 * 24 * 60, 5):
        stamp = start + timedelta(minutes=step)
        for seconds_offset, state in status_for_stamp(stamp):
            point_time = stamp + timedelta(seconds=seconds_offset)
            status_points.append({"state": state, "last_updated": point_time.strftime("%Y-%m-%dT%H:%M:%S+00:00"), "attributes": {"p/kWh": "0.0"}})
    status_hist = [status_points]

    def _history_with_status(entity_id, days=30, required=True, tracked=True):
        if entity_id == prefix + ".cost_today":
            return _make_constant_history(100.0, now_utc)
        elif entity_id == prefix + ".soc_kw_h0":
            return _make_constant_history(5.0, now_utc)
        elif entity_id == prefix + ".status":
            return status_hist
        return None

    captured = {}

    def _capture_publish_html_plan(*args, **kwargs):
        captured["charge_window_best"] = copy.deepcopy(my_predbat.charge_window_best)
        captured["export_window_best"] = copy.deepcopy(my_predbat.export_window_best)
        captured["export_limits_best"] = copy.deepcopy(my_predbat.export_limits_best)
        captured["status_warnings"] = kwargs.get("status_warnings")
        return ("", {})

    my_predbat.step_data_history = _make_mock_step_data(my_predbat.pv_today)
    my_predbat.get_history_wrapper = _history_with_status
    my_predbat.plan_write_debug = lambda *a, **kw: ("", {})
    my_predbat.publish_html_plan = _capture_publish_html_plan
    original_run_pred = my_predbat.run_prediction
    my_predbat.run_prediction = lambda *a, **kw: _make_mock_run_prediction([])(my_predbat, *a, **kw)

    my_predbat.calculate_yesterday()

    _restore_methods(my_predbat, original_run_pred)
    my_predbat.savings_last_updated = None
    return captured


def _test_warning_status_is_not_a_charge_state(my_predbat, failed):
    """A warning pinned on predbat.status must not be rebuilt as a charge window.

    A car integration logged out, so car_charging_soc read "unavailable" and every cycle recorded
    "Warn: Return bad float value unavailable from car_charging_soc" with had_errors, which pins the
    warning on the status sensor for the whole run. The History view then showed a day of force
    exports as HoldChrg, because the reconstruction matched "charging" inside "car_charging_soc".
    """
    print("calculate_yesterday: Test - a pinned car_charging_soc warning is not rebuilt as charging")
    warning = "Warn: Return bad float value unavailable from car_charging_soc"

    # The warning holds the sensor for the whole day, as it does when it recurs every cycle
    captured = _reconstruct_windows_from_status(my_predbat, lambda stamp: [(0, warning)])
    if "charge_window_best" not in captured:
        print("ERROR: publish_html_plan was never called - could not observe the reconstructed windows")
        return True
    if captured["charge_window_best"]:
        print("ERROR: a pinned warning should rebuild no charge windows, got {}".format(len(captured["charge_window_best"])))
        failed = True

    # A warning at the top of each cycle that the real status then replaces - the export must survive
    captured = _reconstruct_windows_from_status(my_predbat, lambda stamp: [(0, warning), (60, "Exporting")])
    if captured.get("charge_window_best"):
        print("ERROR: a transient warning before each Exporting cycle rebuilt {} charge windows, expected none".format(len(captured["charge_window_best"])))
        failed = True
    if not captured.get("export_window_best"):
        print("ERROR: a transient warning before each Exporting cycle should still rebuild export windows, got none")
        failed = True

    # A run records its state after the warning - the state is rebuilt, the warning flagged
    captured = _reconstruct_windows_from_status(my_predbat, lambda stamp: [(0, warning + " [Exporting]")])
    if captured.get("charge_window_best"):
        print("ERROR: 'Warn: ... [Exporting]' rebuilt {} charge windows, expected none".format(len(captured["charge_window_best"])))
        failed = True
    if not captured.get("export_window_best"):
        print("ERROR: 'Warn: ... [Exporting]' should rebuild export windows, got none")
        failed = True
    elif any(export_mode_of(limit) == EXPORT_MODE_FREEZE for limit in captured["export_limits_best"]):
        print("ERROR: 'Warn: ... [Exporting]' should rebuild force exports, not freezes")
        failed = True
    if not captured.get("status_warnings") or set(captured["status_warnings"].values()) != {warning}:
        print("ERROR: the warning should be passed on to flag the slots, got {}".format(captured.get("status_warnings") and set(captured["status_warnings"].values())))
        failed = True

    # The real sequence in a cycle: the bare warning mid-run, then the state added after it
    captured = _reconstruct_windows_from_status(my_predbat, lambda stamp: [(0, warning), (8, warning + " [Exporting]")])
    if captured.get("charge_window_best") or not captured.get("export_window_best"):
        print("ERROR: a bare warning followed by 'Warn: ... [Exporting]' should rebuild exports only, got {} charge and {} export windows".format(len(captured.get("charge_window_best") or []), len(captured.get("export_window_best") or [])))
        failed = True

    # A freeze export under a warning stays a freeze - the exact state survives, not just its side
    captured = _reconstruct_windows_from_status(my_predbat, lambda stamp: [(0, warning + " [Freeze exporting]")])
    if not captured.get("export_limits_best") or any(export_mode_of(limit) != EXPORT_MODE_FREEZE for limit in captured["export_limits_best"]):
        print("ERROR: 'Warn: ... [Freeze exporting]' should rebuild freeze exports only")
        failed = True

    # A bare warning (no state after it - nothing executed) is still flagged
    captured = _reconstruct_windows_from_status(my_predbat, lambda stamp: [(0, warning)])
    if not captured.get("status_warnings"):
        print("ERROR: a bare warning should still flag its slots")
        failed = True

    # The flag lands on the plan minutes the warning covered, and no others. _setup_base fixes now at
    # 2024-10-04 06:00 UTC, so plan minute 0 is yesterday midnight; flag yesterday 16:00-17:00 only.
    plan_start = datetime(2024, 10, 3, 0, 0, 0, tzinfo=pytz.utc)
    warning_start, warning_end = 16 * 60, 17 * 60

    def _warning_for_one_hour(stamp):
        plan_minute = int((stamp - plan_start).total_seconds() // 60)
        if warning_start <= plan_minute < warning_end:
            return [(0, warning + " [Exporting]")]
        return [(0, "Exporting")]

    captured = _reconstruct_windows_from_status(my_predbat, _warning_for_one_hour)
    flagged = set((captured.get("status_warnings") or {}).keys())
    if flagged != set(range(warning_start, warning_end)):
        print("ERROR: the warning should flag plan minutes {}-{} exactly, got {} minutes from {} to {}".format(warning_start, warning_end - 1, len(flagged), min(flagged) if flagged else None, max(flagged) if flagged else None))
        failed = True

    # A warning that lags two minutes into the next slot, under the previous slot's state, is that
    # slot's leftover: the next slot's state is rebuilt without those minutes, so its flag is too.
    lag_slot = 16 * 60

    def _warning_lags_into_next_slot(stamp):
        plan_minute = int((stamp - plan_start).total_seconds() // 60)
        if lag_slot - 30 <= plan_minute < lag_slot:
            return [(0, warning + " [Charging]")]
        if plan_minute == lag_slot:
            return [(0, warning + " [Charging]"), (120, "Exporting")]
        return [(0, "Exporting")]

    captured = _reconstruct_windows_from_status(my_predbat, _warning_lags_into_next_slot)
    flagged = set((captured.get("status_warnings") or {}).keys())
    if flagged != set(range(lag_slot - 30, lag_slot)):
        print(
            "ERROR: a warning lagging into the next slot's edge should flag only the slot it belongs to ({}-{}), got {} minutes from {} to {}".format(
                lag_slot - 30, lag_slot - 1, len(flagged), min(flagged) if flagged else None, max(flagged) if flagged else None
            )
        )
        failed = True

    # A clean run is not flagged
    captured = _reconstruct_windows_from_status(my_predbat, lambda stamp: [(0, "Exporting")])
    if captured.get("status_warnings"):
        print("ERROR: a history with no warnings should flag no slots, got {}".format(len(captured["status_warnings"])))
        failed = True

    # The component-error summary carries the real run status and must still count as exporting
    captured = _reconstruct_windows_from_status(my_predbat, lambda stamp: [(0, "Error: Complete run status Exporting with component errors: gecloud")])
    if captured.get("charge_window_best"):
        print("ERROR: a component-error Exporting status rebuilt {} charge windows, expected none".format(len(captured["charge_window_best"])))
        failed = True
    if not captured.get("export_window_best"):
        print("ERROR: a component-error Exporting status should rebuild export windows, got none")
        failed = True

    return failed


# ---------------------------------------------------------------------------
# Entry point registered in TEST_REGISTRY
# ---------------------------------------------------------------------------


def test_calculate_yesterday(my_predbat):
    """
    Unit tests for calculate_yesterday covering early-exit, state restoration,
    entity publication, and IOG car-slot load subtraction.
    """
    failed = False
    print("**** Running calculate_yesterday tests ****")

    failed = _test_early_exit(my_predbat, failed)
    failed = _test_rebuild_after_slot_ends(my_predbat, failed)
    failed = _test_history_slot(my_predbat, failed)
    failed = _test_basic_no_car(my_predbat, failed)
    failed = _test_adjusted_saving_kept_for_metrics(my_predbat, failed)
    failed = _test_forecast_minutes_widened_before_step_data(my_predbat, failed)
    failed = _test_car_slot_subtraction(my_predbat, failed)
    failed = _test_car_slot_from_energy_sensor(my_predbat, failed)
    failed = _test_car_outside_clamp_savings(my_predbat, failed)
    failed = _test_yesterday_car_cap_idle(my_predbat, failed)
    failed = _test_early_exit_respects_day_rollover(my_predbat, failed)
    failed = _test_midnight_replan_rebuilds(my_predbat, failed)
    failed = _test_reconstruct_car_slots(my_predbat, failed)
    failed = _test_reconstruct_car_slots_called_with_widened_end_record(my_predbat, failed)
    failed = _test_soc_not_mutated_and_override_passed(my_predbat, failed)
    failed = _test_soc_kw_h0_fallback(my_predbat, failed)
    failed = _test_missing_cost_today_history(my_predbat, failed)
    failed = _test_carbon_yesterday(my_predbat, failed)
    failed = _test_clock_change_reads_yesterday_final_value(my_predbat, failed)
    failed = _test_yesterday_slot_is_exporting(my_predbat, failed)
    failed = _test_cross_charging_reconstructed_as_both_windows(my_predbat, failed)
    failed = _test_slot_status_read_at_the_right_minute(my_predbat, failed)
    failed = _test_recorded_hold_for_car_minutes(my_predbat, failed)
    failed = _test_mixed_slot_keeps_most_active_state(my_predbat, failed)
    failed = _test_more_active_slot_status(my_predbat, failed)
    failed = _test_short_export_inside_a_freeze_slot(my_predbat, failed)
    failed = _test_full_edge_state_counts_toward_the_dominant_tally(my_predbat, failed)
    failed = _test_brief_edge_blip_is_not_counted(my_predbat, failed)
    failed = _test_edge_only_state_still_gets_real_window_bounds(my_predbat, failed)
    failed = _test_cross_charging_export_window_covers_the_slot(my_predbat, failed)
    failed = _test_split_status_warning(my_predbat, failed)
    failed = _test_warning_status_is_not_a_charge_state(my_predbat, failed)

    return failed
