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
Tests for the temperature-aware load forecast (heating_load.py), heating and cooling, all on made-up homes.
"""

import copy
import json
import math
from datetime import date, datetime, timedelta, timezone
from types import SimpleNamespace
from unittest.mock import patch

import pytz

from const import PREDICT_STEP, TIME_FORMAT
from heating_load import (
    HEATING_RECORDS_MAX,
    clean_cooling_records,
    clean_in_force,
    clean_records,
    cooling_need_by_day,
    day_extra,
    heating_need_by_day,
    limited_factor,
    normalise_setting,
    share_fit,
    share_learnt,
    share_prior,
    share_prior_other,
    temperature_by_day,
    temperature_feed_wanted,
    update_detected,
)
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


def heating_needs(results, local_tz):
    """An average home's heating need on each local day, from the temperature sensor's results."""
    return heating_need_by_day(temperature_by_day(results, local_tz))


def cooling_needs(results, local_tz):
    """An average air-conditioned home's cooling need on each local day, from the temperature sensor's results."""
    return cooling_need_by_day(temperature_by_day(results, local_tz))


def learn_share(records, base_today, setting):
    """The heating (share, probability) of a home with no cooling, from (miss, heating need change) per past day, as heating_learn() learns it."""
    fit = share_fit([(miss, change, 0.0) for miss, change in records], base_today)
    return share_learnt(fit, share_prior(setting)[1], share_prior_other("no"))[0]


def day_factor(share, need, need_history, raw_total):
    """The factor one kind alone gives a day's forecast, as heating_day_factors() works it out."""
    return limited_factor(day_extra(share, need, need_history), raw_total)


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
        need = heating_needs(hourly(start, [temperature] * 48), UTC)
        failed = check(failed, near(need.get(second), want), "two days at {}C should need {} kWh, got {}".format(temperature, want, need.get(second)))
        failed = check(failed, first not in need, "the first day has no day before it, so no need, got {}".format(need.get(first)))

    # Buildings hold heat: 0.7 * 0 + 0.3 * 10 = 3C, a COP of 2.99
    need = heating_needs(hourly(start, [10] * 24 + [0] * 24), UTC)
    failed = check(failed, near(need.get(second), 0.22 * 24 * 11 / 2.99), "a day at 0C after one at 10C should be treated as 3C, got {}".format(need.get(second)))

    # 19 values are too few for a day's mean, 20 are enough; a gap also leaves the next day without a day before it
    for count, present in ((19, False), (20, True)):
        need = heating_needs(hourly(start, [5] * (24 + count)), UTC)
        failed = check(failed, (second in need) == present, "a day with {} hourly values should {}have a need".format(count, "" if present else "not "))
    results = hourly(start, [5] * 96)
    for hour in range(24, 32):
        del results[(start + timedelta(hours=hour)).strftime(TIME_FORMAT)]
    failed = check(failed, sorted(heating_needs(results, UTC)) == [date(2026, 1, 8)], "a day short of values should leave itself and the next day without a need, got {}".format(sorted(heating_needs(results, UTC))))

    # 23:00 UTC in June is midnight in London, so these two days start and end an hour before UTC's
    london = pytz.timezone("Europe/London")
    need = heating_needs(hourly(datetime(2026, 6, 1, 23, 30, tzinfo=UTC), [5] * 48), london)
    failed = check(failed, list(need) == [date(2026, 6, 3)] and near(need[date(2026, 6, 3)], 15.09), "hours should be grouped into London days, got {}".format(need))

    # Readings that are not numbers, or stamps that are not times, are left out rather than stopping the run
    results = hourly(start, [5] * 48)
    results.update({"junk": 5, (start + timedelta(hours=47)).strftime(TIME_FORMAT): "unavailable", (start + timedelta(hours=46)).strftime(TIME_FORMAT): None})
    failed = check(failed, near(heating_needs(results, UTC).get(second), 15.09), "bad readings should be left out, got {}".format(heating_needs(results, UTC)))
    for empty in ({}, None, []):
        failed = check(failed, heating_needs(empty, UTC) == {}, "no temperatures should give no need")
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
    """A home using 0.02 kWh a minute plus share times the heating need of an average home, and cooling times its cooling need, spread evenly over each day."""

    def __init__(self, share, first=date(2026, 1, 1), days=70, temperatures=None, cooling=0.0):
        """Daily temperatures, by default swinging between 2C and 12C over 9 days so they do not line up with the weekday."""
        self.first = first
        self.temperatures = temperatures or [7 + 5 * math.sin(2 * math.pi * day / 9) for day in range(days)]
        start = datetime(first.year, first.month, first.day, tzinfo=UTC)
        self.results = hourly(start, [value for value in self.temperatures for _ in range(24)])
        self.need = heating_needs(self.results, UTC)
        self.cooling_need = cooling_needs(self.results, UTC)
        self.daily = [28.8 + share * self.need.get(first + timedelta(days=day), 0.0) + cooling * self.cooling_need.get(first + timedelta(days=day), 0.0) for day in range(days)]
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


def make_predbat(home, storage=None, setting="auto", cooling="auto"):
    """A fresh Predbat reading home's temperatures and using storage, with its heat pump and air conditioning settings."""
    p = PredBat()
    p.states = {}
    p.reset()
    p.ha_interface = TestHAInterface()
    p.log = lambda *args, **kwargs: None
    p.heat_pump = setting
    p.air_conditioning = cooling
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
    # A value far too large would overflow when learning, and so stop every correction
    for junk in ([1e200, 2.0, 20.0, None], [1.0, 1e200, 20.0, None], [1.0, 2.0, 1e200, None], [1.0, 2.0, -1.0, None], [1.0, 2.0, 20.0, 2.5], [float("nan"), 2.0, 20.0, None], [True, 2.0, 20.0, None], [1.0, 2.0, 20.0, True], [10**400, 2.0, 20.0, None]):
        failed = check(failed, clean_records({"2026-01-20": junk}) == {}, "a record of {} should not be read".format(junk))
    for kept in (good, [-10000.0, -1000.0, 10000.0, 2.0], [1, 2, 0, 0]):
        failed = check(failed, clean_records({"2026-01-20": kept}) == {"2026-01-20": [None if value is None else float(value) for value in kept]}, "a record of {} should be read".format(kept))
    gas = MadeUpHome(0.0)
    p = make_predbat(gas, MemoryStorage(data={"records": {"2026-01-20": [1e200, 2.0, 20.0, None]}}))
    gas.update(p, 30)
    failed = check(failed, "2026-01-20" not in p.heating_records and len(p.heating_records) == 5 and p.heating_learn_key is not None, "a stored record too large to learn from should be dropped, got {}".format(sorted(p.heating_records)))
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
        p.heating_need = heating_needs(dark.results, UTC)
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


SUMMER = date(2026, 6, 1)


def learn_share_before(records, base_today, setting):
    """The heating share as Predbat v10.1.0 learnt it, before cooling: kept here to compare against, not used by Predbat."""
    shares = [step / 20 for step in range(41)]
    none = [math.exp(-0.5 * (share / 0.15) ** 2) for share in shares]
    present = [math.exp(-0.5 * ((share - 0.8) / 0.3) ** 2) if step >= 2 else 0.0 for step, share in enumerate(shares)]
    weight = {"auto": 0.4, "yes": 0.95}[setting]
    prior = [(1 - weight) * a / sum(none) + weight * b / sum(present) for a, b in zip(none, present)]
    floor = max((0.03 * base_today) ** 2, 1e-6)
    scores = []
    for share, likely in zip(shares, prior):
        spread = floor
        if records:
            spread += sum((miss - share * change) ** 2 for miss, change in records) / len(records)
        scores.append(math.log(likely) - len(records) * math.log(spread))
    best = max(scores)
    weights = [math.exp(score - best) for score in scores]
    total = sum(weights)
    return sum(share * weight for share, weight in zip(shares, weights)) / total, sum(weights[8:]) / total


def summer(days=70):
    """Daily temperatures swinging between 16C and 28C over 9 days, so some days need cooling and some do not."""
    return [22 + 6 * math.sin(2 * math.pi * day / 9) for day in range(days)]


def hot_from(day, days=40):
    """Daily temperatures of 19C, then 27C from a day on."""
    return [19.0] * day + [27.0] * (days - day)


def make_cooler(home, setting, heat_pump="auto", day=30, minutes_now=0):
    """A Predbat at a time on a day, which has already learnt a cooling share of 0.8 from the year before. Also returns its log."""
    p, logs = make_forecaster(home, heat_pump, day=day, minutes_now=minutes_now)
    p.air_conditioning = setting
    days = [(str(date(2025, 7, 1) + timedelta(days=count)), count % 9 - 4) for count in range(40)]
    p.heating_records = {day: [0.8 * change, 0.0, 30.0, None] for day, change in days}
    p.cooling_records = {day: [change, None, False, False] for day, change in days}
    return p, logs


def cooling_adjustment(p):
    """Publish the adjustments and return the cooling one's state and attributes."""
    p.publish_heating_adjustment()
    item = p.dashboard_values["predbat.load_cooling_adjustment"]
    return item["state"], item["attributes"]


def _test_cooling_need():
    """Cooling need of an average air-conditioned home per local day, which is never needed on a day that needs heating."""
    failed = False
    start = datetime(2026, 7, 6, tzinfo=UTC)
    second = date(2026, 7, 7)
    # An EER of 6 less 0.1 a degree, held between 2.5 and 4.5: 4 at 20C, 3.3 at 27C, 2.5 from 35C
    for temperature, want in ((10, 0.0), (18, 0.0), (20, 2.64), (27, 14.4), (35, 35.9), (40, 46.46)):
        need = cooling_needs(hourly(start, [temperature] * 48), UTC)
        failed = check(failed, near(need.get(second), want), "two days at {}C should need {} kWh of cooling, got {}".format(temperature, want, need.get(second)))
        heating = heating_needs(hourly(start, [temperature] * 48), UTC)
        failed = check(failed, sorted(heating) == sorted(need) and not (heating[second] and need[second]), "a day at {}C should not need both heating and cooling, got {} and {}".format(temperature, heating, need))

    # Buildings hold heat: 0.7 * 30 + 0.3 * 20 = 27C
    need = cooling_needs(hourly(start, [20] * 24 + [30] * 24), UTC)
    failed = check(failed, near(need.get(second), 14.4), "a day at 30C after one at 20C should be treated as 27C, got {}".format(need.get(second)))
    for empty in ({}, None, []):
        failed = check(failed, cooling_needs(empty, UTC) == {}, "no temperatures should give no cooling need")
    return failed


def _test_cooling_share():
    """The two shares are learnt together, and a home with no cooling learns its heating share as it always did."""
    failed = False
    auto, yes = share_prior("auto")[1], share_prior("yes")[1]

    # Days that change only one need, as in winter and summer, and days in between that change both
    apart = [(0.8 * heat + 0.6 * cool, heat, cool) for heat, cool in [(5, 0), (-5, 0), (0, 4), (0, -4)] * 6]
    mixed = [(0.8 * heat + 0.6 * cool, heat, cool) for heat, cool in [(5, -2), (-5, 3), (2, 4), (-3, -4), (4, 1), (-1, -3)] * 4]
    for name, records in (("apart", apart), ("mixed", mixed)):
        heating, cooling = share_learnt(share_fit(records, 20), auto, auto)
        failed = check(failed, near(heating[0], 0.8, 0.02) and heating[1] > 0.99 and near(cooling[0], 0.6, 0.02) and cooling[1] > 0.99, "days {} should give shares of 0.8 and 0.6, got {} and {}".format(name, heating, cooling))

    # Heated by gas, cooled by air conditioning: the warm days must not count for or against heating
    records = [(0.7 * cool, heat, cool) for heat, cool in [(-3, 5), (-2, -4), (3, 0), (-3, 0), (0, 4), (1, -5)] * 4]
    heating, cooling = share_learnt(share_fit(records, 20), auto, auto)
    failed = check(failed, heating[0] < 0.1 and heating[1] < 0.01 and near(cooling[0], 0.7, 0.02) and cooling[1] > 0.99, "a home with only cooling should learn only cooling, got {} and {}".format(heating, cooling))
    alone = learn_share([(miss, heat) for miss, heat, _ in records], 20, "auto")
    failed = check(failed, alone[0] > heating[0] + 0.02 or alone[1] > heating[1], "learnt alone, heating is confused by the cooling: {} against {}".format(alone, heating))

    # With no change in the cooling need the heating share is as v10.1.0 learnt it, whatever cooling's setting
    winter = [(0.8 * change + noise, change) for change, noise in zip([5, -5, 3, -2] * 5, [0.4, -0.3, 0.2, -0.5, 0.1] * 4)]
    fit = share_fit([(miss, change, 0.0) for miss, change in winter], 20)
    for setting, prior in (("auto", auto), ("yes", yes)):
        want = learn_share_before(winter, 20, setting)
        got = learn_share(winter, 20, setting)
        failed = check(failed, near(got[0], want[0], 1e-9) and near(got[1], want[1], 1e-9), "heating on {} should be learnt as before, {}, got {}".format(setting, want, got))
        for other in (auto, yes, share_prior_other("no")):
            heating, cooling = share_learnt(fit, prior, other)
            failed = check(failed, near(heating[0], want[0], 1e-9) and near(heating[1], want[1], 1e-9), "heating on {} with no cooling change should be {}, got {}".format(setting, want, heating))
        # The other way round, the cooling share of a home that is never warm stays where it started
        _, cooling = share_learnt(fit, auto, prior)
        start = learn_share_before([], 20, setting)
        failed = check(failed, near(cooling[0], start[0], 1e-9) and near(cooling[1], start[1], 1e-9), "cooling on {} with no warm days should stay at {}, got {}".format(setting, start, cooling))

    # Days whose two needs change in opposite ways say most about the difference of the shares, so a cooling that is
    # not applied must have no say in heating: only yes, or auto once it applies and has detected it, counts
    opposed = [(0.3 * heat, heat, -heat) for heat in [5, -5, 3, -3] * 6]
    fit = share_fit(opposed, 20)
    want = learn_share_before([(miss, heat) for miss, heat, _ in opposed], 20, "yes")
    for setting, detected in (("no", False), ("auto", False), ("auto", True)):
        heating, _ = share_learnt(fit, yes, share_prior_other(setting, detected))
        failed = check(failed, near(heating[0], want[0], 1e-9) and near(heating[1], want[1], 1e-9), "heating with cooling on {} should be learnt as before, {}, got {}".format(setting, want, heating))
    heating, _ = share_learnt(fit, yes, share_prior_other("yes"))
    failed = check(failed, heating[0] > want[0] + 0.1, "heating with cooling on yes should be learnt with it, got {} against {}".format(heating, want))
    with patch("heating_load.HEATING_AUTO_APPLIES", True):
        failed = check(failed, share_prior_other("auto", True) == auto and share_prior_other("auto", False) == share_prior_other("no"), "auto should count once it applies and has detected it")

    # A kind that is not applied is ruled out
    _, cooling = share_learnt(share_fit(apart, 20), auto, share_prior_other("no"))
    failed = check(failed, cooling == (0.0, 0.0), "a kind ruled out should have no share, got {}".format(cooling))

    # 120 exact records of a home with a tiny load push the weights to extremes that would underflow
    heating, cooling = share_learnt(share_fit(apart * 5, 0), auto, auto)
    failed = check(failed, near(heating[0], 0.8) and near(cooling[0], 0.6), "120 exact records should not underflow, got {} and {}".format(heating, cooling))

    for enable, heat_pump, cooling, want in ((None, "no", "yes", True), (None, "auto", True, True), (None, "auto", "auto", False), (None, "yes", "no", True), (False, "no", "yes", False), (True, "no", "no", True)):
        got = temperature_feed_wanted(enable, heat_pump, cooling)
        failed = check(failed, got is want, "temperature_enable {} with heat_pump {} and air_conditioning {} should {}fetch".format(enable, heat_pump, cooling, "" if want else "not "))
    return failed


def _test_cooling_learning():
    """An air-conditioned home is detected after some weeks of summer, one without is not, and winter says nothing about either."""
    failed = False
    for cooling, detected in ((0.8, True), (0.0, False)):
        home = MadeUpHome(0.0, first=SUMMER, temperatures=summer(), cooling=cooling)
        p = make_predbat(home)
        for day in range(16, 56):
            home.update(p, day)
        failed = check(failed, near(p.cooling_share, cooling, 0.1) and p.cooling_detected is detected, "a home with a cooling share of {} should be learnt in 40 days, got {} detected {}".format(cooling, p.cooling_share, p.cooling_detected))
        failed = check(failed, not p.heating_detected and sorted(p.cooling_records) == sorted(p.heating_records), "a summer should not look like heating, and each day should have both records, got {}".format(p.heating_probability))
        then = [p.cooling_records[day][1] for day in sorted(p.cooling_records)]
        failed = check(failed, then[0] is None and near(then[-1], cooling if detected else 0, 0.1), "auto should note its cooling share once it is detected, got {}".format(then))
        for day, (change, _, _, _) in p.cooling_records.items():
            failed = check(failed, near(p.heating_records[day][0], cooling * change, 0.15) and p.heating_records[day][1] == 0, "the records for {} should have a miss of {} times the cooling need change, got {}".format(day, cooling, p.heating_records[day]))

    # A heat pump home that also cools: spring days, some of which need heating and some cooling
    spring = [15 + 11 * math.sin(2 * math.pi * day / 11) for day in range(100)]
    home = MadeUpHome(0.8, first=date(2026, 4, 1), days=100, temperatures=spring, cooling=0.6)
    p = make_predbat(home, setting="yes", cooling="yes")
    for day in range(16, 90):
        home.update(p, day)
    failed = check(failed, near(p.heating_share, 0.8, 0.1) and near(p.cooling_share, 0.6, 0.1) and p.heating_detected and p.cooling_detected, "a home with both should have both learnt, got {} and {}".format(p.heating_share, p.cooling_share))

    # With cooling only reporting, the heating of that home is learnt exactly as it would be by a Predbat that knew no cooling
    p, alone = make_predbat(home, setting="yes"), make_predbat(home, setting="yes", cooling="no")
    for day in range(16, 90):
        home.update(p, day)
        home.update(alone, day)
    before = learn_share_before([(record[0], record[1]) for record in p.heating_records.values()], 30.0, "yes")
    failed = check(failed, p.heating_share == alone.heating_share and near(p.heating_share, before[0], 1e-9), "cooling on auto should leave heating as before, {}, got {} and {}".format(before[0], p.heating_share, alone.heating_share))

    # A home upgraded in summer has older days with no cooling record, whose misses may be the cooling itself. Cooling
    # is learnt from the days that have one
    p = make_predbat(home, cooling="auto")
    home.visit(p, 60)
    old = {str(date(2026, 1, 1) + timedelta(days=count)): [5.0 if count % 2 else -5.0, 0.0, 30.0, None] for count in range(100)}
    new = {str(date(2026, 5, 1) + timedelta(days=count)): [0.8 * (count % 5 - 2), 0.0, 30.0, None] for count in range(20)}
    p.heating_records = dict(old, **new)
    p.cooling_records = {str(date(2026, 5, 1) + timedelta(days=count)): [count % 5 - 2.0, None, False, False] for count in range(20)}
    p.heating_learn(date(2026, 6, 1), 30.0)
    failed = check(failed, p.cooling_detected and near(p.cooling_share, 0.8, 0.1), "older days with no cooling record should not count against cooling, got {} detected {}".format(p.cooling_share, p.cooling_detected))
    p = make_predbat(home, setting="yes")
    for day in range(16, 90):
        home.update(p, day)

    # Air conditioning going between auto and no is not a reason to learn again the same day, as v10.1.0 would not: the
    # forecast load it is given later in the day would move the heating share
    home.update(p, 89, 5, raw_today=30.0)
    share = p.heating_share
    p.air_conditioning = "no"
    home.update(p, 89, 10, raw_today=100.0)
    failed = check(failed, p.heating_share == share, "air conditioning going from auto to no should not learn heating again, {} to {}".format(share, p.heating_share))
    p.air_conditioning = "yes"
    home.update(p, 89, 15, raw_today=100.0)
    failed = check(failed, p.heating_share != share, "air conditioning going to yes should learn again")

    # In winter a home's cooling stays at its starting point, and yes does not count as detection
    home = MadeUpHome(0.8)
    for setting, share in (("auto", 0.385), ("yes", 0.771)):
        p = make_predbat(home, cooling=setting)
        for day in range(16, 56):
            home.update(p, day)
        failed = check(failed, near(p.cooling_share, share, 0.005) and not p.cooling_detected and p.heating_detected, "a winter should leave cooling on {} at {}, got {} detected {}".format(setting, share, p.cooling_share, p.cooling_detected))
    return failed


def _test_cooling_correction():
    """The forecast of each day rises with its heat when air conditioning is on, alone or with a heat pump."""
    failed = False
    home = MadeUpHome(0.0, first=SUMMER, temperatures=hot_from(31), cooling=0.8)
    extra = 0.8 * (home.cooling_need[date(2026, 7, 2)] - home.cooling_need[date(2026, 7, 1)])
    raw = make_cooler(home, "no")[0].compute_load_forecast_history(datetime(2026, 7, 1, tzinfo=UTC))

    for heat_pump in ("auto", "no", "yes"):
        p, logs = make_cooler(home, "yes", heat_pump)
        forecast = p.compute_load_forecast_history(p.now_utc)
        failed = check(failed, near(day_load(forecast, 0), day_load(raw, 0), 0.05), "today is as warm as its history, so should not change: {} to {}".format(day_load(raw, 0), day_load(forecast, 0)))
        failed = check(failed, extra > 5 and near(day_load(forecast, 1) - day_load(raw, 1), extra, 0.05), "tomorrow should rise by {} with the heat pump on {}, got {}".format(extra, heat_pump, day_load(forecast, 1) - day_load(raw, 1)))
        state, attributes = cooling_adjustment(p)
        failed = check(
            failed,
            near(state, 100, 0.2) and attributes["applied"] is True and near(attributes["extra_tomorrow"], extra, 0.05) and attributes["status"] == "on" and attributes["setting"] == "yes" and attributes["days_learnt"] == 45,
            "the cooling sensor should show the extra load, got {} {}".format(state, attributes),
        )
        heating = p.dashboard_values["predbat.load_heating_adjustment"]
        failed = check(failed, heating["state"] == 100 and heating["attributes"]["extra_tomorrow"] == 0, "the heating sensor should show no change in summer, got {}".format(heating))
        failed = check(failed, len([line for line in logs if line.startswith("Cooling load:")]) == 1 and "air-conditioned home" in "".join(logs), "one cooling line should be logged, got {}".format(logs))
        # The day notes which corrections its forecast really had, for the errors published later
        failed = check(failed, p.cooling_in_force[2:] == [heat_pump == "yes", True], "the day should note what was applied with the heat pump on {}, got {}".format(heat_pump, p.cooling_in_force))

    # Auto only reports, as for heating, and no leaves the forecast alone without reporting a change
    p, _ = make_cooler(home, "auto")
    failed = check(failed, p.compute_load_forecast_history(p.now_utc) == raw, "auto should leave the forecast alone")
    _, attributes = cooling_adjustment(p)
    failed = check(failed, attributes["applied"] is False and near(attributes["extra_tomorrow"], extra, 0.05) and attributes["status"] == "cooling detected", "auto should show what it would do, got {}".format(attributes))
    with patch("heating_load.HEATING_AUTO_APPLIES", True):
        p, _ = make_cooler(home, "auto")
        failed = check(failed, near(day_load(p.compute_load_forecast_history(p.now_utc), 1) - day_load(raw, 1), extra, 0.05), "auto should match yes once it applies")
    p, _ = make_cooler(home, "no")
    p.compute_load_forecast_history(p.now_utc)
    state, attributes = cooling_adjustment(p)
    failed = check(failed, state == 100 and attributes["status"] == "off" and attributes["applied"] is False and attributes["extra_tomorrow"] == 0, "no should change nothing, got {} {}".format(state, attributes))

    # The first mild day after a hot spell is lowered
    cooler = MadeUpHome(0.0, first=SUMMER, temperatures=[27.0] * 31 + [19.0] * 9, cooling=0.8)
    p, _ = make_cooler(cooler, "yes")
    forecast = p.compute_load_forecast_history(p.now_utc)
    plain = make_cooler(cooler, "no")[0].compute_load_forecast_history(p.now_utc)
    less = 0.8 * (cooler.cooling_need[date(2026, 7, 2)] - cooler.cooling_need[date(2026, 7, 1)])
    failed = check(failed, less < -5 and near(day_load(forecast, 1) - day_load(plain, 1), less, 0.05), "a mild day after a hot spell should fall by {}, got {}".format(-less, day_load(forecast, 1) - day_load(plain, 1)))

    # A forecast averaged from cold days, for a hot day: the heating comes off and the cooling goes on, each on its own sensor
    both = MadeUpHome(0.8, first=date(2026, 5, 1), temperatures=[9.0] * 31 + [27.0] * 9, cooling=0.8)
    p, _ = make_cooler(both, "yes", "yes")
    days = [(str(date(2025, 7, 1) + timedelta(days=count)), count % 9 - 4, (count * 4) % 9 - 4) for count in range(40)]
    p.heating_records = {day: [0.8 * heat + 0.8 * cool, heat, 30.0, None] for day, heat, cool in days}
    p.cooling_records = {day: [cool, None, False, False] for day, _, cool in days}
    forecast = p.compute_load_forecast_history(p.now_utc)
    p.air_conditioning = p.heat_pump = "no"
    plain = p.compute_load_forecast_history(p.now_utc)
    p.air_conditioning = p.heat_pump = "yes"
    p.compute_load_forecast_history(p.now_utc)
    off = 0.8 * (both.need[date(2026, 6, 1)] - both.need[date(2026, 5, 31)])
    on = 0.8 * (both.cooling_need[date(2026, 6, 1)] - both.cooling_need[date(2026, 5, 31)])
    _, attributes = cooling_adjustment(p)
    heating = p.dashboard_values["predbat.load_heating_adjustment"]["attributes"]
    failed = check(failed, off < -3 and on > 3 and near(heating["extra_tomorrow"], off, 0.2) and near(attributes["extra_tomorrow"], on, 0.2), "heating should fall by {} and cooling rise by {}, got {} and {}".format(-off, on, heating, attributes))
    failed = check(failed, near(day_load(forecast, 1) - day_load(plain, 1), off + on, 0.3), "the forecast should move by both, {}, got {}".format(off + on, day_load(forecast, 1) - day_load(plain, 1)))

    # Corrections that undo each other are added before the limit, not each limited first: 28.8 kWh a day less 20 of
    # heating and plus 18 of cooling is 26.8, where limiting the heating to half the day first would give 32.4
    p, _ = make_cooler(both, "yes", "yes")
    p.heating_learn = lambda today, raw_today: None
    p.heating_share, p.cooling_share = 20.0 / -(off / 0.8), 18.0 / (on / 0.8)
    forecast = p.compute_load_forecast_history(p.now_utc)
    _, attributes = cooling_adjustment(p)
    heating = p.dashboard_values["predbat.load_heating_adjustment"]["attributes"]
    failed = check(failed, near(day_load(forecast, 1) - day_load(plain, 1), -2.0, 0.3), "20 off and 18 on should move the forecast by -2, got {}".format(day_load(forecast, 1) - day_load(plain, 1)))
    failed = check(failed, near(heating["extra_tomorrow"], -20, 0.3) and near(attributes["extra_tomorrow"], 18, 0.3), "each sensor should show its part, got {} and {}".format(heating["extra_tomorrow"], attributes["extra_tomorrow"]))
    # Corrections that cancel leave the forecast alone, and each sensor still shows its part
    p.heating_share, p.cooling_share = 5.0 / -(off / 0.8), 5.0 / (on / 0.8)
    forecast = p.compute_load_forecast_history(p.now_utc)
    _, attributes = cooling_adjustment(p)
    heating = p.dashboard_values["predbat.load_heating_adjustment"]["attributes"]
    failed = check(
        failed,
        near(day_load(forecast, 1), day_load(plain, 1), 0.01) and near(heating["extra_tomorrow"], -5, 0.01) and near(attributes["extra_tomorrow"], 5, 0.01),
        "5 off and 5 on should leave the forecast and show both parts, got {} and {}".format(heating["extra_tomorrow"], attributes["extra_tomorrow"]),
    )
    # Past the limit the parts are scaled to add up to what was applied: 40 on and 4 off a day of 28.8 is held to twice the day
    p.heating_share, p.cooling_share = 4.0 / -(off / 0.8), 40.0 / (on / 0.8)
    forecast = p.compute_load_forecast_history(p.now_utc)
    _, attributes = cooling_adjustment(p)
    heating = p.dashboard_values["predbat.load_heating_adjustment"]["attributes"]
    moved = day_load(forecast, 1) - day_load(plain, 1)
    failed = check(
        failed,
        near(moved, day_load(plain, 1), 0.3) and near(heating["extra_tomorrow"] + attributes["extra_tomorrow"], moved, 0.05),
        "the parts should add up to the limited change {}, got {} and {}".format(moved, heating["extra_tomorrow"], attributes["extra_tomorrow"]),
    )

    # Each sensor's state is its own part of today's change, not the factor the two give together: 5 off and 5 on a day
    # of 28.8 leave the forecast alone, and read as 82.64% and 117.36%
    today = p.now_utc.astimezone(p.local_tz).date()
    p.heating_need, p.cooling_need = {today: 0.0, today - timedelta(days=1): 5.0}, {today: 5.0, today - timedelta(days=1): 0.0}
    p.heating_share = p.cooling_share = 1.0
    combined = p.heating_day_factors(p.now_utc, {0: 28.8}, {1: 1.0})
    p.heating_running = True
    state, attributes = cooling_adjustment(p)
    heating = p.dashboard_values["predbat.load_heating_adjustment"]
    failed = check(
        failed,
        combined == {0: 1.0} and heating["state"] == 82.64 and state == 117.36 and heating["attributes"]["applied"] is True and attributes["applied"] is True,
        "5 off and 5 on today should leave the forecast and show 82.64 and 117.36, got {} {} and {} {}".format(combined, heating["state"], state, attributes["applied"]),
    )

    # The errors are of the forecast with everything in force that day, so two corrections that are right together read as right
    p, _ = make_cooler(both, "yes", "yes")
    p.heating_records = {"2025-07-0{}".format(day): [1.0, -5.0, 30.0, 0.8] for day in (1, 2)}
    p.cooling_records = {"2025-07-0{}".format(day): [10.0, 0.5, True, True] for day in (1, 2)}
    p.heating_running = True
    _, attributes = cooling_adjustment(p)
    heating = p.dashboard_values["predbat.load_heating_adjustment"]["attributes"]
    failed = check(failed, heating["error_without"] == attributes["error_without"] == 1 and heating["error_with"] == attributes["error_with"] == 0, "both sensors should show the error of the two together, got {} and {}".format(heating, attributes))

    # As the forecast was, the two together are held within the limits on a day: a day of 10 that missed by 5 and was
    # given 18 of cooling was forecast at 20, which is out by 5
    p.heating_records = {"2025-07-01": [5.0, 0.0, 10.0, 0.5]}
    p.cooling_records = {"2025-07-01": [18.0, 1.0, True, True]}
    p.heating_running = True
    _, attributes = cooling_adjustment(p)
    heating = p.dashboard_values["predbat.load_heating_adjustment"]["attributes"]
    failed = check(failed, heating["error_with"] == attributes["error_with"] == 5, "the errors should allow for the limit, got {} and {}".format(heating["error_with"], attributes["error_with"]))
    p.heating_records = {"2025-07-0{}".format(day): [1.0, -5.0, 30.0, 0.8] for day in (1, 2)}

    # A kind that only reported has no say in the other's errors: heating alone explains -4 of a miss of 1, as v10.1.0
    # would publish. The cooling sensor shows what cooling would have done, on top of the heating if that was applied
    for heating_applied, cooling_error in ((False, 4), (True, 0)):
        p.cooling_records = {"2025-07-0{}".format(day): [10.0, 0.5, heating_applied, False] for day in (1, 2)}
        p.heating_running = True
        _, attributes = cooling_adjustment(p)
        heating = p.dashboard_values["predbat.load_heating_adjustment"]["attributes"]
        failed = check(failed, heating["error_with"] == 5 and attributes["error_with"] == cooling_error, "a cooling that was not applied should not count in the heating error, got {} and {}".format(heating["error_with"], attributes["error_with"]))

    # The in-day adjustment compares today's load with the corrected forecast, so it does not count the heat again
    hot_today = MadeUpHome(0.0, first=SUMMER, temperatures=hot_from(30), cooling=0.8)
    for setting, low, high in (("yes", 0.99, 1.01), ("no", 1.03, 1.3)):
        p, _ = make_cooler(hot_today, setting, minutes_now=13 * 60)
        forecast = p.compute_load_forecast_history(p.now_utc)
        factor = p.load_today_comparison(p.load_minutes, forecast, {}, {}, p.minutes_now, save=False)
        failed = check(failed, low <= factor <= high, "with air conditioning on {} the in-day factor should be {} to {}, got {}".format(setting, low, high, factor))

    # Air conditioning that runs only from noon to ten at night, where the whole day is scaled: by one in the afternoon
    # the morning has come in under the forecast, and the in-day adjustment takes a little of the correction back. What
    # is forecast for the rest of the day is still nearer than with no correction
    late = MadeUpHome(0.0, first=SUMMER, temperatures=hot_from(30))
    for day in range(40):
        cooling = 0.8 * late.cooling_need.get(SUMMER + timedelta(days=day), 0.0)
        for minute in range(12 * 60, 22 * 60):
            late.per_minute[day * 1440 + minute] += cooling / 600
    actual = sum(late.per_minute[30 * 1440 + 13 * 60 : 31 * 1440])
    rest = {}
    for setting in ("yes", "no"):
        p, _ = make_cooler(late, setting, minutes_now=13 * 60)
        forecast = p.compute_load_forecast_history(p.now_utc)
        rest[setting] = (day_load(forecast, 0) - day_load(forecast, 0, 13 * 60)) * p.load_today_comparison(p.load_minutes, forecast, {}, {}, p.minutes_now, save=False)
    failed = check(failed, rest["no"] < rest["yes"] < actual and actual - rest["yes"] < 0.7 * (actual - rest["no"]), "afternoon cooling of {} to come should be forecast nearer with the correction, got {}".format(actual, rest))

    # Holiday days are not corrected, and Predheat's switch turns both corrections off
    p, _ = make_cooler(home, "yes")
    away, _ = make_cooler(home, "no")
    p.holiday_days_left = away.holiday_days_left = 3
    failed = check(failed, p.compute_load_forecast_history(p.now_utc) == away.compute_load_forecast_history(p.now_utc), "holiday days should not be corrected, got {}".format(p.cooling_factors))
    p, _ = make_cooler(home, "yes")
    p.predheat = object()
    p.get_arg = lambda name, default=None, **kwargs: True if name == "predheat_enable" else default
    p.compute_load_forecast_history(p.now_utc)
    failed = check(failed, cooling_adjustment(p)[1]["status"] == "not used with this load source" and not p.cooling_factors, "with Predheat on cooling should not be used, got {}".format(p.cooling_factors))
    # A day whose forecast stopped being corrected does not stay noted as corrected
    p, _ = make_cooler(home, "yes", "yes")
    p.compute_load_forecast_history(p.now_utc)
    noted = list(p.cooling_in_force[2:])
    p.predheat = object()
    p.get_arg = lambda name, default=None, **kwargs: True if name == "predheat_enable" else default
    p.compute_load_forecast_history(p.now_utc)
    failed = check(failed, noted == [True, True] and p.cooling_in_force[2:] == [False, False], "a forecast no longer corrected should not stay noted as applied, got {} then {}".format(noted, p.cooling_in_force))
    p, _ = make_cooler(home, "yes", "yes")
    p.holiday_days_left = 1
    p.compute_load_forecast_history(p.now_utc)
    failed = check(failed, p.cooling_in_force[2:] == [False, False], "a holiday should not be noted as applied, got {}".format(p.cooling_in_force))
    return failed


def _test_cooling_storage():
    """What was learnt about cooling survives a restart, and a store from before cooling was learnt is added to."""
    failed = False
    home = MadeUpHome(0.0, first=SUMMER, temperatures=summer(), cooling=0.8)
    storage = MemoryStorage(data={})
    p = make_predbat(home, storage)
    for day in range(16, 50):
        home.update(p, day)
    fresh = make_predbat(home, storage)
    home.update(fresh, 49, 30)
    failed = check(failed, fresh.cooling_records == p.cooling_records and fresh.cooling_share == p.cooling_share and fresh.cooling_detected, "a restart should read back what was learnt about cooling")
    home.update(fresh, 50)
    failed = check(failed, near(fresh.cooling_records["2026-07-20"][1], p.cooling_share, 0.001), "the day of a restart should still note its cooling share, got {}".format(fresh.cooling_records["2026-07-20"]))

    # A store written before cooling was learnt: its records are kept as they are and get no cooling record, as the days
    # they were compared with may no longer be known. Only new days get one
    old = {key: copy.deepcopy(value) for key, value in storage.data.items() if key != "cooling"}
    old["records"] = {day: record for day, record in old["records"].items() if day <= "2026-07-19"}
    storage.data, storage.saves = copy.deepcopy(old), 0
    p = make_predbat(home, storage)
    home.update(p, 50)
    failed = check(failed, all(p.heating_records[day] == record for day, record in old["records"].items()), "the heating records of an older store should be kept as they are")
    failed = check(failed, sorted(p.cooling_records) == ["2026-07-20"] and len(p.heating_records) == len(old["records"]) + 1, "only the new day should get a cooling record, got {}".format(sorted(p.cooling_records)))
    failed = check(failed, storage.saves == 1 and sorted(storage.data["cooling"]["records"]) == ["2026-07-20"], "the cooling record should be saved, got {}".format(storage.data.get("cooling")))
    home.update(p, 50, 5)
    failed = check(failed, storage.saves == 1, "the older days should not be tried again, got {} saves".format(storage.saves))
    for day in range(51, 70):
        home.update(p, day)
    failed = check(failed, p.cooling_detected and near(p.cooling_share, 0.8, 0.1), "cooling should then be learnt as usual, got {} detected {}".format(p.cooling_share, p.cooling_detected))

    # A Predbat from before cooling reads this store, and saves it without the cooling. Coming back, heating is as it was
    downgraded = {key: copy.deepcopy(value) for key, value in storage.data.items() if key != "cooling"}
    back = make_predbat(home, MemoryStorage(data=copy.deepcopy(downgraded)))
    home.update(back, 69, 5)
    failed = check(failed, back.heating_records == p.heating_records and back.cooling_records == {} and not back.cooling_detected, "a store saved by an older Predbat should lose only the cooling")

    # A store that arrives late brings each day's two records together: a stored heating record from before cooling
    # was learnt must not be paired with the cooling record made in the meantime against other days
    late = make_predbat(home, MemoryStorage(data={"records": {"2026-07-01": [1.0, -8.0, 25.0, 0.6]}, "in_force": ["2026-07-02", 0.1]}))
    home.visit(late, 32)
    late.heating_records = {"2026-07-01": [4.0, -2.0, 30.0, None], "2026-07-02": [3.0, 0.0, 30.0, None]}
    late.cooling_records = {"2026-07-01": [5.0, None, False, False], "2026-07-02": [2.0, None, False, False]}
    # What today's forecasts began with is kept, and no more records than the most that are learnt from
    late.heating_records.update({str(date(2025, 1, 1) + timedelta(days=count)): [0.0, 0.0, 30.0, None] for count in range(HEATING_RECORDS_MAX)})
    late.cooling_records.update({day: [0.0, None, False, False] for day in late.heating_records if day < "2026"})
    late.heating_in_force, late.cooling_in_force = ["2026-07-03", 0.5], ["2026-07-03", 0.77, True, True]
    late.heating_load_store()
    failed = check(
        failed, late.heating_in_force == ["2026-07-03", 0.5] and late.cooling_in_force == ["2026-07-03", 0.77, True, True], "a late store should not replace what today began with, got {} and {}".format(late.heating_in_force, late.cooling_in_force)
    )
    failed = check(failed, len(late.heating_records) == HEATING_RECORDS_MAX, "a late store should not leave more than {} records, got {}".format(HEATING_RECORDS_MAX, len(late.heating_records)))
    failed = check(failed, set(late.cooling_records) <= set(late.heating_records), "a late store should leave no cooling record without its heating record")
    failed = check(
        failed,
        late.heating_records["2026-07-01"] == [1.0, -8.0, 25.0, 0.6] and {day: record for day, record in late.cooling_records.items() if day > "2026"} == {"2026-07-02": [2.0, None, False, False]},
        "a stored heating record should replace both records of its day, got {}".format(late.cooling_records),
    )

    good = {"2026-01-20": [1.0, 2.0, 20.0, None], "2026-01-21": [1.0, 2.0, 20.0, None]}
    for junk in (
        "junk",
        [1],
        {"records": "junk"},
        {
            "records": {
                "2026-01-20": [1],
                "2026-01-21": [1e200, None, False, False],
                "2026-01-22": ["a", None, False, False],
                "x": [1.0, None, False, False],
                "2026-01-23": [1.0, None, False, False],
                "2026-01-24": [10**400, None, False, False],
                "2026-01-25": [1.0, None, 1, 0],
            },
            "detected": "junk",
            "in_force": ["2026-01-31", float("inf"), False, False],
        },
    ):
        gas = MadeUpHome(0.0)
        p = make_predbat(gas, MemoryStorage(data={"records": copy.deepcopy(good), "cooling": junk}))
        gas.update(p, 30)
        failed = check(failed, len(p.heating_records) == 7 and len(p.cooling_records) == 5 and not p.cooling_detected, "a cooling store of {} should count as empty, got {}".format(junk, sorted(p.cooling_records)))
    gas = MadeUpHome(0.0)
    p = make_predbat(gas, MemoryStorage(data={"records": copy.deepcopy(good), "cooling": {"records": {"2026-01-20": [1.5, 0.4, False, True], "2025-01-01": [1.0, None, False, False]}, "detected": True, "in_force": ["2026-01-31", 0.6, False, True]}}))
    gas.visit(p, 30)
    p.heating_load_store()
    for junk in (["2026-01-31", 10**400, True, False], ["2026-01-31", True, True, False], ["junk", 0.5, True, False], ["2026-01-31", 0.5, 1, 0], ["2026-01-31", 2.5, True, False], ["2026-01-31", 0.5]):
        failed = check(failed, clean_in_force(junk, flags=2) is None, "a share in force of {} should not be read".format(junk))
    for junk in ([True, None, False, False], [1.0, True, False, False], [1.0, 2.5, False, False], [float("nan"), None, False, False], [2000.0, None, False, False]):
        failed = check(failed, clean_cooling_records({"2026-01-20": junk}) == {}, "a cooling record of {} should not be read".format(junk))
    failed = check(
        failed,
        p.cooling_records == {"2026-01-20": [1.5, 0.4, False, True]} and p.cooling_detected and p.cooling_in_force == ["2026-01-31", 0.6, False, True],
        "a cooling store should be read back for the days with a heating record, got {}".format(p.cooling_records),
    )
    return failed


def _test_cooling_status():
    """The cooling status says what the feature is doing, and yes with no temperatures warns by its own name."""
    failed = False
    home = MadeUpHome(0.0, first=SUMMER, temperatures=summer(), cooling=0.8)
    plain = MadeUpHome(0.0, first=SUMMER, temperatures=summer())
    few = [(str(date(2025, 7, 1) + timedelta(days=day)), 0.0, day - 4.0) for day in range(5)]
    many = [(str(date(2025, 7, 1) + timedelta(days=day)), 0.0, day % 9 - 4.0) for day in range(30)]
    for name, subject, setting, days, want in (
        ("no", home, "no", None, "off"),
        ("yes", home, "yes", None, "on"),
        ("auto with cooling", home, "auto", None, "cooling detected"),
        ("auto without cooling", plain, "auto", many, "no cooling detected"),
        ("auto at first", plain, "auto", few, "learning"),
    ):
        p, _ = make_cooler(subject, setting)
        if days is not None:
            p.heating_records = {day: [miss, 0.0, 30.0, None] for day, miss, _ in days}
            p.cooling_records = {day: [change, None, False, False] for day, _, change in days}
        p.compute_load_forecast_history(p.now_utc)
        state, attributes = cooling_adjustment(p)
        failed = check(failed, attributes["status"] == want and attributes["setting"] == setting, "{} should have cooling status {}, got {}".format(name, want, attributes))
        failed = check(failed, p.dashboard_values["predbat.load_heating_adjustment"]["attributes"]["status"] != want or want == "learning", "{} should not give heating the same status".format(name))

    # The errors compare the days whose starting share is known
    p, _ = make_cooler(home, "yes")
    p.heating_records = {"2025-07-0{}".format(day): [4.0, 0.0, 30.0, None] for day in (1, 2, 3)}
    p.cooling_records = {"2025-07-0{}".format(day): [5.0, share, False, True] for day, share in ((1, None), (2, 0.8), (3, 0.4))}
    p.heating_running = True
    attributes = cooling_adjustment(p)[1]
    failed = check(failed, near(attributes["error_without"], 4, 0.01) and near(attributes["error_with"], 1, 0.01) and attributes["days_learnt"] == 3, "cooling errors should be 4 and 1, got {}".format(attributes))

    # A winter has no day that says anything about cooling, so auto is still learning however many days it has
    cold = MadeUpHome(0.8)
    p, _ = make_forecaster(cold, "auto")
    p.cooling_records = {day: [0.0, None, False, False] for day in p.heating_records}
    p.compute_load_forecast_history(p.now_utc)
    failed = check(failed, cooling_adjustment(p)[1]["status"] == "learning", "a winter should leave cooling learning, got {}".format(cooling_adjustment(p)[1]["status"]))

    # With no temperatures nothing is applied, whatever the settings, and the day notes that
    dark = MadeUpHome(0.0, first=SUMMER, temperatures=summer(), cooling=0.8)
    dark.results = {}
    p, _ = make_cooler(dark, "yes", "yes")
    p.compute_load_forecast_history(p.now_utc)
    failed = check(failed, p.cooling_in_force[2:] == [False, False], "with no temperatures nothing should be noted as applied, got {}".format(p.cooling_in_force))

    # No temperatures: the warning names the setting that is yes, once whichever of them are
    dark = MadeUpHome(0.0, first=SUMMER, temperatures=summer(), cooling=0.8)
    dark.results = {}
    for heat_pump, setting, name, warned in (("no", "yes", "the air conditioning setting", True), ("yes", "yes", "the heat pump and air conditioning settings are", True), ("auto", "auto", None, False), ("no", "no", None, False)):
        p, logs = make_cooler(dark, setting, heat_pump)
        for minutes in (0, 5, 15, 20):
            p.now_utc = p.midnight_utc + timedelta(minutes=minutes)
            p.heating_running = True
            p.heating_need = p.cooling_need = {}
            status = cooling_adjustment(p)[1]["status"]
        warnings = [line for line in logs if line.startswith("Warn:")]
        failed = check(failed, len(warnings) == (1 if warned else 0) and (not warned or name in warnings[0]), "heat pump {} and air conditioning {} should warn {} about {}, got {}".format(heat_pump, setting, "once" if warned else "never", name, warnings))
        failed = check(failed, status == ("off" if setting == "no" else "no temperature data" if warned else "no temperature data, needs temperature_enable: true"), "air conditioning {} with no temperatures should say so, got {}".format(setting, status))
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

    item = my_predbat.config_index.get("air_conditioning", {})
    failed = check(failed, item.get("options") == ["auto", "yes", "no"] and item.get("default") == "auto" and item.get("type") == "select", "air_conditioning should be a select defaulting to auto, got {}".format(item))
    saved = item.get("value")
    try:
        for value, want in ((True, "yes"), (False, "no"), ("yes", "yes"), ("auto", "auto")):
            item["value"] = value
            my_predbat.fetch_config_options()
            failed = check(failed, my_predbat.air_conditioning == want and my_predbat.heat_pump == "auto", "air_conditioning: {} in apps.yaml should mean {}, got {}".format(value, want, my_predbat.air_conditioning))
    finally:
        item["value"] = saved
        my_predbat.fetch_config_options()
    failed = check(failed, my_predbat.air_conditioning == "auto", "air_conditioning should default to auto, got {}".format(my_predbat.air_conditioning))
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
    failed |= _test_cooling_need()
    failed |= _test_cooling_share()
    failed |= _test_cooling_learning()
    failed |= _test_cooling_correction()
    failed |= _test_cooling_storage()
    failed |= _test_cooling_status()
    failed |= _test_setting(my_predbat)
    return failed
