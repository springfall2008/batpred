"""The Predheat settings page of the modern interface: reading and saving its settings."""

import asyncio
import math
import re
from datetime import datetime, timedelta, timezone
from io import StringIO

from aiohttp import web

from config import PREDHEAT_SECTIONS, PREDHEAT_SETTINGS
from utils import ROOT_YAML_KEY, YAML_DUMP_WIDTH, dp1, dp2, is_entity_id, write_apps_yaml

ENTITY_PATTERN = re.compile(r"[a-z_][a-z0-9_]*\.[A-Za-z0-9_]+(\$\w+)?")
NUMBER_PATTERN = re.compile(r"-?(\d+\.?\d*|\.\d+)")
MAX_TABLE_POINTS = 200
MIN_SEASON_DAYS = 30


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

    async def summary(self, request):
        """Return what Predheat has worked out, as short cards for the top of the page."""
        predheat = getattr(self.interface.base, "predheat", None)
        # Its sensors keep their last values in Home Assistant when it is turned off or has yet to run
        if not getattr(predheat, "midnight_utc", None) or not self.interface.base.get_arg("predheat_enable", False):
            return web.json_response({"cards": []})
        try:
            cards = await asyncio.to_thread(self.cards, predheat)
        except Exception as error:
            self.interface.log(f"Warn: Unable to read the Predheat summary: {error}")
            return web.json_response({"message": "Unable to read the summary"}, status=500)
        return web.json_response({"cards": cards}, headers={"Cache-Control": "no-store"})

    def cards(self, predheat):
        """Build the summary cards from the sensors Predheat publishes, leaving out any that have no value."""

        def read(name, attribute=None):
            """Return a published value, as a number unless it is an attribute."""
            value = self.interface.get_state_wrapper(f"{predheat.prefix}.{name}", attribute=attribute)
            if attribute:
                return value
            try:
                value = float(value)
                return value if math.isfinite(value) else None
            except (TypeError, ValueError):
                return None

        def by_midnight(name):
            """Return the last value forecast for today."""
            today = predheat.midnight_utc.strftime("%Y-%m-%d")
            values = [value for stamp, value in sorted((read(name, "results") or {}).items()) if stamp.startswith(today)]
            return values[-1] if values else None

        def money(pence):
            """Return a cost in the user's currency."""
            return f"{self.interface.currency_symbols[0]}{pence / 100:.2f}"

        cards = []
        if self.current().get("heat_delivered") and predheat.mode != "gas":
            cop, today = read("heating_cop"), read("heating_cop", "today")
            if cop is None:
                cards.append({"label": "COP", "value": "Not yet", "detail": "Needs a full day and 10 kWh of heat"})
            else:
                days = read("heating_cop", "days")
                cards.append({"label": "COP", "value": f"{cop:.1f}", "detail": f"Over {days} days" + (f", {today:.1f} today" if today else "")})
            season, days = self.season_cop()
            if season:
                cards.append({"label": "Seasonal COP (SCOP)", "value": f"{season:.1f}", "detail": f"Over {days} days"})
            elif days is not None:
                cards.append({"label": "Seasonal COP (SCOP)", "value": "Not yet", "detail": f"{days} of the {MIN_SEASON_DAYS} days it needs"})

        for label, used, forecast, show in (("Energy today", read("heat_energy"), by_midnight("heat_energy"), lambda value: f"{dp1(value)} kWh"), ("Cost today", read("cost_today"), by_midnight("cost"), money)):
            if used is not None and self.current().get("heating_energy"):
                cards.append({"label": label, "value": show(used), "detail": f"{show(forecast)} expected by midnight" if forecast is not None else ""})
        inside, later = read("internal_temp"), read("internal_temp_h8")
        if inside is not None:
            cards.append({"label": "Indoors", "value": f"{dp1(inside)}{predheat.display_unit}", "detail": f"{dp1(later)}{predheat.display_unit} expected in 8 hours" if later is not None else ""})
        water = read("volume_temp")
        if water is not None:
            cards.append({"label": "Heating water", "value": f"{dp1(water)}{predheat.display_unit}", "detail": "" if self.current().get("volume_temp") else "Estimated"})
        return cards

    def season_cop(self):
        """
        Return the COP over up to a year and the days it covers, from the statistics Home Assistant keeps after its history is gone.
        The COP is None until there are enough days, and the days are None when the statistics can't be read.
        """
        config = self.current()
        sensors = []
        for name in ("heat_delivered", "heating_energy"):
            value = config.get(name)
            sensors.append([entity for entity in (value if isinstance(value, list) else [value]) if is_entity_id(entity) and "$" not in entity])
        if not all(sensors):
            return None, None
        reply = self.interface.call_service_wrapper(
            "recorder/get_statistics",
            start_time=(datetime.now(timezone.utc) - timedelta(days=365)).strftime("%Y-%m-%d %H:%M:%S"),
            statistic_ids=sensors[0] + sensors[1],
            period="day",
            types=["change"],
            units={"energy": "kWh"},
            return_response=True,
        )
        statistics = reply.get("statistics") if isinstance(reply, dict) else None
        if not isinstance(statistics, dict):
            return None, None
        # Only days that every sensor has, or energy from before the heat sensor was added would count against it
        changes = [[{day["start"]: day["change"] for day in statistics.get(entity, []) if day.get("change") is not None} for entity in entities] for entities in sensors]
        days = set.intersection(*(set(series) for entities in changes for series in entities))
        heat, used = [sum(series[day] for series in entities for day in days) for entities in changes]
        used *= self.interface.base.get_arg("heating_energy_scaling", 1.0, domain="predheat")
        cop = heat / used if used > 0 else 0
        return dp2(cop) if len(days) >= MIN_SEASON_DAYS and 1 <= cop <= 10 else None, len(days)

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
