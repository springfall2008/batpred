# -----------------------------------------------------------------------------
# Predbat Home Battery System
# Copyright Trefor Southwell 2026 - All Rights Reserved
# This application maybe used for personal use only and not for commercial use
# -----------------------------------------------------------------------------
# fmt: off
# pylint: disable=consider-using-f-string
# pylint: disable=line-too-long

"""
Tests for RateBand (rate_band.py): the low/high price range a rate source gives alongside its prices (#6721).
"""

from datetime import datetime, timedelta, timezone
from unittest.mock import patch

from const import TIME_FORMAT
from futurerate import FutureRate
from rate_band import RateBand
from tests.test_fetch_sensor_data import _run_fetch

MIDNIGHT = datetime(2026, 12, 13, 0, 0, tzinfo=timezone.utc)


def _slot(start_minute, value, low=None, high=None, length=30):
    """A start / end / value slot (currency per kWh) with optional low / high keys."""
    slot = {
        "start": (MIDNIGHT + timedelta(minutes=start_minute)).isoformat(),
        "end": (MIDNIGHT + timedelta(minutes=start_minute + length)).isoformat(),
        "value": value,
    }
    if low is not None:
        slot["low"] = low
    if high is not None:
        slot["high"] = high
    return slot


def _check(label, got, expected):
    """Print an error and return True when got differs from expected."""
    if got != expected:
        print("ERROR: {}: expected {} got {}".format(label, expected, got))
        return True
    return False


def _test_from_minutes():
    """A minute keeps its price with its range, low and high are ordered, a missing end takes the price, and a minute without a range is left out."""
    band = RateBand.from_minutes({0: 10.0, 1: 10.0, 2: 10.0, 3: 10.0}, {0: 8.0, 1: 14.0, 3: 10.0}, {0: 12.0, 1: 9.0, 2: 13.0, 3: 10.0})
    failed = _check("minute 0", band.points.get(0), (10.0, 8.0, 12.0))
    failed |= _check("minute 1 swapped", band.points.get(1), (10.0, 9.0, 14.0))
    failed |= _check("minute 2 missing low", band.points.get(2), (10.0, 10.0, 13.0))
    failed |= _check("minute 3 no range", 3 in band.points, False)
    return failed


def _test_from_slots():
    """Slot low/high are scaled like the price and line up with it; slots without a range have none."""
    slots = [_slot(0, 0.20, low=0.15, high=0.30), _slot(30, 0.25)]
    band = RateBand.from_slots(slots, 2, MIDNIGHT, "value", "start", "end", 100.0)
    failed = _check("first slot start", band.points.get(0), (20.0, 15.0, 30.0))
    failed |= _check("first slot end", band.points.get(29), (20.0, 15.0, 30.0))
    failed |= _check("second slot has no range", 30 in band.points, False)
    failed |= _check("no band keys gives an empty band", len(RateBand.from_slots([_slot(0, 0.2)], 2, MIDNIGHT, "value", "start", "end", 100.0)), 0)
    bad = RateBand.from_slots([_slot(0, 0.2, low="n/a", high=True)], 2, MIDNIGHT, "value", "start", "end", 100.0)
    failed |= _check("unusable band values are ignored", len(bad), 0)
    return failed


def _test_merge_and_without():
    """The first band keeps its minutes; without() drops minutes another source supplies."""
    first = RateBand({0: (10.0, 9.0, 11.0)})
    second = RateBand({0: (20.0, 19.0, 21.0), 1: (20.0, 19.0, 21.0), 2: (20.0, 18.0, 22.0)})
    first.merge(second.without({2: 5.0}))
    failed = _check("first source wins", first.points.get(0), (10.0, 9.0, 11.0))
    failed |= _check("missing minute added", first.points.get(1), (20.0, 19.0, 21.0))
    failed |= _check("excluded minute dropped", 2 in first.points, False)
    return failed


def _test_reconcile():
    """Only minutes whose final rate is still the price the range came with keep it."""
    band = RateBand({0: (10.0, 9.0, 11.0), 1: (10.0, 9.0, 11.0), 2: (10.0, 9.0, 11.0)})
    ranges = band.reconcile({0: 10.0, 1: 5.0})
    failed = _check("unchanged minute", ranges.get(0), (9.0, 11.0))
    failed |= _check("replaced minute", 1 in ranges, False)
    failed |= _check("minute with no rate", 2 in ranges, False)
    failed |= _check("empty band", RateBand().reconcile({0: 10.0}), {})
    # Provenance: a minute fetch replaced keeps no range even at the same price; the forecast fill keeps it
    tagged = band.reconcile({0: 10.0, 1: 10.0, 2: 10.0}, {0: "user", 1: "future"})
    failed |= _check("replaced at the same price", 0 in tagged, False)
    failed |= _check("forecast-filled minute", tagged.get(1), (9.0, 11.0))
    failed |= _check("untagged minute", tagged.get(2), (9.0, 11.0))
    return failed


def _test_fetch_agilepredict_band(my_predbat):
    """
    Through the real fetch_sensor_data(): the AgilePredict range reaches the minutes the forecast fills, and no
    others - not the minutes the rate sensor prices, nor the minutes copied from the day before.
    """
    entity = "sensor.metric_octopus_import_band_test"
    ha = my_predbat.ha_interface
    ha.dummy_items[entity] = {"state": "on", "rates": [{"value_inc_vat": 25.5, "valid_from": (my_predbat.midnight_utc).isoformat(), "valid_to": (my_predbat.midnight_utc + timedelta(hours=1)).isoformat()}]}
    prices = []
    for slot in range(-2, 4):
        when = my_predbat.midnight_utc + timedelta(minutes=120 + slot * 30)
        prices.append({"date_time": when.isoformat(), "agile_pred": 30.0, "agile_low": 28.0, "agile_high": 33.0})
    payload = [{"name": "Region | G", "created_at": my_predbat.midnight_utc.isoformat(), "prices": prices}]
    args = {
        "load_today": "sensor.load_today_test",
        "metric_octopus_import": entity,
        "futurerate_agilepredict": True,
        "futurerate_agilepredict_region": "G",
        "futurerate_adjust_auto": False,
        "futurerate_adjust_import": True,
        "futurerate_adjust_export": False,
    }
    try:
        with patch.object(FutureRate, "download_agilepredict_data", return_value=payload):
            _replans, watched = _run_fetch(my_predbat, args=args, save=False, watch=("rate_import", "rate_import_band", "rate_export_band"))
    finally:
        ha.dummy_items.pop(entity, None)
    band = watched["rate_import_band"]
    failed = _check("forecast minute rate", watched["rate_import"].get(120), 30.0)
    failed |= _check("forecast minute range", band.get(120), (28.0, 33.0))
    failed |= _check("last forecast minute range", band.get(179), (28.0, 33.0))
    failed |= _check("sensor-priced minute has no forecast range", 0 in band, False)
    failed |= _check("copied minute has no range", 24 * 60 in band, False)
    failed |= _check("no export range", watched["rate_export_band"], {})
    return failed


def _test_fetch_agilepredict_export_band(my_predbat):
    """
    Through the real fetch_sensor_data(): with only futurerate_adjust_export on, the AgilePredict export forecast's
    range reaches the export band on the minutes it fills, and the import band stays empty.
    """
    import_entity = "sensor.metric_octopus_import_band_test"
    export_entity = "sensor.metric_octopus_export_band_test"
    ha = my_predbat.ha_interface
    for entity, price in ((import_entity, 25.5), (export_entity, 15.0)):
        ha.dummy_items[entity] = {"state": "on", "rates": [{"value_inc_vat": price, "valid_from": (my_predbat.midnight_utc).isoformat(), "valid_to": (my_predbat.midnight_utc + timedelta(hours=1)).isoformat()}]}

    def payload(pred, low, high):
        """Return an AgilePredict payload covering 01:00 to 03:00 at one price and range."""
        prices = []
        for slot in range(-2, 4):
            when = my_predbat.midnight_utc + timedelta(minutes=120 + slot * 30)
            prices.append({"date_time": when.isoformat(), "agile_pred": pred, "agile_low": low, "agile_high": high})
        return [{"name": "Region | G", "created_at": my_predbat.midnight_utc.isoformat(), "prices": prices}]

    def download(url):
        """Serve the export forecast for the &export=true request and the import forecast otherwise."""
        return payload(12.0, 9.0, 14.0) if url.endswith("&export=true") else payload(30.0, 28.0, 33.0)

    args = {
        "load_today": "sensor.load_today_test",
        "metric_octopus_import": import_entity,
        "metric_octopus_export": export_entity,
        "futurerate_agilepredict": True,
        "futurerate_agilepredict_region": "G",
        "futurerate_adjust_auto": False,
        "futurerate_adjust_import": False,
        "futurerate_adjust_export": True,
    }
    try:
        with patch.object(FutureRate, "download_agilepredict_data", side_effect=download):
            _replans, watched = _run_fetch(my_predbat, args=args, save=False, watch=("rate_export", "rate_import_band", "rate_export_band"))
    finally:
        ha.dummy_items.pop(import_entity, None)
        ha.dummy_items.pop(export_entity, None)
    band = watched["rate_export_band"]
    failed = _check("export forecast minute rate", watched["rate_export"].get(120), 12.0)
    failed |= _check("export forecast minute range", band.get(120), (9.0, 14.0))
    failed |= _check("last export forecast minute range", band.get(179), (9.0, 14.0))
    failed |= _check("sensor-priced export minute has no forecast range", 0 in band, False)
    failed |= _check("no import range", watched["rate_import_band"], {})
    return failed


def _test_fetch_slot_band(my_predbat):
    """
    Through the real fetch_sensor_data(): low / high keys on a metric_spot_import sensor's slots become the import
    range, scaled like the price, and a rate override on one slot removes its range. The same sensor read through
    metric_octopus_import gives the same range.
    """
    entity = "sensor.spot_band_test"
    ha = my_predbat.ha_interface
    slots = []
    for slot in range(4):
        start = my_predbat.midnight_utc + timedelta(minutes=slot * 30)
        slots.append({"start": start.isoformat(), "end": (start + timedelta(minutes=30)).isoformat(), "value": 0.30, "low": 0.25, "high": 0.45})
    ha.dummy_items[entity] = {"state": "on", "raw_today": slots}
    override = [{"start": "01:00:00", "end": "01:30:00", "rate": 5.0}]
    failed = False
    try:
        for arg in ("metric_spot_import", "metric_octopus_import"):
            args = {"load_today": "sensor.load_today_test", arg: entity, "rates_import_override": override, "futurerate_agilepredict": False}
            _replans, watched = _run_fetch(my_predbat, args=args, save=False, watch=("rate_import", "rate_import_band"))
            band = watched["rate_import_band"]
            failed |= _check(arg + " slot range", band.get(0), (25.0, 45.0))
            failed |= _check(arg + " last slot range", band.get(119), (25.0, 45.0))
            failed |= _check(arg + " overridden slot rate", watched["rate_import"].get(60), 5.0)
            failed |= _check(arg + " overridden slot has no range", 60 in band, False)
    finally:
        ha.dummy_items.pop(entity, None)
    return failed


def _test_fetch_slot_export_band(my_predbat):
    """
    Through the real fetch_sensor_data(): low / high keys on a metric_spot_export sensor's slots become the export
    range, scaled like the price, and the import band stays empty.
    """
    entity = "sensor.spot_export_band_test"
    ha = my_predbat.ha_interface
    slots = []
    for slot in range(4):
        start = my_predbat.midnight_utc + timedelta(minutes=slot * 30)
        slots.append({"start": start.isoformat(), "end": (start + timedelta(minutes=30)).isoformat(), "value": 0.15, "low": 0.10, "high": 0.20})
    ha.dummy_items[entity] = {"state": "on", "raw_today": slots}
    args = {"load_today": "sensor.load_today_test", "metric_spot_export": entity, "futurerate_agilepredict": False}
    try:
        _replans, watched = _run_fetch(my_predbat, args=args, save=False, watch=("rate_export", "rate_import_band", "rate_export_band"))
    finally:
        ha.dummy_items.pop(entity, None)
    band = watched["rate_export_band"]
    failed = _check("export slot rate", watched["rate_export"].get(0), 15.0)
    failed |= _check("export slot range", band.get(0), (10.0, 20.0))
    failed |= _check("last export slot range", band.get(119), (10.0, 20.0))
    failed |= _check("no import range from an export sensor", watched["rate_import_band"], {})
    return failed


def _test_publish_range(my_predbat):
    """
    publish_rates() puts the range on the import sensor as results_range, and nothing on a side without one. A
    time with no range is published at zero width on its rate, so a gap between two ranges (an overridden slot)
    is not shaded across, and the last slot of a range is closed by the time after it.
    """
    saved = (my_predbat.rate_import_band, my_predbat.rate_export_band)
    try:
        step = my_predbat.plan_interval_minutes
        minute = (my_predbat.minutes_now // step) * step
        # Ranges at minute and minute + 2 steps, with a gap at minute + 1 step
        my_predbat.rate_import_band = {minute: (18.004, 24.5), minute + 2 * step: (18.004, 24.5)}
        my_predbat.rate_export_band = {}
        rates = {m: 20.0 for m in range(-24 * 60, my_predbat.minutes_now + my_predbat.forecast_minutes + 24 * 60)}
        my_predbat.publish_rates(rates, False)
        my_predbat.publish_rates(rates, True)

        def stamp_at(at):
            """The published stamp of a minute."""
            return (my_predbat.midnight_utc + timedelta(minutes=at)).strftime(TIME_FORMAT)

        published = my_predbat.dashboard_values[my_predbat.prefix + ".rates"]["attributes"].get("results_range", {})
        failed = _check("range at minute", published.get(stamp_at(minute)), [18.0, 24.5])
        failed |= _check("gap is zero width", published.get(stamp_at(minute + step)), [20.0, 20.0])
        failed |= _check("second range", published.get(stamp_at(minute + 2 * step)), [18.0, 24.5])
        failed |= _check("range closed after its last slot", published.get(stamp_at(minute + 3 * step)), [20.0, 20.0])
        failed |= _check("export has no results_range", "results_range" in my_predbat.dashboard_values[my_predbat.prefix + ".rates_export"]["attributes"], False)
    finally:
        my_predbat.rate_import_band, my_predbat.rate_export_band = saved
    return failed


def test_rate_band(my_predbat=None):
    """Run the RateBand tests."""
    print("**** Running rate band tests ****")
    failed = False
    for name, fn in [("from_minutes", _test_from_minutes), ("from_slots", _test_from_slots), ("merge_and_without", _test_merge_and_without), ("reconcile", _test_reconcile)]:
        if fn():
            print("  FAIL: {}".format(name))
            failed = True
    if my_predbat is not None:
        for name, fn in [("fetch_agilepredict_band", _test_fetch_agilepredict_band), ("fetch_agilepredict_export_band", _test_fetch_agilepredict_export_band), ("fetch_slot_band", _test_fetch_slot_band), ("fetch_slot_export_band", _test_fetch_slot_export_band), ("publish_range", _test_publish_range)]:
            if fn(my_predbat):
                print("  FAIL: {}".format(name))
                failed = True
    return failed
