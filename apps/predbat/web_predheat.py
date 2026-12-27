"""The Predheat settings page of the modern interface: reading and saving its settings."""

import asyncio
import math
import re
from io import StringIO

from aiohttp import web

from config import PREDHEAT_SECTIONS, PREDHEAT_SETTINGS
from utils import ROOT_YAML_KEY, YAML_DUMP_WIDTH, write_apps_yaml

ENTITY_PATTERN = re.compile(r"[a-z_][a-z0-9_]*\.[A-Za-z0-9_]+(\$\w+)?")
NUMBER_PATTERN = re.compile(r"-?(\d+\.?\d*|\.\d+)")
MAX_TABLE_POINTS = 200


def _number(text, item, whole=False):
    """Convert text to a number within the setting's limits, raising ValueError with what to tell the user."""
    text = str(text).strip()
    if not NUMBER_PATTERN.fullmatch(text):
        raise ValueError("Enter a whole number." if whole else "Enter a number.")
    value = float(text)
    if not math.isfinite(value) or (whole and not value.is_integer()):
        raise ValueError("Enter a whole number." if whole else "Enter a number.")
    if "above" in item and value <= item["above"]:
        raise ValueError(f"Enter a number above {item['above']}.")
    if "min" in item and value < item["min"]:
        raise ValueError(f"Enter {item['min']} or more.")
    if "max" in item and value > item["max"]:
        raise ValueError(f"Enter {item['max']} or less.")
    return int(value) if whole or "." not in text else value


def _entity(text):
    """Check text could name a Home Assistant entity, raising ValueError if not."""
    text = str(text).strip()
    if not ENTITY_PATTERN.fullmatch(text):
        raise ValueError("Enter an entity, such as sensor.name.")
    return text


def convert_setting(item, value):
    """Convert one value from the page to what apps.yaml holds, raising ValueError with what to tell the user."""
    kind = item["type"]
    if kind in ("entity_list", "integer_list", "number_list", "table") and not isinstance(value, list):
        raise ValueError("Enter a list.")
    if kind == "entity":
        return _entity(value)
    if kind == "entity_list":
        return [_entity(entry) for entry in value]
    if kind in ("integer_list", "number_list"):
        return [_number(entry, item, whole=kind == "integer_list") for entry in value]
    if kind == "boolean":
        if not isinstance(value, bool):
            raise ValueError("Choose on or off.")
        return value
    if kind == "choice":
        if value not in item["allowed"]:
            raise ValueError("Choose one of: " + ", ".join(item["allowed"]) + ".")
        return value
    if kind == "table":
        if len(value) > MAX_TABLE_POINTS:
            raise ValueError("Too many points.")
        table = {}
        for point in value:
            if not isinstance(point, list) or len(point) != 2:
                raise ValueError("Enter both numbers for each point.")
            # predheat.py looks the other tables up in whole degrees
            key = _number(point[0], {"min": -100, "max": 200}, whole=not item.get("fractions"))
            if key in table:
                raise ValueError(f"{key} is entered twice.")
            table[key] = _number(point[1], {})
        return dict(sorted(table.items()))
    if ENTITY_PATTERN.fullmatch(str(value).strip()):
        return str(value).strip()
    return _number(value, item, whole=kind == "integer")


class WebPredheat:
    """Serve and save the predheat section of apps.yaml for the Predheat settings page."""

    def __init__(self, interface):
        """Keep the web interface, which holds the live settings and Home Assistant access."""
        self.interface = interface

    def current(self):
        """Return the live predheat section, or an empty one before it is set up."""
        config = self.interface.args.get("predheat")
        return config if isinstance(config, dict) else {}

    async def get(self, request):
        """Return each setting with its value, and whether Predheat is turned on."""
        config = self.current()
        settings = []
        for name, item in PREDHEAT_SETTINGS.items():
            value = config.get(name)
            if name == "heating_cop" and value is None:
                # The older name, which predheat.py still reads
                value = config.get("heat_cop")
            if item["type"] == "table":
                value = [[str(key), str(entry)] for key, entry in value.items()] if isinstance(value, dict) else None
            elif item["type"].endswith("_list") and value is not None:
                value = [str(entry) for entry in (value if isinstance(value, list) else [value]) if entry is not None]
            elif item["type"] == "boolean":
                # Can be on/off text or an entity, so show what it currently means
                value = self.interface.base.get_arg_bool(self.interface.base.get_arg(name, False, domain="predheat"))
            elif value is not None:
                value = str(value)
            settings.append({"name": name, "value": value, **item})
        return web.json_response(
            {"configured": bool(config), "enabled": bool(self.interface.base.get_arg("predheat_enable", False)), "sections": [{"id": key, "title": title} for key, title in PREDHEAT_SECTIONS.items()], "settings": settings},
            headers={"Cache-Control": "no-store"},
        )

    async def suggest(self, request):
        """Return the settings that can be worked out from the history of the saved sensors. Changes nothing."""
        # Imported here so that starting Predbat doesn't load it
        from predheat_suggest import PredheatSuggester

        if not self.current():
            return web.json_response({"message": "Set up Predheat and save it first."}, status=400)
        try:
            results = await asyncio.to_thread(lambda: PredheatSuggester(self.interface.base).suggest())
        except Exception as error:
            self.interface.log(f"Warn: Unable to work out the Predheat settings: {error}")
            return web.json_response({"message": f"Unable to work out the settings: {error}"}, status=500)
        return web.json_response({"suggestions": results}, headers={"Cache-Control": "no-store"})

    async def post(self, request):
        """
        Save every change in one go: {"changes": {name: value, or null to remove it}, "enabled": true or false}.
        Nothing is written unless all of it is valid. Writing apps.yaml is what restarts Predbat.
        """
        try:
            payload = await request.json()
        except (ValueError, TypeError):
            payload = None
        changes = payload.get("changes", {}) if isinstance(payload, dict) else None
        enabled = payload.get("enabled") if isinstance(payload, dict) else None
        if not isinstance(changes, dict) or not (enabled is None or isinstance(enabled, bool)):
            return web.json_response({"success": False, "message": "Invalid request"}, status=400)

        converted, errors = {}, {}
        for name, value in changes.items():
            if name not in PREDHEAT_SETTINGS:
                errors[name] = "Unknown setting."
            elif value is None or value == "" or value == []:
                converted[name] = None
            else:
                try:
                    converted[name] = convert_setting(PREDHEAT_SETTINGS[name], value)
                except ValueError as error:
                    errors[name] = str(error)

        # Imported here so that starting Predbat doesn't load it
        from ruamel.yaml import YAML

        yaml = YAML()
        yaml.preserve_quotes = True
        yaml.width = YAML_DUMP_WIDTH
        try:
            with open("apps.yaml", "r") as handle:
                data = yaml.load(handle)
            root = data[ROOT_YAML_KEY]
        except Exception as error:
            return web.json_response({"success": False, "message": f"Unable to read apps.yaml: {error}"}, status=500)
        section = root.get("predheat")
        if not isinstance(section, dict):
            section = {}

        after = {**section, **converted}
        if enabled or (converted and any(value is not None for value in after.values())):
            for name, item in PREDHEAT_SETTINGS.items():
                if item.get("required") and not after.get(name):
                    errors.setdefault(name, "Predheat needs this to run.")
        if errors:
            return web.json_response({"success": False, "message": "Nothing was saved. Correct the settings marked below.", "errors": errors}, status=400)

        try:
            if converted:
                for name, value in converted.items():
                    if value is None:
                        section.pop(name, None)
                    else:
                        section[name] = value
                    if name == "heating_cop":
                        section.pop("heat_cop", None)
                if section:
                    root["predheat"] = section
                else:
                    root.pop("predheat", None)
                stream = StringIO()
                yaml.dump(data, stream)
                write_apps_yaml(stream.getvalue())
                self.interface.log("Predheat settings saved to apps.yaml: {}".format(", ".join(converted)))
            if enabled is not None:
                await self.interface.set_state_external(f"switch.{self.interface.prefix}_predheat_enable", enabled)
        except Exception as error:
            self.interface.log(f"ERROR: Failed to save the Predheat settings: {error}")
            return web.json_response({"success": False, "message": f"Unable to save: {error}"}, status=500)
        return web.json_response({"success": True, "restarting": bool(converted)})
