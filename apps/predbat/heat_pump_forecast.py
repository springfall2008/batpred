# -----------------------------------------------------------------------------
# Predbat Home Battery System
# Copyright Trefor Southwell 2026 - All Rights Reserved
# This application maybe used for personal use only and not for commercial use
# -----------------------------------------------------------------------------
# pylint: disable=consider-using-f-string
# pylint: disable=line-too-long

"""Heat-pump energy forecast from outdoor temperature (#6157).

Pure functions with no Home Assistant calls, so they can be tested on their own and on recorded data.

The forecast has two parts:

- A heating curve fitted on past days: energy/day = a + b*D + c*D^2, where D = max(0, base - mean outdoor temperature),
  base is the balance point where heating starts (picked from a grid), and c >= 0 lets the curve steepen as the heat
  pump's efficiency falls in the cold. Recent days count more, so the curve follows setpoint and weather-curve changes.
- A shape for each day: the heat pump's hourly share on past days of similar temperature, which carries heating
  schedules, setbacks and hot-water runs without being told them.

Until there is enough history to fit (see curve_ready), the forecast falls back to the average hourly profile of the
last few days, so a heat pump removed from the load history is never left without a forecast.

The same curve fitted on total house load gives a temperature adjustment for houses without a heat-pump meter
(temperature_adjustment).
"""

from dataclasses import dataclass, field, replace
from datetime import date, timedelta

import numpy as np

HOURS_PER_DAY = 24

# Balance-point grid (degrees C): where heating switches on, not the design temperature
BASE_GRID_MIN = 6.0
BASE_GRID_MAX = 18.0
BASE_GRID_STEP = 0.5

# Weighting and window for the fit (days)
DECAY_DAYS = 60.0
WINDOW_DAYS = 365

# Readiness: enough days with the meter working, spanning enough temperature
MIN_DAYS = 14
MIN_TEMP_SPAN = 5.0
MIN_HEATING_DAYS = 5  # days cooler than the top of the balance-point grid, so heating can have run

# Below the coldest day seen the curve is followed this many degrees further, then held flat, so a short history cannot
# extrapolate without limit
COLD_EXTRAPOLATION = 5.0

# The last few days' energy against the curve corrects a recent change (a new flow temperature, a setting) faster than the
# 60-day recency weighting can; half the difference is applied, within limits
BIAS_DAYS = 7
BIAS_MIN_DAYS = 3
BIAS_DAMPING = 0.5
BIAS_MIN = 0.7
BIAS_MAX = 1.4

# Day shape from similar-temperature days
SHAPE_DAYS = 28
SHAPE_SIGMA = 2.0

# Fallback profile until the curve is ready
FALLBACK_DAYS = 7

# A day with next to no energy while it was cold enough to heat is a meter that stopped counting, not a day off
STUCK_ENERGY = 0.05
STUCK_TEMP = 10.0

# Days further from the first fit than all of OUTLIER_MIN_KWH, OUTLIER_SIGMAS robust standard deviations and
# OUTLIER_FRACTION of the curve's value are left out of the refit and the recent bias: a partly working meter, a
# catch-up spike, a day away. The fraction keeps cold days, whose spread is naturally larger, in the fit
# Days from around the same time of year a year earlier (within about SEASON_DAYS, and at least SEASON_MIN_AGE days
# ago) get this much extra weight, so the curve in December also learns from last December, not just from the autumn
SEASON_WEIGHT = 1.0
SEASON_DAYS = 30.0
SEASON_MIN_AGE = 180

# A day with next to no energy (below STUCK_ENERGY) where the first fit expects at least STUCK_EXPECTED kWh is a stuck
# meter whatever the temperature: a heat pump's standby alone uses more than that
STUCK_EXPECTED = 2.0

# Days when the heating was switched off for the season are left out of the fit while the heating is on: a house living
# off autumn sun and stored warmth says nothing about what 12 C takes once the heating runs. A day has heating when it
# uses more than HEATING_ENERGY above the warm-weather level (hot water and standby); a day cooler than OFF_SEASON_TEMP
# with no heating day within OFF_SEASON_GAP days either side is off-season. The heating counts as on when one of the
# last HEATING_ON_DAYS days had heating, so in autumn before it is switched on the curve still learns from every day
OFF_SEASON_TEMP = 16.0
OFF_SEASON_GAP = 3
HEATING_ENERGY = 1.5
HEATING_ON_DAYS = 4
WARM_DAYS_MIN = 5  # fewer days than this at OFF_SEASON_TEMP or above: take a low percentile of all days instead

# On mild days with the heating on, a heat pump ticks over at its lowest output for the heating hours, plus hot water, so
# its energy levels off rather than falling to the warm-weather level as the curve does. From MILD_START to MILD_FULL
# degrees below the balance point the forecast moves from the curve to the average of heating-season days of similar
# temperature (within about MILD_SIGMA degrees) in the last MILD_DAYS, recent days counting more. It needs a total
# weight of MILD_MIN_WEIGHT, about one recent day at the same temperature, or the curve is used
MILD_START = 7.0
MILD_FULL = 4.0
MILD_SIGMA = 1.5
MILD_DAYS = 120
MILD_MIN_WEIGHT = 1.0

# A building holds heat, so part of each day's temperature for the curve is the day before's
YESTERDAY_WEIGHT = 0.15

OUTLIER_SIGMAS = 4.0
OUTLIER_MIN_KWH = 3.0
OUTLIER_FRACTION = 0.5

# Hourly spread: half the day's energy follows the learned hourly pattern, half follows each hour's heating need from
# the forecast temperature (degrees below the balance point), only in hours the learned pattern says the heat pump runs.
# On a mild afternoon followed by a cold evening this puts more of the day into the evening, where it is used.
TEMP_SPREAD = 0.5
TEMP_SPREAD_ON_FRACTION = 0.25  # an hour counts as a heating hour when its learned share is above this fraction of the average
# What an hour has above this many times the usual (median) heating hour is not spread. A peak that comes at the same time
# most days, such as hot water, follows the clock and not the temperature, and spreading it took it out of the forecast
TEMP_SPREAD_PEAK = 1.5


@dataclass
class DayRecord:
    """One past day: its date, mean outdoor temperature (C), energy (kWh) and optional 24 hourly energies (kWh)."""

    day: date
    mean_temp: float
    energy: float
    hourly: list = field(default=None)

    def valid(self):
        """True when the day can be used: finite temperature and a non-negative finite energy."""
        return self.mean_temp is not None and self.energy is not None and np.isfinite(self.mean_temp) and np.isfinite(self.energy) and self.energy >= 0

    def plausible(self):
        """True when the day is valid and not a stuck meter (next to no energy on a day cold enough to heat)."""
        return self.valid() and not (self.energy < STUCK_ENERGY and self.mean_temp < STUCK_TEMP)

    def valid_hourly(self):
        """True when the day also has 24 usable hourly energies with a positive total."""
        if not self.valid() or self.hourly is None or len(self.hourly) != HOURS_PER_DAY:
            return False
        values = np.asarray(self.hourly, dtype=float)
        return bool(np.all(np.isfinite(values)) and np.all(values >= 0) and values.sum() > 0)


@dataclass
class HeatingCurve:
    """A fitted heating curve: energy/day = a + b*D + c*D^2 with D = max(0, base - temperature)."""

    base: float
    a: float
    b: float
    c: float
    days: int
    temp_min: float
    temp_max: float
    energy_max: float
    rmse: float
    bias: float = 1.0
    outliers: tuple = ()
    off_season: tuple = ()

    def raw(self, temp):
        """The curve's value at a daily mean temperature, without the cold limit, never below zero."""
        degree = max(0.0, self.base - temp)
        return max(0.0, self.a + self.b * degree + self.c * degree * degree)

    def predict_day(self, temp):
        """Energy for a day at this mean temperature. The curve is followed to COLD_EXTRAPOLATION degrees below the
        coldest day seen and held flat below that."""
        return self.raw(max(temp, self.temp_min - COLD_EXTRAPOLATION))


def outage_days(days):
    """The dates lost to a meter outage: every zero day in a run that includes a stuck day, and the part-recorded day at each end.

    A run may step over a single missing day. On its own a zero on a mild day could be genuine, but next to a stuck day
    it is the same outage, and it would teach the curve that mild days need no heating.
    """
    by_day = {d.day: d for d in days if d.valid()}
    zero = {day for day, d in by_day.items() if d.energy < STUCK_ENERGY}
    lost = set()
    for day in zero:
        if by_day[day].plausible() or day in lost:
            continue
        run = {day}
        for direction in (-1, 1):
            step = timedelta(days=direction)
            following = day + step
            while following in zero or (following not in by_day and following + step in zero):
                run.add(following)
                following += step
        lost |= run | {min(run) - timedelta(days=1), max(run) + timedelta(days=1)}
    return lost


def usable_days(days, today, window_days=WINDOW_DAYS):
    """The plausible days (valid, and not lost to a stuck meter or an outage) before today and inside the window, oldest first."""
    start = today - timedelta(days=window_days)
    lost = outage_days(days)
    return sorted((d for d in days if d.plausible() and d.day not in lost and start <= d.day < today), key=lambda d: d.day)


def heating_dates(usable):
    """The dates the heating ran: days that used more than HEATING_ENERGY above the warm-weather level (hot water and standby)."""
    if not usable:
        return set()
    warm = [d.energy for d in usable if d.mean_temp >= OFF_SEASON_TEMP]
    idle = float(np.median(warm)) if len(warm) >= WARM_DAYS_MIN else float(np.percentile([d.energy for d in usable], 10))
    return {d.day for d in usable if d.energy > idle + HEATING_ENERGY}


def heating_is_on(heating, today):
    """True when the heating ran (heating, a set of dates) on one of the last HEATING_ON_DAYS days."""
    return any(today - timedelta(days=ago) in heating for ago in range(1, HEATING_ON_DAYS + 1))


def in_heating_season(day, heating):
    """True when the heating ran within OFF_SEASON_GAP days either side of day."""
    return any(day + timedelta(days=gap) in heating for gap in range(-OFF_SEASON_GAP, OFF_SEASON_GAP + 1))


def off_season_days(usable, today):
    """The dates the heating was switched off for the season, or an empty set while it is off now (see OFF_SEASON_TEMP)."""
    heating = heating_dates(usable)
    if not heating_is_on(heating, today):
        return set()
    return {d.day for d in usable if d.mean_temp < OFF_SEASON_TEMP and not in_heating_season(d.day, heating)}


def mild_day_energy(days, today, target_temp):
    """The average energy of recent heating-season days near target_temp (see MILD_START), or None while the heating is off or too few are near."""
    usable = usable_days(days, today)
    heating = heating_dates(usable)
    if not heating_is_on(heating, today):
        return None
    near = [d for d in usable if (today - d.day).days <= MILD_DAYS and in_heating_season(d.day, heating)]
    weights = np.array([np.exp(-0.5 * ((d.mean_temp - target_temp) / MILD_SIGMA) ** 2 - (today - d.day).days / DECAY_DAYS) for d in near])
    if not near or weights.sum() < MILD_MIN_WEIGHT:
        return None
    return float(np.average([d.energy for d in near], weights=weights))


def day_energy(curve, days, today, target_temp):
    """A day's forecast energy: the curve scaled by its recent bias, moving on mild days to what similar days used (mild_day_energy)."""
    energy = curve.predict_day(target_temp) * curve.bias
    mild = min(1.0, max(0.0, (target_temp - (curve.base - MILD_START)) / (MILD_START - MILD_FULL)))
    similar = mild_day_energy(days, today, target_temp) if mild > 0 else None
    return energy if similar is None else (1.0 - mild) * energy + mild * similar


def with_yesterday(temps_by_day, day, temp, weight=YESTERDAY_WEIGHT):
    """A day's temperature for the curve: mostly its own, partly the day before's (or only its own when that is not known)."""
    before = temps_by_day.get(day - timedelta(days=1))
    if temp is None or before is None or not np.isfinite(before):
        return temp
    return (1.0 - weight) * temp + weight * before


def lagged_days(days):
    """The same days with each mean temperature mixed with the day before's (with_yesterday)."""
    temps = {d.day: d.mean_temp for d in days if d.mean_temp is not None}
    return [replace(d, mean_temp=with_yesterday(temps, d.day, d.mean_temp)) for d in days]


def curve_ready(days, today, min_days=MIN_DAYS, min_temp_span=MIN_TEMP_SPAN):
    """True when there are enough usable days, spanning enough temperature and including some heating days, to fit a curve.

    A summer-only history has no heating days, so it cannot teach the curve anything about the cold; the forecast
    stays on the recent profile until heating days arrive.
    """
    usable = usable_days(days, today)
    if len(usable) < min_days:
        return False
    temps = [d.mean_temp for d in usable]
    if sum(1 for t in temps if t < BASE_GRID_MAX) < MIN_HEATING_DAYS:
        return False
    return (max(temps) - min(temps)) >= min_temp_span


def fit_heating_curve(days, today, decay_days=DECAY_DAYS, window_days=WINDOW_DAYS, curved=True, min_days=MIN_DAYS, min_temp_span=MIN_TEMP_SPAN):
    """Fit a heating curve to the usable days before today, or return None when the history is not ready.

    Weighted least squares, recent days counting more (weight exp(-age/decay_days)). The balance point is the grid
    value with the smallest weighted error. A negative squared term is refitted without it, so the curve never bends
    down in the cold. Stuck-meter days are left out, and days far from a first fit are left out of a second (outliers).
    While the heating is on, days it was switched off for the season are left out too, if enough others remain.
    """
    if not curve_ready(days, today, min_days, min_temp_span):
        return None
    usable = usable_days(days, today, window_days)
    off_season = off_season_days(usable, today)
    in_season = [d for d in usable if d.day not in off_season]
    if off_season and curve_ready(in_season, today, min_days, min_temp_span):
        usable = in_season
    else:
        off_season = set()
    temps = np.array([d.mean_temp for d in usable], dtype=float)
    energy = np.array([d.energy for d in usable], dtype=float)
    ages = np.array([(today - d.day).days for d in usable], dtype=float)
    weights = np.exp(-ages / decay_days)
    if SEASON_WEIGHT > 0:
        # Days from the same time of year count too, so last winter's days inform this winter's
        gap = np.abs(np.array([(d.day.timetuple().tm_yday - today.timetuple().tm_yday) for d in usable], dtype=float))
        gap = np.minimum(gap, 365.0 - gap)
        weights = weights + SEASON_WEIGHT * np.exp(-0.5 * (gap / SEASON_DAYS) ** 2) * (ages >= SEASON_MIN_AGE)

    best = _fit_grid(temps, energy, weights, curved)
    if best is None:
        return None
    # Leave out days far from the first fit, then fit again
    residuals = energy - best[3]
    limit = np.maximum(max(OUTLIER_SIGMAS * 1.4826 * float(np.median(np.abs(residuals))), OUTLIER_MIN_KWH), OUTLIER_FRACTION * best[3])
    keep = (np.abs(residuals) <= limit) & ~((energy < STUCK_ENERGY) & (best[3] >= STUCK_EXPECTED))
    outliers = tuple(d.day for d, kept in zip(usable, keep) if not kept)
    if outliers and int(keep.sum()) >= min_days:
        refit = _fit_grid(temps[keep], energy[keep], weights[keep], curved)
        if refit is not None:
            best = refit
            temps, energy = temps[keep], energy[keep]
    else:
        outliers = ()

    _, base, coefficients, fitted = best
    rmse = float(np.sqrt(np.mean((energy - fitted) ** 2)))
    return HeatingCurve(
        base=base,
        a=float(coefficients[0]),
        b=float(coefficients[1]),
        c=float(coefficients[2]),
        days=len(energy),
        temp_min=float(temps.min()),
        temp_max=float(temps.max()),
        energy_max=float(energy.max()),
        rmse=rmse,
        outliers=outliers,
        off_season=tuple(sorted(off_season)),
    )


def _fit_grid(temps, energy, weights, curved):
    """Weighted least squares at each balance point on the grid; returns (error, base, coefficients, fitted) for the best, or None."""
    root_w = np.sqrt(weights)
    best = None
    for base in np.arange(BASE_GRID_MIN, BASE_GRID_MAX + BASE_GRID_STEP / 2, BASE_GRID_STEP):
        degree = np.maximum(0.0, base - temps)
        if not np.any(degree > 0):
            continue
        columns = [np.ones_like(degree), degree] + ([degree * degree] if curved else [])
        design = np.vstack(columns).T
        coefficients, *_ = np.linalg.lstsq(design * root_w[:, None], energy * root_w, rcond=None)
        if curved and coefficients[2] < 0:
            straight, *_ = np.linalg.lstsq(design[:, :2] * root_w[:, None], energy * root_w, rcond=None)
            coefficients = np.array([straight[0], straight[1], 0.0])
        if not curved:
            coefficients = np.array([coefficients[0], coefficients[1], 0.0])
        if coefficients[1] < 0:
            # Energy falling as it gets colder is not heating; try a flat line for this base
            coefficients = np.array([np.average(energy, weights=weights), 0.0, 0.0])
        fitted = design[:, 0] * coefficients[0] + degree * coefficients[1] + degree * degree * coefficients[2]
        error = float(np.sum(weights * (energy - fitted) ** 2))
        if best is None or error < best[0]:
            best = (error, float(base), coefficients, fitted)
    return best


def similar_day_shape(days, today, target_temp, shape_days=SHAPE_DAYS, sigma=SHAPE_SIGMA):
    """The hourly share (24 values summing to 1) of past days, weighted by how close their temperature is to target_temp.

    Uses days with hourly data in the shape_days before today. With none, returns a flat shape.
    """
    start = today - timedelta(days=shape_days)
    shape = np.zeros(HOURS_PER_DAY)
    total_weight = 0.0
    for record in days:
        if not (start <= record.day < today) or not record.valid_hourly():
            continue
        hourly = np.asarray(record.hourly, dtype=float)
        weight = float(np.exp(-0.5 * ((record.mean_temp - target_temp) / sigma) ** 2))
        shape += weight * hourly / hourly.sum()
        total_weight += weight
    if total_weight <= 1e-12:
        return np.full(HOURS_PER_DAY, 1.0 / HOURS_PER_DAY)
    return shape / total_weight


def temperature_spread(shape, base, hourly_temps, weight=TEMP_SPREAD, on_fraction=TEMP_SPREAD_ON_FRACTION):
    """The hourly share (24 values summing to 1) with part of it moved by each hour's forecast temperature.

    weight of the day follows max(0, base - temperature) in the hours where the learned shape is above on_fraction of its
    average; the rest keeps the learned shape. A regular peak such as hot water stays in its own hour: only the shape up to
    TEMP_SPREAD_PEAK times the median heating hour is spread. Returns shape unchanged without 24 usable temperatures or any heating need.
    """
    shape = np.asarray(shape, dtype=float)
    if hourly_temps is None or len(hourly_temps) != HOURS_PER_DAY or weight <= 0:
        return shape
    temps = np.array([np.nan if t is None else float(t) for t in hourly_temps], dtype=float)
    if not np.all(np.isfinite(temps)):
        return shape
    running = shape > on_fraction * float(shape.mean())
    if not running.any():
        return shape
    level = np.minimum(shape, TEMP_SPREAD_PEAK * float(np.median(shape[running])))
    peaks = shape - level
    heating_hours = level > on_fraction * float(level.mean())
    need = np.maximum(0.0, base - temps) * heating_hours
    if need.sum() <= 1e-9:
        return shape
    return peaks + (1.0 - weight) * level + weight * level.sum() * need / need.sum()


def recent_profile(days, today, fallback_days=FALLBACK_DAYS):
    """The average hourly energy (24 values, kWh) of the days with hourly data in the fallback_days before today, or None."""
    start = today - timedelta(days=fallback_days)
    profiles = [np.asarray(d.hourly, dtype=float) for d in days if start <= d.day < today and d.valid_hourly()]
    if not profiles:
        return None
    return np.mean(profiles, axis=0)


def recent_bias(curve, days, today, bias_days=BIAS_DAYS):
    """The factor the forecast is scaled by for the last bias_days' energy against the curve: 1.0 with too few days.

    Half the ratio of actual to curve energy is applied (BIAS_DAMPING), within BIAS_MIN to BIAS_MAX.
    """
    if curve is None:
        return 1.0
    start = today - timedelta(days=bias_days)
    recent = [d for d in usable_days(days, today) if d.day >= start and d.day not in curve.outliers and d.day not in curve.off_season]
    if len(recent) < BIAS_MIN_DAYS:
        return 1.0
    predicted = sum(curve.predict_day(d.mean_temp) for d in recent)
    if predicted < 1.0:
        return 1.0
    ratio = sum(d.energy for d in recent) / predicted
    return min(BIAS_MAX, max(BIAS_MIN, 1.0 + (ratio - 1.0) * BIAS_DAMPING))


def forecast_days(days, today, targets):
    """Hourly energy (24 values, kWh) for each (date, mean temperature) or (date, mean temperature, 24 hourly temperatures) in targets.

    Returns (forecast dict keyed by date, curve or None). With a fitted curve each day is the curve's daily energy, scaled
    by the recent bias (kept on the curve as curve.bias), or on mild days what similar days used (day_energy), spread by the similar-temperature shape, and with hourly
    temperatures partly by each hour's heating need (temperature_spread); before the curve is ready each day is the
    recent average profile, or zero with no hourly history at all. Every temperature is mixed with the day before's.
    """
    temps = {d.day: d.mean_temp for d in days if d.mean_temp is not None}
    temps.update({target[0]: target[1] for target in targets})
    days = lagged_days(days)
    curve = fit_heating_curve(days, today)
    if curve:
        curve.bias = recent_bias(curve, days, today)
    out = {}
    fallback = None if curve else recent_profile(days, today)
    for target in targets:
        target_day, target_temp = target[0], with_yesterday(temps, target[0], target[1])
        hourly_temps = target[2] if len(target) > 2 else None
        if curve:
            shape = temperature_spread(similar_day_shape(days, today, target_temp), curve.base, hourly_temps)
            out[target_day] = day_energy(curve, days, today, target_temp) * shape
        elif fallback is not None:
            out[target_day] = fallback.copy()
        else:
            out[target_day] = np.zeros(HOURS_PER_DAY)
    return out, curve


def hourly_to_steps(hourly_by_day, first_day, start_minute, horizon_minutes, step_minutes=5):
    """Energy per step (kWh) from start_minute after midnight of first_day, for horizon_minutes.

    Each hour's energy is spread evenly over its steps. The part of the first day before start_minute is skipped, so the
    forecast never counts energy already used today. Days missing from hourly_by_day count as zero.
    """
    steps = []
    for offset in range(start_minute, start_minute + horizon_minutes, step_minutes):
        day = first_day + timedelta(days=offset // (24 * 60))
        hour = (offset % (24 * 60)) // 60
        hourly = hourly_by_day.get(day)
        steps.append(float(hourly[hour]) * step_minutes / 60.0 if hourly is not None else 0.0)
    return steps


def temperature_adjustment(curve, target_temp, source_temps):
    """Total-load mode: how much a day at target_temp differs from the days a forecast copies (source_temps), in kWh.

    Added to a days_previous forecast built from those days, it moves the forecast with the temperature without
    double-counting the heating already in them.
    """
    if curve is None or not source_temps:
        return 0.0
    reference = float(np.mean([curve.predict_day(t) for t in source_temps]))
    return curve.predict_day(target_temp) - reference
