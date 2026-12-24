# -----------------------------------------------------------------------------
# Predbat Home Battery System
# Copyright Trefor Southwell 2026 - All Rights Reserved
# This application maybe used for personal use only and not for commercial use
# -----------------------------------------------------------------------------
# fmt off
# pylint: disable=consider-using-f-string
# pylint: disable=line-too-long

"""
Battery thermal model: a forecast of the battery temperature from the outdoor temperature forecast and the planned battery power.

The battery is treated as one thermal mass that cools or warms towards the outdoor temperature and is warmed by its own
charging and discharging:

    dT/dt = (ambient - T) / tau + heat_rate * |battery power|

tau (hours) and heat_rate (degrees C per hour per kW) are fitted per install by least squares on one step ahead changes in
the battery temperature history (GH#5919). tau comes from the idle periods and heat_rate from the charging and discharging,
so the two are fitted separately. There is deliberately no offset or partial coupling to the outdoor temperature: over the
narrow range of outdoor temperatures seen in a week, those trade against each other and against heat_rate and extrapolate
badly into colder weather. A battery that the outdoor temperature does not fully reach (a garage or a heated room) fits a
long tau instead; it is forecast too cold, which errs towards a lower charge rate, and only matters if it gets cold.

Series follow Predbat's minute conventions: history is keyed by minutes ago (0 is now) and forecasts by minutes ahead.
"""

import math
from datetime import timedelta

from const import BATTERY_TEMPERATURE_HISTORY_DAYS, MINUTE_WATT, PREDICT_STEP, TIME_FORMAT
from heating_load import temperature_feed_wanted
from utils import average_temperature_minutes, battery_temperature_entities, dp1, minute_data, str2time

# Bounds for a fitted model to be believed: outside them the fit is taken to be noise or a sensor fault
THERMAL_TAU_HOURS_MIN = 0.5
THERMAL_TAU_HOURS_MAX = 200.0
THERMAL_HEAT_RATE_MAX = 5.0
# The number of fitted parameters: dt / tau and heat_rate * dt
THERMAL_PARAMETERS = 2
# The fit needs at least a day of complete steps
THERMAL_MIN_SAMPLES_MINUTES = 24 * 60
# tau is fitted on idle steps: battery power under THERMAL_IDLE_POWER kW in the step and for THERMAL_IDLE_SETTLE_MINUTES before
# it, so the heat of charging has spread through the battery; the heat rate is then fitted on the steps with power, tau held.
# Fitted together, the steps around charging (when the sensor lags the heat) pull tau long and the heat rate down: on a week
# of one install's history tau came out 9.8 hours together and 8.0 hours apart, and the separate fit forecast 4 to 8 hours
# ahead with 35 to 40% less error (GH#5919). With less than THERMAL_MIN_IDLE_MINUTES of idle steps both are fitted together.
# A 60 minute settle forecast best there; 30 was close, 0 and 120 worse
THERMAL_IDLE_POWER = 0.1
THERMAL_IDLE_SETTLE_MINUTES = 60
THERMAL_MIN_IDLE_MINUTES = 6 * 60
# The two groups of steps whose sums are kept apart from the totals for the two stage fit
THERMAL_GROUPS = ("idle", "active")
# The forecast is held within the range a battery temperature sensor can sensibly report
# A step whose temperature moves faster than this (°C per minute, 2 °C in 5 minutes; charging warmed a battery 7.3 °C in an hour)
# is a sensor glitch, not heat, and is left out of the fit
THERMAL_MAX_CHANGE_PER_MINUTE = 0.4
THERMAL_TEMPERATURE_MIN = -30.0
THERMAL_TEMPERATURE_MAX = 60.0
# Battery thermal model (GH#5919): its least squares sums are kept in storage under BATTERY_THERMAL_STORE_KEY and grow each cycle,
# halving every BATTERY_THERMAL_HALF_LIFE_DAYS; an empty store is seeded from BATTERY_THERMAL_FIT_DAYS of history (retried hourly, backing off to daily)
BATTERY_THERMAL_STORE_KEY = "battery_thermal"
BATTERY_THERMAL_FIT_DAYS = 7
BATTERY_THERMAL_RETRY_MINUTES = 60
BATTERY_THERMAL_HALF_LIFE_DAYS = 30
BATTERY_THERMAL_SAVE_MINUTES = 60
# Each cycle only adds the steps that ended at least this long ago: the newest readings reach the in-memory histories late
# (the history cache refreshes every few minutes and Predbat writes soc_kw_h0 once a cycle), so a step counted at once reads
# flat at its end and its real change lands in the next step, which has already been counted. Over a week of one install
# that lost most of the charging steps' power and drifted tau from 9 to 19 hours (GH#5919)
BATTERY_THERMAL_SETTLE_MINUTES = 15
# A store that never reads back is only treated as empty after this many cycles over this many minutes, as for the rate grids
BATTERY_THERMAL_LOAD_ATTEMPTS = 3
BATTERY_THERMAL_LOAD_WAIT_MINUTES = 10
# The per-cycle forecast log line covers this many hours ahead
BATTERY_THERMAL_LOG_HOURS = 24


def solve_linear(matrix, vector):
    """
    Solve a square linear system by Gaussian elimination with partial pivoting.

    Args:
        matrix: n rows of n floats
        vector: n floats

    Returns:
        The solution as a list of n floats, or None when the system is singular
    """
    size = len(vector)
    rows = [list(matrix[i]) + [vector[i]] for i in range(size)]
    for col in range(size):
        pivot = max(range(col, size), key=lambda r: abs(rows[r][col]))
        if abs(rows[pivot][col]) < 1e-12:
            return None
        rows[col], rows[pivot] = rows[pivot], rows[col]
        for r in range(col + 1, size):
            factor = rows[r][col] / rows[col][col]
            for c in range(col, size + 1):
                rows[r][c] -= factor * rows[col][c]
    solution = [0.0] * size
    for r in range(size - 1, -1, -1):
        total = rows[r][size] - sum(rows[r][c] * solution[c] for c in range(r + 1, size))
        solution[r] = total / rows[r][r]
    return solution


def battery_power_from_soc(soc_kwh, history_minutes, step, newest_minute=None):
    """
    Average battery power over each step, from the battery level history.

    Args:
        soc_kwh: battery level in kWh keyed by minutes ago
        history_minutes: how far back to go
        step: step length in minutes
        newest_minute: the start of the newest step, in minutes ago (default one step ago); the steps are on its grid

    Returns:
        The magnitude of the battery power in kW over the step that starts at each minute ago, keyed by that minute.
        Steps where either end is missing are left out.
    """
    power = {}
    for minute in range(newest_minute or step, history_minutes + 1, step):
        start = soc_kwh.get(minute)
        end = soc_kwh.get(minute - step)
        if start is None or end is None:
            continue
        power[minute] = abs(end - start) * 60.0 / step
    return power


def ambient_from_results(results, now_utc, minutes_back, minutes_forward, step):
    """
    Turn a temperature sensor's results attribute (timestamp to degrees C, usually hourly) into step series.

    Values between two points are interpolated linearly; minutes outside the points are left out.

    Args:
        results: dict of timestamp string to temperature
        now_utc: the time minute 0 refers to
        minutes_back: how far into the past to fill
        minutes_forward: how far into the future to fill
        step: step length in minutes

    Returns:
        (past, future): past keyed by minutes ago, future keyed by minutes ahead
    """
    points = []
    for key, value in (results or {}).items():
        try:
            points.append((str2time(key), float(value)))
        except (ValueError, TypeError):
            continue
    points.sort(key=lambda point: point[0])
    past = {}
    future = {}
    if len(points) < 2:
        return past, future

    def value_at(when):
        """Linear interpolation at a datetime, None outside the points."""
        if when < points[0][0] or when > points[-1][0]:
            return None
        low, high = 0, len(points) - 1
        while high - low > 1:
            middle = (low + high) // 2
            if points[middle][0] <= when:
                low = middle
            else:
                high = middle
        (time_low, temp_low), (time_high, temp_high) = points[low], points[high]
        span = (time_high - time_low).total_seconds()
        if span <= 0:
            return temp_low
        fraction = (when - time_low).total_seconds() / span
        return temp_low + (temp_high - temp_low) * min(max(fraction, 0.0), 1.0)

    for minute in range(0, minutes_back + 1, step):
        value = value_at(now_utc - timedelta(minutes=minute))
        if value is not None:
            past[minute] = value
    for minute in range(0, minutes_forward + 1, step):
        value = value_at(now_utc + timedelta(minutes=minute))
        if value is not None:
            future[minute] = value
    return past, future


def plan_power_minutes(power_by_stamp, now_utc, forecast_minutes, step):
    """
    Turn a plan's battery power (timestamp string to kW) into its magnitude by minutes ahead of now.

    Each minute takes the latest plan step at or before it, so a plan made a cycle ago still lines up.

    Args:
        power_by_stamp: dict of timestamp string to battery power in kW (positive discharging, negative charging)
        now_utc: the time minute 0 refers to
        forecast_minutes: how far ahead to fill
        step: step length in minutes

    Returns:
        The magnitude of the planned battery power in kW keyed by minutes ahead; minutes the plan does not cover are left out
    """
    points = []
    for key, value in (power_by_stamp or {}).items():
        try:
            points.append((str2time(key), abs(float(value))))
        except (ValueError, TypeError):
            continue
    points.sort(key=lambda point: point[0])
    power = {}
    if not points:
        return power
    index = 0
    plan_step = timedelta(minutes=step)
    for minute in range(0, forecast_minutes, step):
        when = now_utc + timedelta(minutes=minute)
        if when < points[0][0] or when >= points[-1][0] + plan_step:
            continue
        while index + 1 < len(points) and points[index + 1][0] <= when:
            index += 1
        power[minute] = points[index][1]
    return power


def thermal_sums():
    """Empty least squares sums of the thermal model: xtx (2x2), xty (2), yty and weight (the number of steps, decayed)."""
    size = THERMAL_PARAMETERS
    return {"xtx": [[0.0] * size for _ in range(size)], "xty": [0.0] * size, "yty": 0.0, "weight": 0.0}


def thermal_sums_add(sums, x, y):
    """Add one step's regressors x and change y to sums, in place."""
    size = THERMAL_PARAMETERS
    sums["weight"] += 1.0
    sums["yty"] += y * y
    for i in range(size):
        sums["xty"][i] += x[i] * y
        for j in range(size):
            sums["xtx"][i][j] += x[i] * x[j]


def thermal_sums_merge(stored, new, decay):
    """New sums added to stored ones scaled by decay; both are left unchanged."""
    size = THERMAL_PARAMETERS
    return {
        "xtx": [[stored["xtx"][i][j] * decay + new["xtx"][i][j] for j in range(size)] for i in range(size)],
        "xty": [stored["xty"][i] * decay + new["xty"][i] for i in range(size)],
        "yty": stored["yty"] * decay + new["yty"],
        "weight": stored["weight"] * decay + new["weight"],
    }


def thermal_step_group(power, minute, step):
    """
    Which group of the two stage fit the step starting at minute ago belongs to.

    Returns:
        "active" with power, "idle" with none in the step or the THERMAL_IDLE_SETTLE_MINUTES before it, otherwise None
        (just after power, or with part of that power history missing)
    """
    if power[minute] > THERMAL_IDLE_POWER:
        return "active"
    for earlier in range(minute + step, minute + THERMAL_IDLE_SETTLE_MINUTES + 1, step):
        value = power.get(earlier)
        if value is None or not math.isfinite(value) or value > THERMAL_IDLE_POWER:
            return None
    return "idle"


def thermal_statistics(temperature, power, ambient, history_minutes, step, newest_minute=None, max_power=None):
    """
    Least squares statistics of the thermal model over history: what thermal_fit_statistics() solves.

    The model, stepped by dt hours, is T[n+1] - T[n] = k (A[n] - T[n]) + h |P[n]|, with k = dt / tau and h = heat_rate * dt. Keeping the sums rather than the samples lets evidence build up over months
    in a few numbers (thermal_statistics_merge) without reading months of history. The sums over every step are kept with
    those of the idle and active steps (thermal_step_group) for the two stage fit.

    Args:
        temperature: battery temperature in degrees C keyed by minutes ago
        power: magnitude of the battery power in kW over the step starting at each minute ago (battery_power_from_soc);
            a step is only idle when the power for THERMAL_IDLE_SETTLE_MINUTES before it is known too
        ambient: outdoor temperature in degrees C keyed by minutes ago
        history_minutes: the oldest step to use, in minutes ago
        step: step length in minutes
        newest_minute: the newest step to use, in minutes ago (default one step ago, the newest complete step)
        max_power: the most power in kW the battery can move; a step showing more is a glitch and left out (None: no limit)

    Returns:
        thermal_sums() of every step, with samples (steps added) and a thermal_sums() of each of THERMAL_GROUPS
    """
    stats = thermal_sums()
    groups = {name: thermal_sums() for name in THERMAL_GROUPS}
    for minute in range(newest_minute or step, history_minutes + 1, step):
        temp_now = temperature.get(minute)
        temp_next = temperature.get(minute - step)
        ambient_now = ambient.get(minute)
        power_now = power.get(minute)
        if temp_now is None or temp_next is None or ambient_now is None or power_now is None:
            continue
        if not all(math.isfinite(value) for value in (temp_now, temp_next, ambient_now, power_now)):
            continue
        # One glitch would dominate the sums and stay in the stored evidence for months, so implausible steps are left out:
        # a jump no heat explains (which also catches a missing reading reported as 0 by a warmer battery, while a real
        # reading at freezing is kept) or more power than the battery has
        if abs(temp_next - temp_now) > THERMAL_MAX_CHANGE_PER_MINUTE * step:
            continue
        if max_power is not None and power_now > max_power:
            continue
        x = (ambient_now - temp_now, power_now)
        y = temp_next - temp_now
        thermal_sums_add(stats, x, y)
        group = thermal_step_group(power, minute, step)
        if group:
            thermal_sums_add(groups[group], x, y)
    stats["samples"] = int(stats["weight"])
    stats.update(groups)
    return stats


def thermal_statistics_merge(stored, new, decay):
    """
    Add new statistics to stored ones, the stored evidence first scaled by decay (0 to 1) for its age.

    Args:
        stored: thermal_statistics() result (or a merge of them), or None
        new: thermal_statistics() result
        decay: the factor the stored evidence is scaled by

    Returns:
        The merged statistics; stored and new are left unchanged
    """
    if not valid_thermal_statistics(stored):
        stored = thermal_statistics({}, {}, {}, 0, 1)
    merged = thermal_sums_merge(stored, new, decay)
    merged["samples"] = stored.get("samples", 0) + new["samples"]
    for name in THERMAL_GROUPS:
        merged[name] = thermal_sums_merge(stored[name], new[name], decay)
    return merged


def valid_thermal_sums(sums):
    """True when sums has the shape thermal_sums() returns, with finite values."""
    size = THERMAL_PARAMETERS
    try:
        if not (len(sums["xtx"]) == size and all(len(row) == size for row in sums["xtx"]) and len(sums["xty"]) == size and float(sums["yty"]) >= 0 and float(sums["weight"]) >= 0):
            return False
        # A NaN would stay in the merged sums for good and stop every fit
        values = [float(value) for row in sums["xtx"] for value in row] + [float(value) for value in sums["xty"]] + [float(sums["yty"]), float(sums["weight"])]
        return all(math.isfinite(value) for value in values)
    except (KeyError, TypeError, ValueError):
        return False


def valid_thermal_statistics(stats):
    """True when stats has the shape thermal_statistics() returns (as read back from storage; an older shape, without the idle and active sums, is not valid)."""
    try:
        return valid_thermal_sums(stats) and all(valid_thermal_sums(stats[name]) for name in THERMAL_GROUPS)
    except (KeyError, TypeError):
        return False


def thermal_fit_statistics(stats, step):
    """
    Solve thermal statistics for the model.

    tau comes from the idle steps and the heat rate from the active ones with tau held (see THERMAL_IDLE_SETTLE_MINUTES).
    With less than THERMAL_MIN_IDLE_MINUTES of idle evidence, or when that fit lies outside the plausible bounds (too few
    active steps to pin the heat rate, say), both are fitted on every step together instead.

    Args:
        stats: thermal_statistics() result (or a merge of them)
        step: step length in minutes the statistics were gathered at

    Returns:
        dict with tau_hours, heat_rate, samples (decayed step count, rounded) and rmse (degrees C per step over every step),
        or None when there is less than THERMAL_MIN_SAMPLES_MINUTES of evidence or no fit lies inside the plausible bounds
    """
    if not valid_thermal_statistics(stats) or stats["weight"] * step < THERMAL_MIN_SAMPLES_MINUTES:
        return None
    xtx, xty = stats["xtx"], stats["xty"]
    idle, active = stats["idle"], stats["active"]
    if idle["weight"] * step >= THERMAL_MIN_IDLE_MINUTES and idle["xtx"][0][0] > 0:
        k = idle["xty"][0] / idle["xtx"][0][0]
        h = (active["xty"][1] - k * active["xtx"][0][1]) / active["xtx"][1][1] if active["xtx"][1][1] > 0 else 0.0
        # Warming can't be negative: none was seen
        model = thermal_model_from_solution(stats, [k, max(h, 0.0)], step)
        if model:
            return model
    solution = solve_linear(xtx, xty)
    if solution is None:
        return None
    if solution[1] < 0 and xtx[0][0] > 0:
        # A slightly negative heat term (charging that happened to coincide with cooling) means none was seen, so fit
        # the time constant alone rather than dropping the model
        solution = [xty[0] / xtx[0][0], 0.0]
    return thermal_model_from_solution(stats, solution, step)


def thermal_model_from_solution(stats, solution, step):
    """
    The model for a solution [k, h] of the thermal statistics, or None when it lies outside the plausible bounds.

    Returns:
        dict with tau_hours, heat_rate, samples (decayed step count, rounded) and rmse (degrees C per step over every step)
    """
    k, h = solution
    dt_hours = step / 60.0
    if k <= 0:
        return None
    tau_hours = dt_hours / k
    heat_rate = h / dt_hours
    if not (THERMAL_TAU_HOURS_MIN <= tau_hours <= THERMAL_TAU_HOURS_MAX) or not (0 <= heat_rate <= THERMAL_HEAT_RATE_MAX):
        return None
    # Residual sum of squares from the sums: y'y - 2 s'X'y + s'X'X s
    size = THERMAL_PARAMETERS
    xtx, xty = stats["xtx"], stats["xty"]
    sum_squares = stats["yty"] - 2 * sum(solution[i] * xty[i] for i in range(size)) + sum(solution[i] * xtx[i][j] * solution[j] for i in range(size) for j in range(size))
    return {
        "tau_hours": round(tau_hours, 3),
        "heat_rate": round(heat_rate, 4),
        "samples": int(round(stats["weight"])),
        "rmse": round((max(sum_squares, 0.0) / stats["weight"]) ** 0.5, 4),
    }


def thermal_fit(temperature, power, ambient, history_minutes, step):
    """
    Fit the thermal model to one window of history (thermal_statistics then thermal_fit_statistics).

    Args:
        temperature: battery temperature in degrees C keyed by minutes ago
        power: magnitude of the battery power in kW over the step starting at each minute ago (battery_power_from_soc)
        ambient: outdoor temperature in degrees C keyed by minutes ago
        history_minutes: how far back to use
        step: step length in minutes

    Returns:
        thermal_fit_statistics() result, or None
    """
    return thermal_fit_statistics(thermal_statistics(temperature, power, ambient, history_minutes, step), step)


def thermal_forecast(current_temp, model, ambient, power, forecast_minutes, step):
    """
    Forecast the battery temperature by stepping the fitted thermal model forward.

    Args:
        current_temp: the battery temperature now, degrees C
        model: a thermal_fit result
        ambient: outdoor temperature forecast keyed by minutes ahead; a missing minute holds the last value, and before the
            first value the battery is held at its target
        power: magnitude of the planned battery power in kW keyed by minutes ahead; a missing minute counts as idle
        forecast_minutes: how far ahead to forecast
        step: step length in minutes

    Returns:
        The forecast temperature in degrees C keyed by minutes ahead, from 0 (now) in steps
    """
    dt_hours = step / 60.0
    tau_hours = model["tau_hours"]
    heat_rate = model["heat_rate"]
    temp = float(current_temp)
    ambient_last = ambient.get(0)
    forecast = {}
    for minute in range(0, forecast_minutes, step):
        forecast[minute] = round(temp, 2)
        ambient_last = ambient.get(minute, ambient_last)
        target = temp if ambient_last is None else ambient_last
        temp += dt_hours * ((target - temp) / tau_hours + heat_rate * power.get(minute, 0.0))
        temp = min(max(temp, THERMAL_TEMPERATURE_MIN), THERMAL_TEMPERATURE_MAX)
    return forecast


class BatteryThermal:
    """
    The battery thermal model's Predbat side (GH#5919): grows its evidence from the battery temperature, battery level and
    outdoor temperature histories, keeps it in storage, refits it and forecasts with it. Mixed into PredBat; the maths is in
    the functions above.
    """

    def battery_thermal_ambient(self, minutes_back, minutes_forward, step=PREDICT_STEP):
        """
        The outdoor temperature from the temperature component's sensor, past and forecast, every step minutes.

        Returns:
            (past, future): degrees C keyed by minutes ago and by minutes ahead; both empty without the sensor
        """
        results = self.get_state_wrapper("sensor." + self.prefix + "_temperature", attribute="results")
        if not isinstance(results, dict):
            return {}, {}
        return ambient_from_results(results, self.now_utc, minutes_back, minutes_forward, step)

    def battery_thermal_history(self, entity_id, days, required_unit=None):
        """
        Read one sensor's history for the thermal model fit, keyed by minutes ago.

        The minutes before the oldest record are left out (pad=False). The read is never tracked, as for the rate grid's
        scans: the history cache keeps the longest window ever asked for an entity, so a tracked week would stay cached for
        sensors the live paths read only 2 days of.
        """
        history = self.get_history_wrapper(entity_id=entity_id, days=days, required=False, tracked=False)
        if not history or not history[0]:
            return {}
        data, _ = minute_data(history[0], days, self.now_utc, "state", "last_updated", backwards=True, clean_increment=False, smoothing=False, divide_by=1.0, scale=1.0, required_unit=required_unit, pad=False)
        return data

    def battery_thermal_update(self, soc_fresh):
        """
        Grow and refit the battery thermal model (battery_thermal_refresh), guarded: the model is experimental, so a fault in
        it is logged as a warning and the cycle carries on without it rather than stopping (GH#5919).

        Args:
            soc_fresh: True when the battery level history was read this cycle
        """
        try:
            self.battery_thermal_refresh(soc_fresh)
        except Exception as e:
            self.log("Warn: Battery thermal model update failed, continuing without it: {}".format(e))

    def battery_thermal_check_config(self):
        """
        Warn when battery_temperature_outdoor is on but the thermal model has nothing to run on (GH#5919).

        The model needs the battery temperature history (battery_temperature_history) and an outdoor temperature from the
        Temperature component, which fetches as temperature_enable says or, when that is not set, while the heat pump setting
        is yes. Without either the plan quietly keeps the history look back, so say why through record_status. Repeated every
        cycle while the setting is missing, as for the other configuration warnings, so it stays on the status sensor.
        """
        if not self.battery_temperature_outdoor:
            return
        if "battery_temperature_history" not in self.args:
            reason = "battery_temperature_history is not set"
        elif not temperature_feed_wanted(self.get_arg("temperature_enable", None), self.get_arg("heat_pump", "auto")):
            reason = "the outdoor temperature forecast is off (it needs temperature_enable: true)"
        else:
            return
        message = "Warn: battery_temperature_outdoor is on but {}, so the battery temperature forecast uses the history look back".format(reason)
        self.log(message)
        self.record_status(message, had_errors=True)

    def battery_thermal_sensors(self):
        """The battery temperature sensors the thermal model is fitted on, as stored with its evidence (GH#5919)."""
        return sorted(battery_temperature_entities(self.get_arg("battery_temperature_history", indirect=False)))

    def battery_thermal_max_power(self):
        """
        The most power in kW the battery can charge or discharge at, with a margin, above which a step of the battery level
        history is a glitch (a dropped reading) rather than power, for the thermal model's fit (GH#5919).
        """
        # DC (PV) charging is not bounded by the AC charge limit, so its rate counts too. Only meaningful once
        # fetch_inverter_data() has run: before that these are reset()'s defaults (battery_thermal_refresh waits for battery_rates_fetched)
        return max(self.battery_rate_max_charge, self.battery_rate_max_charge_dc, self.battery_rate_max_discharge) * MINUTE_WATT / 1000.0 * 1.5

    def battery_thermal_load(self):
        """
        Read the thermal model's stored evidence once, until it reads back (GH#5919). A failed read is counted in
        battery_thermal_load_failures, so a store that never reads back is eventually treated as empty and saved over.

        Returns:
            The storage component, or None without one
        """
        from ha import run_async

        storage = self.components.get_component("storage") if self.components else None
        if self.battery_thermal_loaded:
            return storage
        data = None
        if storage:
            try:
                data = run_async(storage.load("predbat", BATTERY_THERMAL_STORE_KEY))
            except Exception as e:
                self.log("Warn: {}: failed to load the stored evidence: {}".format(BATTERY_THERMAL_STORE_KEY, e))
        else:
            self.battery_thermal_loaded = True
        if isinstance(data, dict):
            self.battery_thermal_loaded = True
            self.battery_thermal_load_failures = []
            stats = data.get("stats")
            last = None
            try:
                last = str2time(data.get("last"))
            except (ValueError, TypeError):
                pass
            sensors = data.get("sensors")
            if sensors is not None and sensors != self.battery_thermal_sensors():
                # Evidence from other temperature sensors would bias the fit for months: start again from these
                self.log("Info: {}: the stored evidence was fitted on {}, not {}, so the model is seeded again".format(BATTERY_THERMAL_STORE_KEY, sensors, self.battery_thermal_sensors()))
            elif valid_thermal_statistics(stats) and last is not None:
                # The stored evidence replaces any seeded in memory while the store could not be read
                self.battery_thermal_stats = stats
                self.battery_thermal_last = last
                self.battery_thermal_restored = True
        elif storage:
            # Only the first failure's time and the count up to BATTERY_THERMAL_LOAD_ATTEMPTS matter, so the list stays short
            failures = self.battery_thermal_load_failures
            if len(failures) < BATTERY_THERMAL_LOAD_ATTEMPTS:
                failures.append(self.now_utc)
            if len(failures) >= BATTERY_THERMAL_LOAD_ATTEMPTS and (self.now_utc - failures[0]) >= timedelta(minutes=BATTERY_THERMAL_LOAD_WAIT_MINUTES):
                # An empty store reads back as None too: after the wait, stop reading it every cycle and treat it as empty
                self.log("Info: {}: the stored evidence has not read back for {} cycles, treating the store as empty".format(BATTERY_THERMAL_STORE_KEY, len(failures)))
                self.battery_thermal_loaded = True
                failures.clear()
        return storage

    def battery_thermal_refresh(self, soc_fresh):
        """
        Grow the battery thermal model's evidence and refit it (GH#5919). Runs whenever battery_temperature_history is set and
        the temperature component gives an outdoor temperature, whether or not battery_temperature_outdoor is on, so the fit
        and its forecast can be judged before the plan uses them.

        The model's least squares sums (battery_thermal.thermal_statistics) are kept in storage, so the fit builds up over
        months without reading months of history. Each cycle adds the steps after the last one added that ended at least
        BATTERY_THERMAL_SETTLE_MINUTES ago (so their readings are all in), from the in-memory battery temperature and battery
        level (soc_kw_h0) histories, with the outdoor temperature from the temperature component, and scales the older
        evidence to halve every BATTERY_THERMAL_HALF_LIFE_DAYS. battery_thermal_last is the end of the last step added. With nothing stored yet the sums are
        seeded from BATTERY_THERMAL_FIT_DAYS of history, retried hourly at first and then less often, up to daily, until
        that finds data.

        As for the rate grids, an empty store and a failed read both come back as None, so a store that never reads back
        is only treated as empty (and saved over) after BATTERY_THERMAL_LOAD_ATTEMPTS cycles over BATTERY_THERMAL_LOAD_WAIT_MINUTES.

        The sums are saved every BATTERY_THERMAL_SAVE_MINUTES, and a restart skips everything since the last save, not only
        the time Predbat was down, so up to that much good evidence is dropped per restart. Saving every cycle would avoid
        that, but the storage write is not atomic, so it would risk the whole store far more often to save a sliver of
        evidence that halves every BATTERY_THERMAL_HALF_LIFE_DAYS.

        Args:
            soc_fresh: True when the battery level history was read this cycle (otherwise its minutes are a cycle out)
        """
        from ha import run_async

        if not isinstance(self.get_state_wrapper("sensor." + self.prefix + "_temperature", attribute="results"), dict):
            # No outdoor temperature (the temperature component is off): nothing to fit against, so no history is read
            self.battery_thermal_model = None
            return
        storage = self.battery_thermal_load()
        step = PREDICT_STEP
        if self.battery_thermal_stats is None:
            if not self.battery_rates_fetched:
                # fetch_sensor_data() runs before fetch_inverter_data(), so until an inverter read completes the battery rates are
                # reset()'s defaults and the glitch limit would drop every real high-power step from the seed, which is taken once
                return
            # Retried hourly at first, then less often (up to daily), so an install whose seed never finds data stops re-reading a week of history every hour
            retry_minutes = min(BATTERY_THERMAL_RETRY_MINUTES * 2 ** max(self.battery_thermal_seed_attempts - 1, 0), 24 * 60)
            if self.battery_thermal_last_seed is None or (self.now_utc - self.battery_thermal_last_seed) >= timedelta(minutes=retry_minutes):
                self.battery_thermal_last_seed = self.now_utc
                self.battery_thermal_seed_attempts += 1
                history_minutes = BATTERY_THERMAL_FIT_DAYS * 24 * 60
                # Several sensors (one per inverter) are averaged, as fetch_battery_temperature() averages the live history
                entity_ids = battery_temperature_entities(self.get_arg("battery_temperature_history", indirect=False))
                temperature = average_temperature_minutes([self.battery_thermal_history(entity_id, BATTERY_THERMAL_FIT_DAYS) for entity_id in entity_ids])
                soc_kwh = self.battery_thermal_history(self.prefix + ".soc_kw_h0", BATTERY_THERMAL_FIT_DAYS, required_unit="kWh")
                ambient, _ = self.battery_thermal_ambient(history_minutes, 0)
                # Up to the newest step whose readings are all in (BATTERY_THERMAL_SETTLE_MINUTES)
                newest = BATTERY_THERMAL_SETTLE_MINUTES + step
                power = battery_power_from_soc(soc_kwh, history_minutes, step, newest_minute=newest)
                stats = thermal_statistics(temperature, power, ambient, history_minutes, step, newest_minute=newest, max_power=self.battery_thermal_max_power())
                if stats["samples"]:
                    self.battery_thermal_stats = stats
                    # On a whole minute, as the histories are keyed by whole minutes ago, so later cycles' steps meet exactly
                    self.battery_thermal_last = self.now_utc.replace(second=0, microsecond=0) - timedelta(minutes=BATTERY_THERMAL_SETTLE_MINUTES)
                    self.battery_thermal_dirty = True
                    self.battery_thermal_seed_attempts = 0
                self.log("Battery thermal model seeded from {} steps of history ({} temperature, {} battery level and {} outdoor temperature minutes)".format(stats["samples"], len(temperature), len(soc_kwh), len(ambient) * step))
        elif soc_fresh and self.battery_thermal_last is not None:
            since = int((self.now_utc - self.battery_thermal_last).total_seconds() // 60)
            new = thermal_statistics({}, {}, {}, 0, step)
            if self.battery_thermal_restored:
                # The battery level history is Predbat's own, so it reads flat while Predbat was down and would count any
                # charging then as idle: after a restart every step up to now is skipped (only decayed)
                count = max(-(-since // step), 0)
                self.battery_thermal_restored = False
            else:
                # The steps that start where the last one added ended and end at least BATTERY_THERMAL_SETTLE_MINUTES ago,
                # by their start in whole minutes ago
                count = max(since - BATTERY_THERMAL_SETTLE_MINUTES, 0) // step
                newest = since - (count - 1) * step
                # No further back than the in-memory histories reach, with the power before the oldest step for the idle test
                # (the battery level history's oldest minute is BATTERY_TEMPERATURE_HISTORY_DAYS days less one minute ago)
                limit = BATTERY_TEMPERATURE_HISTORY_DAYS * 24 * 60 - 1 - THERMAL_IDLE_SETTLE_MINUTES - step
                oldest = since if since <= limit else newest + (limit - newest) // step * step
                if count and oldest >= newest:
                    ambient, _ = self.battery_thermal_ambient(oldest, 0, step=1)
                    power = battery_power_from_soc(self.soc_kwh_history, oldest + THERMAL_IDLE_SETTLE_MINUTES, step, newest_minute=newest)
                    new = thermal_statistics(self.battery_temperature_history, power, ambient, oldest, step, newest_minute=newest, max_power=self.battery_thermal_max_power())
            if count:
                decay = 0.5 ** (count * step / (24 * 60) / BATTERY_THERMAL_HALF_LIFE_DAYS)
                self.battery_thermal_stats = thermal_statistics_merge(self.battery_thermal_stats, new, decay)
                self.battery_thermal_last += timedelta(minutes=count * step)
                self.battery_thermal_dirty = True

        previous = self.battery_thermal_model
        self.battery_thermal_model = thermal_fit_statistics(self.battery_thermal_stats, step) if self.battery_thermal_stats else None
        model = self.battery_thermal_model
        if model and previous is None:
            self.log("Battery thermal model fitted on {} steps: tau {} hours, heat rate {} °C/h per kW, step rms {} °C".format(model["samples"], model["tau_hours"], model["heat_rate"], model["rmse"]))
        elif previous and not model:
            self.log("Warn: Battery thermal model no longer fits its evidence, using the history look back")

        due = self.battery_thermal_last_save is None or (self.now_utc - self.battery_thermal_last_save) >= timedelta(minutes=BATTERY_THERMAL_SAVE_MINUTES)
        if storage and self.battery_thermal_loaded and self.battery_thermal_dirty and due and self.battery_thermal_stats:
            try:
                if run_async(storage.save("predbat", BATTERY_THERMAL_STORE_KEY, {"stats": self.battery_thermal_stats, "last": self.battery_thermal_last.strftime(TIME_FORMAT), "model": model, "sensors": self.battery_thermal_sensors()}, format="json")):
                    self.battery_thermal_last_save = self.now_utc
                    self.battery_thermal_dirty = False
                    if model:
                        self.log("Battery thermal model saved, fitted on {} steps: tau {} hours, heat rate {} °C/h per kW, step rms {} °C".format(model["samples"], model["tau_hours"], model["heat_rate"], model["rmse"]))
                else:
                    self.log("Warn: {}: failed to save the evidence".format(BATTERY_THERMAL_STORE_KEY))
            except Exception as e:
                self.log("Warn: {}: failed to save the evidence: {}".format(BATTERY_THERMAL_STORE_KEY, e))

    def battery_thermal_forecast(self, current_temp, step):
        """
        Forecast the battery temperature with the fitted thermal model, warmed by the previous cycle's best plan.

        Runs whether or not battery_temperature_outdoor is on, so the forecast can be logged and judged before it is used.

        Returns:
            (forecast, ambient, power): the forecast keyed by minutes ahead (None when the model is not fitted or there is
            no outdoor forecast), and the outdoor temperature and planned battery power it used, keyed by minutes ahead
        """
        _, ambient = self.battery_thermal_ambient(0, self.forecast_minutes)
        if not ambient:
            return None, {}, {}
        if not self.battery_thermal_model and not self.battery_thermal_loaded and not self.battery_thermal_load_failures:
            # The first forecast after a restart runs before this cycle's update, so fit from the stored evidence now
            self.battery_thermal_load()
            if self.battery_thermal_stats:
                self.battery_thermal_model = thermal_fit_statistics(self.battery_thermal_stats, PREDICT_STEP)
                model = self.battery_thermal_model
                if model:
                    self.log("Battery thermal model loaded, fitted on {} steps: tau {} hours, heat rate {} °C/h per kW, step rms {} °C".format(model["samples"], model["tau_hours"], model["heat_rate"], model["rmse"]))
        if not self.battery_thermal_model:
            return None, {}, {}
        power = plan_power_minutes(self.battery_power_plan_best, self.now_utc, self.forecast_minutes, step)
        return thermal_forecast(current_temp, self.battery_thermal_model, ambient, power, self.forecast_minutes, step), ambient, power

    def battery_thermal_log(self, used, current_temp, history, thermal, ambient, power):
        """
        Log both battery temperature forecasts each cycle, hourly, so they can be compared with what happened (GH#5919).

        One line per cycle: the forecast in use, the current temperature, then hourly from one hour ahead the look back
        forecast, the thermal forecast and its fit, the outdoor temperature and the planned battery power (the mean
        magnitude over each hour) the thermal forecast used.

        Args:
            used: the forecast the plan uses, "history" or "thermal"
            current_temp: the battery temperature now
            history: the look back forecast keyed by minutes ahead
            thermal: the thermal forecast keyed by minutes ahead, or None
            ambient: the outdoor temperature forecast keyed by minutes ahead
            power: the planned battery power magnitude in kW keyed by minutes ahead
        """
        hours = range(1, min(BATTERY_THERMAL_LOG_HOURS, self.forecast_minutes // 60) + 1)

        def hourly(series):
            """The series at each whole hour ahead, '-' where it has no value."""
            return ", ".join("-" if series.get(hour * 60) is None else str(dp1(series[hour * 60])) for hour in hours)

        text = "Battery temperature forecast: using {}, now {} °C; hourly from +1h: history [{}]".format(used, dp1(current_temp), hourly(history))
        model = self.battery_thermal_model
        if thermal and model:
            mean_power = {hour * 60: sum(power.get(minute, 0.0) for minute in range((hour - 1) * 60, hour * 60, PREDICT_STEP)) / (60 // PREDICT_STEP) for hour in hours}
            text += ", thermal [{}] (tau {} h, heat rate {} °C/h per kW, {} steps, step rms {} °C), outdoor [{}], planned power [{}] kW".format(
                hourly(thermal), model["tau_hours"], model["heat_rate"], model["samples"], model["rmse"], hourly(ambient), hourly(mean_power)
            )
        else:
            text += ", thermal none ({})".format("not fitted" if not model else "no outdoor forecast")
        self.log(text)
