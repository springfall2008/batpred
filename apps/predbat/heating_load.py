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
Temperature-aware load forecast for homes heated by electricity.

An average home's heating need for a day comes from the outside temperature. Each home then has a share: how much of
that need its load really follows, learnt from how far each past day's load missed the forecast. Homes heated by gas
come out near 0 and heat pump homes typically around 0.8. The forecast is moved by share * (the day's need less the
need of the days the forecast was averaged from).
"""

import copy
import math
from datetime import date, timedelta

from const import BATTERY_RATE_GRID_LOAD_ATTEMPTS, BATTERY_RATE_GRID_LOAD_WAIT_MINUTES, PREDICT_STEP
from ha import run_async
from utils import dp2, dp4, start_of_local_day, str2time

# Heating need of an average home
HEATING_LOSS_KW_PER_DEGREE = 0.22  # Assumed typical UK home
HEATING_START_TEMPERATURE = 14.0  # Sun, people and appliances supply the rest of a 20C home above this
HEATING_TODAY_WEIGHT = 0.7  # The rest is the day before, as buildings hold heat
HEATING_COP_BASE = 2.75
HEATING_COP_PER_DEGREE = 0.08
HEATING_COP_MIN = 1.8
HEATING_COP_MAX = 4.5
HEATING_MIN_HOURS = 20  # Hourly temperatures needed for a day's mean

# Learning the share. The noise floor, the two groups, their weights and the detection thresholds were tuned together
HEATING_SHARE_STEPS = 40
HEATING_SHARE_STEPS_PER_UNIT = 20  # Shares are tried from 0 to 2 in steps of 0.05
HEATING_NOISE_FLOOR = 0.03  # Fraction of the day's load
HEATING_NONE_SD = 0.15
HEATING_PRESENT_MEAN = 0.8
HEATING_PRESENT_SD = 0.3
HEATING_PRESENT_MIN_STEP = 2  # A heated home's share is at least 0.1
HEATING_LIKELY_STEP = 8  # A share of 0.4 or more counts as heating
HEATING_PRIOR_PRESENT = {"auto": 0.4, "yes": 0.95}
HEATING_DETECT_ON = 0.5
HEATING_DETECT_OFF = 0.3

# Whether auto corrects the forecast once it has detected heating, or for now only reports what it would do
HEATING_AUTO_APPLIES = False

# Limits on the correction to one day
HEATING_FACTOR_MIN = 0.5
HEATING_FACTOR_MAX = 2.0

# The records learnt from, one per past day
HEATING_SLOTS = 24 * 60 // PREDICT_STEP
HEATING_MIN_READINGS = 216  # Five-minute load readings, of 288, that make a usable day. A time with no load reads as missing
HEATING_MIN_WINDOW_DAYS = 5  # Shortest history window to learn from
HEATING_MIN_WINDOW_PERCENT = 70  # Share of the window's days that must be usable, and have a temperature
HEATING_MISS_LIMIT = 0.5  # A day's miss counts for at most this fraction of its forecast
HEATING_RECORDS_MAX = 120
HEATING_WARN_AFTER = timedelta(minutes=15)  # Time for the temperatures to arrive before warning that there are none
HEATING_WARN_EVERY = timedelta(days=1)
HEATING_REPORT_DAYS = 14  # Records before auto says it has found no heating, and the days its published errors cover


def heating_need_by_day(results, local_tz):
    """
    Heating electricity an average home needs on each local day, in kWh, from hourly outside temperatures.

    Args:
        results: {timestamp: temperature in C}, past and forecast, as the temperature sensor publishes them
        local_tz: timezone the days are counted in

    Returns {date: kWh}. A day short of hourly values, or whose day before is, is left out.
    """
    days = {}
    for stamp, value in (results if isinstance(results, dict) else {}).items():
        try:
            temperature = float(value)
            day = str2time(stamp).astimezone(local_tz).date()
        except (ValueError, TypeError):
            continue
        if math.isfinite(temperature):
            days.setdefault(day, []).append(temperature)
    means = {day.toordinal(): sum(values) / len(values) for day, values in days.items() if len(values) >= HEATING_MIN_HOURS}

    need = {}
    for day in sorted(days):
        today, before = means.get(day.toordinal()), means.get(day.toordinal() - 1)
        if today is None or before is None:
            continue
        temperature = HEATING_TODAY_WEIGHT * today + (1 - HEATING_TODAY_WEIGHT) * before
        cop = min(max(HEATING_COP_BASE + HEATING_COP_PER_DEGREE * temperature, HEATING_COP_MIN), HEATING_COP_MAX)
        need[day] = HEATING_LOSS_KW_PER_DEGREE * 24 * max(0.0, HEATING_START_TEMPERATURE - temperature) / cop
    return need


def share_prior(setting):
    """How likely each share is before seeing any load: a group with no electric heating and a group with it."""
    shares = [step / HEATING_SHARE_STEPS_PER_UNIT for step in range(HEATING_SHARE_STEPS + 1)]
    none = [math.exp(-0.5 * (share / HEATING_NONE_SD) ** 2) for share in shares]
    present = [math.exp(-0.5 * ((share - HEATING_PRESENT_MEAN) / HEATING_PRESENT_SD) ** 2) if step >= HEATING_PRESENT_MIN_STEP else 0.0 for step, share in enumerate(shares)]
    present_weight = HEATING_PRIOR_PRESENT[setting]
    none_total, present_total = sum(none), sum(present)
    return shares, [(1 - present_weight) * a / none_total + present_weight * b / present_total for a, b in zip(none, present)]


def learn_share(records, base_today, setting):
    """
    Learn how much of an average home's heating need this home's load follows.

    Args:
        records: list of (miss, need_change) per past day in kWh: how far the load was above the forecast, and the
            day's heating need less that of the days the forecast was averaged from
        base_today: today's forecast load in kWh, which sets how small a miss still counts as noise
        setting: "auto" or "yes", which sets how likely heating is to start with

    Returns (share, probability that the home is heated by electricity).
    """
    shares, prior = share_prior(setting)
    floor = max((HEATING_NOISE_FLOOR * base_today) ** 2, 1e-6)
    # In logarithms, as 120 records take the weights far below the smallest float. The power is the number of records,
    # not half of it: it was tuned together with the prior and the thresholds
    scores = []
    for share, likely in zip(shares, prior):
        spread = floor
        if records:
            spread += sum((miss - share * change) ** 2 for miss, change in records) / len(records)
        scores.append(math.log(likely) - len(records) * math.log(spread))
    best = max(scores)
    weights = [math.exp(score - best) for score in scores]
    total = sum(weights)
    return sum(share * weight for share, weight in zip(shares, weights)) / total, sum(weights[HEATING_LIKELY_STEP:]) / total


def update_detected(previous, probability):
    """Whether heating is detected: on when it is as likely as not, then off only once it is clearly unlikely."""
    return probability >= (HEATING_DETECT_OFF if previous else HEATING_DETECT_ON)


def day_factor(share, need, need_history, raw_total):
    """
    Factor to apply to one day's forecast load.

    Args:
        share: the home's learnt share
        need, need_history: an average home's heating need that day, and over the days the forecast was averaged
            from, in kWh. None when the temperature is not known
        raw_total: the day's whole 24-hour forecast before the correction, in kWh
    """
    if need is None or need_history is None or raw_total <= 0:
        return 1.0
    return min(max(1.0 + share * (need - need_history) / raw_total, HEATING_FACTOR_MIN), HEATING_FACTOR_MAX)


def normalise_setting(value):
    """The heat pump setting as auto, yes or no. YAML turns a bare yes or no into a boolean; anything unknown is auto."""
    text = str(value).strip().lower()
    if text in ("yes", "true", "on"):
        return "yes"
    if text in ("no", "false", "off"):
        return "no"
    return "auto"


def temperature_feed_wanted(enable, heat_pump):
    """Whether to fetch temperatures: as temperature_enable says or, when that is None, only if heat_pump is yes."""
    return bool(enable) if enable is not None else normalise_setting(heat_pump) == "yes"


def clean_records(stored):
    """The records in a store, less anything that is not {"YYYY-MM-DD": [miss, need change, base, share or None]}."""
    records = {}
    for day, record in (stored if isinstance(stored, dict) else {}).items():
        try:
            miss, change, base, share_then = record
            day = str(date.fromisoformat(day))
            values = [float(miss), float(change), float(base), None if share_then is None else float(share_then)]
        except (ValueError, TypeError):
            continue
        if all(value is None or math.isfinite(value) for value in values):
            records[day] = values
    return records


class HeatingLoad:
    """Learns a home's heating share from its own load. A mixin of PredBat, whose load history and storage it uses."""

    def heating_reset(self):
        """Set the starting state, before anything has been learnt."""
        self.heat_pump = "auto"
        self.heating_need = {}  # Local date -> an average home's heating need in kWh
        self.heating_records = {}  # Past day -> [miss, need change, base, share in force that day or None], see learn_share()
        self.heating_share = 0.0
        self.heating_probability = 0.0
        self.heating_detected = False
        self.heating_in_force = None  # [day, the share its forecast used, or would have in auto]
        self.heating_running = False  # Whether the latest load forecast could use the correction
        self.heating_factors = {}  # Day from today -> factor its forecast gets, or in auto would get
        self.heating_extra = {}  # Day from today -> the same in kWh
        self.heating_applied = False
        self.heating_missing_since = None  # When the temperatures were first found missing
        self.heating_warned = None  # When that was last warned about
        self.heating_learn_key = None  # What the last learning run saw, to learn once a day
        self.heating_store_loaded = False  # Read, or taken as empty
        self.heating_store_assumed = False  # Only taken as empty, and nothing saved to it yet
        self.heating_store_failures = []  # When each failed read was
        self.heating_save_pending = False

    def heating_update(self, now_utc, num_days, holiday_minutes, max_holiday_index, raw_today):
        """
        Refresh the heating need from the temperatures, and once a day add the past days' records and learn from them.

        Args:
            now_utc: the time load_minutes counts back from
            num_days: whole days of load history the forecast searches
            holiday_minutes, max_holiday_index: as sample_load_history_bucket() takes them
            raw_today: today's forecast load in kWh, before any correction
        """
        self.heating_load_store()
        self.heating_need = heating_need_by_day(self.get_state_wrapper("sensor." + self.prefix + "_temperature", attribute="results"), self.local_tz)
        today = now_utc.astimezone(self.local_tz).date()
        # Again the same day only if something it needs has changed: the temperatures or the store arrived, or the setting did
        key = (today, today - timedelta(days=1) in self.heating_need, self.heating_store_loaded, self.heat_pump)
        if key != self.heating_learn_key:
            before = (copy.deepcopy(self.heating_records), self.heating_detected, self.heating_in_force)
            self.heating_add_records(now_utc, today, num_days, holiday_minutes, max_holiday_index)
            if self.heating_in_force and self.heating_in_force[0] in self.heating_records:
                self.heating_records[self.heating_in_force[0]][3] = self.heating_in_force[1]
            self.heating_learn(today, raw_today)
            self.heating_learn_key = key
            if before != (self.heating_records, self.heating_detected, self.heating_in_force):
                self.heating_save_pending = True
        self.heating_save_store()

    def heating_window_ok(self):
        """Whether the load history is long enough to learn from."""
        return self.max_days_previous - 1 >= HEATING_MIN_WINDOW_DAYS

    def heating_correct_forecast(self, now_utc, per_step, history_weights, num_days, holiday_minutes, max_holiday_index):
        """
        Move the weighted-bucket load forecast with the outside temperature.

        Args:
            now_utc, num_days, holiday_minutes, max_holiday_index: as for heating_update()
            per_step: {minute from midnight: kWh per five minutes}, to the end of the plan
            history_weights: {days back: weight} of the days the forecast was averaged from

        Returns per_step with each day corrected, or as it was if this is off, only reporting, or fails.
        """
        self.heating_factors, self.heating_extra, self.heating_applied = {}, {}, False
        # Predheat has its own model of the heating
        self.heating_running = not (self.predheat and self.get_arg("predheat_enable", False))
        if not self.heating_running:
            return per_step
        try:
            # The last day is only partly covered: the rest of it is the same time of day on the day before
            days = range(max(per_step) // (24 * 60) + 1)
            raw_totals = {day: sum(per_step.get(day * 24 * 60 + tod, per_step.get((day - 1) * 24 * 60 + tod, 0.0)) for tod in range(0, 24 * 60, PREDICT_STEP)) for day in days}
            self.heating_update(now_utc, num_days, holiday_minutes, max_holiday_index, raw_totals[0])
            factors = self.heating_day_factors(now_utc, raw_totals, history_weights)
        except Exception as e:
            self.log("Warn: Heating load: failed, so the load forecast is not corrected for temperature: {}".format(e))
            self.heating_factors, self.heating_extra, self.heating_applied = {}, {}, False
            return per_step
        # Holiday days are forecast from holiday history or a fixed scaling, not from the days the share was learnt on
        return {minute: energy if self.holiday_days_left > minute // (24 * 60) else energy * factors[minute // (24 * 60)] for minute, energy in per_step.items()}

    def heating_day_factors(self, now_utc, raw_totals, history_weights):
        """
        Work out the factor for each day of the forecast, and keep it for publish_heating_adjustment().

        Args:
            raw_totals: {day from today: whole day's forecast in kWh before the correction}
            history_weights: {days back: weight} of the days the forecast was averaged from

        Returns {day from today: factor to apply}, all 1.0 if the correction is only being reported.
        """
        today = now_utc.astimezone(self.local_tz).date()
        in_use = self.heating_window_ok() and (self.heat_pump == "yes" or (self.heat_pump == "auto" and self.heating_detected))
        share = self.heating_share if in_use else 0.0
        need_history = self.heating_need_history(today, history_weights)
        self.heating_factors = {day: 1.0 if self.holiday_days_left > day else day_factor(share, self.heating_need.get(today + timedelta(days=day)), need_history, raw_total) for day, raw_total in raw_totals.items()}
        self.heating_extra = {day: raw_totals[day] * (factor - 1.0) for day, factor in self.heating_factors.items()}
        self.heating_applied = in_use and today in self.heating_need and need_history is not None and (self.heat_pump == "yes" or HEATING_AUTO_APPLIES)
        return self.heating_factors if self.heating_applied else {day: 1.0 for day in raw_totals}

    def heating_status(self, now_utc):
        """What the correction is doing, or why it is not in use."""
        if self.heat_pump == "no":
            return "off"
        if not self.heating_running:
            return "not used with this load source"
        if not self.heating_window_ok():
            return "history window too short"
        if now_utc.astimezone(self.local_tz).date() not in self.heating_need:
            return "no temperature data" if temperature_feed_wanted(self.get_arg("temperature_enable", None), self.heat_pump) else "no temperature data, needs temperature_enable: true"
        if self.heat_pump == "yes":
            return "on"
        if self.heating_detected:
            return "heating detected"
        return "learning" if len(self.heating_records) < HEATING_REPORT_DAYS else "no heating detected"

    def heating_warn_no_temperatures(self, status):
        """Warn once a day while the setting is yes but there are no temperatures, so nothing can be corrected."""
        if self.heat_pump != "yes" or not status.startswith("no temperature data"):
            self.heating_missing_since = self.heating_warned = None
            return
        self.heating_missing_since = self.heating_missing_since or self.now_utc
        if self.now_utc - self.heating_missing_since < HEATING_WARN_AFTER or (self.heating_warned and self.now_utc - self.heating_warned < HEATING_WARN_EVERY):
            return
        self.heating_warned = self.now_utc
        if status == "no temperature data":
            reason = "check for TemperatureAPI warnings in this log, and that apps.yaml sets temperature_latitude and temperature_longitude if Home Assistant has no home location"
        else:
            reason = "temperature_enable is false in apps.yaml, remove it or set it to true"
        self.log("Warn: Heating load: the heat pump setting is yes but there are no outside temperatures for today, so the load forecast is not corrected: {}".format(reason))

    def publish_heating_adjustment(self):
        """Publish what the latest load forecast's correction was, or would have been, and why."""
        status = self.heating_status(self.now_utc)
        self.heating_warn_no_temperatures(status)
        if not self.heating_running:
            self.heating_factors, self.heating_extra, self.heating_applied = {}, {}, False
        recent = [record for _, record in sorted(self.heating_records.items()) if record[3] is not None][-HEATING_REPORT_DAYS:]
        errors = [dp2(sum(values) / len(recent)) if recent else None for values in ([abs(record[0]) for record in recent], [abs(record[0] - record[3] * record[1]) for record in recent])]
        extra_today, extra_tomorrow = dp2(self.heating_extra.get(0, 0.0)), dp2(self.heating_extra.get(1, 0.0))
        if status in ("learning", "no heating detected", "heating detected", "on"):
            applied = "applied" if self.heating_applied else "not applied (auto is report only)" if status == "heating detected" else "not applied"
            self.log(
                "Heating load: {}, {} of a typical heat pump home (probability {}%, {} days), today {:+}kWh tomorrow {:+}kWh, {}".format(
                    status, dp2(self.heating_share), int(self.heating_probability * 100 + 0.5), len(self.heating_records), extra_today, extra_tomorrow, applied
                )
            )
        self.dashboard_item(
            self.prefix + ".load_heating_adjustment",
            state=dp2(self.heating_factors.get(0, 1.0) * 100.0),
            attributes={
                "setting": self.heat_pump,
                "status": status,
                "applied": self.heating_applied,
                "share": dp2(self.heating_share),
                "probability": dp2(self.heating_probability * 100.0),
                "days_learnt": len(self.heating_records),
                "extra_today": extra_today,
                "extra_tomorrow": extra_tomorrow,
                "error_without": errors[0],
                "error_with": errors[1],
                "friendly_name": "Load heating adjustment",
                "state_class": "measurement",
                "unit_of_measurement": "%",
                "icon": "mdi:heat-pump",
            },
        )
        # The next forecast may come from another load source, which does not call heating_correct_forecast()
        self.heating_running = False

    def heating_past_days(self, num_days, holiday_minutes, max_holiday_index):
        """
        Read each past day's load once, as {days back: list of kWh per five minutes}, None where a reading is missing or
        was taken on holiday. The oldest day is only complete just after midnight. Also returns the days with any holiday.
        """
        days, holidays = {}, set()
        for back in range(1, num_days + 2):
            samples = []
            for slot in range(HEATING_SLOTS):
                minute_previous = self.minutes_now - slot * PREDICT_STEP + back * 24 * 60
                # Past the end of the history a read would take the whole counter for one minute's load
                bucket = self.sample_load_history_bucket(minute_previous, holiday_minutes, max_holiday_index) if minute_previous + PREDICT_STEP < len(self.load_minutes) else None
                if bucket and bucket[1]:
                    holidays.add(back)
                samples.append(bucket[0] if bucket and not bucket[1] else None)
            days[back] = samples
        return days, holidays

    def heating_need_history(self, today, weights):
        """The heating need a forecast's history days averaged, given {days back: weight}, or None if too few are known."""
        known = [(weight, self.heating_need[today - timedelta(days=back)]) for back, weight in weights.items() if today - timedelta(days=back) in self.heating_need]
        total = sum(weight for weight, _ in known)
        # Temperatures for only a few of the days could be from another season to the rest
        if total <= 0 or total * 100 < sum(weights.values()) * HEATING_MIN_WINDOW_PERCENT:
            return None
        return sum(weight * need for weight, need in known) / total

    def heating_add_records(self, now_utc, today, num_days, holiday_minutes, max_holiday_index):
        """Add a record for each past day that has none: its load against the forecast the days before it would have made."""
        window = self.max_days_previous - 1
        if not self.heating_window_ok():
            return
        min_days = -(-window * HEATING_MIN_WINDOW_PERCENT // 100)
        wanted = [back for back in range(1, num_days + 1) if str(today - timedelta(days=back)) not in self.heating_records and today - timedelta(days=back) in self.heating_need]
        if not wanted:
            return

        days, holidays = self.heating_past_days(num_days, holiday_minutes, max_holiday_index)
        usable = {back for back, samples in days.items() if sum(sample is not None for sample in samples) >= HEATING_MIN_READINGS}
        for back in wanted:
            day = today - timedelta(days=back)
            earlier = [other for other in range(back + 1, back + window + 1) if other in days]
            whole_day = start_of_local_day(day + timedelta(days=1), self.local_tz) - start_of_local_day(day, self.local_tz) == timedelta(days=1)
            if back not in usable or back in holidays or not whole_day or len(usable.intersection(earlier)) < min_days:
                continue
            weights = {other: self.load_history_day_weight(day.weekday(), (today - timedelta(days=other)).weekday(), other - back) for other in earlier}
            need_history = self.heating_need_history(today, {other: weight for other, weight in weights.items() if other in usable})
            if need_history is None:
                continue
            base = covered = miss = 0.0
            for slot, actual in enumerate(days[back]):
                known = [(weights[other], days[other][slot]) for other in earlier if days[other][slot] is not None]
                if not known:
                    continue
                forecast = sum(weight * sample for weight, sample in known) / sum(weight for weight, _ in known)
                base += forecast
                if actual is not None:
                    covered += forecast
                    miss += actual - forecast
            if covered <= 0:
                continue
            # The miss is from where the day has readings, or each gap would look like load that was not there, and is
            # then scaled up to the whole day. A time of day with no load at all also counts as a gap, as in the forecast
            miss *= base / covered
            miss = min(max(miss, -base * HEATING_MISS_LIMIT), base * HEATING_MISS_LIMIT)
            self.heating_records[str(day)] = [dp4(miss), dp4(self.heating_need[day] - need_history), dp4(base), None]
        self.heating_records = {day: self.heating_records[day] for day in sorted(self.heating_records)[-HEATING_RECORDS_MAX:]}

    def heating_learn(self, today, raw_today):
        """Learn the share from the records, and note the one today's forecast starts with."""
        pairs = [(record[0], record[1]) for record in self.heating_records.values()]
        # Detection always starts from auto's even view, or choosing yes would count as having detected heating
        self.heating_share, self.heating_probability = learn_share(pairs, raw_today, "auto")
        self.heating_detected = update_detected(self.heating_detected, self.heating_probability)
        if self.heat_pump == "yes":
            self.heating_share, self.heating_probability = learn_share(pairs, raw_today, "yes")
        if not self.heating_in_force or self.heating_in_force[0] != str(today):
            self.heating_in_force = [str(today), dp4(self.heating_share if self.heat_pump == "yes" or self.heating_detected else 0.0)]

    def heating_storage(self):
        """The storage component, or None."""
        return self.components.get_component("storage") if self.components else None

    def heating_load_store(self):
        """
        Read what was learnt before, once. A failed read and an empty store both come back as None, so the store is only
        taken as empty after several failed reads some minutes apart, as for the battery rate grids. Until then nothing is
        saved over it. A long outage looks the same as an empty store, so one taken as empty is read again until a save
        goes through.
        """
        storage = self.heating_storage()
        if not storage or (self.heating_store_loaded and not self.heating_store_assumed):
            return
        data = None
        try:
            data = run_async(storage.load("predbat", "heating_load"))
        except Exception as e:
            self.log("Warn: Heating load: failed to load what was learnt before: {}".format(e))
        if data is None:
            if self.heating_store_loaded:
                return
            failures = self.heating_store_failures
            self.heating_store_loaded = len(failures) >= BATTERY_RATE_GRID_LOAD_ATTEMPTS and self.now_utc - failures[0] >= timedelta(minutes=BATTERY_RATE_GRID_LOAD_WAIT_MINUTES)
            failures.append(self.now_utc)
            if self.heating_store_loaded:
                self.heating_store_assumed = True
                self.log("Heating load: nothing was learnt before, or it cannot be read, so starting again")
            return
        self.heating_store_loaded, self.heating_store_assumed = True, False
        self.heating_learn_key = None  # Learn again with what was read
        if not isinstance(data, dict):
            return
        records = clean_records(data.get("records"))
        if self.heating_records:
            self.heating_save_pending = True
        # The stored record of a day wins, as it knows the share the day began with
        self.heating_records.update(records)
        self.heating_detected = data.get("detected") is True
        in_force = data.get("in_force")
        self.heating_in_force = in_force if isinstance(in_force, list) and len(in_force) == 2 and isinstance(in_force[0], str) and isinstance(in_force[1], (int, float)) else None

    def heating_save_store(self):
        """Save what was learnt if it has changed, trying again next cycle if that fails."""
        storage = self.heating_storage()
        if not (self.heating_save_pending and self.heating_store_loaded and storage):
            return
        try:
            if run_async(storage.save("predbat", "heating_load", {"records": self.heating_records, "detected": self.heating_detected, "in_force": self.heating_in_force}, format="json")):
                self.heating_save_pending = self.heating_store_assumed = False
            else:
                self.log("Warn: Heating load: failed to save what was learnt")
        except Exception as e:
            self.log("Warn: Heating load: failed to save what was learnt: {}".format(e))
