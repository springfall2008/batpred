"""Works out Predheat settings that are hard to know from the history of the sensors it already uses."""

from datetime import datetime, timezone
from statistics import median

from const import PREDICT_STEP
from predheat import PredHeat
from utils import dp1, dp2, minute_data_state

HISTORY_DAYS = 10  # What Home Assistant keeps by default
MIN_DAYS = 3
MIN_HEAT = 10  # kWh
MIN_ROOM_DIFFERENCE = 5  # °C between indoors and outdoors, below which sun and people matter more than the heating
MIN_CURVE_HOURS = 24
MIN_CURVE_RANGE = 5  # °C of outdoor temperature
CURVE_ENDS = (-5, 15)  # Outdoor temperatures the curve is given to, or further if it has been colder or warmer
STEPS_PER_HOUR = 60 // PREDICT_STEP


class CannotSuggest(Exception):
    """A setting can't be worked out; the message tells the user why."""


class PredheatSuggester:
    """Reads the history once and works out each setting from it. Changes nothing."""

    def __init__(self, base):
        """Prepare a PredHeat of our own, so that the one making the forecasts is not disturbed."""
        self.now_utc = datetime.now(timezone.utc)
        self.predheat = PredHeat(base)
        # A sensor that can't be read is reported in the reply rather than as Predbat's status
        self.predheat.record_status = lambda *args, **kwargs: None
        self.predheat.reset()
        self.predheat.max_days_previous = HISTORY_DAYS
        self.predheat.set_units()
        self.predheat.load_model_settings()
        self.predheat.heat_volume = self.setting("heat_volume", 200)
        self.predheat.heat_output = 1.0
        self.get_arg_bool = base.get_arg_bool
        self.inside = self.history("internal_temperature", temperature=True)
        self.outside = self.history("external_temperature", temperature=True)
        self.water = self.history("volume_temp", temperature=True)
        self.flow = self.history("flow_temp", temperature=True)
        self.active = self.active_minutes()
        self.heat_problem = None
        try:
            self.heat, self.heat_days = self.heat_steps()
        except CannotSuggest as problem:
            self.heat, self.heat_days, self.heat_problem = {}, 0, str(problem)

    def setting(self, name, default=None):
        """Return a predheat setting."""
        return self.predheat.get_arg(name, default, domain="predheat")

    def history(self, name, **kwargs):
        """Return the values by minutes ago and the whole days they cover, or nothing when the setting is not a sensor."""
        if not self.predheat.first_entity(name):
            return {}, 0
        values, days = self.predheat.minute_data_entity(self.now_utc, name, smoothing=True, **kwargs)
        # The oldest record can be from before the minutes that were read
        return values, min(days, HISTORY_DAYS)

    def active_minutes(self):
        """Return whether the heating was on by minutes ago, or None when no sensor says so."""
        entity = self.predheat.first_entity("heating_active")
        if not entity:
            return None
        try:
            history = self.predheat.get_history(entity_id=entity, days=HISTORY_DAYS)
        except (ValueError, TypeError):
            history = None
        if not history:
            return None
        active = {minute: self.get_arg_bool(state) for minute, state in minute_data_state(history[0], HISTORY_DAYS, self.now_utc, "state", "last_updated", pad=False).items()}
        # One that never came on is not a sensor we understand
        return active if any(active.values()) else None

    def heat_steps(self):
        """Return the heat in kWh given in each step by minutes ago, leaving out hot water where Heating active allows, and the whole days it covers."""
        delivered, days = self.history("heat_delivered", incrementing=True)
        measured = bool(delivered) and days >= MIN_DAYS
        if not measured:
            delivered, days = self.history("heating_energy", incrementing=True, scaling=self.setting("heating_energy_scaling", 1.0))
            if not delivered:
                raise CannotSuggest("Choose a Heat delivered or Heating energy sensor.")
        gas = self.setting("mode", "pump") == "gas"
        if not measured and not gas and self.setting("heating_cop") is None and self.setting("heat_cop") is None:
            raise CannotSuggest("Choose a Heat delivered sensor or set Efficiency (COP).")
        cop = self.predheat.get_heating_cop() if not measured else 1.0
        flow_temp = self.predheat.get_temperature_arg("flow_temp", 40.0)

        heat = {}
        for minute in range(0, days * 24 * 60, PREDICT_STEP):
            energy = delivered.get(minute, 0) - delivered.get(minute + PREDICT_STEP, delivered.get(minute, 0))
            if self.active is not None and not self.active.get(minute, False):
                energy = 0
            if not measured and gas:
                water = min(max(int(self.water[0].get(minute, flow_temp) + 0.5), 0), 100)
                energy *= cop * self.predheat.gas_efficiency.get(water, 0.8)
            elif not measured:
                outside = min(max(int(self.outside[0].get(minute, 7) + 0.5), -20), 20)
                energy *= cop * self.predheat.heat_pump_efficiency.get(outside, self.predheat.heat_pump_efficiency_max) / self.predheat.heat_pump_efficiency_max
            heat[minute] = energy
        return heat, days

    def average_heat(self, *series):
        """Return the average heat in watts and the steps it covers, over the whole days that every series has."""
        if self.heat_problem:
            raise CannotSuggest(self.heat_problem)
        days = min([self.heat_days] + [covered for _, covered in series])
        if days < MIN_DAYS:
            raise CannotSuggest(f"Needs {MIN_DAYS} days of history from each sensor, and there {'is' if days == 1 else 'are'} {days}.")
        steps = range(0, days * 24 * 60, PREDICT_STEP)
        total = sum(self.heat[minute] for minute in steps)
        if total < MIN_HEAT:
            raise CannotSuggest("There hasn't been enough heating to work it out.")
        return total * 1000 / (days * 24), steps, days

    def heat_loss_watts(self):
        """Heat loss is the average heat going in over the average difference between indoors and outdoors."""
        inside, outside = self.inside[0], self.outside[0]
        watts, steps, days = self.average_heat(self.inside, self.outside)
        difference = sum(inside.get(minute, 0) - outside.get(minute, 0) for minute in steps) / len(steps)
        if difference < MIN_ROOM_DIFFERENCE:
            raise CannotSuggest("It hasn't been cold enough outside to work it out.")
        value = (watts + self.setting("heat_gain_static", 0)) / difference
        return str(round(value)), f"{dp2(watts / 1000)} kW of heat on average, with {dp1(difference)}°C between indoors and outdoors, over {days} days."

    def heat_output(self):
        """The radiators give out all the heat that goes in, so their rating is that heat over what the emitter model gives for one watt."""
        if not self.water[0]:
            raise CannotSuggest("Choose a Radiator water temperature sensor.")
        inside, water = self.inside[0], self.water[0]
        watts, steps, days = self.average_heat(self.inside, self.water)
        share = sum(self.predheat.get_emitter_output(water.get(minute, 0), inside.get(minute, 0)) for minute in steps) / len(steps)
        if share < 0.01:
            raise CannotSuggest("The radiator water hasn't been warm enough to work it out.")
        return str(int(round(watts / share, -1))), f"{dp2(watts / 1000)} kW of heat on average, from the water and room temperatures over {days} days."

    def weather_compensation(self):
        """Fit a line to the flow temperature by outdoor temperature in the hours the heating ran, ignoring odd ones such as hot water."""
        flow, flow_days = self.flow
        if not flow:
            raise CannotSuggest("Choose a sensor for Flow temperature.")
        if self.active is None and self.heat_problem:
            raise CannotSuggest("Choose a Heating active or Heating energy sensor, to know when the heating is on.")
        days = min(flow_days, self.outside[1])
        if self.active is None:
            days = min(days, self.heat_days)
        if days < MIN_DAYS:
            raise CannotSuggest(f"Needs {MIN_DAYS} days of history from each sensor, and there {'is' if days == 1 else 'are'} {days}.")
        threshold = sum(self.heat.values()) / max(len(self.heat), 1) / 4

        points = []
        for start in range(0, days * 24 * 60, 60):
            running = [minute for minute in range(start, start + 60, PREDICT_STEP) if (self.active.get(minute, False) if self.active is not None else self.heat.get(minute, 0) > threshold)]
            if len(running) >= STEPS_PER_HOUR / 2:
                points.append([sum(series.get(minute, 0) for minute in running) / len(running) for series in (self.outside[0], flow)])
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
        results = []
        for name in ("heat_loss_watts", "weather_compensation", "heat_output"):
            try:
                value, basis = getattr(self, name)()
                results.append({"name": name, "value": value, "basis": basis})
            except CannotSuggest as problem:
                results.append({"name": name, "problem": str(problem)})
        return results
