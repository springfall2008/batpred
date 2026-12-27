"""Tests for the Predheat settings page's API (web_predheat.py)."""

import asyncio
import json
import os
import re
import tempfile
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from ruamel.yaml import YAML

from config import PREDHEAT_SECTIONS, PREDHEAT_SETTINGS
from predheat import PredHeat
from web_predheat import WebPredheat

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

    base = SimpleNamespace(get_arg=get_arg, get_arg_bool=lambda value: value in (True, "on", "true"))
    return WebPredheat(SimpleNamespace(args=args, base=base, prefix="predbat", log=lambda message: None, set_state_external=set_state_external))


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
    read = set(re.findall(r'(?:get_arg|get_temperature_arg|get_optional_number|minute_data_entity)\((?:now_utc, )?"(\w+)"', source))
    # Read elsewhere: the first three are not predheat settings, prefix renames the entities, and heat_cop is the old heating_cop
    read -= {"timezone", "predheat_enable", "next_volume_temp", "prefix", "heat_cop"}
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
    assert switches == [("switch.predbat_predheat_enable", True)]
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
    assert switches == [("switch.predbat_predheat_enable", False)] and Path("apps.yaml").read_text() == empty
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


def run_web_predheat_tests(my_predbat):
    """Run the Predheat settings page tests in a scratch directory, as the page writes apps.yaml in the current one."""
    print("**** Running web Predheat settings tests ****")
    check_settings_match_model()
    check_get()
    check_suggestions()
    previous = os.getcwd()
    with tempfile.TemporaryDirectory(prefix="predbat_test_predheat_") as directory:
        os.chdir(directory)
        try:
            check_group_save()
            check_refused()
            check_first_setup_and_switch()
        finally:
            os.chdir(previous)
    return False
