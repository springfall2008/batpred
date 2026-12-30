# -----------------------------------------------------------------------------
# Predbat Home Battery System
# Copyright Trefor Southwell 2026 - All Rights Reserved
# This application maybe used for personal use only and not for commercial use
# -----------------------------------------------------------------------------
# pylint: disable=consider-using-f-string
# pylint: disable=line-too-long
# pylint: disable=attribute-defined-outside-init

"""Heat-pump forecast component (#6157).

Keeps a daily table of the heat pump's energy and the outdoor temperature, fits a heating curve to it (see
heat_pump_forecast.py) and publishes a 48-hour forecast of the heat pump's energy as
sensor.<prefix>_heat_pump_forecast, in the cumulative format the load forecast reads. The heat_pump_energy sensors
are taken out of the load history (fetch.py and the ML load model), and this forecast is added back on top, with the
named loads. In read-only mode (heat_pump_forecast_shadow) the forecast is published but the load and plan are left as
they would be without it, so its accuracy can be watched first: each day's day-ahead forecast is kept and published
against the energy the heat pump actually used.

The table is filled on first start from Home Assistant's long-term statistics for the meter (kept indefinitely) and
the Open-Meteo archive for temperature, then kept up to date from the recent history and sensor.<prefix>_temperature.
Until the curve is ready the forecast is the heat pump's recent average day, so it is never left out of the load.
"""

import asyncio
from datetime import datetime, timedelta, timezone

import aiohttp
import numpy as np

from component_base import ComponentBase
from heat_pump_forecast import HOURS_PER_DAY, DayRecord, forecast_days, hourly_to_steps, outage_days, recent_profile, with_yesterday
from utils import dp2, heat_pump_meters

STORAGE_MODULE = "heat_pump"
STORAGE_FILE = "daily_table"
ARCHIVE_URL = "https://archive-api.open-meteo.com/v1/archive?latitude={lat}&longitude={lon}&start_date={start}&end_date={end}&hourly=temperature_2m&timezone=UTC"
BOOTSTRAP_DAYS = 365
TABLE_DAYS = 400
RECENT_DAYS = 8
# After the first run the saved table holds the older days, so only the last two are refreshed from the state history
REFRESH_DAYS = 2
# Long-term statistics are fetched this many days at a time, keeping each web socket reply small (about 45 kB a meter)
STATISTICS_CHUNK_DAYS = 30
# A local outdoor sensor's offset from the forecast temperature is the mean difference over this many recent days, once
# at least OFFSET_MIN_DAYS of them have both
OFFSET_DAYS = 28
OFFSET_MIN_DAYS = 5
MIN_HOURS_FOR_MEAN = 18
FORECAST_HOURS = 48
STEP_MINUTES = 5
RUN_EVERY_SECONDS = 30 * 60
# Forecast against actual is published for this many days, the points for a chart for this many
CHECK_DAYS = 14
POINT_DAYS = 120
# Day-ahead hourly forecasts are kept and published for this many days before today
HOURLY_DAYS = 2


def daily_means_from_hourly(hourly_temps, midnight_utc, min_hours=MIN_HOURS_FOR_MEAN):
    """
    Mean temperature per local day from {aware datetime: celsius}, keyed by date, for days with at least min_hours readings.

    Days are counted from midnight_utc (the local midnight of today, in UTC), so day boundaries follow local time.
    """
    sums = {}
    for stamp, value in hourly_temps.items():
        if value is None:
            continue
        offset_days = int((stamp - midnight_utc).total_seconds() // 86400)
        day = (midnight_utc + timedelta(days=offset_days)).date()
        entry = sums.setdefault(day, [0.0, 0])
        entry[0] += float(value)
        entry[1] += 1
    return {day: total / count for day, (total, count) in sums.items() if count >= min_hours}


def parse_forecast_results(results):
    """The hourly temperatures of sensor.<prefix>_temperature's results attribute as {aware datetime: celsius}."""
    out = {}
    if not isinstance(results, dict):
        return out
    for key, value in results.items():
        try:
            stamp = datetime.fromisoformat(str(key))
            if stamp.tzinfo is None:
                stamp = stamp.replace(tzinfo=timezone.utc)
            out[stamp] = float(value)
        except (TypeError, ValueError):
            continue
    return out


def hourly_from_statistics(rows, midnight_utc):
    """
    Hourly energy per local day from recorder statistics rows ({"start": ms or ISO, "change": kWh}), as {date: [24 values]}.

    Hours with no row stay None, so a day with a gap is not mistaken for a day of zero use.
    """
    days = {}
    for row in rows or []:
        start = row.get("start")
        change = row.get("change")
        if start is None or change is None:
            continue
        if isinstance(start, (int, float)):
            stamp = datetime.fromtimestamp(start / 1000.0, tz=timezone.utc)
        else:
            stamp = datetime.fromisoformat(str(start))
        minutes = int((stamp - midnight_utc).total_seconds() // 60)
        day_offset = minutes // 1440
        hour = (minutes % 1440) // 60
        day = (midnight_utc + timedelta(days=day_offset)).date()
        hourly = days.setdefault(day, [None] * HOURS_PER_DAY)
        hourly[hour] = (hourly[hour] or 0.0) + max(0.0, float(change))
    return days


def daily_means_from_statistics(rows, midnight_utc, min_hours=MIN_HOURS_FOR_MEAN):
    """Daily mean temperatures from hourly long-term statistics rows ({"start", "mean"}), as {date: celsius}."""
    hourly = {}
    for row in rows or []:
        start = row.get("start")
        mean = row.get("mean")
        if start is None or mean is None:
            continue
        try:
            if isinstance(start, (int, float)):
                stamp = datetime.fromtimestamp(float(start) / 1000.0, tz=timezone.utc)
            else:
                stamp = datetime.fromisoformat(str(start))
                stamp = stamp if stamp.tzinfo else stamp.replace(tzinfo=timezone.utc)
            hourly[stamp] = float(mean)
        except (TypeError, ValueError):
            continue
    return daily_means_from_hourly(hourly, midnight_utc, min_hours)


def local_offset(table, today, days=OFFSET_DAYS, min_days=OFFSET_MIN_DAYS):
    """
    (offset, spread, days) of a local outdoor sensor against the forecast temperature: the mean and standard deviation
    of (local - forecast) over the recent days that have both, or (None, None, count) with fewer than min_days.
    """
    start = (today - timedelta(days=days)).isoformat()
    differences = [entry["temp_local"] - entry["temp"] for key, entry in table.items() if start <= key < today.isoformat() and entry.get("temp_local") is not None and entry.get("temp") is not None]
    if len(differences) < min_days:
        return None, None, len(differences)
    return float(np.mean(differences)), float(np.std(differences)), len(differences)


def hourly_from_incrementing(series, minutes_now, days_back):
    """
    Hourly energy per local day from an incrementing series keyed by minutes ago (as minute_data_import_export returns),
    for the days_back complete days before today, as {days ago: [24 values]}. An hour with no data is None.
    """
    out = {}
    for days_ago in range(1, days_back + 1):
        hourly = []
        for hour in range(HOURS_PER_DAY):
            ago_start = minutes_now + days_ago * 1440 - hour * 60
            ago_end = ago_start - 60
            if ago_start not in series or ago_end not in series:
                hourly.append(None)
            else:
                hourly.append(max(0.0, float(series[ago_end]) - float(series[ago_start])))
        out[days_ago] = hourly
    return out


def cumulative_results(steps, start_time, step_minutes=STEP_MINUTES):
    """The per-step forecast as {ISO timestamp: cumulative kWh}, starting at 0 at start_time (nothing for time already past)."""
    results = {}
    total = 0.0
    results[start_time.isoformat()] = 0.0
    for index, energy in enumerate(steps):
        total += energy
        results[(start_time + timedelta(minutes=(index + 1) * step_minutes)).isoformat()] = dp2(total)
    return results


class HeatPumpForecast(ComponentBase):
    """Forecasts the heat pump's energy from the outdoor temperature and publishes it for the load forecast."""

    def initialize(self, heat_pump_forecast_enable, heat_pump_energy, heat_pump_forecast_shadow=True, load_exclude_energy=None, heat_pump_outdoor_temperature=None):
        """
        Set up the component from apps.yaml: the meters are heat_pump_energy, else load_exclude_energy's heat_pump entries.
        heat_pump_outdoor_temperature is an optional local outdoor sensor the curve is fitted on instead.
        """
        self.enabled = bool(heat_pump_forecast_enable)
        self.local_temp_entity = heat_pump_outdoor_temperature if isinstance(heat_pump_outdoor_temperature, str) and heat_pump_outdoor_temperature.startswith("sensor.") else None
        self.offset = (None, None, 0)
        self.local_bootstrapped = False
        self.last_run_day = None
        self.shadow = bool(heat_pump_forecast_shadow)
        self.energy_entities = [entity for entity in heat_pump_meters(heat_pump_energy, load_exclude_energy) if entity.startswith("sensor.")]
        self.table = {}
        self.forecast_log = {}
        self.forecast_log_hourly = {}
        self.last_checked = None
        self.table_loaded = False
        self.bootstrapped = False
        self.curve = None
        self.last_forecast = None

    async def select_event(self, entity_id, value):
        """No selects."""

    async def number_event(self, entity_id, value):
        """No numbers."""

    async def switch_event(self, entity_id, service):
        """No switches."""

    # ---------------------------------------------------------------- table

    def use_local(self):
        """True when a local outdoor sensor is set and its offset against the forecast temperature is known."""
        return self.local_temp_entity is not None and self.offset[0] is not None

    def day_temp(self, entry):
        """
        The temperature a day is fitted at: the local sensor's when it is in use (or the forecast temperature plus its
        offset on a day the sensor missed), else the forecast temperature.
        """
        if self.use_local():
            if entry.get("temp_local") is not None:
                return entry["temp_local"]
            return entry["temp"] + self.offset[0] if entry.get("temp") is not None else None
        return entry.get("temp")

    def records(self):
        """The table as DayRecord objects, oldest first."""
        records = []
        for key in sorted(self.table):
            entry = self.table[key]
            hourly = entry.get("hourly")
            energy = entry.get("energy")
            if energy is None and hourly and all(value is not None for value in hourly):
                energy = float(sum(hourly))
            records.append(DayRecord(day=datetime.strptime(key, "%Y-%m-%d").date(), mean_temp=self.day_temp(entry), energy=energy, hourly=hourly if hourly and all(value is not None for value in hourly) else None))
        return records

    def set_day(self, day, temp=None, hourly=None, temp_local=None):
        """Record a day's temperature, local sensor temperature and/or hourly energy, keeping what is already there for anything not given."""
        key = day.strftime("%Y-%m-%d")
        entry = self.table.setdefault(key, {"temp": None, "energy": None, "hourly": None})
        if temp is not None:
            entry["temp"] = round(float(temp), 2)
        if temp_local is not None:
            entry["temp_local"] = round(float(temp_local), 2)
        if hourly is not None:
            if all(value is not None for value in hourly):
                entry["hourly"] = [round(float(value), 3) for value in hourly]
                entry["energy"] = round(float(sum(hourly)), 3)
            elif entry.get("hourly") is None:
                # An incomplete day is kept out of the fit and the shape, rather than read as zero
                entry["energy"] = None

    def prune_table(self, today):
        """Drop days older than TABLE_DAYS."""
        oldest = (today - timedelta(days=TABLE_DAYS)).strftime("%Y-%m-%d")
        for key in [key for key in self.table if key < oldest]:
            del self.table[key]
        oldest_check = (today - timedelta(days=CHECK_DAYS)).strftime("%Y-%m-%d")
        for key in [key for key in self.forecast_log if key < oldest_check]:
            del self.forecast_log[key]
        oldest_hourly = (today - timedelta(days=HOURLY_DAYS)).isoformat()
        for key in [key for key in self.forecast_log_hourly if key < oldest_hourly]:
            del self.forecast_log_hourly[key]

    # ---------------------------------------------------------------- accuracy

    def log_forecast(self, hourly_by_day, today):
        """
        Keep each day's day-ahead forecast: tomorrow's is overwritten on every run until midnight, so what is kept is the
        last one made the day before, which the overnight plan used. Today's is kept from the first run that has it.
        """
        for day, hourly in hourly_by_day.items():
            key = day.isoformat()
            if day == today + timedelta(days=1) or (day == today and key not in self.forecast_log):
                self.forecast_log[key] = dp2(float(np.sum(hourly)))
                self.forecast_log_hourly[key] = [round(float(value), 3) for value in hourly]
            elif day == today and key not in self.forecast_log_hourly:
                # A total kept before the hourly forecasts were: keep today's hours from this run
                self.forecast_log_hourly[key] = [round(float(value), 3) for value in hourly]

    def forecast_hourly(self, today):
        """
        The hourly forecasts (kWh in each hour from local midnight) by date, for HOURLY_DAYS days before today, today and
        tomorrow. Up to today they are the day-ahead ones, which no longer change; tomorrow's is updated on every run until midnight.
        """
        oldest, newest = (today - timedelta(days=HOURLY_DAYS)).isoformat(), (today + timedelta(days=1)).isoformat()
        return {key: value for key, value in sorted(self.forecast_log_hourly.items()) if oldest <= key <= newest}

    def forecast_check(self, today):
        """[{date, forecast, actual}] for the complete days with a logged forecast, oldest first, and their mean absolute error."""
        rows = []
        for key in sorted(self.forecast_log):
            entry = self.table.get(key, {})
            if key < today.isoformat() and entry.get("energy") is not None:
                rows.append({"date": key, "forecast": self.forecast_log[key], "actual": dp2(entry["energy"])})
        mae = dp2(sum(abs(row["forecast"] - row["actual"]) for row in rows) / len(rows)) if rows else None
        return rows, mae

    def report_check(self, rows):
        """Log yesterday's forecast against actual once, when that day is first complete."""
        if rows and rows[-1]["date"] != self.last_checked:
            self.last_checked = rows[-1]["date"]
            row = rows[-1]
            self.log("HeatPumpForecast: {} forecast {} kWh, actual {} kWh ({:+.1f})".format(row["date"], row["forecast"], row["actual"], row["forecast"] - row["actual"]))

    def chart_points(self, today, curve=None):
        """
        The last POINT_DAYS days as [date, temperature, kWh, status, curve kWh] for a chart against the curve. status is
        used, or one of those left out of the fit: stuck (a meter outage), outlier (far from the curve) or off (heating switched
        off for the season); curve kWh is the curve's value for the day, or None without a curve.
        """
        start = (today - timedelta(days=POINT_DAYS)).isoformat()
        outliers = set(curve.outliers) if curve else set()
        off_season = set(curve.off_season) if curve else set()
        records = self.records()
        lost = outage_days(records)
        temps = {record.day: record.mean_temp for record in records}
        points = []
        for record in records:
            if not record.valid() or not start <= record.day.isoformat() < today.isoformat():
                continue
            if record.day in lost or not record.plausible():
                status = "stuck"
            elif record.day in outliers:
                status = "outlier"
            else:
                status = "off" if record.day in off_season else "used"
            curve_temp = with_yesterday(temps, record.day, record.mean_temp)
            points.append([record.day.isoformat(), dp2(record.mean_temp), dp2(record.energy), status, dp2(curve.predict_day(curve_temp)) if curve else None])
        return points

    @staticmethod
    def curve_points(curve):
        """The fitted curve as [temperature, kWh] each 1 C, from its cold limit to just above the balance point, without the bias."""
        low = int(np.floor(curve.temp_min - 5))
        high = int(np.ceil(max(curve.temp_max, curve.base + 2)))
        return [[t, dp2(curve.predict_day(t))] for t in range(low, high + 1)]

    async def load_table(self):
        """Restore the daily table from storage."""
        self.table_loaded = True
        if not self.storage:
            return
        data = await self.storage.load(STORAGE_MODULE, STORAGE_FILE)
        if isinstance(data, dict):
            self.table = data.get("days", {}) or {}
            self.forecast_log = data.get("forecast_log", {}) or {}
            self.forecast_log_hourly = data.get("forecast_log_hourly", {}) or {}
            self.bootstrapped = bool(data.get("bootstrapped", False))

    async def save_table(self):
        """Persist the daily table."""
        if self.storage:
            await self.storage.save(STORAGE_MODULE, STORAGE_FILE, {"days": self.table, "forecast_log": self.forecast_log, "forecast_log_hourly": self.forecast_log_hourly, "bootstrapped": self.bootstrapped}, format="json", expiry=None)

    # ---------------------------------------------------------------- sources

    def coordinates(self):
        """Latitude and longitude from the temperature component, or (None, None)."""
        components = getattr(self.base, "components", None)
        temperature = components.get_component("temperature") if components else None
        if temperature:
            return temperature.get_coordinates()
        return None, None

    def temperature_hourly(self):
        """Hourly outdoor temperatures (past and forecast) from sensor.<prefix>_temperature."""
        results = self.get_state_wrapper("sensor." + self.prefix + "_temperature", attribute="results")
        return parse_forecast_results(results)

    async def fetch_archive_temperatures(self, start_day, end_day):
        """Hourly temperatures from the Open-Meteo archive between two dates, as {aware datetime: celsius}."""
        latitude, longitude = self.coordinates()
        if latitude is None or longitude is None:
            self.log("Warn: HeatPumpForecast: no location for the temperature archive; the curve will build up from recent days instead")
            return {}
        url = ARCHIVE_URL.format(lat=latitude, lon=longitude, start=start_day.isoformat(), end=end_day.isoformat())
        try:
            timeout = aiohttp.ClientTimeout(total=60)
            async with self.http_session(timeout=timeout) as session:
                async with session.get(url) as response:
                    if response.status != 200:
                        self.log("Warn: HeatPumpForecast: temperature archive returned status {}".format(response.status))
                        return {}
                    data = await response.json()
        except (aiohttp.ClientError, asyncio.TimeoutError, ValueError) as error:
            self.log("Warn: HeatPumpForecast: temperature archive fetch failed: {}".format(error))
            return {}
        hourly = (data or {}).get("hourly", {})
        out = {}
        for time_str, value in zip(hourly.get("time", []), hourly.get("temperature_2m", [])):
            if value is None:
                continue
            out[datetime.fromisoformat(time_str).replace(tzinfo=timezone.utc)] = float(value)
        return out

    def fetch_statistics(self, start, end, entities=None, stat_type="change"):
        """Hourly rows (stat_type change for the meters, mean for a temperature) from HA long-term statistics, or None."""
        entities = entities or self.energy_entities
        ha_interface = getattr(self.base, "ha_interface", None)
        if not ha_interface or not hasattr(ha_interface, "get_statistics"):
            return None
        rows = []
        answered = False
        chunk_start = start
        while chunk_start < end:
            chunk_end = min(end, chunk_start + timedelta(days=STATISTICS_CHUNK_DAYS))
            result = ha_interface.get_statistics(entities, chunk_start, chunk_end, period="hour", types=(stat_type,))
            if isinstance(result, dict):
                answered = True
                for entity in entities:
                    rows.extend(result.get(entity, []) or [])
            elif not answered:
                # No web socket (or no recorder): stop rather than wait out a timeout for every chunk
                return None
            chunk_start = chunk_end
        return rows if answered else None

    async def bootstrap(self, today):
        """Fill the table from long-term statistics and the temperature archive, once."""
        start = self.midnight_utc - timedelta(days=BOOTSTRAP_DAYS)
        rows = await asyncio.to_thread(self.fetch_statistics, start, self.midnight_utc)
        if rows:
            for day, hourly in hourly_from_statistics(rows, self.midnight_utc).items():
                if day < today:
                    self.set_day(day, hourly=hourly)
            self.log("HeatPumpForecast: loaded {} hours of heat-pump history from Home Assistant statistics".format(len(rows)))
        else:
            self.log("Info: HeatPumpForecast: no long-term statistics for {}; building the history from recent days".format(self.energy_entities))
        missing = [datetime.strptime(key, "%Y-%m-%d").date() for key, entry in self.table.items() if entry.get("temp") is None]
        if missing:
            temps = await self.fetch_archive_temperatures(min(missing), max(missing))
            for day, mean in daily_means_from_hourly(temps, self.midnight_utc).items():
                if day.strftime("%Y-%m-%d") in self.table:
                    self.set_day(day, temp=mean)
        self.bootstrapped = True

    def update_local_temperatures(self, today, days):
        """Fill the local outdoor sensor's daily means for the last `days` days from its hourly long-term statistics."""
        if not self.local_temp_entity:
            return
        start = self.midnight_utc - timedelta(days=days)
        rows = self.fetch_statistics(start, self.midnight_utc, entities=[self.local_temp_entity], stat_type="mean")
        if rows is None:
            if days > REFRESH_DAYS:
                self.log("Warn: HeatPumpForecast: no long-term statistics for {}; using the forecast temperature".format(self.local_temp_entity))
            return
        for day, mean in daily_means_from_statistics(rows, self.midnight_utc).items():
            if day < today:
                self.set_day(day, temp_local=mean)

    def update_recent(self, today, days=RECENT_DAYS):
        """
        Refresh the last few complete days (days of them) from the meter's hourly long-term statistics, which Home
        Assistant keeps right across a meter reset, else from the recent state history; and the temperature sensor.
        """
        rows = self.fetch_statistics(self.midnight_utc - timedelta(days=days), self.midnight_utc)
        if rows:
            for day, hourly in hourly_from_statistics(rows, self.midnight_utc).items():
                if day < today:
                    self.set_day(day, hourly=hourly)
        else:
            series = self.base.minute_data_import_export(days + 1, self.now_utc, self.energy_entities, required_unit="kWh", required=False)
            if series:
                for days_ago, hourly in hourly_from_incrementing(series, self.minutes_now, days).items():
                    self.set_day(today - timedelta(days=days_ago), hourly=hourly)
        for day, mean in daily_means_from_hourly(self.temperature_hourly(), self.midnight_utc).items():
            if day < today:
                self.set_day(day, temp=mean)

    # ---------------------------------------------------------------- forecast

    def forecast_targets(self, today):
        """
        (date, mean temperature, 24 hourly temperatures or None) for today and the next two days, from
        sensor.<prefix>_temperature, plus the local sensor's offset when the curve is fitted on a local sensor, so the
        forecast is in the local sensor's terms. Hours count from local midnight, as in the daily table.
        """
        temps = self.temperature_hourly()
        means = daily_means_from_hourly(temps, self.midnight_utc, min_hours=12)
        shift = self.offset[0] if self.use_local() else 0.0
        by_hour = {}
        for stamp, value in temps.items():
            if value is None:
                continue
            hours = int((stamp - self.midnight_utc).total_seconds() // 3600)
            by_hour[hours] = float(value) + shift
        targets = []
        for days_ahead in range(3):
            day = today + timedelta(days=days_ahead)
            if day in means:
                hourly = [by_hour.get(days_ahead * HOURS_PER_DAY + hour) for hour in range(HOURS_PER_DAY)]
                targets.append((day, means[day] + shift, hourly if all(t is not None for t in hourly) else None))
        return targets

    def build_forecast(self, today):
        """The per-step heat-pump forecast for the next 48 hours from now, and the curve used (or None for the fallback)."""
        targets = self.forecast_targets(today)
        records = self.records()
        if not targets:
            # No temperature forecast: carry the recent average day forward rather than leave the heat pump out
            curve = None
            profile = recent_profile(records, today)
            hourly_by_day = {today + timedelta(days=offset): (profile if profile is not None else np.zeros(HOURS_PER_DAY)) for offset in range(3)}
        else:
            hourly_by_day, curve = forecast_days(records, today, targets)
        steps = hourly_to_steps(hourly_by_day, today, self.minutes_now, FORECAST_HOURS * 60, STEP_MINUTES)
        return steps, curve, hourly_by_day

    def publish(self, steps, curve, hourly_by_day, today, check=None):
        """Publish the forecast sensor (results in the load forecast's cumulative format) with the curve's details."""
        start_time = self.midnight_utc + timedelta(minutes=self.minutes_now)
        results = cumulative_results(steps, start_time)
        rest_of_today = sum(steps[: max(0, (1440 - self.minutes_now) // STEP_MINUTES)])
        attributes = {
            "friendly_name": "Heat pump energy forecast",
            "icon": "mdi:heat-pump-outline",
            "unit_of_measurement": "kWh",
            "results": results,
            "mode": "curve" if curve else "fallback",
            "applied": not self.shadow,
            "points": self.chart_points(today, curve),
            "forecast_hourly": self.forecast_hourly(today),
            "days_in_table": len(self.table),
            "temperature_source": self.local_temp_entity if self.use_local() else "forecast",
            "forecast_days_kwh": {day.isoformat(): dp2(float(np.sum(hourly))) for day, hourly in sorted(hourly_by_day.items())},
        }
        if curve:
            attributes.update(
                {
                    "curve_points": self.curve_points(curve),
                    "curve_base": curve.base,
                    "curve_a": dp2(curve.a),
                    "curve_b": dp2(curve.b),
                    "curve_c": round(curve.c, 4),
                    "curve_days": curve.days,
                    "curve_rmse": dp2(curve.rmse),
                    "curve_temp_min": dp2(curve.temp_min),
                    "curve_bias": dp2(curve.bias),
                    "curve_outliers": [day.isoformat() for day in curve.outliers],
                }
            )
        if self.local_temp_entity:
            offset, spread, days = self.offset
            attributes.update({"local_offset": dp2(offset) if offset is not None else None, "local_offset_spread": dp2(spread) if spread is not None else None, "local_offset_days": days})
        rows, mae = check if check else ([], None)
        attributes["forecast_check"] = rows
        attributes["forecast_check_mae"] = mae
        self.dashboard_item("sensor." + self.prefix + "_heat_pump_forecast", state=dp2(rest_of_today), attributes=attributes, app="heat_pump")

    async def run(self, seconds, first):
        """Main loop: refresh the table and the forecast every 30 minutes, and as soon as a new day starts."""
        if not self.enabled or not self.energy_entities:
            self.update_success_timestamp()
            return True
        today = self.midnight_utc.date()
        if not first and seconds % RUN_EVERY_SECONDS != 0 and today == self.last_run_day:
            return True
        try:
            if not self.table_loaded:
                await self.load_table()
            if not self.bootstrapped:
                await self.bootstrap(today)
            await asyncio.to_thread(self.update_recent, today, RECENT_DAYS if first else REFRESH_DAYS)
            if self.local_temp_entity:
                await asyncio.to_thread(self.update_local_temperatures, today, BOOTSTRAP_DAYS if not self.local_bootstrapped else REFRESH_DAYS + 1)
                self.local_bootstrapped = True
            self.prune_table(today)
            previous_offset = self.offset
            self.offset = local_offset(self.table, today)
            if self.local_temp_entity and (first or (previous_offset[0] is None) != (self.offset[0] is None)):
                offset, spread, days = self.offset
                if offset is None:
                    self.log("HeatPumpForecast: {} has {} days alongside the forecast temperature, needs {}; using the forecast temperature until then".format(self.local_temp_entity, days, OFFSET_MIN_DAYS))
                else:
                    self.log("HeatPumpForecast: fitting on {}, which reads {:+.1f} C from the forecast temperature (spread {:.1f} C over {} days)".format(self.local_temp_entity, offset, spread, days))
            steps, curve, hourly_by_day = self.build_forecast(today)
            if curve and (self.curve is None or curve.days != self.curve.days):
                self.log(
                    "HeatPumpForecast: curve {:.2f} + {:.2f}*D + {:.4f}*D^2 below {} C from {} days, typically within {:.1f} kWh a day; {} unusual days left out".format(curve.a, curve.b, curve.c, curve.base, curve.days, curve.rmse, len(curve.outliers))
                )
            elif not curve and self.curve is None and first:
                self.log("HeatPumpForecast: not enough history for the curve yet ({} days); forecasting the heat pump from its recent average day".format(len(self.table)))
            if first:
                self.log("HeatPumpForecast: {} from {}".format("read-only, the plan is not changed" if self.shadow else "added to the load forecast", ", ".join(self.energy_entities)))
            self.curve = curve
            self.last_forecast = steps
            self.log_forecast(hourly_by_day, today)
            check = self.forecast_check(today)
            self.report_check(check[0])
            self.publish(steps, curve, hourly_by_day, today, check)
            await self.save_table()
            self.update_success_timestamp()
        except Exception as error:  # pylint: disable=broad-except
            self.log("Warn: HeatPumpForecast: exception in run loop: {}".format(error))
        self.last_run_day = today
        return True
