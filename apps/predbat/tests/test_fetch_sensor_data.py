# -----------------------------------------------------------------------------
# Predbat Home Battery System
# Copyright Trefor Southwell 2026 - All Rights Reserved
# This application maybe used for personal use only and not for commercial use
# -----------------------------------------------------------------------------
# fmt: off
# pylint: disable=consider-using-f-string
# pylint: disable=line-too-long
# pylint: disable=attribute-defined-outside-init
"""
Behaviour-class tests for the branches of fetch_sensor_data(): the alert feed hand-off, the iBoost sensor
read and smart plan, the Octopus saving/free and Axle session change detection that forces a replan, the
import/export rate source selection (fixed URL, metric entity, Energi Data Service, Strømligning, the basic
fallback), the gas and carbon intensity reads, the load source bands, and the change-detection tail.

Every date fixture derives from the component's own clock (my_predbat.midnight_utc), never from a hardcoded
weekday name (the wave-0 lesson, PR #6627). Every monkeypatch is undone by the _run_fetch() harness's finally
block, so the tests stay order-independent (#5079). No network: every rate source is fed from a seeded entity
or a patched method.
"""

from datetime import timedelta

# Args that select the load source or read history; the harness pops them before each run so every run
# starts from a known load source, whatever the fixture's default args hold.
LOAD_SOURCE_ARGS = ("load_today", "load_forecast", "ge_cloud_data", "load_power", "load_ml_enable", "load_ml_source", "iboost_energy_today", "battery_temperature_history", "import_today", "export_today", "pv_today")

# Args that select an import/export/gas rate source; the harness pops them too, so each rate-source test
# exercises exactly the source it configures.
RATE_SOURCE_ARGS = (
    "rates_import_octopus_url",
    "metric_octopus_import",
    "metric_energidataservice_import",
    "metric_stromligning_import_today",
    "metric_stromligning_import_tomorrow",
    "rates_export_octopus_url",
    "metric_octopus_export",
    "metric_energidataservice_export",
    "metric_stromligning_export_today",
    "metric_stromligning_export_tomorrow",
    "rates_import",
    "rates_export",
    "metric_octopus_gas",
    "rates_gas",
    "carbon_intensity",
    # URL sources the fixture's default args carry: popped so no run reaches the network
    "octopus_free_url",
    "futurerate_url",
)


class _AlertFeedStub:
    """Stand-in for the alert_feed component: records each process_alerts() call and returns a fixed outcome."""

    def __init__(self, alerts, keep):
        """Hold the outcome process_alerts() returns and the list its calls are recorded in."""
        self.alerts = alerts
        self.keep = keep
        self.calls = []

    def process_alerts(self, minutes_now, midnight_utc, testing=False):
        """Record the clock the fetch passed and return the configured alerts and keep floors."""
        self.calls.append((minutes_now, midnight_utc))
        return self.alerts, self.keep


class _Components:
    """Minimal components registry: get_component() returns the stub held under each name, None for any other."""

    def __init__(self, **components):
        """Hold the components by their registry name."""
        self._components = components

    def get_component(self, name):
        """The component registered under name, None for any other."""
        return self._components.get(name)


def _iso(my_predbat, **kwargs):
    """An ISO timestamp kwargs after the fixture's midnight, derived from the component's own clock."""
    return (my_predbat.midnight_utc + timedelta(**kwargs)).isoformat()


def _check(failed, condition, message):
    """Print OK/ERROR for a single assertion and accumulate the failure count."""
    if condition:
        return failed
    print("ERROR: {}".format(message))
    return failed + 1


def _cumulative_history(my_predbat, state_at):
    """A cumulative kWh history of 5-minute records, from 30 days back to the fixture's now."""
    history = []
    start = my_predbat.midnight_utc - timedelta(days=29)
    count = 0
    while start + timedelta(minutes=count) <= my_predbat.now_utc:
        when = start + timedelta(minutes=count)
        history.append({"state": state_at(count), "last_updated": when.isoformat(), "attributes": {"unit_of_measurement": "kWh"}})
        count += 5
    return history


def _run_fetch(my_predbat, args=None, save=False, logs=None, statuses=None, patches=None, history=None, watch=(), runs=1, call=None):
    """
    Run the real fetch_sensor_data() runs times and return its (force_replan per run, watched attributes).

    The fixture's default args are stripped of every source-selecting key first, so each run exercises exactly
    the sources the test configures. history maps entity ids to record lists for the get_history_wrapper patch;
    entities not listed have no history. patches replaces instance attributes for the run (method stubs included)
    and watch names instance attributes captured after the last run, before the restore. call, when given, is run
    instead of fetch_sensor_data() with the instance as its argument, and its result is what each run records - for
    a test that drives a whole update_pred() cycle on the same setup. Everything is restored
    by the finally block, so the instance is left exactly as it was found. The __dict__ restore is shallow:
    nested objects a seeded run mutates in place (e.g. days_previous) are not restored; ha_interface.dummy_items
    now is, from an explicit snapshot, so a raise mid-run cannot leak seeded entities into later sub-tests.
    """
    saved_state = dict(my_predbat.__dict__)
    saved_args = dict(my_predbat.args)
    saved_items = dict(my_predbat.ha_interface.dummy_items)
    watched = {}
    replans = []
    history = history or {}

    def fake_history(entity_id=None, days=None, **kwargs):
        """The seeded history for entity_id, empty for any other entity."""
        records = history.get(entity_id)
        return [records] if records else []

    try:
        for key in LOAD_SOURCE_ARGS + RATE_SOURCE_ARGS:
            my_predbat.args.pop(key, None)
        if args:
            my_predbat.args.update(args)
        if patches:
            for name, value in patches.items():
                setattr(my_predbat, name, value)
        my_predbat.get_history_wrapper = fake_history
        if logs is not None:
            my_predbat.log = lambda message, *a, **k: logs.append(str(message))
        if statuses is not None:
            my_predbat.record_status = lambda message, **k: statuses.append(message)
        for _ in range(runs):
            replans.append(call(my_predbat) if call else my_predbat.fetch_sensor_data(save=save))
        for name in watch:
            watched[name] = my_predbat.__dict__[name] if name in my_predbat.__dict__ else None
    finally:
        my_predbat.args.clear()
        my_predbat.args.update(saved_args)
        my_predbat.ha_interface.dummy_items.clear()
        my_predbat.ha_interface.dummy_items.update(saved_items)
        for name in [name for name in my_predbat.__dict__ if name not in saved_state]:
            delattr(my_predbat, name)
        my_predbat.__dict__.update(saved_state)
    return replans, watched


def test_fetch_sensor_data(my_predbat):
    """
    Runner for the fetch_sensor_data() behaviour-class tests: alerts, iBoost, change detection,
    import/export rate sources, gas and carbon, load bands and the change-detection tail.
    """
    print("**** Running fetch_sensor_data behaviour tests ****")
    failed = 0
    failed += _test_alerts(my_predbat)
    failed += _test_iboost(my_predbat)
    failed += _test_change_detection(my_predbat)
    failed += _test_import_rate_sources(my_predbat)
    failed += _test_import_rates_lost(my_predbat)
    failed += _test_import_rates_lost_cycles(my_predbat)
    failed += _test_import_rates_lost_recovery(my_predbat)
    failed += _test_import_free_slot_plans(my_predbat)
    failed += _test_dispatch_withdrawn_replans(my_predbat)
    failed += _test_export_rate_sources(my_predbat)
    failed += _test_tariff_window_logs(my_predbat)
    failed += _test_export_rates_lost(my_predbat)
    failed += _test_gas_and_carbon(my_predbat)
    failed += _test_load_bands(my_predbat)
    failed += _test_tail_bands(my_predbat)
    failed += _test_heating_published(my_predbat)
    if failed:
        print("**** Some fetch_sensor_data behaviour tests FAILED ****")
    else:
        print("**** All fetch_sensor_data behaviour tests PASSED ****")
    return failed


def _test_alerts(my_predbat):
    """
    The alert feed component's processed alerts become self.alerts/self.alert_active_keep, and
    combine_active_keep() carries the alert keep floors into all_active_keep - the state the optimiser reads.
    """
    failed = 0
    print("*** Test: the alert feed component's alerts reach self.alerts and all_active_keep ***")
    alerts = [{"event": "Wind warning", "severity": "Severe"}]
    keep = {my_predbat.minutes_now: 100.0}
    stub = _AlertFeedStub(alerts, keep)

    _replans, watched = _run_fetch(my_predbat, args={"load_today": "sensor.load_today_test"}, patches={"components": _Components(alert_feed=stub)}, watch=("alerts", "alert_active_keep", "all_active_keep"))

    failed = _check(failed, watched["alerts"] == alerts, "self.alerts should hold the alert feed's alerts, got {!r}".format(watched["alerts"]))
    failed = _check(failed, watched["alert_active_keep"] == keep, "self.alert_active_keep should hold the alert feed's keep floors, got {!r}".format(watched["alert_active_keep"]))
    failed = _check(failed, stub.calls == [(my_predbat.minutes_now, my_predbat.midnight_utc)], "process_alerts should be called with the fetch's clock, got {!r}".format(stub.calls))
    failed = _check(failed, watched["all_active_keep"].get(my_predbat.minutes_now) == 100.0, "combine_active_keep should carry the alert keep floor into all_active_keep, got {!r}".format(watched["all_active_keep"]))

    # No components at all: the fetch completes and the alert feed is not asked again
    _run_fetch(my_predbat, args={"load_today": "sensor.load_today_test"}, patches={"components": None})
    failed = _check(failed, len(stub.calls) == 1, "no components: the alert feed must not be asked again, got {!r}".format(stub.calls))

    return failed


def _test_iboost(my_predbat):
    """
    The iboost_energy_today sensor's history sets iboost_today when the reading is at least a day old, and an
    enabled iBoost without solar/charging control gets a smart plan.
    """
    failed = 0
    print("*** Test: iBoost sensor read and smart plan ***")

    history = {"sensor.iboost_energy_today_test": _cumulative_history(my_predbat, lambda count: count / 60.0)}
    logs = []
    _replans, watched = _run_fetch(
        my_predbat,
        args={"load_today": "sensor.load_today_test", "iboost_energy_today": "sensor.iboost_energy_today_test", "iboost_enable": True},
        save=False,
        logs=logs,
        patches={"iboost_enable": True, "iboost_solar": False, "iboost_charging": False},
        history=history,
        watch=("iboost_energy_today", "iboost_today", "iboost_plan"),
    )

    failed = _check(failed, bool(watched["iboost_energy_today"]), "the iboost_energy_today sensor history should be read, got {!r}".format(watched["iboost_energy_today"]))
    failed = _check(failed, isinstance(watched["iboost_today"], float) and watched["iboost_today"] > 0, "the sensor reading is a day old, so iboost_today should be today's iBoost energy, got {!r}".format(watched["iboost_today"]))
    failed = _check(failed, any("iBoost energy today from sensor reads" in line for line in logs), "the iboost sensor read should be logged, got {!r}".format(logs[:20]))
    failed = _check(failed, isinstance(watched["iboost_plan"], list), "an enabled iBoost without solar/charging should get a smart plan, got {!r}".format(watched["iboost_plan"]))
    failed = _check(failed, any("iBoost iboost_solar False" in line for line in logs), "the iBoost plan should be logged, got {!r}".format(logs[:20]))

    return failed


def _test_change_detection(my_predbat):
    """
    Saving slot, free slot and Axle session changes each force a replan on the cycle they appear, and a stable
    second cycle with the same entities forces none - the change detection at the tail of fetch_sensor_data().
    """
    failed = 0
    print("*** Test: Octopus saving/free and Axle session change detection forces a replan ***")

    ha = my_predbat.ha_interface
    ha.dummy_items["event.predbat_saving_test"] = {"state": "off", "joined_events": [{"start": _iso(my_predbat, hours=16, minutes=30), "end": _iso(my_predbat, hours=17, minutes=30), "octopoints_per_kwh": 576}]}
    ha.dummy_items["sensor.predbat_free_test"] = {"state": "off", "events": [{"start": _iso(my_predbat, hours=18, minutes=30), "end": _iso(my_predbat, hours=19, minutes=30)}]}
    ha.dummy_items["sensor.predbat_axle_test"] = {"state": "off", "event_current": [{"start_time": _iso(my_predbat, hours=20), "end_time": _iso(my_predbat, hours=21), "import_export": "import", "pence_per_kwh": 5}]}
    args = {"load_today": "sensor.load_today_test", "octopus_saving_session": "event.predbat_saving_test", "octopus_free_session": "sensor.predbat_free_test", "axle_session": "sensor.predbat_axle_test"}

    logs = []
    replans, watched = _run_fetch(my_predbat, args=args, save=False, logs=logs, runs=2, watch=("octopus_saving_slots", "octopus_free_slots", "axle_sessions"))

    failed = _check(failed, replans[0] is True, "first cycle with new saving/free/Axle sessions should force a replan, got {!r}".format(replans[0]))
    failed = _check(failed, replans[1] is False, "a stable second cycle should force no replan, got {!r}".format(replans[1]))
    failed = _check(failed, sum("Octopus saving slots changed from" in line for line in logs) == 1, "the saving slot change should be logged exactly once: {!r}".format(logs))
    failed = _check(failed, sum("Octopus free slots changed from" in line for line in logs) == 1, "the free slot change should be logged exactly once: {!r}".format(logs))
    failed = _check(failed, sum("Axle sessions changed from" in line for line in logs) == 1, "the Axle session change should be logged exactly once: {!r}".format(logs))

    # The fetched sessions themselves: the joined saving session carries the rate the octopoints convert to
    # (576 octopoints/kWh over the default 8 octopoints/penny), the free session and the Axle event are kept
    failed = _check(failed, len(watched["octopus_saving_slots"]) == 1 and watched["octopus_saving_slots"][0]["rate"] == 72.0, "the joined saving session should become one 72.0 p/kWh slot, got {!r}".format(watched["octopus_saving_slots"]))
    failed = _check(failed, len(watched["octopus_free_slots"]) == 1 and watched["octopus_free_slots"][0]["rate"] == 0, "the free session should become one free slot, got {!r}".format(watched["octopus_free_slots"]))
    failed = _check(failed, len(watched["axle_sessions"]) == 1, "the Axle event should be kept, got {!r}".format(watched["axle_sessions"]))

    # Clean up the entities this test added, so later tests on the same instance see a clean store
    for entity_id in ("event.predbat_saving_test", "sensor.predbat_free_test", "sensor.predbat_axle_test"):
        ha.dummy_items.pop(entity_id, None)

    return failed


def _test_import_rate_sources(my_predbat):
    """
    The import rate source selection: a fixed URL is downloaded, a misconfigured metric entity is reported,
    Energi Data Service and Strømligning entities are read, and with no source at all the fetch reports the
    missing import rates.
    """
    failed = 0
    print("*** Test: import rate source selection ***")
    ha = my_predbat.ha_interface
    load_args = {"load_today": "sensor.load_today_test"}

    # A fixed URL: the fetch downloads the rates from it and builds rate_import from what comes back
    downloaded = []

    def fake_download(url):
        """Record the URL the fetch asked for and return a fixed per-minute rate dict."""
        downloaded.append(url)
        return {0: 15.5, 30: 16.25}

    logs = []
    _replans, watched = _run_fetch(my_predbat, args=dict(load_args, rates_import_octopus_url="https://example.invalid/import"), save=False, logs=logs, patches={"download_octopus_rates": fake_download}, watch=("rate_import",))
    failed = _check(failed, downloaded == ["https://example.invalid/import"], "the fetch should download the configured import URL, got {!r}".format(downloaded))
    failed = _check(failed, any("Downloading import rates directly from URL" in line for line in logs), "the URL download should be logged: {!r}".format(logs[:20]))
    failed = _check(failed, watched["rate_import"].get(0) == 15.5 and watched["rate_import"].get(30) == 16.25, "rate_import should hold the downloaded rates, got minute 0 {!r} / 30 {!r}".format(watched["rate_import"].get(0), watched["rate_import"].get(30)))

    # A misconfigured metric entity: no rates can be read, and the fetch reports them as missing
    ha.dummy_items["sensor.metric_octopus_import_broken"] = {"state": "15.5"}
    statuses = []
    _replans, watched = _run_fetch(my_predbat, args=dict(load_args, metric_octopus_import="sensor.metric_octopus_import_broken"), save=False, statuses=statuses, watch=("rate_import",))
    failed = _check(failed, any("metric_octopus_import not set correctly" in status for status in statuses), "a misconfigured metric_octopus_import should be recorded as an error, got {!r}".format(statuses))
    failed = _check(failed, watched["rate_import"] == {}, "a misconfigured metric_octopus_import with no basic rates should leave no import rates, got {!r}".format(watched["rate_import"]))
    failed = _check(failed, any("No import rate data provided" in status for status in statuses), "no import rate source should be recorded as an error, got {!r}".format(statuses))
    ha.dummy_items.pop("sensor.metric_octopus_import_broken", None)

    # A working metric entity: the rates are read from its rates attribute and flow to rate_import
    ha.dummy_items["sensor.metric_octopus_import"] = {"state": "on", "rates": [{"value_inc_vat": 25.5, "valid_from": _iso(my_predbat, hours=0), "valid_to": _iso(my_predbat, hours=1)}]}
    _replans, watched = _run_fetch(my_predbat, args=dict(load_args, metric_octopus_import="sensor.metric_octopus_import"), save=False, watch=("rate_import",))
    failed = _check(failed, watched["rate_import"].get(0) == 25.5, "the metric_octopus_import rate should reach minute 0, got {!r}".format(watched["rate_import"].get(0)))
    ha.dummy_items.pop("sensor.metric_octopus_import", None)

    # Energi Data Service: today's rates are read from the entity's raw_today attribute (use_cent keeps
    # the prices in pence rather than scaling pounds to pence)
    ha.dummy_items["sensor.edf_rates"] = {"state": "on", "use_cent": True, "raw_today": [{"hour": _iso(my_predbat, hours=0), "price": 20.0}, {"hour": _iso(my_predbat, hours=1), "price": 25.0}]}
    statuses = []
    _replans, watched = _run_fetch(my_predbat, args=dict(load_args, metric_energidataservice_import="sensor.edf_rates"), save=False, statuses=statuses, watch=("rate_import",))
    failed = _check(failed, watched["rate_import"].get(0) == 20.0, "the Energi Data Service rate should reach minute 0, got {!r}".format(watched["rate_import"].get(0)))
    failed = _check(failed, not any("metric_energidataservice_import not set correctly" in status for status in statuses), "a working Energi Data Service entity should record no error, got {!r}".format(statuses))

    # ... and an entity with no rate data is reported
    ha.dummy_items["sensor.edf_rates_broken"] = {"state": "on"}
    statuses = []
    _run_fetch(my_predbat, args=dict(load_args, metric_energidataservice_import="sensor.edf_rates_broken"), save=False, statuses=statuses)
    failed = _check(failed, any("metric_energidataservice_import not set correctly" in status for status in statuses), "an empty Energi Data Service entity should be recorded as an error, got {!r}".format(statuses))
    ha.dummy_items.pop("sensor.edf_rates", None)
    ha.dummy_items.pop("sensor.edf_rates_broken", None)

    # Strømligning: today's prices are read from the entity's prices_today attribute
    ha.dummy_items["sensor.stromligning_today"] = {"state": "on", "prices_today": [{"price": 30.0, "start": _iso(my_predbat, hours=0), "end": _iso(my_predbat, hours=1)}]}
    statuses = []
    _replans, watched = _run_fetch(my_predbat, args=dict(load_args, metric_stromligning_import_today="sensor.stromligning_today"), save=False, statuses=statuses, watch=("rate_import",))
    failed = _check(failed, watched["rate_import"].get(0) == 30.0, "the Strømligning rate should reach minute 0, got {!r}".format(watched["rate_import"].get(0)))

    # ... and an entity with no price data is reported
    ha.dummy_items["sensor.stromligning_today_broken"] = {"state": "on"}
    statuses = []
    _run_fetch(my_predbat, args=dict(load_args, metric_stromligning_import_today="sensor.stromligning_today_broken"), save=False, statuses=statuses)
    failed = _check(failed, any("metric_stromligning_import sensors not set correctly" in status for status in statuses), "empty Strømligning entities should be recorded as an error, got {!r}".format(statuses))
    ha.dummy_items.pop("sensor.stromligning_today", None)
    ha.dummy_items.pop("sensor.stromligning_today_broken", None)

    return failed


def _test_import_rates_lost(my_predbat):
    """
    #6813: when a running Predbat loses its import rate source (a component's rate sensor gone after an HA restart),
    the previous cycle's rate_min/rate_max/rate_average must not survive, or plan_once()'s "Import rates are all
    zero" guard never fires and the plan prices every import minute at 0 while still being paid to export.
    """
    failed = 0
    print("*** Test: losing the import rate source clears the stale rate stats (#6813) ***")
    ha = my_predbat.ha_interface
    args = {"load_today": "sensor.load_today_test", "metric_octopus_import": "sensor.metric_octopus_import_lost", "rates_export": [{"rate": 13.0}]}
    derived = ("rate_min_minute", "rate_max_minute", "rate_import_base")
    kept = ("rate_min_base", "rate_max_base", "rate_min_forward")
    watch = ("rate_import", "rate_min", "rate_max", "rate_average", "rate_import_tariff_max", "rate_export") + derived + kept

    # A working rate sensor sets the stats, as on the cycles before the restart
    ha.dummy_items["sensor.metric_octopus_import_lost"] = {"state": "on", "rates": [{"value_inc_vat": 25.81, "valid_from": _iso(my_predbat, hours=0), "valid_to": _iso(my_predbat, hours=48)}]}
    _replans, watched = _run_fetch(my_predbat, args=args, save=False, watch=watch)
    failed = _check(failed, watched["rate_max"] == 25.81 and watched["rate_min"] == 25.81, "a working import rate sensor should set rate_min/rate_max to its rate, got {!r}/{!r}".format(watched["rate_min"], watched["rate_max"]))
    failed = _check(
        failed,
        watched["rate_max_base"] == 25.81 and bool(watched["rate_import_base"]) and bool(watched["rate_min_forward"]),
        "a working import rate sensor should build the base and forward terms, got max_base {!r}".format(watched["rate_max_base"]),
    )

    # The sensor comes back without its rates attribute, on an instance still holding the last cycle's stats
    ha.dummy_items["sensor.metric_octopus_import_lost"] = {"state": "on"}
    statuses = []
    stale = {
        "rate_min": 7.0,
        "rate_max": 25.81,
        "rate_average": 15.0,
        "rate_import_tariff_max": 25.81,
        "rate_min_minute": 1650,
        "rate_max_minute": 990,
        "rate_min_base": 7.0,
        "rate_max_base": 25.81,
        "rate_import_base": {my_predbat.minutes_now: 25.81},
        "rate_min_forward": {my_predbat.minutes_now: 7.0},
    }
    _replans, watched = _run_fetch(my_predbat, args=args, save=False, statuses=statuses, patches=stale, watch=watch)
    ha.dummy_items.pop("sensor.metric_octopus_import_lost", None)

    failed = _check(failed, any("No import rate data provided" in status for status in statuses), "the lost import rates should be recorded as an error, got {!r}".format(statuses))
    failed = _check(failed, watched["rate_import"] == {}, "with the rate sensor empty there should be no import rates, got {!r}".format(watched["rate_import"]))
    failed = _check(failed, bool(watched["rate_export"]), "the manual export rates should still load, got {!r}".format(watched["rate_export"]))
    failed = _check(
        failed,
        watched["rate_min"] == 0 and watched["rate_max"] == 0 and watched["rate_average"] == 0,
        "with no import rates the stale stats must be cleared so the all-zero guard fires, got min {!r} max {!r} average {!r}".format(watched["rate_min"], watched["rate_max"], watched["rate_average"]),
    )
    failed = _check(failed, watched["rate_import_tariff_max"] == 0, "with no import rates rate_import_tariff_max must be cleared too, got {!r}".format(watched["rate_import_tariff_max"]))
    for name in derived:
        failed = _check(failed, not watched[name], "with no import rates {} must be back to its startup value, got {!r}".format(name, watched[name]))
    # The replacement-cost terms keep the last good tariff: the next cycle's load_octopus_slots() and battery_value_rate() read them
    for name in kept:
        failed = _check(failed, watched[name] == stale[name], "with no import rates {} must keep the last good tariff's value {!r}, got {!r}".format(name, stale[name], watched[name]))

    return failed


def _test_import_rates_lost_recovery(my_predbat):
    """
    #6813, the cycles either side of the gap: across rates, rates lost, rates back, (1) the lost cycle still values a
    stored kWh at the last good tariff's replacement cost rather than dropping to the export floor, and (2) the first
    cycle with the rates back reaches fetch_sensor_data_cars() - where load_octopus_slots() prices dispatch chunks at
    rate_min_base/rate_max_base while rate_import is still the lost cycle's empty table - with the last good base rates,
    not 0, so an Intelligent car plan published on that cycle is not priced at 0p.
    """
    failed = 0
    print("*** Test: the cycles either side of a lost import rate source keep the last good base rates (#6813) ***")
    ha = my_predbat.ha_interface
    sensor = "sensor.metric_octopus_import_recovery"
    args = {"load_today": "sensor.load_today_test", "metric_octopus_import": sensor, "rates_export": [{"rate": 13.0}]}
    priced = {"state": "on", "rates": [{"value_inc_vat": 25.81, "valid_from": _iso(my_predbat, hours=0), "valid_to": _iso(my_predbat, hours=48)}]}
    lost = {"state": "on"}

    def three_fetches(predbat):
        """Run fetch_sensor_data() once per sensor state; record what the car fetch saw and the battery value after each."""
        cars_seen = []
        results = []
        original_cars = predbat.fetch_sensor_data_cars

        def recording_cars(save=True):
            """Record the rate state load_octopus_slots() prices dispatch chunks on, then run the real car fetch."""
            cars_seen.append({"import_minutes": len(predbat.rate_import), "rate_min_base": predbat.rate_min_base, "rate_max_base": predbat.rate_max_base})
            return original_cars(save=save)

        predbat.fetch_sensor_data_cars = recording_cars
        for state in (priced, lost, priced):
            ha.dummy_items[sensor] = dict(state)
            predbat.fetch_sensor_data(save=False)
            results.append({"rate_import": len(predbat.rate_import), "battery_value": predbat.battery_value_rate(predbat.minutes_now)})
        return {"cars": cars_seen, "results": results}

    try:
        runs, _watched = _run_fetch(my_predbat, args=args, call=three_fetches)
    finally:
        ha.dummy_items.pop(sensor, None)
    cars = runs[0]["cars"]
    working, lost_cycle, back = runs[0]["results"]

    failed = _check(failed, working["rate_import"] > 0 and lost_cycle["rate_import"] == 0 and back["rate_import"] > 0, "the import table should be built, lost, then rebuilt, got {!r}".format(runs[0]["results"]))
    failed = _check(
        failed,
        lost_cycle["battery_value"] == working["battery_value"],
        "the lost cycle should value a stored kWh at the last good tariff ({!r}), not the export floor, got {!r}".format(working["battery_value"], lost_cycle["battery_value"]),
    )
    failed = _check(failed, len(cars) == 3, "fetch_sensor_data_cars should run once per cycle, got {!r}".format(cars))
    if len(cars) == 3:
        failed = _check(failed, cars[2]["import_minutes"] == 0, "the recovery cycle's car fetch runs before the rates are rebuilt, so rate_import is still empty, got {!r}".format(cars[2]))
        failed = _check(
            failed,
            cars[2]["rate_min_base"] == 25.81 and cars[2]["rate_max_base"] == 25.81,
            "the recovery cycle's car fetch should price dispatch chunks on the last good base rates, not 0, got {!r}".format(cars[2]),
        )

    return failed


def _cycle_stubs(my_predbat, plans, executes):
    """
    Instance patches that let update_pred() run a whole cycle around the real fetch_sensor_data(): the clock, config,
    inverter reads and persistence are stubbed, the optimiser records the import rates it was asked to plan on (in
    plans) and execute_plan records each call (in executes) - the only route by which the plan issues a charge or export
    command, so executes staying empty proves no plan-driven command was sent. It is not the only inverter write in a
    cycle: plan_once() calls fetch_inverter_data(), whose update_status() writes scheduled_charge_enable before the rates
    guard, and that read is stubbed here.
    """

    def fake_calculate_plan(recompute=True, debug_mode=False, publish=True):
        """Stand-in for the optimiser: record the import rates it plans on and mark the plan valid."""
        plans.append({"recompute": recompute, "rate_min": my_predbat.rate_min, "rate_max": my_predbat.rate_max, "import_minutes": len(my_predbat.rate_import)})
        my_predbat.plan_valid = True
        my_predbat.plan_last_updated = my_predbat.now_utc
        return recompute

    def fake_execute_plan():
        """Stand-in for execute_plan: record the call (the cycle would write to the inverter here)."""
        executes.append(len(my_predbat.rate_import))
        return ("Demand", "")

    def noop(*args, **kwargs):
        """Stub for a step that has no bearing on the rates."""
        return None

    return {
        "update_time": noop,
        "save_current_config": noop,
        "download_predbat_releases": noop,
        "fetch_config_options": noop,
        "fetch_inverter_data": lambda *args, **kwargs: True,
        "check_export_more_solar_effective": noop,
        "log_replay_inverter": noop,
        "dynamic_load": lambda *args, **kwargs: False,
        "calculate_plan": fake_calculate_plan,
        "update_saving_session_plan": noop,
        "save_plan_if_changed": noop,
        "publish_rate_and_threshold": noop,
        "publish_rate_overrides": noop,
        "execute_plan": fake_execute_plan,
        "save_execution_state": noop,
        "_post_run_bookkeeping": noop,
        "plan_valid": False,
        "plan_last_updated": None,
        "calculate_plan_every": 10,
        "rate_min": 0,
        "rate_max": 0,
    }


def _test_import_rates_lost_cycles(my_predbat):
    """
    #6813 end to end, over three update_pred() cycles with a fixed 13p export tariff: (1) the import rate sensor works,
    so the cycle plans and executes; (2) the sensor loses its rates, as after an HA restart, and the cycle must refuse
    to plan and must not reach execute_plan - so the previous cycle's rate stats cannot drive a forced export; (3) the
    rates return and the next cycle plans and executes again, with no restart. Before the fix, cycle 2 planned on an
    empty import table (every import minute free) and executed the result.
    """
    failed = 0
    print("*** Test: three cycles - rates, rates lost, rates back - no inverter command on the lost cycle (#6813) ***")
    ha = my_predbat.ha_interface
    sensor = "sensor.metric_octopus_import_cycles"
    args = {"load_today": "sensor.load_today_test", "metric_octopus_import": sensor, "rates_export": [{"rate": 13.0}]}
    priced = {"state": "on", "rates": [{"value_inc_vat": 25.81, "valid_from": _iso(my_predbat, hours=0), "valid_to": _iso(my_predbat, hours=48)}]}
    lost = {"state": "on"}
    plans = []
    executes = []

    def three_cycles(predbat):
        """Run one update_pred() cycle per sensor state and record what each cycle planned and executed."""
        results = []
        for state in (priced, lost, priced):
            ha.dummy_items[sensor] = dict(state)
            plans_before, executes_before = len(plans), len(executes)
            outcome = predbat.update_pred(scheduled=True)
            results.append(
                {
                    "outcome": outcome,
                    "plans": plans[plans_before:],
                    "executes": len(executes) - executes_before,
                    "rate_min": predbat.rate_min,
                    "rate_max": predbat.rate_max,
                    "rate_export_max": predbat.rate_export_max,
                }
            )
        return results

    statuses = []
    try:
        runs, _watched = _run_fetch(my_predbat, args=args, statuses=statuses, patches=_cycle_stubs(my_predbat, plans, executes), call=three_cycles)
    finally:
        ha.dummy_items.pop(sensor, None)
    working, lost_cycle, back = runs[0]

    failed = _check(failed, working["outcome"] == {"recomputed": True, "executed": True}, "cycle 1 (rates): the plan should be computed and executed, got {!r}".format(working["outcome"]))
    failed = _check(failed, working["executes"] == 1, "cycle 1 (rates): execute_plan should run once, got {}".format(working["executes"]))
    failed = _check(failed, working["plans"] and working["plans"][0]["rate_max"] == 25.81 and working["plans"][0]["import_minutes"] > 0, "cycle 1 (rates): the plan should see the 25.81p tariff, got {!r}".format(working["plans"]))
    failed = _check(failed, working["rate_export_max"] == 13.0, "the fixed 13p export tariff should load, got {!r}".format(working["rate_export_max"]))

    failed = _check(failed, lost_cycle["outcome"] is None, "cycle 2 (rates lost): update_pred should refuse to plan, got {!r}".format(lost_cycle["outcome"]))
    failed = _check(failed, not lost_cycle["plans"], "cycle 2 (rates lost): the optimiser must not run on an empty import table, got {!r}".format(lost_cycle["plans"]))
    failed = _check(failed, lost_cycle["executes"] == 0, "cycle 2 (rates lost): execute_plan must not run, so no export command can be sent, got {} calls".format(lost_cycle["executes"]))
    failed = _check(failed, lost_cycle["rate_min"] == 0 and lost_cycle["rate_max"] == 0, "cycle 2 (rates lost): the previous cycle's rate_min/rate_max must not survive, got {!r}/{!r}".format(lost_cycle["rate_min"], lost_cycle["rate_max"]))
    failed = _check(failed, any("Import rates are all zero" in status for status in statuses), "cycle 2 (rates lost): the refusal should be recorded, got {!r}".format(statuses))

    failed = _check(failed, back and back["outcome"] is not None and back["outcome"].get("executed") is True, "cycle 3 (rates back): planning and execution should resume without a restart, got {!r}".format(back["outcome"]))
    failed = _check(failed, back["executes"] >= 1, "cycle 3 (rates back): execute_plan should run again, got {}".format(back["executes"]))
    failed = _check(failed, back["plans"] and back["plans"][-1]["rate_max"] == 25.81 and back["plans"][-1]["import_minutes"] > 0, "cycle 3 (rates back): the plan should see the 25.81p tariff again, got {!r}".format(back["plans"]))

    return failed


def _test_dispatch_withdrawn_replans(my_predbat):
    """
    A dispatch the supplier shortens under a charge the plan in force holds, over three update_pred() cycles around the
    real fetch_sensor_data(): (1) the rate feed marks 12:00-13:00 as a dispatch and the plan charges through it; (2)
    nothing changes, so nothing asks for a replan; (3) the dispatch now ends at 12:30. On that cycle fetch_sensor_data()
    must return True and the optimiser must be entered with recompute and plan_replace_forced both set, so the stale
    charge is replaced in the cycle the rate was withdrawn rather than whenever the plan next ages out.
    """
    failed = 0
    print("*** Test: a dispatch withdrawn under a planned charge is replanned, forced, in the same cycle ***")
    ha = my_predbat.ha_interface
    sensor = "sensor.metric_octopus_import_withdrawn"
    args = {"load_today": "sensor.load_today_test", "metric_octopus_import": sensor, "rates_export": [{"rate": 13.0}]}
    period = my_predbat.minutes_now - my_predbat.minutes_now % 30

    def feed(dispatch_end):
        """The import feed with the minutes from period to dispatch_end discounted and marked as a dispatch."""
        return {
            "state": "on",
            "rates": [
                {"value_inc_vat": 39.05, "valid_from": _iso(my_predbat, hours=-1), "valid_to": _iso(my_predbat, minutes=period)},
                {"value_inc_vat": 7.9, "valid_from": _iso(my_predbat, minutes=period), "valid_to": _iso(my_predbat, minutes=dispatch_end), "is_intelligent_adjusted": True},
                {"value_inc_vat": 39.05, "valid_from": _iso(my_predbat, minutes=dispatch_end), "valid_to": _iso(my_predbat, hours=48)},
            ],
        }

    plans = []
    executes = []
    fetches = []
    forced = []
    stubs = _cycle_stubs(my_predbat, plans, executes)
    fake_plan = stubs["calculate_plan"]
    real_fetch = my_predbat.fetch_sensor_data

    def recording_fetch(save=True):
        """Run the real fetch and record whether it asked for a replan."""
        fetches.append(real_fetch(save=save))
        return fetches[-1]

    def recording_plan(recompute=True, debug_mode=False, publish=True):
        """Record whether the optimiser is entered with the forced replacement armed, then run the stand-in."""
        forced.append(my_predbat.plan_replace_forced)
        return fake_plan(recompute=recompute, debug_mode=debug_mode, publish=publish)

    stubs.update({"fetch_sensor_data": recording_fetch, "calculate_plan": recording_plan, "io_dispatch_minutes_prev": None, "plan_replace_forced": False})

    def three_cycles(predbat):
        """One update_pred() cycle per feed state, with the plan in force charging through the dispatch as first listed."""
        results = []
        for dispatch_end in (period + 60, period + 60, period + 30):
            ha.dummy_items[sensor] = feed(dispatch_end)
            first = len(plans)
            predbat.update_pred(scheduled=True)
            results.append({"fetch": fetches[-1], "plans": [plan["recompute"] for plan in plans[first:]], "forced": forced[first:], "io_adjusted": {minute for minute, marked in predbat.io_adjusted.items() if marked and minute >= period}})
            # The stand-in optimiser leaves no windows, so plant the plan the real one would have made at the dispatch rate
            predbat.charge_window_best = [{"start": period, "end": period + 60, "average": 7.9}]
            predbat.charge_limit_best = [10.0]
        return results

    try:
        runs, _watched = _run_fetch(my_predbat, args=args, patches=stubs, call=three_cycles)
    finally:
        ha.dummy_items.pop(sensor, None)
    listed, stable, shortened = runs[0]

    failed = _check(failed, listed["io_adjusted"] == set(range(period, period + 60)), "cycle 1: the fetch should mark the dispatch minutes, got {!r}".format(sorted(listed["io_adjusted"])[:3]))
    failed = _check(failed, stable["fetch"] is False and stable["plans"] == [False], "cycle 2 (no change): nothing should ask for a replan, got fetch {!r} plans {!r}".format(stable["fetch"], stable["plans"]))
    failed = _check(failed, shortened["io_adjusted"] == set(range(period, period + 30)), "cycle 3: the fetch should mark only the dispatch that is left, got {} minutes".format(len(shortened["io_adjusted"])))
    failed = _check(failed, shortened["fetch"] is True, "cycle 3 (dispatch shortened under the planned charge): fetch_sensor_data should ask for a replan, got {!r}".format(shortened["fetch"]))
    failed = _check(failed, shortened["plans"] == [True], "cycle 3: the plan should be recomputed in the same cycle, got {!r}".format(shortened["plans"]))
    failed = _check(failed, shortened["forced"] == [True], "cycle 3: the optimiser should be entered with plan_replace_forced armed, got {!r}".format(shortened["forced"]))

    return failed


def _test_import_free_slot_plans(my_predbat):
    """
    A genuinely free import slot is not missing data: a 0p slot inside an otherwise priced tariff leaves rate_min at 0
    but rate_max above it, so plan_once()'s all-zero guard passes and the cycle plans and executes with the free
    minutes priced at 0. Only an empty import table (or an all-zero tariff) stops the plan.
    """
    failed = 0
    print("*** Test: a published 0p import slot still plans, unlike a lost rate source (#6813) ***")
    ha = my_predbat.ha_interface
    sensor = "sensor.metric_octopus_import_free_slot"
    args = {"load_today": "sensor.load_today_test", "metric_octopus_import": sensor, "rates_export": [{"rate": 13.0}]}
    free_start = my_predbat.minutes_now - my_predbat.minutes_now % 30
    free_end = free_start + 120
    ha.dummy_items[sensor] = {
        "state": "on",
        "rates": [
            {"value_inc_vat": 25.81, "valid_from": _iso(my_predbat, hours=-1), "valid_to": _iso(my_predbat, minutes=free_start)},
            {"value_inc_vat": 0.0, "valid_from": _iso(my_predbat, minutes=free_start), "valid_to": _iso(my_predbat, minutes=free_end)},
            {"value_inc_vat": 25.81, "valid_from": _iso(my_predbat, minutes=free_end), "valid_to": _iso(my_predbat, hours=48)},
        ],
    }
    plans = []
    executes = []
    statuses = []
    try:
        runs, watched = _run_fetch(
            my_predbat, args=args, statuses=statuses, patches=_cycle_stubs(my_predbat, plans, executes), call=lambda predbat: predbat.update_pred(scheduled=True), watch=("rate_import", "rate_min", "rate_max")
        )
    finally:
        ha.dummy_items.pop(sensor, None)
    rate_import = watched["rate_import"] or {}

    failed = _check(failed, watched["rate_min"] == 0 and watched["rate_max"] == 25.81, "a 0p slot in a priced tariff should give rate_min 0 and rate_max 25.81, got {!r}/{!r}".format(watched["rate_min"], watched["rate_max"]))
    failed = _check(failed, rate_import.get(free_start + 30) == 0 and rate_import.get(free_end + 30) == 25.81, "the free slot should be in the import table at 0p, got {!r} in the slot, {!r} after".format(rate_import.get(free_start + 30), rate_import.get(free_end + 30)))
    failed = _check(failed, runs[0] == {"recomputed": True, "executed": True}, "a free slot is real data, so the cycle should plan and execute, got {!r}".format(runs[0]))
    failed = _check(failed, len(executes) == 1, "execute_plan should run once, got {}".format(len(executes)))
    failed = _check(failed, not any("Import rates are all zero" in status for status in statuses), "the all-zero guard must not fire on a single free slot, got {!r}".format(statuses))

    return failed


def _test_export_rates_lost(my_predbat):
    """
    The export side of #6813 does not go stale: when a running Predbat loses its export rate source, the fallback
    basic_rates() call builds an all-zero table even with no rates_export configured, so rate_scan_export() rescans it
    and the previous tariff's export stats and battery_value_rate()'s export terms (rate_export_max_forward,
    rate_export_min_base) are replaced by zeros. This pins that: if the fallback ever returned an empty table, the
    stats would survive from the last cycle, as the import ones did.
    """
    failed = 0
    print("*** Test: losing the export rate source rescans a zero export table, leaving no stale export stats (#6813) ***")
    ha = my_predbat.ha_interface
    args = {"load_today": "sensor.load_today_test", "metric_octopus_export": "sensor.metric_octopus_export_lost", "rates_import": [{"rate": 20.0}]}
    watch = ("rate_import", "rate_export", "rate_export_min", "rate_export_max", "rate_export_average", "rate_export_max_forward", "rate_export_min_base")

    # A working rate sensor sets the stats, as on the cycles before the restart
    ha.dummy_items["sensor.metric_octopus_export_lost"] = {"state": "on", "rates": [{"value_inc_vat": 15.0, "valid_from": _iso(my_predbat, hours=0), "valid_to": _iso(my_predbat, hours=48)}]}
    _replans, watched = _run_fetch(my_predbat, args=args, save=False, watch=watch)
    failed = _check(failed, watched["rate_export_max"] == 15.0 and watched["rate_export_min"] == 15.0, "a working export rate sensor should set rate_export_min/rate_export_max to its rate, got {!r}/{!r}".format(watched["rate_export_min"], watched["rate_export_max"]))
    failed = _check(failed, bool(watched["rate_export_max_forward"]) and watched["rate_export_min_base"] == 15.0, "a working export rate sensor should build the battery value export terms, got min_base {!r}".format(watched["rate_export_min_base"]))

    # The sensor comes back without its rates attribute, on an instance still holding the last cycle's stats
    ha.dummy_items["sensor.metric_octopus_export_lost"] = {"state": "on"}
    statuses = []
    stale = {
        "rate_export_min": 4.0,
        "rate_export_max": 15.0,
        "rate_export_average": 9.0,
        "rate_export_max_forward": {my_predbat.minutes_now: 15.0},
        "rate_export_min_base": 4.0,
    }
    _replans, watched = _run_fetch(my_predbat, args=args, save=False, statuses=statuses, patches=stale, watch=watch)
    ha.dummy_items.pop("sensor.metric_octopus_export_lost", None)

    failed = _check(failed, any("metric_octopus_export not set correctly" in status for status in statuses), "the lost export rates should be recorded as an error, got {!r}".format(statuses))
    failed = _check(failed, bool(watched["rate_import"]), "the manual import rates should still load, got {!r}".format(watched["rate_import"]))
    export_values = list(watched["rate_export"].values()) if watched["rate_export"] else []
    failed = _check(failed, bool(export_values) and max(export_values) == 0, "with the rate sensor empty the fallback should build an all-zero export table, got {} minutes, max {!r}".format(len(export_values), max(export_values) if export_values else None))
    failed = _check(
        failed,
        watched["rate_export_min"] == 0 and watched["rate_export_max"] == 0 and watched["rate_export_average"] == 0,
        "the zero table should be rescanned so no stale export stats survive, got min {!r} max {!r} average {!r}".format(watched["rate_export_min"], watched["rate_export_max"], watched["rate_export_average"]),
    )
    forward_values = list(watched["rate_export_max_forward"].values()) if watched["rate_export_max_forward"] else []
    failed = _check(
        failed,
        bool(forward_values) and max(forward_values) == 0 and watched["rate_export_min_base"] == 0,
        "battery_value_rate()'s export terms should be rebuilt from the zero table, got max_forward max {!r} min_base {!r}".format(max(forward_values) if forward_values else None, watched["rate_export_min_base"]),
    )

    return failed


def _test_export_rate_sources(my_predbat):
    """
    The export rate source selection mirrors the import one: a fixed URL, a misconfigured metric entity,
    Energi Data Service and Strømligning entities.
    """
    failed = 0
    print("*** Test: export rate source selection ***")
    ha = my_predbat.ha_interface
    load_args = {"load_today": "sensor.load_today_test"}

    downloaded = []

    def fake_download(url):
        """Record the URL the fetch asked for and return a fixed per-minute rate dict."""
        downloaded.append(url)
        return {0: 5.0, 30: 6.5}

    logs = []
    _replans, watched = _run_fetch(my_predbat, args=dict(load_args, rates_export_octopus_url="https://example.invalid/export"), save=False, logs=logs, patches={"download_octopus_rates": fake_download}, watch=("rate_export",))
    failed = _check(failed, downloaded == ["https://example.invalid/export"], "the fetch should download the configured export URL, got {!r}".format(downloaded))
    failed = _check(failed, any("Downloading export rates directly from URL" in line for line in logs), "the URL download should be logged: {!r}".format(logs[:20]))
    failed = _check(failed, watched["rate_export"].get(0) == 5.0 and watched["rate_export"].get(30) == 6.5, "rate_export should hold the downloaded rates, got minute 0 {!r} / 30 {!r}".format(watched["rate_export"].get(0), watched["rate_export"].get(30)))

    # A misconfigured metric entity: no rates can be read, and the fetch reports them as missing
    ha.dummy_items["sensor.metric_octopus_export_broken"] = {"state": "5.0"}
    statuses = []
    _run_fetch(my_predbat, args=dict(load_args, metric_octopus_export="sensor.metric_octopus_export_broken"), save=False, statuses=statuses)
    failed = _check(failed, any("metric_octopus_export not set correctly" in status for status in statuses), "a misconfigured metric_octopus_export should be recorded as an error, got {!r}".format(statuses))
    ha.dummy_items.pop("sensor.metric_octopus_export_broken", None)

    # Energi Data Service: tomorrow's rates are read from the entity's raw_tomorrow attribute
    ha.dummy_items["sensor.edf_export"] = {"state": "on", "use_cent": True, "raw_tomorrow": [{"hour": _iso(my_predbat, days=1, hours=0), "price": 7.5}]}
    statuses = []
    _replans, watched = _run_fetch(my_predbat, args=dict(load_args, metric_energidataservice_export="sensor.edf_export"), save=False, statuses=statuses, watch=("rate_export",))
    failed = _check(failed, watched["rate_export"].get(24 * 60) == 7.5, "the Energi Data Service export rate should reach tomorrow's minute 0, got {!r}".format(watched["rate_export"].get(24 * 60)))
    ha.dummy_items.pop("sensor.edf_export", None)

    # ... and an entity with no rate data is reported
    ha.dummy_items["sensor.edf_export_broken"] = {"state": "on"}
    statuses = []
    _run_fetch(my_predbat, args=dict(load_args, metric_energidataservice_export="sensor.edf_export_broken"), save=False, statuses=statuses)
    failed = _check(failed, any("metric_energidataservice_export not set correctly" in status for status in statuses), "an empty Energi Data Service export entity should be recorded as an error, got {!r}".format(statuses))
    ha.dummy_items.pop("sensor.edf_export_broken", None)

    # Strømligning: today's export prices are read from the entity's prices_today attribute
    ha.dummy_items["sensor.stromligning_export"] = {"state": "on", "prices_today": [{"price": 8.0, "start": _iso(my_predbat, hours=0), "end": _iso(my_predbat, hours=1)}]}
    statuses = []
    _replans, watched = _run_fetch(my_predbat, args=dict(load_args, metric_stromligning_export_today="sensor.stromligning_export"), save=False, statuses=statuses, watch=("rate_export",))
    failed = _check(failed, watched["rate_export"].get(0) == 8.0, "the Strømligning export rate should reach minute 0, got {!r}".format(watched["rate_export"].get(0)))

    # ... and an entity with no price data is reported
    ha.dummy_items["sensor.stromligning_export_broken"] = {"state": "on"}
    statuses = []
    _run_fetch(my_predbat, args=dict(load_args, metric_stromligning_export_today="sensor.stromligning_export_broken"), save=False, statuses=statuses)
    failed = _check(failed, any("metric_stromligning_export sensors not set correctly" in status for status in statuses), "empty Strømligning export entities should be recorded as an error, got {!r}".format(statuses))
    ha.dummy_items.pop("sensor.stromligning_export", None)
    ha.dummy_items.pop("sensor.stromligning_export_broken", None)

    return failed


def _test_tariff_window_logs(my_predbat):
    """Empty tariff windows have no price range, even when the optimiser still has export candidates."""
    failed = 0
    for scale in (1, 29):
        args = {
            "load_today": "sensor.load_today_test",
            "rates_import": [{"rate": 15.0 * scale}],
            "rates_export": [{"start": "00:00", "end": "12:00", "rate": 5.0 * scale}, {"start": "12:00", "end": "00:00", "rate": 5.2 * scale}],
        }
        patches = {"currency_scale": scale, "rate_low_threshold": 0.5, "rate_high_threshold": 0.0, "set_export_block_cheap_import": False, "num_cars": 0}
        logs = []
        _replans, watched = _run_fetch(my_predbat, args=args, logs=logs, patches=patches, watch=("low_rates_tariff", "high_export_rates_tariff", "high_export_rates"))
        failed = _check(failed, not watched["low_rates_tariff"] and not watched["high_export_rates_tariff"], "expected empty import and export tariff windows")
        count = len(watched["high_export_rates"])
        failed = _check(failed, count > 0, "expected export candidates despite no high-rate tariff window")
        failed = _check(failed, "Low Import rate: no qualifying tariff windows found" in logs, "empty import scan should not log a price range")
        failed = _check(failed, "High export rate: no qualifying tariff windows found, {} export candidate window(s) for the optimiser".format(count) in logs, "empty export scan should still log the candidate count")
        failed = _check(failed, not any("found rates in range" in line for line in logs), "empty tariff windows should not log infinite ranges")

        patches.update(rate_low_threshold=1.1, rate_high_threshold=0.9)
        logs = []
        _replans, watched = _run_fetch(my_predbat, args=args, logs=logs, patches=patches, watch=("low_rates_tariff", "high_export_rates_tariff"))
        failed = _check(failed, bool(watched["low_rates_tariff"]) and bool(watched["high_export_rates_tariff"]), "expected qualifying import and export tariff windows")
        for prefix in ("Low Import rate found rates in range", "High export rate found rates in range"):
            failed = _check(failed, any(line.startswith(prefix) and "inf" not in line for line in logs), "qualifying windows should still log their finite range: {}".format(prefix))
    return failed


def _test_gas_and_carbon(my_predbat):
    """
    The gas rate read (metric_octopus_gas: an error when it reads nothing, a replicated rate when it works)
    and the carbon intensity forecast read.
    """
    failed = 0
    print("*** Test: gas rates and carbon intensity ***")
    ha = my_predbat.ha_interface
    load_args = {"load_today": "sensor.load_today_test"}

    # A misconfigured gas entity: warned about and recorded as an error
    ha.dummy_items["sensor.octopus_gas_broken"] = {"state": "7.0"}
    statuses = []
    logs = []
    _replans, watched = _run_fetch(my_predbat, args=dict(load_args, metric_octopus_gas="sensor.octopus_gas_broken"), save=False, logs=logs, statuses=statuses)
    failed = _check(failed, any("metric_octopus_gas is not set correctly" in line for line in logs), "a misconfigured metric_octopus_gas should be logged as an error, got {!r}".format(logs[:20]))
    failed = _check(failed, any("rate_import_gas not set correctly" in status for status in statuses), "a misconfigured metric_octopus_gas should be recorded as an error, got {!r}".format(statuses))
    ha.dummy_items.pop("sensor.octopus_gas_broken", None)

    # A working gas entity: the rate is read, replicated and packed
    ha.dummy_items["sensor.octopus_gas"] = {"state": "7.0", "rates": [{"value_inc_vat": 7.0, "valid_from": _iso(my_predbat, hours=0), "valid_to": _iso(my_predbat, hours=1)}]}
    _replans, watched = _run_fetch(my_predbat, args=dict(load_args, metric_octopus_gas="sensor.octopus_gas"), save=False, watch=("rate_gas",))
    failed = _check(failed, watched["rate_gas"] and watched["rate_gas"].get(0) == 7.0, "the gas rate should reach minute 0, got {!r}".format(watched["rate_gas"].get(0) if watched["rate_gas"] else None))
    ha.dummy_items.pop("sensor.octopus_gas", None)

    # Gas no longer configured (e.g. the Octopus gas agreement ended, GH#6493): the old rates are dropped, not kept
    stale_gas = {"rate_gas": {0: 9.9, 30: 9.9}, "rate_gas_min": 9.9, "rate_gas_max": 9.9, "rate_gas_average": 9.9}
    _replans, watched = _run_fetch(my_predbat, args=load_args, save=False, patches=stale_gas, watch=("rate_gas", "rate_gas_max", "rate_gas_average"))
    failed = _check(failed, watched["rate_gas"] == {}, "gas rates should be cleared once gas is no longer configured, got {!r}".format(watched["rate_gas"]))
    failed = _check(failed, watched["rate_gas_max"] == 0 and watched["rate_gas_average"] == 0, "gas rate stats should be cleared, got max {!r} average {!r}".format(watched["rate_gas_max"], watched["rate_gas_average"]))

    # Carbon intensity: with carbon enabled and the entity configured, the forecast is read
    ha.dummy_items["sensor.carbon_forecast"] = {"state": "on", "forecast": [{"intensity": 150.0, "from": _iso(my_predbat, hours=12), "to": _iso(my_predbat, hours=13)}, {"intensity": 250.0, "from": _iso(my_predbat, hours=13), "to": _iso(my_predbat, hours=14)}]}
    _replans, watched = _run_fetch(my_predbat, args=dict(load_args, carbon_intensity="sensor.carbon_forecast"), save=False, patches={"carbon_enable": True, "carbon_forecast_ready": False}, watch=("carbon_intensity", "carbon_forecast_ready"))
    failed = _check(failed, watched["carbon_intensity"] and watched["carbon_intensity"].get(0) == 150.0, "the carbon forecast should reach minute 0, got {!r}".format(watched["carbon_intensity"].get(0) if watched["carbon_intensity"] else None))
    failed = _check(failed, watched["carbon_forecast_ready"] is True, "a completed fetch with a carbon forecast should mark it ready, got {!r}".format(watched["carbon_forecast_ready"]))
    ha.dummy_items.pop("sensor.carbon_forecast", None)

    # With no forecast (e.g. the Carbon Intensity API is down) the completed fetch clears the ready flag, so the Overview warns
    _replans, watched = _run_fetch(my_predbat, args=dict(load_args, carbon_intensity="sensor.carbon_forecast"), save=False, patches={"carbon_enable": True, "carbon_forecast_ready": True}, watch=("carbon_forecast_ready",))
    failed = _check(failed, watched["carbon_forecast_ready"] is False, "a completed fetch without a carbon forecast should clear the ready flag, got {!r}".format(watched["carbon_forecast_ready"]))

    return failed


def _test_load_bands(my_predbat):
    """
    The load source bands: the missing import/export/PV today warnings, the load ML forecast-only mode, and
    the GE Cloud Data load_power gap fill.
    """
    failed = 0
    print("*** Test: load source bands ***")

    # No import_today/export_today/pv_today configured: each is warned about
    logs = []
    _run_fetch(my_predbat, args={"load_today": "sensor.load_today_test"}, save=False, logs=logs)
    failed = _check(failed, any("you will have no previous import data" in line for line in logs), "the missing import_today warning should be logged: {!r}".format(logs[:20]))
    failed = _check(failed, any("you will have no previous export data" in line for line in logs), "the missing export_today warning should be logged: {!r}".format(logs[:20]))
    failed = _check(failed, any("you will have no previous PV data" in line for line in logs), "the missing pv_today warning should be logged: {!r}".format(logs[:20]))

    # With load_today history and load_forecast_only off (the fixture's apps.yaml pins it on, which is what
    # suppresses the band) the modal filter runs over the historical days and reports what it used
    history = {"sensor.load_today_test": _cumulative_history(my_predbat, lambda count: count / 60.0)}
    logs = []
    _run_fetch(my_predbat, args={"load_today": "sensor.load_today_test"}, save=False, logs=logs, patches={"load_forecast_only": False}, history=history)
    failed = _check(failed, any("Historical days now" in line for line in logs), "load_today history should reach the historical-days modal filter, got {!r}".format(logs[:20]))

    # Load ML: with a forecast to use, the fetch goes forecast-only
    _replans, watched = _run_fetch(my_predbat, args={"load_today": "sensor.load_today_test", "load_ml_enable": True, "load_ml_source": True}, save=False, patches={"fetch_ml_load_forecast": lambda *a, **k: {my_predbat.minutes_now: 0.25}, "load_forecast_only": False}, watch=("load_forecast_only",))
    failed = _check(failed, watched["load_forecast_only"] is True, "a non-empty load ML forecast should make the fetch forecast-only, got {!r}".format(watched["load_forecast_only"]))

    # ... and without one, the fetch stays off forecast-only
    _replans, watched = _run_fetch(my_predbat, args={"load_today": "sensor.load_today_test", "load_ml_enable": True, "load_ml_source": True}, save=False, patches={"fetch_ml_load_forecast": lambda *a, **k: {}, "load_forecast_only": False}, watch=("load_forecast_only",))
    failed = _check(failed, watched["load_forecast_only"] is False, "an empty load ML forecast should not make the fetch forecast-only, got {!r}".format(watched["load_forecast_only"]))

    # GE Cloud Data with a load_power sensor: the power data fills the load gaps
    from tests.test_ge_cloud import _cloud_data, _direct_devices

    ge_cloud_data = _cloud_data(_direct_devices("battery001"))
    logs = []
    power_history = {"sensor.load_power_test": [{"state": float(count), "last_updated": (my_predbat.midnight_utc + timedelta(minutes=count)).isoformat(), "attributes": {"unit_of_measurement": "W"}} for count in range(0, 24 * 60, 5)]}
    _run_fetch(my_predbat, args={"ge_cloud_data": True, "load_power": "sensor.load_power_test"}, save=False, logs=logs, patches={"components": _Components(gecloud_data=ge_cloud_data)}, history=power_history)
    failed = _check(failed, any("Using load_power data to fill gaps in load_today data" in line for line in logs), "the GE Cloud load_power fill should be logged: {!r}".format(logs[:20]))
    failed = _check(failed, not any("No power data provided to fill_load_from_power" in line for line in logs), "the load_power history should reach fill_load_from_power: {!r}".format(logs[:20]))

    return failed


def _test_tail_bands(my_predbat):
    """
    The change-detection tail: the Octopus surplus change forces a replan on the cycle it appears and not on
    the one after, the held dispatch update asks for a replan, and with no load minutes at all the in-day
    adjustment falls back to 1.0.
    """
    failed = 0
    print("*** Test: change-detection tail bands ***")

    # Pre-set the watched attributes to values no band would produce, so the assertions below can only
    # pass if the band itself ran
    patches = {"octopus_surplus_minutes": lambda: {750, 780}, "octopus_held_update": lambda: True, "update_pending": False, "load_inday_adjustment": -1.0, "load_inday_carry": 0.5}
    logs = []
    replans, watched = _run_fetch(my_predbat, args={"load_today": "sensor.load_today_test", "rates_import": [{"start": "00:00", "end": "23:59", "rate": 15.0}]}, save=True, logs=logs, patches=patches, runs=2, watch=("update_pending", "load_inday_adjustment", "load_inday_carry", "octopus_surplus"))

    failed = _check(failed, replans[0] is True and replans[1] is False, "a changed Octopus surplus should force a replan once, not twice, got {!r}".format(replans))
    failed = _check(failed, sum("dispatch minutes no car needs changed to" in line for line in logs) == 1, "the surplus change should be logged exactly once: {!r}".format(logs))
    failed = _check(failed, watched["update_pending"] is True, "the held dispatch update should set update_pending, got {!r}".format(watched["update_pending"]))
    failed = _check(failed, watched["load_inday_adjustment"] == 1.0, "with no load minutes the in-day adjustment should fall back to 1.0, got {!r}".format(watched["load_inday_adjustment"]))
    failed = _check(failed, watched["load_inday_carry"] == 0.0, "with no load minutes nothing should be carried from yesterday, got {!r}".format(watched["load_inday_carry"]))

    return failed


def _test_heating_published(my_predbat):
    """A saving run on the weighted-bucket forecast publishes the heating adjustment, one that saves nothing does not."""
    failed = 0
    print("*** Test: the heating adjustment is published ***")
    history = {"sensor.load_today_test": _cumulative_history(my_predbat, lambda count: count / 60.0)}
    for save in (False, True):
        published = {}
        _run_fetch(
            my_predbat,
            args={"load_today": "sensor.load_today_test"},
            save=save,
            patches={"load_forecast_history": True, "load_forecast_only": False, "heat_pump": "yes", "dashboard_item": lambda entity, state, attributes, app=None: published.update({entity: attributes})},
            history=history,
        )
        status = published.get("predbat.load_heating_adjustment", {}).get("status")
        failed = _check(failed, status == ("no temperature data" if save else None), "save={}: the heating adjustment status should follow the run, got {!r}".format(save, status))

    def broken():
        """A publish that fails."""
        raise ValueError("broken")

    logs = []
    try:
        _run_fetch(my_predbat, args={"load_today": "sensor.load_today_test"}, save=True, logs=logs, patches={"load_forecast_history": True, "load_forecast_only": False, "publish_heating_adjustment": broken}, history=history)
        failed = _check(failed, len([line for line in logs if line.startswith("Warn: Heating load")]) == 1, "a failed publish should warn once")
    except ValueError:
        failed = _check(failed, False, "a failed publish should not stop the run")
    return failed
