# -----------------------------------------------------------------------------
# Predbat Home Battery System
# Copyright Trefor Southwell 2026 - All Rights Reserved
# This application maybe used for personal use only and not for commercial use
# -----------------------------------------------------------------------------
# fmt off
# pylint: disable=consider-using-f-string
# pylint: disable=line-too-long
# pylint: disable=attribute-defined-outside-init
# pylint: disable=consider-using-f-string
# pylint: disable=line-too-long
# pylint: disable=attribute-defined-outside-init


"""Heat pump prediction and heating energy forecasting.

Physics-based heating simulation using COP efficiency tables, weather
compensation curves, and thermal models to predict heating energy
requirements and costs for heat pump systems.
"""

from datetime import datetime, timedelta, timezone
from bisect import bisect_right
import math
import pytz
from utils import str2time, dp2, dp3, convert_temperature, is_entity_id, minute_data, minutes_since_midnight, next_aligned_run, temperature_scale, clock_change_minutes

from const import TIME_FORMAT

MAX_INCREMENT = 100
PREDICT_STEP = 5
TEMPERATURE_UNIT = "°C"  # The heat model works in °C: its efficiency tables, water physics and defaults all assume it
TEMPERATURE_LABELS = {"C": "°C", "F": "°F", "K": "K"}  # The unit to publish for each temperature scale
# Target setpoint (°C) used when no target-temperature history is available.
DEFAULT_TARGET_TEMPERATURE = 21.5
# Outdoor temperature (°C) above which heating run by weather compensation stays off
DEFAULT_HEATING_LIMIT = 16.0
# Water to room difference (°C) heat_output is quoted at, for the emitter formula
DEFAULT_EMITTER_RATING_DELTA = 50.0
# Watt hours needed to raise a litre of water by 1 degree
WATTS_TO_DEGREES = 1.16


"""
Notes:

A BTU – or British Thermal Unit – is an approximation of the amount of energy required to heat 1lb (one pound) of by 1 degree Fahrenheit, and is roughly equal to 1.055 KJoules

Watts are defined as 1 Watt = 1 Joule per second (1W = 1 J/s) which means that 1 kW = 1000 J/s.

Calculate the kilowatt-hours (kWh) required to heat the water using the following formula: Pt = (4.2 × L × T ) ÷ 3600.
Pt is the power used to heat the water, in kWh. L is the number of liters of water that is being heated and T is the difference in temperature from what you started with, listed in degrees Celsius

So, if the average water temperature across the radiator is 70 degrees C, the Delta T is 50 degrees C. A radiator’s power output is most often expressed in watts.
You can easily convert between Delta 50, 60 and 70, for example: If a radiator has a heat output of 5000 BTU at ΔT=60, to find the heat output at ΔT=50, you simply multiply the BTU by 0.789.
If you have a radiator with a heat output of 5000 BTU at ΔT=60, to find the heat output at ΔT=70, you multiply the BTU by 1.223.
If you have a radiator with a heat output of 5000 BTU at ΔT=50, to find the heat output at ΔT=60, you need to multiply the BTU by 1.264.


FLOMASTA TYPE 22 DOUBLE-PANEL DOUBLE CONVECTOR RADIATOR 600MM X 1200MM WHITE 6998BTU 2051W Delta T50°C - 7.16L
600 x 1000mm DOUBLE-PANEL - 5832BTU 1709W
500 x 900mm DOUBLE-PANEL  - 4519BTU 1324W

https://www.tlc-direct.co.uk/Technical/DataSheets/Quinn_Barlo/BarloPanelOutputsSpecs-Feb-2102.pdf

Delta correction factors (see below)

Steel panel radiators = 11 litres / kW

Key functions:

1. Table of radiators with BTUs (or maybe have size/type and calculate this) and capacity.
2. Work out water content of heating system
3. Ability to set flow temperature either fixed or to sensor
4. User to enter house heat loss figure
   - Need a way to scan past data and calibrate this
   - Look at energy output of heating vs degrees C inside to compute heat loss
5. Take weather data from following days to predict forward outside temperature
6. Predict forward target heating temperature
7. Compute when heating will run, work out water temperature and heat output (and thus energy use)
   - Account for heating efficiency COP
   - Maybe use table of COP vs outside temperature to help predict this for heat pumps?
8. Predict room temperatures
9. Sensor for heating predicted energy to link to Predbat if electric

"""

DELTA_CORRECTION = {75: 1.69, 70: 1.55, 65: 1.41, 60: 1.27, 55: 1.13, 50: 1, 45: 0.87, 40: 0.75, 35: 0.63, 30: 0.51, 25: 0.41, 20: 0.3, 15: 0.21, 10: 0.12, 5: 0.05, 0: 0.00}
GAS_EFFICIENCY = {0: 0.995, 10: 0.995, 20: 0.99, 30: 0.98, 40: 0.95, 50: 0.90, 60: 0.88, 70: 0.87, 80: 0.86, 90: 0.85, 100: 0.84}
HEAT_PUMP_EFFICIENCY = {-20: 2.10, -18: 2.15, -16: 2.2, -14: 2.25, -12: 2.3, -10: 2.4, -8: 2.5, -6: 2.6, -4: 2.7, -2: 2.8, 0: 2.9, 2: 3.1, 4: 3.3, 6: 3.6, 8: 3.8, 10: 3.9, 12: 4.1, 14: 4.3, 16: 4.3, 18: 4.3, 20: 4.3}


# Heat delivered (kWh) needed before the measured COP is used, so a few warm days can't swing it
MIN_COP_HEAT = 10


class PredHeat:
    """
    The heating prediction class itself
    """

    def fill_table_gaps(self, table):
        """
        Fill gaps correction tables
        """
        if not table:
            return table

        sorted_keys = sorted(table.keys())
        max_key = max(sorted_keys)
        min_key = min(sorted_keys)
        last_key = min_key
        last_value = table[min_key]
        new_table = {}

        for key in range(min_key, max_key + 1):
            if key not in table:
                next_value = last_value
                for next_key in range(key + 1, max_key + 1):
                    if next_key in table:
                        next_value = table[next_key]
                        break
                interpolated = (next_value - last_value) / (next_key - last_key) * (key - last_key) + last_value
                new_table[key] = round(interpolated, 4)
            else:
                last_key = key
                last_value = table[key]
                new_table[key] = last_value
        return new_table

    @staticmethod
    def interpolate(curve, position):
        """Return the value of a {position: value} curve at any position, holding its end values beyond them (#6880)."""
        points = sorted(curve.items())
        if position <= points[0][0]:
            return points[0][1]
        for (start, first), (end, last) in zip(points, points[1:]):
            if position <= end:
                return round(first + (last - first) * (position - start) / (end - start), 4)
        return points[-1][1]

    def __init__(self, base):
        self.base = base
        self.log = base.log
        self.record_status = base.record_status
        self.get_arg = base.get_arg
        self.set_state = base.set_state_wrapper
        self.get_state = base.get_state_wrapper
        # The model works in °C. system_unit is Home Assistant's, as the weather entity reports it; the published
        # temperatures follow the internal temperature sensor's unit, or the system's if it has none
        self.system_unit = None
        self.display_unit = TEMPERATURE_UNIT
        self.call_service = base.call_service_wrapper
        self.get_state = base.get_state_wrapper
        self.get_history = base.get_history_wrapper
        self.expose_config = base.expose_config
        self.get_services = base.get_services_wrapper
        self.run_every = base.run_every
        self.schedule_initial_temperature = None
        self.schedule_change_minutes = None
        self.schedule_change_temperatures = []
        self.schedule_initial_enabled = True
        self.schedule_mode_minutes = None
        self.schedule_mode_enabled = []
        self.heat_pump_efficiency = HEAT_PUMP_EFFICIENCY.copy()
        self.gas_efficiency = GAS_EFFICIENCY.copy()
        self.delta_correction = DELTA_CORRECTION.copy()
        self.weather_compensation = {}
        self.weather_compensation_enabled = False
        # Opt-in model settings, read by load_model_settings() (#6879)
        self.weather_controlled = False
        self.heating_limit = DEFAULT_HEATING_LIMIT
        self.weather_compensation_setpoint = None
        self.emitter_exponent = None
        self.emitter_rating_delta = DEFAULT_EMITTER_RATING_DELTA
        self.target_configured = False
        self.mode = "pump"
        self.heat_cop = None
        # Plan-axis minute of the real start of today: 0 except on a clock-change day (GH#5760), set by update_pred()
        self.day_start_minute = 0
        self.midnight_utc = None  # Set by update_pred(), so None until the first run
        self.hysteresis_on = abs(self.get_arg("hysteresis", 0.5, domain="predheat"))
        self.hysteresis_off = abs(self.get_arg("hysteresis_off", 0.1, domain="predheat"))

        # Collect predheat settings
        heat_pump_efficiency = self.get_arg("heat_pump_efficiency", {}, domain="predheat") or {}
        for key, value in heat_pump_efficiency.items():
            self.heat_pump_efficiency[key] = value

        gas_efficiency = self.get_arg("gas_efficiency", {}, domain="predheat") or {}
        for key, value in gas_efficiency.items():
            self.gas_efficiency[key] = value

        delta_correction = self.get_arg("delta_correction", {}, domain="predheat") or {}
        for key, value in delta_correction.items():
            self.delta_correction[key] = value

        weather_compensation = self.get_arg("weather_compensation", {}, domain="predheat")
        if weather_compensation:
            for key, value in weather_compensation.items():
                # As numbers, since a point can have been saved with its temperature as text
                self.weather_compensation[float(key)] = float(value)
            self.weather_compensation_enabled = True

        # Fill gaps in tables
        self.delta_correction = self.fill_table_gaps(self.delta_correction)
        self.gas_efficiency = self.fill_table_gaps(self.gas_efficiency)
        self.heat_pump_efficiency = self.fill_table_gaps(self.heat_pump_efficiency)

        self.heat_pump_efficiency_max = max(self.heat_pump_efficiency.values())
        self.log("Predheat: Delta correction {}".format(self.delta_correction))
        self.log("Predheat: Gas boiler efficiency {}".format(self.gas_efficiency))
        self.log("Predheat: Heat pump efficiency {}".format(self.heat_pump_efficiency))
        self.log("Predheat: Heat pump efficiency max {}".format(self.heat_pump_efficiency_max))

        if self.weather_compensation_enabled:
            self.log("Predheat: Weather compensation {}".format(self.weather_compensation))

    def minutes_to_time(self, updated, now):
        """
        Compute the number of minutes between a time (now) and the updated time
        """
        timeday = updated - now
        minutes = int(timeday.seconds / 60) + int(timeday.days * 60 * 24)
        return minutes

    def reset(self):
        self.had_errors = False
        self.prediction_started = False
        self.update_pending = False
        self.enabled_logged = None
        self.prefix = self.get_arg("prefix", "predheat", domain="predheat")
        self.days_previous = [7]
        self.days_previous_weight = [1]
        self.octopus_url_cache = {}

    def get_weather_data(self, now_utc):
        entity_id = self.get_arg("weather", indirect=False, domain="predheat")

        result = self.call_service("weather/get_forecasts", type="hourly", entity_id=entity_id, return_response=True)
        if result:
            data = result.get(entity_id, {}).get("forecast", {})
        else:
            data = {}

        self.temperatures = {}
        if data:
            # The forecast is in the weather entity's own unit, with none on the items for minute_data to convert from (#5153)
            unit = self.system_unit if temperature_scale(self.system_unit) else self.display_unit
            data = [dict(item, attributes={"unit_of_measurement": unit}) for item in data]
            self.temperatures, _ = minute_data(
                data, self.forecast_days, now_utc, "temperature", "datetime", backwards=False, smoothing=True, prev_last_updated_time=now_utc, last_state=self.external_temperature[0], max_increment=MAX_INCREMENT, required_unit=TEMPERATURE_UNIT
            )
        else:
            self.log("WARN: Unable to fetch data for {}".format(entity_id))
            self.record_status("Warn - Unable to fetch data from {}".format(entity_id), had_errors=True)

    def minute_data_entity(self, now_utc, key, incrementing=False, smoothing=False, scaling=1.0, temperature=False):
        """
        Download one or more entities of data. With temperature set, each entity's history is converted to °C
        from its own unit, so sensors in °F and °C can be mixed (#5153).
        """
        entity_ids = self.get_arg(key, indirect=False, domain="predheat", default=None)
        if not entity_ids:
            return {}, 0
        if isinstance(entity_ids, str):
            entity_ids = [entity_ids]

        data_points = {}
        age_days = None
        total_count = len(entity_ids)
        for entity_id in entity_ids:
            try:
                history = self.get_history(entity_id=entity_id, days=self.max_days_previous)
            except (ValueError, TypeError):
                history = []

            if history and len(history[0]) > 0:
                item = history[0][0]
                try:
                    last_updated_time = str2time(item["last_updated"])
                except (ValueError, TypeError):
                    last_updated_time = now_utc

                age = now_utc - last_updated_time
                if age_days is None:
                    age_days = age.days
                else:
                    age_days = min(age_days, age.days)

            if temperature and history and len(history[0]) > 0:
                # minute_data converts each record from the unit on it, and drops one in a unit it can't convert. A
                # missing or unrecognised unit must not lose the reading, so those records take the fallback instead.
                unit = self.temperature_unit(entity_id)
                history = [[item if temperature_scale((item.get("attributes") or {}).get("unit_of_measurement")) else dict(item, attributes=dict(item.get("attributes") or {}, unit_of_measurement=unit)) for item in history[0]]]

            if history and len(history[0]) > 0:
                data_points, _ = minute_data(
                    history[0],
                    self.max_days_previous,
                    now_utc,
                    "state",
                    "last_updated",
                    backwards=True,
                    smoothing=smoothing,
                    scale=scaling / total_count,
                    clean_increment=incrementing,
                    accumulate=data_points,
                    max_increment=MAX_INCREMENT,
                    required_unit=TEMPERATURE_UNIT if temperature else None,
                )
            else:
                self.log("WARN: Unable to fetch history for {}".format(entity_id))
                self.record_status("Warn - Unable to fetch history from {}".format(entity_id), had_errors=True)

        if age_days is None:
            age_days = 0
        return data_points, age_days

    def entity_unit(self, entity_id):
        """Return an entity's own unit_of_measurement (for entity$attribute, the entity's), or None."""
        return self.get_state(entity_id.split("$")[0], attribute="unit_of_measurement")

    def temperature_unit(self, entity_id):
        """
        Return the temperature unit to read an entity in: its own if that names a temperature scale, else Home
        Assistant's (a template sensor often has none), else the display unit.
        """
        unit = self.entity_unit(entity_id)
        if temperature_scale(unit):
            return unit
        return self.system_unit if temperature_scale(self.system_unit) else self.display_unit

    def get_temperature_arg(self, name, default):
        """
        Read a temperature setting in °C. A number typed in apps.yaml is °C, and a sensor is converted from its unit by
        get_arg. An entity with no recognisable unit is left alone by the shared conversion, so it is read here in
        Home Assistant's unit, the same as the temperature histories (#5153).
        """
        entity_id = self.get_arg(name, None, indirect=False, domain="predheat")
        if is_entity_id(entity_id):
            # Read with no default: one returned for a missing entity$attribute would be converted as if in the entity's unit
            has_unit = temperature_scale(self.entity_unit(entity_id))
            try:
                value = float(self.get_arg(name, None, domain="predheat", required_unit=TEMPERATURE_UNIT if has_unit else None))
                return value if has_unit else convert_temperature(value, self.temperature_unit(entity_id), TEMPERATURE_UNIT)
            except (TypeError, ValueError):
                pass  # Unreadable: the read below reports it and gives the default, which is already °C
        return self.get_arg(name, default, domain="predheat")

    def first_entity(self, name):
        """Return the first entity id configured for a Predheat setting, or None."""
        entity_ids = self.get_arg(name, None, indirect=False, domain="predheat")
        if isinstance(entity_ids, list):
            entity_ids = entity_ids[0] if entity_ids else None
        return entity_ids if is_entity_id(entity_ids) else None

    def set_units(self):
        """
        Work out the units for this run: Home Assistant's, as the weather entity reports it, and the display unit
        for published temperatures - the first internal temperature sensor's, else Home Assistant's, else °C.
        """
        weather_id = self.get_arg("weather", None, indirect=False, domain="predheat")
        weather_unit = self.get_state(weather_id, attribute="temperature_unit") if is_entity_id(weather_id) else None
        if weather_unit or not is_entity_id(weather_id):  # Keep the last one known while the weather entity is unavailable
            self.system_unit = weather_unit
        internal_id = self.first_entity("internal_temperature")
        internal_unit = self.entity_unit(internal_id) if internal_id else None
        self.display_unit = TEMPERATURE_LABELS.get(temperature_scale(internal_unit) or temperature_scale(self.system_unit), TEMPERATURE_UNIT)

    def display_temperature(self, value):
        """Return a °C temperature for publishing, in the display unit. None (no value, e.g. heating off) passes through."""
        if value is None:
            return value
        return dp2(convert_temperature(value, TEMPERATURE_UNIT, self.display_unit))

    def display_series(self, series):
        """Return a {time: °C temperature} series for publishing, in the display unit."""
        return {stamp: self.display_temperature(value) for stamp, value in series.items()}

    def get_from_incrementing(self, data, index):
        """
        Get a single value from an incrementing series e.g. kwh today -> kwh this minute
        """
        while index < 0:
            index += 24 * 60
        return data.get(index, 0) - data.get(index + 1, 0)

    def get_from_history(self, data, index):
        """
        Get a single value from a series e.g. temperature now
        """
        while index < 0:
            index += 24 * 60
        return data.get(index, 0)

    def get_historical(self, data, minute, default=0):
        """
        Get historical data across N previous days in days_previous array based on current minute
        """
        total = 0
        total_weight = 0
        this_point = 0

        # No data? Use the caller's fallback when history is missing.
        if not data:
            return default

        for days in self.days_previous:
            use_days = min(days, self.minute_data_age)
            weight = self.days_previous_weight[this_point]
            if use_days > 0:
                full_days = 24 * 60 * (use_days - 1)
                minute_previous = 24 * 60 - minute + full_days
                value = self.get_from_history(data, minute_previous)
                total += value * weight
                total_weight += weight
            this_point += 1

        # Zero data?
        if total_weight == 0:
            return default
        else:
            return total / total_weight

    def load_target_schedule(self, now_local):
        """Load effective Climate Scheduler targets for this forecast."""
        self.schedule_change_minutes = None
        self.schedule_change_temperatures = []
        self.schedule_initial_temperature = None
        self.schedule_mode_minutes = None
        self.schedule_mode_enabled = []
        self.schedule_initial_enabled = True
        entity_id = self.get_arg("target_temperature_schedule", None, indirect=False, domain="predheat")
        if not entity_id:
            return

        try:
            response = self.call_service("climate_scheduler/get_schedule", schedule_id=entity_id, return_response=True)
        except Exception as exc:
            self.log("Predheat: Cannot fetch heating schedule: {}".format(exc))
            return

        if not isinstance(response, dict) or not response.get("enabled"):
            self.log("Predheat: Schedule disabled or unavailable; using history")
            return

        schedules = response.get("schedules")
        mode = response.get("schedule_mode", "all_days")
        if not isinstance(schedules, dict) or mode not in ("all_days", "5/2", "individual"):
            self.log("Predheat: Invalid schedule; using history")
            return

        # Climate Scheduler's 5/2 workdays are configurable globally, rather
        # than being necessarily Monday-Friday. Its get_schedule service does
        # not include these settings, so fetch them separately.

        workdays = {"mon", "tue", "wed", "thu", "fri"}
        use_workday_integration = False
        if mode == "5/2":
            try:
                settings_response = self.call_service("climate_scheduler/get_settings", return_response=True)
            except Exception as exc:
                self.log("Predheat: Cannot fetch Climate Scheduler settings: {}".format(exc))
                return

            settings = settings_response.get("settings") if isinstance(settings_response, dict) else None
            if not isinstance(settings, dict):
                self.log("Predheat: Climate Scheduler settings unavailable; using history")
                return

            configured = settings.get("workdays")
            valid_days = {"mon", "tue", "wed", "thu", "fri", "sat", "sun"}
            if not (isinstance(configured, list) and configured and all(isinstance(day, str) and day.lower() in valid_days for day in configured)):
                self.log("Predheat: Invalid Climate Scheduler workdays; using history")
                return

            workdays = {day.lower() for day in configured}
            use_workday_integration = settings.get("use_workday_integration", False)
            if not isinstance(use_workday_integration, bool):
                self.log("Predheat: Invalid Climate Scheduler Workday setting; using history")
                return

        # Preserve the live setpoint, including a manual override,
        # until the next scheduled temperature change.
        target_entity = self.get_arg("target_temperature", None, indirect=False, domain="predheat")
        if isinstance(target_entity, str) and "." in target_entity:
            live = self.get_state(entity_id=target_entity, default=None)
        else:
            live = target_entity

        try:
            initial = float(live)
            if not math.isfinite(initial):
                raise ValueError("Non-finite setpoint")
        except (ValueError, TypeError):
            self.log("Predheat: No live setpoint; using history")
            return

        tz = now_local.tzinfo
        now_utc = now_local.astimezone(timezone.utc)
        events = []
        mode_events = []
        day_names = ("mon", "tue", "wed", "thu", "fri", "sat", "sun")

        forecast_end = now_utc + timedelta(minutes=self.forecast_minutes)
        for day_offset in range(self.forecast_days + 2):
            day = now_local.date() + timedelta(days=day_offset)
            # Stop before any Workday lookup for a day wholly beyond the
            # forecast.
            midnight = datetime(day.year, day.month, day.day)
            try:
                day_start = tz.localize(midnight, is_dst=None)
            except pytz.AmbiguousTimeError:
                day_start = tz.localize(midnight, is_dst=True)
            except pytz.NonExistentTimeError:
                day_start = tz.normalize(tz.localize(midnight, is_dst=False))
            if day_start.astimezone(timezone.utc) > forecast_end:
                break
            weekday = day.weekday()

            if mode == "all_days":
                key = "all_days"
            elif mode == "5/2":
                if use_workday_integration:
                    # Workday's check_date action evaluates future dates, and
                    # accounts for configured holidays as well as custom days.
                    # This sensor ID is the one Climate Scheduler itself uses.
                    sensor = "binary_sensor.workday_sensor"
                    try:
                        workday_response = self.call_service(
                            "workday/check_date",
                            target={"entity_id": sensor},
                            check_date=day.isoformat(),
                            return_response=True,
                        )
                    except Exception as exc:
                        self.log("Predheat: Workday check failed for {}: {}; using history".format(day, exc))
                        return
                    result = workday_response.get(sensor) if isinstance(workday_response, dict) else None
                    if not isinstance(result, dict) or type(result.get("workday")) is not bool:
                        self.log("Predheat: No valid Workday result for {}; using history".format(day))
                        return
                    is_workday = result["workday"]
                else:
                    is_workday = day_names[weekday] in workdays
                key = "weekday" if is_workday else "weekend"
            else:
                key = day_names[weekday]

            for node in schedules.get(key, []):
                if not isinstance(node, dict):
                    continue
                try:
                    hour, minute = map(int, node["time"].split(":"))
                    if not (0 <= hour <= 23 and 0 <= minute <= 59):
                        continue
                    wall = datetime(day.year, day.month, day.day, hour, minute)
                    try:
                        when = tz.localize(wall, is_dst=None)
                    except pytz.AmbiguousTimeError:
                        when = tz.localize(wall, is_dst=True)
                    except pytz.NonExistentTimeError:
                        when = tz.normalize(tz.localize(wall, is_dst=False))
                    elapsed = (when.astimezone(timezone.utc) - now_utc).total_seconds() / 60.0
                except (KeyError, AttributeError, TypeError, ValueError):
                    continue
                if not 0 < elapsed <= self.forecast_minutes:
                    continue

                # Temperature and HVAC mode are independent: a noChange node
                # can still turn heating off or back on.
                if not node.get("noChange") and node.get("temp") is not None:
                    try:
                        temp = float(node["temp"])
                    except (TypeError, ValueError, OverflowError):
                        pass
                    else:
                        if math.isfinite(temp):
                            events.append((elapsed, temp))

                hvac_mode = node.get("hvac_mode")
                if hvac_mode is not None and hvac_mode != "":
                    if hvac_mode not in ("heat", "off"):
                        self.log("Predheat: Unsupported HVAC mode {}; using history".format(hvac_mode))
                        return
                    mode_events.append((elapsed, hvac_mode == "heat"))

        if not events and not any(schedules.get(k) for k in schedules):
            self.log("Predheat: Empty schedule; using history")
            return

        # Scheduled mode transitions require a known initial HVAC mode.
        # A temperature-only schedule also honours the current 'off' state,
        # but retains legacy behaviour if the climate state is unavailable.
        has_mode_nodes = bool(mode_events) or any(isinstance(node, dict) and node.get("hvac_mode") in ("heat", "off") for nodes in schedules.values() if isinstance(nodes, list) for node in nodes)
        try:
            current_mode = self.get_state(entity_id=entity_id, default=None)
        except Exception as exc:
            if has_mode_nodes:
                self.log("Predheat: Cannot read current HVAC mode: {}; using history".format(exc))
                return
            current_mode = None

        if has_mode_nodes and current_mode not in ("heat", "off"):
            self.log("Predheat: Unsupported current HVAC mode {}; using history".format(current_mode))
            return

        if current_mode in ("heat", "off"):
            self.schedule_initial_enabled = current_mode == "heat"
            mode_events.sort(key=lambda point: point[0])
            # An empty list is significant: known mode, no future transitions.
            # None means the HVAC mode is unknown and the old model applies.
            self.schedule_mode_minutes = [x[0] for x in mode_events]
            self.schedule_mode_enabled = [x[1] for x in mode_events]

        events.sort(key=lambda point: point[0])
        self.schedule_initial_temperature = initial
        self.schedule_change_minutes = [x[0] for x in events]
        self.schedule_change_temperatures = [x[1] for x in events]

        self.log("Predheat: Using Climate Scheduler {} " "({} future changes, initial {} C)".format(entity_id, len(events), initial))

    def get_target_temperature(self, minute):
        """Use the effective schedule, or historical prediction as fallback."""
        if self.schedule_change_minutes is None:
            return self.get_historical(self.target_temperature, minute, default=DEFAULT_TARGET_TEMPERATURE)
        index = bisect_right(self.schedule_change_minutes, minute) - 1
        if index < 0:
            return self.schedule_initial_temperature
        return self.schedule_change_temperatures[index]

    def get_heating_enabled(self, minute):
        """Whether the Climate Scheduler permits space heating at this time."""
        if self.schedule_mode_minutes is None:
            return True
        index = bisect_right(self.schedule_mode_minutes, minute) - 1
        if index < 0:
            return self.schedule_initial_enabled
        return self.schedule_mode_enabled[index]

    def run_simulation(self, volume_temp, heating_active, save="best", last_predict_minute=None):
        internal_temp = self.internal_temperature[0]
        external_temp = self.external_temperature[0]
        internal_temp_predict_stamp = {}
        external_temp_predict_stamp = {}
        internal_temp_predict_minute = {}
        target_temp_predict_stamp = {}
        target_temp_predict_minute = {}
        heat_energy = self.heat_energy_today
        heat_energy_predict_minute = {}
        heat_energy_predict_stamp = {}
        heat_to_predict_stamp = {}
        heat_to_predict_temperature = {}
        heating_on = False
        # With weather compensation in control a room thermostat, if there is one, can only stop the heating. When the
        # target is the controller's own setpoint it moves the curve instead.
        room_cut_off = self.target_configured and self.weather_compensation_setpoint is None
        room_allows = True
        show_target = self.target_configured or not self.weather_controlled
        next_volume_temp = volume_temp
        volume_temp_stamp = {}
        cost = self.import_today_cost
        cost_stamp = {}
        cost_minute = {}
        energy_today_external = []
        adjustment_points = []

        # Find temperature adjustment points (thermostat turned up)
        adjust_ptr = -1
        if last_predict_minute and not self.weather_controlled:
            forecast_minutes = self.forecast_days * 24 * 60
            max_minutes = self.smart_thermostat_max_minutes
            last_target_temp = self.get_target_temperature(0)
            last_adjust_end = 0
            for minute in range(0, forecast_minutes, PREDICT_STEP):
                target_temp = self.get_target_temperature(minute)
                if target_temp > last_target_temp:
                    adjust = {}
                    adjust["from"] = last_target_temp
                    adjust["to"] = target_temp
                    adjust["end"] = minute
                    adjust_ptr = 0

                    # The heating period lasts until the setpoint drops below the new target
                    period_end = forecast_minutes
                    for next_minute in range(minute + PREDICT_STEP, forecast_minutes, PREDICT_STEP):
                        if self.get_target_temperature(next_minute) < target_temp:
                            period_end = next_minute
                            break

                    # Lead time is how long the first pass took to reach the target within its own period, or the longest permitted if it never does
                    reached_minute = None
                    for next_minute in range(minute, period_end, PREDICT_STEP):
                        if last_predict_minute[next_minute] >= target_temp:
                            reached_minute = next_minute
                            break
                    adjust["reached"] = reached_minute
                    if reached_minute is not None:
                        timeframe = reached_minute - minute
                    elif max_minutes is not None:
                        timeframe = max_minutes
                    else:
                        timeframe = period_end - minute
                    if max_minutes is not None:
                        timeframe = min(timeframe, max_minutes)
                    adjust["timeframe"] = timeframe
                    adjust["start"] = max(minute - timeframe, last_adjust_end)
                    adjustment_points.append(adjust)
                    last_adjust_end = minute
                last_target_temp = target_temp
            # self.log("Thermostat adjusts {}".format(adjustment_points))

        for minute in range(0, self.forecast_days * 24 * 60, PREDICT_STEP):
            minute_absolute = minute + self.minutes_now
            external_temp = self.temperatures.get(minute, external_temp)

            target_temp = self.get_target_temperature(minute)

            # Find the next temperature adjustment
            next_adjust = None
            if adjust_ptr >= 0:
                next_adjust = adjustment_points[adjust_ptr]
            if next_adjust and minute >= next_adjust["end"]:
                adjust_ptr += 1
                if adjust_ptr >= len(adjustment_points):
                    adjust_ptr = -1
                    next_adjust = None
                else:
                    next_adjust = adjustment_points[adjust_ptr]

            if self.smart_thermostat:
                if next_adjust and minute >= next_adjust["start"] and minute < next_adjust["end"]:
                    # Pre-heat raises the setpoint early but never lowers an earlier, higher one
                    target_temp = max(target_temp, next_adjust["to"])
                    # self.log("Predheat: Adjusted target temperature for smart heating to {} at minute {}".format(target_temp, minute))

            temp_diff_outside = internal_temp - external_temp
            temp_diff_inside = target_temp - internal_temp

            # An explicit HVAC-off interval gates the thermostat, including
            # any smart-thermostat preheat. The thermal model still cools.
            if not self.get_heating_enabled(minute):
                heating_on = False
            elif self.weather_controlled:
                if room_cut_off:
                    if temp_diff_inside <= -self.hysteresis_off:
                        room_allows = False
                    elif temp_diff_inside >= self.hysteresis_on:
                        room_allows = True
                heating_on = room_allows and external_temp < self.heating_limit
            elif minute == 0:
                heating_on = heating_active
            elif heating_on and temp_diff_inside <= -self.hysteresis_off:
                heating_on = False
            elif not heating_on and temp_diff_inside >= self.hysteresis_on:
                heating_on = True

            heat_loss_current = self.heat_loss_watts * temp_diff_outside * PREDICT_STEP / 60.0
            heat_loss_current -= self.heat_gain_static * PREDICT_STEP / 60.0

            flow_temp = 0
            heat_to = None
            heat_power_in = 0
            heat_power_out = 0
            if heating_on:
                out_temp = int(external_temp + 0.5)
                out_temp = min(max(out_temp, -20), 20)
                heat_to = target_temp if show_target else None
                flow_temp = self.get_flow_temperature(external_temp, target_temp)

                if volume_temp < flow_temp:
                    flow_temp_diff = min(flow_temp - volume_temp, self.flow_difference_target)
                    power_percent = flow_temp_diff / self.flow_difference_target
                    heat_power_out = self.heat_max_power * power_percent
                    heat_power_out = max(self.heat_min_power, heat_power_out)
                    heat_power_out = min(self.heat_max_power, heat_power_out)

                    # self.log("Minute {} flow {} volume {} diff {} power {} kw".format(minute, flow_temp, volume_temp, flow_temp_diff, heat_power_in / 1000.0))

                if self.mode == "gas":
                    # Gas boiler flow temperature adjustment in efficiency based on flow temp
                    inlet_temp = int(volume_temp + 0.5)
                    inlet_temp = min(max(inlet_temp, 0), 100)
                    condensing = self.gas_efficiency.get(inlet_temp, 0.80)
                    heat_power_in = heat_power_out / (condensing * self.heat_cop)
                else:
                    # Heat pump efficiency based on outdoor temp

                    cop_adjust = self.heat_pump_efficiency.get(out_temp, self.heat_pump_efficiency_max) / self.heat_pump_efficiency_max
                    heat_power_in = heat_power_out / (self.heat_cop * cop_adjust)

                energy_now_in = heat_power_in * PREDICT_STEP / 60.0 / 1000.0

                cost += energy_now_in * self.rate_import.get(minute_absolute, 0)
                heat_energy += energy_now_in

                # 1.16 watts required to raise water by 1 degree in 1 hour
                volume_temp += (heat_power_out / WATTS_TO_DEGREES / self.heat_volume) * PREDICT_STEP / 60.0

            heat_output = self.get_emitter_output(volume_temp, internal_temp)

            # Cooling of the radiators
            volume_temp -= (heat_output / WATTS_TO_DEGREES / self.heat_volume) * PREDICT_STEP / 60.0

            heat_loss_current -= heat_output * PREDICT_STEP / 60.0

            internal_temp = internal_temp - heat_loss_current / self.watt_per_degree

            # Store for charts
            if (minute % 10) == 0:
                minute_timestamp = self.midnight_utc + timedelta(seconds=60 * minute_absolute)
                stamp = minute_timestamp.strftime(TIME_FORMAT)
                internal_temp_predict_stamp[stamp] = dp2(internal_temp)
                external_temp_predict_stamp[stamp] = dp2(external_temp)
                target_temp_predict_stamp[stamp] = dp2(target_temp) if show_target else None
                heat_to_predict_stamp[stamp] = dp2(heat_to) if heat_to is not None else None
                heat_energy_predict_stamp[stamp] = dp2(heat_energy)
                volume_temp_stamp[stamp] = dp2(volume_temp)
                cost_stamp[stamp] = dp2(cost)

                entry = {}
                entry["last_updated"] = stamp
                entry["energy"] = dp2(heat_energy)
                energy_today_external.append(entry)

            # Store raw data
            target_temp_predict_minute[minute] = dp2(target_temp) if show_target else None
            internal_temp_predict_minute[minute] = dp2(internal_temp)
            heat_to_predict_temperature[minute] = dp2(heat_to) if heat_to is not None else None
            heat_energy_predict_minute[minute] = dp2(heat_energy)
            cost_minute[minute] = dp2(cost)

            if minute == 0:
                next_volume_temp = volume_temp

        if save == "best":
            self.set_state(
                self.prefix + ".internal_temp",
                state=self.display_temperature(self.internal_temperature[0]),
                attributes={"results": self.display_series(internal_temp_predict_stamp), "friendly_name": "Internal Temperature Predicted", "state_class": "measurement", "unit_of_measurement": self.display_unit},
            )
            self.set_state(
                self.prefix + ".external_temp",
                state=self.display_temperature(self.external_temperature[0]),
                attributes={"results": self.display_series(external_temp_predict_stamp), "friendly_name": "External Temperature Predicted", "state_class": "measurement", "unit_of_measurement": self.display_unit},
            )
            self.set_state(
                self.prefix + ".target_temp",
                state=self.display_temperature(target_temp_predict_minute[0]) if show_target else "unknown",
                attributes={"results": self.display_series(target_temp_predict_stamp), "friendly_name": "Target Temperature Predicted", "state_class": "measurement", "unit_of_measurement": self.display_unit},
            )
            self.set_state(
                self.prefix + ".heat_to_temp",
                state=self.display_temperature(heat_to_predict_temperature[0]) if heat_to_predict_temperature[0] is not None else "unknown",
                attributes={"results": self.display_series(heat_to_predict_stamp), "friendly_name": "Predict heating to target", "state_class": "measurement", "unit_of_measurement": self.display_unit},
            )
            self.set_state(
                self.prefix + ".internal_temp_h1", state=self.display_temperature(internal_temp_predict_minute[60]), attributes={"friendly_name": "Internal Temperature Predicted +1hr", "state_class": "measurement", "unit_of_measurement": self.display_unit}
            )
            self.set_state(
                self.prefix + ".internal_temp_h2",
                state=self.display_temperature(internal_temp_predict_minute[60 * 2]),
                attributes={"friendly_name": "Internal Temperature Predicted +2hr", "state_class": "measurement", "unit_of_measurement": self.display_unit},
            )
            self.set_state(
                self.prefix + ".internal_temp_h8",
                state=self.display_temperature(internal_temp_predict_minute[60 * 8]),
                attributes={"friendly_name": "Internal Temperature Predicted +8hrs", "state_class": "measurement", "unit_of_measurement": self.display_unit},
            )
            self.set_state(
                self.prefix + ".heat_energy",
                state=self.heat_energy_today,
                attributes={"external": energy_today_external, "results": heat_energy_predict_stamp, "friendly_name": "Predict heating energy", "state_class": "measurement", "unit_of_measurement": "kWh"},
            )
            self.set_state(self.prefix + ".heat_energy_h1", state=heat_energy_predict_minute[60], attributes={"friendly_name": "Predict heating energy +1hr", "state_class": "measurement", "unit_of_measurement": "kWh"})
            self.set_state(self.prefix + ".heat_energy_h2", state=heat_energy_predict_minute[60 * 2], attributes={"friendly_name": "Predict heating energy +2hrs", "state_class": "measurement", "unit_of_measurement": "kWh"})
            self.set_state(self.prefix + ".heat_energy_h8", state=heat_energy_predict_minute[60 * 8], attributes={"friendly_name": "Predict heating energy +8hrs", "state_class": "measurement", "unit_of_measurement": "kWh"})
            self.set_state(
                self.prefix + ".volume_temp",
                state=self.display_temperature(next_volume_temp),
                attributes={"results": self.display_series(volume_temp_stamp), "friendly_name": "Volume temperature", "state_class": "measurement", "unit_of_measurement": self.display_unit},
            )
            self.set_state(self.prefix + ".cost", state=dp2(cost), attributes={"results": cost_stamp, "friendly_name": "Predicted cost", "state_class": "measurement", "unit_of_measurement": "p"})
            self.set_state(self.prefix + ".cost_h1", state=dp2(cost_minute[60]), attributes={"friendly_name": "Predicted cost +1hr", "state_class": "measurement", "unit_of_measurement": "p"})
            self.set_state(self.prefix + ".cost_h2", state=dp2(cost_minute[60 * 2]), attributes={"friendly_name": "Predicted cost +2hrs", "state_class": "measurement", "unit_of_measurement": "p"})
            self.set_state(self.prefix + ".cost_h8", state=dp2(cost_minute[60 * 8]), attributes={"friendly_name": "Predicted cost +8hrs", "state_class": "measurement", "unit_of_measurement": "p"})
        return next_volume_temp, internal_temp_predict_minute

    def today_cost(self, import_today):
        """
        Work out energy costs today (approx)
        """
        day_cost = 0
        day_cost_import = 0
        day_energy = 0
        day_cost_time = {}

        if not import_today:
            self.log("Predheat: No import data for today")
            return 0

        # From the real start of the day, which on a clock-change day is not minute 0 of this plan-aligned loop (GH#5760)
        for minute in range(self.day_start_minute, self.minutes_now):
            minute_back = self.minutes_now - minute - 1
            energy = 0
            energy = self.get_from_incrementing(import_today, minute_back)
            day_energy += energy

            if self.rate_import:
                day_cost += self.rate_import.get(minute, 0) * energy

            if (minute % 10) == 0:
                minute_timestamp = self.midnight_utc + timedelta(minutes=minute)
                stamp = minute_timestamp.strftime(TIME_FORMAT)
                day_cost_time[stamp] = dp2(day_cost)

        self.set_state(self.prefix + ".cost_today", state=dp2(day_cost), attributes={"results": day_cost_time, "friendly_name": "Cost so far today", "state_class": "measurement", "unit_of_measurement": "p", "icon": "mdi:currency-usd"})
        self.log("Predheat: Todays energy import {} kwh cost {} p".format(dp2(day_energy), dp2(day_cost), dp2(day_cost_import)))
        return day_cost

    def get_smart_thermostat_max_minutes(self):
        """
        Longest pre-heat lead time in minutes that Predheat models before a setpoint rise, or None when not set (uncapped)
        """
        max_minutes = self.get_arg("smart_thermostat_max_minutes", None, domain="predheat")
        if max_minutes is None:
            return None
        try:
            return max(int(float(max_minutes)), 0)
        except (ValueError, TypeError, OverflowError):
            self.log("Warn: Predheat: smart_thermostat_max_minutes {} is not a finite number, the pre-heat lead time is not capped".format(max_minutes))
            self.record_status("Warn: Predheat: smart_thermostat_max_minutes {} is not a finite number".format(max_minutes), had_errors=True)
            return None

    def get_optional_number(self, name, above=None, report=True):
        """Return a setting as a number, or None when it is not set or is not a usable number, which is an error unless report is off."""
        value = self.get_arg(name, None, domain="predheat")
        if value is None:
            return None
        try:
            number = float(value)
            if math.isfinite(number) and (above is None or number > above):
                return number
        except (ValueError, TypeError):
            pass
        self.log("Warn: Predheat: {} {} is not a usable number, ignoring it".format(name, value))
        if report:
            self.record_status("Warn: Predheat: {} {} is not a usable number".format(name, value), had_errors=True)
        return None

    def get_optional_temperature(self, name):
        """Return a setting in °C, converted from its unit when it is a sensor, or None when it is not set or can't be read."""
        value = self.get_optional_number(name)
        entity_id = self.first_entity(name)
        if value is None or not entity_id:
            return value
        return convert_temperature(value, self.temperature_unit(entity_id), TEMPERATURE_UNIT)

    def load_model_settings(self):
        """Read the opt-in settings for heating run by weather compensation and for the emitter formula (#6879)."""
        control = str(self.get_arg("heating_control", "thermostat", domain="predheat")).lower()
        if control not in ("thermostat", "weather_compensation"):
            self.log("Warn: Predheat: heating_control {} is not thermostat or weather_compensation, using thermostat".format(control))
            self.record_status("Warn: Predheat: heating_control {} is not valid".format(control), had_errors=True)
        self.weather_controlled = control == "weather_compensation"
        limit = self.get_optional_temperature("heating_limit")
        self.heating_limit = DEFAULT_HEATING_LIMIT if limit is None else limit
        self.weather_compensation_setpoint = self.get_optional_temperature("weather_compensation_setpoint")
        self.emitter_exponent = self.get_optional_number("emitter_exponent", above=0)
        self.emitter_rating_delta = self.get_optional_number("emitter_rating_delta", above=0) or DEFAULT_EMITTER_RATING_DELTA
        self.target_configured = bool(self.get_arg("target_temperature", None, indirect=False, domain="predheat")) or self.schedule_change_minutes is not None

    def get_flow_temperature(self, external_temp, target_temp):
        """Return the flow temperature: the fixed one, or the heating curve's at this outdoor temperature."""
        if not self.weather_compensation_enabled:
            return self.flow_temp
        if self.weather_compensation_setpoint is not None:
            # A controller moves its curve along the 45 degree line as its setpoint changes
            shift = target_temp - self.weather_compensation_setpoint if self.target_configured else 0
            return self.interpolate(self.weather_compensation, external_temp - shift) + shift
        if not self.weather_controlled:
            external_temp = min(max(int(external_temp + 0.5), -20), 20)
        return self.interpolate(self.weather_compensation, external_temp)

    def get_emitter_output(self, volume_temp, internal_temp):
        """Return the heat in watts the radiators or floor give the room."""
        flow_delta = volume_temp - internal_temp
        if self.emitter_exponent is None:
            return self.heat_output * self.delta_correction.get(min(max(int(flow_delta), 0), 75), 1.0)
        if flow_delta <= 0:
            return 0
        output = self.heat_output * (flow_delta / self.emitter_rating_delta) ** self.emitter_exponent
        # One step can't cool the water below the room
        return min(output, flow_delta * WATTS_TO_DEGREES * self.heat_volume * 60.0 / PREDICT_STEP)

    def get_heating_cop(self):
        """
        Return the configured COP, preferring the documented key and retaining the legacy key.
        A sensor of the live COP reads 0 whenever the heat pump is idle, so that keeps the last one, or uses the best on the
        built-in table when there hasn't been one since Predbat started.
        """
        cop = self.get_optional_number("heating_cop", above=0, report=False) or self.get_optional_number("heat_cop", above=0, report=False) or self.heat_cop
        if cop:
            return cop
        is_sensor = self.first_entity("heating_cop") or self.first_entity("heat_cop")
        return self.heat_pump_efficiency_max if is_sensor and self.mode != "gas" else 0.9

    def get_cop_factor(self, outside):
        """Return how far the COP is below its best at an outdoor temperature. A reading that is not a number is left out of it."""
        if not math.isfinite(outside):
            return 1.0
        return self.heat_pump_efficiency.get(min(max(int(outside + 0.5), -20), 20), self.heat_pump_efficiency_max) / self.heat_pump_efficiency_max

    def get_measured_cop(self, now_utc):
        """
        Work out the heat pump's COP from the heat it delivered and the electricity it used, and publish it.
        Returns the highest COP that makes the model use the same electricity for the same heat at the outdoor
        temperatures there were, or None when there is no heat sensor or too little history.
        """
        if self.mode == "gas" or not self.get_arg("heat_delivered", None, indirect=False, domain="predheat"):
            return None

        delivered, delivered_days = self.minute_data_entity(now_utc, "heat_delivered", incrementing=True, smoothing=True)
        days = min(delivered_days, self.heating_energy_days, self.max_days_previous)
        heat = heat_at_best = used = 0
        for minute in range(0, days * 24 * 60, PREDICT_STEP):
            step_heat, step_used = [data.get(minute, 0) - data.get(minute + PREDICT_STEP, data.get(minute, 0)) for data in (delivered, self.heating_energy)]
            heat += step_heat
            used += step_used
            heat_at_best += step_heat / self.get_cop_factor(self.external_temperature.get(minute, self.external_temperature[0]))

        cop = best = problem = None
        if heat < MIN_COP_HEAT or used <= 0:
            problem = "Needs a full day and {} kWh of heat".format(MIN_COP_HEAT)
            self.log("Predheat: Not enough history to measure the COP, {} kWh of heat from {} kWh over {} days".format(dp2(heat), dp2(used), days))
        elif not 1 <= heat / used <= 10:
            problem = "Not possible. Check both energy sensors are in kWh"
            self.log("Warn: Predheat: Measured COP {} is not possible, check heat_delivered and heating_energy are both in kWh and cover the same thing".format(dp2(heat / used)))
            self.record_status("Warn: Predheat: Measured COP {} is not possible".format(dp2(heat / used)), had_errors=True)
        else:
            cop, best = dp2(heat / used), heat_at_best / used
            self.log("Predheat: Measured COP {} over {} days, highest COP {}".format(cop, days, dp2(best)))

        heat_today = delivered.get(0, 0) - delivered.get(self.minutes_now - self.day_start_minute, 0)
        cop_today = heat_today / self.heat_energy_today if self.heat_energy_today > 0 else 0
        self.set_state(
            self.prefix + ".heating_cop",
            state=cop if cop is not None else "unknown",
            attributes={
                "today": dp2(cop_today) if 1 <= cop_today <= 10 else None,
                "problem": problem,
                "days": days,
                "highest_cop": dp2(best) if best else None,
                "friendly_name": "Measured heating COP",
                "state_class": "measurement",
                "icon": "mdi:heat-pump",
            },
        )
        return best

    def update_pred(self, scheduled):
        """
        Update the heat prediction
        """
        self.had_errors = False

        local_tz = pytz.timezone(self.get_arg("timezone", "Europe/London"))
        now_utc = datetime.now(local_tz)
        self.forecast_days = self.get_arg("forecast_days", 2, domain="predheat")
        self.forecast_minutes = self.forecast_days * 60 * 24
        self.midnight_utc = now_utc.replace(hour=0, minute=0, second=0, microsecond=0)
        # Measured against now_utc like the rest of Predbat, rather than a second naive clock
        # taken from the host's timezone - see update_time() in predbat.py, which shares this helper.
        self.minutes_now = minutes_since_midnight(now_utc, self.midnight_utc)
        # On a clock-change day midnight_utc (now's clock set to 00:00) is not the real start of the day, which sits this
        # many minutes from it; history keyed by real minutes back from now has to be read back to there (GH#5760)
        self.day_start_minute = clock_change_minutes(now_utc, local_tz)
        self.metric_future_rate_offset_import = 0

        self.log("Predheat: update at {}".format(now_utc))
        self.days_previous = self.get_arg("days_previous", [7], domain="predheat")
        self.days_previous_weight = self.get_arg("days_previous_weight", [1 for i in range(0, len(self.days_previous))], domain="predheat")
        if len(self.days_previous) > len(self.days_previous_weight):
            # Extend weights with 1 if required
            self.days_previous_weight += [1 for i in range(0, len(self.days_previous) - len(self.days_previous_weight))]
        self.max_days_previous = max(self.days_previous) + 1
        self.heating_energy_scaling = self.get_arg("heating_energy_scaling", 1.0, domain="predheat")

        self.set_units()
        self.external_temperature, _ = self.minute_data_entity(now_utc, "external_temperature", smoothing=True, temperature=True)
        self.internal_temperature, _ = self.minute_data_entity(now_utc, "internal_temperature", smoothing=True, temperature=True)
        # Historical lookups use the target schedule, so its history alone sets the lookback.
        self.target_temperature, self.minute_data_age = self.minute_data_entity(now_utc, "target_temperature", temperature=True)
        schedule_start = now_utc.replace(
            minute=now_utc.minute - now_utc.minute % PREDICT_STEP,
            second=0,
            microsecond=0,
        )
        self.load_target_schedule(schedule_start)
        self.heating_energy, self.heating_energy_days = self.minute_data_entity(now_utc, "heating_energy", incrementing=True, smoothing=True, scaling=self.heating_energy_scaling)

        self.heat_energy_today = self.heating_energy.get(0, 0) - self.heating_energy.get(self.minutes_now - self.day_start_minute, 0)

        self.load_model_settings()

        self.mode = self.get_arg("mode", "pump", domain="predheat")
        self.flow_temp = self.get_temperature_arg("flow_temp", 40.0)
        if self.mode == "gas":
            self.flow_difference_target = self.get_arg("flow_difference_target", 20.0, domain="predheat")
        else:
            self.flow_difference_target = self.get_arg("flow_difference_target", 5.0, domain="predheat")
        self.log("Predheat: has {} days of historical data".format(self.minute_data_age))
        self.heat_loss_watts = self.get_arg("heat_loss_watts", 100.0, domain="predheat")
        self.heat_loss_degrees = self.get_arg("heat_loss_degrees", 0.02, domain="predheat")
        self.heat_gain_static = self.get_arg("heat_gain_static", 0, domain="predheat")
        self.watt_per_degree = self.heat_loss_watts / self.heat_loss_degrees
        self.heat_output = self.get_arg("heat_output", 7000, domain="predheat")
        self.heat_volume = self.get_arg("heat_volume", 200.0, domain="predheat")
        self.heat_max_power = self.get_arg("heat_max_power", 30000, domain="predheat")
        self.heat_min_power = self.get_arg("heat_min_power", 7000, domain="predheat")
        self.heat_cop = self.get_measured_cop(now_utc) or self.get_heating_cop()
        self.smart_thermostat = self.get_arg("smart_thermostat", False, domain="predheat")
        self.smart_thermostat_max_minutes = self.get_smart_thermostat_max_minutes()
        self.heating_active = self.get_arg("heating_active", False, domain="predheat")
        # A volume_temp sensor is converted from its own unit; next_volume_temp is Predheat's own, in °C
        self.next_volume_temp = self.get_temperature_arg("volume_temp", self.get_arg("next_volume_temp", self.internal_temperature[0]))

        self.log("Predheat: Hysteresis On {} off {} heat loss {} W heat loss {} W per degree".format(self.hysteresis_on, self.hysteresis_off, self.heat_loss_watts, self.heat_loss_degrees))
        self.log(
            "Predheat: Mode {} Heating active {} Heat loss watts {} degrees {} watts per degree {} heating energy so far {} volume temp {} internal temp {} external temp {}".format(
                self.mode, self.heating_active, self.heat_loss_watts, self.heat_loss_degrees, self.watt_per_degree, dp2(self.heat_energy_today), dp3(self.next_volume_temp), dp3(self.internal_temperature[0]), dp3(self.external_temperature[0])
            )
        )
        self.get_weather_data(now_utc)
        status = "idle"

        if self.mode == "gas":
            self.rate_import = self.base.rate_gas
        else:
            self.rate_import = self.base.rate_import

        # Cost so far today
        self.import_today_cost = self.today_cost(self.heating_energy)

        # Run sim
        next_volume_temp, predict_minute = self.run_simulation(self.next_volume_temp, self.heating_active)
        next_volume_temp, predict_minute = self.run_simulation(self.next_volume_temp, self.heating_active, last_predict_minute=predict_minute, save="best")
        if scheduled:
            # Update state
            self.next_volume_temp = next_volume_temp
            self.expose_config("next_volume_temp", dp3(self.next_volume_temp))

        if self.had_errors:
            self.log("Warn: Predheat: completed run status {} with Errors reported (check log)".format(status))
        else:
            self.log("Predheat: Completed run status {}".format(status))

    def initialize(self):
        """
        Setup the app, called once each time the app starts
        """
        self.log("Predheat: Startup")
        try:
            self.reset()
        except Exception as e:
            self.log("Error: Exception raised {}".format(e))
            self.record_status("Error: Exception raised {}".format(e), had_errors=True)
            raise e

        run_every = self.get_arg("run_every", 5, domain="predheat") * 60
        next_time = next_aligned_run(run_every)
        self.log("Predheat: Next run time will be {} and then every {} seconds".format(next_time, run_every))

        self.update_pending = True

        # And then every N minutes
        self.run_every(self.run_time_loop, next_time, run_every, random_start=0, random_end=0)
        self.run_every(self.update_time_loop, datetime.now(timezone.utc), 5, random_start=0, random_end=0)

    def is_enabled(self):
        """
        Report whether Predheat is turned on, logging each change of state

        Both timer callbacks below simply return when Predheat is off, so without this a
        disabled Predheat logs its startup banner and then goes completely silent forever -
        indistinguishable in the log from a scheduler that never fires (#4670). Log the state
        once per transition so the log always says which of the two is happening.
        """
        enabled = True if self.get_arg("predheat_enable") else False

        if enabled != self.enabled_logged:
            if enabled:
                self.log("Predheat: Enabled via switch.{}_predheat_enable, will update every {} minutes".format(self.base.prefix, self.get_arg("run_every", 5, domain="predheat")))
                # Coming back from disabled the scheduled run can be up to run_every away, so ask
                # for an immediate one - otherwise turning the switch on looks like it did nothing.
                self.update_pending = True
            else:
                self.log("Predheat: Disabled - turn on switch.{}_predheat_enable to run it".format(self.base.prefix))
            self.enabled_logged = enabled

        return enabled

    def update_time_loop(self, cb_args):
        """
        Called every 15 seconds
        """
        if not self.is_enabled():
            return

        if self.update_pending and not self.prediction_started:
            self.prediction_started = True
            self.update_pending = False
            try:
                self.update_pred(scheduled=False)
            except Exception as e:
                self.log("Error: Exception raised {}".format(e))
                self.record_status("Error: Exception raised {}".format(e), had_errors=True)
                raise e
            finally:
                self.prediction_started = False
            self.prediction_started = False

    def run_time_loop(self, cb_args):
        """
        Called every N minutes
        """
        if not self.is_enabled():
            return

        if not self.prediction_started:
            self.prediction_started = True
            self.update_pending = False
            try:
                self.update_pred(scheduled=True)
            except Exception as e:
                self.log("Error: Exception raised {}".format(e))
                self.record_status("Error: Exception raised {}".format(e), had_errors=True)
                raise e
            finally:
                self.prediction_started = False
            self.prediction_started = False
