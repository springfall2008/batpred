# -----------------------------------------------------------------------------
# Predbat Home Battery System
# Copyright Trefor Southwell 2026 - All Rights Reserved
# This application maybe used for personal use only and not for commercial use
# -----------------------------------------------------------------------------
# fmt: off
# pylint: disable=consider-using-f-string
# pylint: disable=line-too-long
# pylint: disable=attribute-defined-outside-init

"""Unit tests for the Compare tariff engine.

Covers:
  - apply_hardware_overrides: verify each override key sets the right attribute, including
    that the export rate follows the discharge override unless overridden explicitly (#4895)
  - hardware isolation between tariffs: overrides applied for tariff N must not
    bleed into tariff N+1 in run_all() (regression for the bug where agile_fixed
    reported a final SOC larger than the normal battery size)
  - run_all() restores every attribute it saves, the plan state calculate_plan() keeps across runs
    included (regression for plan_preclip left as the last tariff's plan), and plans each tariff from scratch
  - every attribute calculate_plan() and its optimise passes assign is either restored by run_all() or rebuilt
    on every run
  - a re-plan requested during the comparison survives it, and the state is restored even if the config restore raises
  - fetch_rates(): the rate-source branches install the tariff's rates from Octopus URL/entity, Energi Data
    Service and Strømligning, warning for each unresolvable entity id; an export session override re-bases the
    live cycle's saving state through override_session_rates()
  - the containment paths: a nameless tariff is skipped, a failing rate fetch is contained to an empty result,
    a corrupt comparisons.yaml is logged and survived, an empty compare_list ends run_all() and publish_only(),
    car re-planning stops at the first exclusive car, and a prior result carries its SoC baseline into the run
  - publish_data: the published entity id is a valid Home Assistant one whatever the
    tariff id contains, and stored results for tariffs dropped from compare_list are
    not republished forever (#5133)
  - prune_comparisons: a rename that publishes to the same entity moves its stored result
    to the new id, a compare_list entry with no id usable in an entity id doesn't wipe
    every stored result, and two ids that slug alike publish once with a warning rather
    than merging into one history (#5133)
  - compare_standing_charge: off by default, and when on adds each tariff's own (or the live) daily
    standing charge to its costs and metric, so it counts towards the best tariff, and to its
    plan table at midnight as in the normal plan (#5452)
"""

import copy
import inspect
import os
import re
import tempfile
from unittest.mock import MagicMock, patch

from compare import Compare, check_compare_list, valid_compare_list, COMPARE_HARDWARE_STATE, COMPARE_PLAN_STATE, COMPARE_RESTORED_STATE, COMPARE_RESTORED_COPIES
from const import MINUTE_WATT, RATE_SOURCES
from fetch import Fetch
from prediction import Prediction
from tests.test_plan_why_reason import _setup_baseline


class _FakePredbat:
    """Minimal predbat stub sufficient for Compare tests that don't run a full plan."""

    # The real helper, so fetch_rates() trims a pre-saving snapshot exactly as the live path does
    pre_saving_for_session_minutes = Fetch.pre_saving_for_session_minutes

    def __init__(self):
        """Initialise stub with representative hardware defaults."""
        self.soc_kw = 5.0
        self.soc_max = 10.0
        self.battery_rate_max_charge = 3.0 * 1000 / MINUTE_WATT
        self.battery_rate_max_charge_dc = 3.0 * 1000 / MINUTE_WATT
        self.battery_rate_max_discharge = 3.0 * 1000 / MINUTE_WATT
        # Deliberately lower than the discharge rate, as real hardware often is: it is derived from
        # min(inverter_limit_export, battery_rate_max_raw), so a discharge override that failed to
        # move it left export windows pinned at the real rate (issue #4895)
        self.battery_rate_max_export = 2.6 * 1000 / MINUTE_WATT
        self.inverter_limit = 3.6 * 1000 / MINUTE_WATT
        self.config_root = "."
        self.prefix = "predbat"
        self.currency_symbols = ["£", "p"]
        self.comparisons = {}
        # As PredBat.__init__ sets it - fetch_rates() reads it for the Axle sessions (#4042)
        self.axle_sessions = []
        # As PredBat.__init__ sets them - fetch_rates() puts the live values back for a side left on the live rates
        self.rate_min_base = 0
        self.rate_max_base = 0
        self.args = {}
        self.published = []
        self.logs = []
        self.statuses = []

    def log(self, msg):
        """Record log messages so tests can assert on the warnings compare emits."""
        self.logs.append(msg)

    def get_arg(self, name, default=None, **kwargs):
        """Return a stubbed apps.yaml argument."""
        return self.args.get(name, default)

    def rate_base_min_max(self, rates):
        """Stub of Fetch.rate_base_min_max(): the rates unchanged, with their lowest and highest value."""
        values = list(rates.values())
        return dict(rates), (min(values) if values else 0), (max(values) if values else 0)

    def dashboard_item(self, entity, state=None, attributes=None, app=None):
        """Record what would have been published to HA."""
        self.published.append({"entity": entity, "state": state, "attributes": attributes})

    def record_status(self, message, debug="", had_errors=False, notify=False, extra=""):
        """Record what would have been shown on the status sensor."""
        self.statuses.append((message, had_errors))


def _make_compare():
    """Return a Compare instance wired to a _FakePredbat, bypassing load_yaml."""
    pb = _FakePredbat()
    cmp = Compare.__new__(Compare)
    cmp.pb = pb
    cmp.log = pb.log
    cmp.config_root = pb.config_root
    cmp.dashboard_item = pb.dashboard_item
    cmp.currency_symbols = pb.currency_symbols
    cmp.prefix = pb.prefix
    cmp.comparisons = {}
    cmp.warnings_logged = set()
    cmp.live_saving_state = None
    return cmp, pb


# Assigned by calculate_plan() but rebuilt on every run before use, so the comparison need not restore them
CALCULATE_PLAN_REBUILT = (
    "load_minutes_step",
    "load_minutes_step10",
    "load_minutes_step90",
    "pv_forecast_minute_step",
    "pv_forecast_minute10_step",
    "pv_forecast_minute90_step",
    "prediction",
    "metric_cloud_coverage",
    "metric_load_divergence",
    "plan_last_duration_seconds",
    "car_cancel_keys",
    "charge_keep_target",
)


def test_run_all_restores_state(my_predbat):
    """run_all() puts back everything it saves however a tariff's run changed it, resets the hardware values between
    tariffs, and plans each tariff from scratch.

    Each tariff fetches, plans and predicts on the live instance. Leaving plan_preclip as the last tariff's 48-hour
    plan made the first re-plan after the midnight comparison score that plan as the plan in force, so it always
    switched plans whatever metric_min_improvement_plan said (seen live on 9 Oct 2026: 300.97p against 30.71p).
    """
    names = COMPARE_RESTORED_STATE + COMPARE_RESTORED_COPIES
    saved_plan_valid, saved_pending = my_predbat.plan_valid, my_predbat.update_pending
    # A valid plan with no re-plan pending, so plan_valid must come back True whatever earlier tests left behind
    my_predbat.plan_valid, my_predbat.update_pending = True, False
    original = {name: getattr(my_predbat, name) for name in names}
    saved_compare_list = my_predbat.args.get("compare_list")
    my_predbat.args["compare_list"] = [{"id": "tariff_a", "name": "Tariff A"}, {"id": "tariff_b", "name": "Tariff B"}]
    comparison = Compare.__new__(Compare)
    comparison.pb = my_predbat
    comparison.log = my_predbat.log
    comparison.comparisons = {}
    seen_at_start = []

    def run_single(*args, **kwargs):
        """Stand in for a tariff's run, changing every saved attribute as fetching and planning a tariff can."""
        seen_at_start.append((my_predbat.plan_valid, all(getattr(my_predbat, name) == original[name] for name in COMPARE_HARDWARE_STATE)))
        for name in names:
            setattr(my_predbat, name, ("changed by", name))
        my_predbat.plan_valid = True
        return None

    comparison.run_single = run_single
    comparison.select_best = lambda *args, **kwargs: None
    comparison.save_yaml = lambda *args, **kwargs: None
    comparison.publish_data = lambda *args, **kwargs: None
    try:
        comparison.run_all(fetch_sensor=False)
        failed = 0
        not_restored = [name for name in names if getattr(my_predbat, name) != original[name]]
        if not_restored:
            print("ERROR: run_all() did not restore {}".format(not_restored))
            failed = 1
        if seen_at_start != [(False, True), (False, True)]:
            print("ERROR: each tariff should start with plan_valid False and the real hardware values, got {}".format(seen_at_start))
            failed = 1
        if not failed:
            print("PASS: run_all() restores all {} saved attributes, resets hardware between tariffs and plans each from scratch".format(len(names)))
        return failed
    finally:
        for name, value in original.items():
            setattr(my_predbat, name, value)
        my_predbat.plan_valid, my_predbat.update_pending = saved_plan_valid, saved_pending
        if saved_compare_list is None:
            my_predbat.args.pop("compare_list", None)
        else:
            my_predbat.args["compare_list"] = saved_compare_list


def test_run_all_contains_failed_tariff(my_predbat):
    """A tariff whose rates can't be fetched loses its own result, and the tariffs after it are still compared.

    An unquoted time in compare_list raised AttributeError, which run_single() did not contain: every nightly
    comparison ended there, and a later tariff stayed "best" on a result two months old. A failure that was
    contained stored an empty result, which publish_data() then published as costing 0p. The failed tariff must
    also stop being shown as best, and keep the entity_id that the Compare pages read its history by.
    """
    saved_compare_list = my_predbat.args.get("compare_list")
    saved_plan_valid = my_predbat.plan_valid
    my_predbat.args["compare_list"] = [{"id": "bad", "name": "Bad"}, {"id": "good", "name": "Good"}]
    comparison = Compare(my_predbat)
    comparison.comparisons = {"bad": {"name": "Bad", "cost": 1.0, "metric": 1.0, "best": True, "date": "2026-10-25 00:00:00"}, "good": {"name": "Good", "cost": 5.0, "metric": 5.0, "date": "2026-10-25 00:00:00"}}
    published = {}

    def fetch_rates(tariff, *args, **kwargs):
        """Stand in for fetch_rates(), failing for one tariff the way an unexpected type in its rates does."""
        if tariff["id"] == "bad":
            raise AttributeError("'int' object has no attribute 'count'")
        return False

    comparison.fetch_rates = fetch_rates
    comparison.fetch_config = lambda tariff: None
    comparison.recompute_iboost = lambda: None
    comparison.recompute_car_charging = lambda slots: None
    comparison.run_scenario = lambda end_record, standing_charge=None: {"cost": 9.0, "metric": 9.0, "soc": 1.0, "date": "2026-12-25 00:00:00"}
    comparison.save_yaml = lambda: None
    comparison.dashboard_item = lambda entity_id, state, attributes: published.update({entity_id: (state, attributes.get("best"))})
    my_predbat_record_status = my_predbat.record_status
    my_predbat.record_status = lambda *args, **kwargs: None
    error = None
    try:
        comparison.run_all(fetch_sensor=False)
    except Exception as exc:
        error = exc
    finally:
        my_predbat.record_status = my_predbat_record_status
        my_predbat.plan_valid = saved_plan_valid
        if saved_compare_list is None:
            my_predbat.args.pop("compare_list", None)
        else:
            my_predbat.args["compare_list"] = saved_compare_list

    good = comparison.comparisons.get("good", {})
    bad_entity = "{}.compare_tariff_bad".format(comparison.prefix)
    good_entity = "{}.compare_tariff_good".format(comparison.prefix)
    expected_bad = {"name": "Bad", "best": False, "entity_id": bad_entity}
    if error is not None or comparison.comparisons.get("bad") != expected_bad or good.get("cost") != 9.0 or published != {bad_entity: ("unknown", False), good_entity: (9.0, True)}:
        print("ERROR: a failed tariff should only lose its own result, got {!r} / {} / published {}".format(error, comparison.comparisons, published))
        return 1
    print("PASS: run_all() drops a failed tariff's figures and still compares the rest")
    return 0


def test_plan_state_covered(my_predbat):
    """Every attribute calculate_plan() and the optimise passes it runs assign is restored by the comparison or
    rebuilt on every run.

    A new piece of plan state that outlives a run (as plan_preclip did) must be added to COMPARE_PLAN_STATE, or the
    comparison will leave the last tariff's value behind. Read from the source with ast, so plain, augmented,
    annotated and tuple assignments to self.<name> are all found.
    """
    import ast
    import textwrap

    plan_class = type(my_predbat)
    methods = ["calculate_plan"] + sorted(name for name in dir(plan_class) if name.startswith("optimise"))
    assigned = set()
    for name in methods:
        tree = ast.parse(textwrap.dedent(inspect.getsource(getattr(plan_class, name))))
        for node in ast.walk(tree):
            targets = node.targets if isinstance(node, ast.Assign) else [node.target] if isinstance(node, (ast.AugAssign, ast.AnnAssign)) else []
            for target in targets:
                for part in ast.walk(target):
                    if isinstance(part, ast.Attribute) and isinstance(part.value, ast.Name) and part.value.id == "self":
                        assigned.add(part.attr)
    uncovered = sorted(assigned - set(COMPARE_PLAN_STATE) - set(CALCULATE_PLAN_REBUILT))
    if uncovered:
        print("ERROR: calculate_plan() or an optimise pass assigns {} - add each to COMPARE_PLAN_STATE (compare.py) if it outlives the run, or to CALCULATE_PLAN_REBUILT here if it is rebuilt before use".format(uncovered))
        return 1
    print("PASS: every attribute calculate_plan() and its {} optimise passes assign is restored or rebuilt".format(len(methods) - 1))
    return 0


def test_run_all_keeps_pending_replan(my_predbat):
    """A re-plan requested while the comparison runs (a setting or override changed) still invalidates the plan."""
    saved_compare_list = my_predbat.args.get("compare_list")
    saved_plan_valid, saved_pending = my_predbat.plan_valid, my_predbat.update_pending
    my_predbat.args["compare_list"] = [{"id": "tariff_a", "name": "Tariff A"}]
    my_predbat.plan_valid, my_predbat.update_pending = True, False
    comparison = Compare.__new__(Compare)
    comparison.pb = my_predbat
    comparison.log = my_predbat.log
    comparison.comparisons = {}

    def run_single(*args, **kwargs):
        """Stand in for a tariff's run during which the user changes a setting."""
        my_predbat.update_pending = True
        return None

    comparison.run_single = run_single
    comparison.select_best = lambda *args, **kwargs: None
    comparison.save_yaml = lambda *args, **kwargs: None
    comparison.publish_data = lambda *args, **kwargs: None
    try:
        comparison.run_all(fetch_sensor=False)
        if my_predbat.plan_valid:
            print("ERROR: a re-plan requested during the comparison should leave the plan invalid")
            return 1
        print("PASS: run_all() keeps a re-plan requested during the comparison")
        return 0
    finally:
        my_predbat.plan_valid, my_predbat.update_pending = saved_plan_valid, saved_pending
        if saved_compare_list is None:
            my_predbat.args.pop("compare_list", None)
        else:
            my_predbat.args["compare_list"] = saved_compare_list


def test_run_all_restores_when_config_restore_raises(my_predbat):
    """The saved state is put back even when restoring a tariff's config raises."""
    item = my_predbat.config_index.get("metric_battery_cycle")
    saved_compare_list = my_predbat.args.get("compare_list")
    saved_preclip, saved_value = my_predbat.plan_preclip, item["value"]
    saved_plan_valid, saved_pending = my_predbat.plan_valid, my_predbat.update_pending
    plan_in_force = ([18.08], [{"start": 0, "end": 90, "average": 7.62}], [], [])
    my_predbat.plan_preclip = plan_in_force
    my_predbat.args["compare_list"] = [{"id": "tariff_a", "name": "Tariff A", "config": {"metric_battery_cycle": 9.0}}]
    comparison = Compare.__new__(Compare)
    comparison.pb = my_predbat
    comparison.log = my_predbat.log
    comparison.comparisons = {}

    def run_single(*args, **kwargs):
        """Stand in for a tariff's run, which replaces the plan."""
        my_predbat.plan_preclip = ("tariff plan",)
        return None

    def fetch_config_options():
        """Fail as a broken config refresh would."""
        raise ValueError("config refresh failed")

    comparison.run_single = run_single
    comparison.select_best = lambda *args, **kwargs: None
    comparison.save_yaml = lambda *args, **kwargs: None
    comparison.publish_data = lambda *args, **kwargs: None
    my_predbat.fetch_config_options = fetch_config_options
    try:
        try:
            comparison.run_all(fetch_sensor=False)
        except ValueError:
            pass
        if my_predbat.plan_preclip is not plan_in_force:
            print("ERROR: run_all() should restore the plan even when the config restore raises, got {}".format(my_predbat.plan_preclip))
            return 1
        print("PASS: run_all() restores the saved state when the config restore raises")
        return 0
    finally:
        del my_predbat.fetch_config_options
        my_predbat.plan_preclip = saved_preclip
        my_predbat.plan_valid, my_predbat.update_pending = saved_plan_valid, saved_pending
        item["value"] = saved_value
        if saved_compare_list is None:
            my_predbat.args.pop("compare_list", None)
        else:
            my_predbat.args["compare_list"] = saved_compare_list


def test_compare_rate_sources(my_predbat):
    """
    fetch_rates() picks each tariff's import and export rate source in the same order as fetch_sensor_data()
    (rate_source() over RATE_SOURCES), including metric_spot_import / metric_spot_export, and a tariff that sets one is costed
    against it - not silently against the live tariff, which is what an unrecognised key used to give (triage bot review of the metric_spot PR).

    The fetchers are stubbed and return no rates, so only which one was called, with what, and whether the side was
    replaced is checked. A replaced side clears the live saving minutes for it, a side left on the live rates keeps them.
    """
    failed = 0
    print("**** Running compare rate source tests ****")
    cmp, pb = _make_compare()
    pb.minutes_now = 0
    pb.forecast_minutes = 0
    pb.io_adjusted = {}
    pb.basic_rates = lambda *args, **kwargs: {}
    pb.resolve_arg = lambda arg, value, **kwargs: value
    pb.octopus_strip_withdrawn_feed_rates = lambda rates, **kwargs: rates
    calls = []

    def make_stub(name):
        """A fetcher that records its call and returns no rates"""

        def stub(*args, **kwargs):
            calls.append((name, args))
            return {}

        return stub

    pb.download_octopus_rates = make_stub("download")
    pb.fetch_octopus_rates = make_stub("octopus")
    pb.fetch_spot_rates = make_stub("spot")
    pb.fetch_energidataservice_rates = make_stub("eds")
    pb.fetch_stromligning_rates = make_stub("strom")
    messages = []
    cmp.log = messages.append

    def run(tariff):
        """Run fetch_rates() for one tariff from live rates with live saving minutes, return (calls, import replaced, export replaced)"""
        del calls[:]
        del messages[:]
        cmp.live_saving_state = {"import_minutes": {1}, "export_minutes": {2}, "import_pre_saving": {}, "export_pre_saving": {}}
        cmp.fetch_rates(dict(tariff, id="t"), {}, {}, {})
        return list(calls), pb.rate_import_saving_minutes == set(), pb.rate_export_saving_minutes == set()

    for direction in ["import", "export"]:
        sources = [
            ("rates_{}_octopus_url".format(direction), "download"),
            ("metric_octopus_{}".format(direction), "octopus"),
            ("metric_spot_{}".format(direction), "spot"),
            ("metric_energidataservice_{}".format(direction), "eds"),
            ("metric_stromligning_{}_tomorrow".format(direction), "strom"),
        ]
        for index, (key, name) in enumerate(sources):
            # Every source from this one down is set: this one must win, alone
            tariff = {k: "{}-value".format(k) for k, _ in sources[index:]}
            made, import_replaced, export_replaced = run(tariff)
            replaced = import_replaced if direction == "import" else export_replaced
            other_replaced = export_replaced if direction == "import" else import_replaced
            if [call[0] for call in made] != [name]:
                print("ERROR compare {}: with {} set expected only {} to be called, got {}".format(direction, [k for k, _ in sources[index:]], name, made))
                failed += 1
            elif not replaced or other_replaced:
                print("ERROR compare {}: {} should replace only the {} side, got import {} export {}".format(direction, name, direction, import_replaced, export_replaced))
                failed += 1

        # What each source is called with
        made, _, _ = run({"metric_spot_{}".format(direction): "sensor.spot"})
        if made != [("spot", ("sensor.spot",))]:
            print("ERROR compare {}: metric_spot should call fetch_spot_rates with its sensor, got {}".format(direction, made))
            failed += 1
        made, _, _ = run({"metric_stromligning_{}_tomorrow".format(direction): "sensor.tomorrow"})
        if made != [("strom", (None, "sensor.tomorrow"))]:
            print("ERROR compare {}: Strømligning with only its tomorrow sensor should be called with (None, 'sensor.tomorrow'), got {}".format(direction, made))
            failed += 1

        # An entity id that does not resolve keeps the live rates, and says so
        resolve = pb.resolve_arg
        pb.resolve_arg = lambda *args, **kwargs: None
        made, import_replaced, export_replaced = run({"metric_spot_{}".format(direction): "sensor.missing"})
        pb.resolve_arg = resolve
        if made != [] or import_replaced or export_replaced or not any("bad spot rate entity id" in msg for msg in messages):
            print("ERROR compare {}: an unresolved metric_spot entity should keep the live rates and warn, got {} {} {} {}".format(direction, made, import_replaced, export_replaced, messages))
            failed += 1

    # Every source in RATE_SOURCES must be handled by fetch_rates(). Derived from the table rather than hand-listed above, so a source
    # added there without a branch in Compare fails here: it would otherwise fall through to "Using existing rate data" and the tariff
    # would be costed against the live rates while labelled as the compared tariff.
    for direction in ["import", "export"]:
        groups = RATE_SOURCES[direction]
        for index, group in enumerate(groups):
            # This group and every later one is set, so this one must win and be fetched
            tariff = {key: "sensor.{}".format(key) for later in groups[index:] for key in later}
            made, import_replaced, export_replaced = run(tariff)
            replaced = import_replaced if direction == "import" else export_replaced
            if len(made) != 1 or not replaced:
                print("ERROR compare {}: RATE_SOURCES entry {} is not handled by fetch_rates() (expected one fetch and the side replaced, got {} / replaced {})".format(direction, group, made, replaced))
                failed += 1

    # A tariff that sets neither side leaves both on the live rates
    made, import_replaced, export_replaced = run({})
    if made != [] or import_replaced or export_replaced:
        print("ERROR compare: a tariff with no rate keys should keep the live rates, got {} {} {}".format(made, import_replaced, export_replaced))
        failed += 1

    if not failed:
        print("PASS compare rate sources: each tariff side uses the first rate source set, metric_spot_* included")
    return failed


def test_compare_standing_charge(my_predbat):
    """compare_standing_charge adds each tariff's daily standing charge to its cost and metric, and is off by default (#5452)."""
    failed = 0
    # Same energy cost for every tariff, so only the standing charge can separate them
    scenario = {"cost": 200.0, "cost10": 240.0, "metric": 210.0, "metric_real": 190.0, "import_kwh": 8.0}
    sensor = "sensor.test_other_standing_charge"

    comparison = Compare.__new__(Compare)
    comparison.pb = my_predbat
    logs = []
    comparison.log = logs.append
    comparison.currency_symbols = my_predbat.currency_symbols
    comparison.fetch_config = lambda tariff: None
    comparison.fetch_rates = lambda *args: False
    comparison.recompute_iboost = lambda: None
    comparison.recompute_car_charging = lambda slots: None
    plan_charges = []
    comparison.run_scenario = lambda end_record, standing_charge=None: plan_charges.append(standing_charge) or dict(scenario)

    def run(entry):
        """Run one compare_list entry and return its result."""
        return comparison.run_single(dict(entry, id="t", name="T"), {}, {}, 24 * 60, fetch_sensor=False)

    # run_single() changes the live instance and leaves restoring it to run_all(), so put it back here
    saved = {name: getattr(my_predbat, name) for name in COMPARE_RESTORED_STATE + ("metric_standing_charge",)}
    saved_args = my_predbat.args.copy()
    saved_items = my_predbat.ha_interface.dummy_items.copy()
    try:
        my_predbat.metric_standing_charge = 50.0
        my_predbat.ha_interface.dummy_items[sensor] = "0.75"

        # Off, whether left out or set to False: the result is exactly the scenario's
        for option in (None, False):
            my_predbat.args.pop("compare_standing_charge", None)
            if option is not None:
                my_predbat.args["compare_standing_charge"] = option
            result = run({"metric_standing_charge": 1.10})
            if any(result[item] != scenario[item] for item in scenario) or "standing_charge" in result or plan_charges[-1] is not None:
                print("ERROR: compare_standing_charge {} should leave the result alone, got {}".format(option, result))
                failed += 1

        # On: (compare_list entry, expected pence per day, whether a warning is expected)
        my_predbat.args["compare_standing_charge"] = True
        cases = (
            ({}, 50.0, False),
            ({"metric_standing_charge": None}, 50.0, False),
            ({"metric_standing_charge": 1.10}, 110.0, False),
            ({"metric_standing_charge": 0}, 0.0, False),
            ({"metric_standing_charge": "0.25"}, 25.0, False),
            ({"metric_standing_charge": sensor}, 75.0, False),
            ({"metric_standing_charge": "sensor.test_no_such_charge"}, 50.0, True),
            ({"metric_standing_charge": "cheap"}, 50.0, True),
            ({"metric_standing_charge": float("nan")}, 50.0, True),
        )
        for entry, expected, expect_warning in cases:
            logs.clear()
            result = run(entry)
            for item in ("cost", "cost10", "metric", "metric_real"):
                if abs(result[item] - scenario[item] - expected) > 0.001:
                    print("ERROR: {} should add {}p to {} {}, got {}".format(entry, expected, item, scenario[item], result[item]))
                    failed += 1
            if result.get("standing_charge") != expected or result["import_kwh"] != scenario["import_kwh"]:
                print("ERROR: {} should report a standing charge of {}p and leave the energy alone, got {}".format(entry, expected, result))
                failed += 1
            if abs(plan_charges[-1] - expected) > 0.001:
                print("ERROR: {} should give the plan table a standing charge of {}p, got {}".format(entry, expected, plan_charges[-1]))
                failed += 1
            if any("Warn: Compare tariff t metric_standing_charge" in line for line in logs) != expect_warning:
                print("ERROR: {} should {}log a warning, got {}".format(entry, "" if expect_warning else "not ", logs))
                failed += 1

        # The standing charge decides the best tariff when the energy costs the same
        results = {"dear": run({"metric_standing_charge": 1.10}), "cheap": run({"metric_standing_charge": 0.25}), "current": run({})}
        comparison.select_best([{"id": tariff_id} for tariff_id in results], results)
        best = [tariff_id for tariff_id in results if results[tariff_id]["best"]]
        if best != ["cheap"]:
            print("ERROR: the tariff with the lowest standing charge should be best, got {}".format(best))
            failed += 1

        # add_standing_charge() relies on the metric moving by exactly what is added to both costs
        blank = (0, 0, 0, 0, 0, 0, 0)
        before, _ = my_predbat.compute_metric(24 * 60, 5.0, 3.0, 200.0, 240.0, 0, *blank)
        after, _ = my_predbat.compute_metric(24 * 60, 5.0, 3.0, 310.0, 350.0, 0, *blank)
        if abs(after - before - 110.0) > 0.001:
            print("ERROR: 110p on cost and cost10 should move the metric by 110p, got {} to {}".format(before, after))
            failed += 1
    finally:
        for name, value in saved.items():
            setattr(my_predbat, name, value)
        # In place: components hold a reference to args
        my_predbat.args.clear()
        my_predbat.args.update(saved_args)
        my_predbat.ha_interface.dummy_items.clear()
        my_predbat.ha_interface.dummy_items.update(saved_items)

    if not failed:
        print("PASS: compare_standing_charge includes each tariff's standing charge only when it is on")
    return failed


def test_compare_plan_standing_charge(my_predbat):
    """A tariff's plan table takes the standing charge at midnight, exactly as the normal plan's does, and only when it is included (#5452)."""
    failed = 0
    end_record = 24 * 60
    standing_charge = 110.0
    pv_step, load_step = _setup_baseline(my_predbat)
    my_predbat.charge_window_best = []
    my_predbat.charge_limit_best = []
    my_predbat.export_window_best = []
    my_predbat.export_limits_best = []

    comparison = Compare.__new__(Compare)
    comparison.pb = my_predbat

    def normal_plan(charge):
        """The plan table the normal plan would show with this live standing charge."""
        my_predbat.metric_standing_charge = charge
        my_predbat.prediction = Prediction(my_predbat, pv_step, pv_step, load_step, load_step)
        my_predbat.run_prediction([], [], [], [], False, end_record=end_record, save="best")
        return my_predbat.publish_html_plan(pv_step, pv_step, load_step, load_step, end_record, publish=False)

    # The plan is fixed above, so only the predictions and the plan table run for real
    with patch.object(my_predbat, "calculate_plan"):
        # A comparison run at midnight (the default) has its midnight in the first row, at any other time it is part way down
        for minutes_now in (0, 12 * 60):
            my_predbat.minutes_now = minutes_now
            for charge in (standing_charge, None):
                expected_html, expected = normal_plan(charge or 0)
                # The live standing charge must not reach the tariff's plan
                my_predbat.metric_standing_charge = 50.0
                my_predbat.prediction = Prediction(my_predbat, pv_step, pv_step, load_step, load_step)
                result = comparison.run_scenario(end_record, charge)
                costs = [(row["slot_minute"], row["cost_change"], row["total_cost"]) for row in result["raw"]["rows"]]
                expected_costs = [(row["slot_minute"], row["cost_change"], row["total_cost"]) for row in expected["rows"]]
                if costs != expected_costs or result["raw"]["totals"] != expected["totals"]:
                    print("ERROR: at minute {} with standing charge {} the plan's costs should be {} total {}, got {} total {}".format(minutes_now, charge, expected_costs, expected["totals"], costs, result["raw"]["totals"]))
                    failed += 1
                if result["html"] != expected_html:
                    print("ERROR: at minute {} with standing charge {} the plan HTML differs from the normal plan's".format(minutes_now, charge))
                    failed += 1
                # The end of the plan table and the Cost column above it are the same figure, once run_single() adds the charge
                comparison.add_standing_charge(result, charge or 0)
                if abs(result["raw"]["totals"]["total_cost"] * 100 - result["cost"]) > 1.0:
                    print("ERROR: at minute {} with standing charge {} the plan ends on {} but the cost is {}p".format(minutes_now, charge, result["raw"]["totals"]["total_cost"], result["cost"]))
                    failed += 1

    if not failed:
        print("PASS: a tariff's plan table includes its standing charge at midnight, as the normal plan does")
    return failed


def test_compare_plan_uses_replanned_load_series():
    """The rendered comparison uses the flexible-load series produced by calculate_plan()."""
    pb = _FakePredbat()
    pb.pv_forecast_minute_step = {0: 1.0}
    pb.pv_forecast_minute10_step = {0: 0.5}
    pb.load_minutes_step = {0: 2.0}
    pb.load_minutes_step10 = {0: 2.5}
    pb.predict_metric_best = {}
    pb.charge_limit_best = []
    pb.charge_window_best = []
    pb.export_window_best = []
    pb.export_limits_best = []
    pb.now_utc = MagicMock()
    pb.now_utc.strftime.return_value = "2026-12-25 12:00:00"
    replanned = ({0: 3.0}, {0: 1.5}, {0: 4.0}, {0: 4.5})

    def calculate_plan(**kwargs):
        """Install the series a non-publishing flexible selection produced."""
        pb.pv_forecast_minute_step, pb.pv_forecast_minute10_step, pb.load_minutes_step, pb.load_minutes_step10 = replanned

    captured = []

    def publish_html_plan(pv, pv10, load, load10, end_record, publish=False):
        """Capture the series used to render the comparison."""
        captured.append((pv, pv10, load, load10))
        return "", {}

    pb.calculate_plan = calculate_plan
    pb.run_prediction = lambda *args, **kwargs: (0.0,) * 11
    pb.compute_metric = lambda *args, **kwargs: (0.0, 0.0)
    pb.publish_html_plan = publish_html_plan
    compare = Compare.__new__(Compare)
    compare.pb = pb
    compare.run_scenario(60)
    assert captured == [replanned], captured
    return 0


def test_compare(my_predbat):
    """Run all compare unit tests."""
    failed = 0
    print("**** Running compare tests ****\n")
    failed += test_compare_standing_charge(my_predbat)
    failed += test_run_all_restores_state(my_predbat)
    failed += test_plan_state_covered(my_predbat)
    failed += test_run_all_keeps_pending_replan(my_predbat)
    failed += test_run_all_restores_when_config_restore_raises(my_predbat)
    failed += test_run_all_contains_failed_tariff(my_predbat)
    failed += test_compare_rate_sources(my_predbat)
    failed += test_compare_plan_uses_replanned_load_series()

    # ------------------------------------------------------------------
    # T1: apply_hardware_overrides – soc_max override
    # ------------------------------------------------------------------
    cmp, pb = _make_compare()
    original_soc_kw = pb.soc_kw
    original_charge_dc = pb.battery_rate_max_charge_dc
    tariff = {"override_soc_max_kwh": 20.0}
    cmp.apply_hardware_overrides(tariff, pb)
    if pb.soc_max != 20.0:
        print("ERROR T1: soc_max should be 20.0, got {}".format(pb.soc_max))
        failed += 1
    # soc_kw must not exceed new soc_max
    if pb.soc_kw > pb.soc_max:
        print("ERROR T1b: soc_kw {} > soc_max {} after override".format(pb.soc_kw, pb.soc_max))
        failed += 1
    # When soc_kw is already within capacity it must be unchanged
    if pb.soc_kw != original_soc_kw:
        print("ERROR T1c: soc_kw changed unexpectedly from {} to {}".format(original_soc_kw, pb.soc_kw))
        failed += 1
    else:
        print("PASS T1: soc_max override")

    # ------------------------------------------------------------------
    # T2: apply_hardware_overrides – soc_kw clamped when over new capacity
    # ------------------------------------------------------------------
    cmp, pb = _make_compare()
    pb.soc_kw = 15.0  # above the override capacity
    tariff = {"override_soc_max_kwh": 10.0}
    cmp.apply_hardware_overrides(tariff, pb)
    if pb.soc_kw != 10.0:
        print("ERROR T2: soc_kw should be clamped to 10.0, got {}".format(pb.soc_kw))
        failed += 1
    else:
        print("PASS T2: soc_kw clamped to new soc_max")

    # ------------------------------------------------------------------
    # T3: apply_hardware_overrides – charge rate override also scales DC rate
    # ------------------------------------------------------------------
    cmp, pb = _make_compare()
    # Set DC rate double the AC rate to verify proportional scaling
    pb.battery_rate_max_charge = 3.0 * 1000 / MINUTE_WATT
    pb.battery_rate_max_charge_dc = 6.0 * 1000 / MINUTE_WATT
    tariff = {"override_battery_rate_max_charge_kw": 6.0}
    cmp.apply_hardware_overrides(tariff, pb)
    expected_ac = 6.0 * 1000 / MINUTE_WATT
    expected_dc = 12.0 * 1000 / MINUTE_WATT  # doubled proportionally
    if abs(pb.battery_rate_max_charge - expected_ac) > 1e-9:
        print("ERROR T3: battery_rate_max_charge should be {}, got {}".format(expected_ac, pb.battery_rate_max_charge))
        failed += 1
    elif abs(pb.battery_rate_max_charge_dc - expected_dc) > 1e-9:
        print("ERROR T3b: battery_rate_max_charge_dc should be {} (proportional), got {}".format(expected_dc, pb.battery_rate_max_charge_dc))
        failed += 1
    else:
        print("PASS T3: battery_rate_max_charge and battery_rate_max_charge_dc override")

    # ------------------------------------------------------------------
    # T4: apply_hardware_overrides – discharge rate override
    # ------------------------------------------------------------------
    cmp, pb = _make_compare()
    tariff = {"override_battery_rate_max_discharge_kw": 5.0}
    cmp.apply_hardware_overrides(tariff, pb)
    expected = 5.0 * 1000 / MINUTE_WATT
    if abs(pb.battery_rate_max_discharge - expected) > 1e-9:
        print("ERROR T4: battery_rate_max_discharge should be {}, got {}".format(expected, pb.battery_rate_max_discharge))
        failed += 1
    else:
        print("PASS T4: battery_rate_max_discharge override")

    # ------------------------------------------------------------------
    # T5: apply_hardware_overrides – inverter limit override
    # ------------------------------------------------------------------
    cmp, pb = _make_compare()
    tariff = {"override_inverter_limit_kw": 5.0}
    cmp.apply_hardware_overrides(tariff, pb)
    expected = 5.0 * 1000 / MINUTE_WATT
    if abs(pb.inverter_limit - expected) > 1e-9:
        print("ERROR T5: inverter_limit should be {}, got {}".format(expected, pb.inverter_limit))
        failed += 1
    else:
        print("PASS T5: inverter_limit override")

    # ------------------------------------------------------------------
    # T6: apply_hardware_overrides – empty tariff leaves attrs unchanged
    # ------------------------------------------------------------------
    cmp, pb = _make_compare()
    original_soc_max = pb.soc_max
    original_charge = pb.battery_rate_max_charge
    original_discharge = pb.battery_rate_max_discharge
    original_export = pb.battery_rate_max_export
    original_limit = pb.inverter_limit
    cmp.apply_hardware_overrides({}, pb)
    if pb.soc_max != original_soc_max or pb.battery_rate_max_charge != original_charge or pb.battery_rate_max_discharge != original_discharge or pb.battery_rate_max_export != original_export or pb.inverter_limit != original_limit:
        print("ERROR T6: empty tariff should not change hardware attrs")
        failed += 1
    else:
        print("PASS T6: empty tariff leaves attrs unchanged")

    # ------------------------------------------------------------------
    # T7: hardware isolation – simulate the run_all mid-loop restore pattern
    #     so that a big-battery tariff's overrides do NOT bleed into the
    #     subsequent tariff (regression test for the soc_max bleed bug)
    # ------------------------------------------------------------------
    cmp, pb = _make_compare()
    # Save hardware state (as run_all does before the loop)
    save_soc_max = pb.soc_max
    save_charge = pb.battery_rate_max_charge
    save_charge_dc = pb.battery_rate_max_charge_dc
    save_discharge = pb.battery_rate_max_discharge
    save_export = pb.battery_rate_max_export
    save_limit = pb.inverter_limit

    big_battery_tariff = {
        "override_soc_max_kwh": 20.0,
        "override_battery_rate_max_charge_kw": 6.0,
        "override_battery_rate_max_discharge_kw": 6.0,
        "override_inverter_limit_kw": 6.0,
    }
    # Simulate running the first tariff (big battery)
    cmp.apply_hardware_overrides(big_battery_tariff, pb)
    # Confirm the override was applied
    if pb.soc_max != 20.0:
        print("ERROR T7 setup: soc_max should be 20.0 after big-battery tariff, got {}".format(pb.soc_max))
        failed += 1

    # Mid-loop restore (this is the fix)
    pb.soc_max = save_soc_max
    pb.battery_rate_max_charge = save_charge
    pb.battery_rate_max_charge_dc = save_charge_dc
    pb.battery_rate_max_discharge = save_discharge
    pb.battery_rate_max_export = save_export
    pb.inverter_limit = save_limit

    # Now simulate running the second tariff (no overrides)
    normal_tariff = {}
    cmp.apply_hardware_overrides(normal_tariff, pb)

    if pb.soc_max != save_soc_max:
        print("ERROR T7: soc_max leaked from big-battery tariff into next tariff: expected {}, got {}".format(save_soc_max, pb.soc_max))
        failed += 1
    elif pb.battery_rate_max_charge != save_charge:
        print("ERROR T7: battery_rate_max_charge leaked: expected {}, got {}".format(save_charge, pb.battery_rate_max_charge))
        failed += 1
    elif pb.battery_rate_max_charge_dc != save_charge_dc:
        print("ERROR T7: battery_rate_max_charge_dc leaked: expected {}, got {}".format(save_charge_dc, pb.battery_rate_max_charge_dc))
        failed += 1
    elif pb.battery_rate_max_discharge != save_discharge:
        print("ERROR T7: battery_rate_max_discharge leaked: expected {}, got {}".format(save_discharge, pb.battery_rate_max_discharge))
        failed += 1
    elif pb.battery_rate_max_export != save_export:
        print("ERROR T7: battery_rate_max_export leaked: expected {}, got {}".format(save_export, pb.battery_rate_max_export))
        failed += 1
    elif pb.inverter_limit != save_limit:
        print("ERROR T7: inverter_limit leaked: expected {}, got {}".format(save_limit, pb.inverter_limit))
        failed += 1
    else:
        print("PASS T7: hardware attrs restored correctly between tariffs")

    # ------------------------------------------------------------------
    # T8: hardware isolation – WITHOUT mid-loop restore the bleed is visible
    #     (validates that the test would have caught the original bug)
    # ------------------------------------------------------------------
    cmp, pb = _make_compare()
    save_soc_max = pb.soc_max  # 10 kWh

    # First tariff with big battery override – no restore after
    cmp.apply_hardware_overrides({"override_soc_max_kwh": 20.0}, pb)
    # Do NOT restore – replicate the old buggy code

    # Second tariff with no override
    cmp.apply_hardware_overrides({}, pb)

    # Without the fix, soc_max stays at 20 (the bleed)
    bleed_detected = pb.soc_max != save_soc_max
    if not bleed_detected:
        print("ERROR T8: expected to detect bleed when restore is skipped, but soc_max == {}".format(pb.soc_max))
        failed += 1
    else:
        print("PASS T8: bleed correctly detected when mid-loop restore is absent (confirms T7 tests the right thing)")

    # ------------------------------------------------------------------
    # T9: config isolation – the mid-loop config snapshot/restore pattern
    #     prevents fetch_config() overrides bleeding into later tariffs
    # ------------------------------------------------------------------
    cmp, pb = _make_compare()
    # Give pb a minimal config_index with one overridable item
    pb.config_index = {"best_soc_min": {"value": 0.5}}
    fetch_config_calls = []

    def _mock_fetch_config_options():
        fetch_config_calls.append(1)

    pb.fetch_config_options = _mock_fetch_config_options

    tariff_with_config = {"config": {"best_soc_min": 2.0}}

    # Simulate the snapshot-before / restore-after pattern from run_all()
    config_snapshot = {}
    for key in tariff_with_config.get("config", {}):
        item = pb.config_index.get(key)
        if item is not None:
            config_snapshot[key] = item.get("value")

    # Simulate fetch_config() running inside run_single()
    cmp.fetch_config(tariff_with_config)

    if pb.config_index["best_soc_min"]["value"] != 2.0:
        print("ERROR T9 setup: config override was not applied, got {}".format(pb.config_index["best_soc_min"]["value"]))
        failed += 1

    # Now simulate the mid-loop restore
    if config_snapshot:
        for key, orig_value in config_snapshot.items():
            item = pb.config_index.get(key)
            if item is not None:
                item["value"] = orig_value
        pb.fetch_config_options()

    if pb.config_index["best_soc_min"]["value"] != 0.5:
        print("ERROR T9: config bled after restore: expected 0.5, got {}".format(pb.config_index["best_soc_min"]["value"]))
        failed += 1
    elif not fetch_config_calls:
        print("ERROR T9: fetch_config_options() not called during restore")
        failed += 1
    else:
        print("PASS T9: config values restored between tariffs")

    # ------------------------------------------------------------------
    # T10: config isolation – WITHOUT restore the config bleed is detectable
    # ------------------------------------------------------------------
    cmp, pb = _make_compare()
    pb.config_index = {"best_soc_min": {"value": 0.5}}
    pb.fetch_config_options = lambda: None

    cmp.fetch_config({"config": {"best_soc_min": 2.0}})
    # Do NOT restore – replicate the old buggy code

    # Now run a second tariff with no config – value should still be 2.0 (bleed)
    cmp.fetch_config({})  # empty config → no changes

    if pb.config_index["best_soc_min"]["value"] == 0.5:
        print("ERROR T10: expected to detect config bleed when restore is skipped")
        failed += 1
    else:
        print("PASS T10: config bleed correctly detected when restore is absent (confirms T9 tests the right thing)")

    # ------------------------------------------------------------------
    # T11: apply_hardware_overrides – non-numeric values are skipped safely
    # ------------------------------------------------------------------
    cmp, pb = _make_compare()
    original_soc_max = pb.soc_max
    original_charge = pb.battery_rate_max_charge
    original_charge_dc = pb.battery_rate_max_charge_dc
    original_discharge = pb.battery_rate_max_discharge
    original_export = pb.battery_rate_max_export
    original_limit = pb.inverter_limit
    bad_tariff = {
        "id": "bad_tariff",
        "override_soc_max_kwh": "not_a_number",
        "override_battery_rate_max_charge_kw": "bad",
        "override_battery_rate_max_discharge_kw": None,
        "override_battery_rate_max_export_kw": "nope",
        "override_inverter_limit_kw": "oops",
    }
    try:
        cmp.apply_hardware_overrides(bad_tariff, pb)
        # All attrs must be unchanged since every value was bad
        if pb.soc_max != original_soc_max:
            print("ERROR T11: soc_max changed on bad input: got {}".format(pb.soc_max))
            failed += 1
        elif pb.battery_rate_max_charge != original_charge:
            print("ERROR T11: battery_rate_max_charge changed on bad input")
            failed += 1
        elif pb.battery_rate_max_charge_dc != original_charge_dc:
            print("ERROR T11: battery_rate_max_charge_dc changed on bad input")
            failed += 1
        elif pb.battery_rate_max_discharge != original_discharge:
            print("ERROR T11: battery_rate_max_discharge changed on bad input")
            failed += 1
        elif pb.battery_rate_max_export != original_export:
            print("ERROR T11: battery_rate_max_export changed on bad input")
            failed += 1
        elif pb.inverter_limit != original_limit:
            print("ERROR T11: inverter_limit changed on bad input")
            failed += 1
        else:
            print("PASS T11: non-numeric override values are skipped without raising")
    except (ValueError, TypeError) as e:
        print("ERROR T11: apply_hardware_overrides raised on bad input: {}".format(e))
        failed += 1

    # ------------------------------------------------------------------
    # T12: run_all() source actually contains the mid-loop config restore
    #      (T9/T10 above only prove the pattern works in isolation - this
    #      closes the gap by checking it's genuinely wired into run_all()
    #      itself, not just demonstrated as a standalone snippet - #4156)
    # ------------------------------------------------------------------
    run_all_source = inspect.getsource(Compare.run_all)
    # The restore block must appear between the "restore hardware settings" comment (which is
    # inside the per-tariff loop) and the loop's closing use of publish_data(), otherwise it's
    # not actually running once per tariff.
    hardware_restore_idx = run_all_source.find("Restore hardware settings after each tariff")
    publish_data_idx = run_all_source.find("self.publish_data()")
    config_restore_idx = run_all_source.find("config_snapshot", hardware_restore_idx + 1) if hardware_restore_idx >= 0 else -1

    if hardware_restore_idx < 0 or publish_data_idx < 0:
        print("ERROR T12: could not locate expected markers in run_all() source - test may need updating")
        failed += 1
    elif not (hardware_restore_idx < config_restore_idx < publish_data_idx):
        print("ERROR T12: config_snapshot restore is not positioned inside the per-tariff loop in run_all() - the #4156 leak is not actually fixed")
        failed += 1
    else:
        print("PASS T12: run_all() restores config: overrides inside the per-tariff loop, not just once at the end")

    # ------------------------------------------------------------------
    # T13: run_single() re-plans iBoost against the tariff's own rates
    #      instead of leaving it stuck with the plan computed for the live
    #      tariff (the compare-plan iBoost timing bug)
    # ------------------------------------------------------------------
    cmp, pb = _make_compare()
    pb.iboost_enable = True
    pb.iboost_solar = False
    pb.iboost_charging = False
    pb.iboost_smart = True
    pb.iboost_today = 3.0
    pb.import_today_now = 0
    pb.export_today_now = 0
    pb.cost_today_sofar = 0
    pb.carbon_today_sofar = 0
    pb.forecast_plan_hours = 48
    pb.manual_charge_times = None
    pb.manual_export_times = None
    pb.manual_freeze_charge_times = None
    pb.manual_freeze_export_times = None
    pb.manual_demand_times = None
    pb.octopus_intelligent_charging = False
    pb.iboost_plan = ["stale_plan_from_live_tariff"]

    tariff_plan_calls = []

    def _mock_plan_iboost_smart():
        tariff_plan_calls.append(1)
        return ["fresh_plan_for_this_tariff"]

    pb.plan_iboost_smart = _mock_plan_iboost_smart

    cmp.fetch_config = lambda tariff: None
    cmp.apply_hardware_overrides = lambda tariff, pb: None
    cmp.fetch_rates = lambda tariff, base_import, base_export, *args: "existing"
    cmp.recompute_car_charging = lambda slots: None
    cmp.run_scenario = lambda end_record, standing_charge=None: {"cost": 0, "metric": 0}

    cmp.run_single({"name": "test_tariff", "id": "test"}, {}, {}, 48 * 60, fetch_sensor=False)

    if not tariff_plan_calls:
        print("ERROR T13: plan_iboost_smart() was not called during run_single()")
        failed += 1
    elif pb.iboost_plan != ["fresh_plan_for_this_tariff"]:
        print("ERROR T13: iboost_plan should be replaced with the tariff-specific plan, got {}".format(pb.iboost_plan))
        failed += 1
    else:
        print("PASS T13: run_single() re-plans iBoost using the compared tariff's own rates")

    # ------------------------------------------------------------------
    # T14: run_single() clears iboost_plan (rather than reusing a stale one)
    #      when iBoost smart-rate planning isn't applicable for this tariff run
    # ------------------------------------------------------------------
    cmp, pb = _make_compare()
    pb.iboost_enable = True
    pb.iboost_solar = True
    pb.iboost_charging = True
    pb.iboost_smart = False
    pb.iboost_today = 0
    pb.import_today_now = 0
    pb.export_today_now = 0
    pb.cost_today_sofar = 0
    pb.carbon_today_sofar = 0
    pb.forecast_plan_hours = 48
    pb.manual_charge_times = None
    pb.manual_export_times = None
    pb.manual_freeze_charge_times = None
    pb.manual_freeze_export_times = None
    pb.manual_demand_times = None
    pb.octopus_intelligent_charging = False
    pb.iboost_plan = ["stale_plan_from_live_tariff"]
    pb.plan_iboost_smart = lambda: tariff_plan_calls.append(1) or []

    cmp.fetch_config = lambda tariff: None
    cmp.apply_hardware_overrides = lambda tariff, pb: None
    cmp.fetch_rates = lambda tariff, base_import, base_export, *args: "existing"
    cmp.recompute_car_charging = lambda slots: None
    cmp.run_scenario = lambda end_record, standing_charge=None: {"cost": 0, "metric": 0}

    tariff_plan_calls.clear()
    cmp.run_single({"name": "test_tariff2", "id": "test2"}, {}, {}, 48 * 60, fetch_sensor=False)

    if tariff_plan_calls:
        print("ERROR T14: plan_iboost_smart() should not be called when iboost_charging/iboost_solar handle boosting and iboost_smart is off")
        failed += 1
    elif pb.iboost_plan != []:
        print("ERROR T14: stale iboost_plan from the live tariff should be cleared, got {}".format(pb.iboost_plan))
        failed += 1
    else:
        print("PASS T14: run_single() clears stale iboost_plan when smart-rate planning isn't applicable")

    # ------------------------------------------------------------------
    # T15: apply_hardware_overrides - a discharge override also moves the
    #      export rate, otherwise export windows stay pinned at the real
    #      hardware rate and export earnings are understated (#4895)
    # ------------------------------------------------------------------
    cmp, pb = _make_compare()
    real_export = pb.battery_rate_max_export
    cmp.apply_hardware_overrides({"override_battery_rate_max_discharge_kw": 30.0}, pb)
    expected = 30.0 * 1000 / MINUTE_WATT
    if abs(pb.battery_rate_max_export - expected) > 1e-9:
        print("ERROR T15: battery_rate_max_export should follow the discharge override to {}, got {} (real hardware was {})".format(expected, pb.battery_rate_max_export, real_export))
        failed += 1
    else:
        print("PASS T15: discharge override carries battery_rate_max_export with it")

    # ------------------------------------------------------------------
    # T16: apply_hardware_overrides - an explicit export override wins over
    #      the discharge override, so export-limited hardware can be modelled
    # ------------------------------------------------------------------
    cmp, pb = _make_compare()
    cmp.apply_hardware_overrides({"override_battery_rate_max_discharge_kw": 30.0, "override_battery_rate_max_export_kw": 5.0}, pb)
    expected_discharge = 30.0 * 1000 / MINUTE_WATT
    expected_export = 5.0 * 1000 / MINUTE_WATT
    if abs(pb.battery_rate_max_discharge - expected_discharge) > 1e-9:
        print("ERROR T16: battery_rate_max_discharge should be {}, got {}".format(expected_discharge, pb.battery_rate_max_discharge))
        failed += 1
    elif abs(pb.battery_rate_max_export - expected_export) > 1e-9:
        print("ERROR T16: explicit battery_rate_max_export override should be {}, got {}".format(expected_export, pb.battery_rate_max_export))
        failed += 1
    else:
        print("PASS T16: explicit export override takes precedence over the discharge override")

    # ------------------------------------------------------------------
    # T17: apply_hardware_overrides - export override on its own leaves the
    #      discharge rate alone
    # ------------------------------------------------------------------
    cmp, pb = _make_compare()
    original_discharge = pb.battery_rate_max_discharge
    cmp.apply_hardware_overrides({"override_battery_rate_max_export_kw": 8.0}, pb)
    expected_export = 8.0 * 1000 / MINUTE_WATT
    if abs(pb.battery_rate_max_export - expected_export) > 1e-9:
        print("ERROR T17: battery_rate_max_export should be {}, got {}".format(expected_export, pb.battery_rate_max_export))
        failed += 1
    elif pb.battery_rate_max_discharge != original_discharge:
        print("ERROR T17: battery_rate_max_discharge should be untouched, got {}".format(pb.battery_rate_max_discharge))
        failed += 1
    else:
        print("PASS T17: export override alone leaves the discharge rate unchanged")

    # ------------------------------------------------------------------
    # T18: apply_hardware_overrides - a non-numeric export override falls
    #      back to the discharge override rather than silently reinstating
    #      the real hardware export rate
    # ------------------------------------------------------------------
    cmp, pb = _make_compare()
    real_export = pb.battery_rate_max_export
    cmp.apply_hardware_overrides({"id": "typo", "override_battery_rate_max_discharge_kw": 12.0, "override_battery_rate_max_export_kw": "twelve"}, pb)
    expected = 12.0 * 1000 / MINUTE_WATT
    if abs(pb.battery_rate_max_export - expected) > 1e-9:
        print("ERROR T18: bad export override should fall back to the discharge rate {}, got {} (real hardware was {})".format(expected, pb.battery_rate_max_export, real_export))
        failed += 1
    else:
        print("PASS T18: bad export override value falls back to the discharge override")

    # ------------------------------------------------------------------
    # T19: run_all() saves and restores battery_rate_max_export, after each
    #      tariff and at the end, so an export override can't bleed into the
    #      next tariff (T7 only proves the pattern in isolation; the restore
    #      itself is exercised by test_run_all_restores_state)
    # ------------------------------------------------------------------
    if "battery_rate_max_export" not in COMPARE_HARDWARE_STATE or "battery_rate_max_export" not in COMPARE_RESTORED_STATE:
        print("ERROR T19: battery_rate_max_export must be reset after each tariff (COMPARE_HARDWARE_STATE) and at the end")
        failed += 1
    else:
        print("PASS T19: run_all() snapshots and restores battery_rate_max_export")

    # ------------------------------------------------------------------
    # T20: apply_hardware_overrides - a non-numeric export override with no
    #      discharge override leaves the real hardware export rate in place
    #      (there is nothing to fall back to, and the guard must not regress
    #      to `not export_overridden`, which would copy the discharge rate)
    # ------------------------------------------------------------------
    cmp, pb = _make_compare()
    real_export = pb.battery_rate_max_export
    real_discharge = pb.battery_rate_max_discharge
    cmp.apply_hardware_overrides({"id": "typo", "override_battery_rate_max_export_kw": "twelve"}, pb)
    if abs(pb.battery_rate_max_export - real_export) > 1e-9:
        print("ERROR T20: export rate changed to {} on a bad export-only override, expected real hardware {}".format(pb.battery_rate_max_export, real_export))
        failed += 1
    elif pb.battery_rate_max_discharge != real_discharge:
        print("ERROR T20: discharge rate changed to {} on a bad export-only override".format(pb.battery_rate_max_discharge))
        failed += 1
    else:
        print("PASS T20: bad export-only override keeps the real hardware export rate")

    # ------------------------------------------------------------------
    # T21: apply_hardware_overrides - a numeric-string discharge override
    #      ("12.0" from a template) parses, applies, and correctly sets the
    #      flag so the export rate follows it - previously the raw-string log
    #      format raised and left the flag unset so export kept real hardware
    # ------------------------------------------------------------------
    cmp, pb = _make_compare()
    cmp.apply_hardware_overrides({"override_battery_rate_max_discharge_kw": "12.0"}, pb)
    expected = 12.0 * 1000 / MINUTE_WATT
    if abs(pb.battery_rate_max_discharge - expected) > 1e-9:
        print("ERROR T21: numeric-string discharge override should apply as {}, got {}".format(expected, pb.battery_rate_max_discharge))
        failed += 1
    elif abs(pb.battery_rate_max_export - expected) > 1e-9:
        print("ERROR T21: numeric-string discharge override must still carry the export rate with it, export got {}".format(pb.battery_rate_max_export))
        failed += 1
    else:
        print("PASS T21: numeric-string discharge override applies and carries the export rate")

    # ------------------------------------------------------------------
    # T22: apply_hardware_overrides - a numeric-string export override on
    #      its own applies without raising
    # ------------------------------------------------------------------
    cmp, pb = _make_compare()
    original_discharge = pb.battery_rate_max_discharge
    cmp.apply_hardware_overrides({"override_battery_rate_max_export_kw": "7.5"}, pb)
    expected = 7.5 * 1000 / MINUTE_WATT
    if abs(pb.battery_rate_max_export - expected) > 1e-9:
        print("ERROR T22: numeric-string export override should apply as {}, got {}".format(expected, pb.battery_rate_max_export))
        failed += 1
    elif pb.battery_rate_max_discharge != original_discharge:
        print("ERROR T22: discharge rate should be untouched, got {}".format(pb.battery_rate_max_discharge))
        failed += 1
    else:
        print("PASS T22: numeric-string export override applies")

    # ------------------------------------------------------------------
    # T23: apply_hardware_overrides - non-finite values (nan/inf, which
    #      float() accepts) are rejected like any other bad value
    # ------------------------------------------------------------------
    cmp, pb = _make_compare()
    original_discharge = pb.battery_rate_max_discharge
    original_export = pb.battery_rate_max_export
    cmp.apply_hardware_overrides({"override_battery_rate_max_discharge_kw": "nan", "override_battery_rate_max_export_kw": "inf"}, pb)
    if pb.battery_rate_max_discharge != original_discharge:
        print("ERROR T23: nan discharge override should be skipped, got {}".format(pb.battery_rate_max_discharge))
        failed += 1
    elif pb.battery_rate_max_export != original_export:
        print("ERROR T23: inf export override should be skipped, got {}".format(pb.battery_rate_max_export))
        failed += 1
    else:
        print("PASS T23: non-finite override values are skipped")

    # ------------------------------------------------------------------
    # T24: recompute_car_charging() drops the live cycle's modelled
    #      car_charging_now slots - the compared tariff's car plan is rebuilt
    #      from scratch, so a charging-now slot judged against the live plan
    #      must not be layered on top of it (#5245 review)
    # ------------------------------------------------------------------
    cmp, pb = _make_compare()
    pb.num_cars = 1
    pb.car_charging_slots = [[]]
    pb.car_charging_now_slots = [[{"start": 730, "end": 750, "kwh": 2.4, "octopus": False}]]
    pb.car_charging_planned = [False]
    pb.car_charging_now = [False]
    pb.car_charging_soc = [0.0]
    pb.car_charging_limit = [50.0]
    pb.car_charging_battery_size = [100.0]
    pb.car_charging_exclusive = [False]
    cmp.recompute_car_charging([[]])
    if pb.car_charging_now_slots != [[]]:
        print("ERROR T24: recompute_car_charging() should clear car_charging_now_slots, got {}".format(pb.car_charging_now_slots))
        failed += 1
    else:
        print("PASS T24: recompute_car_charging() clears the live car_charging_now slots")

    # ------------------------------------------------------------------
    # T25: run_all() snapshots car_charging_now_slots before the tariff loop and
    #      restores it after it, as it does car_charging_slots, so the live plan
    #      gets its modelled slots back after a comparison (#5245 review)
    # ------------------------------------------------------------------
    if "car_charging_now_slots" not in COMPARE_RESTORED_COPIES:
        print("ERROR T25: run_all() must snapshot (deep copy) and restore car_charging_now_slots")
        failed += 1
    else:
        print("PASS T25: run_all() snapshots and restores car_charging_now_slots")

    # ------------------------------------------------------------------
    # T26: fetch_rates() - a tariff with its own import rates must not inherit the
    #      live tariff's Intelligent Octopus dispatch markers, while one that reuses
    #      the live import rates keeps them (#5286). This checks which markers each
    #      tariff is given, not their effect on the plan - empty rates skip the scans.
    # ------------------------------------------------------------------
    cmp, pb = _make_compare()
    pb.minutes_now = 0
    pb.forecast_minutes = 0
    pb.basic_rates = lambda *args, **kwargs: {}
    live_markers = {900: True}

    pb.io_adjusted = dict(live_markers)
    cmp.fetch_rates({"id": "flat", "rates_import": [{"rate": 20.0}]}, {}, {}, live_markers)
    own_markers = pb.io_adjusted

    pb.io_adjusted = {}
    cmp.fetch_rates({"id": "existing"}, {}, {}, live_markers)
    existing_markers = pb.io_adjusted

    # A bad entity id keeps the live import rates, so it keeps their markers too
    pb.resolve_arg = lambda *args, **kwargs: None
    pb.io_adjusted = {}
    cmp.fetch_rates({"id": "bad", "metric_octopus_import": "sensor.missing"}, {}, {}, live_markers)
    bad_entity_markers = pb.io_adjusted

    run_all_source = inspect.getsource(Compare.run_all)
    restore_idx = run_all_source.find("my_predbat.io_adjusted = io_adjusted_base")
    if own_markers:
        print("ERROR T26: a tariff with its own import rates inherited dispatch markers {}".format(own_markers))
        failed += 1
    elif existing_markers != live_markers or existing_markers is live_markers:
        print("ERROR T26: a tariff reusing the live import rates should get a copy of the live markers, got {}".format(existing_markers))
        failed += 1
    elif bad_entity_markers != live_markers:
        print("ERROR T26: a bad import entity id keeps the live rates, so should keep the live markers, got {}".format(bad_entity_markers))
        failed += 1
    elif restore_idx < run_all_source.find("for tariff in compare_list:"):
        print("ERROR T26: run_all() must restore the live io_adjusted after the tariff loop")
        failed += 1
    else:
        print("PASS T26: only a tariff reusing the live import rates keeps the live dispatch markers")

    # ------------------------------------------------------------------
    # T27: valid_compare_list() keeps only the entries run_all() can compare -
    #      skipping, with a warning naming the entry's position, one that isn't a
    #      dict, has no id, repeats an earlier id, has no name or has a config:
    #      that is neither a mapping nor empty (None, "", [] and {} mean no
    #      overrides) - and turns a numeric id into a string (#5472 - run_all()
    #      used to index tariff["id"] directly, raising KeyError every cycle, and a
    #      numeric id still crashed publish_data() building the sensor name)
    # ------------------------------------------------------------------
    logged = []
    entries = [
        "not_a_dict",
        {"name": "No Id Tariff"},
        {"id": "  ", "name": "Blank Id Tariff"},
        {"id": "agile", "name": "Agile"},
        {"id": "agile", "name": "Agile Again"},
        {"id": "no_name"},
        {"id": 2024, "name": "Numeric Id Tariff"},
        {"id": " agile ", "name": "Padded Agile"},
        {"id": "numeric_name", "name": 1234},
        {"id": "blank_name", "name": "   "},
        {"id": "bad_config", "name": "Bad Config", "config": ["metric_battery_cycle"]},
        {"id": "empty_config", "name": "Empty Config", "config": None},
        {"id": "empty_list_config", "name": "  Empty List Config  ", "config": []},
        {"id": "empty_string_config", "name": "Empty String Config", "config": ""},
        {"id": "empty_dict_config", "name": "Empty Dict Config", "config": {}},
        {"id": "false_config", "name": "False Config", "config": False},
        {"id": "string_config", "name": "String Config", "config": "best_soc_min: 2.0"},
        {"id": "mapping_config", "name": "Mapping Config", "config": {"best_soc_min": 2.0}},
    ]
    kept = valid_compare_list(entries, log=logged.append)
    kept_ids = [entry["id"] for entry in kept]
    skipped_positions = sorted(int(msg.split("compare_list entry ")[1].split(" ")[0]) for msg in logged)

    if kept_ids != ["agile", "2024", "numeric_name", "empty_config", "empty_list_config", "empty_string_config", "empty_dict_config", "mapping_config"]:
        print("ERROR T27: valid_compare_list() should keep only 'agile', '2024', 'numeric_name', the four empty-config entries and 'mapping_config' (ids as strings), got {}".format(kept_ids))
        failed += 1
    elif skipped_positions != [1, 2, 3, 5, 6, 8, 10, 11, 16, 17]:
        print("ERROR T27: valid_compare_list() should warn for entries 1, 2, 3, 5, 6, 8 (padded duplicate id), 10 (blank name), 11, 16 and 17 (unusable config), got {}".format(logged))
        failed += 1
    elif not all("'config'" in msg for msg in logged if msg.split("compare_list entry ")[1].split(" ")[0] in ("11", "16", "17")):
        print("ERROR T27: entries 11, 16 and 17 should be skipped for their config, got {}".format(logged))
        failed += 1
    elif kept[7].get("config") != {"best_soc_min": 2.0}:
        print("ERROR T27: a mapping config: should be kept as the tariff's overrides, got {}".format(kept[7]))
        failed += 1
    elif any("config" in entry for entry in kept[3:7]):
        print("ERROR T27: an empty 'config:' (None, [], \"\" or {{}}) should be dropped as no overrides, got {}".format(kept[3:7]))
        failed += 1
    elif kept[4]["name"] != "Empty List Config":
        print("ERROR T27: a kept entry's name should be stripped, got {!r}".format(kept[4]["name"]))
        failed += 1
    elif kept[2]["name"] != "1234":
        print("ERROR T27: a numeric name should become a string, or publish_data() can't build the friendly name, got {!r}".format(kept[2]["name"]))
        failed += 1
    elif kept[0] is entries[3] or entries[6]["id"] != 2024:
        print("ERROR T27: valid_compare_list() must return copies, not rewrite the user's compare_list in place")
        failed += 1
    elif valid_compare_list(None) != [] or valid_compare_list([{"id": 0, "name": "Zero"}]) != [{"id": "0", "name": "Zero"}]:
        print("ERROR T27: valid_compare_list() should accept a missing list and an id of 0")
        failed += 1
    elif check_compare_list("agile") != ([], ["compare_list must be a list of tariffs, each with an id and a name"]) or check_compare_list(5)[0] != []:
        print("ERROR T27: a compare_list that isn't a list should give no entries and one problem, got {} / {}".format(check_compare_list("agile"), check_compare_list(5)))
        failed += 1
    else:
        print("PASS T27: valid_compare_list() skips malformed entries with a positioned warning and normalises ids to strings")

    # ------------------------------------------------------------------
    # T28: run_all() skips an id-less compare_list entry and still compares the
    #      valid one after it - run against the real fixture with the expensive
    #      collaborators stubbed, so only the loop's own handling is exercised (#5472)
    # ------------------------------------------------------------------
    cmp = Compare.__new__(Compare)
    cmp.pb = my_predbat
    run_all_logged = []
    cmp.log = run_all_logged.append
    cmp.comparisons = {}
    cmp.live_saving_state = None
    run_single_ids = []
    saved_comparisons = []
    cmp.run_single = lambda tariff, *args, **kwargs: run_single_ids.append(tariff.get("id")) or {"date": "2026-10-11", "soc": 1.0, "soc_start": 1.0}
    cmp.select_best = lambda compare_list, results: None
    cmp.save_yaml = lambda: saved_comparisons.append(dict(cmp.comparisons))
    cmp.publish_data = lambda: None
    # The config: entries go through run_all()'s own override snapshot, which runs before any try
    compare_list = [{"name": "No Id Tariff"}, "not_a_dict", {"id": "valid", "name": "Valid Tariff", "config": None}, {"id": "valid", "name": "Duplicate Tariff"}, {"id": 2024, "name": "Numeric Id Tariff"}, {"id": "list_config", "name": "List Config", "config": [{"metric_battery_cycle": 1}]}]
    real_get_arg = my_predbat.get_arg

    def fake_get_arg(key, default=None, *args, **kwargs):
        """Return the test compare_list, deferring every other key to the real get_arg."""
        if key == "compare_list":
            return compare_list
        return real_get_arg(key, default, *args, **kwargs)

    try:
        with patch.object(my_predbat, "get_arg", side_effect=fake_get_arg):
            cmp.run_all(fetch_sensor=False)
        run_all_error = None
    except Exception as exc:
        run_all_error = exc

    if run_all_error is not None:
        print("ERROR T28: run_all() raised {!r} on a compare_list with malformed entries".format(run_all_error))
        failed += 1
    elif run_single_ids != ["valid", "2024"]:
        print("ERROR T28: only the valid tariffs should reach run_single(), ids as strings, got {}".format(run_single_ids))
        failed += 1
    elif not saved_comparisons or set(saved_comparisons[-1].keys()) != {"valid", "2024"}:
        print("ERROR T28: only the valid tariffs' results should be persisted, keyed by string id, got {}".format(saved_comparisons))
        failed += 1
    elif sorted(int(msg.split("compare_list entry ")[1].split(" ")[0]) for msg in run_all_logged if "skipping it" in msg) != [1, 2, 4, 6]:
        print("ERROR T28: run_all() should log a warning for each skipped entry (1, 2, 4 and 6), got {}".format(run_all_logged))
        failed += 1
    else:
        print("PASS T28: run_all() skips malformed entries and compares and persists the valid ones by string id")

    # ------------------------------------------------------------------
    # T29: run_comparison() clears compare_active even when run_all() raises -
    #      otherwise the flag stays on and the crashed comparison re-triggers
    #      itself every 5-minute cycle (#5472)
    # ------------------------------------------------------------------
    exposed = []
    real_expose_config = my_predbat.expose_config

    def record_expose_config(name, value, *args, **kwargs):
        """Record compare_active writes, then apply them for real."""
        if name == "compare_active":
            exposed.append(value)
        return real_expose_config(name, value, *args, **kwargs)

    prior_compare_active = my_predbat.get_arg("compare_active", False)
    raising_comparison = MagicMock()
    raising_comparison.run_all.side_effect = KeyError("id")
    raised = False
    with patch.object(my_predbat, "comparison", raising_comparison), patch.object(my_predbat, "expose_config", side_effect=record_expose_config):
        try:
            my_predbat.run_comparison()
        except KeyError:
            raised = True
    compare_active_after = my_predbat.get_arg("compare_active", False)
    # Shared fixture: put the flag back as the suite had it, so test order can't matter (#5079)
    my_predbat.expose_config("compare_active", prior_compare_active)

    if not raised:
        print("ERROR T29: run_comparison() should let run_all()'s exception propagate")
        failed += 1
    elif exposed != [True, False]:
        print("ERROR T29: compare_active should be set then cleared despite the exception, got {}".format(exposed))
        failed += 1
    elif compare_active_after:
        print("ERROR T29: compare_active is still on after run_all() raised")
        failed += 1
    else:
        print("PASS T29: run_comparison() clears compare_active even when run_all() raises")

    # ------------------------------------------------------------------
    # T30: load_yaml() turns a numeric result key saved before ids were
    #      normalised back into a string, so publish_data() can build the
    #      sensor name and the result still matches its compare_list entry (#5472)
    # ------------------------------------------------------------------
    cmp, pb = _make_compare()
    published = []
    pb.get_arg = lambda key, default=None: [{"id": 2024, "name": "Numeric Id Tariff"}] if key == "compare_list" else default
    cmp.dashboard_item = lambda entity_id, **kwargs: published.append(entity_id)
    with tempfile.TemporaryDirectory() as temp_dir:
        with open(os.path.join(temp_dir, "comparisons.yaml"), "w") as f:
            f.write("comparisons:\n  2024:\n    name: Numeric Id Tariff\n    cost: 1.0\n    metric: 1.0\n")
        cmp.config_root = temp_dir
        try:
            cmp.load_yaml()
            load_error = None
        except Exception as exc:
            load_error = exc

    if load_error is not None:
        print("ERROR T30: load_yaml() raised {!r} on a numeric result key".format(load_error))
        failed += 1
    elif list(cmp.comparisons.keys()) != ["2024"] or not cmp.comparisons["2024"].get("best"):
        print("ERROR T30: the numeric key should load as '2024' and be matched as the best tariff, got {}".format(cmp.comparisons))
        failed += 1
    elif published != ["predbat.compare_tariff_2024"]:
        print("ERROR T30: expected sensor predbat.compare_tariff_2024 to be published, got {}".format(published))
        failed += 1
    else:
        print("PASS T30: load_yaml() normalises a numeric result key to a string and publishes it")

    # ------------------------------------------------------------------
    # T31: publish_data() copes with a numeric name saved to comparisons.yaml
    #      before names were normalised - otherwise "Compare " + name raised
    #      TypeError inside Compare.__init__ and Predbat failed to start (#5472)
    # ------------------------------------------------------------------
    cmp, pb = _make_compare()
    published = {}
    cmp.dashboard_item = lambda entity_id, **kwargs: published.update({entity_id: kwargs.get("attributes", {})})
    cmp.comparisons = {"numeric_name": {"name": 2024, "cost": 1.0}}
    try:
        cmp.publish_data()
        publish_error = None
    except Exception as exc:
        publish_error = exc

    if publish_error is not None:
        print("ERROR T31: publish_data() raised {!r} on a saved numeric name".format(publish_error))
        failed += 1
    elif published.get("predbat.compare_tariff_numeric_name", {}).get("friendly_name") != "Compare 2024":
        print("ERROR T31: expected friendly name 'Compare 2024', got {}".format(published))
        failed += 1
    else:
        print("PASS T31: publish_data() publishes a saved numeric name as text")

    # ------------------------------------------------------------------
    # T32: fetch_rates() recognises the user's own tariff as existing while a
    #      saving session or Intelligent dispatch is stamped on the live rates -
    #      a refetched rate card never carries those, so a side the tariff
    #      supplies is matched against the live tariff without them, while a
    #      side left on the live rates is still matched against those (#5180)
    # ------------------------------------------------------------------
    cmp, pb = _make_compare()
    pb.minutes_now = 0
    pb.forecast_minutes = 60
    pb.rate_export_cost_threshold = 99
    pb.rate_export_max = 15.0
    pb.rate_scan = lambda rates, print=True: None
    pb.rate_scan_export = lambda rates, print=True: None
    pb.rate_min_forward_calc = lambda rates: {}
    pb.rate_min_forward = {}
    pb.rate_export_max_forward_calc = lambda rates: {}
    pb.rate_export_max_forward = {}
    pb.rate_minmax = lambda rates: (0, 0, 0, 0, 0)
    pb.rate_export_min_base = None
    pb.rate_replicate = lambda rates, io_adjusted=None, is_import=True, **kwargs: (dict(rates), {})
    pb.set_rate_thresholds = lambda: None
    pb.rate_scan_window = lambda rates, *args: ([], 0, 0)
    pb.scan_export_windows = lambda alt_rates=None: (0, 0)
    pb.find_low_rate_windows = lambda: None
    pb.basic_rates = lambda info, *args, **kwargs: {minute: info[0]["rate"] for minute in range(60)}

    # Live: 20p import / 5p export, with a dispatch at 7p and a saving session at 300p export in the second half hour
    import_clean = {minute: 20.0 for minute in range(60)}
    export_clean = {minute: 5.0 for minute in range(60)}
    import_live = {minute: (7.0 if minute >= 30 else 20.0) for minute in range(60)}
    export_live = {minute: (300.0 if minute >= 30 else 5.0) for minute in range(60)}
    same_tariff = {"id": "mine", "name": "Mine", "rates_import": [{"rate": 20.0}], "rates_export": [{"rate": 5.0}]}
    cases = [
        ("the same tariff during an event", same_tariff, True),
        ("a dearer import tariff", {"id": "dear", "name": "Dear", "rates_import": [{"rate": 25.0}], "rates_export": [{"rate": 5.0}]}, False),
        ("a tariff reusing the live rates", {"id": "live", "name": "Live"}, True),
        ("the same import tariff reusing the live export", {"id": "import_only", "name": "Import Only", "rates_import": [{"rate": 20.0}]}, True),
    ]
    t32_errors = []
    for label, tariff, expected in cases:
        try:
            got = cmp.fetch_rates(tariff, dict(import_live), dict(export_live), {}, rate_import_match=dict(import_clean), rate_export_match=dict(export_clean))
        except TypeError as exc:
            got = "raised {!r}".format(exc)
        if got is not expected:
            t32_errors.append("{} should give existing {}, got {}".format(label, expected, got))

    # run_all() hands run_single() the clean baselines, snapshotted before any tariff refetches them
    cmp = Compare.__new__(Compare)
    cmp.pb = my_predbat
    cmp.log = lambda msg: None
    cmp.comparisons = {}
    cmp.live_saving_state = None
    match_kwargs = []
    cmp.run_single = lambda tariff, *args, **kwargs: match_kwargs.append((kwargs.get("rate_import_match"), kwargs.get("rate_export_match"))) or {"date": "2026-10-19", "soc": 1.0, "soc_start": 1.0}
    cmp.select_best = lambda compare_list, results: None
    cmp.save_yaml = lambda: None
    cmp.publish_data = lambda: None
    real_get_arg = my_predbat.get_arg

    def t32_get_arg(key, default=None, *args, **kwargs):
        """Return a one-tariff compare_list, deferring every other key to the real get_arg."""
        if key == "compare_list":
            return [{"id": "mine", "name": "Mine"}]
        return real_get_arg(key, default, *args, **kwargs)

    with patch.object(my_predbat, "get_arg", side_effect=t32_get_arg), patch.object(my_predbat, "rate_import_no_io", dict(import_clean)), patch.object(my_predbat, "rate_export_base", dict(export_clean)), patch.object(my_predbat, "rate_export", dict(export_live)):
        cmp.run_all(fetch_sensor=False)
    if match_kwargs != [(import_clean, export_clean)]:
        t32_errors.append("run_all() should pass run_single() the live rates without events, got {}".format(match_kwargs))

    # A cycle with no export rates leaves rate_export_base on the previous cycle's table - it must not be used as the match
    match_kwargs.clear()
    with patch.object(my_predbat, "get_arg", side_effect=t32_get_arg), patch.object(my_predbat, "rate_import_no_io", dict(import_clean)), patch.object(my_predbat, "rate_export_base", dict(export_clean)), patch.object(my_predbat, "rate_export", {}):
        cmp.run_all(fetch_sensor=False)
    if match_kwargs != [(import_clean, {})]:
        t32_errors.append("run_all() should not match against a stale rate_export_base when this cycle has no export rates, got {}".format(match_kwargs))

    if t32_errors:
        for error in t32_errors:
            print("ERROR T32: {}".format(error))
        failed += 1
    else:
        print("PASS T32: the existing tariff is recognised during a saving session or dispatch, against the live rates without them")

    # ------------------------------------------------------------------
    # T33: predicted future rates (futurerate) fill only the user's own tariff. A compared tariff
    #      whose published rates are the live tariff's gets them - so it is still recognised as
    #      the existing tariff - and any other tariff keeps its own copied prices
    # ------------------------------------------------------------------
    t33_errors = []
    cmp = Compare.__new__(Compare)
    cmp.pb = my_predbat
    cmp.log = lambda msg: None
    cmp.live_saving_state = None
    # fetch_rates() and the real rate_replicate()/rate_scan() rebuild rate tables and scan state on the shared
    # fixture, so snapshot all of its attributes and put them back even if something in here raises
    saved = {key: (copy.copy(value) if isinstance(value, (dict, list, set)) else value) for key, value in vars(my_predbat).items()}
    try:
        published = {minute: 15.0 for minute in range(-1440, 1380)}
        future = {minute: 20.0 for minute in range(1380, 3 * 1440)}
        other = {minute: 10.0 for minute in range(-1440, 1380)}
        with patch.object(my_predbat, "get_arg", side_effect=lambda key, default=None, *a, **k: True if key == "futurerate_adjust_import" else (False if key == "futurerate_adjust_export" else default)):
            my_predbat.minutes_now = 600
            my_predbat.forecast_minutes = 2880
            my_predbat.future_energy_rates_import = future
            my_predbat.future_energy_rates_export = {}
            my_predbat.metric_future_rate_offset_import = 0
            my_predbat.metric_future_rate_offset_export = 0
            my_predbat.io_adjusted = {}
            live, _ = my_predbat.rate_replicate(dict(published), {}, is_import=True, use_future=True)
            for label, rates, expected_existing, expected_2000 in [("the live tariff refetched", published, True, 20.0), ("another tariff", other, False, 10.0)]:
                with patch.object(my_predbat, "basic_rates", side_effect=lambda *a, rates=rates, **k: dict(rates)), patch.object(my_predbat, "find_low_rate_windows", lambda: None), patch.object(my_predbat, "set_rate_thresholds", lambda: None):
                    got = cmp.fetch_rates({"id": "t33", "rates_import": [{"rate": 0}]}, dict(live), {}, {}, rate_import_match=dict(live), rate_export_match={})
                    if got is not expected_existing:
                        t33_errors.append("{}: existing should be {}, got {}".format(label, expected_existing, got))
                    if my_predbat.rate_import.get(2000) != expected_2000:
                        t33_errors.append("{}: minute 2000 should be {}, got {}".format(label, expected_2000, my_predbat.rate_import.get(2000)))
    finally:
        vars(my_predbat).clear()
        vars(my_predbat).update(saved)
    if t33_errors:
        for error in t33_errors:
            print("ERROR T33: {}".format(error))
        failed += 1
    else:
        print("PASS T33: future rates fill only a compared tariff that is the live one")

    # ------------------------------------------------------------------
    # T34: Axle VPP sessions apply to every compared tariff, not just the live one (#4042). Axle is
    #      independent of the energy supplier, so a side a tariff supplies its own rates for gets the
    #      live cycle's sessions stamped on, a side left on the live rates is not stamped twice, and
    #      the user's own tariff is still recognised as existing during an event
    # ------------------------------------------------------------------
    from datetime import datetime, timezone

    t34_errors = []
    cmp, pb = _make_compare()
    pb.minutes_now = 0
    pb.forecast_minutes = 60
    pb.rate_export_cost_threshold = 99
    pb.rate_export_max = 15.0
    pb.rate_scan = lambda rates, print=True: None
    pb.rate_scan_export = lambda rates, print=True: None
    pb.rate_min_forward_calc = lambda rates: {}
    pb.rate_min_forward = {}
    pb.rate_export_max_forward_calc = lambda rates: {}
    pb.rate_export_max_forward = {}
    pb.rate_minmax = lambda rates: (0, 0, 0, 0, 0)
    pb.rate_export_min_base = None
    pb.rate_replicate = lambda rates, io_adjusted=None, is_import=True, **kwargs: (dict(rates), {})
    pb.set_rate_thresholds = lambda: None
    pb.rate_scan_window = lambda rates, *args: ([], 0, 0)
    pb.scan_export_windows = lambda alt_rates=None: (0, 0)
    pb.find_low_rate_windows = lambda: None
    pb.basic_rates = lambda info, *args, **kwargs: {minute: info[0]["rate"] for minute in range(60)}
    pb.midnight_utc = datetime(2024, 1, 1, 0, 0, 0, tzinfo=timezone.utc)
    pb.time_abs_str = lambda minutes: "{:02d}:{:02d}".format(minutes // 60, minutes % 60)
    pb.load_scaling_dynamic = {}
    pb.load_scaling_saving = 1.0
    pb.load_scaling_free = 1.0
    axle_export_event = [{"start_time": "2024-01-01T00:30:00+00:00", "end_time": "2024-01-01T01:00:00+00:00", "import_export": "export", "pence_per_kwh": 100.0}]

    # Live: 20p import / 5p export, with the Axle export event stamped +100p on both sides for the second half hour
    import_clean = {minute: 20.0 for minute in range(60)}
    export_clean = {minute: 5.0 for minute in range(60)}
    import_live = {minute: (120.0 if minute >= 30 else 20.0) for minute in range(60)}
    export_live = {minute: (105.0 if minute >= 30 else 5.0) for minute in range(60)}
    event_minutes = set(range(30, 60))

    # (label, tariff, sessions, expected existing, expected import at 10/45, expected export at 10/45,
    #  expected import saving minutes, expected export saving minutes). An export-direction event stamps both
    #  sides, so a supplied import side gets the event minutes too; a side left on the live rates has none here
    #  as no live cycle state is captured
    cases = [
        ("the same export tariff during an event", {"id": "mine", "rates_export": [{"rate": 5.0}]}, axle_export_event, True, (20.0, 120.0), (5.0, 105.0), set(), event_minutes),
        ("a different export tariff", {"id": "flat15", "rates_export": [{"rate": 15.0}]}, axle_export_event, False, (20.0, 120.0), (15.0, 115.0), set(), event_minutes),
        ("the same import tariff during an event", {"id": "imp", "rates_import": [{"rate": 20.0}]}, axle_export_event, True, (20.0, 120.0), (5.0, 105.0), event_minutes, set()),
        ("a different import tariff", {"id": "imp25", "rates_import": [{"rate": 25.0}]}, axle_export_event, False, (25.0, 125.0), (5.0, 105.0), event_minutes, set()),
        ("a tariff reusing the live rates", {"id": "live"}, axle_export_event, True, (20.0, 120.0), (5.0, 105.0), set(), set()),
        ("a different export tariff with no Axle sessions", {"id": "flat15", "rates_export": [{"rate": 15.0}]}, [], False, (20.0, 20.0), (15.0, 15.0), set(), set()),
    ]
    for label, tariff, sessions, expected_existing, expected_import, expected_export, expected_import_saving, expected_export_saving in cases:
        pb.axle_sessions = sessions
        live_import = import_live if sessions else import_clean
        live_export = export_live if sessions else export_clean
        try:
            got = cmp.fetch_rates(tariff, dict(live_import), dict(live_export), {}, rate_import_match=dict(import_clean), rate_export_match=dict(export_clean))
        except Exception as exc:  # noqa: BLE001 - reported as a test failure
            t34_errors.append("{}: raised {!r}".format(label, exc))
            continue
        if got is not expected_existing:
            t34_errors.append("{}: existing should be {}, got {}".format(label, expected_existing, got))
        got_import = (pb.rate_import.get(10), pb.rate_import.get(45))
        got_export = (pb.rate_export.get(10), pb.rate_export.get(45))
        if got_import != expected_import:
            t34_errors.append("{}: import at 00:10/00:45 should be {}, got {}".format(label, expected_import, got_import))
        if got_export != expected_export:
            t34_errors.append("{}: export at 00:10/00:45 should be {}, got {}".format(label, expected_export, got_export))
        # Each side's "saving" tags and saving minutes, and its pre-saving snapshot reduced to just those minutes at
        # the tariff's own price - per side, so a branch reading or writing the other side's tables is caught
        for side, expected_saving, own_rate, got_saving, got_pre_saving, got_replicated in [
            ("import", expected_import_saving, expected_import[0], pb.rate_import_saving_minutes, pb.rate_import_pre_saving, pb.rate_import_replicated),
            ("export", expected_export_saving, expected_export[0], pb.rate_export_saving_minutes, pb.rate_export_pre_saving, pb.rate_export_replicated),
        ]:
            got_tagged = {minute for minute, tag in got_replicated.items() if tag == "saving"}
            if got_tagged != expected_saving:
                t34_errors.append("{}: {} rates should have {} minutes tagged saving, got {}".format(label, side, len(expected_saving), len(got_tagged)))
            if got_saving != expected_saving:
                t34_errors.append("{}: {} saving minutes should be {} minutes, got {}".format(label, side, len(expected_saving), len(got_saving)))
            expected_pre_saving = {minute: own_rate for minute in expected_saving}
            if got_pre_saving != expected_pre_saving:
                t34_errors.append("{}: {} pre-saving snapshot should hold {} session minutes at {}, got {} minutes".format(label, side, len(expected_pre_saving), own_rate, len(got_pre_saving)))

    if t34_errors:
        for error in t34_errors:
            print("ERROR T34: {}".format(error))
        failed += 1
    else:
        print("PASS T34: Axle sessions apply to every compared tariff and the existing tariff is still recognised during an event")

    # ------------------------------------------------------------------
    # T35: rate_min_base / rate_max_base follow the compared tariff. A side the tariff supplies its own
    #      import rates for gets its own cheapest and dearest base rate (the car cancel buy-back and the
    #      peak a cancelled dispatch reverts to read them); a tariff left on the live rates gets the live
    #      cycle's values back, as an earlier tariff in the run may have replaced them
    # ------------------------------------------------------------------
    t35_errors = []
    cmp, pb = _make_compare()
    pb.minutes_now = 0
    pb.forecast_minutes = 60
    pb.rate_export_cost_threshold = 99
    pb.rate_export_max = 15.0
    pb.rate_scan = lambda rates, print=True: None
    pb.rate_scan_export = lambda rates, print=True: None
    pb.rate_min_forward_calc = lambda rates: {}
    pb.rate_min_forward = {}
    pb.rate_export_max_forward_calc = lambda rates: {}
    pb.rate_export_max_forward = {}
    pb.rate_minmax = lambda rates: (0, 0, 0, 0, 0)
    pb.rate_export_min_base = None
    pb.rate_replicate = lambda rates, io_adjusted=None, is_import=True, **kwargs: (dict(rates), {})
    pb.set_rate_thresholds = lambda: None
    pb.scan_export_windows = lambda alt_rates=None: (0, 0)
    pb.find_low_rate_windows = lambda: None
    pb.basic_rates = lambda info, *args, **kwargs: {minute: (info[0]["rate"] if minute < 30 else info[1]["rate"]) for minute in range(60)}
    pb.rate_min_base = 7.0
    pb.rate_max_base = 30.0
    cmp.live_saving_state = {"import_min_base": 7.0, "import_max_base": 30.0}
    live_import = {minute: (7.0 if minute < 30 else 30.0) for minute in range(60)}
    live_export = {minute: 5.0 for minute in range(60)}
    cmp.fetch_rates({"id": "agile", "name": "Agile", "rates_import": [{"rate": 12.0}, {"rate": 40.0}]}, dict(live_import), dict(live_export), {})
    if (pb.rate_min_base, pb.rate_max_base) != (12.0, 40.0):
        t35_errors.append("a tariff with its own import rates should have min/max base 12/40, got {}/{}".format(pb.rate_min_base, pb.rate_max_base))
    cmp.fetch_rates({"id": "live", "name": "Live"}, dict(live_import), dict(live_export), {})
    if (pb.rate_min_base, pb.rate_max_base) != (7.0, 30.0):
        t35_errors.append("a tariff on the live rates should get the live min/max base 7/30 back, got {}/{}".format(pb.rate_min_base, pb.rate_max_base))
    if t35_errors:
        for error in t35_errors:
            print("ERROR T35: {}".format(error))
        failed += 1
    else:
        print("PASS T35: the cheapest and dearest base import rates follow the compared tariff")

    # ------------------------------------------------------------------
    # T36: fetch_rates() installs the rates from whichever source the tariff names - Octopus URL,
    #      Octopus entity, Energi Data Service, Strømligning - on each side independently, and warns
    #      for each source when the entity id can't be resolved
    # ------------------------------------------------------------------
    def _make_source_harness():
        """A _FakePredbat wired for fetch_rates(): the rate-source stubs record their calls and return a
        distinct rate table per source, so the test can prove which source was installed on which side."""
        cmp, pb = _make_compare()
        source_calls = []
        logged = []
        pb.log = logged.append
        cmp.log = logged.append
        pb.minutes_now = 0
        pb.forecast_minutes = 0
        pb.io_adjusted = {}
        pb.rate_min_forward = {}
        pb.rate_export_max_forward = {}
        pb.rate_export_min_base = None
        pb.rate_scan = lambda rates, print=True: None
        pb.rate_scan_export = lambda rates, print=True: None
        pb.rate_min_forward_calc = lambda rates: {}
        pb.rate_export_max_forward_calc = lambda rates: {}
        pb.rate_minmax = lambda rates: (0, 0, 0, 0, 0)
        pb.rate_replicate = lambda rates, io_adjusted=None, is_import=True, **kwargs: (dict(rates), {})
        pb.set_rate_thresholds = lambda: None
        pb.rate_scan_window = lambda rates, *args: ([], 0, 0)
        pb.scan_export_windows = lambda alt_rates=None: (0, 0)
        pb.find_low_rate_windows = lambda: None
        pb.basic_rates = lambda info, *args, **kwargs: {}
        pb.resolve_arg = lambda key, value, indirect=True: value if value else None
        pb.download_octopus_rates = lambda url: source_calls.append(("download_octopus_rates", url)) or ({0: 20.0} if "import" in url else {0: 21.0})
        pb.fetch_octopus_rates = lambda entity_id, adjust_key=None: source_calls.append(("fetch_octopus_rates", entity_id, adjust_key)) or {0: 25.0}
        pb.fetch_energidataservice_rates = lambda entity_id, adjust_key=None: source_calls.append(("fetch_energidataservice_rates", entity_id, adjust_key)) or {0: 30.0}
        pb.fetch_stromligning_rates = lambda today, tomorrow, adjust_key=None: source_calls.append(("fetch_stromligning_rates", today, tomorrow, adjust_key)) or {0: 15.0}
        pb.octopus_strip_withdrawn_feed_rates = lambda rates, save=True: source_calls.append(("strip_withdrawn", save)) or rates
        return cmp, pb, source_calls, logged

    t36_cases = [
        # (label, tariff, expected source calls, expected installed import rates, expected installed export rates, expected warnings)
        ("octopus urls", {"id": "url", "rates_import_octopus_url": "https://octopus.example/import", "rates_export_octopus_url": "https://octopus.example/export"},
         [("download_octopus_rates", "https://octopus.example/import"), ("download_octopus_rates", "https://octopus.example/export")], {0: 20.0}, {0: 21.0}, []),
        ("octopus entities", {"id": "oct", "metric_octopus_import": "sensor.imp", "metric_octopus_export": "sensor.exp"},
         [("fetch_octopus_rates", "sensor.imp", "is_intelligent_adjusted"), ("strip_withdrawn", False), ("fetch_octopus_rates", "sensor.exp", None)], {0: 25.0}, {0: 25.0}, []),
        ("bad octopus export entity", {"id": "bade", "metric_octopus_export": ""}, [], {}, {}, [("bad Octopus entity id", 1)]),
        ("energidataservice entities", {"id": "eds", "metric_energidataservice_import": "sensor.eds_imp", "metric_energidataservice_export": "sensor.eds_exp"},
         [("fetch_energidataservice_rates", "sensor.eds_imp", "is_intelligent_adjusted"), ("fetch_energidataservice_rates", "sensor.eds_exp", "is_intelligent_adjusted")], {0: 30.0}, {0: 30.0}, []),
        ("bad energidataservice entities", {"id": "eds_bad", "metric_energidataservice_import": "", "metric_energidataservice_export": ""}, [], {}, {}, [("bad Energidata entity id", 2)]),
        ("stromligning import", {"id": "strom_in", "metric_stromligning_import_today": "sensor.today"},
         [("fetch_stromligning_rates", "sensor.today", None, "is_intelligent_adjusted")], {0: 15.0}, {}, []),
        ("bad stromligning import entities", {"id": "strom_bad_in", "metric_stromligning_import_today": "", "metric_stromligning_import_tomorrow": ""}, [], {}, {}, [("bad Strømligning entity ids", 1)]),
        ("stromligning export", {"id": "strom_out", "metric_stromligning_export_today": "sensor.e_today"},
         [("fetch_stromligning_rates", "sensor.e_today", None, None)], {}, {0: 15.0}, []),
        ("bad stromligning export entities", {"id": "strom_bad_out", "metric_stromligning_export_today": ""}, [], {}, {}, [("bad Strømligning entity ids", 1)]),
    ]
    t36_errors = []
    for label, tariff, expected_calls, expected_import, expected_export, expected_warnings in t36_cases:
        cmp, pb, source_calls, logged = _make_source_harness()
        try:
            got = cmp.fetch_rates(tariff, {}, {}, {})
        except Exception as exc:  # noqa: BLE001 - reported as a test failure
            t36_errors.append("{}: raised {!r}".format(label, exc))
            continue
        if got is not True:
            t36_errors.append("{}: fetch_rates() should report the rates match over the empty comparison window, got {}".format(label, got))
        if source_calls != expected_calls:
            t36_errors.append("{}: source calls {} != expected {}".format(label, source_calls, expected_calls))
        if pb.rate_import != expected_import:
            t36_errors.append("{}: installed import rates {} != expected {}".format(label, pb.rate_import, expected_import))
        if pb.rate_export != expected_export:
            t36_errors.append("{}: installed export rates {} != expected {}".format(label, pb.rate_export, expected_export))
        for warning, expected_count in expected_warnings:
            actual_count = sum(1 for message in logged if warning in message)
            if actual_count != expected_count:
                t36_errors.append("{}: expected {} warning(s) containing {!r}, got {}: {}".format(label, expected_count, warning, actual_count, logged))
    if t36_errors:
        for error in t36_errors:
            print("ERROR T36: {}".format(error))
        failed += 1
    else:
        print("PASS T36: fetch_rates() installs rates from every named source and warns for each bad entity id")

    # ------------------------------------------------------------------
    # T37: fetch_config() warns about a config key that doesn't exist instead of failing
    # ------------------------------------------------------------------
    cmp, pb = _make_compare()
    logged = []
    pb.log = logged.append
    cmp.log = logged.append
    pb.config_index = {}
    pb.fetch_config_options = lambda: None
    cmp.fetch_config({"config": {"nonexistent_item": 1}})
    if not any("config item nonexistent_item not found" in message for message in logged):
        print("ERROR T37: expected a warning about the unknown config item, got {}".format(logged))
        failed += 1
    else:
        print("PASS T37: fetch_config() warns about a config key that doesn't exist")

    # ------------------------------------------------------------------
    # T38: fetch_rates() applies a rates_export_override over the live cycle's saving state: the
    #      session minutes and pre-saving snapshot are re-based through override_session_rates()
    #      and the override table replaces the export rates
    # ------------------------------------------------------------------
    cmp, pb, _source_calls, _logged = _make_source_harness()
    override_calls = []
    basic_calls = []
    pb.override_session_rates = lambda rates, pre_saving, saving_minutes, override, name, io, is_import, include_manual_api=None: override_calls.append((name, is_import, sorted(saving_minutes), dict(pre_saving))) or {}
    pb.basic_rates = lambda info, *args, **kwargs: basic_calls.append((info, args)) or {minute: 15.0 for minute in range(60)}
    cmp.live_saving_state = {"export_minutes": {30}, "export_pre_saving": {30: 5.0}, "import_min_forward": {}, "export_max_forward": {}, "export_min_base": 0.0}
    got = cmp.fetch_rates({"id": "ovr", "rates_export_override": [{"rate": 15.0}]}, {minute: 20.0 for minute in range(60)}, {minute: 5.0 for minute in range(60)}, {})
    t38_errors = []
    if got is not True:
        t38_errors.append("fetch_rates() should report the override table matches, got {}".format(got))
    if override_calls != [("rates_export_override", False, [30], {30: 5.0})]:
        t38_errors.append("override_session_rates() should re-base the live export session, got {}".format(override_calls))
    if len(basic_calls) != 1 or basic_calls[0][0] != [{"rate": 15.0}]:
        t38_errors.append("basic_rates() should be called once with the override table, got {}".format(basic_calls))
    if pb.rate_export != {minute: 15.0 for minute in range(60)}:
        t38_errors.append("rate_export should be the override table, got {}".format(pb.rate_export))
    if pb.rate_export_pre_saving != {}:
        t38_errors.append("rate_export_pre_saving should be reset by the override, got {}".format(pb.rate_export_pre_saving))
    if t38_errors:
        for error in t38_errors:
            print("ERROR T38: {}".format(error))
        failed += 1
    else:
        print("PASS T38: fetch_rates() re-bases the export saving state and installs a rates_export_override table")

    # ------------------------------------------------------------------
    # T39: apply_hardware_overrides() rejects non-finite values for the remaining override keys -
    #      T23 covers discharge and export, this covers soc_max, charge and inverter limit -
    #      leaving the live hardware values untouched and warning for each
    # ------------------------------------------------------------------
    cmp, pb = _make_compare()
    logged = []
    pb.log = logged.append
    cmp.log = logged.append
    original = (pb.soc_max, pb.battery_rate_max_charge, pb.battery_rate_max_charge_dc, pb.inverter_limit)
    cmp.apply_hardware_overrides({"id": "nonfinite", "override_soc_max_kwh": "nan", "override_battery_rate_max_charge_kw": "inf", "override_inverter_limit_kw": "nan"}, pb)
    t39_errors = []
    if (pb.soc_max, pb.battery_rate_max_charge, pb.battery_rate_max_charge_dc, pb.inverter_limit) != original:
        t39_errors.append("hardware values changed by non-finite overrides: {} != {}".format((pb.soc_max, pb.battery_rate_max_charge, pb.battery_rate_max_charge_dc, pb.inverter_limit), original))
    warnings = [message for message in logged if "is not numeric, skipping" in message]
    if len(warnings) != 3:
        t39_errors.append("expected 3 'is not numeric' warnings, got {}: {}".format(len(warnings), warnings))
    if t39_errors:
        for error in t39_errors:
            print("ERROR T39: {}".format(error))
        failed += 1
    else:
        print("PASS T39: apply_hardware_overrides() rejects non-finite soc_max, charge and inverter limit values")

    # ------------------------------------------------------------------
    # T40: run_single()'s containment paths: a tariff with no name is skipped with a warning,
    #      fetch_sensor=True refreshes the live sensors once per tariff, and an error while
    #      setting the tariff up ends that tariff's comparison with an empty result instead of the run
    # ------------------------------------------------------------------
    t40_errors = []
    # A nameless tariff: warned about and skipped before anything is fetched
    cmp, pb = _make_compare()
    logged = []
    pb.log = logged.append
    cmp.log = logged.append
    result = cmp.run_single({"id": "no_name"}, {}, {}, 48 * 60, fetch_sensor=False)
    if result is not None or not any("Compare tariff name not found" in message for message in logged):
        t40_errors.append("a nameless tariff should warn and return None, got {} / {}".format(result, logged))
    # fetch_sensor=True: the live sensor fetch runs once for the tariff and the result carries the tariff's name
    cmp, pb = _make_compare()
    sensor_calls = []
    pb.iboost_enable = False
    pb.fetch_sensor_data = lambda save=True: sensor_calls.append(save)
    pb.fetch_config_options = lambda: None
    cmp.fetch_config = lambda tariff: None
    cmp.apply_hardware_overrides = lambda tariff, pb: None
    cmp.fetch_rates = lambda tariff, base_import, base_export, *args: True
    cmp.recompute_car_charging = lambda slots: None
    cmp.run_scenario = lambda end_record, standing_charge=None: {"cost": 0, "metric": 0}
    result = cmp.run_single({"name": "T", "id": "t"}, {}, {}, 48 * 60, fetch_sensor=True)
    if sensor_calls != [False] or result.get("existing_tariff") is not True or result.get("name") != "T":
        t40_errors.append("fetch_sensor=True should fetch sensors once and report the tariff, got {} / {}".format(sensor_calls, result))
    # A ValueError from fetch_rates() is contained: the tariff gets an empty result, the run continues
    cmp, pb = _make_compare()
    logged = []
    pb.log = logged.append
    cmp.log = logged.append
    cmp.fetch_config = lambda tariff: None

    def raising_fetch_rates(*args, **kwargs):
        """Stand-in for fetch_rates() that fails the way a bad rate source does."""
        raise ValueError("bad rates")

    cmp.fetch_rates = raising_fetch_rates
    result = cmp.run_single({"name": "T", "id": "t"}, {}, {}, 48 * 60, fetch_sensor=False)
    if result != {} or not any("Error setting up comparison" in message for message in logged):
        t40_errors.append("a ValueError should be contained to an empty result, got {} / {}".format(result, logged))
    if pb.statuses != [("Warn: Compare could not set up tariff t: ValueError: bad rates", True)]:
        t40_errors.append("a contained failure should be shown on the status sensor, got {}".format(pb.statuses))
    # The steps before fetch_rates() are contained as well, and stop the tariff there; a fault in the planning engine is not
    for step in ("fetch_config", "fetch_sensor_data", "apply_hardware_overrides", "run_scenario"):
        cmp, pb = _make_compare()
        pb.iboost_enable = False
        pb.fetch_sensor_data = lambda save=True: None
        cmp.fetch_config = lambda tariff: None
        cmp.apply_hardware_overrides = lambda tariff, pb: None
        cmp.fetch_rates = lambda *args: True
        cmp.recompute_car_charging = lambda slots: None
        cmp.run_scenario = lambda end_record, standing_charge=None: {"cost": 0, "metric": 0}
        setattr(pb if step == "fetch_sensor_data" else cmp, step, raising_fetch_rates)
        try:
            result = cmp.run_single({"name": "T", "id": "t"}, {}, {}, 48 * 60, fetch_sensor=True)
        except ValueError:
            result = "raised"
        expected = ("raised", []) if step == "run_scenario" else ({}, [("Warn: Compare could not set up tariff t: ValueError: bad rates", True)])
        if (result, pb.statuses) != expected:
            t40_errors.append("a failure in {} should give {}, got {}".format(step, expected, (result, pb.statuses)))
    if t40_errors:
        for error in t40_errors:
            print("ERROR T40: {}".format(error))
        failed += 1
    else:
        print("PASS T40: run_single() skips a nameless tariff, fetches sensors when asked and contains a setup failure")

    # ------------------------------------------------------------------
    # T41: load_yaml() contains a corrupt comparisons.yaml: the error is logged, the in-memory
    #      comparisons survive (empty) and nothing is published
    # ------------------------------------------------------------------
    cmp, pb = _make_compare()
    logged = []
    pb.log = logged.append
    cmp.log = logged.append
    published = []
    cmp.dashboard_item = lambda entity_id, **kwargs: published.append(entity_id)
    with tempfile.TemporaryDirectory() as temp_dir:
        with open(os.path.join(temp_dir, "comparisons.yaml"), "w") as f:
            f.write("comparisons: [unclosed")
        cmp.config_root = temp_dir
        cmp.load_yaml()
    t41_errors = []
    if cmp.comparisons != {}:
        t41_errors.append("comparisons should stay empty after a corrupt file, got {}".format(cmp.comparisons))
    if not any("Error loading comparisons" in message for message in logged):
        t41_errors.append("expected an 'Error loading comparisons' warning, got {}".format(logged))
    if published:
        t41_errors.append("nothing should be published for a corrupt file, got {}".format(published))
    if t41_errors:
        for error in t41_errors:
            print("ERROR T41: {}".format(error))
        failed += 1
    else:
        print("PASS T41: load_yaml() contains a corrupt comparisons.yaml")

    # ------------------------------------------------------------------
    # T42: publish_only() republishes the saved comparisons: an empty compare_list publishes
    #      nothing, a populated one selects the best tariff and updates its entity
    # ------------------------------------------------------------------
    cmp, pb = _make_compare()
    published = []
    cmp.dashboard_item = lambda entity_id, **kwargs: published.append(entity_id)
    pb.get_arg = lambda key, default=None: [] if key == "compare_list" else default
    cmp.publish_only()
    t42_errors = []
    if published:
        t42_errors.append("an empty compare_list should publish nothing, got {}".format(published))
    pb.get_arg = lambda key, default=None: [{"id": "t", "name": "T"}] if key == "compare_list" else default
    cmp.comparisons = {"t": {"name": "T", "cost": 1.0, "metric": 0.5}}
    cmp.publish_only()
    if published != ["predbat.compare_tariff_t"]:
        t42_errors.append("expected the compare entity to be updated, got {}".format(published))
    if cmp.comparisons["t"].get("best") is not True:
        t42_errors.append("the best tariff should be flagged, got {}".format(cmp.comparisons["t"]))
    if t42_errors:
        for error in t42_errors:
            print("ERROR T42: {}".format(error))
        failed += 1
    else:
        print("PASS T42: publish_only() publishes nothing for an empty compare_list and updates the entity otherwise")

    # ------------------------------------------------------------------
    # T43: recompute_car_charging() rebuilds each car's plan from the live cycle's planned/now
    #      state: the totalled kWh becomes the fill limit, a planned car is re-planned, and the
    #      first exclusive car ends the loop leaving the others untouched
    # ------------------------------------------------------------------
    cmp, pb = _make_compare()
    pb.num_cars = 2
    pb.car_charging_slots = [[]]
    pb.car_charging_now_slots = [[{"start": 0}]]
    pb.car_charging_planned = [True, True]
    pb.car_charging_now = [False, False]
    pb.car_charging_soc = [0.0, 50.0]
    pb.car_charging_limit = [50.0, 50.0]
    pb.car_charging_battery_size = [100.0, 100.0]
    pb.car_charging_exclusive = [True, False]
    pb.car_charging_plan_smart = [False, False]
    pb.low_rates_tariff = {}
    plan_calls = []
    pb.plan_car_charging = lambda car_n, rates: plan_calls.append((car_n, rates)) or [{"start": 0, "end": 30, "kwh": 5.0}]
    cmp.recompute_car_charging([[{"kwh": 5.0}], []])
    t43_errors = []
    if pb.car_charging_limit != [5.0, 50.0]:
        t43_errors.append("car limits should be [5.0, 50.0] (the second car untouched by the exclusive break), got {}".format(pb.car_charging_limit))
    if pb.car_charging_plan_smart != [True, False]:
        t43_errors.append("car 0 should be re-planned and car 1 left alone, got {}".format(pb.car_charging_plan_smart))
    if plan_calls != [(0, {})]:
        t43_errors.append("plan_car_charging() should be called once for car 0 with the low rate tariff, got {}".format(plan_calls))
    if pb.car_charging_slots[0] != [{"start": 0, "end": 30, "kwh": 5.0}] or pb.car_charging_slots[1] != []:
        t43_errors.append("car slots should be the new plan for car 0 and empty for car 1, got {}".format(pb.car_charging_slots))
    if t43_errors:
        for error in t43_errors:
            print("ERROR T43: {}".format(error))
        failed += 1
    else:
        print("PASS T43: recompute_car_charging() totals the kWh, re-plans a planned car and stops at the first exclusive one")

    # ------------------------------------------------------------------
    # T44: run_all() with an empty compare_list returns without touching the live instance
    # ------------------------------------------------------------------
    cmp, pb = _make_compare()
    select_best_calls = []
    cmp.select_best = lambda *args, **kwargs: select_best_calls.append(1)
    pb.get_arg = lambda key, default=None: default
    cmp.run_all(fetch_sensor=False)
    if select_best_calls:
        print("ERROR T44: an empty compare_list should end run_all() before any comparison, got {} select_best calls".format(len(select_best_calls)))
        failed += 1
    else:
        print("PASS T44: run_all() ends immediately for an empty compare_list")

    # ------------------------------------------------------------------
    # T45: run_all() carries the prior result's starting SoC into today's re-run and the prior
    #      ending SoC into a new day's run - the comparison's own SoC baseline, not the live one
    # ------------------------------------------------------------------
    start_socs = []
    saved_plan_valid, saved_pending = my_predbat.plan_valid, my_predbat.update_pending
    comparison = Compare.__new__(Compare)
    comparison.pb = my_predbat
    comparison.log = my_predbat.log
    comparison.live_saving_state = None
    comparison.run_single = lambda tariff, *args, **kwargs: start_socs.append(kwargs.get("start_soc")) or {"date": "2026-01-01", "soc": 1.0, "soc_start": 1.0, "best": False}
    comparison.select_best = lambda *args, **kwargs: None
    comparison.save_yaml = lambda: None
    comparison.publish_data = lambda: None
    with patch.object(my_predbat, "get_arg", side_effect=lambda key, default=None, *args, **kwargs: [{"id": "t", "name": "T"}] if key == "compare_list" else default):
        try:
            comparison.comparisons = {"t": {"date": datetime.now().strftime("%Y-%m-%d"), "soc_start": 7.5, "soc": 3.0}}
            comparison.run_all(fetch_sensor=False)
            comparison.comparisons = {"t": {"date": "2020-01-01", "soc": 3.0, "soc_start": 9.9}}
            comparison.run_all(fetch_sensor=False)
        finally:
            my_predbat.plan_valid, my_predbat.update_pending = saved_plan_valid, saved_pending
    if start_socs != [7.5, 3.0]:
        print("ERROR T45: expected the today-prior soc_start then the yesterday-prior soc, got {}".format(start_socs))
        failed += 1
    else:
        print("PASS T45: run_all() reuses today's prior starting SoC and carries a new day's prior ending SoC")

    # ------------------------------------------------------------------
    # T46: publish_data - the entity id published for a tariff is always a
    #      valid Home Assistant one. An id containing a slash used to be
    #      published verbatim, so /api/states/predbat.compare_tariff_IGO/Prime
    #      matched no route and logged a 404 warning twice per cycle (#5133)
    # ------------------------------------------------------------------
    # Home Assistant's own entity id rule: lowercase/digits/single underscores, no leading
    # or trailing underscore in either the domain or the object id
    valid_entity_id = re.compile(r"^(?!.+__)(?!_)[\da-z_]+(?<!_)\.(?!_)[\da-z_]+(?<!_)$")
    for tariff_id, expected_entity in [
        ("IGO/Prime", "predbat.compare_tariff_igo_prime"),
        ("igo_prime", "predbat.compare_tariff_igo_prime"),
        ("Agile - Fixed", "predbat.compare_tariff_agile_fixed"),
        ("flux ", "predbat.compare_tariff_flux"),
    ]:
        cmp, pb = _make_compare()
        pb.args["compare_list"] = [{"id": tariff_id, "name": "Test tariff"}]
        # Keyed as run_all() stores it: valid_compare_list() strips the id first (#5472)
        stored_id = tariff_id.strip()
        cmp.comparisons = {stored_id: {"cost": 12.3, "name": "Test tariff"}}
        cmp.publish_data()

        published = [item["entity"] for item in pb.published]
        if published != [expected_entity]:
            print("ERROR T46: tariff id '{}' should publish to [{}], got {}".format(tariff_id, expected_entity, published))
            failed += 1
        elif not valid_entity_id.match(published[0]):
            print("ERROR T46: tariff id '{}' published invalid entity id {}".format(tariff_id, published[0]))
            failed += 1
        elif cmp.comparisons.get(stored_id, {}).get("entity_id") != expected_entity:
            print("ERROR T46: stored entity_id should be {}, got {} (the web Compare page reads history from it)".format(expected_entity, cmp.comparisons.get(stored_id, {}).get("entity_id")))
            failed += 1
        else:
            print("PASS T46: tariff id '{}' publishes to {}".format(tariff_id, expected_entity))

    # ------------------------------------------------------------------
    # T47: publish_data - a stored result whose tariff id is no longer in
    #      compare_list is dropped rather than republished every cycle.
    #      comparisons.yaml is reloaded at startup, so before this a renamed
    #      id kept being published for as long as the file survived (#5133)
    # ------------------------------------------------------------------
    cmp, pb = _make_compare()
    pb.args["compare_list"] = [{"id": "igo_prime", "name": "Current tariff"}]
    cmp.comparisons = {
        "igo_prime": {"cost": 10.0, "name": "Current tariff"},
        "old_renamed_id": {"cost": 11.0, "name": "Tariff removed from apps.yaml"},
    }
    cmp.publish_data()

    published = [item["entity"] for item in pb.published]
    if "old_renamed_id" in cmp.comparisons:
        print("ERROR T47: stored result for a tariff no longer in compare_list should be discarded, comparisons are {}".format(list(cmp.comparisons)))
        failed += 1
    elif "igo_prime" not in cmp.comparisons:
        print("ERROR T47: the tariff still in compare_list was discarded, comparisons are {}".format(list(cmp.comparisons)))
        failed += 1
    elif published != ["predbat.compare_tariff_igo_prime"]:
        print("ERROR T47: only the tariff still in compare_list should be published, got {}".format(published))
        failed += 1
    else:
        print("PASS T47: stored results for tariffs dropped from compare_list are not republished")

    # ------------------------------------------------------------------
    # T48: publish_data - an empty compare_list means compare is not
    #      configured, not that every tariff was removed, so stored results
    #      must survive it (otherwise commenting out compare_list for a run
    #      would throw away the history behind the Compare page)
    # ------------------------------------------------------------------
    cmp, pb = _make_compare()
    pb.args["compare_list"] = []
    cmp.comparisons = {"igo_prime": {"cost": 10.0, "name": "Current tariff"}}
    cmp.publish_data()

    if "igo_prime" not in cmp.comparisons:
        print("ERROR T48: an empty compare_list should not discard stored comparisons")
        failed += 1
    else:
        print("PASS T48: an empty compare_list leaves stored comparisons alone")

    # ------------------------------------------------------------------
    # T49: publish_data - an id with no characters usable in an entity id is
    #      skipped rather than publishing predbat.compare_tariff_ (a trailing
    #      underscore, which Home Assistant rejects just as it does a slash)
    # ------------------------------------------------------------------
    cmp, pb = _make_compare()
    pb.args["compare_list"] = [{"id": "///", "name": "Broken id"}, {"id": "igo_prime", "name": "Current tariff"}]
    cmp.comparisons = {"///": {"cost": 10.0, "name": "Broken id"}, "igo_prime": {"cost": 11.0, "name": "Current tariff"}}
    cmp.publish_data()

    published = [item["entity"] for item in pb.published]
    if published != ["predbat.compare_tariff_igo_prime"]:
        print("ERROR T49: an unusable tariff id should be skipped and the rest still published, got {}".format(published))
        failed += 1
    else:
        print("PASS T49: a tariff id with no usable characters is skipped without blocking the others")

    # ------------------------------------------------------------------
    # T50: prune_comparisons - a compare_list entry with an explicit null id
    #      is not something to keep results for. run_all stores that entry's
    #      result under the key None, and 'None' slugs to a real entity name,
    #      so without skipping it predbat.compare_tariff_none gets published
    # ------------------------------------------------------------------
    cmp, pb = _make_compare()
    pb.args["compare_list"] = [{"id": "igo_prime", "name": "Current tariff"}, {"id": None, "name": "Half typed entry"}]
    cmp.comparisons = {
        "igo_prime": {"cost": 10.0, "name": "Current tariff", "soc_start": 4.0},
        None: {"cost": 11.0, "name": "Half typed entry"},
    }
    cmp.publish_data()

    published = [item["entity"] for item in pb.published]
    if "igo_prime" not in cmp.comparisons or cmp.comparisons["igo_prime"].get("soc_start") != 4.0:
        print("ERROR T50: a half typed compare_list entry should not cost the other tariffs their stored results, comparisons are {}".format(list(cmp.comparisons)))
        failed += 1
    elif None in cmp.comparisons:
        print("ERROR T50: the result stored under a null id should be discarded, comparisons are {}".format(list(cmp.comparisons)))
        failed += 1
    elif published != ["predbat.compare_tariff_igo_prime"]:
        print("ERROR T50: a null id must not publish a sensor of its own, got {}".format(published))
        failed += 1
    else:
        print("PASS T50: a compare_list entry with a null id neither publishes nor keeps a stored result")

    # ------------------------------------------------------------------
    # T50b: prune_comparisons - a compare_list where no entry has a usable
    #       id is treated like an empty one, rather than wiping everything.
    #       get("id", "") returns the key's real value, so a missing id put
    #       "" in the wanted set and made every genuine result look stale
    # ------------------------------------------------------------------
    for broken_entry, description in [({"name": "No id at all"}, "missing id"), ({"id": None, "name": "Half typed entry"}, "null id")]:
        cmp, pb = _make_compare()
        pb.args["compare_list"] = [broken_entry]
        cmp.comparisons = {"igo_prime": {"cost": 10.0, "name": "Current tariff"}}
        cmp.publish_data()

        if "igo_prime" not in cmp.comparisons:
            print("ERROR T50b: a compare_list holding only a {} entry should not discard stored comparisons".format(description))
            failed += 1
        else:
            print("PASS T50b: a compare_list holding only a {} entry leaves stored comparisons alone".format(description))

    # ------------------------------------------------------------------
    # T50c: prune_comparisons - an id that is present but reduces to an
    #       empty slug ('///') matches no real tariff any more than a null
    #       one does, so a compare_list holding only such ids leaves stored
    #       results alone. Alongside real tariffs, a configured '///' keeps
    #       its own result while a removed one ('!!!') is still discarded
    # ------------------------------------------------------------------
    cmp, pb = _make_compare()
    pb.args["compare_list"] = [{"id": "///", "name": "Broken id"}]
    cmp.comparisons = {"igo_prime": {"cost": 10.0, "name": "Current tariff"}}
    cmp.publish_data()

    if "igo_prime" not in cmp.comparisons:
        print("ERROR T50c: a compare_list holding only an id with no usable characters should not discard stored comparisons")
        failed += 1
    else:
        print("PASS T50c: a compare_list holding only an id with no usable characters leaves stored comparisons alone")

    cmp, pb = _make_compare()
    pb.args["compare_list"] = [{"id": "///", "name": "Broken id"}, {"id": "igo_prime", "name": "Current tariff"}]
    cmp.comparisons = {
        "///": {"cost": 10.0, "name": "Broken id"},
        "igo_prime": {"cost": 11.0, "name": "Current tariff"},
        "!!!": {"cost": 12.0, "name": "Removed broken id"},
    }
    cmp.publish_data()

    if sorted(cmp.comparisons) != ["///", "igo_prime"]:
        print("ERROR T50c: a configured '///' should keep its result and a removed '!!!' lose it, comparisons are {}".format(list(cmp.comparisons)))
        failed += 1
    else:
        print("PASS T50c: ids with no usable characters are kept or discarded by whether they are still configured")

    # ------------------------------------------------------------------
    # T51: prune_comparisons - a rename that publishes to the same sensor
    #      ('Agile' -> 'agile') moves the stored result to the new id. Both
    #      run_all's prior-SoC lookup and the web Compare page read results
    #      by the id in compare_list, so leaving it under 'Agile' lost both
    # ------------------------------------------------------------------
    cmp, pb = _make_compare()
    pb.args["compare_list"] = [{"id": "agile", "name": "Agile"}]
    cmp.comparisons = {"Agile": {"cost": 10.0, "name": "Agile", "soc_start": 4.0}}
    cmp.publish_data()

    published = [item["entity"] for item in pb.published]
    if "Agile" in cmp.comparisons or cmp.get_comparison("agile").get("soc_start") != 4.0:
        print("ERROR T51: a rename that publishes to the same entity should move its stored result to the new id, comparisons are {}".format(list(cmp.comparisons)))
        failed += 1
    elif published != ["predbat.compare_tariff_agile"]:
        print("ERROR T51: the renamed tariff should still publish to predbat.compare_tariff_agile, got {}".format(published))
        failed += 1
    else:
        print("PASS T51: a case-only rename keeps its stored result under the id compare_list now uses")

    # ------------------------------------------------------------------
    # T51b: prune_comparisons - once the new id has a result of its own the
    #       old one is discarded rather than kept beside it. The two slug
    #       alike, so the old result would win the collision in publish_data
    #       and its figures be published in place of every new run's
    # ------------------------------------------------------------------
    cmp, pb = _make_compare()
    pb.args["compare_list"] = [{"id": "agile", "name": "Agile"}]
    cmp.comparisons = {"Agile": {"cost": 10.0, "name": "Agile"}, "agile": {"cost": 12.0, "name": "Agile"}}
    cmp.publish_data()

    published = [(item["entity"], item["state"]) for item in pb.published]
    if list(cmp.comparisons) != ["agile"]:
        print("ERROR T51b: the result under the old id should be discarded once the new id has its own, comparisons are {}".format(list(cmp.comparisons)))
        failed += 1
    elif published != [("predbat.compare_tariff_agile", 12.0)]:
        print("ERROR T51b: the new id's own result should be the one published, got {}".format(published))
        failed += 1
    else:
        print("PASS T51b: a renamed tariff's old result gives way to the new id's own")

    # ------------------------------------------------------------------
    # T52: publish_data - two ids that reduce to the same entity id would
    #      otherwise take turns overwriting one sensor, so both rows of the
    #      Compare page read one merged history. Publish the first, warn
    #      about the pair and leave the second without an entity_id
    # ------------------------------------------------------------------
    cmp, pb = _make_compare()
    pb.args["compare_list"] = [{"id": "IGO/Prime", "name": "A"}, {"id": "IGO Prime", "name": "B"}]
    cmp.comparisons = {
        "IGO/Prime": {"cost": 10.0, "name": "A"},
        "IGO Prime": {"cost": 11.0, "name": "B", "entity_id": "predbat.compare_tariff_igo_prime"},
    }
    cmp.publish_data()

    published = [item["entity"] for item in pb.published]
    collision_warnings = [msg for msg in pb.logs if "both publish to" in msg]
    if published != ["predbat.compare_tariff_igo_prime"]:
        print("ERROR T52: colliding ids should publish one sensor only, got {}".format(published))
        failed += 1
    elif cmp.comparisons["IGO Prime"].get("entity_id"):
        print("ERROR T52: the tariff that lost the collision should hold no entity_id, got {}".format(cmp.comparisons["IGO Prime"].get("entity_id")))
        failed += 1
    elif len(collision_warnings) != 1 or "IGO Prime" not in collision_warnings[0] or "IGO/Prime" not in collision_warnings[0]:
        print("ERROR T52: expected one warning naming both colliding ids, got {}".format(collision_warnings))
        failed += 1
    else:
        print("PASS T52: colliding tariff ids publish once and warn naming both ids")

    # ------------------------------------------------------------------
    # T53: publish_data - the skip path clears any entity_id left in the
    #      stored result, so the web Compare page stops fetching history
    #      for a sensor nothing writes to any more
    # ------------------------------------------------------------------
    cmp, pb = _make_compare()
    pb.args["compare_list"] = [{"id": "///", "name": "Broken id"}]
    cmp.comparisons = {"///": {"cost": 10.0, "name": "Broken id", "entity_id": "predbat.compare_tariff_///"}}
    cmp.publish_data()

    published = [item["entity"] for item in pb.published]
    if published:
        print("ERROR T53: an unusable tariff id should publish nothing, got {}".format(published))
        failed += 1
    elif "entity_id" in cmp.comparisons["///"]:
        print("ERROR T53: a stale entity_id should be dropped when the tariff is skipped, got {}".format(cmp.comparisons["///"]["entity_id"]))
        failed += 1
    else:
        print("PASS T53: skipping a tariff drops the stale entity_id from its stored result")

    # ------------------------------------------------------------------
    # T54: publish_data runs every 5 minutes, so a warning about a static
    #      config problem must be logged once rather than on every cycle
    # ------------------------------------------------------------------
    cmp, pb = _make_compare()
    pb.args["compare_list"] = [{"id": "///", "name": "Broken id"}]
    cmp.comparisons = {"///": {"cost": 10.0, "name": "Broken id"}}
    cmp.publish_data()
    cmp.publish_data()

    unusable_warnings = [msg for msg in pb.logs if "no characters usable" in msg]
    if len(unusable_warnings) != 1:
        print("ERROR T54: the unusable id warning should be logged once, got {} of them".format(len(unusable_warnings)))
        failed += 1
    else:
        print("PASS T54: a static config warning is logged once, not on every publish cycle")

    # ------------------------------------------------------------------
    # T55: run_all() publishes before saving, otherwise comparisons.yaml is
    #      written before prune_comparisons has run and keeps a removed
    #      tariff (and a missing entity_id) for an extra run (#5133)
    # ------------------------------------------------------------------
    run_all_source = inspect.getsource(Compare.run_all)
    publish_data_idx = run_all_source.find("self.publish_data()")
    save_yaml_idx = run_all_source.find("self.save_yaml()")
    if publish_data_idx < 0 or save_yaml_idx < 0:
        print("ERROR T55: could not locate the publish/save calls in run_all() source - test may need updating")
        failed += 1
    elif publish_data_idx > save_yaml_idx:
        print("ERROR T55: run_all() must call publish_data() before save_yaml() so the saved file reflects the prune")
        failed += 1
    else:
        print("PASS T55: run_all() publishes (and prunes) before saving comparisons.yaml")

    # ------------------------------------------------------------------
    # T56: run_all() starts a renamed tariff ('Agile' -> 'agile') from the
    #      SoC carried forward in its stored result. The prior result is
    #      looked up by the id in compare_list, so without the rename being
    #      resolved first the tariff fell back to the midnight SoC
    # ------------------------------------------------------------------
    # Run on the real instance, as T45 does: run_all() snapshots and restores the full live state around the comparison
    start_socs = []
    saved_plan_valid, saved_pending = my_predbat.plan_valid, my_predbat.update_pending
    comparison = Compare.__new__(Compare)
    comparison.pb = my_predbat
    comparison.log = my_predbat.log
    comparison.live_saving_state = None
    comparison.warnings_logged = set()
    comparison.run_single = lambda tariff, *args, **kwargs: start_socs.append(kwargs.get("start_soc")) or {"cost": 9.0, "metric": 9.0, "name": tariff["name"]}
    comparison.select_best = lambda *args, **kwargs: None
    comparison.save_yaml = lambda: None
    comparison.publish_data = lambda: None
    # Dated an earlier day, so run_all carries its predicted end SoC forward as today's start
    comparison.comparisons = {"Agile": {"cost": 10.0, "metric": 10.0, "name": "Agile", "date": "2000-01-01 00:00:00", "soc": 3.0}}
    with patch.object(my_predbat, "get_arg", side_effect=lambda key, default=None, *args, **kwargs: [{"id": "agile", "name": "Agile"}] if key == "compare_list" else default):
        try:
            comparison.run_all(fetch_sensor=False)
        finally:
            my_predbat.plan_valid, my_predbat.update_pending = saved_plan_valid, saved_pending

    if start_socs != [3.0]:
        print("ERROR T56: a renamed tariff should start from the SoC carried forward in its stored result (3.0), got {}".format(start_socs))
        failed += 1
    elif list(comparison.comparisons) != ["agile"]:
        print("ERROR T56: the new run should be stored under the configured id only, comparisons are {}".format(list(comparison.comparisons)))
        failed += 1
    else:
        print("PASS T56: run_all() carries the start SoC forward across a case-only rename")

    # ------------------------------------------------------------------
    # T57: prune_comparisons reads compare_list through valid_compare_list(), the
    #      same as run_all(), which stores results under the id as a stripped
    #      string (#5472). Reading the raw list made a numeric or padded id look
    #      like a rename of its own stored result and moved it to the raw key
    # ------------------------------------------------------------------
    cmp, pb = _make_compare()
    pb.args["compare_list"] = [{"id": 2024, "name": "Numeric id"}, {"id": " flux ", "name": "Padded id"}]
    cmp.comparisons = {"2024": {"cost": 10.0, "name": "Numeric id"}, "flux": {"cost": 11.0, "name": "Padded id"}}
    cmp.prune_comparisons()
    if sorted(cmp.comparisons, key=str) != ["2024", "flux"]:
        print("ERROR T57: stored results should stay under the checked ids '2024' and 'flux', comparisons are {}".format(list(cmp.comparisons)))
        failed += 1
    else:
        print("PASS T57: a numeric or padded id keeps its stored result under the id run_all() uses")

    # Last, as it sets up a real prediction on the shared instance
    failed += test_compare_plan_standing_charge(my_predbat)

    if failed:
        print("**** compare tests FAILED: {} errors ****\n".format(failed))
    else:
        print("**** compare tests PASSED ****\n")
    return failed
