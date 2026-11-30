# -----------------------------------------------------------------------------
# Predbat Home Battery System
# Copyright Trefor Southwell 2026 - All Rights Reserved
# This application maybe used for personal use only and not for commercial use
# -----------------------------------------------------------------------------
# fmt off
# pylint: disable=consider-using-f-string
# pylint: disable=line-too-long
# pylint: disable=attribute-defined-outside-init

"""Tests for the rate grid wiring: battery_rate_grid_update, its storage, the fallback to manual curves and the sensors."""

import shutil
import tempfile
from datetime import timedelta

from tests.fleet_rig import setup_fleet
from tests.test_infra import TestHAInterface, MockStorageComponents, make_test_storage, run_async
from predbat import PredBat
from battery_curve import charge_day
import fetch as fetch_module
import yaml

from battery_rate_grid import rate_grid_curve
from utils import rate_curve_function
from config import APPS_SCHEMA
from const import BATTERY_RATE_GRID_KEY_SETTLE_MAX_MINUTES, BATTERY_RATE_GRID_KEY_SETTLE_MINUTES, BATTERY_RATE_GRID_RETRY_MINUTES, BATTERY_RATE_GRID_MAX_AGE_DAYS, BATTERY_RATE_GRID_RESAVE_MINUTES, BATTERY_RATE_GRID_SCAN_MINUTES, PREDICT_STEP, TIME_FORMAT

# How far apart two plan cycles' reads of a key must be stamped for it to count as settled: the stamps are rounded down to
# PREDICT_STEP, so one step is held in hand
SETTLE_GAP = BATTERY_RATE_GRID_KEY_SETTLE_MINUTES + PREDICT_STEP


class FakeInverter:
    """An inverter whose rate grid scan returns the samples a test sets (None means the history was missing)."""

    def __init__(self):
        """Nothing scanned yet."""
        self.scan = {False: {}, True: {}}
        self.calls = {False: 0, True: 0}
        self.days = {}
        self.curve_scan_coverage = {}

    def find_rate_grid_samples(self, discharge, days=None):
        """The samples set for this direction."""
        self.calls[discharge] += 1
        self.days.setdefault(discharge, []).append(days)
        value = self.scan[discharge]
        return None if value is None else {day: [list(entry) for entry in entries] for day, entries in value.items()}


class FlakyStorage:
    """A storage whose first `fails` reads come back as None, as a failed KeyDB or file read does."""

    def __init__(self, storage, fails):
        """Wrap a real storage."""
        self.storage = storage
        self.fails = fails

    async def load(self, module, filename):
        """None for the first reads, then the real data."""
        if self.fails > 0:
            self.fails -= 1
            return None
        return await self.storage.load(module, filename)

    async def save(self, module, filename, data, format="yaml", expiry=None):
        """Saves go through."""
        return await self.storage.save(module, filename, data, format=format, expiry=expiry)


class RecordingStorage(FlakyStorage):
    """A storage that never fails and records the expiry each save asked for."""

    def __init__(self, storage):
        """Wrap a real storage."""
        super().__init__(storage, 0)
        self.expiries = {}

    async def save(self, module, filename, data, format="yaml", expiry=None):
        """Record the expiry, then save."""
        self.expiries[filename] = expiry
        return await super().save(module, filename, data, format=format, expiry=expiry)


def _check(name, condition, detail=""):
    """Print and return a failure when condition is false."""
    if not condition:
        print("ERROR: {} failed {}".format(name, detail))
        return True
    return False


def _make(args=None):
    """A PredBat with a 10 kWh, 2.6 kW battery and the given apps.yaml settings applied."""
    my_predbat = PredBat()
    my_predbat.states = {}
    my_predbat.reset()
    my_predbat.update_time()
    my_predbat.ha_interface = TestHAInterface()
    my_predbat.auto_config()
    my_predbat.load_user_config()
    for key in ("battery_charge_power_curve", "battery_discharge_power_curve", "battery_temperature_charge_curve", "battery_temperature_discharge_curve"):
        my_predbat.args.pop(key, None)  # the test apps.yaml sets a charge curve
    for key, value in (args or {}).items():
        my_predbat.args[key] = value
    my_predbat.fetch_config_options()
    my_predbat.soc_max = 10.0
    my_predbat.battery_rate_max_charge = 2600 / 60000
    my_predbat.battery_rate_max_discharge = 2600 / 60000
    return my_predbat


def _samples(my_predbat, days=4, temps=(10, 20), knee=70):
    """Learnable segments: full rate below the knee SoC, 0.3 above, over `days` evidence days."""
    samples = {}
    for d in range(days):
        day = charge_day(my_predbat.now_utc, d * 24 * 60 + 60, my_predbat.local_tz)
        rows = samples.setdefault(day, [])
        for temp in temps:
            for soc in range(10, 100, 4):
                rows.append([soc + 0.4, temp + 0.3, 1.0 if soc < knee else 0.3])
    return samples


def _sensor(my_predbat, kind, attribute=None):
    """The published binary sensor for a rate grid, or one of its attributes."""
    my_predbat.publish_battery_rate_grid_sensors()
    return my_predbat.get_state_wrapper("binary_sensor.{}_battery_{}_rate_grid".format(my_predbat.prefix, kind), attribute=attribute)


def _update(my_predbat, inv):
    """Run both grid updates."""
    my_predbat.battery_rate_grid_update(inv, False)
    my_predbat.battery_rate_grid_update(inv, True)


def _settle(my_predbat, inv, cycles=3, minutes=6):
    """
    Run the updates over several cycles a few minutes apart: an empty store reads back as None, like a failed read,
    so a new install's first save waits until the reads have failed on separate cycles for long enough.
    """
    for _ in range(cycles):
        _update(my_predbat, inv)
        my_predbat.now_utc += timedelta(minutes=minutes)


def run_battery_rate_grid_update_tests(my_predbat_unused=None):
    """Run the rate grid wiring tests."""
    failed = False
    tmpdir = tempfile.mkdtemp()
    try:
        print("Test 1: no curves and no evidence - the default grid (full rate, 1C capped)")
        my_predbat = _make()
        storage = make_test_storage(my_predbat, tmpdir + "/t1")
        my_predbat.components = MockStorageComponents(storage)
        inv = FakeInverter()
        _update(my_predbat, inv)
        failed |= _check("t1 source", my_predbat.battery_rate_grid_source.get("charge") == "default", my_predbat.battery_rate_grid_source)
        failed |= _check("t1 grid", rate_grid_curve(my_predbat.battery_charge_rate_grid, 10)[:101] == (1.0,) * 101)
        failed |= _check("t1 sensor off", _sensor(my_predbat, "charge") == "off")

        print("Test 2: a manual SoC curve is the fallback; 'auto' means no manual curve")
        my_predbat = _make({"battery_charge_power_curve": {100: 0.5}})
        my_predbat.components = MockStorageComponents(make_test_storage(my_predbat, tmpdir + "/t2"))
        _update(my_predbat, FakeInverter())
        failed |= _check("t2 source", my_predbat.battery_rate_grid_source.get("charge") == "manual", my_predbat.battery_rate_grid_source)
        failed |= _check("t2 grid", rate_grid_curve(my_predbat.battery_charge_rate_grid, 10)[100] == 0.5)
        my_predbat = _make({"battery_charge_power_curve": "auto"})
        my_predbat.components = MockStorageComponents(make_test_storage(my_predbat, tmpdir + "/t2b"))
        _update(my_predbat, FakeInverter())
        failed |= _check("t2 auto is unset", my_predbat.battery_rate_grid_source.get("charge") == "default", my_predbat.battery_rate_grid_source)

        print("Test 3: enough evidence learns the grid, on by default, and the sensor shows it")
        my_predbat = _make({"battery_charge_power_curve": {100: 0.5}})
        storage = make_test_storage(my_predbat, tmpdir + "/t3")
        my_predbat.components = MockStorageComponents(storage)
        inv = FakeInverter()
        inv.scan[False] = _samples(my_predbat)
        _settle(my_predbat, inv)
        failed |= _check("t3 auto on by default", my_predbat.battery_rate_grid_auto is True)
        failed |= _check("t3 source", my_predbat.battery_rate_grid_source.get("charge") == "learned", my_predbat.battery_rate_grid_source)
        row = rate_grid_curve(my_predbat.battery_charge_rate_grid, 15)
        failed |= _check("t3 learned taper", row[90] < 0.5 and row[30] > 0.95, (row[30], row[90]))
        failed |= _check("t3 sensor on", _sensor(my_predbat, "charge") == "on")
        for attribute in ("source", "cells", "days", "temperature_range", "updated", "last_scan", "table"):
            failed |= _check("t3 attribute " + attribute, _sensor(my_predbat, "charge", attribute) is not None, attribute)
        failed |= _check("t3 discharge has no evidence", my_predbat.battery_rate_grid_source.get("discharge") == "default", my_predbat.battery_rate_grid_source)
        saved = run_async(storage.load("predbat", "battery_rate_grid_charge"))
        failed |= _check("t3 saved", isinstance(saved, dict) and len(saved.get("samples", {})) == 4 and saved.get("updated"), saved and list(saved.keys()))

        print("Test 3b: the evidence is saved with an expiry past its retention, so a backend's default lifetime cannot drop it (#6225)")
        my_predbat = _make({"battery_charge_power_curve": {100: 0.5}})
        recording = RecordingStorage(make_test_storage(my_predbat, tmpdir + "/t3b"))
        my_predbat.components = MockStorageComponents(recording)
        inv = FakeInverter()
        inv.scan[False] = _samples(my_predbat)
        _settle(my_predbat, inv)
        expiry = recording.expiries.get("battery_rate_grid_charge")
        failed |= _check("t3b saved", "battery_rate_grid_charge" in recording.expiries, recording.expiries)
        failed |= _check("t3b expiry past retention", expiry is not None and expiry >= my_predbat.now_utc + timedelta(days=BATTERY_RATE_GRID_MAX_AGE_DAYS), expiry)
        failed |= _check("t3b reads back", isinstance(run_async(recording.load("predbat", "battery_rate_grid_charge")), dict))

        print("Test 3c: unchanged evidence is still re-saved once after a restart and then daily, so its expiry keeps moving (#6225)")
        restarted = _make({"battery_charge_power_curve": {100: 0.5}})
        resaves = RecordingStorage(recording.storage)
        restarted.components = MockStorageComponents(resaves)
        quiet = FakeInverter()
        quiet.scan[False] = None  # no new evidence: the scan leaves the stored samples alone
        _update(restarted, quiet)
        failed |= _check("t3c saved after the first load", "battery_rate_grid_charge" in resaves.expiries, resaves.expiries)
        resaves.expiries.clear()
        # Within the hour no scan (and so no re-fit) is due: nothing changed, so nothing is saved
        restarted.now_utc += timedelta(minutes=30)
        _update(restarted, quiet)
        failed |= _check("t3c not again within a day", "battery_rate_grid_charge" not in resaves.expiries, resaves.expiries)
        # A day after the last save it is saved again although still nothing has changed
        restarted.battery_rate_grid_last_save["charge"] = restarted.now_utc - timedelta(minutes=BATTERY_RATE_GRID_RESAVE_MINUTES)
        restarted.now_utc += timedelta(minutes=1)
        _update(restarted, quiet)
        expiry = resaves.expiries.get("battery_rate_grid_charge")
        failed |= _check("t3c again a day later", expiry is not None and expiry >= restarted.now_utc + timedelta(days=BATTERY_RATE_GRID_MAX_AGE_DAYS), expiry)

        print("Test 4: a second call within the scan interval does not rescan; after a restart the stored evidence is used")
        calls = inv.calls[False]
        failed |= _check("t4 one scan while settling", calls == 1, inv.calls)
        _update(my_predbat, inv)
        failed |= _check("t4 no rescan", inv.calls[False] == calls, inv.calls)
        my_predbat.now_utc += timedelta(minutes=BATTERY_RATE_GRID_SCAN_MINUTES + 1)
        _update(my_predbat, inv)
        failed |= _check("t4 rescan when due", inv.calls[False] == calls + 1, inv.calls)
        failed |= _check("t4 first scan reads up to 28 days, daily scans 2", inv.days[False] == [28, 2], inv.days)
        restarted = _make({"battery_charge_power_curve": {100: 0.5}})
        restarted.components = MockStorageComponents(storage)
        inv2 = FakeInverter()
        inv2.scan[False] = None
        _update(restarted, inv2)
        failed |= _check("t4 restored", restarted.battery_rate_grid_source.get("charge") == "learned", restarted.battery_rate_grid_source)

        print("Test 4b: after a restart the first scan reads only the days since the stored last success (#6287)")
        my_predbat = _make({"battery_charge_power_curve": {100: 0.5}})
        storage = make_test_storage(my_predbat, tmpdir + "/t4b")
        my_predbat.components = MockStorageComponents(storage)
        inv = FakeInverter()
        inv.scan[False] = _samples(my_predbat)
        _settle(my_predbat, inv)
        saved = run_async(storage.load("predbat", "battery_rate_grid_charge"))
        saved_fields = saved and {k: saved.get(k) for k in ("last_success", "scan_key")}
        failed |= _check("t4b last success saved", isinstance(saved, dict) and isinstance(saved.get("last_success"), str) and saved.get("scan_key") == my_predbat.rate_grid_scan_key(False), saved_fields)
        failed |= _check("t4b no no-evidence record written alongside evidence", run_async(storage.load("predbat", "battery_rate_grid_charge_empty_scan")) is None)
        # An API override of export_limit is a live value, not part of the configured settings the key hashes
        key_discharge = my_predbat.rate_grid_scan_key(True)
        my_predbat.manual_api = ["export_limit=3000"]
        failed |= _check("t4b an export_limit API override keeps the discharge key", my_predbat.rate_grid_scan_key(True) == key_discharge, my_predbat.rate_grid_scan_key(True))
        my_predbat.manual_api = []
        # The rated rate may drift by 2% (a maximum reported live), like the size; more is a change
        drifted = list(my_predbat.rate_grid_scan_key(False))
        drifted[0] = drifted[0] * 1.01
        failed |= _check("t4b a 1% rated rate drift matches", my_predbat.rate_grid_scan_key_matches(drifted, my_predbat.rate_grid_scan_key(False)))
        drifted[0] = drifted[0] * 1.05
        failed |= _check("t4b a 6% rated rate change does not match", not my_predbat.rate_grid_scan_key_matches(drifted, my_predbat.rate_grid_scan_key(False)))
        # With a soc_percent sensor the SoC of a sample does not depend on the battery size, so the size is not in the key
        my_predbat.args["soc_percent"] = "sensor.battery_soc"
        key_percent = my_predbat.rate_grid_scan_key(False)
        my_predbat.soc_max = 12.0
        failed |= _check("t4b a soc_percent key ignores the battery size", key_percent[1] is None and my_predbat.rate_grid_scan_key(False) == key_percent, key_percent)
        failed |= _check("t4b a soc_kw key does not match a soc_percent one", not my_predbat.rate_grid_scan_key_matches(saved["scan_key"], key_percent))
        my_predbat.soc_max = 10.0
        my_predbat.args.pop("soc_percent")

        restarts = [0]

        def restart(hours_later, setup=None, payload=None):
            """
            A new instance `hours_later` after the original's clock, on its own copy of the saved store (or of `payload`), so
            one case's save cannot set up the next; returns the days its scans read and the instance. Run a second time
            SETTLE_GAP later, as a scan under a key that differs from the stored one waits for a later cycle to agree on it.
            """
            restarts[0] += 1
            store = make_test_storage(my_predbat, tmpdir + "/t4b_{}".format(restarts[0]))
            run_async(store.save("predbat", "battery_rate_grid_charge", payload or saved, format="json"))
            restarted = _make({"battery_charge_power_curve": {100: 0.5}})
            restarted.now_utc = my_predbat.now_utc + timedelta(hours=hours_later)
            if setup:
                setup(restarted)
            restarted.components = MockStorageComponents(store)
            scanner = FakeInverter()
            scanner.scan[False] = {}
            restarted.battery_rate_grid_update(scanner, False)
            restarted.now_utc += timedelta(minutes=SETTLE_GAP)
            restarted.battery_rate_grid_update(scanner, False)
            return scanner.days.get(False), restarted

        days, restarted = restart(1)
        failed |= _check("t4b restart an hour later reads 2 days", days == [2], days)
        failed |= _check("t4b restart keeps the learned grid", restarted.battery_rate_grid_source.get("charge") == "learned", restarted.battery_rate_grid_source)
        days, _ = restart(4 * 24)
        failed |= _check("t4b restart four days later reads 5 days", days == [5], days)

        def bigger_battery(restarted):
            """The battery size changed, so the stored samples were measured against another size."""
            restarted.soc_max = 12.0

        def faster_rate(restarted):
            """The rated charge rate changed."""
            restarted.battery_rate_max_charge = 3600 / 60000

        days, _ = restart(1, bigger_battery)
        failed |= _check("t4b battery size change reads the full window", days == [28], days)
        days, _ = restart(1, faster_rate)
        failed |= _check("t4b rated rate change reads the full window", days == [28], days)

        def deeper_history(restarted):
            """battery_rate_grid_history_days raised, so the deeper window is read once."""
            restarted.battery_rate_grid_history_days = 60

        days, _ = restart(1, deeper_history)
        failed |= _check("t4b history days change reads the full window", days == [60], days)

        def shallower_history(restarted):
            """battery_rate_grid_history_days lowered: the stored samples already cover the shallower window."""
            restarted.battery_rate_grid_history_days = 14

        days, _ = restart(1, shallower_history)
        failed |= _check("t4b a lowered history days keeps the short read", days == [2], days)

        # A plan cycle fetches twice, a minute or so apart: both reads under a passing value just after a restart are not
        # enough to scan against it
        def fallback_twice(restarted):
            """The fallback size on both of a plan cycle's fetches."""
            restarted.soc_max = 8.0

        restarts[0] += 1
        store = make_test_storage(my_predbat, tmpdir + "/t4b_{}".format(restarts[0]))
        run_async(store.save("predbat", "battery_rate_grid_charge", saved, format="json"))
        restarted = _make({"battery_charge_power_curve": {100: 0.5}})
        restarted.now_utc = my_predbat.now_utc + timedelta(hours=1)
        restarted.soc_max = 8.0
        restarted.components = MockStorageComponents(store)
        scanner = FakeInverter()
        scanner.scan[False] = {}
        restarted.battery_rate_grid_update(scanner, False)
        restarted.now_utc += timedelta(seconds=40)
        restarted.battery_rate_grid_update(scanner, False)
        failed |= _check("t4b a plan cycle's two fetches do not settle a passing value", scanner.days.get(False) is None, scanner.days.get(False))
        # Nor does the next plan cycle: its stamp is one PREDICT_STEP on, but the clock is rounded down to the step, so a run
        # late in one step followed by an on-time one may be seconds apart in real time
        restarted.now_utc += timedelta(minutes=PREDICT_STEP)
        restarted.battery_rate_grid_update(scanner, False)
        failed |= _check("t4b the next plan cycle does not settle it either", scanner.days.get(False) is None, scanner.days.get(False))
        restarted.soc_max = 10.0
        restarted.now_utc += timedelta(minutes=5)
        restarted.battery_rate_grid_update(scanner, False)
        failed |= _check("t4b and the real value then reads 2 days", scanner.days.get(False) == [2], scanner.days.get(False))

        # A store written before keys were saved: the first scan waits for the key to settle, then reads the full window once
        restarts[0] += 1
        store = make_test_storage(my_predbat, tmpdir + "/t4b_{}".format(restarts[0]))
        run_async(store.save("predbat", "battery_rate_grid_charge", {"samples": saved["samples"], "updated": saved.get("updated")}, format="json"))
        pre_key = _make({"battery_charge_power_curve": {100: 0.5}})
        pre_key.now_utc = my_predbat.now_utc + timedelta(hours=1)
        pre_key.components = MockStorageComponents(store)
        scanner = FakeInverter()
        scanner.scan[False] = {}
        pre_key.battery_rate_grid_update(scanner, False)
        failed |= _check("t4b a store without a key waits on the first cycle", scanner.days.get(False) is None, scanner.days.get(False))
        pre_key.now_utc += timedelta(minutes=SETTLE_GAP)
        pre_key.battery_rate_grid_update(scanner, False)
        failed |= _check("t4b then reads the full window", scanner.days.get(False) == [28], scanner.days.get(False))
        for _ in range(BATTERY_RATE_GRID_RETRY_MINUTES // 5 + 2):
            pre_key.now_utc += timedelta(minutes=5)
            pre_key.battery_rate_grid_update(FakeInverter(), False)
        failed |= _check("t4b and no second full read follows within the hour", pre_key.battery_rate_grid_last_scan["charge"] < pre_key.now_utc - timedelta(minutes=BATTERY_RATE_GRID_RETRY_MINUTES), pre_key.battery_rate_grid_last_scan)

        # A store written before last_success was saved (or with a time ahead of the clock) gets the full window, as before
        days, _ = restart(1, payload={"samples": saved["samples"], "updated": saved["updated"]})
        failed |= _check("t4b store without last_success reads the full window", days == [28], days)
        days, _ = restart(-1)
        failed |= _check("t4b last success ahead of the clock reads the full window", days == [28], days)

        def lossier_battery(restarted):
            """battery_loss changed."""
            restarted.battery_loss = restarted.battery_loss - 0.05

        def drifted_size(restarted):
            """battery_scaling_auto or SoH moved the size by 1%, within the tolerance."""
            restarted.soc_max = restarted.soc_max * 1.01

        def samples_only_in_memory(restarted):
            """Samples already held in memory, but none in the store the last success came from."""
            restarted.battery_rate_grid_samples["charge"] = saved["samples"]

        days, _ = restart(1, lossier_battery)
        failed |= _check("t4b battery_loss change reads the full window", days == [28], days)
        days, _ = restart(1, drifted_size)
        failed |= _check("t4b battery size drift within the tolerance reads 2 days", days == [2], days)
        days, _ = restart(1, payload=dict(saved, samples={}))
        failed |= _check("t4b a store whose scans found no evidence yet reads 2 days", days == [2], days)
        day = sorted(saved["samples"])[0]
        days, _ = restart(1, samples_only_in_memory, payload=dict(saved, samples={day: "not a sample list"}))
        failed |= _check("t4b a store that lost samples to cleaning reads the full window", days == [28], days)

        # A fix to a setting the scan reads re-measures the days the history holds; an unrelated setting does not
        def set_arg(name, value):
            """A setup that changes one apps.yaml setting."""

            def setup(restarted):
                """Set it."""
                restarted.args[name] = value

            return setup

        for name, value in (("battery_power_invert", True), ("grid_power", "sensor.another_grid_power"), ("battery_temperature_history", "sensor.battery_temperature"), ("charge_rate", "number.another_charge_rate")):
            days, _ = restart(1, set_arg(name, value))
            failed |= _check("t4b a change to {} reads the full window".format(name), days == [28], days)
        # Only the first inverter's grid_power is read by the scan, so only it is part of the key
        saved_inverters, saved_grid = my_predbat.args.get("num_inverters"), my_predbat.args.get("grid_power")
        try:
            my_predbat.args["num_inverters"] = 2
            my_predbat.args["grid_power"] = ["sensor.grid_power", "sensor.second_grid_power"]
            key_two = my_predbat.rate_grid_scan_key(False)
            my_predbat.args["grid_power"] = ["sensor.grid_power", "sensor.another_second_grid_power"]
            failed |= _check("t4b a second inverter's grid_power is not in the key", my_predbat.rate_grid_scan_key(False) == key_two)
            my_predbat.args["grid_power"] = ["sensor.another_grid_power", "sensor.another_second_grid_power"]
            failed |= _check("t4b the first inverter's grid_power is", my_predbat.rate_grid_scan_key(False) != key_two)
        finally:
            for name, value in (("num_inverters", saved_inverters), ("grid_power", saved_grid)):
                if value is None:
                    my_predbat.args.pop(name, None)
                else:
                    my_predbat.args[name] = value
        # A key field added later is compared too, and a malformed or short stored key is no match rather than an error
        key = my_predbat.rate_grid_scan_key(True)
        failed |= _check("t4b an appended key field is compared", not my_predbat.rate_grid_scan_key_matches(key + ["a"], key + ["b"]))
        failed |= _check("t4b a malformed stored key is no match", not my_predbat.rate_grid_scan_key_matches(key, ["x"] + key[1:]))
        failed |= _check("t4b a short stored key is no match", not my_predbat.rate_grid_scan_key_matches(key[:7], key[:7]))
        # A stored key is checked once where it is read: a damaged one is no key, so the scan reads the full window
        failed |= _check("t4b a valid stored key is kept", my_predbat.rate_grid_stored_key(list(key)) == key)
        for name, position, value in (("NaN rate", 0, float("nan")), ("bool history days", 4, True), ("bool version", 5, True), ("text loss", 2, "x"), ("number hash", 6, 1)):
            damaged = list(key)
            damaged[position] = value
            failed |= _check("t4b a stored key with a {} is no key".format(name), my_predbat.rate_grid_stored_key(damaged) is None, damaged)
        failed |= _check("t4b a stored key of another length is no key", my_predbat.rate_grid_stored_key(key[:7]) is None)
        days, _ = restart(1, payload=dict(saved, scan_key=[float("nan")] + saved["scan_key"][1:]))
        failed |= _check("t4b a restart with a damaged stored key reads the full window", days == [28], days)
        days, _ = restart(1, set_arg("export_limit", 3000))
        failed |= _check("t4b export_limit is not part of the charge key", days == [2], days)
        days, _ = restart(1, set_arg("car_charging_battery_size", 77))
        failed |= _check("t4b an unrelated setting keeps the short read", days == [2], days)
        scan_version = fetch_module.BATTERY_RATE_GRID_SCAN_VERSION
        fetch_module.BATTERY_RATE_GRID_SCAN_VERSION = scan_version + 1
        try:
            days, _ = restart(1)
        finally:
            fetch_module.BATTERY_RATE_GRID_SCAN_VERSION = scan_version
        failed |= _check("t4b a new scan version reads the full window", days == [28], days)
        key_discharge, export_limit = my_predbat.rate_grid_scan_key(True), my_predbat.args.get("export_limit")
        my_predbat.args["export_limit"] = 3000
        failed |= _check("t4b export_limit is part of the discharge key", my_predbat.rate_grid_scan_key(True) != key_discharge, key_discharge)
        export_cap = my_predbat.battery_rate_max_export
        key_discharge = my_predbat.rate_grid_scan_key(True)
        my_predbat.battery_rate_max_export = export_cap / 2
        failed |= _check("t4b the export cap is part of the discharge key only", my_predbat.rate_grid_scan_key(True) != key_discharge and my_predbat.rate_grid_scan_key(False)[-1] is None, key_discharge)
        # The cap drifts with a rated rate reported live, so it gets the same tolerance
        drifted = list(my_predbat.rate_grid_scan_key(True))
        drifted[7] = drifted[7] * 1.01
        failed |= _check("t4b a 1% export cap drift matches", my_predbat.rate_grid_scan_key_matches(drifted, my_predbat.rate_grid_scan_key(True)))
        drifted[7] = my_predbat.rate_grid_scan_key(True)[7] * 1.03
        failed |= _check("t4b a 3% export cap change does not match", not my_predbat.rate_grid_scan_key_matches(drifted, my_predbat.rate_grid_scan_key(True)))
        drifted[7] = 0
        failed |= _check("t4b a 0 export cap does not match a live one", not my_predbat.rate_grid_scan_key_matches(drifted, my_predbat.rate_grid_scan_key(True)))
        my_predbat.battery_rate_max_export = export_cap
        if export_limit is None:
            my_predbat.args.pop("export_limit")
        else:
            my_predbat.args["export_limit"] = export_limit

        damaged_rows = {stored_day: list(entries) for stored_day, entries in saved["samples"].items()}
        damaged_rows[day] = damaged_rows[day] + [["bad"]]
        days, _ = restart(1, payload=dict(saved, samples=damaged_rows))
        failed |= _check("t4b a store that lost rows within a day to cleaning reads the full window", days == [28], days)

        # Each direction's key follows its own scaling
        key_charge, key_discharge = my_predbat.rate_grid_scan_key(False), my_predbat.rate_grid_scan_key(True)
        scaling_discharge = my_predbat.battery_rate_max_scaling_discharge
        my_predbat.battery_rate_max_scaling_discharge = scaling_discharge + 0.1
        failed |= _check("t4b discharge scaling changes the discharge key only", my_predbat.rate_grid_scan_key(True) != key_discharge and my_predbat.rate_grid_scan_key(False) == key_charge, (key_discharge, my_predbat.rate_grid_scan_key(True)))
        my_predbat.battery_rate_max_scaling_discharge = scaling_discharge

        # A change while running: the next save keeps the key the stored samples were measured under, so a restart before
        # the next scan still reads the full window; the next scan reads the full window itself and stamps the new key
        my_predbat.battery_loss = my_predbat.battery_loss - 0.05
        my_predbat.battery_rate_grid_last_save["charge"] = my_predbat.now_utc - timedelta(minutes=BATTERY_RATE_GRID_RESAVE_MINUTES)
        my_predbat.now_utc += timedelta(minutes=30)
        _update(my_predbat, inv)
        saved_live = run_async(storage.load("predbat", "battery_rate_grid_charge"))
        failed |= _check("t4b a save after a live change keeps the measured key", saved_live.get("scan_key") == saved.get("scan_key"), saved_live.get("scan_key"))
        days_before = list(inv.days[False])
        for _ in range(2 * BATTERY_RATE_GRID_RETRY_MINUTES // 5):
            my_predbat.now_utc += timedelta(minutes=5)
            _update(my_predbat, inv)
        failed |= _check("t4b a settled live change waits for the daily scan, not the hour", inv.days[False] == days_before, inv.days[False])
        my_predbat.now_utc += timedelta(minutes=BATTERY_RATE_GRID_SCAN_MINUTES + 1)
        _update(my_predbat, inv)
        failed |= _check("t4b the next scan after a live change reads the full window", inv.days[False][len(days_before) :] == [28], inv.days[False])
        saved_live = run_async(storage.load("predbat", "battery_rate_grid_charge"))
        failed |= _check("t4b and stamps the new key", saved_live.get("scan_key") == my_predbat.rate_grid_scan_key(False), saved_live.get("scan_key"))

        print("Test 4d: a key that changes for one cycle when a scan is due does not re-measure the stored days (#6287)")
        my_predbat = _make({"battery_charge_power_curve": {100: 0.5}})
        storage_4d = make_test_storage(my_predbat, tmpdir + "/t4d")
        my_predbat.components = MockStorageComponents(storage_4d)
        inv = FakeInverter()
        inv.scan[False] = _samples(my_predbat)
        _settle(my_predbat, inv)
        first = len(inv.days[False])
        my_predbat.now_utc += timedelta(minutes=BATTERY_RATE_GRID_SCAN_MINUTES)
        my_predbat.soc_max = 8.0  # a fallback size while an entity is unavailable, for one cycle
        my_predbat.battery_rate_grid_update(inv, False)
        failed |= _check("t4d the due scan waits", len(inv.days[False]) == first, inv.days[False])
        my_predbat.soc_max = 10.0
        my_predbat.now_utc += timedelta(minutes=5)
        my_predbat.battery_rate_grid_update(inv, False)
        failed |= _check("t4d and then reads 2 days", inv.days[False][first:] == [2], inv.days[False])
        # A key that never settles still gets its scan, once a due scan has waited BATTERY_RATE_GRID_KEY_SETTLE_MAX_MINUTES
        first = len(inv.days[False])
        my_predbat.now_utc += timedelta(minutes=BATTERY_RATE_GRID_SCAN_MINUTES)
        cycles = BATTERY_RATE_GRID_KEY_SETTLE_MAX_MINUTES // 5
        for cycle in range(cycles + 1):
            if cycle == cycles:
                failed |= _check("t4d a key that never settles waits", inv.days[False][first:] == [], inv.days[False])
            my_predbat.soc_max = 8.0 - cycle * 0.4
            my_predbat.battery_rate_grid_update(inv, False)
            my_predbat.now_utc += timedelta(minutes=5)
        failed |= _check("t4d and is scanned once the wait runs out", inv.days[False][first:] == [28], inv.days[False])
        # A changed key that holds is scanned once later plan cycles have agreed on it for SETTLE_GAP, reading the full window
        first = len(inv.days[False])
        my_predbat.now_utc += timedelta(minutes=BATTERY_RATE_GRID_SCAN_MINUTES)
        my_predbat.soc_max = 12.0
        for _ in range(3):
            my_predbat.battery_rate_grid_update(inv, False)
            my_predbat.now_utc += timedelta(minutes=5)
        failed |= _check("t4d a change that holds reads the full window after the settle time", inv.days[False][first:] == [28], inv.days[False])
        # The first cycle after a restart is covered too: a size read as its fallback there waits, and the real one reads 2 days
        saved_4d = run_async(storage_4d.load("predbat", "battery_rate_grid_charge"))
        restarted = _make({"battery_charge_power_curve": {100: 0.5}})
        restarted.now_utc = my_predbat.now_utc + timedelta(hours=1)
        restarted.soc_max = 8.0
        restarted.components = MockStorageComponents(storage_4d)
        scanner = FakeInverter()
        restarted.battery_rate_grid_update(scanner, False)
        restarted.soc_max = 12.0
        restarted.now_utc += timedelta(minutes=5)
        restarted.battery_rate_grid_update(scanner, False)
        failed |= _check("t4d a fallback size on the first cycle after a restart waits, then reads 2 days", scanner.days.get(False) == [2] and isinstance(saved_4d, dict), scanner.days.get(False))
        # And when the store only reads back on the read just before the scan, its key still counts for the wait (two hours
        # on, after the last restart's save)
        restarted = _make({"battery_charge_power_curve": {100: 0.5}})
        restarted.now_utc = my_predbat.now_utc + timedelta(hours=2)
        restarted.soc_max = 8.0
        restarted.components = MockStorageComponents(FlakyStorage(storage_4d, 1))
        scanner = FakeInverter()
        restarted.battery_rate_grid_update(scanner, False)
        restarted.soc_max = 12.0
        restarted.now_utc += timedelta(minutes=5)
        restarted.battery_rate_grid_update(scanner, False)
        failed |= _check("t4d a store read back just before the scan still makes a fallback size wait", scanner.days.get(False) == [2], scanner.days.get(False))

        # A quick update reuses the last plan cycle's values, so however long a passing value stands it confirms nothing and
        # starts no scan; and once a scan under a passing value has run (the wait ran out), the real key re-measures within the hour
        my_predbat = _make({"battery_charge_power_curve": {100: 0.5}})
        my_predbat.components = MockStorageComponents(make_test_storage(my_predbat, tmpdir + "/t4d2"))
        inv = FakeInverter()
        inv.scan[False] = _samples(my_predbat)
        _settle(my_predbat, inv)
        first = len(inv.days[False])
        my_predbat.now_utc += timedelta(minutes=BATTERY_RATE_GRID_SCAN_MINUTES)
        my_predbat.soc_max = 8.0
        my_predbat.battery_rate_grid_update(inv, False)  # a plan cycle that reads the fallback size, then a slow plan
        for _ in range(BATTERY_RATE_GRID_KEY_SETTLE_MAX_MINUTES + 10):
            my_predbat.now_utc += timedelta(minutes=1)
            my_predbat.battery_rate_grid_update(inv, False, quick=True)
        failed |= _check("t4d quick updates never scan under an unconfirmed key", inv.days[False][first:] == [], inv.days[False])
        for _ in range(BATTERY_RATE_GRID_KEY_SETTLE_MAX_MINUTES // 5 + 1):
            my_predbat.soc_max = 8.0 if my_predbat.soc_max != 8.0 else 7.0  # never agreeing, until the wait runs out
            my_predbat.now_utc += timedelta(minutes=5)
            my_predbat.battery_rate_grid_update(inv, False)
        failed |= _check("t4d the wait runs out on a plan cycle", inv.days[False][first:] == [28], inv.days[False])
        my_predbat.soc_max = 10.0
        for _ in range(BATTERY_RATE_GRID_RETRY_MINUTES // 5 + 2):
            my_predbat.now_utc += timedelta(minutes=5)
            my_predbat.battery_rate_grid_update(inv, False)
        failed |= _check("t4d the real key re-measures within the hour", inv.days[False][first:] == [28, 28] and my_predbat.battery_rate_grid_scan_basis["charge"][1] == 10.0, (inv.days[False], my_predbat.battery_rate_grid_scan_basis["charge"]))

        # A scan forced under a key that never settled, whose key then settles unchanged, is confirmed: a later genuine change
        # waits for the daily scan rather than the hour
        first = len(inv.days[False])
        my_predbat.now_utc += timedelta(minutes=BATTERY_RATE_GRID_SCAN_MINUTES)
        for cycle in range(BATTERY_RATE_GRID_KEY_SETTLE_MAX_MINUTES // 5 + 1):
            my_predbat.soc_max = 8.0 if cycle % 2 == 0 else 7.0
            my_predbat.battery_rate_grid_update(inv, False)
            my_predbat.now_utc += timedelta(minutes=5)
        forced_size = my_predbat.soc_max
        for _ in range(3):
            my_predbat.battery_rate_grid_update(inv, False)
            my_predbat.now_utc += timedelta(minutes=5)
        my_predbat.soc_max = 12.0
        for _ in range(2 * BATTERY_RATE_GRID_RETRY_MINUTES // 5):
            my_predbat.battery_rate_grid_update(inv, False)
            my_predbat.now_utc += timedelta(minutes=5)
        failed |= _check(
            "t4d a forced scan whose key then settles unchanged leaves a later change for the daily scan",
            inv.days[False][first:] == [28] and my_predbat.battery_rate_grid_scan_basis["charge"][1] == forced_size,
            (inv.days[False], my_predbat.battery_rate_grid_scan_basis["charge"]),
        )

        # While a due scan waits and the store cannot be read, a quick update reads the store once, not again before the scan
        class CountingStorage(FlakyStorage):
            """A storage whose reads all fail, counting them."""

            def __init__(self, storage):
                """Every read fails."""
                super().__init__(storage, 10**6)
                self.reads = 0

            async def load(self, module, filename):
                """Count, then fail."""
                self.reads += 1
                return await super().load(module, filename)

        counting = CountingStorage(make_test_storage(my_predbat, tmpdir + "/t4d3"))
        quiet = _make({"battery_charge_power_curve": {100: 0.5}})
        quiet.components = MockStorageComponents(counting)
        quiet.battery_rate_grid_update(FakeInverter(), False)
        before = counting.reads
        quiet.now_utc += timedelta(minutes=1)
        quiet.battery_rate_grid_update(FakeInverter(), False, quick=True)
        failed |= _check("t4d a quick update during the wait reads the store once", counting.reads - before == 1, counting.reads - before)

        # A wait whose key went back to the stored one ends there: when that scan's read fails, its hourly retry still makes a
        # new passing value wait, rather than scanning under it at once because the old wait has run past the hour
        my_predbat = _make({"battery_charge_power_curve": {100: 0.5}})
        my_predbat.components = MockStorageComponents(make_test_storage(my_predbat, tmpdir + "/t4d4"))
        inv = FakeInverter()
        inv.scan[False] = _samples(my_predbat)
        _settle(my_predbat, inv)
        my_predbat.now_utc += timedelta(minutes=BATTERY_RATE_GRID_SCAN_MINUTES)
        my_predbat.soc_max = 8.0
        my_predbat.battery_rate_grid_update(inv, False)  # the due scan waits
        inv.scan[False] = None  # the history read fails from here on
        my_predbat.soc_max = 10.0
        my_predbat.now_utc += timedelta(minutes=5)
        my_predbat.battery_rate_grid_update(inv, False)  # back to the stored key: scanned, and the read fails
        first = len(inv.days[False])
        for cycle in range(BATTERY_RATE_GRID_RETRY_MINUTES // 5 - 1):
            my_predbat.now_utc += timedelta(minutes=5)
            my_predbat.soc_max = 7.0 if cycle % 2 == 0 else 9.0  # then never settles, so only the match can end the wait
            my_predbat.battery_rate_grid_update(inv, False)
        failed |= _check("t4d no retry before the hour", inv.days[False][first:] == [], inv.days[False][first:])
        my_predbat.now_utc += timedelta(minutes=5)
        my_predbat.soc_max = 8.0  # a passing value just as the hourly retry falls due
        my_predbat.battery_rate_grid_update(inv, False)
        failed |= _check(
            "t4d a wait that ended does not cut short the next one",
            inv.days[False][first:] == [] and my_predbat.battery_rate_grid_basis_wait_since.get("charge") == my_predbat.now_utc,
            (inv.days[False][first:], my_predbat.battery_rate_grid_basis_wait_since.get("charge")),
        )

        # A wait ends once its key settles: when the scan under that key then fails, a different passing value at the hourly
        # retry waits afresh rather than inheriting the old wait's hour
        my_predbat = _make({"battery_charge_power_curve": {100: 0.5}})
        my_predbat.components = MockStorageComponents(make_test_storage(my_predbat, tmpdir + "/t4d6"))
        inv = FakeInverter()
        inv.scan[False] = _samples(my_predbat)
        _settle(my_predbat, inv)
        my_predbat.now_utc += timedelta(minutes=BATTERY_RATE_GRID_SCAN_MINUTES)
        my_predbat.soc_max = 12.0  # a real change: waits, then settles and is scanned
        inv.scan[False] = None  # but the history read fails
        first = len(inv.days[False])
        my_predbat.battery_rate_grid_update(inv, False)
        my_predbat.now_utc += timedelta(minutes=SETTLE_GAP)
        my_predbat.battery_rate_grid_update(inv, False)
        failed |= _check("t4d the settled change is scanned", inv.days[False][first:] == [28], inv.days[False][first:])
        for _ in range(BATTERY_RATE_GRID_RETRY_MINUTES // 5 - 1):
            my_predbat.now_utc += timedelta(minutes=5)
            my_predbat.battery_rate_grid_update(inv, False)
        my_predbat.now_utc += timedelta(minutes=5)
        my_predbat.soc_max = 8.0  # a passing third value just as the hourly retry falls due
        my_predbat.battery_rate_grid_update(inv, False)
        failed |= _check(
            "t4d a settled wait does not carry over to a third key",
            inv.days[False][first:] == [28] and my_predbat.battery_rate_grid_basis_wait_since.get("charge") == my_predbat.now_utc,
            (inv.days[False][first:], my_predbat.battery_rate_grid_basis_wait_since.get("charge")),
        )

        # Nor does a wait kept by a forced scan whose read failed outlive a key that then settles while no scan is due
        my_predbat = _make({"battery_charge_power_curve": {100: 0.5}})
        my_predbat.components = MockStorageComponents(make_test_storage(my_predbat, tmpdir + "/t4d7"))
        inv = FakeInverter()
        inv.scan[False] = None
        for cycle in range(BATTERY_RATE_GRID_KEY_SETTLE_MAX_MINUTES // 5 + 1):
            my_predbat.soc_max = 8.0 if cycle % 2 == 0 else 7.0  # never settles: the scan is forced and fails
            my_predbat.battery_rate_grid_update(inv, False)
            my_predbat.now_utc += timedelta(minutes=5)
        first = len(inv.days[False])
        my_predbat.soc_max = 9.0  # then settles while the retry is not due
        for _ in range(BATTERY_RATE_GRID_RETRY_MINUTES // 5 - 1):
            my_predbat.battery_rate_grid_update(inv, False)
            my_predbat.now_utc += timedelta(minutes=5)
        failed |= _check("t4d no retry before the hour after the forced scan", inv.days[False][first:] == [], inv.days[False][first:])
        my_predbat.soc_max = 6.0  # and a passing value as the retry falls due
        my_predbat.battery_rate_grid_update(inv, False)
        failed |= _check("t4d a key that settled while not due ends a kept wait", inv.days[False][first:] == [], inv.days[False][first:])

        # Only plan cycles start the wait, so a quick update reading a changed key while a scan is due does not start the hour
        my_predbat = _make({"battery_charge_power_curve": {100: 0.5}})
        my_predbat.components = MockStorageComponents(make_test_storage(my_predbat, tmpdir + "/t4d5"))
        inv = FakeInverter()
        inv.scan[False] = _samples(my_predbat)
        _settle(my_predbat, inv)
        my_predbat.now_utc += timedelta(minutes=BATTERY_RATE_GRID_SCAN_MINUTES)
        my_predbat.soc_max = 8.0
        my_predbat.battery_rate_grid_update(inv, False, quick=True)
        failed |= _check("t4d a quick update does not start the wait", my_predbat.battery_rate_grid_basis_wait_since.get("charge") is None, my_predbat.battery_rate_grid_basis_wait_since.get("charge"))
        my_predbat.now_utc += timedelta(minutes=1)
        my_predbat.battery_rate_grid_update(inv, False)
        failed |= _check("t4d the next plan cycle does", my_predbat.battery_rate_grid_basis_wait_since.get("charge") == my_predbat.now_utc, my_predbat.battery_rate_grid_basis_wait_since.get("charge"))

        print("Test 4e: days scanned while the store could not be read, merged onto a store under another key, are re-measured (#6287)")
        my_predbat = _make({"battery_charge_power_curve": {100: 0.5}})
        storage = make_test_storage(my_predbat, tmpdir + "/t4e")
        old_key = list(my_predbat.rate_grid_scan_key(False))
        old_key[2] = old_key[2] - 0.05  # measured under another battery_loss
        run_async(storage.save("predbat", "battery_rate_grid_charge", {"samples": _samples(my_predbat), "last_success": (my_predbat.now_utc - timedelta(hours=2)).strftime(TIME_FORMAT), "scan_key": old_key}, format="json"))
        # Two cycles of failed reads (the store twice and the record on the first, the store twice on the second), SETTLE_GAP
        # apart: the second cycle's settled key reads the full window into memory
        my_predbat.components = MockStorageComponents(FlakyStorage(storage, 5))
        inv = FakeInverter()
        inv.scan[False] = _samples(my_predbat)
        for _ in range(3):
            my_predbat.battery_rate_grid_update(inv, False)
            my_predbat.now_utc += timedelta(minutes=SETTLE_GAP)
        failed |= _check("t4e one full read while the store could not be read", inv.days[False] == [28], inv.days[False])
        failed |= _check("t4e no key describes the merged samples", my_predbat.battery_rate_grid_scan_basis.get("charge") is None, my_predbat.battery_rate_grid_scan_basis.get("charge"))
        my_predbat.now_utc += timedelta(minutes=BATTERY_RATE_GRID_SCAN_MINUTES)
        for _ in range(3):
            my_predbat.battery_rate_grid_update(inv, False)
            my_predbat.now_utc += timedelta(minutes=SETTLE_GAP)
        failed |= _check("t4e so the next scan reads the full window again", inv.days[False] == [28, 28], inv.days[False])

        # An empty store under another key holds no samples measured under it: the key of the days scanned meanwhile stands
        my_predbat = _make({"battery_charge_power_curve": {100: 0.5}})
        storage = make_test_storage(my_predbat, tmpdir + "/t4e2")
        run_async(storage.save("predbat", "battery_rate_grid_charge", {"samples": {}, "last_success": (my_predbat.now_utc - timedelta(hours=2)).strftime(TIME_FORMAT), "scan_key": old_key}, format="json"))
        my_predbat.components = MockStorageComponents(FlakyStorage(storage, 5))
        inv = FakeInverter()
        inv.scan[False] = _samples(my_predbat)
        for _ in range(3):
            my_predbat.battery_rate_grid_update(inv, False)
            my_predbat.now_utc += timedelta(minutes=SETTLE_GAP)
        failed |= _check("t4e an empty store's key does not unset the scanned days' key", my_predbat.battery_rate_grid_scan_basis.get("charge") == my_predbat.rate_grid_scan_key(False), my_predbat.battery_rate_grid_scan_basis.get("charge"))

        # A scan forced when the wait ran out, whose history read fails, retries within the hour without waiting again
        my_predbat = _make({"battery_charge_power_curve": {100: 0.5}})
        my_predbat.components = MockStorageComponents(make_test_storage(my_predbat, tmpdir + "/t4e3"))
        inv = FakeInverter()
        inv.scan[False] = None
        for cycle in range(BATTERY_RATE_GRID_KEY_SETTLE_MAX_MINUTES // 5 + 1):
            my_predbat.soc_max = 8.0 if cycle % 2 == 0 else 7.0
            my_predbat.battery_rate_grid_update(inv, False)
            my_predbat.now_utc += timedelta(minutes=5)
        failed |= _check("t4e the wait runs out and the scan fails", inv.days.get(False) == [28], inv.days.get(False))
        # The key goes on never settling: carry on alternating from where the wait left off
        flips = BATTERY_RATE_GRID_KEY_SETTLE_MAX_MINUTES // 5 + 1
        for cycle in range(flips, flips + BATTERY_RATE_GRID_RETRY_MINUTES // 5 + 1):
            my_predbat.soc_max = 8.0 if cycle % 2 == 0 else 7.0
            my_predbat.battery_rate_grid_update(inv, False)
            my_predbat.now_utc += timedelta(minutes=5)
        failed |= _check("t4e the retry runs within the hour", inv.days.get(False) == [28, 28], inv.days.get(False))

        print("Test 4c: a direction whose scans never find evidence still restarts with a short scan (#6287)")
        my_predbat = _make()
        storage = make_test_storage(my_predbat, tmpdir + "/t4c")
        my_predbat.components = MockStorageComponents(storage)
        inv = FakeInverter()  # the discharge scans find nothing, as on a system that never force-exports
        for _ in range(26 * 12):
            my_predbat.battery_rate_grid_update(inv, True)
            my_predbat.now_utc += timedelta(minutes=5)
        failed |= _check("t4c two scans in 26 hours", inv.days.get(True) == [28, 2], inv.days.get(True))
        failed |= _check("t4c no evidence store written", run_async(storage.load("predbat", "battery_rate_grid_discharge")) is None)
        record = run_async(storage.load("predbat", "battery_rate_grid_discharge_empty_scan"))
        failed |= _check("t4c no-evidence record saved", isinstance(record, dict) and isinstance(record.get("last_success"), str) and record.get("scan_key") == my_predbat.rate_grid_scan_key(True), record)
        failures = my_predbat.battery_rate_grid_load_failures.get("discharge", [])
        failed |= _check("t4c the failed-read list stays bounded", len(failures) <= 3, len(failures))

        def restart_empty(setup=None, record_payload=None, evidence=None, fails=0):
            """
            A new instance an hour after the original's clock, on a store holding only the no-evidence record (or
            `record_payload`, and the evidence store `evidence` when given); returns the days its discharge scans read, run a
            second time SETTLE_GAP later as restart() is.
            """
            restarts[0] += 1
            store = make_test_storage(my_predbat, tmpdir + "/t4c_{}".format(restarts[0]))
            run_async(store.save("predbat", "battery_rate_grid_discharge_empty_scan", record_payload or record, format="json"))
            if evidence is not None:
                run_async(store.save("predbat", "battery_rate_grid_discharge", evidence, format="json"))
            restarted = _make()
            restarted.now_utc = my_predbat.now_utc + timedelta(hours=1)
            if setup:
                setup(restarted)
            restarted.components = MockStorageComponents(FlakyStorage(store, fails))
            scanner = FakeInverter()
            restarted.battery_rate_grid_update(scanner, True)
            restarted.now_utc += timedelta(minutes=SETTLE_GAP)
            restarted.battery_rate_grid_update(scanner, True)
            return scanner.days.get(True)

        days = restart_empty()
        failed |= _check("t4c a restart reads 2 days", days == [2], days)
        failed |= _check("t4c a battery_loss change reads the full window", restart_empty(lossier_battery) == [28])
        future = (my_predbat.now_utc + timedelta(days=2)).strftime(TIME_FORMAT)
        failed |= _check("t4c a record ahead of the clock reads the full window", restart_empty(record_payload=dict(record, last_success=future)) == [28])
        # A store written before this change holds evidence but no last success: the record does not stand in for it
        failed |= _check("t4c evidence without a last success reads the full window", restart_empty(evidence={"samples": _samples(my_predbat)}) == [28])
        # The evidence store read, the second evidence store read just before the scan and the record read all fail
        failed |= _check("t4c a failed record read reads the full window", restart_empty(fails=3) == [28])
        # An evidence store that read back but whose samples were all dropped by cleaning reads the full window: the record
        # does not stand in for it
        damaged = {"samples": {sorted(_samples(my_predbat))[0]: "not a sample list"}, "last_success": record["last_success"], "scan_key": record["scan_key"]}
        failed |= _check("t4c a fully damaged evidence store reads the full window", restart_empty(evidence=damaged) == [28])
        # Damaged evidence that reads back only after the record restored the last success: the next scan reads the full window
        restarts[0] += 1
        store = make_test_storage(my_predbat, tmpdir + "/t4c_{}".format(restarts[0]))
        run_async(store.save("predbat", "battery_rate_grid_discharge_empty_scan", record, format="json"))
        run_async(store.save("predbat", "battery_rate_grid_discharge", damaged, format="json"))
        late = _make()
        late.now_utc = my_predbat.now_utc + timedelta(hours=1)
        late.components = MockStorageComponents(FlakyStorage(store, 2))
        scanner = FakeInverter()
        late.battery_rate_grid_update(scanner, True)
        for _ in range(BATTERY_RATE_GRID_RETRY_MINUTES // 5 + 2):
            late.now_utc += timedelta(minutes=5)
            late.battery_rate_grid_update(scanner, True)
        failed |= _check("t4c damaged evidence read back late reads the full window", scanner.days.get(True) == [2, 28], scanner.days.get(True))

        # A store that has read back, with no evidence in it, keeps the last success itself: no record is written alongside
        restarts[0] += 1
        store = make_test_storage(my_predbat, tmpdir + "/t4c_{}".format(restarts[0]))
        run_async(store.save("predbat", "battery_rate_grid_discharge", {"samples": {}, "last_success": record["last_success"], "scan_key": record["scan_key"]}, format="json"))
        loaded = _make()
        loaded.now_utc = my_predbat.now_utc + timedelta(days=2)
        loaded.components = MockStorageComponents(store)
        loaded.battery_rate_grid_update(FakeInverter(), True)
        failed |= _check("t4c a loaded empty store writes no record", run_async(store.load("predbat", "battery_rate_grid_discharge_empty_scan")) is None)
        failed |= _check("t4c and saves its own last success", (run_async(store.load("predbat", "battery_rate_grid_discharge")) or {}).get("last_success") != record["last_success"])

        # Once evidence is found and saved the record is retired, so a restart whose evidence reads fail does not use it
        inv.scan[True] = _samples(my_predbat)
        my_predbat.now_utc += timedelta(minutes=BATTERY_RATE_GRID_SCAN_MINUTES)
        _settle(my_predbat, inv, cycles=4)
        failed |= _check("t4c evidence saved", bool((run_async(storage.load("predbat", "battery_rate_grid_discharge")) or {}).get("samples")))
        retired = run_async(storage.load("predbat", "battery_rate_grid_discharge_empty_scan"))
        failed |= _check("t4c record retired", retired == {"retired": True}, retired)
        failed |= _check("t4c a retired record reads the full window", restart_empty(record_payload=retired, fails=1) == [28])

        print("Test 5: auto off - the manual curve is used, the evidence is still gathered and stored")
        my_predbat = _make({"battery_charge_power_curve": {100: 0.5}, "battery_rate_grid_auto": False})
        storage = make_test_storage(my_predbat, tmpdir + "/t5")
        my_predbat.components = MockStorageComponents(storage)
        inv = FakeInverter()
        inv.scan[False] = _samples(my_predbat)
        _settle(my_predbat, inv)
        failed |= _check("t5 source", my_predbat.battery_rate_grid_source.get("charge") == "manual", my_predbat.battery_rate_grid_source)
        failed |= _check("t5 grid", rate_grid_curve(my_predbat.battery_charge_rate_grid, 15)[100] == 0.5)
        saved = run_async(storage.load("predbat", "battery_rate_grid_charge"))
        failed |= _check("t5 stored", isinstance(saved, dict) and len(saved.get("samples", {})) == 4)

        print("Test 6: a failed first read does not lose the stored year")
        my_predbat = _make()
        storage = make_test_storage(my_predbat, tmpdir + "/t6")
        old_day = charge_day(my_predbat.now_utc, 200 * 24 * 60, my_predbat.local_tz)
        run_async(storage.save("predbat", "battery_rate_grid_charge", {"samples": {old_day: [[50.0, 12.0, 0.4]]}, "updated": None}, format="json"))
        my_predbat.components = MockStorageComponents(FlakyStorage(storage, 1))
        inv = FakeInverter()
        inv.scan[False] = _samples(my_predbat)
        _update(my_predbat, inv)
        saved = run_async(storage.load("predbat", "battery_rate_grid_charge"))
        failed |= _check("t6 old day kept", isinstance(saved, dict) and old_day in saved.get("samples", {}), saved and sorted(saved.get("samples", {}).keys()))

        print("Test 6b: a storage outage longer than one cycle does not overwrite the stored year")
        my_predbat = _make()
        storage = make_test_storage(my_predbat, tmpdir + "/t6b")
        old_day = charge_day(my_predbat.now_utc, 200 * 24 * 60, my_predbat.local_tz)
        run_async(storage.save("predbat", "battery_rate_grid_charge", {"samples": {old_day: [[50.0, 12.0, 0.4]]}, "updated": None}, format="json"))
        # The first cycle reads the store, the store again just before the scan, and the no-evidence record
        my_predbat.components = MockStorageComponents(FlakyStorage(storage, 3))
        inv = FakeInverter()
        inv.scan[False] = _samples(my_predbat)
        my_predbat.battery_rate_grid_update(inv, False)
        saved = run_async(storage.load("predbat", "battery_rate_grid_charge"))
        failed |= _check("t6b nothing saved while the store cannot be read", saved == {"samples": {old_day: [[50.0, 12.0, 0.4]]}, "updated": None}, saved and sorted(saved.get("samples", {}).keys()))
        my_predbat.now_utc += timedelta(minutes=SETTLE_GAP)
        my_predbat.battery_rate_grid_update(inv, False)
        saved = run_async(storage.load("predbat", "battery_rate_grid_charge"))
        failed |= _check("t6b merged once readable", isinstance(saved, dict) and old_day in saved.get("samples", {}) and len(saved.get("samples", {})) == 5, saved and sorted(saved.get("samples", {}).keys()))

        print("Test 6b2: a long outage with scans that find nothing does not save an empty store over the stored year (#6287)")
        my_predbat = _make()
        storage = make_test_storage(my_predbat, tmpdir + "/t6b2")
        stored_year = {"samples": {old_day: [[50.0, 12.0, 0.4]]}, "updated": None}
        run_async(storage.save("predbat", "battery_rate_grid_charge", stored_year, format="json"))
        my_predbat.components = MockStorageComponents(FlakyStorage(storage, 1000))
        inv = FakeInverter()
        inv.scan[False] = {}
        for _ in range(12):
            my_predbat.battery_rate_grid_update(inv, False)
            my_predbat.now_utc += timedelta(minutes=61)
        saved = run_async(storage.load("predbat", "battery_rate_grid_charge"))
        failed |= _check("t6b2 stored year kept", saved == stored_year, saved)

        print("Test 6c: a new install's empty store is saved once the reads have come back empty on separate cycles")
        my_predbat = _make()
        storage = make_test_storage(my_predbat, tmpdir + "/t6c")
        my_predbat.components = MockStorageComponents(storage)
        inv = FakeInverter()
        inv.scan[False] = _samples(my_predbat)
        my_predbat.battery_rate_grid_update(inv, False)
        failed |= _check("t6c not saved on the first cycle", run_async(storage.load("predbat", "battery_rate_grid_charge")) is None)
        for _ in range(3):
            my_predbat.now_utc += timedelta(minutes=6)
            my_predbat.battery_rate_grid_update(inv, False)
        saved = run_async(storage.load("predbat", "battery_rate_grid_charge"))
        failed |= _check("t6c saved later", isinstance(saved, dict) and len(saved.get("samples", {})) == 4, saved)

        print("Test 8: with no manual curves a gap in the evidence is interpolated, not filled to the highest allowed rate")
        my_predbat = _make()
        my_predbat.components = MockStorageComponents(make_test_storage(my_predbat, tmpdir + "/t8"))
        inv = FakeInverter()
        gap = {}
        for d in range(4):
            day = charge_day(my_predbat.now_utc, d * 24 * 60 + 60, my_predbat.local_tz)
            gap[day] = [[soc + 0.4, temp + 0.3, rate] for temp in range(5, 25) for soc, rate in ((20, 0.9), (60, 0.5))]
        inv.scan[False] = gap
        _settle(my_predbat, inv, cycles=2, minutes=SETTLE_GAP)  # a new install's first scan waits for the key to settle
        value = rate_grid_curve(my_predbat.battery_charge_rate_grid, 15)[40]
        failed |= _check("t8 interpolated", my_predbat.battery_rate_grid_source.get("charge") == "learned" and 0.6 < value < 0.8, (my_predbat.battery_rate_grid_source, value))

        print("Test 9: the per-curve lookup caches are bounded")
        failed |= _check("t9 outer", rate_curve_function.cache_info().maxsize <= 64, rate_curve_function.cache_info())
        failed |= _check("t9 inner", rate_curve_function((1.0,) * 101 + (1.0, float("inf"))).cache_info().maxsize <= 2048)

        print("Test 10: debug dumps carry the learned grids but not the evidence or derived grids")
        dump = yaml.unsafe_load(my_predbat.create_debug_yaml(write_file=False))
        for key in ("battery_rate_grid_samples", "battery_rate_grid_cache", "battery_rate_grid_manual", "battery_charge_rate_grid", "battery_discharge_rate_grid"):
            failed |= _check("t10 excluded " + key, key not in dump)
        failed |= _check("t10 learned kept", "battery_rate_grid_learned" in dump)

        print("Test 11: the scan windows come from apps.yaml, a failed scan is retried hourly, and a gap widens the next window")
        my_predbat = _make({"battery_rate_grid_history_days": 14, "battery_rate_grid_scan_days": 3})
        my_predbat.components = MockStorageComponents(make_test_storage(my_predbat, tmpdir + "/t11"))
        inv = FakeInverter()
        inv.scan[False] = None  # the history fetch fails
        my_predbat.battery_rate_grid_update(inv, False)  # a new install's first scan waits for the key to settle
        my_predbat.now_utc += timedelta(minutes=SETTLE_GAP)
        my_predbat.battery_rate_grid_update(inv, False)
        my_predbat.now_utc += timedelta(minutes=30)
        my_predbat.battery_rate_grid_update(inv, False)
        failed |= _check("t11 no retry within the hour", inv.days[False] == [14], inv.days)
        my_predbat.now_utc += timedelta(minutes=31)
        inv.scan[False] = _samples(my_predbat)
        my_predbat.battery_rate_grid_update(inv, False)
        failed |= _check("t11 retried with the full window, as nothing has been read yet", inv.days[False] == [14, 14], inv.days)
        my_predbat.now_utc += timedelta(minutes=61)
        my_predbat.battery_rate_grid_update(inv, False)
        failed |= _check("t11 no hourly scan once one has succeeded", inv.days[False] == [14, 14], inv.days)
        my_predbat.now_utc += timedelta(days=1)
        my_predbat.battery_rate_grid_update(inv, False)
        failed |= _check("t11 daily window from apps.yaml", inv.days[False] == [14, 14, 3], inv.days)
        my_predbat.now_utc += timedelta(days=4)
        my_predbat.battery_rate_grid_update(inv, False)
        failed |= _check("t11 a four-day gap widens the window", inv.days[False] == [14, 14, 3, 5], inv.days)
        my_predbat.now_utc += timedelta(days=40)
        my_predbat.battery_rate_grid_update(inv, False)
        failed |= _check("t11 the window never exceeds the history setting", inv.days[False][-1] == 14, inv.days)

        print("Test 12: an upgrade rescans the history - stored days it covers are replaced, older ones are kept")
        # Discharge evidence stored by a version that measured exports at an export cap just under the discharge rating as a
        # dip (0.96). After the restart the first scan reads the full window and finds the same days at 1.0.
        my_predbat = _make()
        storage = make_test_storage(my_predbat, tmpdir + "/t12")
        covered = [charge_day(my_predbat.now_utc, d * 24 * 60 + 60, my_predbat.local_tz) for d in range(6)]
        partial_day = charge_day(my_predbat.now_utc, 6 * 24 * 60 + 60, my_predbat.local_tz)
        old_day = charge_day(my_predbat.now_utc, 12 * 24 * 60 + 60, my_predbat.local_tz)
        stale = {day: [[60.0, 15.0, 0.96]] for day in covered + [old_day]}
        run_async(storage.save("predbat", "battery_rate_grid_discharge", {"samples": stale, "updated": None}, format="json"))
        my_predbat.components = MockStorageComponents(storage)
        inv = FakeInverter()
        inv.scan[True] = {day: [[60.0, 15.0, 1.0]] for day in covered}
        inv.curve_scan_coverage = {"grid_discharge": partial_day}  # the history reached part way into this day
        # A store from before scan keys were saved waits for the key to settle (#6287), then reads the full window
        my_predbat.battery_rate_grid_update(inv, True)
        my_predbat.now_utc += timedelta(minutes=SETTLE_GAP)
        my_predbat.battery_rate_grid_update(inv, True)
        failed |= _check("t12 the first scan after a restart reads the full window", inv.days.get(True) == [28], inv.days)
        saved = run_async(storage.load("predbat", "battery_rate_grid_discharge"))
        saved_samples = (saved or {}).get("samples", {})
        failed |= _check("t12 covered days replaced", all(saved_samples.get(day) == [[60.0, 15.0, 1.0]] for day in covered), saved_samples)
        failed |= _check("t12 a day past the history is kept", saved_samples.get(old_day) == [[60.0, 15.0, 0.96]], saved_samples)

        print("Test 13: fetch_inverter_data() passes its quick flag to both rate grid updates (#6287)")
        my_predbat = _make()
        setup_fleet(my_predbat, "matched_pair", soc=50, aggregate=False)
        seen = []
        my_predbat.battery_rate_grid_update = lambda inverter, discharge, quick=False: seen.append((discharge, quick))
        my_predbat.fetch_inverter_data()
        my_predbat.fetch_inverter_data(quick=True)
        failed |= _check("t13 quick forwarded", seen == [(False, False), (True, False), (False, True), (True, True)], seen)

        print("Test 7: the options")
        failed |= _check("t7 new option", "battery_rate_grid_auto" in APPS_SCHEMA and "battery_rate_grid_history_days" in APPS_SCHEMA and "battery_rate_grid_scan_days" in APPS_SCHEMA)
        failed |= _check("t7 removed option", "battery_temperature_charge_curve_auto" not in APPS_SCHEMA)
    finally:
        shutil.rmtree(tmpdir, ignore_errors=True)
    return failed


def run_battery_rate_grid_scan_gate_tests(my_predbat_unused=None):
    """
    Test rate_grid_scan_gate() on its own: when a due rate grid scan waits for a changed scan key to settle, and when it
    runs anyway (#6287).
    """
    failed = False
    print("**** Running rate grid scan gate tests ****")
    my_predbat = _make()
    key = my_predbat.rate_grid_scan_key(False)
    other = list(key)
    other[0] = key[0] * 1.5  # a rated rate well outside the tolerance
    gate = my_predbat.rate_grid_scan_gate
    start = my_predbat.now_utc
    settle = SETTLE_GAP  # the stamps are rounded down to PREDICT_STEP, so a key settles one step after the settle time

    def reset(measured):
        """Clear the gate's state, with `measured` the key the stored samples were measured under."""
        for state in (
            my_predbat.battery_rate_grid_previous_basis,
            my_predbat.battery_rate_grid_basis_since,
            my_predbat.battery_rate_grid_basis_unconfirmed,
            my_predbat.battery_rate_grid_basis_wait_since,
            my_predbat.battery_rate_grid_scan_basis,
        ):
            state.clear()
        if measured is not None:
            my_predbat.battery_rate_grid_scan_basis["charge"] = measured
        my_predbat.now_utc = start

    def at(minutes, scan_key, due, quick=False, last_scan=None):
        """Call the gate `minutes` after the start."""
        my_predbat.now_utc = start + timedelta(minutes=minutes)
        return gate("charge", scan_key, due, quick, last_scan if last_scan is not None else start - timedelta(days=1))

    print("Test 1: an unchanged key never holds a due scan back, and a scan that is not due stays not due")
    reset(key)
    failed |= _check("g1 due", at(0, key, True) == (True, False, False))
    failed |= _check("g1 not due", at(1, key, False) == (False, False, False))
    failed |= _check("g1 settles", at(settle, key, False) == (False, False, True))

    print("Test 2: a changed key holds a due scan until plan-cycle reads more than the settle time apart agree on it")
    reset(key)
    failed |= _check("g2 first read waits", at(0, other, True) == (False, True, False))
    failed |= _check("g2 wait started", my_predbat.battery_rate_grid_basis_wait_since.get("charge") == start)
    failed |= _check("g2 second fetch of the cycle waits", at(1, other, True) == (False, True, False))
    failed |= _check("g2 the next plan cycle waits", at(PREDICT_STEP, other, True) == (False, True, False))
    failed |= _check("g2 settled", at(settle, other, True) == (True, True, True))

    print("Test 3: no key known counts as a change")
    reset(None)
    failed |= _check("g3 waits", at(0, key, True) == (False, True, False))

    print("Test 4: a key that flips back restarts the settle time")
    reset(key)
    at(0, other, True)
    at(PREDICT_STEP, key, True)
    failed |= _check("g4 flip back restarts", at(settle, other, True) == (False, True, False))
    failed |= _check("g4 not one step short of its own settle time", at(2 * settle - PREDICT_STEP, other, True) == (False, True, False))
    failed |= _check("g4 settles after its own settle time", at(2 * settle, other, True) == (True, True, True))

    print("Test 5: a quick update never starts a scan under a changed key, and does not record the key it reads")
    reset(key)
    at(0, other, True)
    failed |= _check("g5 quick never scans", at(settle, other, True, quick=True) == (False, True, True))
    failed |= _check("g5 quick scans an unchanged key", at(settle, key, True, quick=True)[0])
    reset(key)
    at(0, key, False)
    at(3, other, True, quick=True)
    failed |= _check("g5 quick does not record the key", my_predbat.battery_rate_grid_previous_basis.get("charge") == key)
    failed |= _check("g5 nor restart the settle time", my_predbat.battery_rate_grid_basis_since.get("charge") == start)

    print("Test 6: a key that never settles is scanned once the wait reaches an hour")
    reset(key)
    # Two keys, neither the stored one, read in turn, so neither holds for the settle time
    flipping = [other, [key[0] * 0.5] + key[1:]]
    step = settle - 1
    reads = list(range(0, BATTERY_RATE_GRID_KEY_SETTLE_MAX_MINUTES, step))
    for n, minutes in enumerate(reads):
        failed |= _check("g6 waits at {}".format(minutes), at(minutes, flipping[n % 2], True) == (False, True, False))
    failed |= _check("g6 scans at the cap", at(BATTERY_RATE_GRID_KEY_SETTLE_MAX_MINUTES, flipping[len(reads) % 2], True) == (True, True, False))

    print("Test 7: after a full read under an unsettled key, a settled different key re-measures within the hour")
    reset(key)
    my_predbat.battery_rate_grid_basis_unconfirmed["charge"] = True
    at(0, other, False, last_scan=start)
    failed |= _check("g7 not before the retry interval", at(settle, other, False, last_scan=start) == (False, True, True))
    failed |= _check("g7 re-measures", at(BATTERY_RATE_GRID_RETRY_MINUTES, other, False, last_scan=start) == (True, True, True))
    reset(key)
    at(0, other, False, last_scan=start)
    failed |= _check("g7 only when unconfirmed", not at(BATTERY_RATE_GRID_RETRY_MINUTES, other, False, last_scan=start)[0])

    print("Test 8: a settled key matching the stored samples confirms them")
    reset(key)
    my_predbat.battery_rate_grid_basis_unconfirmed["charge"] = True
    at(0, key, False)
    failed |= _check("g8 not before it settles", my_predbat.battery_rate_grid_basis_unconfirmed.get("charge") is True)
    at(settle, key, False)
    failed |= _check("g8 confirmed", my_predbat.battery_rate_grid_basis_unconfirmed.get("charge") is False)

    print("Test 9: a key that matches the stored one again ends the wait, so a later change waits afresh")
    reset(key)
    at(0, other, True)
    at(1, key, True)
    failed |= _check("g9 wait ended", "charge" not in my_predbat.battery_rate_grid_basis_wait_since)
    failed |= _check("g9 a later change waits afresh", at(BATTERY_RATE_GRID_KEY_SETTLE_MAX_MINUTES + 5, other, True) == (False, True, False))
    # As does a changed key that settles, even when no scan is due by then
    reset(key)
    at(0, other, True)
    at(settle, other, False, last_scan=start)
    failed |= _check("g9 a settled key ends the wait", "charge" not in my_predbat.battery_rate_grid_basis_wait_since)

    print("Test 10: only plan cycles start the wait")
    reset(key)
    at(0, key, False)
    at(1, other, True, quick=True)
    failed |= _check("g10 a quick update starts no wait", "charge" not in my_predbat.battery_rate_grid_basis_wait_since)
    at(2, other, True)
    failed |= _check("g10 a plan cycle does", my_predbat.battery_rate_grid_basis_wait_since.get("charge") == start + timedelta(minutes=2))

    return failed
