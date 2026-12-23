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
Tests for the temperature-aware load forecast (heating_load.py), all on made-up homes.
"""

import copy
import json
import math
from datetime import date, datetime, timedelta, timezone
from types import SimpleNamespace
from unittest.mock import patch

import pytz

from const import PREDICT_STEP, TIME_FORMAT
from heating_load import HEATING_RECORDS_MAX, day_factor, heating_need_by_day, learn_share, normalise_setting, update_detected
from predbat import PredBat
from tests.test_infra import TestHAInterface
from utils import MinuteArray

UTC = timezone.utc


def check(failed, ok, message):
    """Print message as an error unless ok, and return the updated failure flag."""
    if not ok:
        print("ERROR: {}".format(message))
        return True
    return failed


def near(got, want, tolerance=0.01):
    """True if got is a number within tolerance of want."""
    return got is not None and abs(got - want) <= tolerance


def hourly(start, temperatures):
    """The temperature sensor's results for hourly values from start."""
    return {(start + timedelta(hours=hour)).strftime(TIME_FORMAT): value for hour, value in enumerate(temperatures)}


def _test_need():
    """Heating need of an average home per local day, from hourly temperatures."""
    failed = False
    start = datetime(2026, 1, 5, tzinfo=UTC)
    first, second = date(2026, 1, 5), date(2026, 1, 6)
    for temperature, want in ((0, 26.88), (5, 15.09), (10, 5.95), (14, 0.0), (20, 0.0)):
        need = heating_need_by_day(hourly(start, [temperature] * 48), UTC)
        failed = check(failed, near(need.get(second), want), "two days at {}C should need {} kWh, got {}".format(temperature, want, need.get(second)))
        failed = check(failed, first not in need, "the first day has no day before it, so no need, got {}".format(need.get(first)))

    # Buildings hold heat: 0.7 * 0 + 0.3 * 10 = 3C, a COP of 2.99
    need = heating_need_by_day(hourly(start, [10] * 24 + [0] * 24), UTC)
    failed = check(failed, near(need.get(second), 0.22 * 24 * 11 / 2.99), "a day at 0C after one at 10C should be treated as 3C, got {}".format(need.get(second)))

    # 19 values are too few for a day's mean, 20 are enough; a gap also leaves the next day without a day before it
    for count, present in ((19, False), (20, True)):
        need = heating_need_by_day(hourly(start, [5] * (24 + count)), UTC)
        failed = check(failed, (second in need) == present, "a day with {} hourly values should {}have a need".format(count, "" if present else "not "))
    results = hourly(start, [5] * 96)
    for hour in range(24, 32):
        del results[(start + timedelta(hours=hour)).strftime(TIME_FORMAT)]
    failed = check(failed, sorted(heating_need_by_day(results, UTC)) == [date(2026, 1, 8)], "a day short of values should leave itself and the next day without a need, got {}".format(sorted(heating_need_by_day(results, UTC))))

    # 23:00 UTC in June is midnight in London, so these two days start and end an hour before UTC's
    london = pytz.timezone("Europe/London")
    need = heating_need_by_day(hourly(datetime(2026, 6, 1, 23, 30, tzinfo=UTC), [5] * 48), london)
    failed = check(failed, list(need) == [date(2026, 6, 3)] and near(need[date(2026, 6, 3)], 15.09), "hours should be grouped into London days, got {}".format(need))

    # Readings that are not numbers, or stamps that are not times, are left out rather than stopping the run
    results = hourly(start, [5] * 48)
    results.update({"junk": 5, (start + timedelta(hours=47)).strftime(TIME_FORMAT): "unavailable", (start + timedelta(hours=46)).strftime(TIME_FORMAT): None})
    failed = check(failed, near(heating_need_by_day(results, UTC).get(second), 15.09), "bad readings should be left out, got {}".format(heating_need_by_day(results, UTC)))
    for empty in ({}, None, []):
        failed = check(failed, heating_need_by_day(empty, UTC) == {}, "no temperatures should give no need")
    return failed


def _test_share():
    """The share learnt from the records, for a home with and without electric heating."""
    failed = False
    for setting, share, probability in (("auto", 0.385, 0.378), ("yes", 0.771, 0.883)):
        got = learn_share([], 20, setting)
        failed = check(failed, near(got[0], share, 0.005) and near(got[1], probability, 0.005), "{} with no records should start at {} ({}), got {}".format(setting, share, probability, got))

        got = learn_share([(0.8 * change, change) for change in [5, -5] * 10], 20, setting)
        failed = check(failed, near(got[0], 0.8, 0.02) and got[1] > 0.99, "{} should learn a share of 0.8, got {}".format(setting, got))

    unrelated = [(miss, change) for miss, change in zip([1, 1, -1, -1] * 5, [5, -5] * 10)]
    got = learn_share(unrelated, 20, "auto")
    failed = check(failed, got[0] < 0.1 and got[1] < 0.01, "auto should learn that load does not follow the temperature, got {}".format(got))
    got = learn_share(unrelated, 20, "yes")
    failed = check(failed, got[0] < 0.2, "yes should learn its way down when load does not follow the temperature, got {}".format(got))

    # 120 exact records of a home with a tiny load push the weights to extremes that would underflow
    got = learn_share([(0.8 * change, change) for change in [5, -5] * 60], 0, "auto")
    failed = check(failed, near(got[0], 0.8), "120 exact records should not underflow, got {}".format(got))
    return failed


def _test_decisions():
    """Detection with its two thresholds, the day's factor and its limits, and reading the setting."""
    failed = False
    for previous, probability, want in ((False, 0.49, False), (False, 0.5, True), (True, 0.31, True), (True, 0.29, False)):
        failed = check(failed, update_detected(previous, probability) is want, "detected {} at probability {} should become {}".format(previous, probability, want))

    cases = [
        ((0.8, 15.0857, 5.9493, 20), 1.3655),
        ((0.8, None, 5.9, 20), 1.0),
        ((0.8, 15.1, None, 20), 1.0),
        ((0.8, 15.1, 5.9, 0), 1.0),
        ((1.0, 27, 0, 3), 2.0),
        ((1.0, 0, 27, 20), 0.5),
    ]
    for args, want in cases:
        failed = check(failed, near(day_factor(*args), want, 0.0001), "day_factor{} should be {}, got {}".format(args, want, day_factor(*args)))

    for value, want in ((True, "yes"), ("Yes", "yes"), ("on", "yes"), (False, "no"), ("off", "no"), ("no", "no"), ("auto", "auto"), (None, "auto"), ("banana", "auto")):
        failed = check(failed, normalise_setting(value) == want, "setting {!r} should be read as {}, got {}".format(value, want, normalise_setting(value)))
    return failed


class MemoryStorage:
    """A storage held in memory. Its first `fails` reads come back as None, as a failed read does."""

    def __init__(self, data=None, fails=0):
        """Start with data already saved, or nothing."""
        self.data = data
        self.fails = fails
        self.saves = 0

    async def load(self, module, filename):
        """The saved data, read back through JSON as a real store's is."""
        if self.fails > 0:
            self.fails -= 1
            return None
        return json.loads(json.dumps(self.data)) if self.data is not None else None

    async def save(self, module, filename, data, format="yaml", expiry=None):
        """Keep a copy of data."""
        assert (module, filename, format, expiry) == ("predbat", "heating_load", "json", None)
        self.data = json.loads(json.dumps(data))
        self.saves += 1
        return True


class MadeUpHome:
    """A home using 0.02 kWh a minute plus share times the heating need of an average home, spread evenly over each day."""

    def __init__(self, share, first=date(2026, 1, 1), days=70, temperatures=None):
        """Daily temperatures, by default swinging between 2C and 12C over 9 days so they do not line up with the weekday."""
        self.first = first
        self.temperatures = temperatures or [7 + 5 * math.sin(2 * math.pi * day / 9) for day in range(days)]
        start = datetime(first.year, first.month, first.day, tzinfo=UTC)
        self.results = hourly(start, [value for value in self.temperatures for _ in range(24)])
        self.need = heating_need_by_day(self.results, UTC)
        self.daily = [28.8 + share * self.need.get(first + timedelta(days=day), 0.0) for day in range(days)]
        self.per_minute = [daily / 1440 for daily in self.daily for _ in range(1440)]

    def silence(self, day, readings):
        """Remove the last five-minute readings of a day."""
        end = (day + 1) * 1440 - PREDICT_STEP
        self.per_minute[end - readings * PREDICT_STEP : end] = [0.0] * (readings * PREDICT_STEP)

    def visit(self, p, day, minutes_now=0, window=14):
        """Point Predbat p at a time on a day, with this home's last window + 1 days of load and its temperatures."""
        p.local_tz = UTC
        p.midnight_utc = datetime(self.first.year, self.first.month, self.first.day, tzinfo=UTC) + timedelta(days=day)
        p.minutes_now = minutes_now
        p.now_utc = p.midnight_utc + timedelta(minutes=minutes_now)
        p.max_days_previous = window + 1
        now = day * 1440 + minutes_now
        size = (window + 1) * 1440 + 2
        total, data = 0.0, {size - 1: 0.0}
        for index in range(size - 2, -1, -1):
            total += self.per_minute[now - index - 1] if now - index - 1 >= 0 else 0.0
            data[index] = total
        p.load_minutes = MinuteArray(data, size)
        p.load_minutes_age = min(window + 1, day)

    def update(self, p, day, minutes_now=0, window=14, holiday_minutes=None, raw_today=30.0):
        """Run one learning update at a time on a day."""
        self.visit(p, day, minutes_now, window)
        num_days = min(p.load_minutes_age, window)
        p.heating_update(p.now_utc, num_days, holiday_minutes, (num_days + 1) * 1440 - 1, raw_today)


def make_predbat(home, storage=None, setting="auto"):
    """A fresh Predbat reading home's temperatures and using storage."""
    p = PredBat()
    p.states = {}
    p.reset()
    p.ha_interface = TestHAInterface()
    p.log = lambda *args, **kwargs: None
    p.heat_pump = setting
    p.base_load = 0.0
    p.car_charging_hold = False
    p.car_charging_energy = None
    p.iboost_energy_subtract = False
    p.iboost_energy_today = None
    p.components = SimpleNamespace(get_component=lambda name: storage if name == "storage" else None)
    p.get_state_wrapper = lambda entity_id=None, default=None, attribute=None, **kwargs: home.results if entity_id == "sensor.predbat_temperature" and attribute == "results" else default
    return p


def _test_day_weight():
    """The day weights the forecast and the learning share are the ones the forecast has always used."""
    failed = False
    p = make_predbat(MadeUpHome(0.0))
    for args, want in (((2, 2, 1), 0.9), ((2, 1, 1), 0.63), ((2, 0, 2), 0.7 * 0.87), ((2, 6, 3), 0.5 * 0.84), ((6, 5, 1), 0.63), ((2, 2, 28), 0.1)):
        failed = check(failed, near(p.load_history_day_weight(*args), want, 1e-9), "day weight{} should be {}, got {}".format(args, want, p.load_history_day_weight(*args)))
    return failed


def _test_records():
    """Which past days get a record, and what goes in it."""
    failed = False
    home = MadeUpHome(0.8)

    # At midnight the extra day loaded beyond the window is complete, by midday it is not
    for window, minutes_now, want in ((14, 0, 5), (14, 720, 4), (7, 0, 3), (7, 720, 2), (4, 0, 0)):
        p = make_predbat(home)
        home.update(p, 30, minutes_now, window)
        dates = [str(home.first + timedelta(days=30 - back)) for back in range(want, 0, -1)]
        failed = check(failed, sorted(p.heating_records) == dates, "a {} day window at minute {} should record {}, got {}".format(window, minutes_now, dates, sorted(p.heating_records)))
        before = copy.deepcopy(p.heating_records)
        p.heating_learn_key = None  # as after a restart
        home.update(p, 30, minutes_now, window)
        failed = check(failed, p.heating_records == before, "a second run the same day should change nothing")

    # The record is the load above the forecast, against the need above that of the days in the forecast
    p = make_predbat(home)
    home.update(p, 30)
    for day, (miss, change, base, share_then) in p.heating_records.items():
        failed = check(failed, near(miss, 0.8 * change, 0.15) and 28 < base < 45 and share_then is None, "the record for {} should have a miss of 0.8 times the need change, got {}".format(day, (miss, change, base, share_then)))
    failed = check(failed, max(abs(record[1]) for record in p.heating_records.values()) > 2, "the made-up weather should change the need, got {}".format(p.heating_records))

    yesterday = str(home.first + timedelta(days=29))
    for missing, present in ((20, True), (72, True), (73, False)):
        gappy = MadeUpHome(0.8)
        gappy.silence(29, missing)
        p = make_predbat(gappy)
        gappy.update(p, 30)
        failed = check(failed, (yesterday in p.heating_records) == present, "a day with {} readings should {}get a record".format(288 - missing, "" if present else "not "))
        if present:
            record = p.heating_records[yesterday]
            # A quarter of the day missing must neither count as load that was not used nor shrink the miss
            failed = check(failed, near(record[0], 0.8 * record[1], 0.15), "missing readings should not look like a low load, got {}".format(record))

    # Any holiday reading in the day rules it out
    p = make_predbat(home)
    home.update(p, 30, holiday_minutes={minute: 1 for minute in range(600, 700)})
    failed = check(failed, yesterday not in p.heating_records and len(p.heating_records) == 4, "a holiday day should get no record, got {}".format(sorted(p.heating_records)))

    # Holiday days before it are not compared with either: they are left out of its forecast, and too many leave no record
    for holiday_days, present in ((4, True), (5, False), (13, False)):
        away = MadeUpHome(0.8)
        first_away = 29 - holiday_days
        away.per_minute[first_away * 1440 : 29 * 1440] = [0.7 * load for load in away.per_minute[first_away * 1440 : 29 * 1440]]
        p = make_predbat(away)
        away.update(p, 30, holiday_minutes={minute: 1 for minute in range(1440 + 1, (holiday_days + 1) * 1440 + 1)})
        failed = check(failed, (yesterday in p.heating_records) == present, "a day after {} days of holiday should {}get a record".format(holiday_days, "" if present else "not "))
        if present:
            record = p.heating_records[yesterday]
            failed = check(failed, near(record[0], 0.8 * record[1], 0.15) and record[2] > 28, "a low holiday load should not look like a miss, got {}".format(record))

    # The clocks go back on 25 October 2026
    autumn = MadeUpHome(0.8, first=date(2026, 9, 28))
    p = make_predbat(autumn)
    autumn.visit(p, 29)
    p.local_tz = pytz.timezone("Europe/London")
    p.heating_update(p.now_utc, 14, None, 15 * 1440 - 1, 30.0)
    failed = check(failed, "2026-10-25" not in p.heating_records and "2026-10-26" in p.heating_records, "a clock-change day should get no record, got {}".format(sorted(p.heating_records)))

    # One wild day counts for at most half its forecast
    wild = MadeUpHome(0.0)
    wild.per_minute = [20 / 1440] * len(wild.per_minute)
    wild.per_minute[29 * 1440 : 30 * 1440] = [50 / 1440] * 1440
    p = make_predbat(wild)
    wild.update(p, 30)
    failed = check(failed, near(p.heating_records[yesterday][0], 10, 0.1) and near(p.heating_records[yesterday][2], 20, 0.1), "a miss of 30 kWh on 20 should count as 10, got {}".format(p.heating_records[yesterday]))

    # Temperatures that arrive after the first run of the day are used as soon as they do
    late = MadeUpHome(0.8)
    results, late.results = late.results, {}
    p = make_predbat(late)
    late.update(p, 30)
    failed = check(failed, p.heating_records == {}, "no temperatures should give no records")
    late.results = results
    late.update(p, 30, 5)
    failed = check(failed, yesterday in p.heating_records, "records should follow once the temperatures arrive")
    return failed


def _test_learning():
    """A heated home is detected after some weeks, one without is not, and each day notes the share it began with."""
    failed = False
    for share, detected in ((0.8, True), (0.0, False)):
        home = MadeUpHome(share)
        p = make_predbat(home)
        for day in range(16, 56):
            home.update(p, day)
        failed = check(failed, near(p.heating_share, share, 0.1) and p.heating_detected is detected, "a home with a share of {} should be learnt in 40 days, got {} detected {}".format(share, p.heating_share, p.heating_detected))
        then = [p.heating_records[day][3] for day in sorted(p.heating_records)]
        failed = check(failed, then[0] is None and then[-1] is not None, "only days that began with Predbat running should note their share, got {}".format(then))
        failed = check(failed, near(then[-1], share if detected else 0, 0.1), "auto should note its share once heating is detected, got {}".format(then))

        # Day 10 is the first with enough history before it for a record, so nothing can have been learnt as it begins
        p = make_predbat(home)
        for day in (10, 11):
            home.update(p, day)
        failed = check(failed, p.heating_records[str(home.first + timedelta(days=10))][3] == 0, "auto should note 0 before it has detected heating, got {}".format(p.heating_records))

    home = MadeUpHome(0.8)
    p = make_predbat(home, setting="no")
    for day in range(16, 56):
        home.update(p, day)
    failed = check(failed, near(p.heating_share, 0.8, 0.1) and p.heating_detected, "no should still learn, got {}".format(p.heating_share))
    # Yes starts from a heated home, and does not itself count as detection
    p = make_predbat(home, setting="yes")
    home.update(p, 10)
    failed = check(failed, p.heating_records == {} and near(p.heating_share, 0.78, 0.1) and p.heating_probability > 0.8 and not p.heating_detected, "yes should start near a typical heated home, got {} {}".format(p.heating_share, p.heating_detected))

    p = make_predbat(home)
    p.heating_records = {str(date(2025, 1, 1) + timedelta(days=day)): [1.0, 1.0, 20.0, None] for day in range(130)}
    home.update(p, 30)
    failed = check(
        failed,
        len(p.heating_records) == HEATING_RECORDS_MAX == 120 and max(p.heating_records) == "2026-01-30" and min(p.heating_records) == "2025-01-16",
        "only the newest 120 records should be kept, got {} from {}".format(len(p.heating_records), min(p.heating_records)),
    )
    return failed


def _test_storage():
    """What was learnt survives a restart, and a store that cannot be read is not overwritten."""
    failed = False
    home = MadeUpHome(0.8)
    storage = MemoryStorage(data={})
    p = make_predbat(home, storage)
    for day in range(16, 50):
        home.update(p, day)
    fresh = make_predbat(home, storage)
    home.update(fresh, 49, 30)
    failed = check(failed, fresh.heating_records == p.heating_records and fresh.heating_share == p.heating_share and fresh.heating_detected, "a restart should read back what was learnt")
    # A restart does not lose the share the day began with
    home.update(fresh, 50)
    failed = check(failed, near(fresh.heating_records["2026-02-19"][3], p.heating_share, 0.001), "the day of a restart should still note its share, got {}".format(fresh.heating_records["2026-02-19"]))

    # Nothing is saved while the store may only be unreadable; then what is held is merged with it
    saved = copy.deepcopy(storage.data)
    storage.fails, storage.saves = 3, 0
    p = make_predbat(home, storage)
    for cycle in range(3):
        home.update(p, 51, cycle * 5)
        failed = check(failed, storage.saves == 0 and storage.data == saved, "nothing should be saved on cycle {} of a store that does not read back".format(cycle))
    failed = check(failed, 0 < len(p.heating_records) < 6, "learning should go on meanwhile, got {}".format(len(p.heating_records)))
    home.update(p, 51, 15)
    failed = check(failed, storage.saves == 1 and len(storage.data["records"]) == len(saved["records"]) + 1 and p.heating_detected, "once it reads back the records should be merged and saved, got {} saves".format(storage.saves))

    failed = check(failed, near(p.heating_records["2026-02-20"][3], saved["in_force"][1], 0.001), "yesterday should note its share even when the store reads back late, got {}".format(p.heating_records["2026-02-20"]))

    # Several plans in quick succession do not use up the wait for the store
    storage.fails, storage.saves = 6, 0
    p = make_predbat(home, storage)
    for _ in range(6):
        home.update(p, 52)
    failed = check(failed, storage.saves == 0, "a store should not be taken as empty within a minute, got {} saves".format(storage.saves))

    # Storage that neither reads nor writes for longer than the wait, then recovers
    storage.data, storage.fails, storage.saves = copy.deepcopy(saved), 100, 0
    p = make_predbat(home, storage)
    logs = []
    p.log = lambda message, *args, **kwargs: logs.append(message)
    working_save = storage.save

    async def broken_save(*args, **kwargs):
        """A save while storage is down."""
        return False

    storage.save = broken_save
    for cycle in range(6):
        home.update(p, 51, cycle * 5)
    storage.save, storage.fails = working_save, 0
    home.update(p, 51, 30)
    failed = check(
        failed,
        len(storage.data["records"]) == len(saved["records"]) + 1 and p.heating_detected and near(p.heating_share, 0.8, 0.1),
        "a long outage should not lose what was learnt, {} records left of {}".format(len(storage.data["records"]), len(saved["records"])),
    )
    failed = check(failed, len([line for line in logs if "starting again" in line]) == 1, "taking the store as empty should be logged once, got {}".format(logs))

    # The storage component is missing on the first cycle, as while it restarts
    storage.data, storage.saves = copy.deepcopy(saved), 0
    p = make_predbat(home, None)
    home.update(p, 51)
    p.components = SimpleNamespace(get_component=lambda name: storage)
    home.update(p, 51, 5)
    failed = check(failed, len(storage.data["records"]) == len(saved["records"]) + 1, "a late storage component should not lose what was learnt, {} records left of {}".format(len(storage.data["records"]), len(saved["records"])))

    # A new install's store never reads back
    storage = MemoryStorage()
    p = make_predbat(home, storage)
    for cycle in range(4):
        home.update(p, 30, cycle * 5)
    failed = check(failed, storage.saves == 1 and len(storage.data["records"]) == 5, "a store that never reads back should be treated as empty, got {} saves".format(storage.saves))

    # A save that fails is tried again
    storage = MemoryStorage(data={})
    p = make_predbat(home, storage)
    good_save = storage.save

    async def failing_save(*args, **kwargs):
        """A save that does not go through."""
        return False

    storage.save = failing_save
    home.update(p, 30)
    storage.save = good_save
    home.update(p, 30, 5)
    failed = check(failed, storage.saves == 1, "a failed save should be tried again")

    good = [1.0, 2.0, 20.0, None]
    for junk in ({"records": "junk"}, {"records": {"2026-01-20": [1, 2], "x": good, "2026-01-21": ["a", 1, 1, None], "2026-01-22": None}}, {"records": None, "detected": "junk", "in_force": 3}, "junk", [1]):
        gas = MadeUpHome(0.0)
        p = make_predbat(gas, MemoryStorage(data=junk))
        gas.update(p, 30)
        failed = check(failed, len(p.heating_records) == 5 and not p.heating_detected, "a store of {} should count as empty, got {}".format(junk, sorted(p.heating_records)))
    return failed


def cold_from(day, days=40):
    """Daily temperatures of 7C, then 2C from a day on."""
    return [7.0] * day + [2.0] * (days - day)


def make_forecaster(home, setting, day=30, minutes_now=0, window=14):
    """A Predbat at a time on a day, which has already learnt a share of 0.8 from the year before. Also returns its log."""
    p = make_predbat(home, setting=setting)
    home.visit(p, day, minutes_now, window)
    logs = []
    p.log = lambda message, *args, **kwargs: logs.append(message)
    p.heating_records = {str(date(2025, 1, 1) + timedelta(days=count)): [0.8 * (count % 9 - 4), count % 9 - 4, 30.0, None] for count in range(40)}
    p.forecast_minutes = 48 * 60
    p.plan_interval_minutes = 30
    p.holiday_days_left = 0
    p.holiday_load_scaling = 0.7
    p.get_holiday_minutes = lambda now_utc, num_days: None
    p.load_forecast_history = p.load_forecast_only = True
    p.calculate_inday_adjustment = True
    p.metric_inday_adjust_damping = p.load_scaling = 1.0
    p.load_scaling_dynamic = {}
    p.get_history_wrapper = lambda *args, **kwargs: None
    return p, logs


def day_load(forecast, day, minutes=1440):
    """Load forecast for the first minutes of a day, 0 being today."""
    return forecast[day * 1440 + minutes] - forecast[day * 1440]


def adjustment(p):
    """Publish the heating adjustment and return its state and attributes."""
    p.publish_heating_adjustment()
    item = p.dashboard_values["predbat.load_heating_adjustment"]
    return item["state"], item["attributes"]


def _test_correction():
    """The forecast of each day moves with its own temperature, and only when it should."""
    failed = False
    home = MadeUpHome(0.8, temperatures=cold_from(31))
    extra = 0.8 * (home.need[date(2026, 2, 1)] - home.need[date(2026, 1, 31)])

    raw = make_forecaster(home, "no")[0].compute_load_forecast_history(datetime(2026, 1, 31, tzinfo=UTC))
    p, _ = make_forecaster(home, "yes")
    forecast = p.compute_load_forecast_history(p.now_utc)
    failed = check(failed, near(day_load(forecast, 0), day_load(raw, 0), 0.05), "today is as cold as its history, so should not change: {} to {}".format(day_load(raw, 0), day_load(forecast, 0)))
    failed = check(failed, extra > 3 and near(day_load(forecast, 1) - day_load(raw, 1), extra, 0.05), "tomorrow should rise by {}, got {}".format(extra, day_load(forecast, 1) - day_load(raw, 1)))
    state, attributes = adjustment(p)
    failed = check(
        failed, near(state, 100, 0.2) and attributes["applied"] is True and near(attributes["extra_tomorrow"], extra, 0.05) and near(attributes["extra_today"], 0, 0.05), "the sensor should show the extra load, got {} {}".format(state, attributes)
    )

    # Auto only reports, until HEATING_AUTO_APPLIES says otherwise
    p, logs = make_forecaster(home, "auto")
    failed = check(failed, p.compute_load_forecast_history(p.now_utc) == raw, "auto should leave the forecast alone")
    _, attributes = adjustment(p)
    failed = check(failed, attributes["applied"] is False and near(attributes["extra_tomorrow"], extra, 0.05) and attributes["status"] == "heating detected", "auto should show what it would do, got {}".format(attributes))
    failed = check(failed, len([line for line in logs if line.startswith("Heating load:")]) == 1, "one line should be logged, got {}".format(logs))
    with patch("heating_load.HEATING_AUTO_APPLIES", True):
        p, _ = make_forecaster(home, "auto")
        failed = check(failed, near(day_load(p.compute_load_forecast_history(p.now_utc), 1), day_load(forecast, 1), 0.05), "auto should match yes once it applies")
        failed = check(failed, adjustment(p)[1]["applied"] is True, "auto should show it applied")
        gas = MadeUpHome(0.0, temperatures=cold_from(31))
        p, _ = make_forecaster(gas, "auto")
        p.heating_records = {}
        p.compute_load_forecast_history(p.now_utc)
        failed = check(failed, set(p.heating_factors.values()) == {1.0}, "auto should do nothing before heating is detected, got {}".format(p.heating_factors))

    # The last day is only partly covered, but its factor comes from the whole day
    whole = None
    for minutes_now in (0, 13 * 60):
        p, _ = make_forecaster(home, "yes", minutes_now=minutes_now)
        forecast = p.compute_load_forecast_history(p.now_utc)
        p_factor = p.heating_factors[2]
        whole = whole or p_factor
        plain, _ = make_forecaster(home, "no", minutes_now=minutes_now)
        plain = plain.compute_load_forecast_history(p.now_utc)
        failed = check(failed, near(p_factor, whole, 0.002) and near(day_load(forecast, 2, 30) / day_load(plain, 2, 30), p_factor, 0.005), "the last day's factor should not depend on how much of it is covered, got {} then {}".format(whole, p_factor))
    failed = check(failed, whole > 1.08, "the last day is cold so should be raised, got {}".format(whole))

    # The in-day adjustment compares today's load with the corrected forecast, so it does not count the cold again
    cold_today = MadeUpHome(0.8, temperatures=cold_from(30))
    for setting, low, high in (("yes", 0.99, 1.01), ("no", 1.03, 1.2)):
        p, _ = make_forecaster(cold_today, setting, minutes_now=13 * 60)
        forecast = p.compute_load_forecast_history(p.now_utc)
        factor = p.load_today_comparison(p.load_minutes, forecast, {}, {}, p.minutes_now, save=False)
        failed = check(failed, low <= factor <= high, "with {} the in-day factor should be {} to {}, got {}".format(setting, low, high, factor))
    return failed


def _test_correction_left_out():
    """Days that cannot or should not be corrected keep the raw forecast."""
    failed = False
    home = MadeUpHome(0.8, temperatures=cold_from(30))

    # On holiday today and tomorrow, home the day after
    forecasts = []
    for setting in ("yes", "no"):
        p, _ = make_forecaster(home, setting)
        p.holiday_days_left = 2
        forecasts.append(p.compute_load_forecast_history(p.now_utc))
    changes = [day_load(forecasts[0], day, 30) - day_load(forecasts[1], day, 30) for day in range(3)]
    failed = check(failed, near(changes[0], 0, 1e-3) and near(changes[1], 0, 1e-3) and changes[2] > 0.02, "only the day after the holiday should change, got {}".format(changes))

    # Home again after the whole history was on holiday: the forecast comes from those days, so their temperatures count
    p, _ = make_forecaster(home, "yes")
    p.compute_load_forecast_history(p.now_utc)
    normal = p.heating_extra[0]
    loads = []
    for setting in ("yes", "no"):
        p, _ = make_forecaster(home, setting)
        p.get_holiday_minutes = lambda now_utc, num_days: {minute: 1 for minute in range((num_days + 1) * 1440)}
        loads.append(day_load(p.compute_load_forecast_history(p.now_utc), 0))
    failed = check(failed, normal > 3 and near(loads[0] - loads[1], normal, 0.1), "the first day home should rise by {}, got {}".format(normal, loads[0] - loads[1]))

    # Holiday days the forecast was not averaged from do not count: here they were the only cold ones
    late = MadeUpHome(0.8, temperatures=cold_from(27))
    p, _ = make_forecaster(late, "yes")
    p.get_holiday_minutes = lambda now_utc, num_days: {minute: 1 for minute in range(3 * 1440 + 1)}
    p.compute_load_forecast_history(p.now_utc)
    want = 0.8 * (late.need[date(2026, 1, 31)] - late.need[date(2026, 1, 20)])
    failed = check(failed, near(p.heating_extra[0], want, 0.1), "only the days before the holiday should count, so today should rise by {}, got {}".format(want, p.heating_extra[0]))

    # The temperature forecast stops at the end of today
    short = MadeUpHome(0.8, temperatures=cold_from(30))
    short.results = {stamp: value for stamp, value in short.results.items() if stamp < "2026-02-01"}
    p, _ = make_forecaster(short, "yes")
    p.compute_load_forecast_history(p.now_utc)
    failed = check(failed, p.heating_factors[0] > 1.05 and p.heating_factors[1] == p.heating_factors[2] == 1.0, "days with no temperature should not change, got {}".format(p.heating_factors))

    # Temperatures for only the last few days say little about the days the forecast was averaged from
    brief = MadeUpHome(0.8, temperatures=cold_from(30))
    brief.results = {stamp: value for stamp, value in brief.results.items() if stamp >= "2026-01-27"}
    p, _ = make_forecaster(brief, "yes")
    p.compute_load_forecast_history(p.now_utc)
    failed = check(failed, set(p.heating_factors.values()) == {1.0}, "a few days of temperatures should not be enough, got {}".format(p.heating_factors))
    failed = check(failed, adjustment(p)[1]["applied"] is False, "with nothing to compare today with it should show as not applied")

    # Any failure leaves the raw forecast
    raw = make_forecaster(home, "no")[0]
    raw = raw.compute_load_forecast_history(raw.now_utc)
    p, logs = make_forecaster(home, "yes")

    def broken(*args, **kwargs):
        """A learning run that fails."""
        raise ValueError("broken")

    p.heating_learn = broken
    forecast = p.compute_load_forecast_history(p.now_utc)
    failed = check(failed, forecast == raw and len([line for line in logs if line.startswith("Warn:")]) == 1, "a failure should leave the forecast and warn once, got {}".format(logs))
    failed = check(failed, adjustment(p)[1]["applied"] is False, "a failure should show as not applied")
    return failed


def _test_status():
    """The status says what the feature is doing, or why it is not."""
    failed = False
    home = MadeUpHome(0.8)
    gas = MadeUpHome(0.0)
    few = {str(date(2025, 1, 1) + timedelta(days=day)): [0.0, day - 4.0, 30.0, None] for day in range(5)}
    many = {str(date(2025, 1, 1) + timedelta(days=day)): [0.0, day % 9 - 4.0, 30.0, None] for day in range(30)}
    for name, subject, setting, records, window, want in (
        ("no", home, "no", None, 14, "off"),
        ("yes", home, "yes", None, 14, "on"),
        ("auto with heating", home, "auto", None, 14, "heating detected"),
        ("auto without heating", gas, "auto", many, 14, "no heating detected"),
        ("auto at first", gas, "auto", few, 14, "learning"),
        ("a short window", home, "yes", None, 4, "history window too short"),
    ):
        p, _ = make_forecaster(subject, setting, window=window)
        if records is not None:
            p.heating_records = dict(records)
        p.compute_load_forecast_history(p.now_utc)
        state, attributes = adjustment(p)
        failed = check(failed, attributes["status"] == want and attributes["setting"] == setting, "{} should have status {}, got {}".format(name, want, attributes))
        failed = check(failed, want in ("on", "heating detected") or state == 100, "{} should leave the load at 100%, got {}".format(name, state))
        # The next run uses another load source, so this one's result no longer holds
        if setting != "no":
            state, attributes = adjustment(p)
            failed = check(failed, attributes["status"] == "not used with this load source" and state == 100 and not attributes["applied"], "{} then another source should not be used, got {}".format(name, attributes))

    # Predheat only takes over while its switch is on
    for enabled, want in ((True, "not used with this load source"), (False, "on")):
        p, _ = make_forecaster(home, "yes")
        p.predheat = object()
        p.get_arg = lambda name, default=None, **kwargs: enabled if name == "predheat_enable" else default
        p.compute_load_forecast_history(p.now_utc)
        status = adjustment(p)[1]["status"]
        failed = check(failed, status == want and bool(p.heating_factors) is not enabled, "with Predheat's switch {} the status should be {}, got {}".format(enabled, want, status))

    dark = MadeUpHome(0.8)
    dark.results = {}
    p, logs = make_forecaster(dark, "yes")
    p.compute_load_forecast_history(p.now_utc)
    failed = check(failed, adjustment(p)[1]["status"] == "no temperature data" and not adjustment(p)[1]["applied"], "no temperatures should be the status")
    failed = check(failed, not [line for line in logs if line.startswith("Heating load:")], "nothing should be logged every run when it is not in use, got {}".format(logs))

    # The errors compare the days whose starting share is known
    p, _ = make_forecaster(home, "yes")
    p.heating_records = {"2025-01-0{}".format(day): [4.0, 5.0, 30.0, share] for day, share in ((1, None), (2, 0.8), (3, 0.4))}
    p.heating_running = True
    attributes = adjustment(p)[1]
    failed = check(failed, near(attributes["error_without"], 4, 0.01) and near(attributes["error_with"], 1, 0.01) and attributes["days_learnt"] == 3, "errors should be 4 and 1, got {}".format(attributes))
    p.heating_records = {}
    p.heating_running = True
    attributes = adjustment(p)[1]
    failed = check(failed, attributes["error_without"] is None and attributes["error_with"] is None, "errors should be empty with no records, got {}".format(attributes))
    return failed


def _test_no_temperatures():
    """With no temperatures yes warns, after giving them time to arrive and then once a day, and auto says what it needs."""
    failed = False
    dark = MadeUpHome(0.8)
    results, dark.results = dark.results, {}

    def run(p, minutes):
        """One forecast and publish, some minutes after midnight. Returns the status."""
        p.now_utc = p.midnight_utc + timedelta(minutes=minutes)
        p.heating_running = True
        p.heating_need = heating_need_by_day(dark.results, UTC)
        return adjustment(p)[1]["status"]

    for setting, enable, status, reason in (
        ("yes", None, "no temperature data", "temperature_latitude"),
        ("yes", True, "no temperature data", "temperature_latitude"),
        ("yes", False, "no temperature data, needs temperature_enable: true", "temperature_enable is false"),
        ("auto", None, "no temperature data, needs temperature_enable: true", None),
        ("auto", True, "no temperature data", None),
    ):
        p, logs = make_forecaster(dark, setting)
        p.get_arg = lambda name, default=None, **kwargs: enable if name == "temperature_enable" and enable is not None else default
        counts = []
        for minutes in (0, 5, 15, 20, 1435, 1460):
            got = run(p, minutes)
            failed = check(failed, got == status, "{} with temperature_enable {} should have status {}, got {}".format(setting, enable, status, got))
            counts.append(len([line for line in logs if line.startswith("Warn:")]))
        want = [0, 0, 1, 1, 1, 2] if reason else [0] * 6
        failed = check(failed, counts == want, "{} with temperature_enable {} should have warned {} times, got {}: {}".format(setting, enable, want, counts, logs))
        failed = check(failed, not reason or all(reason in line for line in logs if line.startswith("Warn:")), "the warning should mention {}, got {}".format(reason, logs))

    # Once they arrive it is over, and a later gap is given time again
    p, logs = make_forecaster(dark, "yes")
    run(p, 0)
    dark.results = results
    failed = check(failed, run(p, 10) == "on", "the temperatures should be used once they arrive")
    dark.results = {}
    run(p, 20)
    failed = check(failed, not [line for line in logs if line.startswith("Warn:")], "a short gap should not warn, got {}".format(logs))
    return failed


def _test_setting(my_predbat):
    """The setting is a select, and a bare yes or no in apps.yaml becomes a boolean value of it."""
    failed = False
    item = my_predbat.config_index.get("heat_pump", {})
    failed = check(failed, item.get("options") == ["auto", "yes", "no"] and item.get("default") == "auto" and item.get("type") == "select", "heat_pump should be a select defaulting to auto, got {}".format(item))
    saved = item.get("value")
    try:
        for value, want in ((True, "yes"), (False, "no"), ("yes", "yes"), ("auto", "auto")):
            item["value"] = value
            my_predbat.fetch_config_options()
            failed = check(failed, my_predbat.heat_pump == want, "heat_pump: {} in apps.yaml should mean {}, got {}".format(value, want, my_predbat.heat_pump))
    finally:
        item["value"] = saved
        my_predbat.fetch_config_options()
    failed = check(failed, my_predbat.heat_pump == "auto", "heat_pump should default to auto, got {}".format(my_predbat.heat_pump))
    return failed


def test_heating_load(my_predbat):
    """Run the heating load tests."""
    print("**** Running heating_load tests ****")
    failed = False
    failed |= _test_need()
    failed |= _test_share()
    failed |= _test_decisions()
    failed |= _test_day_weight()
    failed |= _test_records()
    failed |= _test_learning()
    failed |= _test_storage()
    failed |= _test_correction()
    failed |= _test_correction_left_out()
    failed |= _test_status()
    failed |= _test_no_temperatures()
    failed |= _test_setting(my_predbat)
    return failed
