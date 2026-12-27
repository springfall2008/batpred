"""Tests for working out Predheat settings from history (predheat_suggest.py)."""

import math
from datetime import datetime, timedelta, timezone

from predheat import HEAT_PUMP_EFFICIENCY
from predheat_suggest import PredheatSuggester

DAYS = 11
LOSS, OUTPUT, EXPONENT, INSIDE = 150.0, 9000.0, 1.3, 20.0


def make_history(now, mild=False, short=False):
    """Hourly history of a house in balance: 150 W per °C, a 45 to 25°C curve from -5 to 15°C, and an hour of hot water a day."""
    records = {name: [] for name in ("inside", "outside", "heat", "electricity", "water", "flow", "active", "other")}
    heat = electricity = 0.0
    hours = 24 if short else DAYS * 24
    for hour in range(hours + 1):
        outside = 18.0 if mild else round(5 + 5 * math.sin(hour / 24 * 2 * math.pi), 1)
        hot_water = hour % 24 == 3
        watts = LOSS * (INSIDE - outside)
        delivered = 0 if hot_water else watts
        values = {
            "inside": INSIDE,
            "outside": outside,
            "heat": heat,
            "electricity": electricity,
            "water": INSIDE if hot_water else INSIDE + 50 * (watts / OUTPUT) ** (1 / EXPONENT),
            "flow": 55.0 if hot_water else 40 - outside,
            "active": "off" if hot_water else "on",
            "other": "idle",
        }
        stamp = (now - timedelta(hours=hours - hour)).strftime("%Y-%m-%dT%H:%M:%S+00:00")
        for name, value in values.items():
            unit = {"heat": "kWh", "electricity": "kWh"}.get(name, "°C")
            records[name].append({"state": str(value), "last_updated": stamp, "attributes": {"unit_of_measurement": unit}})
        # Hot water is counted by both meters
        heat += (delivered + (3000 if hot_water else 0)) / 1000
        cop = 4 * HEAT_PUMP_EFFICIENCY[min(max(round(outside / 2) * 2, -20), 20)] / 4.3
        electricity += (delivered + (3000 if hot_water else 0)) / 1000 / cop
    return records


def test_predheat_suggest(my_predbat):
    """Heat loss, the heating curve and radiator output come back out of the history of a known house (#6879)."""
    print("**** Running Predheat suggestion tests ****")
    saved, get_history, record_status = my_predbat.args.get("predheat"), my_predbat.get_history_wrapper, my_predbat.record_status
    warnings = []
    my_predbat.record_status = lambda message, **kwargs: warnings.append(message)
    now = datetime.now(timezone.utc)

    def suggest(records=None, **settings):
        """Return the suggestions by name for these settings."""
        history = records or make_history(now)
        my_predbat.get_history_wrapper = lambda entity_id, **kwargs: [history[entity_id.split(".")[1]]] if entity_id.split(".")[1] in history else None
        my_predbat.args["predheat"] = {"weather": "weather.home", "internal_temperature": "sensor.inside", "external_temperature": "sensor.outside", "emitter_exponent": EXPONENT, **settings}
        return {result["name"]: result for result in PredheatSuggester(my_predbat).suggest()}

    def near(result, expected, tolerance=0.05):
        """Return whether a suggested number is close enough."""
        return abs(float(result["value"]) / expected - 1) <= tolerance

    try:
        every = {"heat_delivered": "sensor.heat", "volume_temp": "sensor.water", "flow_temp": "sensor.flow", "heating_active": "binary_sensor.active"}
        found = suggest(**every)
        # An hour a day is hot water, when the house gets nothing
        assert near(found["heat_loss_watts"], LOSS * 23 / 24) and near(found["heat_output"], OUTPUT), found
        assert [point[0] for point in found["weather_compensation"]["value"]] == ["-5", "15"], found
        assert all(abs(float(flow) - expected) < 0.5 for (_, flow), expected in zip(found["weather_compensation"]["value"], (45, 25))), found

        # Heat known to come from elsewhere is part of what the house loses, and electricity will do instead of a heat meter
        assert near(suggest(**every, heat_gain_static=300)["heat_loss_watts"], LOSS * 23 / 24 + 300 / 15)
        electric = {**every, "heat_delivered": None, "heating_energy": "sensor.electricity"}
        assert near(suggest(**electric, heating_cop=4)["heat_loss_watts"], LOSS * 23 / 24)
        assert "Efficiency (COP)" in suggest(**electric)["heat_loss_watts"]["problem"]
        assert near(suggest(**electric, mode="gas", heating_cop=4)["heat_loss_watts"], LOSS * 23 / 24, 0.35)

        # Without a sensor for when the heating is on, or with one that is not understood, hot water doesn't move the curve
        for active in (None, "sensor.other"):
            curve = suggest(**{**every, "heating_active": active})["weather_compensation"]["value"]
            assert abs(float(curve[0][1]) - 45) < 1 and abs(float(curve[1][1]) - 25) < 1, curve

        # Each one that can't be worked out says why
        assert all("problem" in result and "value" not in result for result in suggest().values())
        assert "Flow temperature" in suggest(**{**every, "flow_temp": 40})["weather_compensation"]["problem"]
        assert "cold enough" in suggest(make_history(now, mild=True), **every)["heat_loss_watts"]["problem"]
        mild = suggest(make_history(now, mild=True), **every)
        assert "vary" in mild["weather_compensation"].get("problem", ""), mild
        assert all("3 days" in result["problem"] for result in suggest(make_history(now, short=True), **every, heating_energy="sensor.heat", heating_cop=1).values())
        assert "doesn't follow" in suggest(**{**every, "flow_temp": "sensor.inside"})["weather_compensation"]["problem"]
        assert suggest(**{**every, "heat_delivered": "sensor.missing"})["heat_loss_watts"]["problem"]
        assert not warnings, "nothing here may change Predbat's status"
    finally:
        my_predbat.get_history_wrapper, my_predbat.record_status = get_history, record_status
        if saved is None:
            my_predbat.args.pop("predheat", None)
        else:
            my_predbat.args["predheat"] = saved
    return False
