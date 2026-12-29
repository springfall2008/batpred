# -----------------------------------------------------------------------------
# Predbat Home Battery System
# Copyright Trefor Southwell 2026 - All Rights Reserved
# This application maybe used for personal use only and not for commercial use
# -----------------------------------------------------------------------------
# pylint: disable=consider-using-f-string
# pylint: disable=line-too-long

"""Tests for the heat-pump forecast core (heat_pump_forecast.py, #6157)."""

from datetime import date, timedelta

import numpy as np

from heat_pump_forecast import (
    BIAS_MAX,
    COLD_EXTRAPOLATION,
    HOURS_PER_DAY,
    DayRecord,
    HeatingCurve,
    curve_ready,
    day_energy,
    fit_heating_curve,
    forecast_days,
    hourly_to_steps,
    lagged_days,
    mild_day_energy,
    off_season_days,
    outage_days,
    recent_bias,
    recent_profile,
    similar_day_shape,
    temperature_adjustment,
    temperature_spread,
    usable_days,
    with_yesterday,
)

TODAY = date(2026, 12, 20)

# Heating on from 7:00 to 22:00 on every synthetic day, hot water in the 14:00 hour
HEATING_HOURS = list(range(7, 22))
HOT_WATER_HOUR = 14


def _synthetic_energy(temp, base=12.0, a=2.0, b=3.0, c=0.1):
    """The true curve of the synthetic house."""
    degree = max(0.0, base - temp)
    return a + b * degree + c * degree * degree


def _hourly_for(energy):
    """Spread a day's energy: 2 kWh of hot water at 14:00, the rest over the heating hours."""
    hourly = np.zeros(HOURS_PER_DAY)
    hot_water = min(2.0, energy)
    hourly[HOT_WATER_HOUR] += hot_water
    hourly[HEATING_HOURS] += (energy - hot_water) / len(HEATING_HOURS)
    return list(hourly)


def _synthetic_days(count=120, seed=1, noise=0.5, temp_low=-2.0, temp_high=16.0, hourly=True):
    """A synthetic house's days before TODAY: temperatures spread across a range, energy from the curve plus noise."""
    rng = np.random.default_rng(seed)
    days = []
    for n in range(count, 0, -1):
        temp = float(rng.uniform(temp_low, temp_high))
        energy = max(0.0, _synthetic_energy(temp) + float(rng.normal(0, noise)))
        days.append(DayRecord(day=TODAY - timedelta(days=n), mean_temp=temp, energy=energy, hourly=_hourly_for(energy) if hourly else None))
    return days


def _test_fit_recovers_curve():
    """The fit recovers the synthetic house's curve within tolerance across the temperature range."""
    curve = fit_heating_curve(_synthetic_days(), TODAY)
    assert curve is not None, "expected a curve"
    for temp in (-2.0, 0.0, 4.0, 8.0, 14.0):
        expected = _synthetic_energy(temp)
        assert abs(curve.predict_day(temp) - expected) < 1.5, "at {} C expected {:.1f} got {:.1f}".format(temp, expected, curve.predict_day(temp))
    assert curve.c >= 0, "squared term must not be negative"
    assert 9.0 <= curve.base <= 15.0, "balance point {} far from 12".format(curve.base)


def _test_stuck_meter_days_left_out():
    """A meter that stopped counting for a cold week (0 kWh a day) neither drags the curve down nor the bias."""
    days = _synthetic_days(noise=0.0)
    clean = fit_heating_curve(days, TODAY)
    stuck = [DayRecord(day=d.day, mean_temp=d.mean_temp, energy=0.0, hourly=[0.0] * HOURS_PER_DAY) if d.day >= TODAY - timedelta(days=10) and d.mean_temp < 10.0 else d for d in days]
    stuck_days = sum(1 for d in stuck if d.energy == 0.0 and d.mean_temp < 10.0)
    assert stuck_days >= 3, "the synthetic week should have some cold stuck days"
    curve = fit_heating_curve(stuck, TODAY)
    lost = sum(1 for d in stuck if d.day in outage_days(stuck))
    assert lost >= stuck_days, "every stuck day should be lost, with the part-recorded days beside them"
    assert curve.days == clean.days - lost, "stuck days should not be fitted ({} vs {} - {})".format(curve.days, clean.days, lost)
    assert abs(curve.predict_day(0.0) - clean.predict_day(0.0)) < 0.5
    assert abs(recent_bias(curve, stuck, TODAY) - 1.0) < 0.05, "stuck days should not pull the bias down"
    # A genuinely idle warm day (summer, hot water every few days) is kept
    assert DayRecord(day=TODAY, mean_temp=18.0, energy=0.0).plausible()
    assert not DayRecord(day=TODAY, mean_temp=5.0, energy=0.0).plausible()


def _test_outliers_left_out():
    """A catch-up spike and a half-working day are left out of the refit; cold days above the curve are kept."""
    days = _synthetic_days(noise=0.0)
    spike_day, low_day = days[-20].day, days[-30].day
    faulty = []
    for d in days:
        if d.day == spike_day:
            faulty.append(DayRecord(day=d.day, mean_temp=4.0, energy=_synthetic_energy(4.0) * 3.0))
        elif d.day == low_day:
            faulty.append(DayRecord(day=d.day, mean_temp=2.0, energy=_synthetic_energy(2.0) * 0.3))
        else:
            faulty.append(d)
    # A cold, windy day 30% above the curve is real and must stay in
    windy_day = days[-40].day
    faulty = [DayRecord(day=d.day, mean_temp=-1.0, energy=_synthetic_energy(-1.0) * 1.3) if d.day == windy_day else d for d in faulty]
    curve = fit_heating_curve(faulty, TODAY)
    assert set(curve.outliers) == {spike_day, low_day}, "expected the spike and the low day as outliers, got {}".format(curve.outliers)
    assert abs(curve.predict_day(4.0) - _synthetic_energy(4.0)) < 1.5


def _test_same_season_last_year_counts():
    """A day from the same time last year gets weight, so a winter-only behaviour last December shapes this December."""
    import heat_pump_forecast as hpf

    today = date(2026, 12, 20)
    # This autumn: mild days with the heating off. Last December: mild days with it on.
    days = []
    for n in range(1, 60):
        day = today - timedelta(days=n)
        temp = 4.0 + (n % 10)
        days.append(DayRecord(day=day, mean_temp=temp, energy=max(0.5, 3.0 * (11.0 - temp)) if temp < 9.5 else 0.5))
    for n in range(350, 380):
        day = today - timedelta(days=n)
        temp = 4.0 + (n % 10)
        days.append(DayRecord(day=day, mean_temp=temp, energy=max(0.5, 3.0 * (14.0 - temp))))
    saved = hpf.SEASON_WEIGHT
    try:
        hpf.SEASON_WEIGHT = 0.0
        without = fit_heating_curve(days, today).predict_day(11.0)
        hpf.SEASON_WEIGHT = 1.0
        with_season = fit_heating_curve(days, today).predict_day(11.0)
    finally:
        hpf.SEASON_WEIGHT = saved
    assert with_season > without + 1.0, "last December's mild days should lift the mild end ({} against {})".format(with_season, without)


def _test_zero_day_where_heating_expected_is_stuck():
    """A day of exactly nothing where the first fit expects heating is left out even when it is mild."""
    days = _synthetic_days(noise=0.0)
    mild = [d for d in days if 9.0 < d.mean_temp < 11.0][-1]
    zeroed = [DayRecord(day=d.day, mean_temp=d.mean_temp, energy=0.0) if d.day == mild.day else d for d in days]
    curve = fit_heating_curve(zeroed, TODAY)
    if _synthetic_energy(mild.mean_temp) >= 2.0:
        assert mild.day in curve.outliers, "a 0 kWh day where {:.1f} kWh was expected should be left out".format(_synthetic_energy(mild.mean_temp))


def _test_not_ready_too_few_days():
    """With fewer than 14 usable days there is no curve."""
    days = _synthetic_days(count=13)
    assert not curve_ready(days, TODAY)
    assert fit_heating_curve(days, TODAY) is None


def _test_not_ready_narrow_temperature_span():
    """Days that all share nearly the same temperature are not enough to fit."""
    days = _synthetic_days(count=60, temp_low=8.0, temp_high=11.0)
    assert not curve_ready(days, TODAY)
    assert fit_heating_curve(days, TODAY) is None


def _test_meter_outage_days_skipped():
    """Days with no reading (an outage) are left out rather than read as zero."""
    days = _synthetic_days()
    for record in days[-20:-10]:
        record.energy = None
        record.hourly = None
    curve = fit_heating_curve(days, TODAY)
    assert curve is not None
    assert curve.days == len(days) - 10
    assert abs(curve.predict_day(2.0) - _synthetic_energy(2.0)) < 1.5


def _test_future_days_ignored():
    """Days on or after today never feed the fit."""
    days = _synthetic_days()
    days.append(DayRecord(day=TODAY, mean_temp=0.0, energy=500.0))
    days.append(DayRecord(day=TODAY + timedelta(days=1), mean_temp=0.0, energy=500.0))
    curve = fit_heating_curve(days, TODAY)
    assert curve.energy_max < 100.0


def _test_warm_only_history_not_ready():
    """A summer history with no heating days gives no curve, and the forecast stays on the recent profile."""
    rng = np.random.default_rng(3)
    days = []
    for n in range(40, 0, -1):
        energy = float(1.5 + rng.normal(0, 0.1))
        days.append(DayRecord(day=TODAY - timedelta(days=n), mean_temp=float(rng.uniform(19.0, 27.0)), energy=energy, hourly=_hourly_for(energy)))
    assert not curve_ready(days, TODAY)
    forecast, curve = forecast_days(days, TODAY, [(TODAY, -5.0)])
    assert curve is None
    assert abs(forecast[TODAY].sum() - 1.5) < 0.3


def _test_flat_when_no_temperature_response():
    """A house whose load does not change with temperature fits a flat line, capped in the cold, not a rising curve."""
    rng = np.random.default_rng(4)
    days = [DayRecord(day=TODAY - timedelta(days=n), mean_temp=float(rng.uniform(2.0, 16.0)), energy=float(10.0 + rng.normal(0, 0.2))) for n in range(60, 0, -1)]
    curve = fit_heating_curve(days, TODAY)
    assert curve is not None
    assert abs(curve.predict_day(2.0) - curve.predict_day(14.0)) < 1.0
    assert curve.predict_day(-10.0) == curve.raw(curve.temp_min - COLD_EXTRAPOLATION)


def _test_cold_limit():
    """The curve is followed to COLD_EXTRAPOLATION degrees below the coldest day seen, then held flat."""
    curve = HeatingCurve(base=12.0, a=2.0, b=3.0, c=0.5, days=100, temp_min=0.0, temp_max=16.0, energy_max=50.0, rmse=1.0)
    # Inside the seen range, and down to the limit, the curve applies
    assert curve.predict_day(2.0) == curve.raw(2.0)
    assert curve.predict_day(-COLD_EXTRAPOLATION) == curve.raw(-COLD_EXTRAPOLATION)
    assert curve.predict_day(-3.0) > curve.predict_day(0.0)
    # Below it the forecast is held flat
    assert curve.predict_day(-20.0) == curve.raw(-COLD_EXTRAPOLATION)


def _test_recent_bias():
    """Days using more than the curve says scale the forecast up by half the difference, within limits; too few days, none."""
    curve = HeatingCurve(base=12.0, a=10.0, b=0.0, c=0.0, days=100, temp_min=-5.0, temp_max=20.0, energy_max=60.0, rmse=1.0)
    recent = [DayRecord(day=TODAY - timedelta(days=n), mean_temp=5.0, energy=12.0) for n in range(1, 8)]
    assert abs(recent_bias(curve, recent, TODAY) - 1.1) < 1e-9, "20% over the curve should scale by 1.1"
    much_higher = [DayRecord(day=d.day, mean_temp=5.0, energy=40.0) for d in recent]
    assert recent_bias(curve, much_higher, TODAY) == BIAS_MAX
    assert recent_bias(curve, recent[:2], TODAY) == 1.0, "two days are too few"
    older = [DayRecord(day=TODAY - timedelta(days=n), mean_temp=5.0, energy=12.0) for n in range(8, 20)]
    assert recent_bias(curve, older, TODAY) == 1.0, "only the last 7 days count"
    assert recent_bias(None, recent, TODAY) == 1.0


def _test_forecast_follows_recent_change():
    """After a change that adds 30% (a higher flow temperature), the forecast moves up straight away through the bias."""
    days = _synthetic_days(noise=0.0)
    changed = [DayRecord(day=d.day, mean_temp=d.mean_temp, energy=d.energy * (1.3 if d.day >= TODAY - timedelta(days=7) else 1.0), hourly=d.hourly) for d in days]
    forecast, curve = forecast_days(changed, TODAY, [(TODAY, 4.0)])
    assert curve.bias > 1.05, "the bias should pick up the change, got {}".format(curve.bias)
    felt = with_yesterday({d.day: d.mean_temp for d in days}, TODAY, 4.0)
    assert abs(forecast[TODAY].sum() - curve.predict_day(felt) * curve.bias) < 1e-6


def _test_recent_days_weigh_more():
    """After a step change in the house (higher setpoint), the fit follows the recent days."""
    days = _synthetic_days(count=200)
    for record in days[-30:]:
        record.energy *= 1.3
    curve = fit_heating_curve(days, TODAY)
    old_level = _synthetic_energy(3.0)
    assert curve.predict_day(3.0) > old_level * 1.1, "fit should lean towards the recent, higher days"


def _test_similar_day_shape():
    """The shape comes from days of similar temperature: cold days heat all day, mild days only in the evening."""
    days = []
    for n in range(1, 21):
        cold = n % 2 == 0
        hourly = [1.0] * HOURS_PER_DAY if cold else [0.0] * 18 + [2.0] * 6
        days.append(DayRecord(day=TODAY - timedelta(days=n), mean_temp=0.0 if cold else 12.0, energy=float(sum(hourly)), hourly=hourly))
    cold_shape = similar_day_shape(days, TODAY, 0.0)
    mild_shape = similar_day_shape(days, TODAY, 12.0)
    assert abs(cold_shape.sum() - 1.0) < 1e-9 and abs(mild_shape.sum() - 1.0) < 1e-9
    assert cold_shape[3] > 0.03, "a cold day should carry overnight heating"
    assert mild_shape[3] < 0.001, "a mild day should not"


def _test_shape_flat_without_hourly():
    """With no hourly history the shape is flat."""
    shape = similar_day_shape(_synthetic_days(hourly=False), TODAY, 5.0)
    assert np.allclose(shape, 1.0 / HOURS_PER_DAY)


def _test_fallback_before_ready():
    """Before the curve is ready the forecast is the recent average profile, never a gap."""
    days = _synthetic_days(count=10)
    forecast, curve = forecast_days(days, TODAY, [(TODAY, 0.0), (TODAY + timedelta(days=1), 0.0)])
    assert curve is None
    expected = recent_profile(days, TODAY)
    assert np.allclose(forecast[TODAY], expected)
    assert forecast[TODAY].sum() > 0


def _test_forecast_follows_temperature():
    """A colder forecast day gets more energy, spread by the shape, with hot water at 14:00."""
    days = _synthetic_days()
    forecast, curve = forecast_days(days, TODAY, [(TODAY, 10.0), (TODAY + timedelta(days=1), 0.0)])
    assert curve is not None
    mild, cold = forecast[TODAY], forecast[TODAY + timedelta(days=1)]
    assert cold.sum() > mild.sum() + 10.0
    assert abs(cold.sum() - curve.predict_day(0.85 * 0.0 + 0.15 * 10.0) * curve.bias) < 1e-6, "part of the temperature is the day before's"
    assert mild[3] < 1e-6, "no heating at 03:00 in the synthetic house"


def _test_temperature_spread():
    """Part of the day moves to the colder heating hours; hours the heat pump does not run, and the total, are kept."""
    shape = np.zeros(HOURS_PER_DAY)
    shape[HEATING_HOURS] = 1.0
    shape /= shape.sum()
    temps = [10.0] * 16 + [2.0] * 8  # mild until 16:00, cold in the evening
    spread = temperature_spread(shape, 12.0, temps)
    assert abs(spread.sum() - 1.0) < 1e-9
    assert spread[18] > shape[18] and spread[10] < shape[10], "the cold evening should gain at the mild morning's expense"
    assert spread[3] == 0.0, "no energy goes into an hour the heat pump does not run"
    assert np.allclose(temperature_spread(shape, 12.0, None), shape), "no hourly temperatures leaves the shape as it is"
    assert np.allclose(temperature_spread(shape, 12.0, temps[:-1] + [None]), shape), "a missing hour leaves the shape as it is"
    assert np.allclose(temperature_spread(shape, 12.0, [15.0] * HOURS_PER_DAY), shape), "no heating need in any hour leaves the shape as it is"


def _test_temperature_spread_keeps_regular_peak():
    """A hot water peak at the same hour most days stays in that hour, while the heating around it still follows the temperature."""
    shape = np.zeros(HOURS_PER_DAY)
    shape[HEATING_HOURS] = 1.0
    shape[14] = 3.0
    shape /= shape.sum()
    usual = shape[13]
    spread = temperature_spread(shape, 12.0, [6.0] * HOURS_PER_DAY)
    assert abs(spread.sum() - 1.0) < 1e-9
    assert spread[14] - spread[13] > 1.7 * usual, "at an even temperature the peak should keep nearly all of its height, got {:.2f} of a usual hour".format((spread[14] - spread[13]) / usual)
    spread = temperature_spread(shape, 12.0, [10.0] * 16 + [2.0] * 8)
    assert abs(spread.sum() - 1.0) < 1e-9
    assert spread[14] > 2.0 * usual, "a cold evening should not take the hot water peak away, got {:.2f} of a usual hour".format(spread[14] / usual)
    assert spread[18] > shape[18] and spread[10] < shape[10], "the heating should still move to the cold evening"
    assert spread[3] == 0.0, "no energy goes into an hour the heat pump does not run"


def _test_forecast_spreads_by_hourly_temperature():
    """With hourly temperatures the day's total is unchanged but more of it falls in the cold evening."""
    days = _synthetic_days()
    temps = [9.0] * 16 + [1.0] * 8
    plain, curve = forecast_days(days, TODAY, [(TODAY, 5.0)])
    spread, _ = forecast_days(days, TODAY, [(TODAY, 5.0, temps)])
    assert curve is not None
    assert abs(plain[TODAY].sum() - spread[TODAY].sum()) < 1e-6
    assert spread[TODAY][16:22].sum() > plain[TODAY][16:22].sum() + 0.5


def _test_outage_drops_mild_zero_and_part_days():
    """In an outage the zero on a mild day and the part-recorded days either side go too; a lone zero on a mild day stays."""
    day = date(2026, 12, 9)
    energies = [(9.0, 10.0), (10.6, 1.8), (10.5, 0.0), (3.2, 0.0), None, (12.3, 0.0), (6.5, 6.4), (8.5, 12.9)]
    days = [DayRecord(day + timedelta(days=n), *value) for n, value in enumerate(energies) if value]
    assert outage_days(days) == {day + timedelta(days=n) for n in range(1, 7)}, "got {}".format(sorted(outage_days(days)))
    assert [d.day for d in usable_days(days, TODAY)] == [day, day + timedelta(days=7)]
    lone = [DayRecord(day, 13.0, 2.0), DayRecord(day + timedelta(days=1), 14.0, 0.0), DayRecord(day + timedelta(days=2), 13.0, 2.0)]
    assert not outage_days(lone), "a zero on a mild day with no stuck day beside it may be genuine"


def _season_days(heating_on_from):
    """A year-end house that uses 1 kWh a day until its heating goes on, then 1 + 1.5 kWh a degree below 16 C."""
    days = []
    for ago in range(110, 0, -1):
        temp = 6.0 + 12.0 * ago / 110 + 3.0 * np.sin(ago * 1.3)
        energy = 1.0 + (1.5 * max(0.0, 16.0 - temp) if ago <= heating_on_from else 0.0)
        days.append(DayRecord(TODAY - timedelta(days=ago), float(temp), float(energy)))
    return days


def _test_off_season_days_left_out_once_heating_is_on():
    """Days before the heating went on don't drag the mild end down, and still count while it is off."""
    days = _season_days(heating_on_from=60)
    off = off_season_days(usable_days(days, TODAY), TODAY)
    assert off and all(day < TODAY - timedelta(days=60) for day in off), "only days before the heating went on are off-season"
    curve = fit_heating_curve(days, TODAY)
    assert set(curve.off_season) == off
    assert abs(curve.predict_day(12.0) - 7.0) < 0.7, "12 C should take about 7 kWh with the heating on, got {:.1f}".format(curve.predict_day(12.0))
    still_off = _season_days(heating_on_from=0)
    assert not off_season_days(usable_days(still_off, TODAY), TODAY), "while the heating is off every day counts"


def _test_mild_days_level_off_while_heating_is_on():
    """A heat pump that ticks over at 7 kWh on mild heating days is forecast at about that, not at the curve's near-zero heating."""

    def house(days_heating):
        """The season house, but never using less than 7 kWh on a day the heating is on."""
        return [DayRecord(d.day, d.mean_temp, max(d.energy, 7.0) if (TODAY - d.day).days <= days_heating else d.energy) for d in _season_days(days_heating)]

    days = house(80)
    curve = fit_heating_curve(days, TODAY)
    curve.bias = recent_bias(curve, days, TODAY)
    mild, cold = curve.base - 2.0, curve.base - 9.0
    similar = mild_day_energy(days, TODAY, mild)
    assert 6.0 <= similar <= 8.5, "similar days used about 7 kWh, apart from a few just before the heating went on, got {}".format(similar)
    assert abs(day_energy(curve, days, TODAY, mild) - similar) < 1e-9, "a mild day should follow the similar days"
    assert abs(day_energy(curve, days, TODAY, cold) - curve.predict_day(cold) * curve.bias) < 1e-9, "a cold day should follow the curve"
    halfway = curve.base - 5.5
    low, high = sorted([curve.predict_day(halfway) * curve.bias, mild_day_energy(days, TODAY, halfway)])
    assert low <= day_energy(curve, days, TODAY, halfway) <= high, "in between it should blend the two"
    assert mild_day_energy(days, TODAY, 40.0) is None, "with no similar days there is nothing to average"
    off = _season_days(heating_on_from=0)
    assert mild_day_energy(off, TODAY, 12.0) is None, "while the heating is off the curve is used"


def _test_yesterdays_temperature_counts():
    """The same day is forecast higher after a cold day than after a mild one, and a missing day before leaves it alone."""
    days = _synthetic_days()
    yesterday = TODAY - timedelta(days=1)
    totals = {}
    for before in (0.0, 12.0):
        history = [DayRecord(d.day, before, _synthetic_energy(before), d.hourly) if d.day == yesterday else d for d in days]
        forecast, _ = forecast_days(history, TODAY, [(TODAY, 5.0), (TODAY + timedelta(days=1), 5.0)])
        totals[before] = [float(forecast[day].sum()) for day in sorted(forecast)]
    assert totals[0.0][0] > totals[12.0][0] + 1.0, "a cold day before should raise the forecast, got {}".format(totals)
    mixed = lagged_days([DayRecord(TODAY, 10.0, 5.0), DayRecord(TODAY + timedelta(days=1), 0.0, 5.0), DayRecord(TODAY + timedelta(days=3), 4.0, 5.0)])
    assert [round(d.mean_temp, 2) for d in mixed] == [10.0, 1.5, 4.0], "got {}".format([d.mean_temp for d in mixed])


def _test_hourly_to_steps_skips_elapsed():
    """Steps start at the run time, so energy already used today is not forecast again."""
    hourly = {TODAY: np.arange(HOURS_PER_DAY, dtype=float), TODAY + timedelta(days=1): np.ones(HOURS_PER_DAY)}
    steps = hourly_to_steps(hourly, TODAY, start_minute=14 * 60 + 30, horizon_minutes=24 * 60, step_minutes=5)
    assert len(steps) == 24 * 12
    assert abs(steps[0] - 14 * 5 / 60.0) < 1e-9, "first step is in the 14:00 hour"
    remaining_today = 14 * 0.5 + sum(range(15, 24))
    assert abs(sum(steps) - (remaining_today + 14.5)) < 1e-9


def _test_hourly_to_steps_missing_day_zero():
    """A day with no forecast contributes nothing rather than failing."""
    steps = hourly_to_steps({}, TODAY, 0, 60, 30)
    assert steps == [0.0, 0.0]


def _test_temperature_adjustment():
    """Total-load mode: a day colder than the days copied adds energy, a warmer one removes it, a match adds none."""
    curve = HeatingCurve(base=12.0, a=10.0, b=3.0, c=0.0, days=100, temp_min=-5.0, temp_max=20.0, energy_max=60.0, rmse=1.0)
    assert abs(temperature_adjustment(curve, 2.0, [8.0, 8.0]) - 18.0) < 1e-9
    assert abs(temperature_adjustment(curve, 8.0, [2.0]) + 18.0) < 1e-9
    assert temperature_adjustment(curve, 5.0, [5.0]) == 0.0
    assert temperature_adjustment(None, 2.0, [8.0]) == 0.0
    assert temperature_adjustment(curve, 2.0, []) == 0.0


def run_heat_pump_forecast_tests(my_predbat=None):
    """Run the heat-pump forecast core tests, returning a failure count."""
    failed = 0
    for test in (
        _test_fit_recovers_curve,
        _test_not_ready_too_few_days,
        _test_not_ready_narrow_temperature_span,
        _test_meter_outage_days_skipped,
        _test_future_days_ignored,
        _test_warm_only_history_not_ready,
        _test_flat_when_no_temperature_response,
        _test_cold_limit,
        _test_stuck_meter_days_left_out,
        _test_outliers_left_out,
        _test_same_season_last_year_counts,
        _test_zero_day_where_heating_expected_is_stuck,
        _test_recent_bias,
        _test_forecast_follows_recent_change,
        _test_recent_days_weigh_more,
        _test_similar_day_shape,
        _test_shape_flat_without_hourly,
        _test_fallback_before_ready,
        _test_forecast_follows_temperature,
        _test_outage_drops_mild_zero_and_part_days,
        _test_off_season_days_left_out_once_heating_is_on,
        _test_mild_days_level_off_while_heating_is_on,
        _test_yesterdays_temperature_counts,
        _test_temperature_spread,
        _test_temperature_spread_keeps_regular_peak,
        _test_forecast_spreads_by_hourly_temperature,
        _test_hourly_to_steps_skips_elapsed,
        _test_hourly_to_steps_missing_day_zero,
        _test_temperature_adjustment,
    ):
        print("  Running {}...".format(test.__name__), end=" ")
        try:
            test()
            print("PASS")
        except Exception as error:  # pylint: disable=broad-except
            print("FAIL: {}".format(error))
            failed += 1
    return failed
