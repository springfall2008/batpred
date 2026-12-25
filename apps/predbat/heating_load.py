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
Temperature-aware load forecast for homes heated or cooled by electricity.

An average home's heating need for a day comes from the outside temperature. Each home then has a share: how much of
that need its load really follows, learnt from how far each past day's load missed the forecast. Homes heated by gas
come out near 0 and heat pump homes typically around 0.8. The forecast is moved by share * (the day's need less the
need of the days the forecast was averaged from).

Cooling works the same way from an average air-conditioned home's cooling need on warm days, with a share of its own.
When both corrections are applied the two shares are learnt together, so a warm day's air conditioning is not taken for
a lack of heating. A correction that is off or only reporting has no say in the other, which is then learnt alone.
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

# Cooling need of an average home with air conditioning, which loses and gains heat through the same walls
COOLING_START_TEMPERATURE = 18.0  # Daily mean above which the afternoon needs cooling, the usual base for cooling degree days
COOLING_EER_BASE = 6.0
COOLING_EER_PER_DEGREE = -0.1
COOLING_EER_MIN = 2.5
COOLING_EER_MAX = 4.5

# Learning the share. The noise floor, the two groups, their weights and the detection thresholds were tuned together
HEATING_SHARE_STEPS = 40
HEATING_SHARE_STEPS_PER_UNIT = 20  # Shares are tried from 0 to 2 in steps of 0.05
HEATING_NOISE_FLOOR = 0.03  # Fraction of the day's load
HEATING_NONE_SD = 0.15
HEATING_PRESENT_MEAN = 0.8
HEATING_PRESENT_SD = 0.3
HEATING_PRESENT_MIN_STEP = 2  # A heated home's share is at least 0.1
HEATING_LIKELY_STEP = 8  # A share of 0.4 or more counts as heating
HEATING_PRIOR_PRESENT = {"auto": 0.4, "yes": 0.95}  # Cooling uses the same groups and weights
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
COOLING_CHANGE_MAX = 1000.0  # kWh. A stored change in the cooling need beyond this is not one this wrote


def temperature_by_day(results, local_tz):
    """
    The outside temperature a home feels on each local day, in C, from hourly outside temperatures.

    Args:
        results: {timestamp: temperature in C}, past and forecast, as the temperature sensor publishes them
        local_tz: timezone the days are counted in

    Returns {date: C}, the day's mean weighted with that of the day before, as buildings hold heat. A day short of
    hourly values, or whose day before is, is left out.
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

    felt = {}
    for day in sorted(days):
        today, before = means.get(day.toordinal()), means.get(day.toordinal() - 1)
        if today is None or before is None:
            continue
        felt[day] = HEATING_TODAY_WEIGHT * today + (1 - HEATING_TODAY_WEIGHT) * before
    return felt


def heating_need(temperature):
    """Heating electricity an average home needs in a day felt as temperature, in kWh."""
    cop = min(max(HEATING_COP_BASE + HEATING_COP_PER_DEGREE * temperature, HEATING_COP_MIN), HEATING_COP_MAX)
    return HEATING_LOSS_KW_PER_DEGREE * 24 * max(0.0, HEATING_START_TEMPERATURE - temperature) / cop


def cooling_need(temperature):
    """Cooling electricity an average air-conditioned home needs in a day felt as temperature, in kWh."""
    eer = min(max(COOLING_EER_BASE + COOLING_EER_PER_DEGREE * temperature, COOLING_EER_MIN), COOLING_EER_MAX)
    return HEATING_LOSS_KW_PER_DEGREE * 24 * max(0.0, temperature - COOLING_START_TEMPERATURE) / eer


def heating_need_by_day(results, local_tz):
    """Heating electricity an average home needs on each local day, as {date: kWh}. See temperature_by_day()."""
    return {day: heating_need(temperature) for day, temperature in temperature_by_day(results, local_tz).items()}


def cooling_need_by_day(results, local_tz):
    """Cooling electricity an average air-conditioned home needs on each local day, as {date: kWh}. See temperature_by_day()."""
    return {day: cooling_need(temperature) for day, temperature in temperature_by_day(results, local_tz).items()}


def share_prior(setting):
    """How likely each share is before seeing any load: a group with no electric heating and a group with it."""
    shares = [step / HEATING_SHARE_STEPS_PER_UNIT for step in range(HEATING_SHARE_STEPS + 1)]
    none = [math.exp(-0.5 * (share / HEATING_NONE_SD) ** 2) for share in shares]
    present = [math.exp(-0.5 * ((share - HEATING_PRESENT_MEAN) / HEATING_PRESENT_SD) ** 2) if step >= HEATING_PRESENT_MIN_STEP else 0.0 for step, share in enumerate(shares)]
    present_weight = HEATING_PRIOR_PRESENT[setting]
    none_total, present_total = sum(none), sum(present)
    return shares, [(1 - present_weight) * a / none_total + present_weight * b / present_total for a, b in zip(none, present)]


def share_prior_other(setting, detected=False):
    """
    How likely each share of the other kind is while one kind is learnt. Only a kind whose correction is applied counts:
    its setting is yes, or auto once auto applies and has detected it. Otherwise it is given no share at all, which
    leaves the kind being learnt exactly as it would be alone.
    """
    if setting == "yes" or (setting == "auto" and detected and HEATING_AUTO_APPLIES):
        return share_prior(setting)[1]
    return [1.0] + [0.0] * HEATING_SHARE_STEPS


def share_fit(records, base_today):
    """
    How well each pair of shares explains the records, in logarithms.

    Args:
        records: list of (miss, heating need change, cooling need change) per past day in kWh: how far the load was
            above the forecast, and the day's needs less those of the days the forecast was averaged from
        base_today: today's forecast load in kWh, which sets how small a miss still counts as noise

    Returns {(heating step, cooling step): fit}. A kind whose need never changed says nothing about its share, so only
    its step 0 is tried.
    """
    shares = [step / HEATING_SHARE_STEPS_PER_UNIT for step in range(HEATING_SHARE_STEPS + 1)]
    floor = max((HEATING_NOISE_FLOOR * base_today) ** 2, 1e-6)
    heat_steps = range(HEATING_SHARE_STEPS + 1) if any(heat for _, heat, _ in records) else [0]
    cool_steps = range(HEATING_SHARE_STEPS + 1) if any(cool for _, _, cool in records) else [0]
    # In logarithms, as 120 records take the weights far below the smallest float. The power is the number of records,
    # not half of it: it was tuned together with the prior and the thresholds
    fit = {}
    for heat_step in heat_steps:
        left = [miss - shares[heat_step] * heat for miss, heat, _ in records]
        for cool_step in cool_steps:
            share = shares[cool_step]
            spread = floor
            if records:
                spread += sum((miss - share * record[2]) ** 2 for miss, record in zip(left, records)) / len(records)
            fit[(heat_step, cool_step)] = -len(records) * math.log(spread)
    return fit


def share_learnt(fit, heat_prior, cool_prior):
    """
    The share of each kind and how likely the home is to have it, from share_fit() and how likely each share was before.

    Returns ((heating share, probability), (cooling share, probability)).
    """
    steps = range(HEATING_SHARE_STEPS + 1)
    priors = (heat_prior, cool_prior)
    scores = {}
    for heat_step in steps:
        for cool_step in steps:
            if heat_prior[heat_step] > 0 and cool_prior[cool_step] > 0:
                # A kind with one step in the fit fits every share alike
                found = fit[(heat_step if (heat_step, 0) in fit else 0, cool_step if (0, cool_step) in fit else 0)]
                scores[(heat_step, cool_step)] = math.log(heat_prior[heat_step]) + math.log(cool_prior[cool_step]) + found
    best = max(scores.values())
    learnt = []
    for kind in (0, 1):
        weights = [0.0] * (HEATING_SHARE_STEPS + 1)
        for key, score in scores.items():
            weights[key[kind]] += math.exp(score - best)
        total = sum(weights)
        if all(prior == 0 for prior in priors[kind][1:]):
            # Ruled out by the setting, not by the load
            learnt.append((0.0, 0.0))
        else:
            learnt.append((sum(step / HEATING_SHARE_STEPS_PER_UNIT * weight for step, weight in enumerate(weights)) / total, sum(weights[HEATING_LIKELY_STEP:]) / total))
    return learnt[0], learnt[1]


def learn_share(records, base_today, setting):
    """
    Learn how much of an average home's heating need this home's load follows, in a home with no cooling.

    Args:
        records: list of (miss, need_change) per past day in kWh: how far the load was above the forecast, and the
            day's heating need less that of the days the forecast was averaged from
        base_today: today's forecast load in kWh, which sets how small a miss still counts as noise
        setting: "auto" or "yes", which sets how likely heating is to start with

    Returns (share, probability that the home is heated by electricity).
    """
    fit = share_fit([(miss, change, 0.0) for miss, change in records], base_today)
    return share_learnt(fit, share_prior(setting)[1], share_prior_other("no"))[0]


def update_detected(previous, probability):
    """Whether heating is detected: on when it is as likely as not, then off only once it is clearly unlikely."""
    return probability >= (HEATING_DETECT_OFF if previous else HEATING_DETECT_ON)


def day_extra(share, need, need_history):
    """
    The kWh one kind adds to a day's forecast load, before any limit: share times the need that day less the need over
    the days the forecast was averaged from. 0 when the temperature is not known.
    """
    if need is None or need_history is None:
        return 0.0
    return share * (need - need_history)


def limited_factor(extra, raw_total):
    """Factor that adds extra kWh to a day's forecast of raw_total kWh, held within the limits on one day's correction."""
    if raw_total <= 0:
        return 1.0
    return min(max(1.0 + extra / raw_total, HEATING_FACTOR_MIN), HEATING_FACTOR_MAX)


def day_factor(share, need, need_history, raw_total):
    """
    Factor to apply to one day's forecast load for one kind alone.

    Args:
        share: the home's learnt share
        need, need_history: an average home's heating need that day, and over the days the forecast was averaged
            from, in kWh. None when the temperature is not known
        raw_total: the day's whole 24-hour forecast before the correction, in kWh
    """
    return limited_factor(day_extra(share, need, need_history), raw_total)


def normalise_setting(value):
    """The heat pump or air conditioning setting as auto, yes or no. YAML turns a bare yes or no into a boolean; anything unknown is auto."""
    text = str(value).strip().lower()
    if text in ("yes", "true", "on"):
        return "yes"
    if text in ("no", "false", "off"):
        return "no"
    return "auto"


def temperature_feed_wanted(enable, heat_pump, air_conditioning="no"):
    """Whether to fetch temperatures: as temperature_enable says or, when that is None, only if heat_pump or air_conditioning is yes."""
    return bool(enable) if enable is not None else "yes" in (normalise_setting(heat_pump), normalise_setting(air_conditioning))


def clean_records(stored):
    """The records in a store, less anything that is not {"YYYY-MM-DD": [miss, need change, base, share or None]}."""
    records = {}
    for day, record in (stored if isinstance(stored, dict) else {}).items():
        try:
            miss, change, base, share_then = record
            day = str(date.fromisoformat(day))
            values = [float(miss), float(change), float(base), None if share_then is None else float(share_then)]
        except (ValueError, TypeError, OverflowError):
            continue
        if all(value is None or math.isfinite(value) for value in values):
            records[day] = values
    return records


def clean_cooling_records(stored):
    """
    The cooling records in a store, less anything that is not {"YYYY-MM-DD": [need change, share or None, whether the
    heating correction was applied that day, whether the cooling one was]}.
    """
    records = {}
    for day, record in (stored if isinstance(stored, dict) else {}).items():
        try:
            change, share_then, heating_applied, cooling_applied = record
            day = str(date.fromisoformat(day))
            if isinstance(change, bool) or isinstance(share_then, bool):
                continue
            values = [float(change), None if share_then is None else float(share_then)]
        except (ValueError, TypeError, OverflowError):
            continue
        # Also not a number is out of range
        in_range = abs(values[0]) <= COOLING_CHANGE_MAX and (values[1] is None or 0 <= values[1] <= HEATING_SHARE_STEPS / HEATING_SHARE_STEPS_PER_UNIT)
        if in_range and isinstance(heating_applied, bool) and isinstance(cooling_applied, bool):
            records[day] = values + [heating_applied, cooling_applied]
    return records


def clean_in_force(stored, flags=0):
    """The share a day began with in a store, as [day, share] and then flags booleans, or None if it is anything else."""
    if not isinstance(stored, list) or len(stored) != 2 + flags or not isinstance(stored[0], str):
        return None
    try:
        date.fromisoformat(stored[0])
    except ValueError:
        return None
    # Comparing, as a whole number too large for a float cannot be tested for being finite
    if isinstance(stored[1], bool) or not isinstance(stored[1], (int, float)) or not 0 <= stored[1] <= HEATING_SHARE_STEPS / HEATING_SHARE_STEPS_PER_UNIT:
        return None
    return stored if all(isinstance(flag, bool) for flag in stored[2:]) else None


class HeatingLoad:
    """Learns a home's heating and cooling shares from its own load. A mixin of PredBat, whose load history and storage it uses."""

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
        # The same for air conditioning. A day's cooling record is made with its heating record, which holds its miss. A day
        # recorded before cooling was learnt has none
        self.air_conditioning = "auto"
        self.cooling_need = {}  # Local date -> an average air-conditioned home's cooling need in kWh
        self.cooling_records = {}  # Past day -> [need change, share in force that day or None, heating applied that day, cooling applied]
        self.cooling_share = 0.0
        self.cooling_probability = 0.0
        self.cooling_detected = False
        self.cooling_in_force = None  # [day, the share its forecast used or would have in auto, whether the day's latest forecast applied heating, and cooling]
        self.cooling_factors = {}
        self.cooling_extra = {}
        self.cooling_applied = False

    def heating_clear_factors(self):
        """Forget the corrections of the last forecast."""
        self.heating_factors, self.heating_extra, self.heating_applied = {}, {}, False
        self.cooling_factors, self.cooling_extra, self.cooling_applied = {}, {}, False

    def heating_update(self, now_utc, num_days, holiday_minutes, max_holiday_index, raw_today, save=True):
        """
        Refresh the heating and cooling needs from the temperatures, and once a day add the past days' records and learn from them.

        Args:
            now_utc: the time load_minutes counts back from
            num_days: whole days of load history the forecast searches
            holiday_minutes, max_holiday_index: as sample_load_history_bucket() takes them
            raw_today: today's forecast load in kWh, before any correction
            save: whether to save what was learnt now, or leave that to the caller
        """
        self.heating_load_store()
        temperatures = temperature_by_day(self.get_state_wrapper("sensor." + self.prefix + "_temperature", attribute="results"), self.local_tz)
        self.heating_need = {day: heating_need(temperature) for day, temperature in temperatures.items()}
        self.cooling_need = {day: cooling_need(temperature) for day, temperature in temperatures.items()}
        today = now_utc.astimezone(self.local_tz).date()
        # Again the same day only if something it needs has changed: the temperatures or the store arrived, or a setting did.
        # Air conditioning on auto and on no are learnt alike, so a change between them is not one
        key = (today, today - timedelta(days=1) in self.heating_need, self.heating_store_loaded, self.heat_pump, self.air_conditioning == "yes" or (HEATING_AUTO_APPLIES and self.air_conditioning))
        if key != self.heating_learn_key:
            before = copy.deepcopy(self.heating_learnt())
            self.heating_add_records(now_utc, today, num_days, holiday_minutes, max_holiday_index)
            if self.heating_in_force and self.heating_in_force[0] in self.heating_records:
                self.heating_records[self.heating_in_force[0]][3] = self.heating_in_force[1]
            if self.cooling_in_force and self.cooling_in_force[0] in self.cooling_records:
                self.cooling_records[self.cooling_in_force[0]][1:] = self.cooling_in_force[1:]
            self.heating_learn(today, raw_today)
            self.heating_learn_key = key
            if before != self.heating_learnt():
                self.heating_save_pending = True
        if save:
            self.heating_save_store()

    def heating_learnt(self):
        """What is kept between runs, as it is stored."""
        return {
            "records": self.heating_records,
            "detected": self.heating_detected,
            "in_force": self.heating_in_force,
            "cooling": {"records": self.cooling_records, "detected": self.cooling_detected, "in_force": self.cooling_in_force},
        }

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
        self.heating_clear_factors()
        # Predheat has its own model of the heating
        self.heating_running = not (self.predheat and self.get_arg("predheat_enable", False))
        if not self.heating_running:
            self.heating_note_applied(now_utc, False, False)
            return per_step
        try:
            # The last day is only partly covered: the rest of it is the same time of day on the day before
            days = range(max(per_step) // (24 * 60) + 1)
            raw_totals = {day: sum(per_step.get(day * 24 * 60 + tod, per_step.get((day - 1) * 24 * 60 + tod, 0.0)) for tod in range(0, 24 * 60, PREDICT_STEP)) for day in days}
            self.heating_update(now_utc, num_days, holiday_minutes, max_holiday_index, raw_totals[0], save=False)
            factors = self.heating_day_factors(now_utc, raw_totals, history_weights)
            # Saved once, with which corrections this forecast had
            self.heating_save_store()
        except Exception as e:
            self.log("Warn: Heating load: failed, so the load forecast is not corrected for temperature: {}".format(e))
            self.heating_clear_factors()
            self.heating_note_applied(now_utc, False, False)
            return per_step
        # Holiday days are forecast from holiday history or a fixed scaling, not from the days the share was learnt on
        return {minute: energy if self.holiday_days_left > minute // (24 * 60) else energy * factors[minute // (24 * 60)] for minute, energy in per_step.items()}

    def heating_day_factors(self, now_utc, raw_totals, history_weights):
        """
        Work out the factor for each day of the forecast, and keep each kind's part of it for publish_heating_adjustment().

        Args:
            raw_totals: {day from today: whole day's forecast in kWh before the correction}
            history_weights: {days back: weight} of the days the forecast was averaged from

        Returns {day from today: factor to apply}, all 1.0 if the correction is only being reported.
        """
        today = now_utc.astimezone(self.local_tz).date()
        kinds = []
        for setting, detected, learnt, needs in ((self.heat_pump, self.heating_detected, self.heating_share, self.heating_need), (self.air_conditioning, self.cooling_detected, self.cooling_share, self.cooling_need)):
            in_use = self.heating_window_ok() and (setting == "yes" or (setting == "auto" and detected))
            share = learnt if in_use else 0.0
            need_history = self.heating_need_history(today, history_weights, needs)
            # What the kind does alone, and its kWh before any limit
            factors = {day: 1.0 if self.holiday_days_left > day else day_factor(share, needs.get(today + timedelta(days=day)), need_history, raw_total) for day, raw_total in raw_totals.items()}
            unlimited = {day: 0.0 if self.holiday_days_left > day else day_extra(share, needs.get(today + timedelta(days=day)), need_history) for day in raw_totals}
            applied = in_use and today in needs and need_history is not None and (setting == "yes" or HEATING_AUTO_APPLIES)
            kinds.append([factors, {day: raw_totals[day] * (factor - 1.0) for day, factor in factors.items()}, applied, unlimited])
        applied = [kind for kind in kinds if kind[2]]
        combined = {day: 1.0 for day in raw_totals}
        if len(applied) == 1:
            combined = applied[0][0]
        elif applied:
            # Added in kWh and limited once, as one can undo the other when a forecast averaged from cold days is for a
            # warm one. Each sensor keeps its own part, scaled where the limit holds the sum so that the parts add up
            total = {day: sum(kind[3][day] for kind in applied) for day in raw_totals}
            combined = {day: limited_factor(total[day], raw_total) for day, raw_total in raw_totals.items()}
            for kind in applied:
                for day, raw_total in raw_totals.items():
                    held = raw_total <= 0 or combined[day] in (HEATING_FACTOR_MIN, HEATING_FACTOR_MAX)
                    kind[1][day] = (raw_total * (combined[day] - 1.0) * (kind[3][day] / total[day]) if total[day] else 0.0) if held else kind[3][day]
                    kind[0][day] = 1.0 + kind[1][day] / raw_total if raw_total > 0 else 1.0
        (self.heating_factors, self.heating_extra, self.heating_applied), (self.cooling_factors, self.cooling_extra, self.cooling_applied) = [kind[:3] for kind in kinds]
        self.heating_note_applied(now_utc, self.heating_applied and self.holiday_days_left <= 0, self.cooling_applied and self.holiday_days_left <= 0)
        return combined

    def heating_note_applied(self, now_utc, heating, cooling):
        """
        Note which corrections the day's latest forecast had, for the errors published once the day is over. It is saved
        with whatever is next learnt, so after a restart it is that of the day's first forecast.
        """
        if self.cooling_in_force and self.cooling_in_force[0] == str(now_utc.astimezone(self.local_tz).date()):
            self.cooling_in_force[2:] = [bool(heating), bool(cooling)]

    def heating_status(self, now_utc, cooling=False):
        """What the heating correction is doing, or the cooling one, or why it is not in use."""
        setting, detected, records, name = (self.air_conditioning, self.cooling_detected, self.cooling_records, "cooling") if cooling else (self.heat_pump, self.heating_detected, self.heating_records, "heating")
        if setting == "no":
            return "off"
        if not self.heating_running:
            return "not used with this load source"
        if not self.heating_window_ok():
            return "history window too short"
        if now_utc.astimezone(self.local_tz).date() not in self.heating_need:
            return "no temperature data" if temperature_feed_wanted(self.get_arg("temperature_enable", None), self.heat_pump, self.air_conditioning) else "no temperature data, needs temperature_enable: true"
        if setting == "yes":
            return "on"
        if detected:
            return "{} detected".format(name)
        # A day with no change in the cooling need, as all are in cool weather, says nothing about cooling
        informative = sum(1 for record in records.values() if record[0]) if cooling else len(records)
        return "learning" if informative < HEATING_REPORT_DAYS else "no {} detected".format(name)

    def heating_warn_no_temperatures(self, heating_status, cooling_status="off"):
        """Warn once a day while a setting is yes but there are no temperatures, so nothing can be corrected."""
        missing = [(name, status) for name, setting, status in (("heat pump", self.heat_pump, heating_status), ("air conditioning", self.air_conditioning, cooling_status)) if setting == "yes" and status.startswith("no temperature data")]
        if not missing:
            self.heating_missing_since = self.heating_warned = None
            return
        self.heating_missing_since = self.heating_missing_since or self.now_utc
        if self.now_utc - self.heating_missing_since < HEATING_WARN_AFTER or (self.heating_warned and self.now_utc - self.heating_warned < HEATING_WARN_EVERY):
            return
        self.heating_warned = self.now_utc
        names, status = " and ".join(name for name, _ in missing), missing[0][1]
        if status == "no temperature data":
            reason = "check for TemperatureAPI warnings in this log, and that apps.yaml sets temperature_latitude and temperature_longitude if Home Assistant has no home location"
        else:
            reason = "temperature_enable is false in apps.yaml, remove it or set it to true"
        self.log("Warn: Heating load: the {} {} yes but there are no outside temperatures for today, so the load forecast is not corrected: {}".format(names, "settings are" if len(missing) > 1 else "setting is", reason))

    def publish_heating_adjustment(self):
        """Publish what the latest load forecast's heating and cooling corrections were, or would have been, and why."""
        heating_status, cooling_status = self.heating_status(self.now_utc), self.heating_status(self.now_utc, cooling=True)
        self.heating_warn_no_temperatures(heating_status, cooling_status)
        if not self.heating_running:
            self.heating_clear_factors()
        # Per past day: its miss, and what the kind's share in force explained of it. The other kind's part is added only
        # if it was applied to that day's forecast, so that a kind which only reports has no say in the other's errors
        heating_days, cooling_days = [], []
        for day, record in sorted(self.heating_records.items()):
            change, share_then, heating_applied, cooling_applied = self.cooling_records.get(day, [0.0, None, False, False])
            heating_part, cooling_part = (record[3] or 0.0) * record[1], (share_then or 0.0) * change
            # The two together were held within the limits on one day's correction
            both = record[2] * (limited_factor(heating_part + cooling_part, record[2]) - 1.0)
            heating_days.append(None if record[3] is None else (record[0], both if cooling_applied else heating_part))
            if day in self.cooling_records:
                alone = record[2] * (limited_factor(cooling_part, record[2]) - 1.0)
                cooling_days.append(None if share_then is None else (record[0], both if heating_applied else alone))
        self.publish_temperature_adjustment("heating", heating_status, self.heat_pump, self.heating_share, self.heating_probability, heating_days, self.heating_factors, self.heating_extra, self.heating_applied)
        self.publish_temperature_adjustment("cooling", cooling_status, self.air_conditioning, self.cooling_share, self.cooling_probability, cooling_days, self.cooling_factors, self.cooling_extra, self.cooling_applied)
        # The next forecast may come from another load source, which does not call heating_correct_forecast()
        self.heating_running = False

    def publish_temperature_adjustment(self, kind, status, setting, share, probability, days, factors, extra, applied):
        """
        Publish one kind's correction, heating or cooling.

        Args:
            status, setting, share, probability: as learnt for the kind
            days: per past day learnt from, oldest first, (miss, kWh of it explained by the kind's share in force that
                day and by the other kind if that was applied), or None for a day whose share is not known
            factors, extra, applied: {day from today: factor}, the same in kWh, and whether the forecast was changed
        """
        recent = [day for day in days if day is not None][-HEATING_REPORT_DAYS:]
        errors = [dp2(sum(values) / len(recent)) if recent else None for values in ([abs(miss) for miss, _ in recent], [abs(miss - explained) for miss, explained in recent])]
        extra_today, extra_tomorrow = dp2(extra.get(0, 0.0)), dp2(extra.get(1, 0.0))
        if status in ("learning", "no {} detected".format(kind), "{} detected".format(kind), "on"):
            outcome = "applied" if applied else "not applied (auto is report only)" if status == "{} detected".format(kind) else "not applied"
            self.log(
                "{} load: {}, {} of a typical {} home (probability {}%, {} days), today {:+}kWh tomorrow {:+}kWh, {}".format(
                    kind.capitalize(), status, dp2(share), "heat pump" if kind == "heating" else "air-conditioned", int(probability * 100 + 0.5), len(days), extra_today, extra_tomorrow, outcome
                )
            )
        self.dashboard_item(
            self.prefix + ".load_{}_adjustment".format(kind),
            state=dp2(factors.get(0, 1.0) * 100.0),
            attributes={
                "setting": setting,
                "status": status,
                "applied": applied,
                "share": dp2(share),
                "probability": dp2(probability * 100.0),
                "days_learnt": len(days),
                "extra_today": extra_today,
                "extra_tomorrow": extra_tomorrow,
                "error_without": errors[0],
                "error_with": errors[1],
                "friendly_name": "Load {} adjustment".format(kind),
                "state_class": "measurement",
                "unit_of_measurement": "%",
                "icon": "mdi:heat-pump" if kind == "heating" else "mdi:air-conditioner",
            },
        )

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

    def heating_need_history(self, today, weights, needs=None):
        """The need a forecast's history days averaged, given {days back: weight}, or None if too few are known. The heating need unless given the cooling one."""
        needs = self.heating_need if needs is None else needs
        known = [(weight, needs[today - timedelta(days=back)]) for back, weight in weights.items() if today - timedelta(days=back) in needs]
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
            usable_weights = {other: weight for other, weight in weights.items() if other in usable}
            need_history, cooling_history = self.heating_need_history(today, usable_weights), self.heating_need_history(today, usable_weights, self.cooling_need)
            if need_history is None or cooling_history is None:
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
            # Against the same days as the heating need, so that the two changes explain the one miss
            self.cooling_records[str(day)] = [dp4(self.cooling_need[day] - cooling_history), None, False, False]
        self.heating_records = {day: self.heating_records[day] for day in sorted(self.heating_records)[-HEATING_RECORDS_MAX:]}
        self.cooling_records = {day: self.cooling_records[day] for day in sorted(self.cooling_records) if day in self.heating_records}

    def heating_learn(self, today, raw_today):
        """Learn the two shares from the records, and note the ones today's forecast starts with."""
        # A day with no cooling record is from before cooling was learnt. It counts as no change in the cooling need, which
        # says nothing for or against any cooling share
        records = [(record[0], record[1], self.cooling_records[day][0] if day in self.cooling_records else 0.0) for day, record in self.heating_records.items()]
        fit = share_fit(records, raw_today)
        # Cooling is learnt only from the days with a cooling record. An older day's miss may be cooling that was not
        # known about, which would otherwise count as noise against it
        paired = [record for record, day in zip(records, self.heating_records) if day in self.cooling_records]
        cooling_fit = fit if len(paired) == len(records) else share_fit(paired, raw_today)
        auto, yes = share_prior("auto")[1], share_prior("yes")[1]
        heating_other, cooling_other = share_prior_other(self.heat_pump, self.heating_detected), share_prior_other(self.air_conditioning, self.cooling_detected)
        # Detection always starts from auto's even view, or choosing yes would count as having detected it
        (self.heating_share, self.heating_probability), _ = share_learnt(fit, auto, cooling_other)
        _, (self.cooling_share, self.cooling_probability) = share_learnt(cooling_fit, heating_other, auto)
        self.heating_detected = update_detected(self.heating_detected, self.heating_probability)
        self.cooling_detected = update_detected(self.cooling_detected, self.cooling_probability)
        if self.heat_pump == "yes":
            (self.heating_share, self.heating_probability), _ = share_learnt(fit, yes, cooling_other)
        if self.air_conditioning == "yes":
            _, (self.cooling_share, self.cooling_probability) = share_learnt(cooling_fit, heating_other, yes)
        if not self.heating_in_force or self.heating_in_force[0] != str(today):
            self.heating_in_force = [str(today), dp4(self.heating_share if self.heat_pump == "yes" or self.heating_detected else 0.0)]
        if not self.cooling_in_force or self.cooling_in_force[0] != str(today):
            self.cooling_in_force = [
                str(today),
                dp4(self.cooling_share if self.air_conditioning == "yes" or self.cooling_detected else 0.0),
                False,
                False,
            ]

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
        self.heating_records = {day: self.heating_records[day] for day in sorted(self.heating_records)[-HEATING_RECORDS_MAX:]}
        self.heating_detected = data.get("detected") is True
        # A store written before cooling was learnt has none of this. A day's two records are made together against the
        # same days, so a stored heating record takes its own cooling record with it, or none
        cooling = data.get("cooling") if isinstance(data.get("cooling"), dict) else {}
        stored = clean_cooling_records(cooling.get("records"))
        self.cooling_records = {day: record for day, record in self.cooling_records.items() if day in self.heating_records and day not in records}
        self.cooling_records.update({day: record for day, record in stored.items() if day in records})
        self.cooling_records = {day: record for day, record in self.cooling_records.items() if day in self.heating_records}
        self.cooling_detected = cooling.get("detected") is True
        # A store that arrives late does not take away what today's forecasts began with, unless it has that itself
        today = str(self.now_utc.astimezone(self.local_tz).date())
        for name, stored, kept, place in (("heating_in_force", clean_in_force(data.get("in_force")), self.heating_records, 3), ("cooling_in_force", clean_in_force(cooling.get("in_force"), flags=2), self.cooling_records, 1)):
            current = getattr(self, name)
            if not (current and current[0] == today) or (stored and stored[0] == today):
                setattr(self, name, stored)
            elif stored and stored[0] in kept:
                # An earlier day's, which its record is still to note
                kept[stored[0]][place:] = stored[1:]

    def heating_save_store(self):
        """Save what was learnt if it has changed, trying again next cycle if that fails."""
        storage = self.heating_storage()
        if not (self.heating_save_pending and self.heating_store_loaded and storage):
            return
        try:
            if run_async(storage.save("predbat", "heating_load", self.heating_learnt(), format="json")):
                self.heating_save_pending = self.heating_store_assumed = False
            else:
                self.log("Warn: Heating load: failed to save what was learnt")
        except Exception as e:
            self.log("Warn: Heating load: failed to save what was learnt: {}".format(e))
