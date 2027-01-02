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


def make_cycling_history(now, minutes_on, minutes_off, meter_step=0.01, poll=1, hot_water=0.0):
    """History by the minute of the same house at a steady 5°C outside, with heating that cycles, a meter that reads in steps or is polled, and kWh of hot water in an hour a day."""
    records = {name: [] for name in ("inside", "outside", "heat", "active")}
    heat = 0.0
    cycle, total = minutes_on + minutes_off, DAYS * 24 * 60
    share = sum(minute % cycle < minutes_on and not (hot_water and 200 <= minute < 260) for minute in range(24 * 60)) / (24 * 60)
    for minute in range(total + 1):
        heating_water = hot_water and 200 <= minute % (24 * 60) < 260
        running = minute % cycle < minutes_on and not heating_water
        stamp = (now - timedelta(minutes=total - minute)).strftime("%Y-%m-%dT%H:%M:%S+00:00")
        values = {"heat": round(heat // meter_step * meter_step, 3) if minute % poll == 0 else None, "active": "on" if running else "off"}
        if minute % 60 == 0:
            values.update(inside=INSIDE, outside=5.0)
        for name, value in values.items():
            if value is not None and (not records[name] or records[name][-1]["state"] != str(value) or name in ("inside", "outside")):
                records[name].append({"state": str(value), "last_updated": stamp, "attributes": {"unit_of_measurement": "kWh" if name == "heat" else "°C"}})
        if running:
            heat += LOSS * 15 / 1000 / 60 / share
        if heating_water:
            heat += hot_water / 60
    return records


def test_predheat_suggest(my_predbat):
    """Heat loss, the heating curve and radiator output come back out of the history of a known house (#6879)."""
    print("**** Running Predheat suggestion tests ****")
    saved, get_history, get_state, record_status = my_predbat.args.get("predheat"), my_predbat.get_history_wrapper, my_predbat.get_state_wrapper, my_predbat.record_status
    warnings, tracked = [], []
    my_predbat.record_status = lambda message, **kwargs: warnings.append(message)
    now = datetime.now(timezone.utc)

    def suggest(records=None, **settings):
        """Return the suggestions by name for these settings."""
        history = records or make_history(now)
        my_predbat.get_history_wrapper = lambda entity_id, **kwargs: tracked.append(kwargs.get("tracked")) or [history[entity_id.split(".")[1]]] if entity_id.split(".")[1] in history else None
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
        no_cop = suggest(**electric)
        assert "Efficiency (COP)" in no_cop["heat_loss_watts"]["problem"] and "value" in no_cop["weather_compensation"], "the curve doesn't need a COP"
        states = {"sensor.cop": "0"}
        my_predbat.get_state_wrapper = lambda entity_id=None, default=None, **kwargs: states.get(entity_id, default)
        assert "no value at the moment" in suggest(**electric, heating_cop="sensor.cop")["heat_loss_watts"]["problem"], "an idle heat pump has no COP to use"
        my_predbat.get_state_wrapper = get_state
        assert near(suggest(**electric, mode="gas", heating_cop=4)["heat_loss_watts"], LOSS * 23 / 24, 0.35)

        # A few days that need little heat, from sun or visitors, don't move it once there are enough others, and it says how much the days vary
        def with_low_days(low_days, last_hours=None, share=0.5):
            """Return the history with only a share of the heat on some days, counted back from now."""
            history, total, previous = make_history(now), 0.0, 0.0
            for index, record in enumerate(history["heat"]):
                rise, previous = float(record["state"]) - previous, float(record["state"])
                total += rise * share if (len(history["heat"]) - 1 - index) // 24 in low_days else rise
                record["state"] = str(total)
            return {name: records[-last_hours:] for name, records in history.items()} if last_hours else history

        some_low = suggest(with_low_days((2, 3, 4)), **every)["heat_loss_watts"]
        assert near(some_low, LOSS * 23 / 24) and "middle of the daily values" in some_low["basis"], some_low
        lowest, highest = [int(number) for number in some_low["basis"].split("between ")[-1].split(" W")[0].split(" and ")]
        assert abs(lowest - LOSS / 2) < 8 and abs(highest - LOSS) < 8, some_low
        # With few days the average is used, as the middle one could be unusual
        few = suggest(with_low_days((1, 2), last_hours=4 * 24 + 1), **every)["heat_loss_watts"]
        assert "middle" not in few["basis"] and "Single days" in few["basis"] and near(few, LOSS * 0.75 * 23 / 24, 0.08), few

        # Days with the heating off, such as when away, are left out, however many there are
        away = suggest(with_low_days(range(6), share=0), **every)["heat_loss_watts"]
        assert near(away, LOSS * 23 / 24) and "over 4 days" in away["basis"], away
        assert "days with the heating on, and there are 2" in suggest(with_low_days(range(8), share=0), **every)["heat_loss_watts"]["problem"]

        # Without a sensor for when the heating is on, or with one that is not understood, hot water doesn't move the curve
        for active in (None, "sensor.other"):
            curve = suggest(**{**every, "heating_active": active})["weather_compensation"]["value"]
            assert abs(float(curve[0][1]) - 45) < 1 and abs(float(curve[1][1]) - 25) < 1, curve

        assert "never showed the heating on" in suggest(**{**every, "heating_active": "sensor.other"})["heat_loss_watts"]["basis"]

        # A setpoint moves the curve, so what the controller had already moved is put back
        warm = make_history(now)
        warm["target"] = [{**record, "state": "22"} for record in warm["inside"]]
        moved = suggest(warm, **every, target_temperature="sensor.target", weather_compensation_setpoint=20)["weather_compensation"]["value"]
        plain = suggest(**every)["weather_compensation"]["value"]
        # The curve falls 1°C for each °C, so along it a move of 2°C lowers the flow by 4°C
        assert all(abs(float(before) - float(after) - 4) < 0.3 for (_, before), (_, after) in zip(plain, moved)), (plain, moved)

        # Heating that cycles, through meters that report late or in large steps
        for cycle in ((20, 40, 0.01, 1), (20, 40, 1, 1), (10, 20, 1, 1), (20, 40, 0.01, 15), (30, 30, 0.01, 60), (5, 55, 0.01, 1), (5, 55, 1, 1), (5, 55, 0.01, 5)):
            assert near(suggest(make_cycling_history(now, *cycle), heat_delivered="sensor.heat", heating_active="binary_sensor.active")["heat_loss_watts"], LOSS, 0.02), cycle
            # An hour of hot water a day is left out, unless the meter is read too rarely to tell them apart
            if cycle[3] < 15:
                assert near(suggest(make_cycling_history(now, *cycle, hot_water=6.0), heat_delivered="sensor.heat", heating_active="binary_sensor.active")["heat_loss_watts"], LOSS, 0.03), cycle

        # A water sensor at the heat pump sees the hot water runs, which the radiators don't. One on a radiator can still rise a little as the heating stops
        def with_water(rise):
            """Return the history with the water this much hotter while the heating is off."""
            history = make_history(now)
            water, history["water"] = history["water"], []
            for index, record in enumerate(water):
                if index % 24 != 3:
                    history["water"].append(record)
                    continue
                start = datetime.strptime(record["last_updated"], "%Y-%m-%dT%H:%M:%S%z")
                before = water[index - 1]["state"]
                for minutes, state in ((0, before), (1, float(before) + rise), (59, float(before) + rise)):
                    history["water"].append({**record, "state": str(state), "last_updated": (start + timedelta(minutes=minutes)).strftime("%Y-%m-%dT%H:%M:%S%z")})
            return history

        outlet = suggest(with_water(20), **every)["heat_output"]
        assert near(outlet, OUTPUT), outlet
        suggest(with_water(6), **every)
        radiator = PredheatSuggester(my_predbat)
        assert len(radiator.heating_water()[0]) == radiator.water[1] * 24 * 60, "a small rise is still the heating"

        # Only the days that Heating active covers count
        newer = make_history(now)
        newer["active"] = newer["active"][-4 * 24 :]
        assert near(suggest(newer, **every)["heat_loss_watts"], LOSS * 23 / 24, 0.07) and "over 3 days" in suggest(newer, **every)["heat_loss_watts"]["basis"]
        newer["active"] = newer["active"][-2 * 24 :]
        assert "3 days" in suggest(newer, **every)["heat_loss_watts"]["problem"]

        # One bad reading, one sensor of several with no history, and a meter in the wrong unit
        broken = make_history(now)
        broken["outside"][50]["state"] = "nan"
        assert near(suggest(broken, **every)["heat_loss_watts"], LOSS * 23 / 24)
        assert "problem" in suggest(**{**every, "internal_temperature": ["sensor.inside", "sensor.missing"]})["heat_loss_watts"]
        watt_hours = make_history(now)
        watt_hours["heat"] = [{**record, "state": str(float(record["state"]) * 1000)} for record in watt_hours["heat"]]
        assert "problem" in suggest(watt_hours, **every)["heat_loss_watts"]

        # Each one that can't be worked out says why
        assert all("problem" in result and "value" not in result for result in suggest().values())
        assert "Flow temperature" in suggest(**{**every, "flow_temp": 40})["weather_compensation"]["problem"]
        assert "cold enough" in suggest(make_history(now, mild=True), **every)["heat_loss_watts"]["problem"]
        mild = suggest(make_history(now, mild=True), **every)
        assert "vary" in mild["weather_compensation"].get("problem", ""), mild
        assert all("3 days" in result["problem"] for result in suggest(make_history(now, short=True), **every, heating_energy="sensor.heat", heating_cop=1).values())
        assert "doesn't follow" in suggest(**{**every, "flow_temp": "sensor.inside"})["weather_compensation"]["problem"]
        assert suggest(**{**every, "heat_delivered": "sensor.missing"})["heat_loss_watts"]["problem"]
        suggest(**{**every, "flow_temp": "sensor.gone", "heat_volume": "sensor.gone"})
        assert set(tracked) == {False}, "one look must not keep the history up to date for good"
        assert not warnings, "nothing here may change Predbat's status"
    finally:
        my_predbat.get_history_wrapper, my_predbat.get_state_wrapper, my_predbat.record_status = get_history, get_state, record_status
        if saved is None:
            my_predbat.args.pop("predheat", None)
        else:
            my_predbat.args["predheat"] = saved
    return False
