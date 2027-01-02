"""Tests for the Predheat settings page's API (web_predheat.py)."""

import asyncio
import json
import os
import re
import tempfile
from datetime import datetime, timezone
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from ruamel.yaml import YAML

from config import PREDHEAT_SECTIONS, PREDHEAT_SETTINGS
from predheat import PredHeat
from web import predheat_json_schema
from web_predheat import WebPredheat, convert_setting

APPS_YAML = """pred_bat:
  module: predbat
  # keep this comment
  prefix: predbat
  octopus_api_key: !secret octopus_key
  predheat:
    # and this one
    weather: weather.home
    external_temperature: sensor.outside
    internal_temperature: sensor.inside
    heat_cop: 3.5
    my_own_setting: 7
    weather_compensation:
      -20: 45.0
      20: 25.0
"""


class Request:
    """Minimal JSON request."""

    def __init__(self, data):
        """Capture the payload."""
        self.data = data

    async def json(self):
        """Return the payload."""
        return self.data


def make_page(args, switches):
    """Build the page over the given live settings, recording each switch it sets."""

    async def set_state_external(entity_id, value):
        """Record a switch change."""
        switches.append((entity_id, value))

    def get_arg(name, default=None, domain=None):
        """Read a live setting."""
        return args.get("predheat", {}).get(name, default) if domain else default

    def save_current_config():
        """Record that the switch was saved, and whether apps.yaml, which restarts Predbat, was still to be written."""
        switches.append(("saved", os.path.exists("apps.yaml.backup")))

    base = SimpleNamespace(save_current_config=save_current_config, get_arg_bool=lambda value: value in (True, "on", "true"))
    return WebPredheat(SimpleNamespace(args=args, base=base, get_arg=get_arg, prefix="predbat", log=print, set_state_external=set_state_external))


def save(page, payload):
    """Post a payload and return the status and decoded reply."""
    response = asyncio.run(page.post(Request(payload)))
    return response.status, json.loads(response.text)


def saved_section():
    """Read the predheat section back from apps.yaml."""
    yaml = YAML()
    return yaml.load(Path("apps.yaml").read_text())["pred_bat"].get("predheat")


def check_settings_match_model():
    """Every setting predheat.py reads is on the page, and the page has no others."""
    source = Path(__file__).parent.parent.joinpath("predheat.py").read_text()
    read = set(re.findall(r'(?:get_arg|get_temperature_arg|get_optional_number|get_optional_temperature|minute_data_entity)\((?:now_utc, )?"(\w+)"', source))
    # Read elsewhere: the first three are not predheat settings, prefix renames the entities, and heat_cop is the old heating_cop
    read -= {"timezone", "predheat_enable", "next_volume_temp", "prefix", "heat_cop"}
    # Only shown, so the forecast doesn't read it
    read.add("hot_water_temperature")
    assert read == set(PREDHEAT_SETTINGS), read ^ set(PREDHEAT_SETTINGS)
    assert {item["section"] for item in PREDHEAT_SETTINGS.values()} == set(PREDHEAT_SECTIONS)


def check_get():
    """Values are sent as text to edit, with lists and tables as rows, and the old heat_cop name is shown."""
    args = {"predheat": {"weather": "weather.home", "internal_temperature": "sensor.inside", "heat_cop": 3.5, "days_previous": [7, 14], "smart_thermostat": "on", "weather_compensation": {-3: 45.0, 15: 25}}}
    data = json.loads(asyncio.run(make_page(args, []).get(None)).text)
    values = {item["name"]: item["value"] for item in data["settings"]}
    assert data["configured"] and data["enabled"] is False
    assert values["internal_temperature"] == ["sensor.inside"] and values["days_previous"] == ["7", "14"]
    assert values["heating_cop"] == "3.5" and values["smart_thermostat"] is True and values["mode"] is None
    assert values["weather_compensation"] == [["-3", "45.0"], ["15", "25"]]
    assert json.loads(asyncio.run(make_page({}, []).get(None)).text)["configured"] is False


def check_group_save():
    """Several changes and the switch are written together, leaving the rest of apps.yaml alone."""
    Path("apps.yaml").write_text(APPS_YAML)
    switches = []
    changes = {
        "mode": "gas",
        "heat_volume": "75",
        "heat_loss_degrees": "0.03",
        "flow_temp": "number.boiler_flow",
        "heating_cop": "1",
        "smart_thermostat": True,
        "days_previous": ["7", "14"],
        "internal_temperature": ["sensor.a", "sensor.b"],
        "weather_compensation": [["15", "25"], ["-3.5", "45.5"]],
        "hysteresis": None,
    }
    status, reply = save(make_page({}, switches), {"changes": changes, "enabled": True})
    assert status == 200 and reply == {"success": True, "restarting": True}, reply
    assert switches == [("switch.predbat_predheat_enable", True), ("saved", False)], "the restart reads the switch back from what was saved"
    section = saved_section()
    assert (section["mode"], section["heat_volume"], section["heat_loss_degrees"], section["flow_temp"]) == ("gas", 75, 0.03, "number.boiler_flow")
    assert section["smart_thermostat"] is True and section["days_previous"] == [7, 14] and section["internal_temperature"] == ["sensor.a", "sensor.b"]
    assert section["heating_cop"] == 1 and "heat_cop" not in section, "the old name must not be left behind"
    assert section["my_own_setting"] == 7
    curve = section["weather_compensation"]
    assert list(curve.items()) == [(-3.5, 45.5), (15, 25)]
    assert PredHeat.interpolate(dict(curve), -2) < 45.5
    text = Path("apps.yaml").read_text()
    assert "# keep this comment" in text and "# and this one" in text and "!secret octopus_key" in text
    assert os.path.exists("apps.yaml.backup")


def check_comments_kept():
    """Changing or clearing settings leaves every comment and every other line of the file as it was."""
    template = Path(__file__).parent.parent.parent.parent.joinpath("templates", "predheat.yaml").read_text()
    layouts = {
        "template": template.replace("predbat:\n", "pred_bat:\n", 1) + "\n  # --- Car charging ---\n  # num_cars: 1\n  # car_charging_limit: 80\n",
        "end of file": "pred_bat:\n  predheat:\n    weather: weather.home # forecast\n    external_temperature: sensor.out\n    internal_temperature:\n      - sensor.a\n      # upstairs\n    # curve\n    weather_compensation: {-5: 45, 15: 30}\n    heat_volume: 75 # litres\n    # last note",
        "followed": "pred_bat:\n  predheat:\n    weather: weather.home\n    external_temperature: sensor.out\n    internal_temperature: sensor.a\n    weather_compensation:\n      -5: 45\n      15: 30\n    # after the curve\n\n  # next section\n  key: !secret name\n",
    }
    changes = {"weather_compensation": [["-5", "50"], ["15", "28"]], "internal_temperature": ["sensor.a", "sensor.b"], "heat_volume": "80", "heating_cop": None, "flow_difference_target": None, "days_previous": ["7", "14"], "emitter_exponent": "1.3"}
    for name, text in layouts.items():
        for names in list(changes) + [list(changes)]:
            chosen = {key: changes[key] for key in ([names] if isinstance(names, str) else names)}
            Path("apps.yaml").write_text(text)
            before = YAML().load(text)["pred_bat"]["predheat"]
            args = {"predheat": dict(before)}
            page = make_page(args, [])
            assert save(page, {"changes": chosen})[0] == 200, name
            after = Path("apps.yaml").read_text()
            comments = [line.strip() for line in text.splitlines() if line.strip().startswith("#")]
            assert [line.strip() for line in after.splitlines() if line.strip().startswith("#")] == comments, (name, names)
            section = saved_section()
            for key, value in before.items():
                assert key in chosen or section[key] == value, (name, names, key)
            for key, value in chosen.items():
                assert (key not in section) if value is None else section[key] == convert_setting(PREDHEAT_SETTINGS[key], value), (name, names, key)
            assert args["predheat"] == section, "the page shows what was saved if it is loaded before the restart"
            assert ("# litres" in after and "# forecast" in after) or name != "end of file"

    # One that can't be edited by line is still saved
    Path("apps.yaml").write_text("pred_bat: {predheat: {weather: weather.home, external_temperature: sensor.out, internal_temperature: sensor.a}}\n")
    assert save(make_page({"predheat": dict(YAML().load(Path("apps.yaml").read_text())["pred_bat"]["predheat"])}, []), {"changes": {"heat_volume": "80"}})[0] == 200 and saved_section()["heat_volume"] == 80


def check_other_forms():
    """A blank section loads, and what predheat.py reads can be shown, changed and kept in the apps.yaml editor."""
    for empty in ({"predheat": None}, {}):
        settings = json.loads(asyncio.run(make_page(empty, []).get(None)).text)
        assert settings["configured"] is False and all(not item["value"] for item in settings["settings"])
    page = make_page({"predheat": {"external_temperature": ["sensor.a", "sensor.b"], "volume_temp": 35}}, [])
    shown = {item["name"]: item for item in json.loads(asyncio.run(page.get(None)).text)["settings"]}
    assert shown["external_temperature"]["type"] == "entity_list" and shown["external_temperature"]["value"] == ["sensor.a", "sensor.b"]
    assert shown["target_temperature"]["type"] == "entity" and shown["volume_temp"]["value"] == "35"
    assert convert_setting(PREDHEAT_SETTINGS["external_temperature"], ["sensor.a", "sensor.b"]) == ["sensor.a", "sensor.b"]
    assert convert_setting(PREDHEAT_SETTINGS["volume_temp"], "40") == 40 and convert_setting(PREDHEAT_SETTINGS["volume_temp"], "sensor.water") == "sensor.water"
    for name in ("heat_pump_efficiency", "gas_efficiency"):
        try:
            convert_setting(PREDHEAT_SETTINGS[name], [["5", "0"]])
            raise AssertionError("an efficiency of 0 would stop the forecast")
        except ValueError:
            pass

    kinds = {int: "number", float: "number", bool: "boolean", str: "string", list: "array", dict: "object", type(None): "null"}
    schema = predheat_json_schema()
    working = {"days_previous": 7, "days_previous_weight": 1, "volume_temp": 35, "heating_active": False, "external_temperature": ["sensor.a"], "target_temperature": None, "weather_compensation": None, "smart_thermostat": 1, "forecast_days": 2.5}
    for name, value in working.items():
        assert kinds[type(value)] in schema[name]["type"], f"the editor must accept {name}: {value}"
    assert schema["mode"]["enum"] == ["gas", "pump", None]


def check_refused():
    """One bad value saves nothing, and every problem is reported against its own setting."""
    Path("apps.yaml").write_text(APPS_YAML)
    switches = []
    page = make_page({}, switches)
    bad = {
        "mode": "coal",
        "heat_volume": "0",
        "heat_loss_watts": "nan",
        "flow_temp": "forty",
        "run_every": "2.5",
        "forecast_days": "99",
        "weather": "home",
        "external_temperature": None,
        "smart_thermostat": "yes",
        "days_previous": ["7", ""],
        "internal_temperature": "sensor.a",
        "weather_compensation": [["1", "30"], ["1", "31"]],
        "gas_efficiency": [["1"]],
        "delta_correction": [["1.5", "1"]],
        "surprise": 1,
    }
    status, reply = save(page, {"changes": {**bad, "heat_output": "9000"}, "enabled": True})
    assert status == 400 and set(reply["errors"]) == set(bad), reply
    assert Path("apps.yaml").read_text() == APPS_YAML and not switches
    for payload in (None, [], {"changes": []}, {"enabled": "yes"}):
        assert save(page, payload)[0] == 400, payload

    # The minimum heat output can't be above the maximum, whichever is left at its default
    for changes in ({"heat_max_power": "4000"}, {"heat_min_power": "31000"}, {"heat_min_power": "5000", "heat_max_power": "4000"}):
        status, reply = save(page, {"changes": changes})
        assert status == 400 and set(reply["errors"]) == {"heat_min_power"}, reply
    assert "7000 W by default" in save(page, {"changes": {"heat_max_power": "4000"}})[1]["errors"]["heat_min_power"]
    for changes in ({"heat_min_power": "4000", "heat_max_power": "4000"}, {"heat_min_power": None, "heat_max_power": "sensor.most"}):
        assert save(page, {"changes": changes})[0] == 200, changes

    # A failed write puts the switch back
    switches.clear()
    with patch("web_predheat.write_apps_yaml", side_effect=OSError("No space left on device")):
        assert save(page, {"changes": {"heat_volume": "90"}, "enabled": True})[0] == 500
    assert [value for entity, value in switches if entity != "saved"] == [True, False], switches


def check_first_setup_and_switch():
    """A missing section is created only when it can run, and the switch alone doesn't touch apps.yaml."""
    empty = "pred_bat:\n  prefix: predbat\n"
    Path("apps.yaml").write_text(empty)
    switches = []
    page = make_page({}, switches)
    status, reply = save(page, {"changes": {"heat_volume": "75"}})
    assert status == 400 and set(reply["errors"]) == {"weather", "external_temperature", "internal_temperature"}
    assert save(page, {"enabled": True})[0] == 400 and not switches, "it can't run with no settings"
    assert save(page, {"enabled": False}) == (200, {"success": True, "restarting": False})
    assert switches[0] == ("switch.predbat_predheat_enable", False) and Path("apps.yaml").read_text() == empty
    needed = {"weather": "weather.home", "external_temperature": "sensor.out", "internal_temperature": ["sensor.in"]}
    assert save(page, {"changes": needed})[0] == 200 and dict(saved_section()) == needed
    assert save(page, {"changes": dict.fromkeys(needed)})[0] == 200 and saved_section() is None


def check_suggestions():
    """The suggestions are returned as they are, and a failure is a message rather than a broken page."""
    page = make_page({"predheat": {"weather": "weather.home"}}, [])
    page.interface.log = lambda message: None
    found = [{"name": "heat_output", "value": "9000", "basis": "history"}]

    def ask(page, suggest):
        """Ask for the suggestions with the history reader replaced."""
        with patch("predheat_suggest.PredheatSuggester", lambda base: SimpleNamespace(suggest=suggest)):
            response = asyncio.run(page.suggest(None))
        return response.status, json.loads(response.text)

    assert ask(page, lambda: found) == (200, {"suggestions": found})
    status, reply = ask(page, lambda: 1 / 0)
    assert status == 500 and "division by zero" in reply["message"]
    assert ask(make_page({}, []), lambda: found)[0] == 400, "there are no sensors to read yet"


def check_summary():
    """The cards show what Predheat published, and the seasonal COP only counts days that both sensors have."""
    today, tomorrow = "2026-01-05", "2026-01-06"
    states = {
        "predheat.heating_cop": ("3.42", {"today": 3.1, "days": 8}),
        "predheat.heat_energy": ("6.24", {"results": {f"{today}T23:50:00+0000": 11.4, f"{tomorrow}T09:00:00+0000": 15.0, f"{today}T12:00:00+0000": 6.3}}),
        "predheat.cost_today": ("152", {}),
        "predheat.cost": ("400", {"results": {f"{today}T23:50:00+0000": 283}}),
        "predheat.internal_temp": ("20.31", {}),
        "predheat.internal_temp_h8": ("19.9", {}),
        "predheat.external_temp": ("6.42", {"results": {f"{today}T12:00:00+0000": 6.4, f"{tomorrow}T05:00:00+0000": -1.26, f"{tomorrow}T13:00:00+0000": -4.0}}),
        "predheat.volume_temp": ("34.2", {}),
        "sensor.cylinder": ("48.52", {}),
    }
    config = {"heat_delivered": "sensor.heat", "heating_energy": ["sensor.used"], "hot_water_temperature": "sensor.cylinder"}
    page = make_page({"predheat": config}, [])
    enabled, calls, replies = [True], [], []
    get_arg = page.interface.get_arg
    page.interface.get_arg = lambda name, default=None, domain=None: enabled[0] if name == "predheat_enable" else get_arg(name, default, domain)
    page.interface.base.predheat = SimpleNamespace(prefix="predheat", mode="pump", display_unit="°C", midnight_utc=datetime(2026, 1, 5, tzinfo=timezone.utc))
    page.interface.get_state_wrapper = lambda entity, attribute=None, required_unit=None: states.get(entity, (None, {}))[1].get(attribute) if attribute else states.get(entity, (None, {}))[0]
    page.interface.read_temperature = lambda entity, unit: float(states[entity][0]) if states.get(entity, ("unavailable",))[0] != "unavailable" else None
    page.interface.currency_symbols = ["£", "p"]

    def call_service(service, **kwargs):
        """Record the request and return the next reply."""
        calls.append((service, kwargs))
        return replies[-1]

    page.interface.call_service_wrapper = call_service

    def cards(keep_season=False):
        """Return each card as its value and detail, looking the SCOP up again unless told to keep it."""
        page.season_expires = page.season_expires if keep_season else 0
        return {card["label"]: (card["value"], card["detail"]) for card in json.loads(asyncio.run(page.summary(None)).text)["cards"]}

    def statistics(days, heat=9.0):
        """A year of electricity, with heat for the latest days only."""
        return {"statistics": {"sensor.used": [{"start": day, "change": 3.0} for day in range(300)], "sensor.heat": [{"start": day, "change": heat} for day in range(300 - days, 300)] + [{"start": 1, "change": None}]}}

    replies.append(statistics(40))
    assert cards() == {
        "COP": ("3.4", "Over 8 days, 3.1 today"),
        "SCOP": ("3.0", "Over 40 days"),
        "Energy today": ("6.2 kWh", "11.4 kWh expected by midnight"),
        "Cost today": ("£1.52", "£2.83 expected by midnight"),
        "Indoors": ("20.3°C", "19.9°C expected in 8 hours"),
        "Outdoors": ("6.4°C", "-1.3°C lowest in the next 24 hours"),
        "Heating circuit water": ("34.2°C", "Estimated"),
        "Hot water": ("48.5°C", "In the cylinder"),
    }
    states["sensor.cylinder"] = ("unavailable", {})
    assert "Hot water" not in cards()
    assert calls[0][0] == "recorder/get_statistics" and calls[0][1]["statistic_ids"] == ["sensor.heat", "sensor.used"] and calls[0][1]["return_response"]

    # The page refreshes often, but a year of statistics is only read once an hour, or again after it failed
    looked_up = len(calls)
    assert cards(keep_season=True)["SCOP"] == ("3.0", "Over 40 days") and len(calls) == looked_up
    replies.append(None)
    cards()
    cards(keep_season=True)
    assert len(calls) == looked_up + 2

    # Several sensors are averaged, and each is in its own unit as the forecast reads it
    config["heating_energy"] = ["sensor.used", "sensor.used2"]
    config["heating_energy_scaling"] = 0.001
    replies.append({"statistics": {**statistics(40)["statistics"], "sensor.used": [{"start": day, "change": 2000.0} for day in range(300)], "sensor.used2": [{"start": day, "change": 4000.0} for day in range(300)]}})
    assert cards()["SCOP"] == ("3.0", "Over 40 days")
    del config["heating_energy_scaling"]
    config["heating_energy"] = ["sensor.used"]
    replies.append(statistics(40, heat=9000.0))
    assert cards()["SCOP"] == ("Not yet", "Not possible. Check both energy sensors are in kWh")

    # Too little to go on, and a Home Assistant without the action
    states["predheat.heating_cop"] = ("unknown", {"problem": "Needs a full day and 10 kWh of heat"})
    replies.append(statistics(12))
    assert cards()["COP"][0] == "Not yet" and cards()["SCOP"] == ("Not yet", "12 of the 30 days it needs")
    for reply in (None, False, {}, {"statistics": None}):
        replies.append(reply)
        assert "SCOP" not in cards(), reply
    replies.append({"statistics": {}})
    assert "no statistics" in cards()["SCOP"][1]

    del config["heat_delivered"], config["heating_energy"]
    states["predheat.volume_temp"] = ("unavailable", {})
    states["predheat.external_temp"] = ("6.42", {})
    assert set(cards()) == {"Indoors", "Outdoors"} and cards()["Outdoors"] == ("6.4°C", "")
    enabled[0] = False
    assert cards() == {}, "old values must not show while it is off"
    enabled[0] = True
    page.interface.base.predheat.midnight_utc = None
    assert cards() == {}, "old values must not show before its first run"
    page.interface.base.predheat = None
    assert cards() == {}, "Predheat is not set up"


def run_web_predheat_tests(my_predbat):
    """Run the Predheat settings page tests in a scratch directory, as the page writes apps.yaml in the current one."""
    print("**** Running web Predheat settings tests ****")
    check_settings_match_model()
    check_get()
    check_suggestions()
    check_summary()
    check_other_forms()
    previous = os.getcwd()
    with tempfile.TemporaryDirectory(prefix="predbat_test_predheat_") as directory:
        os.chdir(directory)
        try:
            check_group_save()
            check_comments_kept()
            check_refused()
            check_first_setup_and_switch()
        finally:
            os.chdir(previous)
    return False
