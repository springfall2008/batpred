"""Works out Predheat settings that are hard to know from the history of the sensors it already uses."""

import math
from datetime import datetime, timezone
from statistics import median

from const import PREDICT_STEP
from predheat import PredHeat
from utils import dp1, dp2, minute_data_state

HISTORY_DAYS = 10  # What Home Assistant keeps by default
DAY = 24 * 60
MIN_DAYS = 3
MIN_HEAT = 10  # kWh
MIN_DAY_HEAT = 1.2  # kWh, what the smallest heat loss needs on a mild day. With less, the heating was off
MIN_MEDIAN_DAYS = 5  # With fewer, a couple of unusual days can be most of them, and the average does better
MIN_ROOM_DIFFERENCE = 5  # °C between indoors and outdoors, below which sun and people matter more than the heating
HEAT_LOSS_RANGE = (10, 3000)  # W per °C, from a very small insulated flat to a very large old house
MAX_HEAT_PER_MINUTE = 0.5  # kWh, or 30 kW, the most a home's heating gives. More than that while it was on is hot water
HOT_WATER_RISE = 8  # °C above the water when the heating stopped, more than a sensor on a radiator still rises by as it catches up
MIN_CURVE_HOURS = 24
MIN_CURVE_MINUTES = 15  # Heating in an hour for its flow temperature to count
MIN_CURVE_RANGE = 5  # °C of outdoor temperature
CURVE_ENDS = (-5, 15)  # Outdoor temperatures the curve is given to, or further if it has been colder or warmer


class CannotSuggest(Exception):
    """A setting can't be worked out; the message tells the user why."""


class PredheatSuggester:
    """Reads the history once and works out each setting from it. Changes nothing."""

    def __init__(self, base):
        """Prepare a PredHeat of our own, so that the one making the forecasts is not disturbed."""
        self.now_utc = datetime.now(timezone.utc)
        self.get_arg_bool = base.get_arg_bool
        self.predheat = PredHeat(base)
        # A sensor that can't be read is reported in the reply rather than as Predbat's status
        self.unreadable = False
        self.predheat.record_status = self.note_unreadable
        # Read once, without adding these sensors to the history that is kept up to date
        self.predheat.get_history = lambda entity_id, days: base.get_history_wrapper(entity_id, days=days, tracked=False)
        self.predheat.reset()
        self.predheat.max_days_previous = HISTORY_DAYS
        self.predheat.set_units()
        self.predheat.load_model_settings()
        self.predheat.heat_volume = self.number("heat_volume", 200)
        self.predheat.heat_output = 1.0
        self.gas = self.predheat.get_arg("mode", "pump", domain="predheat") == "gas"
        self.inside = self.history("internal_temperature", temperature=True)
        self.outside = self.history("external_temperature", temperature=True)
        self.target = self.history("target_temperature", smoothing=False, temperature=True)
        self.water = self.history("volume_temp", temperature=True)
        self.flow = self.history("flow_temp", temperature=True)
        self.active, self.active_days = self.active_minutes()
        # Spread over the time each reading covers, unless only some of that time counts
        smoothing = self.active is None
        self.delivered = self.energy_steps("heat_delivered", smoothing)
        self.used = self.energy_steps("heating_energy", smoothing, scaling=self.number("heating_energy_scaling", 1.0))

    def note_unreadable(self, *args, **kwargs):
        """Remember that a sensor could not be read, in place of setting Predbat's status."""
        self.unreadable = True

    def number(self, name, default):
        """Return a number setting, or its default when it can't be read."""
        value = self.predheat.get_optional_number(name)
        return default if value is None else value

    def history(self, name, smoothing=True, **kwargs):
        """Return the values by minutes ago and the whole days they cover, or nothing when the setting is not a sensor or one can't be read."""
        if not self.predheat.first_entity(name):
            return {}, 0
        self.unreadable = False
        values, days = self.predheat.minute_data_entity(self.now_utc, name, smoothing=smoothing, **kwargs)
        # Several sensors are averaged, so one with no history would count as 0
        if self.unreadable:
            return {}, 0
        # The oldest record can be from before the minutes that were read
        return values, min(days, HISTORY_DAYS)

    def active_minutes(self):
        """Return whether the heating was on by minutes ago and the whole days that covers, or None when no sensor says so."""
        entity = self.predheat.first_entity("heating_active")
        if not entity:
            return None, 0
        try:
            history = self.predheat.get_history(entity_id=entity, days=HISTORY_DAYS)
        except (ValueError, TypeError):
            history = None
        if not history:
            return None, 0
        active = {minute: self.get_arg_bool(state) for minute, state in minute_data_state(history[0], HISTORY_DAYS, self.now_utc, "state", "last_updated", pad=False).items()}
        # One that never came on is not a sensor we understand
        return (active, (max(active) + 1) // DAY) if any(active.values()) else (None, 0)

    def energy_steps(self, name, smoothing, **kwargs):
        """Return the energy in kWh in each step by minutes ago, leaving out hot water where Heating active allows, and the whole days it covers."""
        values, days = self.history(name, smoothing=smoothing, incrementing=True, **kwargs)
        if not values:
            return {}, 0
        minutes = days * DAY
        if smoothing:
            return {minute: values.get(minute, 0) - values.get(minute + PREDICT_STEP, values.get(minute, 0)) for minute in range(0, minutes, PREDICT_STEP)}, days

        # A meter reports energy after it is used, perhaps once the heating has stopped, so each rise counts if the heating was on for long enough since the last one to have made it
        days = min(days, self.active_days)
        steps = dict.fromkeys(range(0, days * DAY, PREDICT_STEP), 0)
        previous = minutes
        for minute in range(minutes - 1, -1, -1):
            rise = values.get(minute, 0) - values.get(minute + 1, values.get(minute, 0))
            if rise > 0:
                step = minute - minute % PREDICT_STEP
                on = sum(self.active.get(since, False) for since in range(minute, previous + 1))
                if step in steps and rise <= on * MAX_HEAT_PER_MINUTE:
                    steps[step] += rise
                previous = minute
        return steps, days

    def heat_steps(self):
        """Return the heat in kWh given in each step by minutes ago and the whole days it covers."""
        delivered, days = self.delivered
        if days >= MIN_DAYS:
            return delivered, days
        used, used_days = self.used
        if not used:
            if delivered:
                raise CannotSuggest(self.too_few_days(days))
            raise CannotSuggest("Choose a Heat delivered or Heating energy sensor, with some history.")
        if self.gas:
            cop = self.predheat.get_heating_cop()
            typed_flow = self.number("flow_temp", 40.0)
            water = self.water[0] or self.flow[0]
            return {minute: energy * cop * self.predheat.gas_efficiency.get(min(max(int(self.finite(water, minute, typed_flow) + 0.5), 0), 100), 0.8) for minute, energy in used.items()}, used_days
        cop = self.predheat.get_optional_number("heating_cop", above=0) or self.predheat.get_optional_number("heat_cop", above=0)
        if not cop and not self.predheat.first_entity("heating_cop") and not self.predheat.first_entity("heat_cop"):
            raise CannotSuggest("Set Efficiency (COP), or choose a Heat delivered sensor with 3 days of history.")
        if not cop:
            raise CannotSuggest("The Efficiency (COP) sensor has no value at the moment. Enter a number, or try again while the heat pump is running.")
        return {minute: energy * cop * self.predheat.get_cop_factor(self.outside[0].get(minute, math.nan)) for minute, energy in used.items()}, used_days

    @staticmethod
    def finite(series, minute, default):
        """Return a reading, or the default when it is missing or not a number."""
        value = series.get(minute, default)
        return value if math.isfinite(value) else default

    @staticmethod
    def too_few_days(days):
        """Return the message for too little history."""
        return f"Needs {MIN_DAYS} days of history from each sensor, and there {'is' if days == 1 else 'are'} {days}."

    def readings(self, days, *series, start=0):
        """Return the values of each series at every step that all of them have one, over days that end start minutes ago."""
        found = [[values.get(minute, math.nan) for values in series] for minute in range(start, start + days * DAY, PREDICT_STEP)]
        return [values for values in found if all(math.isfinite(value) for value in values)]

    def average_heat(self, *series):
        """Return the average heat in watts and the readings of each series, over the whole days that all of them have."""
        heat, heat_days = self.heat_steps()
        days = min([heat_days] + [covered for _, covered in series])
        readings = self.readings(days, *(values for values, _ in series))
        if days < MIN_DAYS or not readings:
            raise CannotSuggest(self.too_few_days(days))
        total = sum(heat[minute] for minute in range(0, days * DAY, PREDICT_STEP))
        if total < MIN_HEAT:
            raise CannotSuggest("There hasn't been enough heating to work it out.")
        return total * 1000 / (days * 24), readings, days

    def heat_loss_watts(self):
        """
        Heat loss is the average heat going in over the average difference between indoors and outdoors.
        It is worked out for each day and the middle one used, as sun or visitors can halve the heat a few days need.
        Days with the heating off, such as when away, are left out.
        """
        _, _, days = self.average_heat(self.inside, self.outside)
        heat, _ = self.heat_steps()
        heated = []
        for start in range(0, days * DAY, DAY):
            differences = [inside - outside for inside, outside in self.readings(1, self.inside[0], self.outside[0], start=start)]
            day_heat = sum(heat[minute] for minute in range(start, start + DAY, PREDICT_STEP))
            if differences and day_heat >= MIN_DAY_HEAT:
                heated.append((day_heat * 1000 / 24, sum(differences) / len(differences)))
        if len(heated) < MIN_DAYS:
            raise CannotSuggest(f"Needs {MIN_DAYS} days with the heating on, and there {'is' if len(heated) == 1 else 'are'} {len(heated)}.")
        watts, difference = [sum(values) / len(heated) for values in zip(*heated)]
        if difference < MIN_ROOM_DIFFERENCE:
            raise CannotSuggest("It hasn't been cold enough outside to work it out.")
        gain = self.number("heat_gain_static", 0)
        value = (watts + gain) / difference
        daily = [(day_watts + gain) / day_difference for day_watts, day_difference in heated if day_difference >= MIN_ROOM_DIFFERENCE]
        spread = ""
        if len(daily) >= MIN_MEDIAN_DAYS:
            value = median(daily)
            spread = " This is the middle of the daily values."
        if daily:
            spread += f" Single days came to between {round(min(daily))} and {round(max(daily))} W per °C."
        if not HEAT_LOSS_RANGE[0] <= value <= HEAT_LOSS_RANGE[1]:
            raise CannotSuggest(f"It comes to {round(value)} W per °C, which isn't likely. Check the energy sensors are in kWh.")
        return str(round(value)), f"{dp2(watts / 1000)} kW of heat on average, with {dp1(difference)}°C between indoors and outdoors, over {len(heated)} days with the heating on.{spread}"

    def heating_water(self):
        """Return the radiator water temperature without hot water runs, which a sensor near the heat pump sees too."""
        values, days = self.water
        if self.active is None:
            return values, days
        kept, stopped_at = {}, math.inf
        for minute in range(days * DAY - 1, -1, -1):
            value = values.get(minute, math.nan)
            if self.active.get(minute, False):
                stopped_at = self.finite(values, minute, stopped_at)
            elif value > stopped_at + HOT_WATER_RISE:
                # The heating was off, so its water could only cool
                continue
            kept[minute] = value
        return kept, days

    def heat_output(self):
        """The radiators give out all the heat that goes in, so their rating is that heat over what the emitter model gives for one watt."""
        if not self.water[0]:
            raise CannotSuggest("Choose a Radiator water temperature sensor, with some history.")
        watts, readings, days = self.average_heat(self.inside, self.heating_water())
        share = sum(self.predheat.get_emitter_output(water, inside) for inside, water in readings) / len(readings)
        if share < 0.01:
            raise CannotSuggest("The radiator water hasn't been warm enough to work it out.")
        return str(int(round(watts / share, -1))), f"{dp2(watts / 1000)} kW of heat on average, from the water and room temperatures over {days} days."

    def curve_points(self, days):
        """Return the outdoor and flow temperatures of each hour the heating ran in."""
        if self.active is None:
            steps, _ = self.used if self.used[0] else self.delivered
            threshold = sum(steps.values()) / len(steps) / 4
        # With a setpoint, the controller has moved its curve along the 45 degree line, so move each reading back
        setpoint = self.predheat.weather_compensation_setpoint if self.target[0] else None
        points = []
        for start in range(0, days * DAY, 60):
            running = []
            for minute in range(start, start + 60, PREDICT_STEP):
                if self.active.get(minute, False) if self.active is not None else steps.get(minute, 0) > threshold:
                    outside, flow = self.outside[0].get(minute, math.nan), self.flow[0].get(minute, math.nan)
                    shift = 0 if setpoint is None else self.finite(self.target[0], minute, setpoint) - setpoint
                    if math.isfinite(outside) and math.isfinite(flow):
                        running.append((outside - shift, flow - shift))
            if len(running) * PREDICT_STEP >= MIN_CURVE_MINUTES:
                points.append([sum(values) / len(running) for values in zip(*running)])
        return points

    def weather_compensation(self):
        """Fit a line to the flow temperature by outdoor temperature in the hours the heating ran, ignoring odd ones such as hot water."""
        if not self.flow[0]:
            raise CannotSuggest("Choose a sensor for Flow temperature, with some history.")
        if self.active is None and not self.used[0] and not self.delivered[0]:
            raise CannotSuggest("Choose a Heating active or Heating energy sensor, to know when the heating is on.")
        running_days = self.active_days if self.active is not None else (self.used if self.used[0] else self.delivered)[1]
        days = min(self.flow[1], self.outside[1], running_days)
        if days < MIN_DAYS:
            raise CannotSuggest(self.too_few_days(days))
        points = self.curve_points(days)
        if len(points) < MIN_CURVE_HOURS:
            raise CannotSuggest("There hasn't been enough heating to work it out.")
        coldest, warmest = min(point[0] for point in points), max(point[0] for point in points)
        if warmest - coldest < MIN_CURVE_RANGE:
            raise CannotSuggest(f"The outdoor temperature needs to vary by {MIN_CURVE_RANGE}°C or more.")

        # The median of the slopes between points, which a few hours of hot water don't move
        slope = median((second[1] - first[1]) / (second[0] - first[0]) for index, first in enumerate(points) for second in points[index + 1 :] if abs(second[0] - first[0]) >= 1)
        base = median(temperature - slope * outside for outside, temperature in points)
        if median(abs(temperature - slope * outside - base) for outside, temperature in points) > 2 or slope > -0.1:
            raise CannotSuggest("The flow temperature doesn't follow the outdoor temperature.")
        ends = (min(CURVE_ENDS[0], round(coldest)), max(CURVE_ENDS[1], round(warmest)))
        return [[str(end), str(dp1(base + slope * end))] for end in ends], f"{len(points)} hours of heating with {dp1(coldest)} to {dp1(warmest)}°C outside. Beyond that it is a straight line."

    def suggest(self):
        """Return each setting with its value and what it is based on, or the reason there is none."""
        # Hot water is counted when a sensor is chosen but gives no help, so say so
        note = " Heating active was not used, as it never showed the heating on." if self.predheat.first_entity("heating_active") and self.active is None else ""
        results = []
        for name in ("heat_loss_watts", "weather_compensation", "heat_output"):
            try:
                value, basis = getattr(self, name)()
                results.append({"name": name, "value": value, "basis": basis + note})
            except CannotSuggest as problem:
                results.append({"name": name, "problem": str(problem)})
        return results
