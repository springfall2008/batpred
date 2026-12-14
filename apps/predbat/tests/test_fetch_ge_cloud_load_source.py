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
The load source fetch_sensor_data() chooses with ge_cloud_data on: GE Cloud Data's history only while the GE Cloud
Data component exists and is active(); behind a GivEnergy EMS it declines, and the load_today path is used exactly
as if ge_cloud_data were off.

test_fetch_ge_cloud_download_tail() covers the other half of the GE Cloud path: what download_ge_data() makes of
the data once the component holds it - the minute_data conversions, the derived now-values and the four
more-up-to-date sensor branches.
"""

from datetime import timedelta

from fetch import LoadSourceMissing
from tests.test_ge_cloud import _cloud_data, _direct_devices


class _LoadSourceChosen(Exception):
    """Raised by the test's hooks to stop fetch_sensor_data() at the load source it chose."""


class _Components:
    """A components registry holding GE Cloud Data only (None: not running)."""

    def __init__(self, ge_cloud_data):
        """Hold the component."""
        self.ge_cloud_data = ge_cloud_data

    def get_component(self, name):
        """The GE Cloud Data component by its registry name; None for any other."""
        return self.ge_cloud_data if name == "gecloud_data" else None


EMS_DEVICES = {"ems": "ems001", "gateway": None, "battery": ["battery001", "battery002"], "pv": [], "battery_meters": {}}


def _load_source(my_predbat, ge_cloud_data, args, outcome=None):
    """
    Run the real fetch_sensor_data() with the given args and GE Cloud Data component, and return (source, logs):
    source is "ge_cloud" or "load_today", whichever the fetch chose, stopped there. Restores the instance and its args.

    With outcome (a dict) the recorded status messages are collected in outcome["statuses"] and a LoadSourceMissing
    is caught into outcome["raised"] rather than raised.
    """
    saved_state = dict(my_predbat.__dict__)
    saved_args = dict(my_predbat.args)
    logs = []
    chosen = []
    try:
        for key in ("load_today", "load_forecast", "ge_cloud_data", "load_power", "load_ml_enable", "load_ml_source", "iboost_energy_today"):
            my_predbat.args.pop(key, None)
        my_predbat.args.update(args)
        my_predbat.components = _Components(ge_cloud_data)
        my_predbat.fetch_extra_load_forecast = lambda *a, **k: ({}, [])
        my_predbat.log = lambda message, *a, **k: logs.append(message)
        real_download = my_predbat.download_ge_data

        def download(now_utc):
            """The GE Cloud path: run the real download, then stop."""
            chosen.append("ge_cloud")
            real_download(now_utc)
            raise _LoadSourceChosen()

        def load_today():
            """The load_today path: stop."""
            chosen.append("load_today")
            raise _LoadSourceChosen()

        my_predbat.download_ge_data = download
        my_predbat.fetch_load_today = load_today
        if outcome is not None:
            outcome["statuses"] = []
            outcome["raised"] = None
            my_predbat.record_status = lambda message, **k: outcome["statuses"].append(message)
        try:
            my_predbat.fetch_sensor_data(save=False)
        except _LoadSourceChosen:
            pass
        except LoadSourceMissing as e:
            if outcome is None:
                raise
            outcome["raised"] = e
    finally:
        my_predbat.args.clear()
        my_predbat.args.update(saved_args)
        for name in [name for name in my_predbat.__dict__ if name not in saved_state]:
            delattr(my_predbat, name)
        my_predbat.__dict__.update(saved_state)
    return (chosen[0] if chosen else None), logs


def test_fetch_ge_cloud_load_source(my_predbat):
    """fetch_sensor_data() takes GE Cloud Data's history only while the component is active; behind an EMS, load_today."""
    failed = 0
    print("Test fetch_ge_cloud_load_source: behind an EMS ge_cloud_data falls back to load_today")
    args = {"ge_cloud_data": True, "load_today": "sensor.load_today"}
    no_data_warning = "Warn: No GE Cloud data returned from GECloudData component, check if it is configured correctly"

    # No EMS: the GE Cloud path, as before
    source, logs = _load_source(my_predbat, _cloud_data(_direct_devices("battery001")), args)
    if source != "ge_cloud":
        print("ERROR: no EMS: expected the GE Cloud path, got {}".format(source))
        failed = 1

    # Behind an EMS with ge_cloud_data still True: load_today, and no "no GE Cloud data" warning
    ems_data = _cloud_data(EMS_DEVICES)
    source, logs = _load_source(my_predbat, ems_data, args)
    if source != "load_today":
        print("ERROR: behind an EMS: expected the load_today path, got {}".format(source))
        failed = 1
    if no_data_warning in logs:
        print("ERROR: behind an EMS the GE Cloud data warning should not be logged: {}".format(logs))
        failed = 1
    if ems_data.config_args.get("ge_cloud_data", None) is not None:
        print("ERROR: ge_cloud_data must not be written: {}".format(ems_data.config_args))
        failed = 1

    # ge_cloud_data on but GE Cloud Data not running: load_today, as with it off
    source, _ = _load_source(my_predbat, None, args)
    if source != "load_today":
        print("ERROR: no GE Cloud Data component: expected the load_today path, got {}".format(source))
        failed = 1

    # ge_cloud_data off: load_today whatever the component says
    source, _ = _load_source(my_predbat, _cloud_data(_direct_devices("battery001")), {"ge_cloud_data": False, "load_today": "sensor.load_today"})
    if source != "load_today":
        print("ERROR: ge_cloud_data off: expected the load_today path, got {}".format(source))
        failed = 1

    # Behind an EMS with no load_today either: LoadSourceMissing, and the error says why GE Cloud Data is not the source
    hint = "GE Cloud Data is not used behind a GivEnergy EMS - set load_today"
    outcome = {}
    source, logs = _load_source(my_predbat, _cloud_data(EMS_DEVICES), {"ge_cloud_data": True}, outcome=outcome)
    if not isinstance(outcome["raised"], LoadSourceMissing) or hint not in str(outcome["raised"]):
        print("ERROR: behind an EMS with no load_today: expected LoadSourceMissing naming the EMS, got {!r}".format(outcome["raised"]))
        failed = 1
    if not outcome["statuses"] or hint not in outcome["statuses"][-1]:
        print("ERROR: behind an EMS with no load_today: status {} does not contain {!r}".format(outcome["statuses"], hint))
        failed = 1
    if not [line for line in logs if line.startswith("Error:") and hint in line]:
        print("ERROR: behind an EMS with no load_today: no Error line naming the EMS: {}".format(logs))
        failed = 1

    # Not declining (ge_cloud_data off, or GE Cloud Data not running): the error says nothing about an EMS
    for name, ge_cloud_data, args in (("ge_cloud_data off", _cloud_data(EMS_DEVICES), {"ge_cloud_data": False}), ("no GE Cloud Data component", None, {"ge_cloud_data": True})):
        outcome = {}
        source, logs = _load_source(my_predbat, ge_cloud_data, args, outcome=outcome)
        if not isinstance(outcome["raised"], LoadSourceMissing):
            print("ERROR: {}: expected LoadSourceMissing, got {!r}".format(name, outcome["raised"]))
            failed = 1
        if "EMS" in str(outcome["raised"]) or any("EMS" in status for status in outcome["statuses"]) or any("behind a GivEnergy EMS" in line for line in logs):
            print("ERROR: {}: the error should not mention an EMS: {!r} {} {}".format(name, outcome["raised"], outcome["statuses"], logs))
            failed = 1

    return failed


# The per-5-minute ramp of each GE Cloud Data mdata key and of each immediate-sensor history: the GE Cloud
# consumption ramps 0.1 kWh per 5 minutes (import 0.05, export 0.02, pv 0.07) and the sensor histories ramp
# load_today 0.2, import_today 0.1, export_today 0.04, pv_today 0.3 - deliberately different from the GE Cloud
# ramps, so the assertions tell the two sources apart.
GE_MDAT_RATES = (("consumption", 0.1), ("import", 0.05), ("export", 0.02), ("pv", 0.07))
GE_HISTORY_RATES = (("load_today", 0.2), ("import_today", 0.1), ("export_today", 0.04), ("pv_today", 0.3))
GE_RECORD_SPAN = 3 * 24 * 12  # 3 days of 1-minute records ending at the fixture's now


def _download_tail(my_predbat):
    """
    Seed a GE Cloud Data component with 3 days of 1-minute ramping records and the four immediate-sensor
    histories, run the real download_ge_data() at the fixture's now, and return (result, watched, logs).
    Restores the instance and its args in a finally block, so the tests stay order-independent (#5079).
    """
    saved_state = dict(my_predbat.__dict__)
    saved_args = dict(my_predbat.args)
    logs = []
    try:
        now = my_predbat.now_utc
        ge = _cloud_data(_direct_devices("battery001"))
        mdata = []
        for minutes_ago in range(GE_RECORD_SPAN, -1, -1):
            record = {"last_updated": (now - timedelta(minutes=minutes_ago)).isoformat()}
            for key, rate in GE_MDAT_RATES:
                record[key] = round(rate * (GE_RECORD_SPAN - minutes_ago) / 5.0, 4)
            mdata.append(record)
        ge.mdata = mdata
        ge.oldest_data_time = now - timedelta(days=3)

        history = {}
        for name, rate in GE_HISTORY_RATES:
            records = []
            for minutes_ago in range(GE_RECORD_SPAN, -1, -1):
                when = now - timedelta(minutes=minutes_ago)
                records.append({"state": round(rate * (GE_RECORD_SPAN - minutes_ago) / 5.0, 4), "last_updated": when.isoformat(), "attributes": {"unit_of_measurement": "kWh"}})
            history["sensor." + name + "_test"] = records

        def fake_history(entity_id=None, days=None, **kwargs):
            """The seeded history for entity_id, empty for any other entity."""
            records = history.get(entity_id)
            return [records] if records else []

        my_predbat.components = _Components(ge)
        for name in ("load_today", "import_today", "export_today", "pv_today"):
            my_predbat.args[name] = "sensor." + name + "_test"
        my_predbat.get_history_wrapper = fake_history
        my_predbat.log = lambda message, *a, **k: logs.append(str(message))
        result = my_predbat.download_ge_data(now)
        watched = {name: my_predbat.__dict__.get(name) for name in ("load_minutes", "load_minutes_source", "load_minutes_age", "load_last_period", "load_minutes_now", "import_today", "import_today_now", "export_today_now", "pv_today_now", "export_today", "pv_today")}
    finally:
        my_predbat.args.clear()
        my_predbat.args.update(saved_args)
        for name in [name for name in my_predbat.__dict__ if name not in saved_state]:
            delattr(my_predbat, name)
        my_predbat.__dict__.update(saved_state)
    return result, watched, logs


def test_fetch_ge_cloud_download_tail(my_predbat):
    """
    download_ge_data() with GE Cloud Data present: the component pull converts consumption/import/export/pv
    into the minute-indexed load_minutes/import_today/export_today/pv_today, sets the derived now-values and
    the ge_cloud source flag, and the four more-up-to-date sensor args replace the load values with the
    sensors' own history.
    """
    print("Test fetch_ge_cloud_download_tail: the GE Cloud data download tail")
    failed = 0
    result, watched, logs = _download_tail(my_predbat)

    if result is not True:
        print("ERROR: download_ge_data should return True with GE Cloud Data present, got {!r}".format(result))
        failed = 1
    if watched["load_minutes_source"] != "ge_cloud":
        print("ERROR: load_minutes_source should be ge_cloud, got {!r}".format(watched["load_minutes_source"]))
        failed = 1
    if watched["load_minutes_age"] != 3:
        print("ERROR: load_minutes_age should be the 3 days spanned by the oldest GE Cloud record, got {!r}".format(watched["load_minutes_age"]))
        failed = 1
    if len(watched["load_minutes"]) != my_predbat.max_days_previous * 24 * 60:
        print("ERROR: load_minutes should be padded to max_days_previous days, got {} entries".format(len(watched["load_minutes"])))
        failed = 1

    # The converted ramps: GE Cloud consumption 0.02 kWh/minute, import 0.01, export 0.004, pv 0.014 - minute 0
    # holds the cumulative at now and minute 720 the cumulative 12 hours back. The now-values come from the
    # sensors' own history once the four more-up-to-date branches have replaced them (load_today ramps
    # 0.04/minute, so 28.8 kWh over the fixture's 720 minutes since midnight, and so on for the rest).
    checks = (
        ("load_minutes minute 0", watched["load_minutes"].get(0), 17.28),
        ("load_minutes minute 720", watched["load_minutes"].get(720), 2.88),
        ("import_today minute 0", watched["import_today"].get(0), 8.64),
        ("import_today minute 720", watched["import_today"].get(720), 1.44),
        ("export_today minute 0", watched["export_today"].get(0), 3.456),
        ("pv_today minute 0", watched["pv_today"].get(0), 12.096),
        ("load_last_period", watched["load_last_period"], 2.4),
        ("load_minutes_now", watched["load_minutes_now"], 28.8),
        ("import_today_now", watched["import_today_now"], 14.4),
        ("export_today_now", watched["export_today_now"], 5.76),
        ("pv_today_now", watched["pv_today_now"], 43.2),
    )
    for name, got, expected in checks:
        if got is None or abs(got - expected) > 1e-6:
            print("ERROR: {}: expected {}, got {!r}".format(name, expected, got))
            failed = 1

    if "GECloudData load_last_period from immediate sensor is 2.4 kW" not in logs:
        print("ERROR: the immediate-sensor load_last_period should be logged, got {!r}".format(logs))
        failed = 1
    if "Downloaded {} datapoints from GECloudData going back 3 days".format(my_predbat.max_days_previous * 24 * 60) not in logs:
        print("ERROR: the downloaded datapoints count should be logged, got {!r}".format(logs))
        failed = 1
    if any("No GE Cloud data returned from GECloudData component" in line for line in logs):
        print("ERROR: the no-data warning should not be logged with GE Cloud Data present: {!r}".format(logs))
        failed = 1

    return failed
