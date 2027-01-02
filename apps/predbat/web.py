# -----------------------------------------------------------------------------
# Predbat Home Battery System
# Copyright Trefor Southwell 2026 - All Rights Reserved
# This application maybe used for personal use only and not for commercial use
# -----------------------------------------------------------------------------
# fmt off
# pylint: disable=consider-using-f-string
# pylint: disable=line-too-long
# pylint: disable=attribute-defined-outside-init
#
# This code creates a web server and serves up the Predbat web pages


"""Built-in web dashboard server.

Provides the PredBat web interface using aiohttp, serving dashboard pages,
configuration editors, entity browsers, plan visualisations, and REST API
endpoints. Includes 50+ HTTP routes for monitoring and control.
"""

from aiohttp import web
import asyncio
import base64
import os
import os.path
import secrets
import sys
import re
from datetime import datetime, timedelta, timezone
import json
import math
import html as html_module
import urllib.parse
import traceback
import bisect
import threading
import io
from io import StringIO
import hashlib
import copy
import yaml as pyyaml


class LazyWebHelper:
    """
    Stands in for the web_helper module until a page first needs one of its HTML, CSS or JavaScript builders.

    web_helper is almost all page text (hundreds of kilobytes of string literals), so importing it when the web
    server starts holds that text in memory for a Predbat nobody has opened a page on. Looking an attribute up on
    this object imports the module on the first call and returns the real function from then on.
    """

    def __getattr__(self, name):
        """
        Return the named builder from web_helper, importing the module the first time it is asked for
        """
        if name.startswith("_"):
            raise AttributeError(name)
        import web_helper as helper_module

        return getattr(helper_module, name)


web_helper = LazyWebHelper()

from utils import (
    strptime_aware,
    calc_percent_limit,
    str2time,
    dp0,
    dp2,
    dp4,
    format_time_ago,
    get_now_from_cumulative,
    get_override_time_from_string,
    history_attribute,
    is_entity_id,
    minute_data,
    prune_today,
    mask_secret_args,
    MaskedArgs,
    redact_log_line,
    mask_secret_yaml_text,
    read_predbat_log,
    classify_log_line,
    log_entry_start,
    log_entry_text,
    log_line_included,
    predbat_log_file_prev,
    is_secret_key,
    PackedRates,
    convert_temperature,
    temperature_scale,
    write_apps_yaml,
)
from utils import is_data_numerical, ROOT_YAML_KEY, SECRET_MASK, YAML_DUMP_WIDTH, parse_yaml_path, resolve_nested_yaml_value, update_nested_yaml_value  # noqa: F401 - re-exported: moved to utils.py, agent_tools.py/chat_tools.py must not import from web.py
from const import (
    TIME_FORMAT,
    TIME_FORMAT_DAILY,
    TIME_FORMAT_HA,
    MANUAL_RATE_MAX_MINUTES,
    MANUAL_TIME_MAX_MINUTES,
    BATTERY_RATE_GRID_HALF_LIFE_DAYS,
    BATTERY_RATE_GRID_MAX,
    BATTERY_RATE_GRID_MIN_CELLS,
    BATTERY_RATE_GRID_MIN_DAYS,
    BATTERY_RATE_GRID_RUN_MINUTES,
    BATTERY_RATE_GRID_SEGMENT_MINUTES,
    BATTERY_RATE_GRID_TEMP_MAX,
    BATTERY_RATE_GRID_TEMP_MIN,
    BATTERY_RATE_GRID_UNKNOWN_TEMP,
    EXPORT_STATUS_NONE,
    EXPORT_STATUS_TARGET,
    EXPORT_STATUS_FREEZE,
    PREDICT_STEP,
)

STARTUP_GRACE_MINUTES = 15  # /api/status: how long after a start Predbat may go without finishing a run before it counts as unhealthy
CURVE_EVIDENCE_DAYS = 90  # Curves page: evidence segments up to this old are drawn on the grids
CURVE_TEMPERATURE_MARGIN = 5  # Curves page: the grids are drawn this many degrees either side of the evidence
RATES_CHART_IMPORT_COLOR = "#008FFB"  # Rates chart: the Import line and its forecast range (ApexCharts' first default colour)
RATES_CHART_EXPORT_COLOR = "#00E396"  # Rates chart: the Export line and its forecast range (ApexCharts' second default colour)
PLOTLY_GL3D_URL = "https://cdn.jsdelivr.net/npm/plotly.js-gl3d-dist-min@2.35.2/plotly-gl3d.min.js"  # loaded on the Curves page only
PREDHEAT_CHARTS = ("PredHeat", "PredHeatCost", "PredHeatCalibration")  # Charts menu pages drawn from PredHeat's own entities, listed only while PredHeat is on
from predbat import THIS_VERSION, THIS_VERSION_DISPLAY
from component_base import ComponentBase
from config import APPS_SCHEMA, CONFIG_ITEMS, PREDHEAT_SETTINGS
from battery_curve import charge_day
from battery_rate_grid import rate_grid_curve, rate_grid_table
from compare import check_compare_list
import debug_history
from web_metrics_dashboard import get_metrics_dashboard_css, get_metrics_dashboard_body
from predbat_metrics import metrics_handler, metrics_json_handler, metrics, PROMETHEUS_AVAILABLE
from web_theme import WebTheme
from web_house import WebHouse
from web_predheat import WebPredheat
from web_pv_calibration_data import pv_calibration_chart_data
from marginal import MARGINAL_EXTRA_KWH_LEVEL_NAMES, MARGINAL_EXTRA_KWH_LEVELS


def YAML(*args, **kwargs):  # noqa: N802 - keeps the ruamel class name so every call site reads as before
    """
    Build a ruamel.yaml parser, importing ruamel only when the first one is needed.
    Only the apps.yaml editor and the discovery download use it, so a Predbat that never serves those pages never loads ruamel.
    """
    from ruamel.yaml import YAML as RuamelYAML

    return RuamelYAML(*args, **kwargs)


# Overview Solar & Weather card: how long a fetched forecast is reused, and the forecast fields it keeps
WEATHER_FORECAST_CACHE_SECONDS = 15 * 60
WEATHER_FORECAST_FIELDS = ("datetime", "condition", "temperature", "templow", "precipitation", "precipitation_probability", "cloud_coverage")


class LazyPage:
    """
    Stands in for a web page object (the annual and chat pages) until a request first needs it.

    The page's module, and everything that module imports, is loaded by the factory on first use rather than when the web
    server starts, so a Predbat nobody opens those pages on never holds that code in memory.
    """

    def __init__(self, factory):
        """
        Keep the factory that builds the real page; nothing is imported or built yet
        """
        self._factory = factory
        self._page = None

    def loaded(self):
        """
        Return True once the real page has been built
        """
        return self._page is not None

    def get(self):
        """
        Return the real page, building it (and importing its module) on the first call
        """
        if self._page is None:
            self._page = self._factory()
        return self._page

    def __getattr__(self, name):
        """
        Route handlers (html_*) come back as coroutine functions that build the page on their first request,
        so aiohttp can register them as routes without the page existing; any other attribute builds the page now
        """
        if name.startswith("_"):
            raise AttributeError(name)
        if name.startswith("html_"):

            async def handler(request):
                """
                Hand the request to the real page's handler of the same name
                """
                return await getattr(self.get(), name)(request)

            handler.__name__ = name
            return handler
        return getattr(self.get(), name)


def make_annual_page(web_interface):
    """
    Build the annual page, importing web_annual (and the annual engine behind it) only now
    """
    from web_annual import AnnualPage

    return AnnualPage(web_interface)


def make_chat_page(web_interface):
    """
    Build the chat page, importing web_chat (and the chat agent and its tools behind it) only now
    """
    from web_chat import WebChat

    return WebChat(web_interface)


# How many of the newest debug-history snapshots the dashboard's one-click archive bundles.
# debug_history_count reaches 500 since #5070 and the archive is built in memory, so this is the
# point where a single download stops being practical - not a limit on what is retained on disk.
DEBUG_HISTORY_DOWNLOAD_MAX = 16
BROWSE_PREVIEW_MAX_BYTES = 1024 * 1024  # Browse page: larger files are offered as a download rather than rendered (matches the modern UI)


# Content type of every file extension html_modern_ui_asset() serves. Its filename pattern is built from
# this map, so an extension cannot be served without a type
UI_ASSET_CONTENT_TYPES = {
    ".html": "text/html",
    ".js": "text/javascript",
    ".css": "text/css",
    ".webp": "image/webp",
    ".svg": "image/svg+xml",
    ".png": "image/png",
    ".woff2": "font/woff2",
}
UI_ASSET_FILENAME_PATTERN = re.compile(r"predbat_ui(?:_[A-Za-z0-9_.-]+)?\.(?:" + "|".join(re.escape(extension[1:]) for extension in UI_ASSET_CONTENT_TYPES) + ")")


class UIFileResponse(web.FileResponse):
    """Keep compressed UI files safe for persistent ingress connections."""

    async def _start_compression(self, request):
        """Avoid compressed trailers on responses that must have no body."""
        # aiohttp otherwise writes an empty compressed stream after the 304/HEAD headers.
        if request.method != "HEAD" and self.status != 304:
            await super()._start_compression(request)


class BrowseFileResponse(web.FileResponse):
    """Send exactly the requested file, never a pre-compressed sibling."""

    def _get_file_path_stat_encoding(self, accept_encoding):
        """Ignore Accept-Encoding so a download of X never serves X.gz or X.br in its place."""
        return super()._get_file_path_stat_encoding("")


def _optional_float(value):
    """Return a finite float for an optional Home Assistant value, otherwise None."""
    try:
        result = float(value)
    except (TypeError, ValueError):
        return None
    return result if result == result and abs(result) != float("inf") else None


def _apps_schema_case_insensitive(word):
    """Spell a word as a case-insensitive JSON Schema regex, which has no flags."""
    return "".join("[{}{}]".format(char.lower(), char.upper()) if char.isalpha() else char for char in word)


# A boolean setting read through get_arg() with a boolean default also takes text, which get_arg_bool()
# converts ("on", "true", "yes", "enable(d)", "connected" are on, any other text is off), and an entity id,
# which get_arg() resolves first. Accept those words and their opposites; other text is most likely a typo.
APPS_SCHEMA_BOOLEAN_TEXT = "^(?:{}|[a-z_]+\\.[a-z0-9_{{}}]+)$".format("|".join(_apps_schema_case_insensitive(word) for word in ["on", "off", "true", "false", "yes", "no", "enable", "enabled", "disable", "disabled", "connected", "disconnected"]))

# A CONFIG_ITEMS switch set in apps.yaml becomes the item's default, which the config loader reads as on only
# for "on", "true" or "enable" and as off for any other text: so accept those and their opposites alone.
APPS_SCHEMA_SWITCH_TEXT = "^(?:{})$".format("|".join(_apps_schema_case_insensitive(word) for word in ["on", "off", "true", "false", "enable", "disable"]))


def _apps_schema_value(spec):
    """Convert one Predbat validation spec to JSON Schema."""
    scalar_types = {
        "none": {"type": "null"},
        "integer": {"type": "integer"},
        "float": {"type": "number"},
        "string": {"type": "string"},
        "boolean": {"type": ["boolean", "string"], "pattern": APPS_SCHEMA_BOOLEAN_TEXT},
        "dict": {"type": "object"},
        "sensor": {"type": ["string", "array"], "x-ha-entity": True, "items": {"type": ["string", "number", "boolean"], "x-ha-entity": True}},
        "integer_list": {"type": ["integer", "array"], "items": {"type": "integer"}},
        "float_list": {"type": ["number", "array"], "items": {"type": "number"}},
        "string_list": {"type": ["string", "array"], "items": {"type": "string"}},
        "boolean_list": {"type": ["boolean", "string", "array"], "pattern": APPS_SCHEMA_BOOLEAN_TEXT, "items": {"type": ["boolean", "string"], "pattern": APPS_SCHEMA_BOOLEAN_TEXT}},
        "dict_list": {"type": ["object", "array"], "items": {"type": "object"}},
        "sensor_list": {"type": ["string", "number", "boolean", "array"], "x-ha-entity": True, "items": {"type": ["string", "number", "boolean"], "x-ha-entity": True}},
        "int_float_dict": {"type": "object", "additionalProperties": {"type": "number"}},
    }
    choices = [copy.deepcopy(scalar_types[item]) for item in spec.get("type", "string").split("|") if item in scalar_types]
    if "entries" in spec:
        for choice in choices:
            if "items" not in choice:
                choice["items"] = copy.deepcopy(choice)
                choice["type"] = (choice["type"] if isinstance(choice["type"], list) else [choice["type"]]) + ["array"]
    if spec.get("or_auto"):
        choices.append({"const": "auto"})
    schema = choices[0] if len(choices) == 1 else {"anyOf": choices}
    if spec.get("allowed"):
        schema = {"enum": spec["allowed"]}
    if "min" in spec:
        schema["minimum"] = spec["min"]
    if "max" in spec:
        schema["maximum"] = spec["max"]
    return schema


def predheat_json_schema():
    """
    Describe the predheat section for the apps.yaml editor, which offers entity names where x-ha-entity is set.
    An error stops the whole file being saved, so this allows every form predheat.py reads: a single value for a list, a list
    for a sensor, a fixed value in place of one, and a setting left blank.
    """
    entity = {"type": ["string", "number", "boolean", "array", "null"], "x-ha-entity": True, "items": {"type": "string", "x-ha-entity": True}}
    number = {"type": ["number", "string", "null"]}
    number_list = {"type": ["number", "array", "null"], "items": {"type": "number"}}
    kinds = {
        "entity": entity,
        "entity_list": entity,
        "number": number,
        "integer": number,
        "boolean": {"type": ["boolean", "number", "string", "null"]},
        "integer_list": number_list,
        "number_list": number_list,
        "table": {"type": ["object", "null"]},
    }
    return {name: {**({"enum": item["allowed"] + [None]} if item["type"] == "choice" else kinds[item["type"]]), "description": item["description"]} for name, item in PREDHEAT_SETTINGS.items()}


def component_field_type(config_key):
    """Return the input the component editors use for one apps.yaml setting, which is also how a save converts its value.

    A setting that takes several types is edited as a list if it can be one, otherwise as the first type declared.
    """
    types = APPS_SCHEMA.get(config_key, {}).get("type", "").split("|")
    for list_type in ("string_list", "integer_list"):
        if list_type in types:
            return list_type
    if types[0] in ("boolean", "integer", "float"):
        return types[0]
    if types[0] in ("dict", "dict_list"):
        return "dict"
    # A setting that is also a Home Assistant entity, such as pv_scaling, is declared in CONFIG_ITEMS instead
    item_type = next((item.get("type") for item in CONFIG_ITEMS if item.get("name") == config_key), None)
    return {"switch": "boolean", "input_number": "float"}.get(item_type, "text")


def build_apps_json_schema():
    """Build the editor JSON Schema for a Predbat apps.yaml file."""
    properties = {
        "module": {"type": "string", "const": "predbat", "description": "AppDaemon module to load for this app. Predbat must use the value 'predbat'."},
        "class": {"type": "string", "const": "PredBat", "description": "Python application class AppDaemon starts. Predbat must use the value 'PredBat'."},
        "dependencies": {"type": "array", "items": {"type": "string"}, "description": "Names of other AppDaemon apps that must finish starting before Predbat is initialised."},
        "prefix": {
            "type": "string",
            "default": "predbat",
            "pattern": "^[a-z][a-z0-9_]*$",
            "description": "Prefix added to every Home Assistant entity Predbat creates. Change it only when running multiple instances; use lowercase letters, numbers and underscores.",
        },
        "timezone": {"type": "string", "default": "Europe/London", "description": "IANA timezone used to align tariffs, forecasts and plan times, for example Europe/London."},
        "template": {**_apps_schema_value({"type": "boolean"}), "description": "Marks the file as the unconfigured example template. Remove this setting after replacing the example entities and credentials."},
    }
    config_by_name = {item.get("name"): item for item in CONFIG_ITEMS if item.get("name")}
    for name, spec in APPS_SCHEMA.items():
        value_schema = _apps_schema_value(spec)
        value_schema["description"] = spec["description"]
        properties[name] = value_schema

    for name, item in config_by_name.items():
        value_schema = properties.get(name)

        if value_schema is None:
            item_type = item.get("type")
            if item_type == "switch":
                value_schema = {"type": ["boolean", "string"], "pattern": APPS_SCHEMA_SWITCH_TEXT}
            elif item_type == "input_number":
                value_schema = {"type": "number"}
            elif item_type == "select":
                value_schema = {"type": "string"}
            else:
                continue

            properties[name] = value_schema

        # Prefer the proper CONFIG_ITEMS description
        if item.get("description"):
            value_schema["description"] = item["description"]
        elif not value_schema.get("description"):
            value_schema["description"] = item.get(
                "friendly_name",
                name.replace("_", " ").capitalize(),
            )

        if "min" in item:
            value_schema["minimum"] = item["min"]
        if "max" in item:
            value_schema["maximum"] = item["max"]
        if isinstance(item.get("options"), list):
            value_schema["enum"] = list(item["options"])
            if "default" in item and item["default"] not in value_schema["enum"]:
                value_schema["enum"].append(item["default"])
        if isinstance(item.get("default"), (str, int, float, bool, list, dict)):
            value_schema["default"] = item["default"]

    # Describing the nested keys lets the editor offer the same Home Assistant entity autocomplete inside
    # the predheat block, instead of encouraging duplicate Overview settings.
    properties["predheat"].update({"properties": predheat_json_schema(), "additionalProperties": True})

    # Only the AppDaemon loader keys must be written in the file. APPS_SCHEMA "required" items such as
    # load_today are often bound at runtime by a cloud integration (GE Cloud, Fox, Solis, ...), so their
    # templates omit them; the engine checks those after binding and only warns.
    required = ["module", "class"]
    return {
        "$schema": "https://json-schema.org/draft/2020-12/schema",
        "$id": "https://predbat.local/apps.schema.json",
        "title": "Predbat apps.yaml",
        "type": "object",
        "properties": {"pred_bat": {"$ref": "#/$defs/predbatApp"}},
        "required": ["pred_bat"],
        "additionalProperties": True,
        "$defs": {
            "predbatApp": {
                "type": "object",
                "properties": properties,
                "required": required,
                "additionalProperties": True,
            }
        },
    }


# The /entity history table has a row per half hour, each expanding to the 5-minute slots inside it
HISTORY_TABLE_ROW_MINUTES = 30
HISTORY_TABLE_SLOT_MINUTES = 5

# /entity and /api/entity_history: the history ranges on offer, in days, and the one used when none is asked for
ENTITY_HISTORY_DAYS = (1, 2, 3, 4, 5, 7, 10, 14, 21, 30, 60, 90)
ENTITY_HISTORY_DEFAULT_DAYS = 7

# /api/entity_history: the most points sent for one line, and the most characters for one value. A state is at most
# 255 characters, so only a list or dictionary attribute is ever cut, which could otherwise repeat in every row.
ENTITY_CHART_MAX_POINTS = 4000
ENTITY_VALUE_MAX_LENGTH = 255

# Height in px of the row render_chart() reserves above each chart for the ApexCharts toolbar, so the toolbar
# no longer sits on top of the legend (#6529). The toolbar's 24px icons plus their padding fit inside it.
CHART_TOOLBAR_ROW_PX = 32

# Where the Components page's discovery pop-up shows each record container (coordinator.CONTAINER_SPEC)
# and sub-record (SECTION_SPEC): in the at-a-glance summary, in this order, or only in the folded full
# record. Fields inside a container need no entry here - the summary renders whatever a container holds.
# A container this page has never been told about still reaches the summary (see
# _discovery_glance_html), but test_component_discovery_places_every_container fails until it is placed.
DISCOVERY_GLANCE_CONTAINERS = ("hardware_ids", "account_ids", "info", "ratings", "coverage", "tariff", "capabilities")
DISCOVERY_FOLDED_CONTAINERS = ("entities", "extra_entities")

# Status-map entries (Coordinator._component_status) for a component with nothing to show, in words:
# the short form for a card's Discovery line, and a sentence for the pop-up. A load_error entry is filed
# whether or not the component ever had a reporter - there is no instance left to ask - so its sentence
# must not claim one was expected (storage, web and db can fail to load too).
DISCOVERY_STATUS_TEXT = {"no_report": "has not reported yet", "not_started": "not started", "load_error": "failed to load"}
DISCOVERY_STATUS_SENTENCE = {
    "no_report": "This component has not reported yet.",
    "not_started": "This component has not started, so it has not reported yet.",
    "load_error": "This component failed to load.",
}


def history_value_at(records, stamps, when):
    """
    Return the value an entity held at an instant - its most recent record at or before it - or "-" before its first.

    records is a list of (timestamp, value) ordered oldest first, stamps the same timestamps alone, for bisecting.
    """
    index = bisect.bisect_right(stamps, when)
    return records[index - 1][1] if index else "-"


def history_period_kind(records, stamps, start, end):
    """
    Classify what an entity did over the period (start, end].

    Returns "changed" when it left the period on a different value from the one it entered with, "reverted"
    when it left on the same value but held another somewhere inside, and None when it held one value
    throughout. An entity's first record is where its history starts, not a change.
    """
    first = bisect.bisect_right(stamps, start)
    last = bisect.bisect_right(stamps, end)
    if first == last:
        return None
    entered = records[first - 1][1] if first else records[first][1]
    if records[last - 1][1] != entered:
        return "changed"
    if any(value != entered for _, value in records[first:last]):
        return "reverted"
    return None


def floor_to_history_slot(when):
    """Round a UTC instant down to its 5-minute slot. Every UTC offset is a multiple of 15 minutes, so this is a local 5-minute mark too."""
    return when.replace(minute=when.minute - when.minute % HISTORY_TABLE_SLOT_MINUTES, second=0, microsecond=0)


def floor_to_local_half_hour(when, local_tz):
    """Round an instant down to the start of its half hour on the local clock, returned in UTC (so UTC+05:45 rows start on :00 and :30 too)."""
    local = when.astimezone(local_tz)
    return local.replace(minute=local.minute - local.minute % HISTORY_TABLE_ROW_MINUTES, second=0, microsecond=0).astimezone(timezone.utc)


def build_entity_history_table_data(entity_selections, entity_data_fetch, local_tz=timezone.utc):
    """
    Build the /entity history table: 30-minute rows, newest first, each expanding to its 5-minute slots.

    entity_selections: list of {"entity_id": ..., "attribute": ...} (attribute may be None for state)
    entity_data_fetch: dict of entity_id -> history as returned by get_history_with_now(), i.e. [[record, ...]]
    local_tz: the timezone rows are laid out on and labelled in - HA/DB history is UTC

    Every cell shows the value at the time on its left, never a sample taken inside its period: summarising
    a window by its last sample let one stray "Lost" record at 21:57 make a whole row read "Lost", and that
    carried forward into every later row. A cell's colour says what happened since the slot before it, so a
    row covers its own line and the detail slots it expands to: "changed" (pink) when the value moved and
    stayed moved, "reverted" (blue) when it moved and came back. A change therefore marks the row it
    happened in, and expanding that row shows the 5-minute slot it happened at.

    A row is headed by the newest slot of its half hour - the half-hour mark that ends it, or for the
    newest row the newest record's own time - and expands to the slots before it within that half hour. Heading
    rows by their oldest slot hid the latest value under the top row and made an expanded table read
    17:30, 17:55, 17:50 ... rather than newest to oldest all the way down.

    Rows run without gaps from the first record to the newest across all selections, and never past it -
    the newest is normally the current state get_history_with_now() appends, so nothing in the future shows.

    Returns a list of rows, newest first:
      {"time": datetime, "cells": [(value, kind), ...], "details": [{"time": datetime, "cells": [...]}, ...]}
    with a cell per selection, kind being "changed", "reverted" or None, and details newest first.
    """
    slot = timedelta(minutes=HISTORY_TABLE_SLOT_MINUTES)
    row_length = timedelta(minutes=HISTORY_TABLE_ROW_MINUTES)
    entity_records = []
    all_stamps = []

    for selection in entity_selections:
        attribute = selection["attribute"]
        history = entity_data_fetch.get(selection["entity_id"])
        records = []
        for item in (history[0] if history else None) or []:
            if "last_updated" not in item:
                continue
            try:
                last_updated_stamp = str2time(item["last_updated"]).astimezone(timezone.utc)
            except (ValueError, TypeError):
                continue
            all_stamps.append(last_updated_stamp)

            if attribute:
                attributes = item.get("attributes")
                # A record with no attributes at all says nothing about this one, rather than that it became None
                if not isinstance(attributes, dict):
                    continue
                state = attributes.get(attribute, None)
            else:
                state = item.get("state", None)

            if state is None:
                state = "None"
            records.append((last_updated_stamp, state))

        # The raw strings mix UTC history with the local-time "now" record get_history_with_now() appends
        records.sort(key=lambda record: record[0])
        entity_records.append((records, [record[0] for record in records]))

    if not all_stamps:
        return []

    def cells_for(when, period_start, period_end):
        """Each selection's value at when, and what it did over (period_start, period_end]."""
        return [(history_value_at(records, stamps, when), history_period_kind(records, stamps, period_start, period_end)) for records, stamps in entity_records]

    # A record shows from the first slot at or after it. The table ends on the newest record's own time rather
    # than the slot before it: that record is normally the current state, and waiting for the next 5-minute
    # mark left it off the table for up to 5 minutes.
    oldest = min(all_stamps)
    newest = max(all_stamps)
    first_slot = floor_to_history_slot(oldest)
    if first_slot < oldest:
        first_slot += slot
    first_slot = min(first_slot, newest)

    # Each row covers the half hour (row_end - row_length, row_end], the first being the one holding first_slot
    rows = []
    row_end = floor_to_local_half_hour(first_slot, local_tz)
    if row_end < first_slot:
        row_end += row_length
    while row_end - row_length < newest:
        row_start = row_end - row_length
        row_time = min(row_end, newest)
        details = []
        detail_time = floor_to_history_slot(row_time)
        if detail_time == row_time:
            detail_time -= slot
        while detail_time > row_start and detail_time >= first_slot:
            details.append({"time": detail_time.astimezone(local_tz), "cells": cells_for(detail_time, detail_time - slot, detail_time)})
            detail_time -= slot
        rows.append({"time": row_time.astimezone(local_tz), "cells": cells_for(row_time, row_start, row_time), "details": details})
        row_end += row_length

    rows.reverse()
    return rows


def history_row_shown(rows, index):
    """
    Decide whether a build_entity_history_table_data() row is shown in the /entity table and its CSV.

    Only a pure duplicate is hidden: a row holding the same values as the row before it, with nothing
    changing during it. The newest and oldest rows are always kept. A row that merely reads differently
    from the one before it is kept even though nothing changed inside its own half hour - hiding it left
    "N unchanged slots" holding a value the row beneath them never showed, and lost the value from the
    CSV, which has no detail rows to find it in.
    """
    if index == 0 or index == len(rows) - 1:
        return True
    row = rows[index]
    if any(kind for _, kind in row["cells"]):
        return True
    return [value for value, _ in row["cells"]] != [value for value, _ in rows[index + 1]["cells"]]


def render_entity_history_rows(rows, num_cols):
    """
    Render the /entity history table body from build_entity_history_table_data() rows.

    Each 30-minute row is clickable and followed by its hidden 5-minute detail rows. Pure duplicate rows
    (see history_row_shown()) are folded into an "N unchanged slots hidden" separator, so the table
    opens on its changes.
    """
    cell_classes = {"changed": ' class="changed-cell"', "reverted": ' class="reverted-cell"'}
    text = ""
    row_index = 0
    skipped_count = 0

    for i, row in enumerate(rows):
        if not history_row_shown(rows, i):
            skipped_count += 1
            continue

        if skipped_count > 0:
            col_span = 1 + num_cols
            text += f'<tr class="gap-row"><td colspan="{col_span}" style="text-align:center; font-style:italic; font-size:0.85em; color:var(--text-secondary,#888); border-top:2px dashed #aaa; border-bottom:2px dashed #aaa; padding:4px;">— {skipped_count} unchanged slot{"s" if skipped_count != 1 else ""} hidden —</td></tr>\n'
            skipped_count = 0

        # Main 30-minute row (clickable)
        text += f'<tr class="history-row" onclick="toggleDetailRow({row_index})" id="row_{row_index}">'
        text += f"<td>▶ {row['time'].strftime(TIME_FORMAT)}</td>"
        for value, kind in row["cells"]:
            text += f"<td{cell_classes.get(kind, '')}>{html_module.escape(str(value))}</td>"
        text += "</tr>\n"

        # Detail rows: the earlier 5-minute slots of the half hour leading up to this row, newest first
        for detail in row["details"]:
            text += f'<tr class="detail-row" id="detail_{row_index}">'
            text += f"<td>  {detail['time'].strftime(TIME_FORMAT)}</td>"
            for value, kind in detail["cells"]:
                text += f"<td{cell_classes.get(kind, '')}>{html_module.escape(str(value))}</td>"
            text += "</tr>\n"

        row_index += 1

    return text


def entity_selections_from_query(query):
    """
    Read the entities and attributes chosen in a request's entity_id and entity_attribute parameters.

    The two are paired by position. entity_attribute is a comma separated list, an empty name meaning the state.

    Returns a list of {"entity_id": ..., "attribute": ...}, one per attribute, attribute being None for the state.
    """
    entity_attributes = query.getall("entity_attribute", [])
    entity_selections = []
    for i, entity_id in enumerate(query.getall("entity_id", [])):
        if entity_id:
            attr_string = entity_attributes[i] if i < len(entity_attributes) else ""
            for attr in attr_string.split(","):
                entity_selections.append({"entity_id": entity_id, "attribute": attr.strip() or None})
    return entity_selections


def is_on_off_history(history, attribute=None):
    """Return True when every value an entity or attribute held is on/off or true/false, ignoring the times it was unavailable."""
    values = set()
    for item in (history[0] if history else None) or []:
        value = (item.get("attributes") or {}).get(attribute) if attribute else item.get("state")
        if value is not None:
            values.add(str(value).lower())
    values -= {"unavailable", "unknown"}
    return bool(values) and values <= {"on", "off", "true", "false"}


def entity_state_ranges(history_chart):
    """
    Turn a {timestamp: state} series into the runs it held each state for: a list of (start_ms, end_ms, state), oldest first.

    Every sample is folded into a range: unlike a numerical series, thinning a state series does not
    merely lower the resolution, it rewrites history. Sampling the records by array index used to alias
    a flapping state away entirely whenever the step kept landing on one phase of the flap, leaving the
    chart asserting a single multi-day run that the history table flatly contradicted.
    Only transitions produce a range, so an entity that rarely changes stays cheap.
    """
    # Sort by the instant each record represents rather than by its raw timestamp text:
    # HA/DB history is UTC while get_history_with_now() appends the current state stamped
    # in local time, so a string sort can order records by their offset instead of by time.
    samples = []
    for timestamp_str, state in history_chart.items():
        try:
            samples.append((int(str2time(timestamp_str).timestamp() * 1000), str(state)))
        except (ValueError, TypeError):
            continue
    samples.sort(key=lambda sample: sample[0])

    ranges = []
    for timestamp_ms, state in samples:
        if ranges:
            ranges[-1][1] = timestamp_ms
        if not ranges or ranges[-1][2] != state:
            ranges.append([timestamp_ms, timestamp_ms, state])
    return [tuple(state_range) for state_range in ranges]


def distinct_entry_names(entries):
    """
    Name each split_entities_for_charting() entry, adding the entity ID to any name that more than one of them has.

    Friendly names do collide - every GivEnergy Cloud inverter publishes a "Status" sensor, for
    instance - and entries sharing a name could not be told apart on a chart.
    """
    names = [entry["name"] for entry in entries]
    return ["{} ({})".format(name, entry["entity_id"]) if names.count(name) > 1 else name for name, entry in zip(names, entries)]


def entity_line_points(history_chart):
    """
    Turn a {timestamp: number} series into [[ms, value], ...] for a chart, oldest first.

    A long series is thinned to about ENTITY_CHART_MAX_POINTS by keeping only the lowest and highest
    value of each run of neighbours, so a brief spike still shows.
    """
    points = sorted([int(str2time(stamp).timestamp() * 1000), value] for stamp, value in history_chart.items())
    if len(points) <= ENTITY_CHART_MAX_POINTS:
        return points
    size = math.ceil(len(points) * 2 / ENTITY_CHART_MAX_POINTS)
    thinned = []
    for start in range(0, len(points), size):
        run = points[start : start + size]
        thinned.extend(sorted([min(run, key=lambda point: point[1]), max(run, key=lambda point: point[1])]))
    # The newest point is the current value
    return thinned + [points[-1]]


def entity_value_text(value):
    """Return a state or attribute as text, cut to ENTITY_VALUE_MAX_LENGTH characters."""
    text = str(value)
    return text if len(text) <= ENTITY_VALUE_MAX_LENGTH else text[: ENTITY_VALUE_MAX_LENGTH - 1] + "…"


def split_entities_for_charting(entities, entity_data_fetch, on_off_as_timeline=False):
    """
    Fetch each entity's history and split a unit group into numeric vs non-numeric entries.

    Deciding numeric-vs-timeline per entity (rather than once for the whole group, from
    whichever entity happened to be processed last) means a numeric entity doesn't end up
    silently rendered as a broken timeline chart just because another entity sharing the same
    unit group is non-numerical.

    entities: list of {"id": entity_id, "friendly_name": ..., "attribute": ...}
    entity_data_fetch: dict of entity_id -> history as returned by get_history_with_now()
    on_off_as_timeline: treat an on/off entity as states rather than as a line between 0 and 1

    Returns (numeric_entries, timeline_entries), each a list of
    {"name": display_name, "friendly_name": ..., "entity_id": ..., "data": history_chart}.
    """
    numeric_entries = []
    timeline_entries = []

    for entity_info in entities:
        entity_id = entity_info["id"]
        friendly_name = entity_info["friendly_name"]
        attribute = entity_info.get("attribute")

        history = entity_data_fetch.get(entity_id)
        is_numerical = is_data_numerical(history, attribute=attribute)
        if on_off_as_timeline and is_on_off_history(history, attribute=attribute):
            is_numerical = False

        if attribute:
            history_chart = history_attribute(history, state_key=attribute, attributes=True, is_numerical=is_numerical)
            display_name = f"{friendly_name} ({attribute})"
        else:
            history_chart = history_attribute(history, is_numerical=is_numerical)
            display_name = friendly_name

        if not history_chart:
            continue

        entry = {"name": display_name, "friendly_name": friendly_name, "entity_id": entity_id, "data": history_chart}
        (numeric_entries if is_numerical else timeline_entries).append(entry)

    return numeric_entries, timeline_entries


def resolve_group_unit_and_name(entity_id, dashboard_values, live_unit=None, live_friendly_name=None):
    """
    Resolve the unit_of_measurement/friendly_name to group and label an entity by for the
    /entity charts.

    Prefers Predbat's own dashboard_values cache, falling back to a caller-supplied live HA
    lookup (mirroring html_get_entity_text's fallback) for entities Predbat doesn't track
    itself - e.g. inverter control entities that are selectable on this page but were never
    published via dashboard_item(), which otherwise silently grouped every such entity into
    "(no unit)" regardless of their real HA unit.

    live_unit/live_friendly_name should only be looked up by the caller when entity_id isn't
    in dashboard_values, since that's the only case they're used.
    """
    attributes = dashboard_values.get(entity_id, {}).get("attributes", {})
    if entity_id in dashboard_values:
        unit = attributes.get("unit_of_measurement") or ""
        friendly_name = attributes.get("friendly_name") or ""
    else:
        unit = live_unit or ""
        friendly_name = live_friendly_name or ""
    return unit or "(no unit)", friendly_name or entity_id


def subtract_series(base, subtract, max_gap_seconds=300):
    """Subtract one time series from another, matching on nearest time rather than on exact timestamp.

    The two series come from different entities, which Home Assistant records independently - their
    samples land a moment apart and prune_today() keys each result on its own source timestamp, so a
    dict lookup by key misses essentially every time and silently subtracts nothing, leaving two
    identical lines on the chart.

    Nearest rather than most-recent-at-or-before: both are published in the same cycle, so the skew
    between them is jitter rather than a real time difference, and it falls either way. Taking only
    the earlier sample would pair a load reading with a car value from the previous cycle whenever the
    jitter went the wrong way - visible the moment the car stops, where a stale reading would wipe out
    the whole house figure for one point.

    Clamped at zero: the two sensors run on their own cadences, so one can momentarily exceed the
    other, and that has to read as nothing left rather than as negative power.

    Matching is bounded by max_gap_seconds, one publish cycle. Beyond that the nearest sample is not
    evidence of anything - a car sensor that stopped reporting hours ago would otherwise keep being
    subtracted from every later point, wiping out the house figure for as long as it stayed away.

    Args:
    - base: {timestamp: value} to subtract from
    - subtract: {timestamp: value} to subtract, may be empty
    - max_gap_seconds: how far a sample may be from a base point and still count

    Returns:
    - dict: same keys as base, or empty when there is nothing to subtract
    """
    if not base or not subtract:
        return {}
    points = sorted((str2time(stamp), value) for stamp, value in subtract.items())
    times = [point[0] for point in points]
    result = {}
    for stamp, value in base.items():
        when = str2time(stamp)
        index = bisect.bisect_left(times, when)
        candidates = []
        if index < len(points):
            candidates.append(points[index])
        if index > 0:
            candidates.append(points[index - 1])
        other = 0
        if candidates:
            nearest = min(candidates, key=lambda point: abs((point[0] - when).total_seconds()))
            if abs((nearest[0] - when).total_seconds()) <= max_gap_seconds:
                other = nearest[1]
        result[stamp] = dp4(max(value - other, 0))
    return result


# Pages that can change settings or expose configuration, which ask for the web login when web_username and
# web_password are set (GH#6103): the WhatIf, Chat, Settings and Advanced menus plus their data/download endpoints.
# Every write (POST etc.) is protected as well, whatever its path, so the data-viewing pages stay open.
WEB_AUTH_PROTECTED_PREFIXES = (
    "/annual",
    "/chat",
    "/apps",
    "/config",
    "/component",
    "/discovery",
    "/browse",
    "/internals",
    "/api/annual",
    "/api/apps",
    "/api/config",
    "/api/components",
    "/api/discovery",
    "/api/browse",
    "/api/internals",
    "/api/predheat",
    "/kraken_key",
    "/ui/kraken_key",
    "/download",
    "/debug_",
)
# POST /api/login only hands a token to a reverse proxy as a cookie and checks nothing, so it needs no login
WEB_AUTH_EXEMPT_PATHS = ("/api/login",)


class WebInterface(ComponentBase):
    """Built-in web dashboard server using aiohttp.

    Serves the PredBat dashboard with 50+ HTTP routes for monitoring,
    configuration, entity browsing, plan visualisation, and REST API
    endpoints. Supports plugin endpoint registration.
    """

    def initialize(self, web_port, web_username=None, web_password=None, web_enable=True):
        self.default_page = "./dash"
        self.web_port = web_port
        self.default_log = "warnings"

        # Optional HTTP Basic login for the pages that change settings (GH#6103). YAML can hand us an int
        # for an all-digit password, so both are stringified; an empty value counts as not set.
        self.web_username = str(web_username) if web_username not in (None, "") else ""
        self.web_password = str(web_password) if web_password not in (None, "") else ""

        self.solar_generation = None
        self.weather_forecast_cache = None

        # Plugin registration system
        self.registered_endpoints = []
        self.registered_pages = {}

        self.annual_page = LazyPage(lambda: make_annual_page(self))
        self.chat_page = LazyPage(lambda: make_chat_page(self))
        self.theme_page = WebTheme(self)
        self.house_page = WebHouse(self)
        self.predheat_page = WebPredheat(self)

    def web_auth_enabled(self):
        """Return True when a web username or password is configured, so the login gate is active."""
        return bool(self.web_username or self.web_password)

    def web_auth_required(self, request):
        """Return True if this request must carry the web login: any write, or a read of a settings/advanced page."""
        if request.path in WEB_AUTH_EXEMPT_PATHS:
            return False
        if request.method not in ("GET", "HEAD", "OPTIONS"):
            return True
        return request.path.startswith(WEB_AUTH_PROTECTED_PREFIXES)

    def web_auth_valid(self, request):
        """Check the request's HTTP Basic credentials against web_username and web_password in constant time."""
        if not (self.web_username and self.web_password):
            # Half configured: fail closed rather than quietly leaving the pages open
            return False
        header = request.headers.get("Authorization", "")
        scheme, _, encoded = header.partition(" ")
        if scheme.lower() != "basic":
            return False
        try:
            username, _, password = base64.b64decode(encoded.strip(), validate=True).decode("utf-8").partition(":")
        except (ValueError, UnicodeDecodeError):
            return False
        # Evaluate both comparisons so a wrong username takes as long to reject as a wrong password
        username_ok = secrets.compare_digest(username.encode(), self.web_username.encode())
        password_ok = secrets.compare_digest(password.encode(), self.web_password.encode())
        return username_ok and password_ok

    @web.middleware
    async def cross_site_middleware(self, request, handler):
        """Refuse changes a browser sends on behalf of another site (cross-site request forgery), with or without a login."""
        if request.method not in ("GET", "HEAD", "OPTIONS") and request.headers.get("Sec-Fetch-Site", "same-origin") not in ("same-origin", "none"):
            return web.Response(status=403, text="Cross-site request refused")
        return await handler(request)

    @web.middleware
    async def auth_middleware(self, request, handler):
        """Ask for the web login on protected requests, and pass everything else straight through."""
        if self.web_auth_enabled() and self.web_auth_required(request) and not self.web_auth_valid(request):
            return web.Response(status=401, text="Login required", headers={"WWW-Authenticate": 'Basic realm="Predbat", charset="UTF-8"'})
        return await handler(request)

    def register_endpoint(self, path, handler, method="GET"):
        """
        Register a new endpoint with the web interface

        Args:
            path (str): URL path for the endpoint (e.g., '/metrics')
            handler (callable): Async handler function
            method (str): HTTP method ('GET', 'POST', etc.)
        """
        self.registered_endpoints.append({"path": path, "handler": handler, "method": method.upper()})
        self.log(f"Registered endpoint: {method.upper()} {path}")

    def register_page(self, page_id, title, path, icon=None, handler=None):
        """Register a plugin page under Predbat's reserved /plugin/ URL namespace."""
        if not isinstance(path, str) or not path or path.startswith("//") or any(char in path for char in ("?", "#", "\\", "\x00")):
            raise ValueError("Plugin page paths must be a safe plugin-local path")
        path_parts = path.strip("/").split("/")
        if not path_parts or any(part in ("", ".", "..") for part in path_parts):
            raise ValueError("Plugin page paths must be a safe plugin-local path")
        if not asyncio.iscoroutinefunction(handler):
            raise ValueError("Plugin page handler must be asynchronous")
        if not isinstance(page_id, str) or not re.fullmatch(r"[A-Za-z0-9_-]+", page_id):
            raise ValueError("Plugin page IDs must contain only letters, numbers, underscores or hyphens")
        if page_id in self.registered_pages:
            raise ValueError("Plugin page IDs must be unique")
        route_path = "/plugin/" + "/".join(path_parts)
        if any(page["path"] == route_path for page in self.registered_pages.values()):
            raise ValueError("Plugin page paths must be unique")
        if any(endpoint["path"] == route_path for endpoint in self.registered_endpoints):
            raise ValueError("Plugin page paths must not also be registered as an endpoint")
        if icon is not None and (not isinstance(icon, str) or not icon or not icon.replace("-", "").isalnum()):
            raise ValueError("Plugin page icons must be Material Design Icons names")
        page = {"id": page_id, "title": title, "path": route_path, "icon": icon, "handler": handler}
        self.registered_pages[page_id] = page
        self.log(f"Registered plugin page: {title} ({route_path})")

    async def plugin_page_fragment(self, request, page):
        """Call a plugin page handler and check its result is an HTML fragment.

        Returns (fragment, None) on success, or (None, response) when the handler's own non-200
        response should be passed through or its result breaks the fragment contract. Shared by
        the classic page shell and the modern interface's fragment API so both enforce one contract.
        """
        result = await page["handler"](request)

        if isinstance(result, web.Response):
            if result.status != 200:
                return None, result
            if result.content_type != "text/html":
                return None, web.Response(status=500, text="Plugin page handlers must return an HTML fragment")
            fragment = result.text
        elif isinstance(result, str):
            fragment = result
        else:
            return None, web.Response(status=500, text="Plugin page handlers must return an HTML string or text/html response")

        lowered = fragment.lower()
        if re.search(r"<!doctype\b|<\s*(?:html|head|body)\b", lowered):
            return None, web.Response(status=500, text="Plugin page handlers must return a fragment, not a complete HTML document")

        return fragment, None

    async def html_plugin_page(self, request, page):
        """Render a plugin's HTML fragment inside Predbat's standard page shell."""
        fragment, error = await self.plugin_page_fragment(request, page)
        if error is not None:
            return error

        # The shell's links are relative to Predbat's root, which is one or more levels above /plugin/<path>
        root = "../" * (page["path"].count("/") - 1)
        header = re.sub(r"""(["'])\./""", r"\1" + root, self.get_header(page["title"]))
        return web.Response(
            text=header + '<main class="plugin-page-content">' + fragment + "</main></body></html>",
            content_type="text/html",
        )

    async def html_api_plugin_page(self, request):
        """Return a plugin page's bare HTML fragment for the modern interface to place in its own shell.

        The page is chosen by ?id=<page_id>; the whole request, query string included, is passed to the
        plugin's handler, so a plugin page reads its own query parameters the same way in either interface.
        """
        page = self.registered_pages.get(request.query.get("id", ""))
        if page is None:
            return web.Response(status=404, text="Plugin page not found")

        fragment, error = await self.plugin_page_fragment(request, page)
        if error is not None:
            return error

        return web.Response(text=fragment, content_type="text/html", headers={"Cache-Control": "no-store"})

    def plugin_page_summaries(self):
        """Return the registered plugin pages for the modern navigation, without their handlers."""
        return [{"id": page["id"], "title": page["title"], "icon": page["icon"]} for page in self.registered_pages.values()]

    def subtract_daily(self, hist1, hist2):
        """
        Subtract the values in hist2 from hist1
        """
        results = {}
        for key in hist1:
            if key in hist2:
                results[key] = hist1[key] - hist2[key]
            else:
                results[key] = hist1[key]
        return results

    def history_daily_at_hour(self, history_raw, hour_limit=3):
        """
        For each calendar day (local time), return the last recorded entity state
        whose local hour falls in [0, hour_limit).  This captures the result of
        the overnight compare run (which completes around 1am) without being
        influenced by any later manual re-runs during the day.
        Returns {YYYY-MM-DD: float} with values in the raw unit of the entity state.
        """
        results = {}
        if not isinstance(history_raw, list) or not history_raw:
            return results
        history = history_raw[0] if isinstance(history_raw[0], list) else history_raw
        for item in history:
            last_updated = item.get("last_updated")
            state = item.get("state")
            if not last_updated or state in (None, "unavailable", "unknown"):
                continue
            try:
                state = float(state)
            except (ValueError, TypeError):
                continue
            try:
                ts = str2time(last_updated).astimezone()
            except (ValueError, TypeError):
                continue
            if ts.hour >= hour_limit:
                continue
            day_str = ts.strftime(TIME_FORMAT_DAILY)
            # Keep the latest record within the overnight window for this day
            results[day_str] = state
        return results

    def average_cost_window(self, daily_pence, days):
        """
        Return the mean daily cost (in pence) and the number of days with data
        over the last `days` calendar days, excluding today.
        Returns (None, 0) when there are no data points in the window.
        """
        today = self.now_utc.astimezone().date()
        total = 0.0
        count = 0
        for d in range(1, days + 1):
            day_str = (today - timedelta(days=d)).strftime(TIME_FORMAT_DAILY)
            if day_str in daily_pence:
                total += daily_pence[day_str]
                count += 1
        return ((total / count), count) if count else (None, 0)

    def rolling_7d_average(self, daily_pence):
        """
        For every date that has a data point, compute the 7-day trailing average
        (the mean of that day and up to 6 preceding days that have data).
        Returns {YYYY-MM-DD: float} in the same unit as daily_pence (pence),
        only for days where at least one data point exists in the window.
        """
        if not daily_pence:
            return {}
        from datetime import date as date_cls

        # Sort dates so we can iterate chronologically
        sorted_days = sorted(daily_pence.keys())
        results = {}
        for day_str in sorted_days:
            try:
                anchor = date_cls.fromisoformat(day_str)
            except (ValueError, TypeError):
                continue
            total = 0.0
            count = 0
            for d in range(7):
                candidate = (anchor - timedelta(days=d)).strftime(TIME_FORMAT_DAILY)
                if candidate in daily_pence:
                    total += daily_pence[candidate]
                    count += 1
            if count:
                results[day_str] = dp2(total / count)
        return results

    def _register_annual_routes(self, app):
        """Register the Annual tab's routes on ``app``.

        Split out from start() so a test can register these onto a bare aiohttp
        Application and assert they exist, without booting a real TCP listener -
        the constructor for that Application performs no network I/O of its own.
        """
        app.router.add_get("/annual", self.annual_page.html_annual)
        app.router.add_post("/annual", self.annual_page.html_annual_post)
        app.router.add_post("/annual_reset", self.annual_page.html_annual_reset)
        app.router.add_post("/annual_array", self.annual_page.html_annual_array)
        app.router.add_post("/annual_delete", self.annual_page.html_annual_delete)
        app.router.add_get("/annual_cost_preview", self.annual_page.html_annual_cost_preview)
        app.router.add_post("/annual_run", self.annual_page.html_annual_run)
        app.router.add_get("/annual_status", self.annual_page.html_annual_status)
        app.router.add_post("/annual_cancel", self.annual_page.html_annual_cancel)
        app.router.add_get("/annual_download", self.annual_page.html_annual_download)
        app.router.add_get("/annual_plan", self.annual_page.html_annual_plan)
        app.router.add_get("/annual_view", self.annual_page.html_annual_view)
        app.router.add_get("/annual_compare", self.annual_page.html_annual_compare)
        app.router.add_get("/api/annual", self.annual_page.html_api_annual)
        app.router.add_post("/api/annual", self.annual_page.html_api_annual_post)
        app.router.add_get("/api/annual_runs", self.annual_page.html_api_annual_runs)
        app.router.add_get("/api/annual_results", self.annual_page.html_api_annual_results)

    def chat_enabled(self):
        """Return whether the chat component is configured and running."""
        components = getattr(self.base, "components", None)
        return bool(components and components.get_component("chat"))

    def _register_chat_routes(self, app):
        """Register the Chat tab's routes on ``app``, unconditionally.

        Split out of start() the same way the annual routes are, so a test can assert the routes
        exist against a bare aiohttp Application without opening a socket.

        These must be registered regardless of whether chat is configured yet: phase 0 (which
        builds this Application and starts the site) runs before phase 1 (which initialises the
        chat component), so gating on chat_enabled() here would freeze the router with the routes
        permanently absent. Each handler already checks self.agent and returns 404 "Chat is not
        configured" when the component is not up yet - that per-request check is what stands in
        for a boot-time gate.
        """
        app.router.add_get("/chat", self.chat_page.html_chat)
        app.router.add_get("/chat/conversations", self.chat_page.html_chat_conversations)
        app.router.add_post("/chat/conversations", self.chat_page.html_chat_create)
        app.router.add_post("/chat/rename", self.chat_page.html_chat_rename)
        app.router.add_post("/chat/delete", self.chat_page.html_chat_delete)
        app.router.add_get("/chat/history", self.chat_page.html_chat_history)
        app.router.add_post("/chat/system-context", self.chat_page.html_chat_system_context)
        app.router.add_post("/chat/send", self.chat_page.html_chat_send)
        app.router.add_get("/chat/stream", self.chat_page.html_chat_stream)
        app.router.add_post("/chat/confirm", self.chat_page.html_chat_confirm)
        app.router.add_post("/chat/cancel", self.chat_page.html_chat_cancel)
        app.router.add_get("/chat/models", self.chat_page.html_chat_models)
        app.router.add_post("/chat/model", self.chat_page.html_chat_model)
        app.router.add_get("/chat/status", self.chat_page.html_chat_status)
        app.router.add_post("/chat/status", self.chat_page.html_chat_status_post)
        app.router.add_get("/chat/providers", self.chat_page.html_chat_providers)
        app.router.add_post("/chat/providers", self.chat_page.html_chat_providers_post)
        app.router.add_post("/chat/providers/models", self.chat_page.html_chat_provider_models)
        app.router.add_post("/chat/provider", self.chat_page.html_chat_provider_select)

    async def start(self):
        # Start the web server
        if self.web_auth_enabled():
            app = web.Application(middlewares=[self.cross_site_middleware, self.auth_middleware])
            if not (self.web_username and self.web_password):
                self.log("Warn: web_username and web_password must both be set, until then the Web Interface refuses every protected request")
        else:
            app = web.Application(middlewares=[self.cross_site_middleware])
        app.router.add_get("/", self.html_default)
        app.router.add_get("/plan", self.html_plan_legacy)
        app.router.add_get("/log", self.html_log)
        app.router.add_get("/apps", self.html_apps)
        app.router.add_post("/apps", self.html_apps_post)
        app.router.add_get("/apps_value", self.html_apps_value)
        app.router.add_post("/apps_display", self.html_apps_display)
        app.router.add_get("/charts", self.html_charts_legacy)
        app.router.add_get("/config", self.html_config)
        app.router.add_get("/entity", self.html_entity)
        app.router.add_post("/entity", self.html_entity_post)
        app.router.add_post("/config", self.html_config_post)
        app.router.add_get("/dash", self.html_dash_legacy)
        app.router.add_post("/dash", self.html_dash_post)
        app.router.add_get("/dash_content", self.html_dash_content)
        app.router.add_get("/components", self.html_components)
        app.router.add_get("/discovery", self.html_discovery)
        app.router.add_get("/api/discovery", self.html_api_discovery)
        app.router.add_get("/component_discovery", self.html_component_discovery)
        app.router.add_get("/component_entities", self.html_component_entities)
        app.router.add_post("/component_restart", self.html_component_restart)
        app.router.add_get("/component_config", self.html_component_config)
        app.router.add_post("/component_config_save", self.html_component_config_save)
        app.router.add_get("/debug_yaml", self.html_debug_yaml)
        app.router.add_get("/debug_log", self.html_debug_log)
        app.router.add_get("/debug_apps", self.html_debug_apps)
        app.router.add_get("/debug_apps_live", self.html_debug_apps_live)
        app.router.add_get("/debug_plan", self.html_debug_plan)
        app.router.add_get("/debug_history_list", self.html_debug_history_list)
        app.router.add_get("/debug_history_download", self.html_debug_history_download)
        app.router.add_get("/debug_history_download_recent", self.html_debug_history_download_recent)
        app.router.add_get("/compare", self.html_compare)
        app.router.add_post("/compare", self.html_compare_post)
        self._register_annual_routes(app)
        self._register_chat_routes(app)
        app.router.add_get("/apps_editor", self.html_apps_editor)
        app.router.add_post("/apps_editor", self.html_apps_editor_post)
        app.router.add_get("/apps_editor_checksum", self.html_apps_editor_checksum)
        app.router.add_post("/plan_override", self.html_plan_override)
        app.router.add_post("/rate_override", self.html_rate_override)
        app.router.add_post("/restart", self.html_restart)
        app.router.add_post("/api/restart", self.html_restart)
        app.router.add_post("/inverter_refresh", self.html_inverter_refresh)
        app.router.add_get("/api/state", self.html_api_get_state)
        app.router.add_get("/api/ping", self.html_api_ping)
        app.router.add_post("/api/state", self.html_api_post_state)
        app.router.add_post("/api/service", self.html_api_post_service)
        app.router.add_get("/api/plan_data", self.html_api_plan_data)
        app.router.add_get("/api/chart_data", self.html_api_chart_data)
        app.router.add_get("/api/compare", self.html_api_compare)
        app.router.add_get("/api/apps", self.html_api_apps)
        app.router.add_get("/api/apps_schema", self.html_api_apps_schema)
        app.router.add_get("/api/apps_yaml", self.html_api_apps_yaml)
        app.router.add_post("/api/apps_yaml", self.html_api_apps_yaml_post)
        app.router.add_get("/api/plan_history", self.html_api_plan_history)
        app.router.add_get("/api/log", self.html_api_get_log)
        app.router.add_get("/api/entities", self.html_api_get_entities)
        app.router.add_get("/api/entity_history", self.html_api_entity_history)
        app.router.add_post("/api/entity", self.html_api_entity_post)
        app.router.add_get("/api/config", self.html_api_config)
        app.router.add_post("/api/config", self.html_config_post)
        app.router.add_get("/api/components", self.html_api_components)
        app.router.add_get("/api/components/discovery", self.html_api_component_discovery)
        app.router.add_get("/api/browse", self.html_api_browse)
        app.router.add_post("/api/login", self.html_api_login)
        app.router.add_get("/browse", self.html_browse)
        app.router.add_get("/download", self.html_download_file)
        app.router.add_get("/images/{filename}", self.html_logo_image)
        app.router.add_get("/internals", self.html_internals)
        app.router.add_get("/api/internals", self.html_api_internals)
        app.router.add_get("/api/internals/threads", self.html_api_internals_threads)
        app.router.add_get("/api/internals/download", self.html_api_internals_download)
        app.router.add_get("/kraken_key", self.html_kraken_key)
        app.router.add_post("/api/kraken_key", self.html_api_kraken_key)
        app.router.add_get("/api/status", self.html_api_get_status)
        app.router.add_post("/api/dashboard_control", self.html_api_dashboard_control)
        app.router.add_get("/api/power_flow", self.html_api_power_flow)
        app.router.add_get("/api/weather_forecast", self.html_api_weather_forecast)
        app.router.add_get("/api/solar_forecast", self.html_api_solar_forecast)
        app.router.add_get("/overview", self.html_dash_legacy)
        app.router.add_get("/metrics", metrics_handler)
        app.router.add_get("/metrics/json", metrics_json_handler)
        app.router.add_get("/metrics_dashboard", self.html_metrics_dashboard)
        self._register_modern_ui_routes(app)

        # Notify plugin system that web interface is ready
        if hasattr(self.base, "plugin_system") and self.base.plugin_system:
            self.base.plugin_system.call_hooks("on_web_start")

        # Register plugin pages after plugins have declared them in on_web_start.
        for page in self.registered_pages.values():
            app.router.add_get(page["path"], lambda request, page=page: self.html_plugin_page(request, page))

        # Register any dynamically registered endpoints
        for endpoint in self.registered_endpoints:
            if endpoint["method"] == "GET":
                app.router.add_get(endpoint["path"], endpoint["handler"])
            elif endpoint["method"] == "POST":
                app.router.add_post(endpoint["path"], endpoint["handler"])
            # Add more methods as needed
            self.log(f"Added registered endpoint: {endpoint['method']} {endpoint['path']}")

        runner = web.AppRunner(app)
        await runner.setup()
        site = web.TCPSite(runner, self.get_arg("web_bind", default="0.0.0.0", indirect=False), self.web_port)
        await site.start()

        print("Web interface started")
        self.api_started = True
        count = 0
        while not self.api_stop:
            await asyncio.sleep(1)
            if count % 60 == 0:
                self.update_success_timestamp()
            count += 1

        # Otherwise a restart mid-run leaves the annual engine's child process
        # orphaned - burning a CPU core for up to several minutes with nothing left
        # tracking it - while the fresh AnnualPage created on the next start() reports
        # idle and would happily let a second run be started alongside it.
        # A page nobody opened has no job to cancel, and must not be built just to find that out.
        if self.annual_page.loaded():
            await self.annual_page.job.cancel()
        await runner.cleanup()

        self.api_started = False
        print("Web interface stopped")

    def get_attributes_html(self, entity, from_db=False):
        """
        Return the attributes of an entity as HTML
        """
        text = ""
        attributes = {}
        if from_db:
            # Untracked: a tracked entity is re-read every 2 minutes until restart, and the entity pages call this for every entity they list
            history = self.get_history_wrapper(entity, 1, required=False, tracked=False)
            if history and len(history) >= 1:
                history = history[0]
                if history:
                    attributes = history[0].get("attributes", {})
        else:
            attributes = self.base.dashboard_values.get(entity, {}).get("attributes", {})
        if not attributes:
            return ""
        text += "<table>"
        for key in attributes:
            if key in ["icon", "device_class", "state_class", "unit_of_measurement", "friendly_name"]:
                continue
            value = attributes[key]
            full_value = str(value)[:16384]  # Limit to 16k
            full_value = full_value.replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;").replace('"', "&quot;").replace("'", "&#39;")
            if len(str(value)) > 128:
                display_value = str(full_value)[:128] + " ... "
                # Escape HTML entities for tooltip
                text += '<tr><td>{}</td><td title="{}">{}</td></tr>'.format(html_module.escape(str(key)), full_value, display_value)
            else:
                # Also escape HTML entities for short values
                text += "<tr><td>{}</td><td>{}</td></tr>".format(html_module.escape(str(key)), full_value)
        text += "</table>"
        return text

    def icon2html(self, icon):
        if icon:
            icon = '<span class="mdi mdi-{}"></span>'.format(icon.replace("mdi:", ""))
        return icon

    def get_battery_icon(self, soc_percent, charging):
        """
        Pick the Material Design Icon showing how full the battery is and whether it is charging

        The charging variants carry the same three levels plus a bolt, so the level survives in
        both directions. battery-plus and battery-minus exist but have no level in them, so they
        would trade the state of charge away for the sign.
        """
        if soc_percent < 30:
            level = 0
        elif soc_percent < 70:
            level = 1
        else:
            level = 2
        if charging:
            return ["&#xF12A4;", "&#xF12A5;", "&#xF12A6;"][level]  # battery-charging low/medium/high
        return ["&#xF12A1;", "&#xF12A2;", "&#xF12A3;"][level]  # battery low/medium/high

    def get_power_flow_diagram(self):
        """
        Generate a graphical power flow diagram showing energy movement between grid, battery, PV, and house load

        Each component (grid, battery, PV, House) will be represented with a circle
        arrows will run between the PV and Load, the Battery and Load and the House and Grid
        The energy the house consumes is called the Load Power
        The energy the PV generates is called the PV Power
        The energy the battery charges or discharges is called the Battery Power
        The energy the grid imports or exports is called the Grid Power

        The house will be a circle in the middle the PV will be top left, the battery bottom left and the grid bottom right
        """
        # Get power values
        grid_power = self.base.grid_power
        battery_power = self.base.battery_power
        pv_power = self.base.pv_power
        load_power = self.base.load_power

        # Car charging only appears when a car_charging_power sensor is configured (execute.py
        # update_car_charging_power). Where the charger sits relative to the house CT clamp is what
        # car_energy_reported_load records. With it on the charger is behind the clamp and its power
        # is already inside load_power, so subtract it and the House circle reads as the rest of the
        # house rather than counting the car twice. Clamped at zero because the two readings come
        # from different meters and a slow-updating load sensor can briefly read below the car.
        # With it off the charger is outside the clamp and was never in load_power, so subtracting
        # would take the car off a figure that never held it and the clamp would then swallow the
        # whole house load - leave the reading alone and feed the car from the Grid instead (#4788).
        car_configured = self.base.car_charging_power_configured
        car_power = self.base.car_charging_power
        car_inside_clamp = self.base.car_energy_reported_load
        house_power = max(0, load_power - car_power) if (car_configured and car_inside_clamp) else load_power

        # Determine flow directions. battery_power is positive when the battery is DISCHARGING
        # (gateway.py negates the firmware's sign for exactly this reason) and grid_power is
        # negative when importing, so the reading and the arrow run opposite ways round.
        grid_importing = grid_power <= -10  # Grid is importing power (negative value)

        battery_to_house = battery_power >= 10  # Battery is discharging into the house
        battery_charging = battery_power <= -10  # Power is flowing into the battery

        pv_generating = pv_power > 0  # PV is generating power
        battery_icon = self.get_battery_icon(self.base.soc_percent, battery_charging)
        html = ""

        html += """
        <div style="text-align: left; margin: 0px;">
            <svg width="600" height="400" viewBox="0 0 600 400" xmlns="http://www.w3.org/2000/svg">

                <!-- Grid Circle -->
                <circle cx="450" cy="300" r="50" fill="#757575"><title>Grid</title></circle>
                <text x="450" y="300" text-anchor="middle" dy=".35em" font-family="Material Design Icons" font-size="44" fill="#fff">&#xF0D3E;</text>

                <!-- Battery Circle -->
                <circle cx="150" cy="300" r="50" fill="#43A047"><title>Battery</title></circle>
                <text x="150" y="300" text-anchor="middle" dy=".35em" font-family="Material Design Icons" font-size="44" fill="#fff">{}</text>

                <!-- PV Circle -->
                <circle cx="150" cy="100" r="50" fill="#FDD835"><title>PV</title></circle>
                <text x="150" y="100" text-anchor="middle" dy=".35em" font-family="Material Design Icons" font-size="44" fill="#fff">&#xF0D9B;</text>

                <!-- House Circle -->
                <circle cx="300" cy="200" r="50" fill="#6D4C41"><title>House</title></circle>
                <text x="300" y="186" text-anchor="middle" dy=".35em" font-family="Material Design Icons" font-size="34" fill="#fff">&#xF02DC;</text>
                <text x="300" y="215" text-anchor="middle" dy=".3em" fill="#fff">{} W</text>

                <!-- Define animation paths -->
                <defs>
                    <!-- PV to House path -->
                    <path id="pv-house-path" d="M192,128 L241,161" stroke="transparent" fill="none" />
                    <!-- House to PV path -->
                    <path id="house-pv-path" d="M241,161 L192,128" stroke="transparent" fill="none" />
                    <!-- Battery to House path -->
                    <path id="battery-house-path" d="M192,272 L241,239" stroke="transparent" fill="none" />
                    <!-- House to Battery path -->
                    <path id="house-battery-path" d="M258,228 L209,261" stroke="transparent" fill="none" />
                    <!-- Grid to House path -->
                    <path id="grid-house-path" d="M408,272 L359,239" stroke="transparent" fill="none" />
                    <!-- House to Grid path -->
                    <path id="house-grid-path" d="M342,228 L391,261" stroke="transparent" fill="none" />
                </defs>
        """.format(battery_icon, dp0(house_power))

        # Car charging arm - drawn top right, the corner left free by PV/battery/grid. It runs from
        # whichever node is actually feeding the charger: the House when the charger is behind the
        # CT clamp, otherwise the Grid, since the incoming supply is then the only thing left that
        # can be feeding it. Both run circle edge to circle edge, stopping short of the Car by the
        # length of the arrowhead the marker draws past the end of the line.
        if car_configured:
            car_charging = car_power >= 10
            if car_inside_clamp:
                car_source = "House"
                car_line = 'x1="342" y1="172" x2="391" y2="139"'
                car_path = "M342,172 L391,139"
                car_label = 'x="356" y="122"'
            else:
                car_source = "Grid"
                car_line = 'x1="450" y1="250" x2="450" y2="170"'
                car_path = "M450,250 L450,170"
                car_label = 'x="485" y="205"'

            html += """
                <!-- Car Circle -->
                <circle cx="450" cy="100" r="50" fill="#E53935"><title>Car</title></circle>
                <text x="450" y="100" text-anchor="middle" dy=".35em" font-family="Material Design Icons" font-size="44" fill="#fff">&#xF010B;</text>

                <defs>
                    <!-- {source} to Car path -->
                    <path id="{source_id}-car-path" d="{path}" stroke="transparent" fill="none" />
                    <marker id="car-arrow" markerWidth="10" markerHeight="7" refX="0" refY="3.5" orient="auto">
                    <polygon points="0 0, 10 3.5, 0 7" fill="#E53935"/>
                    </marker>
                </defs>
            """.format(source=car_source, source_id=car_source.lower(), path=car_path)
            if car_charging:
                # Calculate animation speed based on power flow - faster for higher power
                car_speed = max(0.5, min(3.0, 2.0 - (max(0, car_power) / 3000)))

                html += """
                <!-- {source} to Car Arrow -->
                <line {line} stroke="#E53935" stroke-width="2" marker-end="url(#car-arrow)" />
                <text {label} text-anchor="middle" fill="#E53935">{power} W</text>

                <!-- Moving dots for {source} to Car -->
                <circle r="4" fill="#E53935" opacity="0.8">
                    <animateMotion dur="{speed}s" repeatCount="indefinite" path="{path}" />
                </circle>
                <circle r="3" fill="#E53935" opacity="0.6">
                    <animateMotion dur="{speed}s" repeatCount="indefinite" begin="0.5s" path="{path}" />
                </circle>
                <circle r="2" fill="#E53935" opacity="0.4">
                    <animateMotion dur="{speed}s" repeatCount="indefinite" begin="1.0s" path="{path}" />
                </circle>
                """.format(source=car_source, line=car_line, label=car_label, power=dp0(car_power), speed=car_speed, path=car_path)
            else:
                html += """
                <!-- {source} to Car Arrow (dashed) -->
                <line {line} stroke="#E53935" stroke-width="2" stroke-dasharray="5,5" marker-end="url(#car-arrow)" />
                <text {label} text-anchor="middle" fill="#E53935">{power} W</text>
                <!-- No moving dot when the car is not charging -->
                """.format(source=car_source, line=car_line, label=car_label, power=dp0(car_power))

        # Draw arrows and labels
        if pv_generating:
            # Calculate animation speed based on power flow - faster for higher power
            pv_speed = max(0.5, min(3.0, 2.0 - (abs(pv_power) / 3000)))

            html += """
                <!-- PV to House Arrow -->
                <line x1="192" y1="128" x2="241" y2="161" stroke="#F9A825" stroke-width="2" marker-end="url(#pv-arrow)" />
                <text x="244" y="122" text-anchor="middle" fill="#F9A825">{} W</text>

                <!-- Moving dots for PV to House -->
                <circle r="4" fill="#F9A825" opacity="0.8">
                    <animateMotion dur="{}s" repeatCount="indefinite" path="M192,128 L241,161" />
                </circle>
                <circle r="3" fill="#F9A825" opacity="0.6">
                    <animateMotion dur="{}s" repeatCount="indefinite" begin="0.5s" path="M192,128 L241,161" />
                </circle>
                <circle r="2" fill="#F9A825" opacity="0.4">
                    <animateMotion dur="{}s" repeatCount="indefinite" begin="1.0s" path="M192,128 L241,161" />
                </circle>
            """.format(dp0(pv_power), pv_speed, pv_speed, pv_speed)
        else:
            # Make the PV to House line dashed if not generating
            html += """
                <!-- PV to House Arrow (dashed) -->
                <line x1="192" y1="128" x2="241" y2="161" stroke="#F9A825" stroke-width="2" stroke-dasharray="5,5" marker-end="url(#pv-arrow)" />
                <text x="244" y="122" text-anchor="middle" fill="#F9A825">{} W</text>
                <!-- No moving dot when PV is not generating -->
            """.format(dp0(pv_power))
        if battery_to_house:
            # Calculate animation speed based on power flow - faster for higher power
            battery_speed = max(0.5, min(3.0, 2.0 - (abs(battery_power) / 3000)))

            html += """
                <!-- Battery to House Arrow -->
                <line x1="192" y1="272" x2="241" y2="239" stroke="#43A047" stroke-width="2" marker-end="url(#battery-arrow)" />
                <text x="244" y="278" text-anchor="middle" fill="#43A047">{} W</text>

                <!-- Moving dots for Battery to House -->
                <circle r="4" fill="#43A047" opacity="0.8">
                    <animateMotion dur="{}s" repeatCount="indefinite" path="M192,272 L241,239" />
                </circle>
                <circle r="3" fill="#43A047" opacity="0.6">
                    <animateMotion dur="{}s" repeatCount="indefinite" begin="0.5s" path="M192,272 L241,239" />
                </circle>
                <circle r="2" fill="#43A047" opacity="0.4">
                    <animateMotion dur="{}s" repeatCount="indefinite" begin="1.0s" path="M192,272 L241,239" />
                </circle>
            """.format(dp0(battery_power), battery_speed, battery_speed, battery_speed)
        else:
            # Calculate animation speed based on power flow - faster for higher power
            battery_speed = max(0.5, min(3.0, 2.0 - (abs(battery_power) / 3000)))

            html += """
                <!-- House to Battery Arrow -->
                <line x1="258" y1="228" x2="209" y2="261" stroke="#43A047" stroke-width="2" marker-end="url(#battery-arrow)" />
                <text x="244" y="278" text-anchor="middle" fill="#43A047">{} W</text>

                <!-- Moving dots for House to Battery -->
                <circle r="4" fill="#43A047" opacity="0.8">
                    <animateMotion dur="{}s" repeatCount="indefinite" path="M258,228 L209,261" />
                </circle>
                <circle r="3" fill="#43A047" opacity="0.6">
                    <animateMotion dur="{}s" repeatCount="indefinite" begin="0.5s" path="M258,228 L209,261" />
                </circle>
                <circle r="2" fill="#43A047" opacity="0.4">
                    <animateMotion dur="{}s" repeatCount="indefinite" begin="1.0s" path="M258,228 L209,261" />
                </circle>
            """.format(dp0(battery_power), battery_speed, battery_speed, battery_speed)

        if grid_importing:
            # Calculate animation speed based on power flow - faster for higher power
            grid_speed = max(0.5, min(3.0, 2.0 - (abs(grid_power) / 3000)))

            html += """
                <!-- Grid to House Arrow -->
                <line x1="408" y1="272" x2="359" y2="239" stroke="#757575" stroke-width="2" marker-end="url(#grid-arrow)" />
                <text x="356" y="278" text-anchor="middle" fill="#757575">{} W</text>

                <!-- Moving dots for Grid to House -->
                <circle r="4" fill="#757575" opacity="0.8">
                    <animateMotion dur="{}s" repeatCount="indefinite" path="M408,272 L359,239" />
                </circle>
                <circle r="3" fill="#757575" opacity="0.6">
                    <animateMotion dur="{}s" repeatCount="indefinite" begin="0.5s" path="M408,272 L359,239" />
                </circle>
                <circle r="2" fill="#757575" opacity="0.4">
                    <animateMotion dur="{}s" repeatCount="indefinite" begin="1.0s" path="M408,272 L359,239" />
                </circle>
            """.format(dp0(grid_power), grid_speed, grid_speed, grid_speed)
        else:
            # Calculate animation speed based on power flow - faster for higher power
            grid_speed = max(0.5, min(3.0, 2.0 - (abs(grid_power) / 3000)))

            html += """
                <!-- House to Grid Arrow -->
                <line x1="342" y1="228" x2="391" y2="261" stroke="#757575" stroke-width="2" marker-end="url(#grid-arrow)" />
                <text x="356" y="278" text-anchor="middle" fill="#757575">{} W</text>

                <!-- Moving dots for House to Grid -->
                <circle r="4" fill="#757575" opacity="0.8">
                    <animateMotion dur="{}s" repeatCount="indefinite" path="M342,228 L391,261" />
                </circle>
                <circle r="3" fill="#757575" opacity="0.6">
                    <animateMotion dur="{}s" repeatCount="indefinite" begin="0.5s" path="M342,228 L391,261" />
                </circle>
                <circle r="2" fill="#757575" opacity="0.4">
                    <animateMotion dur="{}s" repeatCount="indefinite" begin="1.0s" path="M342,228 L391,261" />
                </circle>
            """.format(dp0(grid_power), grid_speed, grid_speed, grid_speed)
        html += """
                <!-- Arrowhead Marker -->
                <defs>
                    <marker id="pv-arrow" markerWidth="10" markerHeight="7" refX="0" refY="3.5" orient="auto">
                    <polygon points="0 0, 10 3.5, 0 7" fill="#F9A825"/>
                    </marker>
                    <marker id="battery-arrow" markerWidth="10" markerHeight="7" refX="0" refY="3.5" orient="auto">
                    <polygon points="0 0, 10 3.5, 0 7" fill="#43A047"/>
                    </marker>
                    <marker id="grid-arrow" markerWidth="10" markerHeight="7" refX="0" refY="3.5" orient="auto">
                    <polygon points="0 0, 10 3.5, 0 7" fill="#757575"/>
                    </marker>
                </defs>
            </svg>
        </div>

        <script>
        // Ensure the animations work correctly in both light and dark modes
        function adjustFlowAnimations() {
            const isDarkMode = document.body.classList.contains('dark-mode');

            // Could add additional animation adjustments here if needed for dark mode
            // This function is called when the page loads and can be extended for other special effects
        }

        // Run when page loads
        adjustFlowAnimations();
        </script>
        """

        return html

    def get_status_html(self, version):
        text = ""
        if not self.base.dashboard_index:
            text += "<h2>Loading please wait...</h2>"
            return text

        read_only, ignore = self.get_ha_config("set_read_only", None)
        mode, ignore = self.get_ha_config("mode", None)

        # Create a two-column layout for Status and Debug tables
        text += '<div style="display: flex; gap: 5px; margin-bottom: 20px; max-width: 800px;">\n'

        # Left column - Status table
        text += '<div style="flex: 1;">\n'
        text += "<h2>Status</h2>\n"
        text += "<table>\n"

        is_running = self.check_is_running()

        status_entity = self.prefix + ".status"
        last_updated = self.get_state_wrapper(status_entity, attribute="last_updated", default=None)
        if last_updated:
            try:
                last_updated = str2time(last_updated).replace(tzinfo=None, microsecond=0)
            except (ValueError, TypeError) as e:
                self.log("Warn: Failed to parse last_updated time {}: {}".format(last_updated, e))
        status = self.get_state_wrapper(status_entity, default="Unknown")
        detail = self.get_state_wrapper(status_entity, attribute="detail", default="")
        debug = self.get_state_wrapper(status_entity, attribute="debug", default="")
        status_full = status + " " + detail
        debug_escaped = str(debug).replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;").replace('"', "&quot;")
        debug_title = ' title="{}"'.format(debug_escaped) if debug else ""
        if status and (("Warn:" in status) or ("Error:" in status)):
            text += "<tr><td>Status</td><td bgcolor=#ff7777{}>{}</td></tr>\n".format(debug_title, status_full)
        elif not is_running:
            text += "<tr><td colspan='2' bgcolor='#ff7777'{}>{} (unhealthy)</td></tr>\n".format(debug_title, status_full)
        else:
            text += "<tr><td>Status</td><td{}>{}</td></tr>\n".format(debug_title, status_full)
        text += "<tr><td>Last Updated</td><td>{}</td></tr>\n".format(last_updated)
        last_started = self.get_state_wrapper(self.prefix + ".last_started", default=None)
        if last_started:
            try:
                last_started = str2time(last_started).replace(tzinfo=None)
            except (ValueError, TypeError) as e:
                self.log("Warn: Failed to parse last_started time {}: {}".format(last_started, e))
        text += "<tr><td>Last Started</td><td>{}</td></tr>\n".format(last_started)
        text += "<tr><td>Version</td><td>{}</td></tr>\n".format(version)

        # Editable Mode field
        text += "<tr><td>Mode</td><td>"
        text += f'<form style="display: inline;" method="post" action="./dash">'
        text += f'<select name="mode" class="dashboard-select" onchange="this.form.submit()">'
        for option in self.base.config_index.get("mode", {}).get("options", []):
            selected = "selected" if option == mode else ""
            text += f'<option value="{option}" {selected}>{option}</option>'
        text += "</select></form></td></tr>\n"

        text += "<tr><td>SoC</td><td>{}</td></tr>\n".format(self.get_battery_status_icon())

        # Editable Set Read Only field
        text += "<tr><td>Set Read Only</td><td>"
        text += f'<form style="display: inline;" method="post" action="./dash">'
        toggle_class = "toggle-switch active" if read_only else "toggle-switch"
        text += f'<button class="{toggle_class}" type="button" onclick="toggleSwitch(this, \'set_read_only\')"></button>'
        text += "</form></td></tr>\n"

        # Editable Predbat Active field
        predbat_active, ignore = self.get_ha_config("active", None)
        text += "<tr><td>Predbat Active</td><td>"
        text += f'<form style="display: inline;" method="post" action="./dash">'
        toggle_class = "toggle-switch active" if predbat_active else "toggle-switch"
        text += f'<button class="{toggle_class}" type="button" onclick="toggleSwitch(this, \'active\')" title="On during calculations, off otherwise"></button>'
        text += "</form></td></tr>\n"
        if self.arg_errors:
            count_errors = len(self.arg_errors)
            text += "<tr><td>Config</td><td bgcolor=#ff7777>apps.yaml has {} errors</td></tr>\n".format(count_errors)
        else:
            text += "<tr><td>Config</td><td>OK</td></tr>\n"
        text += "</table>\n"
        text += "</div>\n"

        # Right column - Debug table
        text += '<div style="flex: 1;">\n'
        text += "<h2>Debug</h2>\n"
        text += "<table>\n"
        text += "<tr><td>Download</td><td><a href='javascript:void(0)' onclick='downloadLiveApps()'>apps.yaml (live)</a> | <a href='javascript:void(0)' onclick='downloadFileApps()'>apps.yaml (file)</a></td></tr>\n"
        text += "<tr><td>Create</td><td><a href='./debug_yaml'>predbat_debug.yaml</a></td></tr>\n"
        text += "<tr><td>Download</td><td><a href='./debug_log'>predbat.log</a></td></tr>\n"
        text += "<tr><td>Download</td><td><a href='./debug_plan'>predbat_plan.html</a></td></tr>\n"
        text += "<tr><td>History</td><td><a href='./debug_history_download_recent'>Download recent</a></td></tr>\n"
        text += "<tr><td>Restart</td><td><button onclick='restartPredbat()' style='background-color: #ff4444; color: white; border: none; padding: 8px 16px; border-radius: 4px; cursor: pointer; font-weight: bold;'>Restart Predbat</button></td></tr>\n"
        # The HA Companion app's embedded webview does not act on Content-Disposition: attachment,
        # so it renders these downloads inline instead of saving them - a client limitation with no
        # server-side fix (see #4720). Rather than try to detect the app (its webview sends no
        # reliable identifying User-Agent - see #4720 discussion) and grey the links out, which risks
        # false-positives against a genuine desktop browser, just say so for everyone.
        text += "<tr><td colspan='2' style='font-size:0.85em; color:var(--text-secondary,#888); padding-top:6px;'>"
        text += "'Create' and 'Download' above need a web browser - the HA Companion app cannot save files from them. "
        text += "Companion app users can instead browse to <code>{}/debug/</code>, which also holds the rolling snapshot history as plain, readable files.".format(self.base.config_root_p)
        text += "</td></tr>\n"
        text += "</table>\n"
        text += "</div>\n"

        # Close the two-column layout
        text += "</div>\n"

        # Add power flow diagram
        text += "<h2>Power Flow</h2>\n"
        text += """<div style="margin-bottom: 8px; display: flex; align-items: center; gap: 10px;">
            <button id="inverterRefreshBtn" onclick="refreshInverterData()" style="background-color: #2196F3; color: white; border: none; padding: 8px 16px; border-radius: 4px; cursor: pointer; font-weight: bold;">Refresh</button>
            <span id="inverterRefreshStatus" style="font-size: 13px; color: #666;"></span>
        </div>
        """
        text += web_helper.get_refresh_inverter_js()
        text += self.get_power_flow_diagram()

        # Text description of the plan
        text += "<h2>Plan textual description</h2>\n"
        text += "<table>\n"
        text_plan = self.get_state_wrapper(entity_id=self.prefix + ".plan_html", attribute="text", default="No plan available")
        text += "<tr><td>{}</td></tr>\n".format(text_plan)
        text += "</table>\n"

        # Form the app list
        app_list = ["predbat"]
        for entity_id in self.base.dashboard_index_app.keys():
            app = self.base.dashboard_index_app[entity_id]
            if app not in app_list:
                app_list.append(app)

        # Add expand/collapse all button
        text += '<div style="margin: 20px 0;">\n'
        text += '<button id="expandAllBtn" class="expand-all-button" onclick="toggleAllSections()">Expand All</button>\n'
        text += "</div>\n"

        # Display per app
        for app in app_list:
            section_id = f"section-{app}"

            # Build entity list first to get count
            if app == "predbat":
                entity_list = self.base.dashboard_index
            else:
                entity_list = []
                for entity_id in self.base.dashboard_index_app.keys():
                    if self.base.dashboard_index_app[entity_id] == app:
                        entity_list.append(entity_id)

            entity_count = len(entity_list)
            entity_word = "entity" if entity_count == 1 else "entities"

            text += f'<div class="dashboard-section">\n'
            text += f'<h2 class="dashboard-section-header" onclick="toggleDashboardSection(\'{section_id}\')">\n'
            text += f'<span class="expand-icon" id="icon-{section_id}">+</span> {app[0].upper() + app[1:]} Entities ({entity_count} {entity_word})\n'
            text += "</h2>\n"
            text += f'<div id="{section_id}" class="dashboard-section-content collapsed">\n'
            text += "<table>\n"
            text += "<tr><th></th><th>Name</th><th>Entity</th><th>State</th><th>Attributes</th></tr>\n"

            for entity in entity_list:
                text += self.html_get_entity_text(entity)
            text += "</table>\n"
            text += "</div>\n"
            text += "</div>\n"

        return text

    def html_get_entity_text(self, entity):
        """
        Return a table row showing an entity's name, state and attributes, escaped as the entity ID can come from the page address
        """
        if entity in self.base.dashboard_values:
            state = self.base.dashboard_values.get(entity, {}).get("state", None)
            attributes = self.base.dashboard_values.get(entity, {}).get("attributes", {})
            unit_of_measurement = attributes.get("unit_of_measurement", "")
            icon = self.icon2html(attributes.get("icon", ""))
            if unit_of_measurement is None:
                unit_of_measurement = ""
            friendly_name = attributes.get("friendly_name", "")
            if state is None:
                state = "None"
            attributes_html = self.get_attributes_html(entity)
        else:
            state = self.get_state_wrapper(entity_id=entity)
            unit_of_measurement = self.get_state_wrapper(entity_id=entity, attribute="unit_of_measurement")
            friendly_name = self.get_state_wrapper(entity_id=entity, attribute="friendly_name")
            icon = ""
            attributes_html = self.get_attributes_html(entity, from_db=True)
        friendly_name, entity_text, state, unit_of_measurement = [html_module.escape(str(value)) for value in (friendly_name, entity, state, unit_of_measurement)]
        entity_link = urllib.parse.quote(entity, safe="")
        return '<tr><td> {} </td><td> <a href="./entity?entity_id={}"> {} </a></td><td>{}</td><td>{} {}</td><td>{}</td></tr>\n'.format(icon, entity_link, friendly_name, entity_text, state, unit_of_measurement, attributes_html)

    def get_entity_list_data(self):
        """
        Generate entity list data for the entity selector
        """
        # Get app list
        app_list = ["predbat"]
        for entity_id in self.base.dashboard_index_app.keys():
            app = self.base.dashboard_index_app[entity_id]
            if app not in app_list:
                app_list.append(app)

        entity_data_list = []

        for app in app_list:
            if app == "predbat":
                entity_list = self.base.dashboard_index if hasattr(self.base, "dashboard_index") and self.base.dashboard_index else []
            else:
                entity_list = []
                if hasattr(self.base, "dashboard_index_app") and self.base.dashboard_index_app:
                    for entity_id in self.base.dashboard_index_app.keys():
                        if self.base.dashboard_index_app[entity_id] == app:
                            entity_list.append(entity_id)

            for entity_id in entity_list:
                if hasattr(self.base, "dashboard_values") and self.base.dashboard_values:
                    attributes = self.base.dashboard_values.get(entity_id, {}).get("attributes", {})
                    entity_friendly_name = attributes.get("friendly_name", entity_id)
                    unit = attributes.get("unit_of_measurement", "")
                    if unit:
                        entity_friendly_name = f"{entity_friendly_name} ({unit})"
                else:
                    entity_friendly_name = entity_id

                entity_data_list.append({"id": entity_id, "name": entity_friendly_name, "group": f"{app[0].upper() + app[1:]} Entities"})

        # Add config settings
        if hasattr(self.base, "CONFIG_ITEMS") and self.base.CONFIG_ITEMS:
            for item in self.base.CONFIG_ITEMS:
                if self.base.user_config_item_enabled(item):
                    entity_id = item.get("entity", "")
                    entity_friendly_name = item.get("friendly_name", "")
                    unit = self.base.convert_currency_unit(item.get("unit", ""))
                    if unit:
                        entity_friendly_name = f"{entity_friendly_name} ({unit})"
                    if entity_id:
                        entity_data_list.append({"id": entity_id, "name": entity_friendly_name, "group": "Config Settings"})

        return entity_data_list

    def get_all_entity_list_data(self):
        """
        Return all Home Assistant entities grouped by domain.
        """
        state_data = self.get_state_wrapper()
        entity_data_list = []
        if isinstance(state_data, dict):
            for entity_id in sorted(state_data.keys()):
                state_info = state_data[entity_id]
                if isinstance(state_info, dict):
                    attributes = state_info.get("attributes", {})
                    friendly_name = attributes.get("friendly_name", entity_id)
                    unit = attributes.get("unit_of_measurement", "")
                    if unit:
                        friendly_name = f"{friendly_name} ({unit})"
                else:
                    friendly_name = entity_id
                domain = entity_id.split(".")[0] if "." in entity_id else "other"
                group = domain[0].upper() + domain[1:] + " Entities"
                entity_data_list.append({"id": entity_id, "name": friendly_name, "group": group})
        return entity_data_list

    async def html_api_get_entities(self, request):
        """
        API endpoint to get entity list as JSON
        """
        try:
            show_all = request.query.get("all", "0") == "1"
            if show_all:
                entity_list = self.get_all_entity_list_data()
            else:
                entity_list = self.get_entity_list_data()
            return web.json_response(entity_list)
        except Exception as e:
            self.base.log(f"Error in html_api_get_entities: {e}")
            return web.json_response({"error": str(e)}, status=500)

    async def get_history_with_now(self, entity_id, days, attribute=None):
        """
        Get history for an entity including the current state

        The current state is stamped at the real time, not now_utc - that is the start of the 5-minute
        cycle, so it could land before records HA had already made since. Asked for the whole state
        (attribute=None) it carries the current attributes too, so an attribute read from it is current
        rather than missing.
        """
        history = copy.deepcopy(self.get_history_wrapper(entity_id, days, required=False, tracked=False))  # Copy to avoid modifying original history
        current_value = self.get_state_wrapper(entity_id=entity_id, attribute=attribute)
        if current_value is not None:
            if attribute:
                current = {"attributes": {attribute: current_value}}
            else:
                current = {"state": current_value}
                current_state = self.get_state_wrapper(entity_id, raw=True)
                if isinstance(current_state, dict) and isinstance(current_state.get("attributes"), dict):
                    current["attributes"] = current_state["attributes"]
            now = self.now_utc_exact
            if not history:
                history = [[dict(current, last_updated=(now - timedelta(days=days)).strftime(TIME_FORMAT_HA))]]
            history[0].append(dict(current, last_updated=now.strftime(TIME_FORMAT_HA)))

        return history

    def get_history_with_now_attrs(self, entity_id, days):
        """
        Get history for an entity and append a record at now_utc containing all current
        attributes. This keeps chart series up-to-date when entities publish infrequently.

        Args:
            entity_id: HA entity ID
            days: Number of days of history to fetch

        Returns:
            History list [[records...]] with current attributes appended at self.now_utc
        """
        history = copy.deepcopy(self.get_history_wrapper(entity_id, days, required=False, tracked=False))
        current_state = self.get_state_wrapper(entity_id, raw=True)
        if current_state and isinstance(current_state, dict) and "attributes" in current_state:
            curr_record = {"state": current_state.get("state"), "attributes": current_state["attributes"], "last_updated": self.now_utc.strftime(TIME_FORMAT_HA)}
            if history and isinstance(history, list) and len(history) > 0:
                history[0].append(curr_record)
            else:
                history = [[curr_record]]
        return history

    def get_power_today(self, entity_id, scale=1.0):
        """
        Return today's recorded history of a kW power sensor as {timestamp: kW}, from midnight to now.

        Points are kept 5 minutes apart, the plan's step, so the actual line has the same resolution
        as the predicted one it continues. scale multiplies each value (-1.0 flips the sign).

        The recorder stores a state only when it changes, so a battery idle for hours has no points
        in between: each value is held across the gap until the next one (otherwise the line would
        ramp between them), starting from the last value recorded before midnight, and the current
        state is added at now so the line reaches the plan rather than stopping at the last change.
        """
        history = history_attribute(self.get_history_wrapper(entity_id, 1, required=False), scale=scale)
        if not history:
            return {}
        try:
            history[self.now_utc.strftime(TIME_FORMAT)] = dp4(float(self.get_state_wrapper(entity_id)) * scale)
        except (ValueError, TypeError):
            pass
        held = prune_today(history, self.now_utc, self.midnight_utc, prune=False, group=5, intermediate=True)
        return {stamp: value for stamp, value in held.items() if str2time(stamp) >= self.midnight_utc}

    def get_entity_attributes(self, entity_id):
        """
        get_entity_attributes returns a list of attribute names for the given entity_id
        """
        state_info = self.get_state_wrapper(entity_id=entity_id, raw=True)
        if state_info and ("attributes" in state_info) and isinstance(state_info["attributes"], dict):
            attr_list = sorted(list(state_info["attributes"].keys()))
            for attr in ["friendly_name", "icon", "unit_of_measurement", "device_class", "state_class"]:
                try:
                    attr_list.remove(attr)
                except ValueError:
                    pass
            return attr_list
        return []

    async def get_entity_histories(self, entity_selections, days):
        """
        Fetch the history of each entity chosen, once each however many of its attributes are, as {entity_id: history}
        """
        histories = {}
        for selection in entity_selections:
            entity_id = selection["entity_id"]
            if entity_id not in histories:
                histories[entity_id] = await self.get_history_with_now(entity_id, days, attribute=None)
        return histories

    def get_entity_unit_and_name(self, entity_id):
        """
        Return the unit an entity is charted under and its friendly name, see resolve_group_unit_and_name()
        """
        live_unit = live_friendly_name = None
        if entity_id not in self.base.dashboard_values:
            live_unit = self.get_state_wrapper(entity_id=entity_id, attribute="unit_of_measurement")
            live_friendly_name = self.get_state_wrapper(entity_id=entity_id, attribute="friendly_name")
        return resolve_group_unit_and_name(entity_id, self.base.dashboard_values, live_unit, live_friendly_name)

    def group_entities_by_unit(self, entity_selections):
        """
        Group the chosen entities by unit, each group having its own chart, as {unit: [split_entities_for_charting() entity, ...]}
        """
        entity_groups = {}
        for selection in entity_selections:
            unit, friendly_name = self.get_entity_unit_and_name(selection["entity_id"])
            entity_groups.setdefault(unit, []).append({"id": selection["entity_id"], "friendly_name": friendly_name, "attribute": selection["attribute"]})
        return entity_groups

    async def html_api_entity_history(self, request):
        """
        JSON API for the history of one or more entities or attributes: the classic /entity page's charts and table

        Takes that page's parameters: entity_id and entity_attribute (see entity_selections_from_query()) and days.
        """
        entity_selections = entity_selections_from_query(request.query)
        try:
            days = int(request.query.get("days", ENTITY_HISTORY_DEFAULT_DAYS))
        except ValueError:
            days = 0
        if not entity_selections:
            return web.json_response({"error": "No entity_id given"}, status=400)
        if not 1 <= days <= max(ENTITY_HISTORY_DAYS):
            return web.json_response({"error": f"days must be from 1 to {max(ENTITY_HISTORY_DAYS)}"}, status=400)
        try:
            return web.json_response(await self.get_entity_history_data(entity_selections, days))
        except Exception as e:
            self.log(f"Error in html_api_entity_history: {e}")
            return web.json_response({"error": str(e)}, status=500)

    async def get_entity_history_data(self, entity_selections, days):
        """
        Return the chosen entities' current states, charts and history table for html_api_entity_history()

        Chart times are in ms. Only the table rows the classic page shows are sent, each with the number of unchanged ones left out above it.
        """
        histories = await self.get_entity_histories(entity_selections, days)

        entities = []
        for entity_id in histories:
            unit, name = self.get_entity_unit_and_name(entity_id)
            current = self.get_state_wrapper(entity_id, raw=True)
            current = current if isinstance(current, dict) else {}
            entities.append(
                {
                    "entity_id": entity_id,
                    "name": name,
                    "unit": unit if unit != "(no unit)" else "",
                    "state": None if current.get("state") is None else entity_value_text(current["state"]),
                    "last_updated": current.get("last_updated"),
                    "attributes": {attribute: entity_value_text(current["attributes"][attribute]) for attribute in self.get_entity_attributes(entity_id)},
                    "control": self.get_entity_control(entity_id) if self.is_entity_handled(entity_id) else None,
                }
            )

        charts = []
        for unit, group in self.group_entities_by_unit(entity_selections).items():
            numeric_entries, timeline_entries = split_entities_for_charting(group, histories, on_off_as_timeline=True)
            timelines = []
            for name, entry in zip(distinct_entry_names(timeline_entries), timeline_entries):
                ranges = [(start, end, entity_value_text(state)) for start, end, state in entity_state_ranges(entry["data"])]
                timelines.append({"name": name, "ranges": ranges, "colours": {state: self.get_state_color(state) for _, _, state in ranges}})
            lines = [{"name": name, "points": entity_line_points(entry["data"])} for name, entry in zip(distinct_entry_names(numeric_entries), numeric_entries)]
            if lines or timelines:
                charts.append({"unit": unit if unit != "(no unit)" else "", "lines": lines, "timelines": timelines})

        def slot_json(slot):
            """A table row or detail slot as JSON."""
            return {"time": slot["time"].isoformat(), "cells": [[entity_value_text(value), kind] for value, kind in slot["cells"]]}

        rows = []
        hidden = 0
        history_rows = build_entity_history_table_data(entity_selections, histories, local_tz=self.local_tz)
        for index, row in enumerate(history_rows):
            if history_row_shown(history_rows, index):
                rows.append({**slot_json(row), "hidden": hidden, "details": [slot_json(detail) for detail in row["details"]]})
                hidden = 0
            else:
                hidden += 1

        now = self.now_utc_exact
        return {
            "days": days,
            "start": int((now - timedelta(days=days)).timestamp() * 1000),
            "end": int(now.timestamp() * 1000),
            "timezone": str(self.local_tz),
            "entities": entities,
            "columns": entity_selections,
            "charts": charts,
            "rows": rows,
        }

    async def html_entity(self, request):
        """
        Return the Predbat entity as an HTML page
        """
        entity_selections = entity_selections_from_query(request.query)
        days = int(request.query.get("days", ENTITY_HISTORY_DEFAULT_DAYS))

        text = self.get_header("Predbat Entity", refresh=0)

        # Include a back button to return the previous page, and a reload button in case the
        # entities selected weren't available yet when the page was first loaded
        text += """<div style="margin-bottom: 15px;">
            <a href="{}" class="button" style="display: inline-block; padding: 8px 15px; background-color: #4CAF50; color: white; text-decoration: none; border-radius: 4px; font-weight: bold;">
                <span class="mdi mdi-arrow-left" style="margin-right: 5px;"></span>Back
            </a>
            <button onclick="location.reload()" style="display: inline-block; margin-left: 10px; padding: 8px 15px; background-color: #2196F3; color: white; border: none; text-decoration: none; border-radius: 4px; font-weight: bold; cursor: pointer;">
                <span class="mdi mdi-refresh" style="margin-right: 5px;"></span>Reload
            </button>
        </div>""".format(self.default_page)

        # Collect available attributes for all selected entities
        entity_data_fetch = await self.get_entity_histories(entity_selections, days)
        entity_attributes_map = {entity_id: self.get_entity_attributes(entity_id) for entity_id in entity_data_fetch}

        # Build selected entities data structure with attributes grouped by entity
        entity_attr_groups = {}
        for selection in entity_selections:
            entity_id = selection["entity_id"]
            attr = selection["attribute"] or ""
            if entity_id not in entity_attr_groups:
                entity_attr_groups[entity_id] = []
            if attr not in entity_attr_groups[entity_id]:
                entity_attr_groups[entity_id].append(attr)

        # Convert to array format for JavaScript
        selected_entities_data = [{"entity": entity_id, "attributes": attrs} for entity_id, attrs in entity_attr_groups.items()]
        selected_entities_json = web_helper.json_for_script(selected_entities_data)
        entity_attributes_json = web_helper.json_for_script(entity_attributes_map)

        # Add entity multi-select dropdown with checkboxes
        text += """<div style="margin-bottom: 20px;">
            <form id="entitySelectForm" method="get" action="./entity">
                <label for="entitySearchInput" style="margin-right: 10px; font-weight: bold;">Select Entities: </label>
                <label style="margin-right: 15px; font-weight: normal; white-space: nowrap;"><input type="checkbox" id="showAllEntities" onchange="toggleShowAll(this.checked)" /> Show All</label>
                <div class="entity-search-container" style="position: relative; max-width: 800px;">
                    <input type="text" id="entitySearchInput" name="entity_search"
                           placeholder="Type to search entities... (click to show all)"
                           style="width: 100%; padding: 8px 30px 8px 8px; border-radius: 4px; border: 1px solid #ddd; box-sizing: border-box;"
                           autocomplete="off" />
                    <button type="button" id="clearEntitySearch"
                            style="position: absolute; right: 5px; top: 50%; transform: translateY(-50%); background: none; border: none; font-size: 16px; color: #999; cursor: pointer; padding: 2px 5px;"
                            title="Clear search">×</button>
                    <div id="entityDropdown" class="entity-dropdown"
                         style="position: absolute; top: 100%; left: 0; right: 0; background: white; border: 1px solid #ddd; border-top: none; max-height: 400px; overflow-y: auto; z-index: 1000; display: none; box-shadow: 0 2px 4px rgba(0,0,0,0.1);">
                    </div>
                </div>
                <div id="selectedEntitiesDisplay" style="margin-top: 10px; padding: 10px; border: 1px solid #ddd; border-radius: 4px; min-height: 40px; background-color: var(--background-secondary, #f9f9f9);"></div>
                <input type="hidden" name="days" value="{}" />
                <button type="submit" style="margin-top: 10px; padding: 8px 16px; background-color: #4CAF50; color: white; border: none; border-radius: 4px; cursor: pointer; font-weight: bold;">Update Chart</button>
            </form>
        </div>""".format(days)

        # Add days selector
        text += """<div style="margin-bottom: 20px;">
            <form id="daysSelectForm" style="display: flex; align-items: center;" method="get" action="./entity">
                <label for="daysSelect" style="margin-right: 10px; font-weight: bold;">History Days: </label>
                <select id="daysSelect" name="days" style="padding: 8px; border-radius: 4px; border: 1px solid #ddd;" onchange="document.getElementById('daysSelectForm').submit();">
        """

        # Add days options
        for option in ENTITY_HISTORY_DAYS:
            selected = "selected" if option == days else ""
            text += f'<option value="{option}" {selected}>{option} days</option>'

        text += """
                </select>
        """

        # Add hidden inputs for all selected entities with attributes
        for entity_id, attrs in entity_attr_groups.items():
            attr_string = html_module.escape(",".join(attrs))
            text += f'<input type="hidden" name="entity_id" value="{html_module.escape(entity_id)}" />'
            text += f'<input type="hidden" name="entity_attribute" value="{attr_string}" />'

        text += """
            </form>
        </div>"""
        # CSS
        text += web_helper.get_entity_css()

        # Add JavaScript and CSS for entity list and search (with attribute selection support)
        text += web_helper.get_entity_js(selected_entities_json, entity_attributes_json)

        if entity_selections:
            entity_groups = self.group_entities_by_unit(entity_selections)

            # Display entity details table for first selected entity
            if len(entity_selections) == 1:
                entity = entity_selections[0]["entity_id"]
                config_text = self.html_config_item_text(entity)
                if not config_text:
                    text += "<table>\n"
                    text += "<tr><th></th><th>Name</th><th>Entity</th><th>State</th><th>Attributes</th></tr>\n"
                    text += self.html_get_entity_text(entity)
                    text += "</table>\n"
                else:
                    text += config_text

                control_html = self.get_entity_control_html(entity, days)
                if control_html:
                    text += control_html
            else:
                # Show summary of selected entities
                text += "<h2>Selected Entities ({})</h2>\n".format(len(entity_selections))
                text += "<table>\n"
                text += "<tr><th>Name</th><th>Entity</th><th>Attribute</th><th>Current State</th><th>Unit</th></tr>\n"
                for selection in entity_selections:
                    entity_id = selection["entity_id"]
                    attribute = selection["attribute"]
                    if entity_id:
                        text += self.html_get_entity_text(entity_id)
                text += "</table>\n"

            # Create separate charts for each unit group
            now_str = self.now_utc.strftime(TIME_FORMAT)

            for unit, entities in entity_groups.items():
                # Numeric and non-numeric entities are split per-entity (not decided once for the
                # whole group) so a numeric entity sharing a unit with a non-numerical one still
                # gets a proper line chart instead of being dropped into a broken timeline chart.
                numeric_entries, timeline_entries = split_entities_for_charting(entities, entity_data_fetch)
                if not numeric_entries and not timeline_entries:
                    continue

                text += "<h2>History Chart - {}</h2>\n".format(html_module.escape(str(unit)))
                base_chart_id = "chart_{}".format(unit.replace("/", "_").replace(" ", "_").replace("(", "").replace(")", ""))

                if numeric_entries:
                    chart_id = base_chart_id
                    text += '<div id="{}"></div>'.format(html_module.escape(chart_id))
                    series_data = [{"name": item["name"], "data": item["data"], "chart_type": "line", "stroke_width": "2", "stroke_curve": "stepline"} for item in numeric_entries]
                    chart_unit = unit if unit != "(no unit)" else ""
                    chart_title = "{} entities".format(len(numeric_entries)) if len(numeric_entries) > 1 else numeric_entries[0]["friendly_name"]
                    text += self.render_chart(series_data, chart_unit, chart_title, now_str, tagname=chart_id)

                if timeline_entries:
                    chart_id = base_chart_id + "_timeline" if numeric_entries else base_chart_id
                    text += '<div id="{}"></div>'.format(html_module.escape(chart_id))
                    text += self.render_timeline_chart(timeline_entries, chart_id, days)

            # History table showing all selected entities
            if entity_selections:
                text += "<h2>History</h2>\n"
                text += """
                <style>
                .history-row { cursor: pointer; }
                .history-row:hover { background-color: var(--hover-color, #f5f5f5); }
                .detail-row { display: none; background-color: var(--detail-bg, #fafafa); }
                .detail-row td { padding-left: 30px; font-size: 0.9em; color: var(--text-secondary, #666); }
                .expanded { background-color: var(--expanded-bg, #e8f4f8) !important; }
                .changed-cell { font-weight: bold; background-color: #ffd6e0; }
                body.dark-mode .changed-cell { background-color: #5c1a2e; color: #ffb3c6; }
                .reverted-cell { font-weight: bold; background-color: #cce8ff; }
                body.dark-mode .reverted-cell { background-color: #0d2e4a; color: #90caff; }
                </style>
                """
                text += '<p style="font-size:0.9em;">Each row shows the value at its time. <span class="changed-cell" style="padding:0 4px;">Changed</span> during the half hour up to it, <span class="reverted-cell" style="padding:0 4px;">changed and changed back</span>. Click a row to see the 5-minute slots before it.</p>\n'
                text += '<button onclick="downloadEntityCSV()" style="margin-bottom: 10px; padding: 7px 14px; background-color: #2196F3; color: white; border: none; border-radius: 4px; cursor: pointer; font-weight: bold;">&#11015; Download CSV</button>\n'
                text += "<table>\n"

                # Build header row
                text += "<tr><th>Time</th>"
                for selection in entity_selections:
                    entity_id = selection["entity_id"]
                    attribute = selection["attribute"]
                    attributes = self.base.dashboard_values.get(entity_id, {}).get("attributes", {})
                    friendly_name = attributes.get("friendly_name", entity_id)
                    unit = attributes.get("unit_of_measurement", "")
                    unit_display = f" ({unit})" if unit else ""
                    attr_display = f" - {attribute}" if attribute else ""
                    text += "<th>{}</th>".format(html_module.escape(f"{friendly_name}{attr_display}{unit_display}"))
                text += "</tr>\n"

                # 30-minute rows with their 5-minute detail slots, laid out on the local clock
                history_rows = build_entity_history_table_data(entity_selections, entity_data_fetch, local_tz=self.local_tz)
                text += render_entity_history_rows(history_rows, len(entity_selections))

                text += "</table><br>\n"

                # Build CSV data for download - the same rows the table shows, without the pure duplicates
                csv_col_headers = ["Time"]
                for sel in entity_selections:
                    sel_eid = sel["entity_id"]
                    sel_attr = sel["attribute"]
                    sel_attrs = self.base.dashboard_values.get(sel_eid, {}).get("attributes", {})
                    sel_friendly = sel_attrs.get("friendly_name", sel_eid)
                    sel_unit = sel_attrs.get("unit_of_measurement", "")
                    sel_unit_disp = f" ({sel_unit})" if sel_unit else ""
                    sel_attr_disp = f" - {sel_attr}" if sel_attr else ""
                    csv_col_headers.append(f"{sel_friendly}{sel_attr_disp}{sel_unit_disp}")
                csv_all_rows = []
                for index, history_row in enumerate(history_rows):
                    if history_row_shown(history_rows, index):
                        csv_all_rows.append([history_row["time"].strftime(TIME_FORMAT)] + [str(value) for value, _ in history_row["cells"]])
                csv_data_json = web_helper.json_for_script({"headers": csv_col_headers, "rows": csv_all_rows})
                text += f"<script>var csvData = {csv_data_json};\n"
                text += """function downloadEntityCSV() {
    var h = csvData.headers.map(function(v) { return '"' + String(v).replace(/"/g, '""') + '"'; });
    var lines = [h.join(',')];
    for (var i = 0; i < csvData.rows.length; i++) {
        var r = csvData.rows[i].map(function(v) { return '"' + String(v).replace(/"/g, '""') + '"'; });
        lines.push(r.join(','));
    }
    var blob = new Blob([lines.join('\\n')], {type: 'text/csv'});
    var a = document.createElement('a');
    a.href = URL.createObjectURL(blob);
    a.download = 'entity_history.csv';
    document.body.appendChild(a);
    a.click();
    document.body.removeChild(a);
    URL.revokeObjectURL(a.href);
}
</script>"""

                # Add JavaScript for toggling detail rows
                text += web_helper.get_entity_detailed_row_js()
        else:
            text += "<h2>Select one or more entities</h2>\n"

        # Return web response
        text += "</body></html>\n"
        return web.Response(content_type="text/html", text=text)

    async def html_entity_post(self, request):
        """
        Handle POST request for entity value updates
        """
        try:
            postdata = await request.post()
            entity_id = postdata.get("entity_id", "")
            new_value = postdata.get("value", "")
            days = postdata.get("days", "7")
            if entity_id:
                await self.set_entity_value(entity_id, new_value)

        except Exception as e:
            self.log(f"Error updating entity value: {e}")

        # Redirect back to entity page with same parameters
        redirect_url = f"./entity?entity_id={entity_id}&days={days}"
        raise web.HTTPFound(redirect_url)

    async def html_api_entity_post(self, request):
        """
        JSON API to change a switch, number or select: {"entity_id": ..., "value": ...}
        """
        try:
            data = await request.json()
            entity_id, value = str(data["entity_id"]), data["value"]
        except (ValueError, KeyError, TypeError):
            return web.json_response({"result": "error", "error": "Expected an entity_id and a value"}, status=400)
        try:
            if not self.is_entity_handled(entity_id):
                raise ValueError(f"Predbat does not act on changes to {entity_id}")
            await self.set_entity_value(entity_id, value)
        except ValueError as e:
            return web.json_response({"result": "error", "error": str(e)}, status=400)
        except Exception as e:
            self.log(f"Error updating entity value: {e}")
            return web.json_response({"result": "error", "error": str(e)}, status=500)
        return web.json_response({"result": "ok"})

    async def set_entity_value(self, entity_id, value):
        """
        Change a switch, number or select as a user, or raise ValueError saying why the value was refused
        """
        control = self.get_entity_control(entity_id)
        if control is None:
            raise ValueError(f"{entity_id} cannot be changed")

        if control["type"] == "toggle":
            states = {"on": True, "true": True, "off": False, "false": False}
            if str(value).lower() not in states:
                raise ValueError("The value must be on or off")
            value = states[str(value).lower()]
        elif control["type"] == "number":
            # Refused rather than read as 0, which would be a real setting
            try:
                value = float(value)
            except (TypeError, ValueError):
                value = math.nan
            if not math.isfinite(value):
                raise ValueError("The value must be a number")
            if (control["min"] is not None and value < control["min"]) or (control["max"] is not None and value > control["max"]):
                limits = [f"{words} {control[name]:.10g}" for name, words in (("min", "at least"), ("max", "at most")) if control[name] is not None]
                raise ValueError(f"The value must be {' and '.join(limits)}")
        else:
            value = str(value)
            if value not in control["options"]:
                raise ValueError(f"{value} is not one of the options")

        await self.set_state_external(entity_id, value, attributes=self.base.dashboard_values.get(entity_id, {}).get("attributes", {}))
        self.log(f"Entity {entity_id} updated to {value} via web interface")

    def get_entity_control(self, entity_id):
        """
        Return how an entity can be changed, or None if it can't: {"type": "toggle", "number" or "select", "min", "max", "step", "options"}
        """
        is_writable, control_type, options = self.is_entity_writable(entity_id)
        if not is_writable:
            return None

        def number(attribute):
            """A numeric attribute, or None if it is missing or not a number."""
            try:
                return float(self.get_state_wrapper(entity_id=entity_id, attribute=attribute, default=None))
            except (TypeError, ValueError):
                return None

        limits = {name: number(name) if control_type == "number" else None for name in ("min", "max", "step")}
        return {"type": control_type, **limits, "options": [str(option) for option in options or []]}

    def is_entity_handled(self, entity_id):
        """
        Return True if Predbat acts on a change to this entity: it is one of its settings or belongs to an active component

        A change to any other switch, number or select is ignored, see UserInterface.switch_event().
        """
        return any(item.get("entity") == entity_id for item in self.base.CONFIG_ITEMS) or bool(self.base.components and self.base.components.handles_entity(entity_id))

    def is_entity_writable(self, entity_id):
        """
        Determine if an entity is writable and return its control type
        Returns: (is_writable, control_type, options)
        """
        if not entity_id or "." not in entity_id:
            return False, None, None

        domain = entity_id.split(".")[0]

        # Check if it's a writable entity type
        if domain in ["switch", "input_boolean"]:
            return True, "toggle", None
        elif domain in ["number", "input_number"]:
            return True, "number", None
        elif domain in ["select", "input_select"]:
            options = self.get_state_wrapper(entity_id=entity_id, attribute="options", default=[])
            return True, "select", options

        return False, None, None

    def get_entity_control_html(self, entity_id, days):
        """
        Generate HTML control for writable entities
        """
        current_value = self.get_state_wrapper(entity_id=entity_id)

        is_writable, control_type, options = self.is_entity_writable(entity_id)

        if not is_writable:
            return ""

        html = '<div class="entity-edit-container" style="margin-top: 15px; padding: 15px; border: 1px solid var(--border-color, #ddd); border-radius: 5px; background-color: var(--background-secondary, #f9f9f9);">'

        # Add CSS for dark mode support
        html += web_helper.get_entity_control_css()

        html += f'<form method="post" action="./entity" style="display: flex; align-items: center; gap: 10px;">'
        # The entity ID can come from the page address: any name in a writable domain gets a control, whether or not it exists
        html += f'<input type="hidden" name="entity_id" value="{html_module.escape(str(entity_id))}">'
        html += f'<input type="hidden" name="days" value="{html_module.escape(str(days))}">'

        if control_type == "toggle":
            is_active = str(current_value).lower() in ["true", "on", "1"]
            toggle_class = "toggle-switch active" if is_active else "toggle-switch"

            html += f'<div style="display: flex; align-items: center; gap: 10px;">'
            html += f'<button class="{toggle_class}" type="button" onclick="toggleEntitySwitch(this, \'{html_module.escape(web_helper.js_str(entity_id))}\', {days})"></button>'
            html += f"<span>Enable/Disable</span>"
            html += f"</div>"

            # Add JavaScript for toggle functionality
            html += web_helper.get_entity_toggle_js()

        elif control_type == "number":
            min_val = self.get_state_wrapper(entity_id=entity_id, attribute="min", default=None)
            max_val = self.get_state_wrapper(entity_id=entity_id, attribute="max", default=None)
            step = self.get_state_wrapper(entity_id=entity_id, attribute="step", default=1)
            unit = self.get_state_wrapper(entity_id=entity_id, attribute="unit_of_measurement", default="")

            unit_display = f" {unit}" if unit else ""

            html += f'<input type="number" name="value" value="{html_module.escape(str(current_value))}" '
            if min_val is not None and max_val is not None and step is not None:
                html += f'min="{html_module.escape(str(min_val))}" max="{html_module.escape(str(max_val))}" step="{html_module.escape(str(step))}" '
            html += f'style="padding: 8px; border-radius: 4px; border: 1px solid var(--border-color, #ccc); width: 120px; background-color: var(--input-background, #fff); color: var(--text-color, #333);">'
            if unit_display:
                html += f'<span style="margin-left: 5px; color: var(--text-secondary, #666);">{html_module.escape(str(unit))}</span>'
            html += '<button type="submit" style="padding: 8px 16px; background-color: #4CAF50; color: white; border: none; border-radius: 4px; cursor: pointer; font-weight: bold;">Update</button>'

        elif control_type == "select" and options:
            html += f'<select name="value" style="padding: 8px; border-radius: 4px; border: 1px solid var(--border-color, #ccc); min-width: 150px; background-color: var(--input-background, #fff); color: var(--text-color, #333);">'
            for option in options:
                selected = "selected" if str(option) == str(current_value) else ""
                html += f'<option value="{html_module.escape(str(option))}" {selected}>{html_module.escape(str(option))}</option>'
            html += "</select>"
            html += '<button type="submit" style="padding: 8px 16px; background-color: #4CAF50; color: white; border: none; border-radius: 4px; cursor: pointer; font-weight: bold;">Update</button>'

        html += "</form>"
        html += "</div>"

        return html

    def get_entity_detailedForecast(self, entity, subitem="pv_estimate"):
        results = {}
        detailedForecast = self.base.dashboard_values.get(entity, {}).get("attributes", {}).get("detailedForecast", {})
        if detailedForecast:
            for item in detailedForecast:
                sub = item.get(subitem, None)
                start = item.get("period_start", None)
                if (sub is not None) and (start is not None):
                    results[start] = sub
        return results

    def get_entity_results(self, entity, attribute="results"):
        """The time series a published entity carries in attribute (results unless given), empty if none."""
        results = self.base.dashboard_values.get(entity, {}).get("attributes", {}).get(attribute, {})
        return results

    def get_header(self, title, refresh=0, codemirror=False):
        calculating = self.get_arg("active", False)
        if self.base.update_pending:
            calculating = True
        self.update_success_timestamp()
        return web_helper.get_header_html(
            title, calculating, self.default_page, self.arg_errors, THIS_VERSION_DISPLAY, self.get_battery_status_icon(), refresh, codemirror=codemirror, chat_enabled=self.chat_enabled(), plugin_pages=list(self.registered_pages.values())
        )

    def get_chart_series(self, name, results, chart_type, color, hidden=False):
        """
        Return HTML for a chart series

        hidden: start the series switched off; clicking its legend entry shows it.
        """
        text = ""
        text += "   {\n"
        text += "    name: '{}',\n".format(web_helper.js_str(name))
        text += "    type: '{}',\n".format(web_helper.js_str(chart_type))
        if color:
            text += "    color: '{}',\n".format(web_helper.js_str(color))
        if hidden:
            text += "    hidden: true,\n"
        text += "    data: [\n"
        first = True
        for key in results:
            if not first:
                text += ","
            first = False
            text += "{"
            text += "x: new Date('{}').getTime(),".format(web_helper.js_str(key))
            text += "y: {}".format(results[key])
            text += "}"
        text += "  ]\n"
        text += "  }\n"
        return text

    def render_chart(self, series_data, yaxis_name, chart_name, now_str, tagname="chart", daily_chart=True, extra_yaxis=None):
        """
        Render a chart
        """
        midnight_str = (self.midnight_utc + timedelta(days=1)).strftime(TIME_FORMAT)
        text = ""
        # ApexCharts draws its toolbar (zoom, selection, pan, reset, menu) absolutely positioned at the top right of
        # the chart, in the same band as the top legend, and reserves no room for it: once the legend's long
        # "value unit / name" entries reach the right-hand edge the toolbar paints over them (#6529). The toolbar is
        # lifted by one row's height and the container is padded by the same amount below, so the toolbar gets a row
        # of its own above the legend at every width, and the zoom controls stay available.
        text += "\n<script>\n" + web_helper.ESCAPE_HTML_JS + "\nvar chart_toolbar_row_px = {};\n".format(CHART_TOOLBAR_ROW_PX)
        if daily_chart:
            text += """window.onresize = function(){ location.reload(); };
var width = window.innerWidth;
var height = window.innerHeight;
if (width < 600) {
    width = 600
}
width = width - 50;
height = height - 120;

if (height * 1.68 > width) {
   height = width / 1.68;
}
else {
   width = height * 1.68;
}

var options = {
  chart: {
    type: 'line',
    width: width,
    height: height,
    animations: {
        enabled: false
    },
    toolbar: {
        offsetY: -chart_toolbar_row_px
    }
  },
  span: {
    start: 'minute', offset: '-12h'
  },
"""
        else:
            text += """window.onresize = function(){ location.reload(); };
var width = window.innerWidth;
var height = window.innerHeight;
width = width / 3 * 2;
height = height / 3 * 2;

if (width < 600) {
    width = 600
}

if (height * 1.68 > width) {
   height = width / 1.68;
}
else {
   width = height * 1.68;
}

var options = {
  chart: {
    type: 'line',
    width: width,
    height: height,
    toolbar: {
        offsetY: -chart_toolbar_row_px
    }
  },
  span: {
    start: 'day'
  },
"""

        text += "  series: [\n"
        first = True
        opacity = []
        stroke_width = []
        stroke_curve = []
        series_units = []
        for series in series_data:
            name = series.get("name")
            results = series.get("data")
            opacity_value = series.get("opacity", "1.0")
            stroke_width_value = series.get("stroke_width", "1")
            stroke_curve_value = series.get("stroke_curve", "smooth")
            chart_type = series.get("chart_type", "line")
            color = series.get("color", "")
            unit_name = series.get("unit", yaxis_name) or ""
            hidden = series.get("hidden", False)

            if results:
                if not first:
                    text += ","
                first = False
                text += self.get_chart_series(name, results, chart_type, color, hidden=hidden)
                opacity.append(opacity_value)
                stroke_width.append(stroke_width_value)
                stroke_curve.append("'{}'".format(web_helper.js_str(stroke_curve_value)))
                series_units.append(unit_name)

        units_array = ",".join("'{}'".format(web_helper.js_str(unit)) for unit in series_units)

        text += "  ],\n"
        text += "  fill: {\n"
        text += "     opacity: [{}]\n".format(",".join(opacity))
        text += "  },\n"
        text += "  stroke: {\n"
        text += "     width: [{}],\n".format(",".join(stroke_width))
        text += "     curve: [{}],\n".format(",".join(stroke_curve))
        text += "  },\n"
        text += "  xaxis: {\n"
        text += "    type: 'datetime',\n"
        text += "    labels: {\n"
        text += "           datetimeUTC: false\n"
        text += "       }\n"
        text += "  },\n"
        text += "  tooltip: {\n"
        text += "    x: {\n"
        text += "      format: 'dd/MMM HH:mm'\n"
        text += "    },\n"
        text += "    y: {\n"
        text += "      formatter: function(value, { seriesIndex }) {\n"
        text += "        if (value === null || typeof value === 'undefined') {\n"
        text += "          return value;\n"
        text += "        }\n"
        text += "        var units = [{}];\n".format(units_array)
        text += "        var unit = units[seriesIndex] !== undefined ? units[seriesIndex] : '{}';\n".format(web_helper.js_str(yaxis_name))
        text += "        var round2 = function(v) { return (Math.round((v + Number.EPSILON) * 100) / 100).toFixed(2); };\n"
        text += "        // A rangeArea point is [low, high]\n"
        text += "        var rounded = Array.isArray(value) ? round2(value[0]) + ' - ' + round2(value[1]) : round2(value);\n"
        text += "        return unit ? rounded + ' ' + escapeHtml(unit) : rounded;\n"
        text += "      }\n"
        text += "    }\n"
        text += "  },"
        if extra_yaxis:
            axis_list = extra_yaxis if isinstance(extra_yaxis, list) else [extra_yaxis]
            primary_series_names = [series.get("name") for series in series_data if series.get("data") and series.get("unit", yaxis_name) == yaxis_name]

            primary_parts = [
                "      title: {{ text: '{}' }}".format(web_helper.js_str(yaxis_name)),
                "      decimalsInFloat: 2",
            ]
            if primary_series_names:
                names = ",".join("'{}'".format(web_helper.js_str(name)) for name in primary_series_names)
                primary_parts.append("      seriesName: [{}]".format(names))

            text += "  yaxis: [\n"
            text += "    {\n" + ",\n".join(primary_parts) + "\n    }"

            for axis in axis_list:
                title = axis.get("title", "")
                decimals = axis.get("decimals", 2)
                series_name = axis.get("series_name")
                series_names = axis.get("series_names")
                opposite = axis.get("opposite", False)
                labels_formatter = axis.get("labels_formatter")

                axis_parts = []
                if series_names:
                    names = ",".join("'{}'".format(web_helper.js_str(name)) for name in series_names)
                    axis_parts.append("      seriesName: [{}]".format(names))
                elif series_name:
                    axis_parts.append("      seriesName: '{}'".format(web_helper.js_str(series_name)))
                axis_parts.append("      title: {{ text: '{}' }}".format(web_helper.js_str(title)))
                axis_parts.append("      decimalsInFloat: {}".format(decimals))
                if opposite:
                    axis_parts.append("      opposite: true")
                if "min" in axis:
                    axis_parts.append("      min: {}".format(axis["min"]))
                if "max" in axis:
                    axis_parts.append("      max: {}".format(axis["max"]))
                if labels_formatter:
                    axis_parts.append("      labels: {{ formatter: function(val) {{ {} }} }}".format(labels_formatter))

                text += ",\n    {\n" + ",\n".join(axis_parts) + "\n    }"

            text += "\n  ],\n"
        else:
            text += "  yaxis: {\n"
            text += "    title: {{ text: '{}' }},\n".format(web_helper.js_str(yaxis_name))
            text += "    decimalsInFloat: 2\n"
            text += "  },\n"
        text += "  legend: {\n"
        text += "    position: 'top',\n"
        text += "    formatter: function(seriesName, opts) {\n"
        text += "        var units = [{}];\n".format(units_array)
        text += "        var unit = units[opts.seriesIndex] !== undefined ? units[opts.seriesIndex] : '{}';\n".format(web_helper.js_str(yaxis_name))
        text += "        var last = opts.w.globals.series[opts.seriesIndex].at(-1);\n"
        text += "        if (last === null || typeof last === 'undefined') {\n"
        text += "            return escapeHtml(seriesName);\n"
        text += "        }\n"
        text += "        // globals.series holds only the high end of a rangeArea series\n"
        text += "        var low = (opts.w.globals.seriesRangeStart || [])[opts.seriesIndex];\n"
        text += "        if (Array.isArray(low) && low.length) {\n"
        text += "            last = low.at(-1) + ' - ' + last;\n"
        text += "        }\n"
        text += "        return [last, ' ', escapeHtml(unit), ' <br> ', escapeHtml(seriesName)]\n"
        text += "    }\n"
        text += "  },\n"
        text += "  annotations: {\n"
        text += "   xaxis: [\n"
        text += "    {\n"
        text += "       x: new Date('{}').getTime(),\n".format(now_str)
        text += "       borderColor: '#775DD0',\n"
        text += "       textAnchor: 'middle',\n"
        text += "       label: {\n"
        text += "          text: 'now'\n"
        text += "       }\n"
        text += "    },\n"
        text += "    {\n"
        text += "       x: new Date('{}').getTime(),\n".format(midnight_str)
        text += "       borderColor: '#000000',\n"
        text += "       textAnchor: 'middle',\n"
        text += "       label: {\n"
        text += "          text: 'midnight'\n"
        text += "       }\n"
        text += "    }\n"
        text += "   ]\n"
        text += "  }\n"
        # The semicolon is required: the title script below starts with '(', and without it the browser parses
        # 'var options = {...}(function() {...})()' as one statement calling the options object, which throws
        # 'TypeError: ... is not a function' and leaves every chart blank (#6015).
        text += "};\n"
        # The title is an HTML heading above the chart, not an ApexCharts title: ApexCharts binds drag-to-zoom to the
        # whole chart SVG, so a drag (or a touch-scroll on mobile) anywhere in a title band inside it - including the
        # gap between the title text and the toolbar - zoomed the chart (#5979). Outside the SVG it cannot start a zoom,
        # and it picks up the page's own heading style. The wrapper div keeps it on its own line, as h2 is inline here.
        # The title goes in via a JSON string and textContent, so a friendly name with a quote or markup in it is safe.
        chart_title_js = json.dumps(str(chart_name)).replace("<", "\\u003c")
        text += "(function() {\n"
        text += "  var container = document.getElementById('{}');\n".format(web_helper.js_str(tagname))
        text += "  var heading = document.createElement('h2');\n"
        text += "  heading.textContent = {};\n".format(chart_title_js)
        text += "  var wrapper = document.createElement('div');\n"
        text += "  wrapper.appendChild(heading);\n"
        text += "  container.parentNode.insertBefore(wrapper, container);\n"
        # The empty row the toolbar is lifted into (see chart_toolbar_row_px above)
        text += "  container.style.paddingTop = chart_toolbar_row_px + 'px';\n"
        text += "})();\n"
        # getElementById (not a '#id' CSS selector) - tagname can be unit-derived (e.g. "chart_%")
        # and '%' is not a valid unescaped CSS identifier character, which would throw in querySelector
        text += "var chart = new ApexCharts(document.getElementById('{}'), options);\n".format(web_helper.js_str(tagname))
        text += "chart.render();\n"
        text += "</script>\n"
        return text

    def render_heatmap_chart(self, series_data, title, range_min, range_max, chart_id="chart", fixed_height=None):
        """
        Render a rounded heatmap chart using ApexCharts.

        series_data is a list of dicts: [{"name": str, "data": [{"x": str, "y": float}, ...]}, ...]
        range_min and range_max define the full colour scale (green -> red).
        chart_id is the DOM element id to render into.
        fixed_height overrides the responsive height calculation when set.
        """
        # Build a 5-stop green-to-red colour gradient across the value range
        span = max(range_max - range_min, 0.01)
        gradient_colors = ["#00B050", "#85C21A", "#FFFF00", "#FFA500", "#FF0000"]
        num_stops = len(gradient_colors)
        ranges_js = ""
        for i, color in enumerate(gradient_colors):
            from_val = round(range_min + span * i / num_stops, 4)
            to_val = round(range_min + span * (i + 1) / num_stops, 4)
            if i == num_stops - 1:
                to_val = round(range_max + 0.01, 4)
            name_str = "{:.1f}-{:.1f}".format(from_val, to_val)
            ranges_js += "            {{ from: {}, to: {}, color: '{}', name: '{}' }},\n".format(from_val, to_val, color, name_str)

        # Build series JSON inline
        series_js = ""
        for series in series_data:
            name = series.get("name", "")
            data_points = series.get("data", [])
            points_js = ", ".join("{{ x: '{}', y: {} }}".format(p["x"], "null" if p["y"] is None else p["y"]) for p in data_points)
            series_js += "    {{ name: '{}', data: [{}] }},\n".format(web_helper.js_str(name), points_js)

        # chart_id is only safe to interpolate as a *string* (DOM id, inside quotes) - it may
        # contain characters (e.g. "%") that are invalid in a JS identifier, so a separate
        # sanitised name is used anywhere it needs to appear as a variable name
        js_id = re.sub(r"[^0-9A-Za-z_]", "_", chart_id)

        text = ""
        text += "<script>\n"
        text += "window.onresize = function(){ location.reload(); };\n"
        text += "var width = window.innerWidth;\n"
        text += "var height = window.innerHeight;\n"
        text += "if (width < 400) { width = 400; }\n"
        text += "width = width - 50;\n"
        if fixed_height is not None:
            text += "var height_{} = {};\n".format(js_id, fixed_height)
        else:
            num_rows = max(len(series_data), 1)
            text += "var height_{} = {};\n".format(js_id, num_rows * 80 + 80)
        text += "var options = {\n"
        text += "  chart: {{ type: 'heatmap', width: width, height: height_{}, animations: {{ enabled: false }} }},\n".format(js_id)
        text += "  plotOptions: {\n"
        text += "    heatmap: {\n"
        text += "      radius: 2,\n"
        text += "      enableShades: false,\n"
        text += "      colorScale: {\n"
        text += "        ranges: [\n"
        text += ranges_js
        text += "        ]\n"
        text += "      }\n"
        text += "    }\n"
        text += "  },\n"
        text += "  dataLabels: { enabled: true, style: { colors: ['#000'] } },\n"
        text += "  series: [\n"
        text += series_js
        text += "  ],\n"
        text += "  xaxis: { type: 'category' },\n"
        text += "  title: {{ text: '{}' }},\n".format(web_helper.js_str(title))
        text += "  tooltip: { y: { formatter: function(val) { return val !== null ? val.toFixed(2) : 'N/A'; } } }\n"
        text += "};\n"
        # getElementById, not a '#id' CSS selector - chart_id may contain characters (e.g. "%") that
        # are invalid in an unescaped CSS identifier and would throw in querySelector
        text += "var chart_{jid} = new ApexCharts(document.getElementById('{cid}'), options);\n".format(jid=js_id, cid=web_helper.js_str(chart_id))
        text += "chart_{}.render();\n".format(js_id)
        text += "</script>\n"
        return text

    def render_timeline_chart(self, timeline_data, tagname, days):
        """
        Render a timeline chart for non-numerical data (like on/off states)
        Shows horizontal bars with different states as colored segments
        """

        js_str = web_helper.js_str

        # Build the initial template - use direct substitution, NOT .format(), to avoid
        # breakage when state values or entity names contain { or } characters
        series_count = len(timeline_data)
        text = (
            """
<script>
"""
            + web_helper.ESCAPE_HTML_JS
            + """
window.onresize = function() { location.reload(); };
var width = window.innerWidth;
var height = window.innerHeight;

// Use full width minus small margins
width = Math.max(800, width - 100);

// Calculate height based on number of series (compact timeline view)
var seriesCount = """
            + str(series_count)
            + """;
var baseHeight = Math.max(200, seriesCount * 50 + 100);
height = Math.min(400, baseHeight);

var options = {
  chart: {
    type: 'rangeBar',
    width: width,
    height: height,
    animations: {
      enabled: false
    },
    toolbar: {
      show: true
    }
  },
  plotOptions: {
    bar: {
      horizontal: true,
      barHeight: '70%',
      rangeBarGroupRows: false
    }
  },
  series: [
"""
        )

        # Process each entity's timeline data
        first_series = True
        # A rangeBar data point's "x" is the y-axis category, so entities sharing a name would
        # otherwise share a single unlabelled row with no way to tell which bar is which.
        for entity_name, entity_timeline in zip(distinct_entry_names(timeline_data), timeline_data):
            ranges = [{"x": entity_name, "y": [start, end], "fillColor": self.get_state_color(state), "label": state} for start, end, state in entity_state_ranges(entity_timeline["data"])]

            # Add series for this entity
            if not first_series:
                text += ","
            first_series = False

            text += "\n    {\n"
            text += f"      name: '{js_str(entity_name)}',\n"
            text += "      data: [\n"

            first_range = True
            for range_data in ranges:
                if not first_range:
                    text += ","
                first_range = False
                text += "        {\n"
                text += f"          x: '{js_str(range_data['x'])}',\n"
                text += f"          y: [{range_data['y'][0]}, {range_data['y'][1]}],\n"
                text += f"          fillColor: '{js_str(range_data['fillColor'])}',\n"
                text += f"          label: '{js_str(range_data['label'])}'\n"
                text += "        }\n"

            text += "      ]\n"
            text += "    }\n"

        text += (
            """
  ],
  xaxis: {
    type: 'datetime',
    labels: {
      datetimeUTC: false
    }
  },
  yaxis: {
    show: true,
    labels: {
      style: {
        fontSize: '14px'
      }
    }
  },
  tooltip: {
    custom: function({ seriesIndex, dataPointIndex, w }) {
      var data = w.config.series[seriesIndex].data[dataPointIndex];
      var start = new Date(data.y[0]);
      var end = new Date(data.y[1]);
      var duration = (data.y[1] - data.y[0]) / (1000 * 60); // minutes

      return '<div style="padding: 10px;">' +
        '<strong>' + escapeHtml(data.x) + '</strong><br/>' +
        'State: <strong>' + escapeHtml(data.label) + '</strong><br/>' +
        'From: ' + start.toLocaleString() + '<br/>' +
        'To: ' + end.toLocaleString() + '<br/>' +
        'Duration: ' + duration.toFixed(0) + ' minutes' +
        '</div>';
    }
  },
  legend: {
    show: false
  },
  dataLabels: {
    enabled: true,
    formatter: function(val, opts) {
      var label = opts.w.config.series[opts.seriesIndex].data[opts.dataPointIndex].label;
      return label;
    },
    style: {
      colors: ['#fff'],
      fontSize: '14px',
      fontWeight: 'bold'
    }
  }
};

var chart = new ApexCharts(document.getElementById('"""
            + js_str(tagname)
            + """'), options);
chart.render();
</script>
"""
        )

        return text

    def get_state_color(self, state):
        """
        Get a color for a given state value
        """
        state_lower = str(state).lower()

        # Common state colors
        color_map = {
            "on": "#4CAF50",  # Green
            "off": "#9E9E9E",  # Gray
            "true": "#4CAF50",  # Green
            "false": "#9E9E9E",  # Gray
            "open": "#FF9800",  # Orange
            "closed": "#2196F3",  # Blue
            "active": "#4CAF50",  # Green
            "inactive": "#9E9E9E",  # Gray
            "home": "#4CAF50",  # Green
            "away": "#FF9800",  # Orange
            "charging": "#FFC107",  # Amber
            "discharging": "#03A9F4",  # Light Blue
            "idle": "#9E9E9E",  # Gray
        }

        if state_lower in color_map:
            return color_map[state_lower]

        # Generate a color based on hash of the state string
        hash_val = sum(ord(c) for c in str(state))
        hue = (hash_val * 137) % 360  # Use golden angle for better distribution
        return "hsl({}, 65%, 50%)".format(hue)

    async def html_api_get_log(self, request):
        """
        JSON API to get log data with filtering and search
        """

        def highlight_search_term(text, search_term):
            """
            Highlight search term in text with HTML markup, case-insensitive
            """
            if not search_term or not text:
                return text

            # Create case-insensitive pattern for the original text
            pattern = re.compile(re.escape(search_term), re.IGNORECASE)

            # Split text around matches, then escape and highlight each part
            parts = pattern.split(text)
            matches = pattern.findall(text)

            result_parts = []

            for i, part in enumerate(parts):
                # Escape the regular text part
                result_parts.append(html_module.escape(part))

                # Add highlighted match if there is one
                if i < len(matches):
                    escaped_match = html_module.escape(matches[i])
                    highlighted_match = f'<mark class="search-highlight" style="background-color: #ffff00; font-weight: bold;">{escaped_match}</mark>'
                    result_parts.append(highlighted_match)

            return "".join(result_parts)

        try:
            # Off the event loop, so a large log doesn't hold up other requests while it is read
            logdata = await asyncio.to_thread(read_predbat_log)

            # Get query parameters
            args = request.query
            filter_type = args.get("filter", "warnings")  # all, info, warnings, errors
            levels = [level for level in args.get("levels", "").split(",") if level]  # error, warning, info: only these, in place of filter
            since_line = int(args.get("since", 0))  # Line number to start from
            max_lines = int(args.get("max_lines", 1024))  # Maximum lines to return
            search_term = args.get("search", "").lower().strip()  # Search term
            excludes = [phrase.strip() for phrase in args.get("exclude", "").lower().split("\n") if phrase.strip()]  # Phrases to leave out, one per line

            loglines = logdata.split("\n")
            total_lines = len(loglines)

            # Process log lines with filtering and search
            result_lines = []
            count_lines = 0
            lineno = total_lines - 1
            matched_lines = 0  # Count of lines that match search criteria before limiting
            total_search_matches = 0  # Total matches in entire file (used when search is active)

            while lineno >= 0:
                # Every match has to be counted for a search; otherwise stop at the lines the client already has, or
                # once the reply is full, as the log page polls this every two seconds and the log can reach 20 MB
                if not search_term and (count_lines >= max_lines or (since_line and lineno <= since_line)):
                    break

                line = loglines[lineno]
                line_lower = line.lower()

                # Skip empty lines, and lines the search leaves out before the slower checks below
                if not line.strip() or search_term not in line_lower:
                    lineno -= 1
                    continue

                # Apply log level filtering first - shared with the get_log MCP tool so the
                # two views of the same log can't drift apart (#4768)
                line_type = classify_log_line(log_entry_start(loglines, lineno))
                include_line = line_type in levels if levels else log_line_included(line_type, filter_type)

                # A phrase anywhere in an entry, such as the last line of its traceback, leaves out the whole entry
                if include_line and excludes:
                    entry_lower = log_entry_text(loglines, lineno).lower()
                    include_line = not any(phrase in entry_lower for phrase in excludes)

                if include_line and search_term:
                    total_search_matches += 1

                # Check if we've reached the max lines limit
                if count_lines >= max_lines:
                    include_line = False

                if include_line and (since_line == 0 or lineno > since_line):
                    matched_lines += 1
                    start_line = line[0:27] if len(line) >= 27 else line
                    rest_line = line[27:] if len(line) >= 27 else ""

                    # Apply highlighting if search term is present
                    if search_term:
                        highlighted_timestamp = highlight_search_term(start_line, search_term)
                        highlighted_message = highlight_search_term(rest_line, search_term)
                        highlighted_full_line = highlight_search_term(line, search_term)
                    else:
                        # Escape HTML characters even when no search highlighting
                        highlighted_timestamp = html_module.escape(start_line)
                        highlighted_message = html_module.escape(rest_line)
                        highlighted_full_line = html_module.escape(line)

                    result_lines.append(
                        {
                            "line_number": lineno,
                            "timestamp": highlighted_timestamp,
                            "message": highlighted_message,
                            "type": line_type,
                            "full_line": highlighted_full_line,
                            "raw_timestamp": start_line,  # Keep raw versions for any client-side processing
                            "raw_message": rest_line,
                            "raw_full_line": line,
                        }
                    )
                    count_lines += 1

                lineno -= 1

            # Reverse to get reverse chronological order (newest first)
            result_lines.reverse()

            response_data = {"status": "success", "total_lines": total_lines, "returned_lines": len(result_lines), "lines": result_lines, "filter": filter_type, "search_term": search_term}

            # If we have a search term, add information about total matches
            if search_term:
                response_data["search_matches"] = total_search_matches

            return web.json_response(response_data)

        except Exception as e:
            self.log(f"Error in html_api_get_log: {e}")
            return web.json_response({"status": "error", "message": str(e)}, status=500)

    async def html_api_post_state(self, request):
        """
        JSON API
        """
        json_data = await request.json()
        entity_id = json_data.get("entity_id", None)
        state = json_data.get("state", None)
        attributes = json_data.get("attributes", {})
        if entity_id:
            self.set_state_wrapper(entity_id, state, attributes=attributes)
            return web.Response(content_type="application/json", text='{"result": "ok"}')
        else:
            return web.Response(content_type="application/json", text='{"result": "error"}')

    def check_is_running(self):
        """
        Whether Predbat is running normally; a check that fails is logged and counts as not running.
        """
        try:
            return self.base.is_running()
        except Exception as e:
            self.log("Error checking if Predbat is running: {}".format(e))
            return False

    def get_health(self, last_updated):
        """
        True when Predbat is running normally, False when it isn't, None when it is still starting.

        After a restart the status sensor keeps the previous run's state until the first run records a
        new one, so is_running() is False without anything being wrong. That is only allowed for
        STARTUP_GRACE_MINUTES, so a start that never completes a run is still reported.

        last_updated is the status sensor's own last_updated attribute.
        """
        if self.check_is_running():
            return True

        started = getattr(self.base, "started_time", None)
        if started is None:
            return None
        if (datetime.now(timezone.utc) - started).total_seconds() > STARTUP_GRACE_MINUTES * 60:
            return False
        try:
            return None if datetime.fromisoformat(last_updated) < started else False
        except (ValueError, TypeError):
            # Missing, unreadable or without a time zone (as older versions wrote it), so not from this start
            return None

    async def html_api_get_status(self, request):
        """
        Get current Predbat dashboard status.

        This endpoint provides the live operational state used by the dashboard.
        The legacy calculating and battery_html fields are retained for backwards compatibility.
        debug_enable is no longer returned: the dashboard has no Debug switch (switch.predbat_debug_enable is a developer setting).
        """
        try:
            # Existing calculation state
            calculating = self.get_arg("active", False)

            if self.base.update_pending:
                calculating = True

            # Existing battery HTML used by the legacy dashboard
            battery_icon = self.get_battery_status_icon()

            # Predbat status entity
            status_entity = self.prefix + ".status"

            status = self.get_state_wrapper(status_entity, default="Unknown")

            detail = self.get_state_wrapper(status_entity, attribute="detail", default="")

            debug = self.get_state_wrapper(status_entity, attribute="debug", default="")

            last_updated = self.get_state_wrapper(status_entity, attribute="last_updated", default=None)

            # Time Predbat was last started
            last_started = self.get_state_wrapper(self.prefix + ".last_started", default=None)

            # Current operating mode
            mode = self.get_arg("mode", "")

            # Dashboard controls
            read_only = self.get_arg("set_read_only", False)

            status_notify = self.get_arg("set_status_notify", True)

            predbat_active, _ = self.get_ha_config("active", None)

            update_entity = "update.predbat_version"
            updating = self.get_state_wrapper(update_entity, attribute="in_progress", default=False) is True
            update_available = self.get_state_wrapper(update_entity, default="off") == "on"
            latest_version = self.get_state_wrapper(update_entity, attribute="latest_version", default=None)
            if latest_version in (None, "", "unknown", "unavailable", "check HACS"):
                latest_version = None

            # Configuration health
            config_errors = len(self.arg_errors)

            status_data = {
                # Existing API fields
                "calculating": calculating,
                "updating": updating,
                "battery_html": battery_icon,
                # Dashboard status
                "status": status,
                "detail": detail,
                "debug": str(debug or ""),
                "healthy": self.get_health(last_updated),
                "last_updated": last_updated,
                "last_started": last_started,
                "version": THIS_VERSION_DISPLAY,
                # A dev deploy (coverage/deploy) or git checkout adds its commit to the version, so the UI can offer developer previews
                "dev_build": THIS_VERSION_DISPLAY != THIS_VERSION,
                "latest_version": latest_version,
                "update_available": update_available,
                # Predbat configuration
                "mode": mode,
                "read_only": read_only,
                "status_notify": status_notify,
                "active": predbat_active,
                "chat_enabled": self.chat_enabled(),
                "plugin_pages": self.plugin_page_summaries(),
                "load_ml_enabled": bool(self.base.get_arg("load_ml_enable", False)),
                "predheat_enabled": bool(getattr(self.base, "predheat", None) and self.base.get_arg("predheat_enable", False)),
                # Configuration health
                "config_ok": config_errors == 0,
                "config_errors": config_errors,
            }

            return web.Response(content_type="application/json", text=json.dumps(status_data))

        except Exception as e:
            self.log("Error getting status: {}".format(e))

            return web.Response(status=500, content_type="application/json", text=json.dumps({"error": str(e)}))

    async def html_api_dashboard_control(self, request):
        """
        Update a Predbat dashboard control.

        This provides the React dashboard with a JSON API for the same
        controls exposed by the legacy /dash page.

        Supported controls:
        - mode
        - set_read_only
        - set_status_notify
        - active
        """
        try:
            data = await request.json()

            control = data.get("control")
            value = data.get("value")

            # Mode is represented by a Home Assistant select entity.
            if control == "mode":
                if not isinstance(value, str):
                    return web.json_response({"result": "error", "error": "Mode must be a string"}, status=400)

                entity_id = f"select.{self.prefix}_mode"

                await self.set_state_external(entity_id, value)

            # The remaining dashboard controls are Home Assistant switches.
            elif control in ["set_read_only", "set_status_notify", "active"]:
                if not isinstance(value, bool):
                    return web.json_response({"result": "error", "error": "Switch value must be boolean"}, status=400)

                entity_id = f"switch.{self.prefix}_{control}"

                await self.set_state_external(entity_id, value)

            else:
                return web.json_response({"result": "error", "error": f"Unsupported control: {control}"}, status=400)

            self.log(f"Dashboard control updated: {control} = {value}")

            return web.json_response({"result": "ok", "control": control, "value": value})

        except Exception as e:
            self.log(f"ERROR: Failed to update dashboard control: {str(e)}")

            return web.json_response({"result": "error", "error": str(e)}, status=500)

    async def html_api_power_flow(self, request):
        """
        Return live power-flow and Overview data for the React dashboard.

        Uses the same values and sign conventions as the legacy SVG diagram so
        the React UI does not have to reinterpret inverter data. Optional
        Overview entities resolve here so the browser never needs Home
        Assistant credentials.
        """
        try:
            grid_power = self.base.grid_power
            battery_power = self.base.battery_power
            pv_power = self.base.pv_power
            load_power = self.base.load_power

            # Car charging is handled the same way as the legacy power-flow view.
            car_configured = self.base.car_charging_power_configured
            car_power = self.base.car_charging_power
            car_inside_clamp = self.base.car_energy_reported_load
            house_power = max(0, load_power - car_power) if car_configured and car_inside_clamp else load_power

            sun_state = self.get_state_wrapper(entity_id="sun.sun", default=None)
            predheat_config = self.get_arg("predheat", default={}, indirect=False)
            if not isinstance(predheat_config, dict):
                predheat_config = {}
            weather_entity = self.overview_weather_entity()
            weather_state = self.get_state_wrapper(entity_id=weather_entity, default=None)
            weather_temperature = _optional_float(self.get_state_wrapper(entity_id=weather_entity, attribute="temperature", default=None))
            weather_temperature_unit = self.get_state_wrapper(entity_id=weather_entity, attribute="temperature_unit", default="")
            weather = None
            if weather_state not in (None, "unknown", "unavailable") or weather_temperature is not None:
                weather = {
                    "state": weather_state,
                    "temperature": weather_temperature,
                    "temperature_unit": weather_temperature_unit or "",
                    # Percentage cloud cover for the Overview clouds; None where the provider doesn't report it
                    "cloud_coverage": _optional_float(self.get_state_wrapper(entity_id=weather_entity, attribute="cloud_coverage", default=None)),
                    # Wind slants the Overview rain; the bearing is where the wind blows from
                    "wind_speed": _optional_float(self.get_state_wrapper(entity_id=weather_entity, attribute="wind_speed", default=None)),
                    "wind_speed_unit": self.get_state_wrapper(entity_id=weather_entity, attribute="wind_speed_unit", default=None) or None,
                    "wind_bearing": _optional_float(self.get_state_wrapper(entity_id=weather_entity, attribute="wind_bearing", default=None)),
                }

            # Rough home position (1 decimal place) so the Overview can place the sun and moon
            home_latitude = _optional_float(self.get_state_wrapper(entity_id="zone.home", attribute="latitude", default=None))
            home_longitude = _optional_float(self.get_state_wrapper(entity_id="zone.home", attribute="longitude", default=None))
            location = {"latitude": round(home_latitude, 1), "longitude": round(home_longitude, 1)} if home_latitude is not None and home_longitude is not None else None

            pv_forecast_today = _optional_float(self.get_state_wrapper(entity_id="sensor." + self.prefix + "_pv_today", default=None, required_unit="kWh"))
            if pv_forecast_today is None:
                pv_forecast_today = _optional_float(self.get_arg("pv_forecast_today", default=None, required_unit="kWh"))

            missing_values = (None, "unknown", "unavailable", "")

            def _readings(values):
                """Readings as a list, without missing entities or unavailable states."""
                return [value for value in (values if isinstance(values, list) else [values]) if value not in missing_values]

            def _planned_label(value):
                """
                A yes/no car_charging_planned reading (a binary sensor or True/False) is labelled by car_charging_planned_response;
                a descriptive charger state such as "EV Connected" says more as it reads, so it is kept.
                """
                if isinstance(value, bool) or str(value).strip().lower() in ("on", "off", "true", "false", "yes", "no", "enable", "disable"):
                    return "Planned" if str(value).strip().lower() in self.base.car_charging_planned_response else "Not planned"
                return value

            # A configured but missing status entity must still fall back to car_charging_planned
            car_status_values = _readings(self.get_arg("car_charging_status", default=None)) or [_planned_label(value) for value in _readings(self.get_arg("car_charging_planned", default=None))]
            car_status = str(car_status_values[0]) if car_status_values else None

            # Status and SOC are indexed by car; charger power and energy may be
            # shared by several cars, so keep those as combined readings.
            car_socs = self.get_arg("car_charging_soc", default=None)
            status_values = self.get_arg("car_charging_status", default=None)
            planned_values = self.get_arg("car_charging_planned", default=None)
            # Raw list: resolving would format {..} in a name and drop that entry, shifting later names
            car_names = self.base.args.get("car_names", [])
            if not isinstance(car_socs, list):
                car_socs = [car_socs]
            if not isinstance(status_values, list):
                status_values = [status_values]
            if not isinstance(planned_values, list):
                planned_values = [planned_values]
            if not isinstance(car_names, list):
                car_names = [car_names]
            # Read overrides once here: get_arg logs a note for every overridden read, and this endpoint is polled
            soc_overrides = {}
            for entry in self.base.get_manual_api("car_charging_soc"):
                soc_overrides.setdefault(entry.get("index") if entry.get("index") is not None else 0, entry.get("value"))
            # Empty until the fetch cycle fills them
            manual_soc = self.base.car_charging_manual_soc
            tracked_kwh = self.base.car_charging_soc
            battery_sizes = self.base.car_charging_battery_size
            charging_states = self.base.car_charging_now_state
            cars = []
            for index in range(self.num_cars):
                # A status sensor is shown as it reads; car_charging_planned means what its response list says
                status = status_values[index] if index < len(status_values) else None
                if status in missing_values:
                    planned = planned_values[index] if index < len(planned_values) else None
                    status = None if planned in missing_values else _planned_label(planned)
                name = car_names[index].strip() if index < len(car_names) and isinstance(car_names[index], str) else ""
                if index < len(manual_soc) and manual_soc[index] and index < len(tracked_kwh) and index < len(battery_sizes) and battery_sizes[index]:
                    # Predbat tracks this car's SOC itself, so show the level the plan uses
                    soc = tracked_kwh[index] / battery_sizes[index] * 100
                elif index in soc_overrides:
                    soc = soc_overrides[index]
                else:
                    soc = self.get_arg("car_charging_soc", default=None, index=index, can_override=False) if index < len(car_socs) else None
                # The fetch cycle's reading, so each row agrees with the rest of the card
                charging = charging_states[index] if index < len(charging_states) else None
                # True or False from a car_charging_plugged sensor, None without one or while it is unavailable
                plug_arg = self.base.car_plug_arg(index)
                plugged = self.base.car_plugged_in_now(index, plug_arg) if plug_arg else None
                cars.append({"name": name or None, "status": str(status) if status is not None else None, "soc": _optional_float(soc), "charging": charging, "plugged": plugged})
            # Before the first fetch num_cars is 0, so read car 0 directly, still without get_arg's per-poll override note
            car_soc = cars[0]["soc"] if cars else _optional_float(soc_overrides.get(0, self.get_arg("car_charging_soc", default=None, index=0, can_override=False)))

            # Energy charged since midnight from the scaled kWh history, so a session, daily or lifetime sensor all read the same
            # Real minutes since midnight, so a clock-change day reads back to the right start (GH#5760)
            car_energy_today = get_now_from_cumulative(self.base.car_charging_energy, self.minutes_since_day_start(), backwards=True) if self.base.car_charging_energy else None

            ashp = None
            predheat_is_pump = bool(predheat_config) and str(predheat_config.get("mode", "pump")).lower() == "pump"
            ashp_enabled = predheat_is_pump
            if "ashp_enable" in self.base.args:
                ashp_enabled = self.get_arg("ashp_enable", default=False, indirect=False)
            if ashp_enabled:
                ashp_power_entity = self.get_arg("ashp_power", default=None, indirect=False)
                ashp_status_entity = self.get_arg("ashp_status", default=None, indirect=False)
                internal_temperature_entity = self.get_arg("internal_temperature", default=None, indirect=False)
                ashp_energy_entity = self.get_arg("heat_energy", default=None, indirect=False)
                if not ashp_energy_entity:
                    ashp_energy_entity = self.get_arg("ashp_energy_today", default=None, indirect=False)
                ashp_power = None
                ashp_status = None
                ashp_energy = None
                internal_temperature = None

                if ashp_power_entity:
                    ashp_power = _optional_float(self.get_state_wrapper(entity_id=ashp_power_entity, default=None, required_unit="W"))
                if ashp_status_entity:
                    status_value = self.get_state_wrapper(entity_id=ashp_status_entity, default=None)
                    if status_value not in (None, "unknown", "unavailable"):
                        ashp_status = str(status_value)
                if ashp_energy_entity:
                    ashp_energy = _optional_float(self.get_state_wrapper(entity_id=ashp_energy_entity, default=None, required_unit="kWh"))
                elif predheat_is_pump:
                    ashp_energy = _optional_float(getattr(getattr(self.base, "predheat", None), "heat_energy_today", None))

                if predheat_is_pump:
                    predheat_internal_temperature = getattr(getattr(self.base, "predheat", None), "internal_temperature", None)
                    if isinstance(predheat_internal_temperature, dict):
                        internal_temperature = _optional_float(predheat_internal_temperature.get(0))

                if internal_temperature is None and internal_temperature_entity:
                    internal_temperature = _optional_float(self.get_state_wrapper(entity_id=internal_temperature_entity, default=None))

                hot_water_entity = (predheat_config.get("hot_water_temperature") if predheat_is_pump else None) or self.get_arg("hot_water_temperature", default=None, indirect=False)
                hot_water_temperature = self.read_temperature(hot_water_entity, "°C")

                ashp = {"power": ashp_power, "status": ashp_status, "energy_today": ashp_energy, "internal_temperature": internal_temperature, "hot_water_temperature": hot_water_temperature}

            # Match the existing diagram's direction thresholds/sign conventions.
            grid_importing = grid_power <= -10
            battery_discharging = battery_power >= 10
            battery_charging = battery_power <= -10
            pv_generating = pv_power > 0

            # These sensors are optional and read 0 when not set up, or when their re: pattern matched nothing ([None]),
            # which would show the missing power as losses
            sensors = [self.base.args.get(name) for name in ("load_power", "grid_power", "battery_power")]
            losses_available = all(any(sensor) if isinstance(sensor, list) else sensor for sensor in sensors)

            return web.json_response(
                {
                    "grid_power": grid_power,
                    "updated_at": self.base.power_flow_updated_at,
                    "battery_power": battery_power,
                    "pv_power": pv_power,
                    "load_power": load_power,
                    "house_power": house_power,
                    "losses_available": bool(losses_available),
                    "soc_percent": self.base.soc_percent,
                    "grid_importing": grid_importing,
                    "battery_charging": battery_charging,
                    "battery_discharging": battery_discharging,
                    "pv_generating": pv_generating,
                    "sun_state": sun_state,
                    "location": location,
                    # False when carbon is enabled but no forecast arrived (e.g. the Carbon Intensity API is down), so the plan's zeros aren't real
                    "carbon_available": self.carbon_forecast_available(),
                    "currency_symbols": self.currency_symbols,
                    "currency_code": self.currency_code,
                    "pv_forecast_today": pv_forecast_today,
                    "totals": {
                        "load_today": _optional_float(getattr(self.base, "load_minutes_now", None)),
                        "pv_today": _optional_float(getattr(self.base, "pv_today_now", None)),
                        "import_today": _optional_float(getattr(self.base, "import_today_now", None)),
                        "export_today": _optional_float(getattr(self.base, "export_today_now", None)),
                        "cost_today": _optional_float(getattr(self.base, "cost_today_sofar", None)) or 0,
                    },
                    "weather": weather,
                    "car": {
                        "configured": car_configured,
                        "power": car_power,
                        "inside_clamp": car_inside_clamp,
                        "charging": car_configured and car_power >= 10,
                        "status": car_status,
                        "soc": car_soc,
                        "energy_today": car_energy_today,
                        "cars": cars,
                    },
                    "ashp": ashp,
                }
            )

        except Exception as e:
            self.log(f"ERROR: Failed to get power-flow data: {str(e)}")
            return web.json_response({"error": str(e)}, status=500)

    async def html_api_ping(self, request):
        """
        Check if Predbat is running
        return error 500 if not running
        """
        if self.check_is_running():
            return web.Response(content_type="application/json", text='{"result": "ok"}')
        else:
            return web.Response(status=500, content_type="application/json", text='{"result": "error"}')

    async def html_api_get_state(self, request):
        """
        JSON API
        """
        args = request.query
        state_data = self.get_state_wrapper()
        if "entity_id" in args:
            text = json.dumps(state_data.get(args["entity_id"], {}))
            return web.Response(content_type="application/json", text=text)
        else:
            text = json.dumps(state_data)
            return web.Response(content_type="application/json", text=text)

    def overview_weather_entity(self):
        """
        The weather entity Overview shows: PredHeat's, else the standalone weather setting, else Home Assistant's default.
        """
        predheat_config = self.get_arg("predheat", default={}, indirect=False)
        if not isinstance(predheat_config, dict):
            predheat_config = {}
        return predheat_config.get("weather") or self.get_arg("weather", default=None, indirect=False) or "weather.forecast_home"

    def read_temperature(self, entity_id, required_unit):
        """
        Return an entity's temperature in the required unit, or None without one. An entity with no temperature unit, such as an
        attribute of a water heater, is in Home Assistant's unit, which the weather entity reports.
        """
        value = _optional_float(self.get_state_wrapper(entity_id=entity_id, default=None)) if is_entity_id(entity_id) else None
        if value is None:
            return None
        unit = self.get_state_wrapper(entity_id=entity_id.split("$")[0], attribute="unit_of_measurement", default=None)
        if not temperature_scale(unit):
            unit = self.get_state_wrapper(entity_id=self.overview_weather_entity(), attribute="temperature_unit", default=None)
        return convert_temperature(value, unit, required_unit) if temperature_scale(unit) else value

    def fetch_weather_forecast(self, entity_id):
        """
        Fetch the hourly and daily forecasts for the Overview Solar & Weather card and the Solar Forecast page, keeping only the fields they show.
        """
        forecast = {}
        for kind, limit in (("hourly", 7 * 24), ("daily", 7)):
            result = self.call_service_wrapper("weather/get_forecasts", type=kind, entity_id=entity_id, return_response=True)
            items = result.get(entity_id, {}).get("forecast", []) if isinstance(result, dict) else []
            forecast[kind] = [{field: item.get(field) for field in WEATHER_FORECAST_FIELDS} for item in items[:limit] if isinstance(item, dict)]
        # Providers start at the present hour, so the Solar Forecast page's earlier hours of today come from the recorder
        try:
            first = str2time(forecast["hourly"][0]["datetime"]) if forecast["hourly"] else self.midnight_utc
            if first > self.midnight_utc:
                forecast["hourly"] = self.fetch_weather_history(entity_id, first) + forecast["hourly"]
        except (KeyError, TypeError, ValueError) as exc:
            # Some integrations give times without a time zone; the forecast itself is still good
            self.log("Warn: Web: could not add today's earlier hours to the forecast from {}: {}".format(entity_id, exc))
        return forecast

    def fetch_weather_history(self, entity_id, end):
        """
        The recorded weather at the end of each hour from midnight today until the given time, as hourly forecast items.
        """
        start = self.midnight_utc
        # Most of a weather entity's changes are to its attributes alone
        history = self.base.ha_interface.get_history_window(entity_id, start, self.now_utc_exact, significant_changes_only=False)
        records = history[0] if history else []
        records = [(str2time(record["last_updated"]), record) for record in records if record.get("state") not in (None, "unknown", "unavailable")]
        items = []
        while start < end:
            hour_end = start + timedelta(hours=1)
            latest = next((record for updated, record in reversed(records) if updated < hour_end), None)
            if latest:
                items.append({**{field: latest.get("attributes", {}).get(field) for field in WEATHER_FORECAST_FIELDS}, "datetime": start.isoformat(), "condition": latest["state"]})
            start = hour_end
        return items

    async def html_api_weather_forecast(self, request):
        """
        JSON API - hourly and daily forecast for the Overview Solar & Weather card and the Solar Forecast page, cached so wall displays don't poll Home Assistant
        """
        entity_id = self.overview_weather_entity()
        now = datetime.now(timezone.utc).timestamp()
        cache = self.weather_forecast_cache
        if not cache or cache["entity_id"] != entity_id or now - cache["fetched"] >= WEATHER_FORECAST_CACHE_SECONDS:
            forecast = await asyncio.get_running_loop().run_in_executor(None, self.fetch_weather_forecast, entity_id)
            cache = {"entity_id": entity_id, "fetched": now, **forecast}
            # An empty answer isn't kept, so a weather entity that is still starting up is retried on the next request
            if forecast["hourly"] or forecast["daily"]:
                self.weather_forecast_cache = cache
        temperature_unit = self.get_state_wrapper(entity_id=entity_id, attribute="temperature_unit", default="") or ""
        precipitation_unit = self.get_state_wrapper(entity_id=entity_id, attribute="precipitation_unit", default="") or ""
        data = {"hourly": cache["hourly"], "daily": cache["daily"], "temperature_unit": temperature_unit, "precipitation_unit": precipitation_unit}
        return web.Response(content_type="application/json", text=json.dumps(data))

    def get_solar_hours(self, slots, starts, estimate, from_dawn):
        """
        Today's forecast slots averaged into local hours, in kW, leaving out hours without sun, each with the average generated in it so far.
        from_dawn says that the slots reach back to first light, so the first hour isn't part-way through the day.
        """
        hours = {}
        for slot, start in zip(slots, starts):
            hours.setdefault(start.astimezone(self.local_tz).replace(minute=0, second=0, microsecond=0), []).append(slot[estimate])
        # Cumulative kWh by minutes back from now_utc. Each run empties it while it fetches, so the last reading stands in until then
        if self.base.pv_today:
            self.solar_generation = (self.now_utc, self.base.pv_today)
        now, generated = self.solar_generation or (self.now_utc, {})
        result = []
        for start, powers in hours.items():
            forecast = dp2(sum(powers) / len(powers))
            if forecast <= 0:
                continue
            age = int((now - start).total_seconds() / 60)
            length = min(age, 60)
            # An hour that has only just begun has too little in it to average
            power = None
            if length >= PREDICT_STEP and age in generated and age - length in generated:
                power = max(generated[age - length] - generated[age], 0) * 60 / length
                midnight = int((now - self.midnight_utc).total_seconds() / 60)
                if from_dawn and not result and midnight in generated:
                    # A counter's first step of the day is spread back over the night, so the first hour takes in what came before it
                    power += max(generated[age] - generated[midnight], 0)
                power = dp2(power)
            result.append({"start": start.isoformat(), "forecast": forecast, "generated": power})
        return result

    def split_solar_today(self, today, tomorrow, estimates, estimate, now):
        """
        Add to today's forecast what was expected by now, the power now, and the hours with sun. tomorrow is a list with the next day, if there is one.
        """
        slots = today["slots"]
        starts = [str2time(slot["period_start"]) for slot in slots]
        # Worked out here rather than read from the entity's remaining attributes, which are only refreshed every plan interval
        period = min([(later - start).total_seconds() for start, later in zip(starts, starts[1:])], default=30 * 60)

        # A forecast first fetched part-way through the day lacks the morning, or has zeros for it, so its sun comes up well after tomorrow's
        def sunrise(day):
            """The local minute of the day of its first slot with sun, or midnight at its end without one."""
            first = next((str2time(slot["period_start"]).astimezone(self.local_tz) for slot in day["slots"] if slot[estimate] > 0), None)
            return first.hour * 60 + first.minute if first else 24 * 60

        # Without sun in a next day to compare with, the morning can't be vouched for
        from_dawn = bool(tomorrow) and sunrise(today) <= sunrise(tomorrow[0]) + 60 < 24 * 60
        if from_dawn:
            # As a share of the day's total, since the rounded slots don't quite add up to it
            elapsed = [min(max((now - start).total_seconds(), 0), period) for start in starts]
            today["so_far"] = {}
            for total, key in estimates.items():
                passed = sum(slot[key] * seconds / period for slot, seconds in zip(slots, elapsed))
                today["so_far"][total] = dp2((today[total] or 0) * passed / (sum(slot[key] for slot in slots) or 1))
        current = next((slot for slot, start in zip(slots, starts) if 0 <= (now - start).total_seconds() < period), None)
        today["now"] = {total: current[key] if current else 0 for total, key in estimates.items()}
        today["hours"] = self.get_solar_hours(slots, starts, estimate, from_dawn)

    def get_solar_forecast_data(self):
        """
        The published solar forecast by day for the modern interface, from today onwards, with today's forecast split at the present time.
        """
        estimates = {"total": "pv_estimate", "total10": "pv_estimate10", "total90": "pv_estimate90", "totalCL": "pv_estimateCL"}
        now = self.now_utc_exact
        calibrated = self.get_arg("metric_pv_calibration_enable", default=True)
        days = []
        for name in ("today", "tomorrow", "d2", "d3", "d4", "d5", "d6"):
            entity_id = "sensor.{}_pv_{}".format(self.prefix, name)
            attributes = self.base.dashboard_values.get(entity_id, {}).get("attributes", {})
            slots = attributes.get("detailedForecast")
            if not slots:
                continue
            # Dated by its own slots, as just after midnight the entities still hold the days they were published for
            date = str2time(slots[0]["period_start"]).astimezone(self.local_tz).date()
            offset = (date - now.date()).days
            if offset < 0:
                continue
            day = {"entity_id": entity_id, "offset": offset, "date": date.isoformat(), "slots": slots, **{total: attributes.get(total) for total in estimates}}
            days.append(day)
        if days and days[0]["offset"] == 0:
            self.split_solar_today(days[0], days[1:2], estimates, "pv_estimateCL" if calibrated else "pv_estimate", now)
        return {
            "calibrated": calibrated,
            # Without a generation sensor today's total stays at 0, which would read as a failed array
            "measured": "pv_today" in self.base.args or bool(self.get_arg("ge_cloud_data", default=False)),
            "days": days,
        }

    async def html_api_solar_forecast(self, request):
        """
        JSON API - the solar forecast for the Dashboard's Solar Forecast card and the Solar Forecast page
        """
        return web.json_response(self.get_solar_forecast_data())

    async def html_api_post_service(self, request):
        """
        JSON API
        """
        json_data = await request.json()
        service = json_data.get("service", None)
        service_data = json_data.get("data", {})
        if service:
            result = self.base.call_service_wrapper(service, **service_data)
            return web.Response(content_type="application/json", text=json.dumps(result))
        else:
            return web.Response(content_type="application/json", text='{"result": "error"}')

    def plan_data_hash(self, *data):
        """Hash of the overrides and the three published snapshots, which a page sends back to ask whether anything changed."""
        return hashlib.md5(json.dumps(data, sort_keys=True).encode()).hexdigest()

    async def html_api_plan_data(self, request):
        """
        JSON API - Return plan data for all three views
        Supports conditional fetch: if the client sends back the hash of what it already has, returns {unchanged: true}
        """
        client_overrides_hash = request.rel_url.query.get("overrides_hash")

        # Fetch plan data
        plan_entity = self.prefix + ".plan_html"
        yesterday_entity = self.prefix + ".cost_yesterday"
        baseline_entity = self.prefix + ".savings_yesterday_predbat"

        # Get JSON data (with timestamps embedded in the JSON)
        published_plan = plan_json = self.get_state_wrapper(entity_id=plan_entity, attribute="raw", default=None)
        if plan_json:
            # Work on our own copy rather than modifying the
            # object returned from Home Assistant state.
            plan_json = dict(plan_json)

            plan_json["car_charging_from_battery"] = bool(getattr(self.base, "car_charging_from_battery", True))

            plan_json["car_energy_reported_load"] = bool(getattr(self.base, "car_energy_reported_load", False))
        plan_timestamp = plan_json.get("timestamp", None) if plan_json else None

        yesterday_json = self.get_state_wrapper(entity_id=yesterday_entity, attribute="json", default=None)
        yesterday_timestamp = yesterday_json.get("timestamp", None) if yesterday_json else None

        baseline_json = self.get_state_wrapper(entity_id=baseline_entity, attribute="json", default=None)
        baseline_timestamp = baseline_json.get("timestamp", None) if baseline_json else None

        # Get current manual overrides
        # Read-only: these run on the web server's own thread, so writing the decoded
        # selection back could persist times captured mid-recompute (#4900)
        manual_charge_times = self.base.manual_times("manual_charge", update=False)
        manual_export_times = self.base.manual_times("manual_export", update=False)
        manual_freeze_charge_times = self.base.manual_times("manual_freeze_charge", update=False)
        manual_freeze_export_times = self.base.manual_times("manual_freeze_export", update=False)
        manual_demand_times = self.base.manual_times("manual_demand", update=False)
        manual_import_rates = self.base.manual_rates("manual_import_rates", update=False)
        manual_export_rates = self.base.manual_rates("manual_export_rates", update=False)
        manual_load_adjust = self.base.manual_rates("manual_load_adjust", update=False)
        manual_soc_keep = self.base.manual_rates("manual_soc", update=False)
        manual_soc_max_keep = self.base.manual_rates("manual_soc_max", update=False)

        # Convert manual rates dicts to list format for JavaScript
        manual_import_rates_list = [{"minutes": k, "rate": v} for k, v in manual_import_rates.items()]
        manual_export_rates_list = [{"minutes": k, "rate": v} for k, v in manual_export_rates.items()]
        manual_load_adjust_list = [{"minutes": k, "adjustment": v} for k, v in manual_load_adjust.items()]
        manual_soc_list = [{"minutes": k, "target": v} for k, v in manual_soc_keep.items()]
        manual_soc_max_list = [{"minutes": k, "target": v} for k, v in manual_soc_max_keep.items()]

        # Build overrides object
        overrides = {
            "manual_charge_times": manual_charge_times,
            "manual_export_times": manual_export_times,
            "manual_freeze_charge_times": manual_freeze_charge_times,
            "manual_freeze_export_times": manual_freeze_export_times,
            "manual_demand_times": manual_demand_times,
            "manual_import_rates": manual_import_rates_list,
            "manual_export_rates": manual_export_rates_list,
            "manual_load_adjust": manual_load_adjust_list,
            "manual_soc": manual_soc_list,
            "manual_soc_max": manual_soc_max_list,
        }

        overrides_hash = self.plan_data_hash(overrides, published_plan, yesterday_json, baseline_json)

        # Nothing changed, or there is no server data yet. Timestamps are not compared: one run publishes its plan twice with
        # the same one, and as text they sort wrongly when the clocks go back
        data_unchanged = client_overrides_hash == overrides_hash or not (plan_timestamp or yesterday_timestamp or baseline_timestamp)

        if data_unchanged:
            return web.json_response({"unchanged": True, "overrides_hash": overrides_hash})

        # Build full response with data
        response_data = {
            "unchanged": False,
            "plan": plan_json,
            "yesterday": yesterday_json,
            "baseline": baseline_json,
            "overrides": overrides,
            "overrides_hash": overrides_hash,
            "history_days": self.history_day_names(),
            "history_day_events": self.history_day_events(),
        }

        return web.json_response(response_data)

    def history_day_names(self):
        """The dates (YYYY-MM-DD, oldest first) the History view's day picker can show, from predbat.plan_history."""
        days = self.get_state_wrapper(entity_id=self.prefix + ".plan_history", attribute="days", default=None)
        return sorted(days) if isinstance(days, dict) else []

    def history_day_events(self):
        """The recorded events (saving session, free electricity, Axle) on each older History day that had any, as {date: [labels]}."""
        days = self.get_state_wrapper(entity_id=self.prefix + ".plan_history", attribute="days", default=None)
        if not isinstance(days, dict):
            return {}
        return {day: plan["history_events"] for day, plan in days.items() if isinstance(plan, dict) and plan.get("history_events")}

    async def html_api_plan_history(self, request):
        """
        JSON API - Return the History view's plan JSON for one older day (?date=YYYY-MM-DD), or 404
        """
        day = request.rel_url.query.get("date", "")
        days = self.get_state_wrapper(entity_id=self.prefix + ".plan_history", attribute="days", default=None)
        if not isinstance(days, dict) or day not in days:
            return web.json_response({"error": "no history for date"}, status=404)
        return web.json_response(days[day])

    async def html_plan(self, request):
        """
        Serve the classic plan interface.
        """
        return await self.html_plan_legacy(request)

    async def html_plan_legacy(self, request):
        """
        Return the Predbat plan as an HTML page with client-side JSON rendering
        """
        self.default_page = "./plan"

        # Disable page refresh - JavaScript will handle updates
        text = self.get_header("Predbat Plan", refresh=5 * 60)  # Set a long refresh interval just in case, but JS will handle it

        # Add CSS
        text += web_helper.get_plan_css()

        # Add warning/error divs
        text += '<div id="staleWarning" style="display:none; padding:10px; background:#fff3cd; color:#856404; border:1px solid #ffc107; margin-bottom:10px;">&#9888;&#65039; Plan data is stale</div>'
        text += '<div id="planError" style="display:none; padding:10px; background:#fee; color:#c00; border:1px solid #c00; margin-bottom:10px;"></div>'

        # Add view switcher buttons
        text += '<div style="margin-bottom: 15px; display: flex; gap: 8px; align-items: center;">'
        text += '<button class="view-button" data-view="plan" onclick="switchView(\'plan\')" style="padding: 6px 12px; border-radius: 3px; font-size: 14px; border: 1px solid #ddd; background-color: #4CAF50; color: white; cursor: pointer;">Plan</button>'
        text += '<button class="view-button" data-view="yesterday" onclick="switchView(\'yesterday\')" style="padding: 6px 12px; border-radius: 3px; font-size: 14px; border: 1px solid #ddd; background-color: #f0f0f0; color: black; cursor: pointer;">History</button>'
        text += '<button class="view-button" data-view="baseline" onclick="switchView(\'baseline\')" style="padding: 6px 12px; border-radius: 3px; font-size: 14px; border: 1px solid #ddd; background-color: #f0f0f0; color: black; cursor: pointer;">Yesterday Without Predbat</button>'
        text += '<span id="planTimestamp" style="margin-left: 16px; font-size: 13px; color: #666;"></span>'
        text += '<label id="debugToggleLabel" style="margin-left: auto;"><input type="checkbox" id="debugToggle" onchange="onDebugToggleChange()"> Show Debug</label>'
        text += "</div>"

        # Day picker for the History view, filled in by renderHistoryPicker()
        text += '<div id="historyPicker" style="display:none; margin-bottom: 10px; gap: 6px; flex-wrap: wrap;"></div>'

        # Add plan container
        text += '<div id="planContainer"></div>'

        # Fetch all three JSON datasets
        plan_json = self.get_state_wrapper(entity_id=self.prefix + ".plan_html", attribute="raw", default=None)
        yesterday_json = self.get_state_wrapper(entity_id=self.prefix + ".cost_yesterday", attribute="json", default=None)
        baseline_json = self.get_state_wrapper(entity_id=self.prefix + ".savings_yesterday_predbat", attribute="json", default=None)

        # Fetch override data
        # Read-only: these run on the web server's own thread, so writing the decoded
        # selection back could persist times captured mid-recompute (#4900)
        manual_charge_times = self.base.manual_times("manual_charge", update=False)
        manual_export_times = self.base.manual_times("manual_export", update=False)
        manual_freeze_charge_times = self.base.manual_times("manual_freeze_charge", update=False)
        manual_freeze_export_times = self.base.manual_times("manual_freeze_export", update=False)
        manual_demand_times = self.base.manual_times("manual_demand", update=False)
        manual_import_rates = self.base.manual_rates("manual_import_rates", update=False)
        manual_export_rates = self.base.manual_rates("manual_export_rates", update=False)
        manual_load_adjust = self.base.manual_rates("manual_load_adjust", update=False)
        manual_soc_keep = self.base.manual_rates("manual_soc", update=False)
        manual_soc_max_keep = self.base.manual_rates("manual_soc_max", update=False)

        # Convert manual rates dicts to list format for JavaScript
        manual_import_rates_list = [{"minutes": k, "rate": v} for k, v in manual_import_rates.items()]
        manual_export_rates_list = [{"minutes": k, "rate": v} for k, v in manual_export_rates.items()]
        manual_load_adjust_list = [{"minutes": k, "adjustment": v} for k, v in manual_load_adjust.items()]
        manual_soc_list = [{"minutes": k, "target": v} for k, v in manual_soc_keep.items()]
        manual_soc_max_list = [{"minutes": k, "target": v} for k, v in manual_soc_max_keep.items()]

        # Build overrides object
        overrides = {
            "manual_charge_times": manual_charge_times,
            "manual_export_times": manual_export_times,
            "manual_freeze_charge_times": manual_freeze_charge_times,
            "manual_freeze_export_times": manual_freeze_export_times,
            "manual_demand_times": manual_demand_times,
            "manual_import_rates": manual_import_rates_list,
            "manual_export_rates": manual_export_rates_list,
            "manual_load_adjust": manual_load_adjust_list,
            "manual_soc": manual_soc_list,
            "manual_soc_max": manual_soc_max_list,
        }

        overrides_hash = self.plan_data_hash(overrides, plan_json, yesterday_json, baseline_json)

        # Embed initial data in script tags
        text += "<script>"
        text += f"window.planData = {web_helper.json_for_script(plan_json)};"
        text += f"window.yesterdayData = {web_helper.json_for_script(yesterday_json)};"
        text += f"window.baselineData = {web_helper.json_for_script(baseline_json)};"
        text += f"window.overridesData = {web_helper.json_for_script(overrides)};"
        text += f"window.overridesHash = {web_helper.json_for_script(overrides_hash)};"
        text += f"window.historyDays = {web_helper.json_for_script(self.history_day_names())};"
        text += f"window.historyDayEvents = {web_helper.json_for_script(self.history_day_events())};"
        text += "</script>"

        # Include renderer JavaScript (which declares newestDataTimestamp variable)
        text += web_helper.get_plan_renderer_js()

        # Initialise newestDataTimestamp from the initial data loaded, and start automatic updates
        text += "<script>"
        text += "// Find newest timestamp from initial data\n"
        text += "const initialTimestamps = [];\n"
        text += "if (window.planData && window.planData.timestamp) initialTimestamps.push(window.planData.timestamp);\n"
        text += "if (window.yesterdayData && window.yesterdayData.timestamp) initialTimestamps.push(window.yesterdayData.timestamp);\n"
        text += "if (window.baselineData && window.baselineData.timestamp) initialTimestamps.push(window.baselineData.timestamp);\n"
        text += "if (initialTimestamps.length > 0) newestDataTimestamp = initialTimestamps.reduce((a, b) => a > b ? a : b);\n"
        text += "window.addEventListener('load', function() { updateTimestampDisplay(); startPlanUpdates(); });\n"
        text += "window.addEventListener('resize', adjustResponsiveSizes);\n"
        text += "</script>"

        text += "</body></html>\n"
        return web.Response(content_type="text/html", text=text)

    async def html_dash_legacy_direct(self, request):
        """
        Emergency/direct access to the legacy dashboard.
        """
        return await self.html_dash_legacy(request)

    async def html_plan_legacy_direct(self, request):
        """
        Emergency/direct access to the legacy plan.
        """
        return await self.html_plan_legacy(request)

    async def html_log(self, request):
        """
        Return the Predbat log as an HTML page with dynamic updates
        """
        self.default_page = "./log"

        # Decode method get arguments to determine filter type
        args = request.query
        errors = False
        warnings = False
        info = False

        if "errors" in args or (not args and self.default_log == "errors"):
            errors = True
            self.default_log = "errors"
        elif "warnings" in args or (not args and self.default_log == "warnings"):
            warnings = True
            self.default_log = "warnings"
        elif "info" in args or (not args and self.default_log == "info"):
            info = True
            self.default_log = "info"
        elif "all" in args or (not args and self.default_log == "all"):
            self.default_log = "all"
        else:  # if no log type parameter specified, open in warnings tab by default
            self.default_log = "warnings"
            warnings = True

        # Remove refresh from header since we'll update dynamically
        text = self.get_header("Predbat Log", refresh=0)
        text += """<body>"""
        text += web_helper.get_log_css()

        if errors:
            active_all = ""
            active_info = ""
            active_warnings = ""
            active_errors = "active"
            filter_type = "errors"
        elif warnings:
            active_all = ""
            active_info = ""
            active_warnings = "active"
            active_errors = ""
            filter_type = "warnings"
        elif info:
            active_all = ""
            active_info = "active"
            active_warnings = ""
            active_errors = ""
            filter_type = "info"
        else:
            active_all = "active"
            active_info = ""
            active_warnings = ""
            active_errors = ""
            filter_type = "all"

        text += '<div class="log-menu">'
        text += "<h3>Logfile</h3> "
        text += f'<a href="./log?all" class="{active_all}">All</a>'
        text += f'<a href="./log?info" class="{active_info}">Info</a>'
        text += f'<a href="./log?warnings" class="{active_warnings}">Warnings</a>'
        text += f'<a href="./log?errors" class="{active_errors}">Errors</a>'
        text += '<a href="./debug_log">Download</a>'
        text += '<label class="auto-scroll-toggle"><input type="checkbox" id="autoScroll"> Auto-scroll to new</label>'
        text += '<button class="scroll-to-bottom" onclick="scrollToBottom()">Scroll to Bottom</button>'
        text += '<button id="pauseResumeBtn" onclick="toggleUpdates()" style="margin-left: 10px; padding: 4px 8px;">Pause</button>'
        text += "</div>"

        text += '<div class="log-search-container">'
        text += '<input type="text" id="logSearchInput" class="log-search-input" placeholder="Search entire log file..." oninput="filterLogEntries()" />'
        text += '<button id="clearSearchBtn" class="clear-search-button" onclick="clearLogSearch()">Clear</button>'
        text += '<div id="searchStatus" class="search-status"></div>'
        text += "</div>"

        text += '<div id="logStatus" class="log-status">Loading log data...</div>'
        text += "<table width=100% id='logTable'>\n"
        text += "<tbody id='logTableBody'>\n"
        text += "<!-- Log entries will be loaded dynamically via JavaScript -->\n"
        text += "</tbody>\n"
        text += "</table>"

        # Add JavaScript for dynamic updates
        text += web_helper.get_logfile_js(filter_type)

        text += "</body></html>\n"
        return web.Response(content_type="text/html", text=text)

    async def html_config_post(self, request):
        """
        Save the Predbat config from an HTML page
        """
        postdata = await request.post()

        # Process only the submitted form data
        for pitem in postdata:
            new_value = postdata[pitem]
            if pitem:
                pitem = pitem.replace("__", ".")
            if new_value == "None":
                new_value = ""
            if pitem.startswith("switch"):
                if new_value == "on":
                    new_value = True
                else:
                    new_value = False
            elif pitem.startswith("input_number"):
                new_value = float(new_value)

            self.log("Web interface setting {} to {}".format(pitem, new_value))
            await self.set_state_external(pitem, new_value)

        raise web.HTTPFound("./config")

    def render_delete_button(self, nested_row_id):
        """
        Render the delete button shown against a nested list item or dictionary key
        """
        return f'<button class="delete-button" id="delete_button_{nested_row_id}" onclick="deleteNestedValue({nested_row_id})">Delete</button>'

    def render_add_row(self, function, js_args, label, row_counter):
        """
        Render the trailing table row holding an add button, which doubles as the anchor new rows are inserted before
        """
        if row_counter is None:
            return ""
        row_counter[0] += 1
        anchor_id = row_counter[0]
        args = ", ".join(["'{}'".format(html_module.escape(str(item), quote=True)) for item in js_args] + [str(anchor_id)])
        return f"<tr id='add_anchor_{anchor_id}'><td colspan='2'></td><td><button class=\"add-button\" onclick=\"{function}({args})\">{label}</button></td></tr>\n"

    def render_type(self, arg, value, parent_path="", row_counter=None):
        """
        Render a value based on its type with support for nested editing.

        Parameters:
        - arg (str): The name of the argument or key being rendered.
        - value (any): The value to render, which can be a list, dictionary, or other data type.
        - parent_path (str): The hierarchical path to the current value, used for nested structures.
          For example, "config[0]" for the first item in a list under the "config" key.
        - row_counter (int, optional): A counter to track the number of rows rendered, useful for
          indexing or applying alternating styles in tables.

        Returns:
        - str: The rendered HTML representation of the value.
        """
        text = ""
        if isinstance(value, list):
            list_path = parent_path if parent_path else arg
            text += "<table>"
            for idx, item in enumerate(value):
                nested_path = f"{list_path}[{idx}]"
                # An apps.yaml key can hold any character, including the quotes the attributes
                # below are delimited with - escape once here so a key such as "it's" cannot
                # truncate data-nested-path/data-path and hand the browser a wrong path
                nested_path_attr = html_module.escape(nested_path, quote=True)

                # Check if this list item is editable
                can_edit = self.is_editable_value(item)
                actions_cell = ""
                nested_row_id = None

                if row_counter is not None:
                    row_counter[0] += 1
                    nested_row_id = row_counter[0]

                    if can_edit:
                        if isinstance(item, bool):
                            toggle_class = "toggle-button active" if item else "toggle-button"
                            actions_cell = f'<button class="{toggle_class}" onclick="toggleNestedValue({nested_row_id})" data-value="{str(item).lower()}" data-path="{nested_path_attr}"></button>'
                        else:
                            actions_cell = f'<button class="edit-button" onclick="editNestedValue({nested_row_id})" data-path="{nested_path_attr}">Edit</button>'

                        # Store the nested value info for later processing
                        if not hasattr(self, "_nested_values"):
                            self._nested_values = {}
                        self._nested_values[nested_row_id] = {"path": nested_path, "value": item}

                    # Every list item can be removed, whether or not its value itself is editable
                    actions_cell += self.render_delete_button(nested_row_id)

                raw_value = self.resolve_value_raw(arg, item)

                if nested_row_id is not None:
                    text += f"<tr id='nested_row_{nested_row_id}' data-nested-path='{nested_path_attr}' data-nested-original='{html_module.escape(str(raw_value))}'><td>- </td><td id='nested_value_{nested_row_id}'>{self.render_type(arg, item, nested_path, row_counter)}</td><td>{actions_cell}</td></tr>\n"
                else:
                    text += "<tr><td>- {}</td></tr>\n".format(self.render_type(arg, item, nested_path, row_counter))
            text += self.render_add_row("addListItem", [list_path, arg], "Add item", row_counter)
            text += "</table>"
        elif isinstance(value, dict):
            dict_path = parent_path if parent_path else arg
            text += "<table>"
            for key in value:
                nested_path = f"{dict_path}.{key}"
                nested_path_attr = html_module.escape(nested_path, quote=True)
                nested_value = value[key]

                # Check if this nested value is editable
                can_edit = self.is_editable_value(nested_value)
                actions_cell = ""
                nested_row_id = None

                if row_counter is not None:
                    row_counter[0] += 1
                    nested_row_id = row_counter[0]

                    if can_edit:
                        if isinstance(nested_value, bool):
                            toggle_class = "toggle-button active" if nested_value else "toggle-button"
                            actions_cell = f'<button class="{toggle_class}" onclick="toggleNestedValue({nested_row_id})" data-value="{str(nested_value).lower()}" data-path="{nested_path_attr}"></button>'
                        else:
                            actions_cell = f'<button class="edit-button" onclick="editNestedValue({nested_row_id})" data-path="{nested_path_attr}">Edit</button>'

                        # Store the nested value info for later processing
                        if not hasattr(self, "_nested_values"):
                            self._nested_values = {}
                        self._nested_values[nested_row_id] = {"path": nested_path, "value": nested_value}

                    # Every setting can be removed, whether or not its value itself is editable
                    actions_cell += self.render_delete_button(nested_row_id)

                raw_value = self.resolve_value_raw(key, nested_value)
                secret_attr = self.secret_row_attr(key, nested_value, "'")

                if nested_row_id is not None:
                    text += f"<tr id='nested_row_{nested_row_id}' data-nested-path='{nested_path_attr}' data-nested-original='{html_module.escape(str(raw_value))}'{secret_attr}><td><b>{key}: </b></td><td id='nested_value_{nested_row_id}'>{self.render_type(key, nested_value, nested_path, row_counter)}</td><td>{actions_cell}</td></tr>\n"
                else:
                    text += "<tr><td><b>{}: </b></td><td colspan='2'>{}</td></tr>\n".format(key, self.render_type(key, nested_value, nested_path, row_counter))
            text += self.render_add_row("addDictKey", [dict_path], "Add setting", row_counter)
            text += "</table>"
        elif isinstance(value, str):
            details = self.apps_string_details(arg, value)
            resolved = details.get("resolved", value)
            if "state" in details:
                name = html_module.escape(resolved)
                if "hidden" not in details:
                    name = '<a href="./entity?entity_id={}">{}</a>'.format(urllib.parse.quote(details["entity_id"], safe=""), name)
                text = "{} = {}{}".format(name, html_module.escape(details["state"]), html_module.escape(details["unit"]))
            elif "missing" in details:
                text = '<span style="background-color:#FFAAAA"> {}{} </span>'.format(html_module.escape(resolved), " = ?" if "entity_id" in details else "")
            else:
                text = html_module.escape(resolved)
        else:
            text = html_module.escape(str(value))
        return text

    async def html_file(self, filename, data):
        if data is None:
            return web.Response(content_type="text/html", text="{} not found".format(filename), status=404)
        else:
            return web.Response(content_type="application/octet-stream", body=data.encode("utf-8"), headers={"Content-Disposition": "attachment; filename={}".format(filename)})  # Convert text to binary if needed

    async def html_debug_yaml(self, request):
        """
        Return the Predbat debug yaml data
        """
        yaml_debug = self.base.create_debug_yaml(write_file=False)
        return await self.html_file("predbat_debug.yaml.txt", yaml_debug)

    def _storage(self):
        """Return the Storage component, or None when it is unavailable."""
        components = getattr(self.base, "components", None)
        return components.get_component("storage") if components else None

    async def html_debug_history_list(self, request):
        """
        Return the rolling debug-history snapshot index as JSON, newest-first with
        steps_back annotated - consumed by the plan table's History/Yesterday view.
        """
        snapshots = await debug_history.list_snapshots(self._storage())
        return web.json_response(debug_history.annotate_steps_back(snapshots))

    async def html_debug_history_download(self, request):
        """
        Download one retained debug-history snapshot by id (?id=<snapshot_id>, or
        ?id=latest / omitted for the newest one), for #4417.
        """
        storage = self._storage()
        requested_id = request.query.get("id") or "latest"
        # Resolve "latest" and load its data in one call - resolving it via load_snapshot()
        # and then separately re-listing to find the id for the filename risks a capture
        # landing in between, serving one snapshot's bytes under a different one's filename.
        resolved_id, data = await debug_history.resolve_and_load_snapshot(storage, requested_id)
        if data is None:
            # requested_id is reflected back unescaped into an HTML response - a raw query
            # param, so must be escaped rather than trusted.
            return web.Response(content_type="text/html", text="Snapshot {} not found".format(html_module.escape(requested_id)), status=404)

        filename = debug_history.snapshot_filename(resolved_id)
        return await self.html_file(filename, data)

    async def html_debug_history_download_recent(self, request):
        """
        Download the most recent DEBUG_HISTORY_DOWNLOAD_MAX retained debug-history snapshots as a
        single gzip tarball, so a bug report can be gathered with one link instead of chasing a
        user through the per-snapshot picker for the right moment, for #4417.

        Capped rather than "all": debug_history_count reaches 500 since #5070, and the archive is
        built by loading every snapshot into memory at once, so an unbounded bundle of whole debug
        dumps is neither downloadable nor attachable to an issue. Older snapshots are still
        available individually from the plan's History view, or straight off disk in debug/.
        """
        storage = self._storage()
        named_snapshots = await debug_history.load_all_snapshots(storage, DEBUG_HISTORY_DOWNLOAD_MAX)
        if not named_snapshots:
            return web.Response(content_type="text/html", text="No debug-history snapshots found", status=404)

        archive_bytes = debug_history.build_archive(named_snapshots)
        # The trailing .dmp is load-bearing, not decoration. Browsers that unarchive downloads
        # whose extension they recognise - on by default in more than one - turn a .tgz into a
        # bare .tar on the way down, and that is fatal here twice over: .tar is not a file type
        # GitHub accepts as an attachment, and a real 15-snapshot history is ~32MB expanded
        # against a 25MB attachment limit, where the archive itself is under 5MB. Compression is
        # doing essential work, so the download has to reach the user still compressed.
        #
        # There is no server-side way to decline the unarchiving - it keys on the extension, not
        # on the content type or Content-Disposition, both of which are set correctly below and
        # were not enough on their own. So the file is named with an extension those browsers
        # leave alone and GitHub still accepts. The body is an ordinary gzip tarball and
        # "tar xzf" reads it whatever it is called, so nothing needs renaming to open it.
        return web.Response(
            content_type="application/octet-stream",
            body=archive_bytes,
            headers={
                "Content-Disposition": 'attachment; filename="predbat_debug_history.tgz.dmp"',
                "X-Content-Type-Options": "nosniff",
            },
        )

    async def html_file_load(self, filename, also_file=None, as_file=None):
        """
        Load a file and serve it up
        """
        data = None
        if filename and os.path.exists(filename):
            with open(filename, "r") as f:
                data = f.read()
        if also_file and os.path.exists(also_file):
            with open(also_file, "r") as f:
                data2 = f.read()
                if data2 and data:
                    data = data + "\n" + data2
                elif data2:
                    data = data2
        return await self.html_file(as_file or filename, data)

    async def html_debug_log(self, request):
        # The previous log is whichever name is present - two-digit, or the single-digit one an
        # older Predbat wrote (#5076). Hard-coding predbat.1.log here served nothing once
        # rotation moved to the padded form.
        return await self.html_file_load(predbat_log_file_prev(), also_file="predbat.log", as_file="predbat.log")

    async def html_debug_apps(self, request):
        """
        Return the apps.yaml file as written, with credential values redacted by default.

        Masks unless ?masked=0 is passed, matching /debug_apps_live: this link sits next to that
        one and is the file a user grabs to attach to a bug report, so a bare request - or any
        of the plain './debug_apps' links elsewhere in the UI - must not hand over credentials.
        Redaction is applied to the file text rather than the parsed args, so the download still
        reads like the user's own apps.yaml, comments and '!secret' references included.
        """
        masked = request.query.get("masked", "1") != "0"
        if not masked:
            return await self.html_file_load("apps.yaml", as_file="apps.yaml.txt")

        data = None
        if os.path.exists("apps.yaml"):
            with open("apps.yaml", "r") as f:
                data = f.read()
        if data:
            try:
                data = mask_secret_yaml_text(data)
            except Exception:
                # Fail closed - serving the raw file because the parse failed is the leak this
                # route exists to avoid. The unmasked download is still one click away.
                self.log("Warn: Unable to redact apps.yaml for download: invalid YAML")
                data = (
                    "# Predbat could not parse apps.yaml to redact it, so it has not been served.\n"
                    "# Fix the YAML error, or use the unmasked download if you intend to share credentials.\n"
                    "# Parser details were omitted because they may contain credentials.\n"
                )
        return await self.html_file("apps_masked.yaml.txt", data)

    async def html_debug_apps_live(self, request):
        """
        Return an apps.yaml reconstructed from the live in-memory settings (self.args).

        Defaults to masking credential-like keys (see mask_secret_args) so a direct or
        copied request never leaks secrets without an explicit opt-in; pass ?masked=0
        to download the full unmasked file.
        """
        masked = request.query.get("masked", "1") != "0"
        args_copy = mask_secret_args(self.args) if masked else copy.deepcopy(self.args)
        yaml = YAML()
        buf = StringIO()
        yaml.dump({ROOT_YAML_KEY: args_copy}, buf)
        filename = "apps_live_masked.yaml.txt" if masked else "apps_live.yaml.txt"
        return await self.html_file(filename, buf.getvalue())

    async def html_debug_plan(self, request):
        html_plan = self.get_state_wrapper(entity_id=self.prefix + ".plan_html", attribute="html", default="<p>No plan available</p>")
        if not html_plan:
            html_plan = None
        return await self.html_file("predbat_plan.html", html_plan)

    def _register_modern_ui_routes(self, app):
        """Mount modern pages and their assets alongside the classic interface."""
        app.router.add_get("/api/theme", self.theme_page.get)
        app.router.add_post("/api/theme", self.theme_page.post)
        app.router.add_get("/api/predheat", self.predheat_page.get)
        app.router.add_post("/api/predheat", self.predheat_page.post)
        app.router.add_get("/api/predheat/summary", self.predheat_page.summary)
        app.router.add_get("/api/predheat/suggestions", self.predheat_page.suggest)
        app.router.add_get("/api/house", self.house_page.get)
        app.router.add_delete("/api/house", self.house_page.reset)
        app.router.add_put("/api/house/positions", self.house_page.put_positions)
        app.router.add_get("/api/house/image/{variant}", self.house_page.get_image)
        app.router.add_put("/api/house/image/{variant}", self.house_page.put_image)
        app.router.add_delete("/api/house/image/{variant}", self.house_page.delete_image)
        app.router.add_get("/ui", self.html_modern_ui_redirect)
        app.router.add_get("/ui/", self.html_modern_ui)
        for page in ("dash", "plan", "overview", "charts", "solar", "entity", "compare", "annual", "chat", "config", "apps", "apps_editor", "components", "log", "browse", "discovery", "cards", "internals", "docs", "theme", "kraken_key", "predheat"):
            app.router.add_get("/ui/" + page, self.html_modern_ui)
        # Plugin pages: a flat /ui/plugin?id=<page_id> keeps relative asset and API URLs one level under /ui/
        app.router.add_get("/ui/plugin", self.html_modern_ui)
        app.router.add_get("/api/plugin_page", self.html_api_plugin_page)
        app.router.add_get("/ui/{filename:predbat_ui[^/]*}", self.html_modern_ui_asset)

    async def html_modern_ui_redirect(self, request):
        """Keep relative assets and API calls anchored to the UI directory."""
        return web.HTTPFound("./ui/", headers={"Cache-Control": "no-store"})

    async def html_modern_ui(self, request):
        """Serve the built React entry point for a modern UI page."""
        return await self.html_modern_ui_asset(request, "predbat_ui.html")

    def modern_ui_file(self, filename):
        """Return the path of one of the modern interface's files, or None if it isn't there or is a link, which is never served."""
        asset_path = os.path.join(os.path.dirname(os.path.realpath(__file__)), filename)
        return None if os.path.islink(asset_path) or not os.path.isfile(asset_path) else asset_path

    async def html_modern_ui_asset(self, request, filename=None):
        """Serve only flat, prefixed UI assets from the installation directory."""
        filename = filename if filename is not None else request.match_info.get("filename", "")
        if not UI_ASSET_FILENAME_PATTERN.fullmatch(filename):
            raise web.HTTPNotFound()
        asset_path = self.modern_ui_file(filename)
        if asset_path is None:
            if filename == "predbat_ui.html":
                return web.Response(status=503, text="Modern web interface files are unavailable")
            raise web.HTTPNotFound()
        # Name the type rather than leave it to aiohttp, which guesses from its own MimeTypes() table of Python's
        # built-in types only (it reads no system mime.types file). That table depends on the interpreter: .woff2
        # is in it from Python 3.14 and .webp (strict) from 3.13, so on older versions those went out as
        # application/octet-stream (#6572)
        headers = {"Cache-Control": "no-cache", "Content-Type": UI_ASSET_CONTENT_TYPES[os.path.splitext(filename)[1]]}
        response = UIFileResponse(asset_path, headers=headers)
        if filename.endswith((".html", ".js", ".css", ".svg")):
            response.headers["Vary"] = "Accept-Encoding"
            response.enable_compression()
        return response

    async def html_dash_content(self, request):
        """
        Return just the dashboard body content for AJAX refresh (preserves scroll position)
        """
        text = self.get_status_html(THIS_VERSION_DISPLAY)
        return web.Response(content_type="text/html", text=text)

    async def html_dash(self, request):
        """
        Serve the classic dashboard interface.
        """
        return await self.html_dash_legacy(request)

    async def html_dash_legacy(self, request):
        """
        Render apps.yaml as an HTML page
        """

        self.default_page = "./dash"
        text = self.get_header("Predbat Dashboard", refresh=0)
        text += web_helper.get_dashboard_css()
        text += web_helper.get_dashboard_collapsible_js()
        text += """
<script>
(function() {
    var DASH_REFRESH_INTERVAL = 60000; // 60 seconds
    var dashRefreshTimer = null;

    function refreshDashContent() {
        fetch('./dash_content')
            .then(function(response) { return response.text(); })
            .then(function(html) {
                var scrollX = window.scrollX;
                var scrollY = window.scrollY;
                var container = document.getElementById('dash-content-container');
                if (container) {
                    container.innerHTML = html;
                }
                window.scrollTo(scrollX, scrollY);
                scheduleRefresh();
            })
            .catch(function() {
                scheduleRefresh();
            });
    }

    function scheduleRefresh() {
        if (dashRefreshTimer) { clearTimeout(dashRefreshTimer); }
        dashRefreshTimer = setTimeout(refreshDashContent, DASH_REFRESH_INTERVAL);
    }

    document.addEventListener('DOMContentLoaded', function() {
        scheduleRefresh();
    });
})();
</script>
"""
        text += "<body>\n"
        text += '<div id="dash-content-container">\n'
        text += self.get_status_html(THIS_VERSION_DISPLAY)
        text += "</div>\n"
        text += "</body></html>\n"
        return web.Response(content_type="text/html", text=text)

    async def html_dash_post(self, request):
        """
        Handle POST request for dashboard status updates
        """
        try:
            # Parse form data
            data = await request.post()

            # Handle the different types of controls
            for key, value in data.items():
                if key == "mode":
                    # Update mode - it's a select type
                    entity_id = f"select.{self.prefix}_{key}"
                    await self.set_state_external(entity_id, value)
                elif key in ["set_read_only", "active"]:
                    # Update switches - convert to boolean
                    entity_id = f"switch.{self.prefix}_{key}"
                    bool_value = value == "on"
                    await self.set_state_external(entity_id, bool_value)

            # Log the update
            self.log(f"Dashboard status updated: {dict(data)}")

        except Exception as e:
            self.log(f"ERROR: Failed to update dashboard status: {str(e)}")

        # Redirect back to dashboard
        raise web.HTTPFound("./dash")

    def get_inverter_soc_history(self):
        """
        Today's actual SoC of each inverter as a percentage of its own capacity, for the Battery chart,
        as a list of (inverter id, {stamp: %}).

        Each battery is on its own scale, so one can reach 100% while the fleet total is still short of full.
        Empty for a single-inverter install, whose one line is already the chart's Actual.
        Read from each inverter's own soc_percent sensor, or its soc_kw sensor converted to kWh and scaled
        the way Inverter.update_status() scales it, and sampled on the same grid as the chart's Actual line.
        There is no predicted SoC per inverter: the plan treats the batteries as one.
        """
        inverters = self.base.inverters
        if len(inverters) <= 1:
            return []
        use_percent = "soc_percent" in self.base.args
        now_str = self.now_utc.strftime(TIME_FORMAT)
        results = []
        for inverter in inverters:
            sensor = self.base.get_arg("soc_percent" if use_percent else "soc_kw", indirect=False, index=inverter.id)
            if not is_entity_id(sensor):
                continue
            if use_percent:
                scale = 1.0
            else:
                if not inverter.soc_max:
                    continue
                scale = (inverter.battery_scaling or 1.0) * 100.0 / inverter.soc_max
            history = self.get_history_wrapper(sensor, 1, required=False, tracked=False)
            data = {}
            if history:
                # Keyed by minutes ago, like soc_kwh_history; required_unit converts a Wh sensor the way update_status() does
                soc_history, _ = minute_data(
                    history[0],
                    1,
                    self.now_utc,
                    "state",
                    "last_updated",
                    backwards=True,
                    clean_increment=False,
                    smoothing=False,
                    divide_by=1.0,
                    scale=1.0,
                    required_unit=None if use_percent else "kWh",
                )
                for minute in range(0, self.minutes_now, self.plan_interval_minutes):
                    minutes_ago = self.minutes_now - minute
                    if minutes_ago in soc_history:
                        stamp = (self.midnight_utc + timedelta(minutes=minute)).strftime(TIME_FORMAT)
                        data[stamp] = dp2(soc_history[minutes_ago] * scale)
            if inverter.soc_percent is not None:
                data[now_str] = inverter.soc_percent
            results.append((inverter.id, data))
        return results

    def get_battery_chart_data(self, soc_kw_best=None):
        """
        Return the HTML for a chart
        """
        now_str = self.now_utc.strftime(TIME_FORMAT)
        actual = {}
        if self.base.soc_kwh_history:
            history = self.base.soc_kwh_history
            for minute in range(0, self.minutes_now, self.plan_interval_minutes):
                minute_timestamp = self.midnight_utc + timedelta(minutes=minute)
                actual[minute_timestamp.strftime(TIME_FORMAT)] = history.get(self.minutes_now - minute, 0)
        actual[now_str] = self.base.soc_kw

        if soc_kw_best is None:
            soc_kw_best = self.get_entity_results(self.prefix + ".soc_kw_best")

        # Earlier plans' one- and eight-hour forecasts are shifted onto the
        # instant they predicted, allowing a direct comparison with Actual.
        soc_best_history = self.get_history_with_now_attrs(self.prefix + ".soc_kw_best", 7)
        predicted_h1 = prune_today(history_attribute(soc_best_history, attributes=True, state_key="soc_h1"), self.now_utc, self.midnight_utc, prune=True, offset_minutes=60)
        predicted_h8 = prune_today(history_attribute(soc_best_history, attributes=True, state_key="soc_h8"), self.now_utc, self.midnight_utc, prune=True, offset_minutes=60 * 8)

        return {
            "chart": "battery",
            "ready": bool(soc_kw_best),
            "generated_at": now_str,
            "soc_max": self.base.soc_max,
            # Each battery's own SoC in %, only with more than one inverter; one without a usable sensor is left out
            "inverters": [{"id": inv_id, "data": inv_soc} for inv_id, inv_soc in self.get_inverter_soc_history() if inv_soc],
            "series": {
                "actual": actual,
                "optimized": soc_kw_best,
                "base": self.get_entity_results(self.prefix + ".soc_kw"),
                "base10": self.get_entity_results(self.prefix + ".soc_kw_base10"),
                "optimized10": self.get_entity_results(self.prefix + ".soc_kw_best10"),
                "predicted_h1": predicted_h1,
                "predicted_h8": predicted_h8,
                "charge_limit_base": self.get_entity_results(self.prefix + ".charge_limit_kw"),
                "charge_limit_optimized": self.get_entity_results(self.prefix + ".best_charge_limit_kw"),
                "export_limit_optimized": self.get_entity_results(self.prefix + ".best_export_limit_kw"),
                "record": self.get_entity_results(self.prefix + ".record"),
            },
        }

    def get_power_chart_data(self):
        """Return today's actual power and Predbat's optimised power forecast for the modern chart."""
        now_str = self.now_utc.strftime(TIME_FORMAT)
        predicted_grid = self.get_entity_results(self.prefix + ".grid_power_best")
        series = {
            "battery": self.get_entity_results(self.prefix + ".battery_power_best"),
            "solar": self.get_entity_results(self.prefix + ".pv_power_best"),
            # The same forecast less the solar the plan expects to lose to the inverter or export limit
            "solar_after_clipping": self.get_entity_results(self.prefix + ".pv_power_after_clipping_best"),
            # Prediction stores import as positive, while Predbat's live power
            # convention uses negative import and positive export. Normalise the
            # chart API so forecast and live power use the same direction.
            "grid": {timestamp: -value for timestamp, value in predicted_grid.items()},
            "load": self.get_entity_results(self.prefix + ".load_power_best"),
            # iBoost is published as cumulative energy. The frontend converts
            # each interval's change to kW before drawing it on the power axis.
            "iboost_energy": self.get_entity_results(self.prefix + ".iboost_best"),
        }
        ready = any(series[key] for key in ("battery", "solar", "grid", "load"))
        # grid_power is already negative for import, so unlike the classic chart it is not negated. The page asks every
        # few seconds until there is a forecast, so the history is only read once there is one.
        entities = {"battery": "battery_power", "solar": "pv_power", "grid": "grid_power", "load": "load_power"}
        actual = {name: self.get_power_today("{}.{}".format(self.prefix, entity)) for name, entity in entities.items()} if ready else {}

        return {
            "chart": "power",
            "ready": ready,
            "generated_at": now_str,
            "series": series,
            "actual": actual,
        }

    def get_cost_chart_data(self):
        """Return actual and forecast cumulative costs for the modern chart."""
        now_str = self.now_utc.strftime(TIME_FORMAT)
        optimized = self.get_entity_results(self.prefix + ".best_metric")

        return {
            "chart": "cost",
            "ready": bool(optimized),
            "generated_at": now_str,
            "currency_symbol": self.currency_symbols[0],
            "currency_unit": self.currency_symbols[1],
            "currency_code": self.currency_code,
            "series": {
                "actual": self.get_entity_results(self.prefix + ".cost_today"),
                "actual_import": self.get_entity_results(self.prefix + ".cost_today_import"),
                "actual_export": self.get_entity_results(self.prefix + ".cost_today_export"),
                "base": self.get_entity_results(self.prefix + ".metric"),
                "optimized": optimized,
                "base10": self.get_entity_results(self.prefix + ".base10_metric"),
                "optimized10": self.get_entity_results(self.prefix + ".best10_metric"),
            },
        }

    def get_rates_chart_data(self):
        """Return forecast tariffs and measured average rates for the modern chart."""
        now_str = self.now_utc.strftime(TIME_FORMAT)
        hourly_history = history_attribute(self.get_history_wrapper(self.prefix + ".ppkwh_hour", 2, required=False))
        today_history = history_attribute(self.get_history_wrapper(self.prefix + ".ppkwh_today", 2, required=False))

        def rates_with_current_value(entity_id):
            results = self.get_entity_results(entity_id)
            current = _optional_float(self.get_state_wrapper(entity_id=entity_id, default=None))
            if current is None:
                return dict(results)
            # The live rate goes in at now, replacing a published point at the same instant, and the series is put
            # back in time order: a point added at the end makes the chart draw a line from the last future slot back
            # to now, which an area series then fills against. Times are compared as times, not text: on a clock
            # change day the published times keep midnight's UTC offset while now has the new one
            merged = {stamp: value for stamp, value in results.items() if strptime_aware(stamp, TIME_FORMAT) != self.now_utc}
            merged[now_str] = current
            return dict(sorted(merged.items(), key=lambda item: strptime_aware(item[0], TIME_FORMAT)))

        series = {
            # `results` contains only tariff changes for flat tariffs. Adding
            # the live state makes the active rate visible at Now as well.
            "import": rates_with_current_value(self.prefix + ".rates"),
            "export": rates_with_current_value(self.prefix + ".rates_export"),
            "gas": self.get_entity_results(self.prefix + ".rates_gas"),
            # time -> [low, high] where the rate source gave a range with its prices (empty when none did)
            "import_range": self.get_entity_results(self.prefix + ".rates", "results_range"),
            "export_range": self.get_entity_results(self.prefix + ".rates_export", "results_range"),
            "actual_hourly": prune_today(hourly_history, self.now_utc, self.midnight_utc, prune=False, prune_future=False),
            "actual_today": prune_today(today_history, self.now_utc, self.midnight_utc, prune=False, prune_future=False),
        }

        return {
            "chart": "rates",
            "ready": bool(series["import"] or series["export"]),
            "generated_at": now_str,
            "currency_symbol": self.currency_symbols[0],
            "currency_unit": self.currency_symbols[1],
            "series": series,
        }

    def get_inday_chart_data(self):
        """Return today's actual, original and adjusted cumulative load forecasts."""
        now_str = self.now_utc.strftime(TIME_FORMAT)
        adjustment_history = history_attribute(self.get_history_wrapper(self.prefix + ".load_inday_adjustment", 2, required=False))
        series = {
            "actual": self.get_entity_results(self.prefix + ".load_energy_actual"),
            "predicted": self.get_entity_results(self.prefix + ".load_energy_predicted"),
            "adjusted": self.get_entity_results(self.prefix + ".load_energy_adjusted"),
            "adjustment_factor": prune_today(adjustment_history, self.now_utc, self.midnight_utc, prune=True),
        }

        return {
            "chart": "inday",
            "ready": bool(series["actual"] or series["predicted"] or series["adjusted"]),
            "generated_at": now_str,
            "series": series,
        }

    def get_solar_chart_data(self):
        """Return seven days of measured solar power and the current two-day forecast."""
        now_str = self.now_utc.strftime(TIME_FORMAT)
        actual_history = history_attribute(self.get_history_wrapper(self.prefix + ".pv_power", 7, required=False))
        forecast_history = self.get_history_wrapper("sensor." + self.prefix + "_pv_forecast_h0_uncalibrated", 7, required=False)
        forecast_history_calibrated = self.get_history_wrapper("sensor." + self.prefix + "_pv_forecast_h0", 7, required=False)
        energy_actual_history = history_attribute(self.get_history_wrapper(self.prefix + ".pv_energy_h0", 7, required=False))
        today_history = self.get_history_wrapper("sensor." + self.prefix + "_pv_today", 7, required=False)
        energy_total = history_attribute(today_history, attributes=True, state_key="totalCL")
        energy_remaining = history_attribute(today_history, attributes=True, state_key="remainingCL")
        energy_forecast = {timestamp: max(total - energy_remaining.get(timestamp, 0), 0) for timestamp, total in energy_total.items()}

        forecast = {}
        forecast_low = {}
        forecast_high = {}
        forecast_calibrated = {}
        for day_name in ("today", "tomorrow"):
            entity = "sensor.{}_pv_{}".format(self.prefix, day_name)
            forecast.update(self.get_entity_detailedForecast(entity, "pv_estimate"))
            forecast_low.update(self.get_entity_detailedForecast(entity, "pv_estimate10"))
            forecast_high.update(self.get_entity_detailedForecast(entity, "pv_estimate90"))
            forecast_calibrated.update(self.get_entity_detailedForecast(entity, "pv_estimateCL"))

        series = {
            "actual": prune_today(actual_history, self.now_utc, self.midnight_utc, prune=False),
            "forecast_history": prune_today(history_attribute(forecast_history), self.now_utc, self.midnight_utc, prune=False, intermediate=True),
            "forecast_history_calibrated": prune_today(history_attribute(forecast_history_calibrated, attributes=True, state_key="nowCL"), self.now_utc, self.midnight_utc, prune=False, intermediate=True),
            "forecast": prune_today(forecast, self.now_utc, self.midnight_utc, prune=False, intermediate=True),
            "forecast_low": prune_today(forecast_low, self.now_utc, self.midnight_utc, prune=False, intermediate=True),
            "forecast_high": prune_today(forecast_high, self.now_utc, self.midnight_utc, prune=False, intermediate=True),
            "forecast_calibrated": prune_today(forecast_calibrated, self.now_utc, self.midnight_utc, prune=False, intermediate=True),
            "energy_actual": prune_today(energy_actual_history, self.now_utc, self.midnight_utc, prune=False),
            "energy_forecast": prune_today(energy_forecast, self.now_utc, self.midnight_utc, prune=False),
        }

        return {
            "chart": "solar",
            "ready": bool(series["actual"] or series["forecast_calibrated"] or series["forecast"]),
            "generated_at": now_str,
            "series": series,
        }

    def get_savings_chart_data(self):
        """Return daily and cumulative savings history for the modern chart."""
        now_str = self.now_utc.strftime(TIME_FORMAT)
        daily_predbat = history_attribute(self.get_history_wrapper(self.prefix + ".savings_yesterday_predbat", 28, required=False), daily=True, offset_days=-1, pounds=True, first=False)
        daily_pv_battery = history_attribute(self.get_history_wrapper(self.prefix + ".savings_yesterday_pvbat", 28, required=False), daily=True, offset_days=-1, pounds=True, first=False)
        total_predbat = history_attribute(self.get_history_with_now_attrs(self.prefix + ".savings_total_predbat", 28), daily=True, pounds=True, first=False)
        total_pv_battery = history_attribute(self.get_history_with_now_attrs(self.prefix + ".savings_total_pvbat", 28), daily=True, pounds=True, first=False)

        def running_total_when_unavailable(daily, total):
            """Use daily savings until Predbat has published a cumulative total."""
            if total and any(value != 0 for value in total.values()):
                return total

            running_total = 0
            return {day: dp2(running_total := running_total + value) for day, value in daily.items()}

        def latest_total(total):
            latest_day = next(reversed(total), None)
            return total.get(latest_day, 0)

        total_predbat = running_total_when_unavailable(daily_predbat, total_predbat)
        total_pv_battery = running_total_when_unavailable(daily_pv_battery, total_pv_battery)
        series = {
            "daily_predbat": daily_predbat,
            "daily_pv_battery": daily_pv_battery,
            "daily_cost": history_attribute(self.get_history_wrapper(self.prefix + ".cost_yesterday", 28, required=False), daily=True, offset_days=-1, pounds=True, first=False),
            "total_predbat": total_predbat,
            "total_pv_battery": total_pv_battery,
        }

        return {
            "chart": "savings",
            "ready": any(series.values()),
            "generated_at": now_str,
            "currency_symbol": self.currency_symbols[0],
            "currency_code": self.currency_code,
            "totals": {
                "predbat": latest_total(total_predbat),
                "pv_battery": latest_total(total_pv_battery),
            },
            "series": series,
        }

    def get_battery_degradation_chart_data(self):
        """Return recent calculated battery capacity and degradation history."""
        inverters = []
        for inverter_id in range(int(self.base.get_arg("num_inverters", 1))):
            suffix = "" if inverter_id == 0 else "_{}".format(inverter_id)
            sensor_id = "sensor." + self.prefix + "_soc_max_calculated" + suffix
            history = self.get_history_wrapper(sensor_id, 28, required=False)
            calculated = history_attribute(history, daily=True, first=False)
            nominal = history_attribute(history, attributes=True, state_key="nominal_capacity", daily=True, first=False)
            degradation = history_attribute(history, attributes=True, state_key="degradation_percent", daily=True, first=False)
            current = self.base.dashboard_values.get(sensor_id, {})
            today = self.now_utc.strftime("%Y-%m-%d")

            for target, value in (
                (calculated, current.get("state")),
                (nominal, current.get("attributes", {}).get("nominal_capacity")),
                (degradation, current.get("attributes", {}).get("degradation_percent")),
            ):
                try:
                    target[today] = float(value)
                except (ValueError, TypeError):
                    pass

            inverters.append(
                {
                    "id": inverter_id,
                    "nominal": nominal,
                    "calculated": calculated,
                    "degradation": degradation,
                }
            )

        return {
            "chart": "degradation",
            "ready": any(item["calculated"] or item["nominal"] or item["degradation"] for item in inverters),
            "generated_at": self.now_utc.strftime(TIME_FORMAT),
            "automatic_scaling": bool(self.base.battery_scaling_auto),
            "inverters": inverters,
        }

    def get_marginal_cost_range(self, grid_import, grid_export):
        """
        The (lowest, highest) rate the marginal cost heatmaps are coloured across, green to red.

        It spans the import rates and every marginal cost as well as the grid rates given, so both
        heatmaps share one scale and a colour means the same in each.
        """
        grid_rates = list(grid_import.values()) + list(grid_export.values())
        range_min = min(getattr(self.base, "rate_min", 0), getattr(self.base, "marginal_costs_min", 0), min(grid_rates) if grid_rates else 0)
        range_max = max(getattr(self.base, "rate_max", 100), getattr(self.base, "marginal_costs_max", 100), max(grid_rates) if grid_rates else 0)
        return range_min, range_max

    def get_marginal_costs_chart_data(self):
        """Return historical and forecast marginal energy costs."""
        sensor_id = "sensor." + self.prefix + "_marginal_energy_costs"
        sensor_attrs = self.base.dashboard_values.get(sensor_id, {}).get("attributes", {})
        matrix = sensor_attrs.get("matrix", {})
        history = self.get_history_with_now_attrs(sensor_id, 7)
        time_labels = list(next(iter(matrix.values()), {}).keys())
        grid_import = sensor_attrs.get("grid_import", {})
        grid_export = sensor_attrs.get("grid_export", {})
        range_min, range_max = self.get_marginal_cost_range(grid_import, grid_export)

        def combined_series(history_key, forecast):
            series = prune_today(history_attribute(history, attributes=True, state_key=history_key), self.now_utc, self.midnight_utc, prune=False, prune_past_days=7, prune_future=True)
            for offset, time_label in zip(self.marginal_time_offsets, time_labels):
                series[(self.now_utc + timedelta(minutes=offset)).isoformat()] = forecast.get(time_label, 0)
            return series

        levels = []
        labels = {"low": "Low", "med": "Medium", "high": "High", "ev": "EV"}
        for state_name, kwh in zip(MARGINAL_EXTRA_KWH_LEVEL_NAMES, MARGINAL_EXTRA_KWH_LEVELS):
            forecast = matrix.get(kwh, matrix.get(str(kwh), {}))
            levels.append(
                {
                    "id": state_name,
                    "label": labels[state_name],
                    "kwh": kwh,
                    "current_cost": sensor_attrs.get("rate_now_{}_consumption".format(state_name)),
                    "cheap": self.base.dashboard_values.get("binary_sensor.{}_marginal_rate_now_{}_is_cheap".format(self.prefix, state_name), {}).get("state") == "on",
                    "moderate": self.base.dashboard_values.get("binary_sensor.{}_marginal_rate_now_{}_is_moderate".format(self.prefix, state_name), {}).get("state") == "on",
                    "series": combined_series("rate_now_{}_consumption".format(state_name), forecast),
                    # The heatmap's row: the forecast windows alone, one per entry in windows.times
                    "forecast": [forecast.get(time_label) for time_label in time_labels],
                }
            )

        return {
            "chart": "marginal",
            "ready": bool(matrix),
            "generated_at": self.now_utc.strftime(TIME_FORMAT),
            "currency_unit": self.currency_symbols[1],
            "levels": levels,
            "windows": {
                "times": time_labels,
                "grid_import": [grid_import.get(time_label) for time_label in time_labels],
                "grid_export": [grid_export.get(time_label) for time_label in time_labels],
                "range_min": range_min,
                "range_max": range_max,
            },
            "grid_import": combined_series("grid_import_now", grid_import),
            "grid_export": combined_series("grid_export_now", grid_export),
        }

    def get_carbon_chart_data(self):
        """Return actual and forecast household carbon emissions."""
        intensity_start = self.midnight_utc + timedelta(minutes=self.minutes_now)
        series = {
            "actual": self.get_entity_results(self.prefix + ".carbon_today"),
            "base": self.get_entity_results(self.prefix + ".carbon"),
            "optimized": self.get_entity_results(self.prefix + ".carbon_best"),
            "intensity": {(intensity_start + timedelta(minutes=minute)).strftime(TIME_FORMAT): value for minute, value in self.base.carbon_intensity.items() if minute >= 0},
        }

        return {
            "chart": "carbon",
            "ready": bool(series["actual"] or series["base"] or series["optimized"]),
            "generated_at": self.now_utc.strftime(TIME_FORMAT),
            "series": series,
        }

    def get_load_ml_chart_data(self):
        """Return learned load energy and power history with the current forecast."""
        stats_history = self.get_history_with_now_attrs("sensor." + self.prefix + "_load_ml_stats", 7)
        forecast_energy = self.get_entity_results("sensor." + self.prefix + "_load_ml_forecast")
        forecast_power = {}
        previous_timestamp = None
        previous_energy = 0
        for timestamp in sorted(forecast_energy):
            energy = forecast_energy[timestamp]
            if previous_timestamp:
                hours = (strptime_aware(timestamp, TIME_FORMAT) - strptime_aware(previous_timestamp, TIME_FORMAT)).total_seconds() / 3600
                if hours > 0:
                    forecast_power[timestamp] = dp4(max(energy - previous_energy, 0) / hours)
            previous_timestamp = timestamp
            previous_energy = energy

        load_power = prune_today(history_attribute(self.get_history_wrapper(self.prefix + ".load_power", 7, required=False)), self.now_utc, self.midnight_utc, prune=True, prune_past_days=7)
        car_power = prune_today(history_attribute(self.get_history_wrapper(self.prefix + ".car_charging_power", 7, required=False)), self.now_utc, self.midnight_utc, prune=True, prune_past_days=7)
        series = {
            "energy_actual": prune_today(history_attribute(stats_history, attributes=True, state_key="load_today"), self.now_utc, self.midnight_utc, prune=False),
            "energy_predicted_h1": prune_today(history_attribute(stats_history, attributes=True, state_key="load_today_h1"), self.now_utc, self.midnight_utc, prune=False, offset_minutes=60),
            "energy_predicted_h8": prune_today(history_attribute(stats_history, attributes=True, state_key="load_today_h8"), self.now_utc, self.midnight_utc, prune=False, offset_minutes=480),
            "energy_forecast": forecast_energy,
            "power_actual": load_power,
            "power_actual_less_car": subtract_series(load_power, car_power),
            "car_power": car_power,
            "power_forecast": forecast_power,
            "power_history": prune_today(history_attribute(stats_history, attributes=True, state_key="power_today"), self.now_utc, self.midnight_utc, prune=False),
            "power_history_h1": prune_today(history_attribute(stats_history, attributes=True, state_key="power_today_h1"), self.now_utc, self.midnight_utc, prune=False, offset_minutes=60),
            "power_history_h8": prune_today(history_attribute(stats_history, attributes=True, state_key="power_today_h8"), self.now_utc, self.midnight_utc, prune=False, offset_minutes=480),
            "pv_actual": prune_today(history_attribute(self.get_history_wrapper(self.prefix + ".pv_power", 7, required=False)), self.now_utc, self.midnight_utc, prune=True, prune_past_days=7),
            "pv_forecast": self.get_entity_results(self.prefix + ".pv_power_best"),
            "temperature": prune_today(self.get_entity_results("sensor." + self.prefix + "_temperature"), self.now_utc, self.midnight_utc, prune_future=True, prune_future_days=2, prune=True, prune_past_days=7),
        }

        return {
            "chart": "loadml",
            "ready": bool(series["energy_actual"] or series["energy_forecast"] or series["power_actual"]),
            "generated_at": self.now_utc.strftime(TIME_FORMAT),
            "car_configured": bool(self.base.car_charging_power_configured),
            "series": series,
        }

    def get_predheat_chart_data(self, chart="predheat"):
        """
        Return one of the PredHeat charts for the modern interface, with the same series as get_predheat_chart():
        predheat (temperatures and energy), predheat_cost or predheat_calibration.

        "unit" is the unit of the chart's main axis: PredHeat's display unit, which its entities are already
        in, or the minor currency unit. An "energy_" series is always in kWh.
        """
        predheat = getattr(self.base, "predheat", None)
        enabled = bool(predheat and self.base.get_arg("predheat_enable", False))
        unit = self.currency_symbols[1] if chart == "predheat_cost" else getattr(predheat, "display_unit", None)
        series = {}
        if enabled:

            def forecast(name):
                """What PredHeat predicts from now on. A None point is a gap: heat_to_temp while the heating is off."""
                results = self.get_state_wrapper(predheat.prefix + "." + name, attribute="results", default=None)
                return results if isinstance(results, dict) else {}

            def actual(name, hours_ahead=0):
                """Recorded since midnight yesterday, with a prediction drawn at the time it was for."""
                return self.get_predheat_history(predheat.prefix + "." + name, prune_past_days=1, offset_minutes=60 * hours_ahead)

            if chart == "predheat_cost":
                # cost_today is not history: PredHeat publishes the day so far as results, like a forecast
                series = {"cost_actual": forecast("cost_today"), "cost_forecast": forecast("cost")}
            else:
                series = {
                    "internal_actual": actual("internal_temp"),
                    "external_actual": actual("external_temp"),
                    "target_actual": actual("target_temp"),
                    "volume_actual": actual("volume_temp"),
                    "energy_actual": actual("heat_energy"),
                }
                if chart == "predheat_calibration":
                    series.update({"internal_h{}".format(hours): actual("internal_temp_h{}".format(hours), hours) for hours in (1, 2, 8)})
                    series.update({"energy_h{}".format(hours): actual("heat_energy_h{}".format(hours), hours) for hours in (1, 8)})
                else:
                    series.update(
                        {
                            "internal_forecast": forecast("internal_temp"),
                            "external_forecast": forecast("external_temp"),
                            "target": forecast("target_temp"),
                            "heat_to": forecast("heat_to_temp"),
                            "volume_forecast": forecast("volume_temp"),
                            "energy_forecast": forecast("heat_energy"),
                        }
                    )
        return {
            "chart": chart,
            "ready": any(series.values()),
            "enabled": enabled,
            "generated_at": self.now_utc.strftime(TIME_FORMAT),
            "unit": unit,
            "series": series,
        }

    async def html_api_chart_data(self, request):
        """Return chart data for the modern interface as JSON."""
        chart = request.query.get("chart", "battery").strip().lower()
        if chart == "curves":
            from web_curve_data import curves_chart_data

            return web.json_response(curves_chart_data(self.base, self.prefix, self.now_utc))
        if chart == "pv_calibration":
            return web.json_response(pv_calibration_chart_data(self.base, self.prefix, self.local_tz, self.now_utc))
        if chart == "battery":
            return web.json_response(self.get_battery_chart_data())
        if chart == "power":
            return web.json_response(self.get_power_chart_data())
        if chart == "cost":
            return web.json_response(self.get_cost_chart_data())
        if chart == "rates":
            return web.json_response(self.get_rates_chart_data())
        if chart == "inday":
            return web.json_response(self.get_inday_chart_data())
        if chart == "solar":
            return web.json_response(self.get_solar_chart_data())
        if chart == "savings":
            return web.json_response(self.get_savings_chart_data())
        if chart == "degradation":
            return web.json_response(self.get_battery_degradation_chart_data())
        if chart == "marginal":
            return web.json_response(self.get_marginal_costs_chart_data())
        if chart == "carbon":
            return web.json_response(self.get_carbon_chart_data())
        if chart == "loadml":
            return web.json_response(self.get_load_ml_chart_data())
        if chart in ("predheat", "predheat_cost", "predheat_calibration"):
            return web.json_response(self.get_predheat_chart_data(chart))
        return web.json_response({"error": "Unknown chart type"}, status=400)

    def get_chart(self, chart):
        """
        Return the HTML for a chart
        """
        if chart == "Curves":
            # Needs no plan or history, so it is shown before the first plan too
            return self.get_curves_chart()
        if chart in ("PVCalibration", "PVAccuracy"):
            # PVAccuracy is the old name of this page, kept so saved links open it
            return self.get_pv_calibration_chart()
        if chart in PREDHEAT_CHARTS:
            # PredHeat runs on its own timer and publishes its own entities, so these do not wait for a Predbat plan
            return self.get_predheat_chart(chart)
        now_str = self.now_utc.strftime(TIME_FORMAT)
        soc_kw_best = self.get_entity_results(self.prefix + ".soc_kw_best")
        battery_power_best = self.get_entity_results(self.prefix + ".battery_power_best")
        pv_power_best = self.get_entity_results(self.prefix + ".pv_power_best")
        grid_power_best = self.get_entity_results(self.prefix + ".grid_power_best")
        load_power_best = self.get_entity_results(self.prefix + ".load_power_best")
        metric = self.get_entity_results(self.prefix + ".metric")
        best_metric = self.get_entity_results(self.prefix + ".best_metric")
        best10_metric = self.get_entity_results(self.prefix + ".best10_metric")
        cost_today = self.get_entity_results(self.prefix + ".cost_today")
        cost_today_export = self.get_entity_results(self.prefix + ".cost_today_export")
        cost_today_import = self.get_entity_results(self.prefix + ".cost_today_import")
        base10_metric = self.get_entity_results(self.prefix + ".base10_metric")
        rates = self.get_entity_results(self.prefix + ".rates")
        rates_export = self.get_entity_results(self.prefix + ".rates_export")
        rates_gas = self.get_entity_results(self.prefix + ".rates_gas")

        text = ""

        if not soc_kw_best:
            text += "<br><h2>Loading...</h2>"
        elif chart == "Battery":
            battery_data = self.get_battery_chart_data(soc_kw_best=soc_kw_best)
            battery_series = battery_data["series"]
            series_data = [
                {"name": "Base", "data": battery_series["base"], "opacity": "1.0", "stroke_width": "2", "stroke_curve": "smooth", "color": "#3291a8"},
                {"name": "Base10", "data": battery_series["base10"], "opacity": "1.0", "stroke_width": "2", "stroke_curve": "smooth", "color": "#e8972c"},
                {"name": "Best", "data": battery_series["optimized"], "opacity": "1.0", "stroke_width": "4", "stroke_curve": "smooth", "color": "#eb2323"},
                {"name": "Best10", "data": battery_series["optimized10"], "opacity": "1.0", "stroke_width": "2", "stroke_curve": "smooth", "color": "#cd23eb"},
                {"name": "Actual", "data": battery_series["actual"], "opacity": "1.0", "stroke_width": "2", "stroke_curve": "smooth", "color": "#3291a8"},
                {"name": "Predicted (+1h)", "data": battery_series["predicted_h1"], "opacity": "0.7", "stroke_width": "2", "stroke_curve": "smooth", "color": "#f5a442"},
                {"name": "Predicted (+8h)", "data": battery_series["predicted_h8"], "opacity": "0.7", "stroke_width": "2", "stroke_curve": "smooth", "color": "#9b59b6"},
                {"name": "Charge Limit Base", "data": battery_series["charge_limit_base"], "opacity": "1.0", "stroke_width": "2", "stroke_curve": "stepline", "color": "#15eb8b"},
                {
                    "name": "Charge Limit Best",
                    "data": battery_series["charge_limit_optimized"],
                    "opacity": "0.2",
                    "stroke_width": "4",
                    "stroke_curve": "stepline",
                    "chart_type": "area",
                    "color": "#e3e019",
                },
                {"name": "Best Export Limit", "data": battery_series["export_limit_optimized"], "opacity": "1.0", "stroke_width": "3", "stroke_curve": "stepline", "color": "#15eb1c"},
                {"name": "Record", "data": battery_series["record"], "opacity": "0.5", "stroke_width": "4", "stroke_curve": "stepline", "color": "#000000", "chart_type": "area"},
            ]
            # Multi-inverter installs: each battery's actual SoC in % of its own capacity, on a 0-100% axis
            # of their own, off until picked in the legend
            inverter_colors = ["#2ca02c", "#ff7f0e", "#17becf", "#8c564b", "#e377c2", "#bcbd22", "#7f7f7f", "#393b79"]
            inverter_series_names = []
            for inverter in battery_data["inverters"]:
                inv_id = inverter["id"]
                name = "Actual Inverter {}".format(inv_id)
                inverter_series_names.append(name)
                series_data.append(
                    {
                        "name": name,
                        "data": inverter["data"],
                        "opacity": "1.0",
                        "stroke_width": "2",
                        "stroke_curve": "smooth",
                        "color": inverter_colors[inv_id % len(inverter_colors)],
                        "unit": "%",
                        "hidden": True,
                    }
                )
            extra_yaxis = None
            if inverter_series_names:
                extra_yaxis = {"title": "Inverter SoC (%)", "series_names": inverter_series_names, "decimals": 0, "opposite": True, "min": 0, "max": 100}
            text += self.render_chart(series_data, "kWh", "Battery SoC Prediction", now_str, extra_yaxis=extra_yaxis)
        elif chart == "Power":
            # The *_best series are the plan, which starts at now. The actual lines are the live sensors
            # Predbat publishes each cycle, read back from history, so the chart covers today from midnight.
            # A sensor the recorder doesn't keep has no history, and its actual line is left out (see the FAQ's recorder filter).
            # Each actual line shares its plan line's colour, so the two read as one line across now.
            # grid_power is positive when exporting but grid_power_best (load - battery - pv) is positive
            # when importing, so the actual grid line is negated to match. There is no iBoost line: iboost_best
            # is the day's cumulative iBoost energy in kWh, not power, so it does not belong on this kW axis.
            series_data = [
                {"name": "battery actual", "data": self.get_power_today(self.prefix + ".battery_power"), "opacity": "1.0", "stroke_width": "2", "stroke_curve": "smooth", "color": "#2ca02c"},
                {"name": "pv actual", "data": self.get_power_today(self.prefix + ".pv_power"), "opacity": "1.0", "stroke_width": "2", "stroke_curve": "smooth", "color": "#f5c43d"},
                {"name": "grid actual", "data": self.get_power_today(self.prefix + ".grid_power", scale=-1.0), "opacity": "1.0", "stroke_width": "2", "stroke_curve": "smooth", "color": "#eb2323"},
                {"name": "load actual", "data": self.get_power_today(self.prefix + ".load_power"), "opacity": "1.0", "stroke_width": "2", "stroke_curve": "smooth", "color": "#3291a8"},
                {"name": "battery forecast", "data": battery_power_best, "opacity": "1.0", "stroke_width": "2", "stroke_curve": "smooth", "color": "#2ca02c"},
                {"name": "pv forecast", "data": pv_power_best, "opacity": "1.0", "stroke_width": "2", "stroke_curve": "smooth", "color": "#f5c43d"},
                {"name": "grid forecast", "data": grid_power_best, "opacity": "1.0", "stroke_width": "2", "stroke_curve": "smooth", "color": "#eb2323"},
                {"name": "load forecast", "data": load_power_best, "opacity": "1.0", "stroke_width": "2", "stroke_curve": "smooth", "color": "#3291a8"},
            ]
            # Solar left after the inverter and export limits, only drawn when the plan expects to lose some. It goes
            # in ahead of the pv forecast, so the forecast is drawn over it and it shows only where the two part.
            pv_after_clipping = self.get_entity_results(self.prefix + ".pv_power_after_clipping_best")
            if pv_after_clipping and pv_after_clipping != pv_power_best:
                position = [series["name"] for series in series_data].index("pv forecast")
                series_data.insert(position, {"name": "pv forecast after clipping", "data": pv_after_clipping, "opacity": "1.0", "stroke_width": "2", "stroke_curve": "smooth", "color": "#e8972c"})
            text += self.render_chart(series_data, "kW", "Today and Best Forecast Power", now_str)
        elif chart == "Cost":
            series_data = [
                {"name": "Actual", "data": cost_today, "opacity": "0.2", "stroke_width": "2", "stroke_curve": "smooth", "chart_type": "area"},
                {"name": "Actual Import", "data": cost_today_import, "opacity": "1.0", "stroke_width": "2", "stroke_curve": "smooth"},
                {"name": "Actual Export", "data": cost_today_export, "opacity": "1.0", "stroke_width": "2", "stroke_curve": "smooth"},
                {"name": "Base", "data": metric, "opacity": "1.0", "stroke_width": "2", "stroke_curve": "smooth"},
                {"name": "Best", "data": best_metric, "opacity": "0.2", "stroke_width": "2", "stroke_curve": "smooth", "chart_type": "area"},
                {"name": "Base10", "data": base10_metric, "opacity": "1.0", "stroke_width": "2", "stroke_curve": "smooth"},
                {"name": "Best10", "data": best10_metric, "opacity": "1.0", "stroke_width": "2", "stroke_curve": "smooth"},
            ]
            text += self.render_chart(series_data, self.currency_symbols[1], "Home Cost Prediction", now_str)
        elif chart == "Rates":
            rates_data = self.get_rates_chart_data()
            rates_series = rates_data["series"]
            series_data = [
                {"name": "Import", "data": rates_series["import"], "opacity": "1.0", "stroke_width": "3", "stroke_curve": "stepline", "color": RATES_CHART_IMPORT_COLOR},
                {"name": "Export", "data": rates_series["export"], "opacity": "0.2", "stroke_width": "2", "stroke_curve": "stepline", "chart_type": "area", "color": RATES_CHART_EXPORT_COLOR},
                {"name": "Gas", "data": rates_series["gas"], "opacity": "0.2", "stroke_width": "2", "stroke_curve": "stepline", "chart_type": "area"},
                {"name": "Hourly {}/kWh".format(self.currency_symbols[1]), "data": rates_series["actual_hourly"], "opacity": "1.0", "stroke_width": "2", "stroke_curve": "stepline"},
                {"name": "Today {}/kWh".format(self.currency_symbols[1]), "data": rates_series["actual_today"], "opacity": "1.0", "stroke_width": "2", "stroke_curve": "stepline"},
            ]
            # The low/high range a rate source forecast around its prices, shaded behind the rate it belongs to, in
            # its line's colour. The lines set theirs explicitly: render_chart skips an empty series, so palette
            # positions would shift when there are no import rates
            for name, key, color in (("Import forecast range", "import_range", RATES_CHART_IMPORT_COLOR), ("Export forecast range", "export_range", RATES_CHART_EXPORT_COLOR)):
                if rates_series[key]:
                    series_data.append({"name": name, "data": rates_series[key], "opacity": "0.15", "stroke_width": "0", "stroke_curve": "stepline", "chart_type": "rangeArea", "color": color})
            text += self.render_chart(series_data, self.currency_symbols[1], "Energy Rates", now_str)
        elif chart == "InDay":
            inday_series = self.get_inday_chart_data()["series"]

            series_data = [
                {"name": "Actual", "data": inday_series["actual"], "opacity": "1.0", "stroke_width": "2", "stroke_curve": "smooth", "unit": "kWh"},
                {"name": "Predicted", "data": inday_series["predicted"], "opacity": "1.0", "stroke_width": "2", "stroke_curve": "smooth", "unit": "kWh"},
                {"name": "Adjusted", "data": inday_series["adjusted"], "opacity": "1.0", "stroke_width": "2", "stroke_curve": "smooth", "unit": "kWh"},
                {"name": "Adjustment Factor", "data": inday_series["adjustment_factor"], "opacity": "1.0", "stroke_width": "2", "stroke_curve": "smooth", "unit": "%"},
            ]
            secondary_axis = [
                {
                    "title": "%",
                    "series_name": "Adjustment Factor",
                    "decimals": 0,
                    "opposite": True,
                    "labels_formatter": "return val.toFixed(0) + '%';",
                }
            ]
            text += self.render_chart(series_data, "kWh", "In Day Adjustment", now_str, extra_yaxis=secondary_axis)
        elif chart == "PV" or chart == "PV7":
            solar_series = self.get_solar_chart_data()["series"]
            prune_to_today = chart == "PV"

            series_data = [
                {"name": "PV Power", "data": prune_today(solar_series["actual"], self.now_utc, self.midnight_utc, prune=prune_to_today), "opacity": "1.0", "stroke_width": "3", "stroke_curve": "smooth", "color": "#f5c43d"},
                {
                    "name": "Forecast History",
                    "data": prune_today(solar_series["forecast_history"], self.now_utc, self.midnight_utc, prune=prune_to_today, intermediate=True),
                    "opacity": "0.3",
                    "stroke_width": "3",
                    "stroke_curve": "smooth",
                    "color": "#a8a8a7",
                    "chart_type": "area",
                },
                {
                    "name": "Forecast History CL",
                    "data": prune_today(solar_series["forecast_history_calibrated"], self.now_utc, self.midnight_utc, prune=prune_to_today, intermediate=True),
                    "opacity": "0.3",
                    "stroke_width": "3",
                    "stroke_curve": "smooth",
                    "color": "#e90a0a",
                    "chart_type": "area",
                },
                {"name": "Forecast", "data": solar_series["forecast"], "opacity": "0.3", "stroke_width": "2", "stroke_curve": "smooth", "chart_type": "area", "color": "#a8a8a7"},
                {"name": "Forecast 10%", "data": solar_series["forecast_low"], "opacity": "0.3", "stroke_width": "2", "stroke_curve": "smooth", "chart_type": "area", "color": "#6b6b6b"},
                {"name": "Forecast 90%", "data": solar_series["forecast_high"], "opacity": "0.3", "stroke_width": "2", "stroke_curve": "smooth", "chart_type": "area", "color": "#cccccc"},
                {"name": "Forecast CL", "data": solar_series["forecast_calibrated"], "opacity": "0.3", "stroke_width": "2", "stroke_curve": "smooth", "chart_type": "area", "color": "#e90a0a"},
            ]
            text += self.render_chart(series_data, "kW", "Solar Forecast", now_str)
        elif chart == "LoadML":
            load_today_history = self.get_history_with_now_attrs("sensor." + self.prefix + "_load_ml_stats", 7)
            # Get historical load data for last 24 hours
            load_today = prune_today(history_attribute(load_today_history, attributes=True, state_key="load_today"), self.now_utc, self.midnight_utc, prune=False)
            load_today_h1 = prune_today(history_attribute(load_today_history, attributes=True, state_key="load_today_h1"), self.now_utc, self.midnight_utc, prune=False, offset_minutes=60 * 1)
            load_today_h8 = prune_today(history_attribute(load_today_history, attributes=True, state_key="load_today_h8"), self.now_utc, self.midnight_utc, prune=False, offset_minutes=60 * 8)

            # Get ML forecast from load_forecast_ml entity results
            load_ml_forecast = self.get_entity_results("sensor." + self.prefix + "_load_ml_forecast")

            series_data = [
                {"name": "Load (Actual)", "data": load_today, "opacity": "1.0", "stroke_width": "3", "stroke_curve": "smooth", "color": "#3291a8"},
                {"name": "Forecast (+1h)", "data": load_today_h1, "opacity": "0.7", "stroke_width": "2", "stroke_curve": "smooth", "color": "#f5a442"},
                {"name": "Forecast (+8h)", "data": load_today_h8, "opacity": "0.7", "stroke_width": "2", "stroke_curve": "smooth", "color": "#9b59b6"},
                {"name": "Load (ML Forecast)", "data": load_ml_forecast, "opacity": "1.0", "stroke_width": "3", "stroke_curve": "smooth", "color": "#eb2323"},
            ]
            text += self.render_chart(series_data, "kWh", "ML Load Forecast", now_str)
        elif chart == "LoadMLPower":
            # Get historical load power
            load_power_hist = history_attribute(self.get_history_wrapper(self.prefix + ".load_power", 7, required=False))
            load_power = prune_today(load_power_hist, self.now_utc, self.midnight_utc, prune=True, prune_past_days=7)

            # Car charging, and the house with it taken back out. load_power is whatever the inverter
            # reports as house load, and on a charger inside the CT clamp that includes the car - while
            # the ML forecast it is plotted against has the car subtracted out (car_charging_hold in
            # load_ml_component). Comparing the two directly makes every charging session look like a
            # forecast miss the model was never trying to make. Both series are shown rather than only
            # the corrected one: the car draw is real and worth seeing, it just is not what the model
            # is predicting. Absent when no charger is configured, in which case neither series is
            # drawn and the chart is exactly as it was.
            car_charging_power_hist = history_attribute(self.get_history_wrapper(self.prefix + ".car_charging_power", 7, required=False))
            car_charging_power = prune_today(car_charging_power_hist, self.now_utc, self.midnight_utc, prune=True, prune_past_days=7)
            load_power_no_car = subtract_series(load_power, car_charging_power)

            # Get ML predicted load energy (cumulative) and convert to power (kW)
            load_ml_forecast_energy = self.get_entity_results("sensor." + self.prefix + "_load_ml_forecast")
            load_ml_forecast_power = {}

            # Fetch stats history once and append current attributes at now_utc
            power_today_history = self.get_history_with_now_attrs("sensor." + self.prefix + "_load_ml_stats", 7)
            power_today = prune_today(history_attribute(power_today_history, attributes=True, state_key="power_today"), self.now_utc, self.midnight_utc, prune=False)
            power_today_h1 = prune_today(history_attribute(power_today_history, attributes=True, state_key="power_today_h1"), self.now_utc, self.midnight_utc, prune=False, offset_minutes=60 * 1)
            power_today_h8 = prune_today(history_attribute(power_today_history, attributes=True, state_key="power_today_h8"), self.now_utc, self.midnight_utc, prune=False, offset_minutes=60 * 8)

            # Sort timestamps and calculate deltas to get energy per interval
            if load_ml_forecast_energy:
                sorted_timestamps = sorted(load_ml_forecast_energy.keys())
                prev_energy = 0
                prev_timestamp = None
                for timestamp in sorted_timestamps:
                    energy = load_ml_forecast_energy[timestamp]
                    energy_delta = max(energy - prev_energy, 0)

                    # Calculate actual interval in hours between this and previous timestamp
                    if prev_timestamp:
                        # Parse timestamps and calculate difference in hours
                        curr_dt = strptime_aware(timestamp, TIME_FORMAT)
                        prev_dt = strptime_aware(prev_timestamp, TIME_FORMAT)
                        interval_hours = (curr_dt - prev_dt).total_seconds() / 3600.0
                        load_ml_forecast_power[timestamp] = dp4(energy_delta / interval_hours)

                    prev_energy = energy
                    prev_timestamp = timestamp

            # Get historical PV power
            pv_power_hist = history_attribute(self.get_history_wrapper(self.prefix + ".pv_power", 1, required=False))
            pv_power = prune_today(pv_power_hist, self.now_utc, self.midnight_utc, prune=True, prune_past_days=7)

            # Get temperature prediction data and limit to 48 hours forward
            temperature_forecast = prune_today(self.get_entity_results("sensor." + self.prefix + "_temperature"), self.now_utc, self.midnight_utc, prune_future=True, prune_future_days=2, prune=True, prune_past_days=7)

            series_data = [
                {"name": "Load Power (Actual)", "data": load_power, "opacity": "1.0", "stroke_width": "3", "stroke_curve": "smooth", "color": "#3291a8", "unit": "kW"},
                {"name": "Load Power (Actual, less car)", "data": load_power_no_car, "opacity": "1.0", "stroke_width": "3", "stroke_curve": "smooth", "color": "#2ca02c", "unit": "kW"},
                {"name": "Car Charging Power", "data": car_charging_power, "opacity": "0.6", "stroke_width": "2", "stroke_curve": "smooth", "chart_type": "area", "color": "#e377c2", "unit": "kW"},
                {"name": "Load Power (ML Predicted Future)", "data": load_ml_forecast_power, "opacity": "0.5", "stroke_width": "3", "chart_type": "area", "stroke_curve": "smooth", "color": "#eb2323", "unit": "kW"},
                {"name": "Load Power ML History", "data": power_today, "opacity": "1.0", "stroke_width": "2", "stroke_curve": "smooth", "unit": "kW", "color": "#eb2323"},
                {"name": "Load Power ML History +1h", "data": power_today_h1, "opacity": "1.0", "stroke_width": "2", "stroke_curve": "smooth", "unit": "kW", "color": "#716d63"},
                {"name": "Load Power ML History +8h", "data": power_today_h8, "opacity": "1.0", "stroke_width": "2", "stroke_curve": "smooth", "unit": "kW", "color": "#a6a5a3"},
                {"name": "PV Power (Actual)", "data": pv_power, "opacity": "1.0", "stroke_width": "3", "stroke_curve": "smooth", "color": "#f5c43d", "unit": "kW"},
                {"name": "PV Power (Predicted)", "data": pv_power_best, "opacity": "0.7", "stroke_width": "2", "stroke_curve": "smooth", "chart_type": "area", "color": "#ffa500", "unit": "kW"},
                {"name": "Temperature", "data": temperature_forecast, "opacity": "1.0", "stroke_width": "2", "stroke_curve": "smooth", "color": "#75ff6b", "unit": "°C"},
            ]

            # Configure secondary axis for temperature
            secondary_axis = [
                {
                    "title": "°C",
                    "series_name": "Temperature",
                    "decimals": 1,
                    "opposite": True,
                    "labels_formatter": "return val.toFixed(1) + '°C';",
                }
            ]

            text += self.render_chart(series_data, "kW", "ML Load & PV Power with Temperature", now_str, extra_yaxis=secondary_axis)
        elif chart == "Savings":
            # Get daily savings data (historical)
            # first=False ensures we use the last (most recent) update per day, not a stale midnight echo
            savings_predbat_hist = history_attribute(self.get_history_wrapper(self.prefix + ".savings_yesterday_predbat", 28, required=False), daily=True, offset_days=-1, pounds=True, first=False)
            savings_pvbat_hist = history_attribute(self.get_history_wrapper(self.prefix + ".savings_yesterday_pvbat", 28, required=False), daily=True, offset_days=-1, pounds=True, first=False)
            cost_yesterday_hist = history_attribute(self.get_history_wrapper(self.prefix + ".cost_yesterday", 28, required=False), daily=True, offset_days=-1, pounds=True, first=False)

            # Get cumulative/total savings over time (historical)
            savings_total_predbat_hist = history_attribute(self.get_history_wrapper(self.prefix + ".savings_total_predbat", 28, required=False), daily=True, pounds=True, first=False)
            savings_total_pvbat_hist = history_attribute(self.get_history_wrapper(self.prefix + ".savings_total_pvbat", 28, required=False), daily=True, pounds=True, first=False)

            series_data = [
                # Daily savings (bars) on primary axis
                {"name": "Daily Predbat Saving", "data": savings_predbat_hist, "opacity": "1.0", "stroke_width": "2", "chart_type": "bar", "color": "#f5a442", "unit": self.currency_symbols[0]},
                {"name": "Daily PV/Battery Saving", "data": savings_pvbat_hist, "opacity": "1.0", "stroke_width": "2", "chart_type": "bar", "color": "#3291a8", "unit": self.currency_symbols[0]},
                {"name": "Daily Actual Cost", "data": cost_yesterday_hist, "opacity": "1.0", "stroke_width": "2", "chart_type": "bar", "color": "#eb2323", "unit": self.currency_symbols[0]},
                # Cumulative savings (lines) on secondary axis
                {"name": "Total Predbat Saving", "data": savings_total_predbat_hist, "opacity": "1.0", "stroke_width": "3", "stroke_curve": "smooth", "color": "#f5c43d", "unit": self.currency_symbols[0]},
                {"name": "Total PV/Battery Saving", "data": savings_total_pvbat_hist, "opacity": "1.0", "stroke_width": "3", "stroke_curve": "smooth", "color": "#15eb8b", "unit": self.currency_symbols[0]},
            ]

            # Configure secondary axis for cumulative totals
            secondary_axis = [
                {
                    "title": f"Total Savings ({self.currency_symbols[0]})",
                    "series_names": ["Total Predbat Saving", "Total PV/Battery Saving"],
                    "decimals": 0,
                    "opposite": True,
                    "labels_formatter": f"return val.toFixed(0);",
                }
            ]

            text += self.render_chart(series_data, f"Daily Savings ({self.currency_symbols[0]})", "Cost Savings Analysis", now_str, daily_chart=False, extra_yaxis=secondary_axis)
        elif chart == "BatteryDegradation":
            num_inverters = int(self.base.get_arg("num_inverters", 1))
            series_data = []
            secondary_series_names = []
            inv_colors = [
                ("#3291a8", "#eb2323", "#f5a442"),
                ("#9b59b6", "#15eb8b", "#f5c43d"),
                ("#e8972c", "#cd23eb", "#15eb1c"),
                ("#6b6b6b", "#cccccc", "#a8a8a7"),
            ]
            for inv_id in range(num_inverters):
                suffix = "" if inv_id == 0 else "_{}".format(inv_id)
                label_suffix = "" if num_inverters == 1 else " {}".format(inv_id)
                sensor_id = "sensor." + self.prefix + "_soc_max_calculated" + suffix
                raw_hist = self.get_history_wrapper(sensor_id, 28, required=False)
                calculated_hist = history_attribute(raw_hist, daily=True, first=False)
                nominal_hist = history_attribute(raw_hist, attributes=True, state_key="nominal_capacity", daily=True, first=False)
                degradation_hist = history_attribute(raw_hist, attributes=True, state_key="degradation_percent", daily=True, first=False)
                # Also inject the current sensor value so today's data point is always present
                today_key = self.now_utc.strftime("%Y-%m-%d")
                cur_state = self.base.dashboard_values.get(sensor_id, {}).get("state")
                cur_attrs = self.base.dashboard_values.get(sensor_id, {}).get("attributes", {})
                if cur_state is not None:
                    try:
                        calculated_hist[today_key] = float(cur_state)
                    except (ValueError, TypeError):
                        pass
                if "nominal_capacity" in cur_attrs:
                    try:
                        nominal_hist[today_key] = float(cur_attrs["nominal_capacity"])
                    except (ValueError, TypeError):
                        pass
                if "degradation_percent" in cur_attrs:
                    try:
                        degradation_hist[today_key] = float(cur_attrs["degradation_percent"])
                    except (ValueError, TypeError):
                        pass
                colors = inv_colors[inv_id % len(inv_colors)]
                nominal_name = "Nominal{}".format(label_suffix)
                calculated_name = "Calculated{}".format(label_suffix)
                degradation_name = "Degradation%{}".format(label_suffix)
                series_data.append({"name": nominal_name, "data": nominal_hist, "opacity": "1.0", "stroke_width": "3", "stroke_curve": "stepline", "color": colors[0], "unit": "kWh"})
                series_data.append({"name": calculated_name, "data": calculated_hist, "opacity": "1.0", "stroke_width": "3", "stroke_curve": "stepline", "color": colors[1], "unit": "kWh"})
                series_data.append({"name": degradation_name, "data": degradation_hist, "opacity": "1.0", "stroke_width": "2", "stroke_curve": "stepline", "color": colors[2], "unit": "%"})
                secondary_series_names.append(degradation_name)
            secondary_axis = [
                {
                    "title": "%",
                    "series_names": secondary_series_names,
                    "decimals": 1,
                    "opposite": True,
                    "labels_formatter": "return val.toFixed(1) + '%';",
                }
            ]
            text += self.render_chart(series_data, "kWh", "Battery Degradation", now_str, daily_chart=False, extra_yaxis=secondary_axis)
            if self.base.battery_scaling_auto:
                text += "<p style='color:#15eb8b;font-weight:bold;'>&#10003; battery_scaling_auto is enabled &mdash; Predbat is automatically adjusting the usable battery capacity to account for degradation.</p>\n"
            else:
                text += (
                    "<p style='color:#f5a442;font-weight:bold;'>&#9888; battery_scaling_auto is disabled. "
                    "Enable it in apps.yaml (<code>battery_scaling_auto: true</code>) so Predbat can automatically "
                    "scale the usable battery capacity to reflect real-world degradation shown in this chart.</p>\n"
                )
        elif chart == "MarginalCosts":
            sensor_attrs = self.base.dashboard_values.get("sensor." + self.prefix + "_marginal_energy_costs", {}).get("attributes", {})
            matrix = sensor_attrs.get("matrix", {})
            energy_labels = list(matrix.keys())
            time_labels = list(next(iter(matrix.values()), {}).keys())
            if not matrix:
                text += "<br><h2>Marginal cost data not yet available &mdash; run a plan first</h2>"
            else:
                grid_import = sensor_attrs.get("grid_import", {})
                grid_export = sensor_attrs.get("grid_export", {})
                range_min, range_max = self.get_marginal_cost_range(grid_import, grid_export)
                # Status table — cheap/moderate for each level
                curr = self.currency_symbols[1]
                text += "<br><h2>Marginal Energy Costs</h2>\n"
                text += "<p>Marginal costs for each additional kWh of load, based on current plan. Shows how much more expensive (or cheaper) it is to use more energy than forecasted.</p>\n"
                text += "<table style='border-collapse:collapse;margin-bottom:16px;font-size:0.95em;'>\n"
                text += "<tr><th style='padding:6px 12px;border:1px solid #555;text-align:left;'>Level</th>"
                text += "<th style='padding:6px 12px;border:1px solid #555;'>kWh</th>"
                text += "<th style='padding:6px 12px;border:1px solid #555;'>Cost now ({}/kWh)</th>".format(curr)
                text += "<th style='padding:6px 12px;border:1px solid #555;'>Cheap?</th>"
                text += "<th style='padding:6px 12px;border:1px solid #555;'>Moderate?</th></tr>\n"
                for state_name, kwh in zip(MARGINAL_EXTRA_KWH_LEVEL_NAMES, MARGINAL_EXTRA_KWH_LEVELS):
                    cost = sensor_attrs.get("rate_now_{}_consumption".format(state_name), "")
                    cheap_key = "binary_sensor.{}_marginal_rate_now_{}_is_cheap".format(self.prefix, state_name)
                    mod_key = "binary_sensor.{}_marginal_rate_now_{}_is_moderate".format(self.prefix, state_name)
                    is_cheap = self.base.dashboard_values.get(cheap_key, {}).get("state") == "on"
                    is_moderate = self.base.dashboard_values.get(mod_key, {}).get("state") == "on"
                    cheap_cell = "<td style='padding:6px 12px;border:1px solid #555;text-align:center;background:#00B050;color:#fff;'>Yes</td>" if is_cheap else "<td style='padding:6px 12px;border:1px solid #555;text-align:center;'>No</td>"
                    mod_cell = "<td style='padding:6px 12px;border:1px solid #555;text-align:center;background:#FFFF00;color:#333;'>Yes</td>" if is_moderate else "<td style='padding:6px 12px;border:1px solid #555;text-align:center;'>No</td>"
                    text += "<tr><td style='padding:6px 12px;border:1px solid #555;'>{}</td>".format(state_name.capitalize())
                    text += "<td style='padding:6px 12px;border:1px solid #555;text-align:center;'>{}</td>".format(kwh)
                    text += "<td style='padding:6px 12px;border:1px solid #555;text-align:center;'>{}</td>".format(cost)
                    text += cheap_cell + mod_cell + "</tr>\n"
                text += "</table>\n"
                # Grid rates chart (compact, separate div)
                if grid_import or grid_export:
                    grid_series = []
                    if grid_export:
                        grid_series.append({"name": "Export", "data": [{"x": t, "y": grid_export.get(t, 0)} for t in time_labels]})
                    if grid_import:
                        grid_series.append({"name": "Import", "data": [{"x": t, "y": grid_import.get(t, 0)} for t in time_labels]})
                    text += "<div id='chart_grid'></div>\n"
                    text += self.render_heatmap_chart(grid_series, "Grid Rates ({}/kWh)".format(self.currency_symbols[1]), range_min, range_max, chart_id="chart_grid")
                # Marginal costs chart
                title = "Marginal Energy Cost ({}/kWh)".format(self.currency_symbols[1])
                marginal_series = []
                for label in energy_labels:
                    row = matrix.get(label, {})
                    data_points = [{"x": t, "y": row.get(t, 0)} for t in time_labels]
                    marginal_series.append({"name": "{}kWh".format(label), "data": data_points})
                text += "<div id='chart'></div>\n"
                text += self.render_heatmap_chart(marginal_series, title, range_min, range_max, chart_id="chart")
                # Historical + forecast line chart
                marginal_hist = self.get_history_with_now_attrs("sensor." + self.prefix + "_marginal_energy_costs", 7)

                def _marginal_history(key):
                    return prune_today(history_attribute(marginal_hist, attributes=True, state_key=key), self.now_utc, self.midnight_utc, prune=False, prune_past_days=7, prune_future=True)

                hist_low = _marginal_history("rate_now_low_consumption")
                hist_med = _marginal_history("rate_now_med_consumption")
                hist_high = _marginal_history("rate_now_high_consumption")
                hist_ev = _marginal_history("rate_now_ev_consumption")
                hist_import = _marginal_history("grid_import_now")
                hist_export = _marginal_history("grid_export_now")

                # Build forward-looking series from matrix — use actual datetime from offset, not just HH:MM
                fwd_low, fwd_med, fwd_high, fwd_ev, fwd_import_fwd, fwd_export_fwd = {}, {}, {}, {}, {}, {}
                for offset, t_label in zip(self.marginal_time_offsets, time_labels):
                    ts = (self.now_utc + timedelta(minutes=offset)).isoformat()
                    fwd_low[ts] = matrix.get(MARGINAL_EXTRA_KWH_LEVELS[0], {}).get(t_label, 0)
                    fwd_med[ts] = matrix.get(MARGINAL_EXTRA_KWH_LEVELS[1], {}).get(t_label, 0)
                    fwd_high[ts] = matrix.get(MARGINAL_EXTRA_KWH_LEVELS[2], {}).get(t_label, 0)
                    fwd_ev[ts] = matrix.get(MARGINAL_EXTRA_KWH_LEVELS[3], {}).get(t_label, 0)
                    fwd_import_fwd[ts] = grid_import.get(t_label, 0)
                    fwd_export_fwd[ts] = grid_export.get(t_label, 0)

                line_series = [
                    {"name": "Low 1kWh", "data": hist_low, "opacity": "1.0", "stroke_width": "3", "stroke_curve": "stepline", "color": "#3291a8"},
                    {"name": "Low 1kWh (future)", "data": fwd_low, "opacity": "1.0", "stroke_width": "3", "stroke_curve": "stepline", "color": "#3291a8"},
                    {"name": "Med 2kWh", "data": hist_med, "opacity": "1.0", "stroke_width": "3", "stroke_curve": "stepline", "color": "#f5a442"},
                    {"name": "Med 2kWh (future)", "data": fwd_med, "opacity": "1.0", "stroke_width": "3", "stroke_curve": "stepline", "color": "#f5a442"},
                    {"name": "High 4kWh", "data": hist_high, "opacity": "1.0", "stroke_width": "3", "stroke_curve": "stepline", "color": "#eb2323"},
                    {"name": "High 4kWh (future)", "data": fwd_high, "opacity": "1.0", "stroke_width": "3", "stroke_curve": "stepline", "color": "#eb2323"},
                    {"name": "EV 8kWh (future)", "data": fwd_ev, "opacity": "1.0", "stroke_width": "3", "stroke_curve": "stepline", "color": "#9b59b6"},
                    {"name": "EV 8kWh", "data": hist_ev, "opacity": "1.0", "stroke_width": "3", "stroke_curve": "stepline", "color": "#9b59b6"},
                    {"name": "Import rate", "data": hist_import, "opacity": "1.0", "stroke_width": "4", "stroke_curve": "stepline", "color": "#15eb8b"},
                    {"name": "Export rate", "data": hist_export, "opacity": "1.0", "stroke_width": "4", "stroke_curve": "stepline", "color": "#15eb1c"},
                    {"name": "Import rate (future)", "data": fwd_import_fwd, "opacity": "1.0", "stroke_width": "4", "stroke_curve": "stepline", "color": "#15eb8b"},
                    {"name": "Export rate (future)", "data": fwd_export_fwd, "opacity": "1.0", "stroke_width": "4", "stroke_curve": "stepline", "color": "#15eb1c"},
                ]
                text += "<div id='chart_marginal_hist'></div>\n"
                text += self.render_chart(line_series, curr, "Marginal Energy Rates \u2014 History & Forecast", now_str, tagname="chart_marginal_hist", daily_chart=False)
        else:
            text += "<br><h2>Unknown chart type</h2>"

        return text

    async def html_charts(self, request):
        """
        Serve the classic charts interface.
        """
        return await self.html_charts_legacy(request)

    async def html_charts_legacy(self, request):
        """Render the legacy charts interface."""
        args = request.query
        chart = args.get("chart", "Battery")
        # default_page is later written into a JS string and an href, so the reflected chart name is percent-encoded (reflected XSS)
        self.default_page = "./charts?chart={}".format(urllib.parse.quote(str(chart), safe=""))
        text = self.get_header("Predbat Charts", refresh=60 * 5)
        text += "<body>\n"
        text += web_helper.get_charts_css()

        text += '<div class="charts-menu">'
        text += "<h3>Charts</h3> "
        text += f'<a href="./charts?chart=Battery" class="{"active" if chart == "Battery" else ""}">Battery</a>'
        text += f'<a href="./charts?chart=Power" class="{"active" if chart == "Power" else ""}">Power</a>'
        text += f'<a href="./charts?chart=Cost" class="{"active" if chart == "Cost" else ""}">Cost</a>'
        text += f'<a href="./charts?chart=Rates" class="{"active" if chart == "Rates" else ""}">Rates</a>'
        text += f'<a href="./charts?chart=InDay" class="{"active" if chart == "InDay" else ""}">InDay</a>'
        text += f'<a href="./charts?chart=PV" class="{"active" if chart == "PV" else ""}">PV</a>'
        text += f'<a href="./charts?chart=PV7" class="{"active" if chart == "PV7" else ""}">PV7</a>'
        text += f'<a href="./charts?chart=PVCalibration" class="{"active" if chart in ("PVCalibration", "PVAccuracy") else ""}">PVCalibration</a>'
        text += f'<a href="./charts?chart=Savings" class="{"active" if chart == "Savings" else ""}">Savings</a>'
        text += f'<a href="./charts?chart=BatteryDegradation" class="{"active" if chart == "BatteryDegradation" else ""}">BatteryDegradation</a>'
        text += f'<a href="./charts?chart=MarginalCosts" class="{"active" if chart == "MarginalCosts" else ""}">MarginalCosts</a>'
        text += f'<a href="./charts?chart=Curves" class="{"active" if chart == "Curves" else ""}">Curves</a>'
        # Only show LoadML chart if ML is enabled
        if self.base.get_arg("load_ml_enable", False):
            text += f'<a href="./charts?chart=LoadML" class="{"active" if chart == "LoadML" else ""}">LoadML</a>'
            text += f'<a href="./charts?chart=LoadMLPower" class="{"active" if chart == "LoadMLPower" else ""}">LoadMLPower</a>'
        # Only show the PredHeat charts when PredHeat is configured and switched on
        if self.predheat_charts_enabled():
            for predheat_chart in PREDHEAT_CHARTS:
                text += f'<a href="./charts?chart={predheat_chart}" class="{"active" if chart == predheat_chart else ""}">{predheat_chart}</a>'
        text += "</div>"

        if chart not in ("MarginalCosts", "Curves", "PVCalibration", "PVAccuracy"):
            text += '<div id="chart"></div>'
        text += self.get_chart(chart=chart)
        text += "</body></html>\n"
        return web.Response(content_type="text/html", text=text)

    def predheat_charts_enabled(self):
        """Whether the PredHeat charts belong in the Charts menu: PredHeat is configured in apps.yaml and switched on."""
        return self.base.predheat is not None and bool(self.get_arg("predheat_enable", False))

    def get_predheat_results(self, entity_id):
        """
        A PredHeat entity's forecast series, read from its live 'results' attribute.

        PredHeat publishes with set_state_wrapper(), not Output.dashboard_item(), so its entities are never in
        dashboard_values and get_entity_results() would find nothing. A None point (heat_to_temp while the heating
        is off) is passed on as a JS null, which ApexCharts draws as a gap; written out as Python's None it would
        be an undefined name that stops the chart script.
        """
        results = self.get_state_wrapper(entity_id, attribute="results", default=None)
        if not isinstance(results, dict):
            return {}
        return {stamp: "null" if value is None else value for stamp, value in results.items()}

    def get_predheat_history(self, entity_id, prune_past_days=0, offset_minutes=0):
        """
        A PredHeat entity's recorded state from midnight (or prune_past_days before it) until now.

        offset_minutes moves each point forward, so a +1h prediction recorded at 10:00 is drawn at 11:00, the time
        it was forecasting, where it can be read against the actual value.
        """
        history = history_attribute(self.get_history_wrapper(entity_id, prune_past_days + 2, required=False))
        return prune_today(history, self.now_utc, self.midnight_utc, prune=True, prune_past_days=prune_past_days, offset_minutes=offset_minutes)

    def get_predheat_chart(self, chart):
        """
        The PredHeat charts: Temperature, Heating Cost and Calibration, the three charts in
        templates/example_chart_predheat.yaml_template drawn natively.
        """
        predheat = self.base.predheat
        if predheat is None:
            return "<br><h2>PredHeat is not configured &mdash; add a predheat section to apps.yaml to use these charts</h2>"
        prefix = predheat.prefix + "."
        temp_unit = predheat.display_unit
        now_str = self.now_utc.strftime(TIME_FORMAT)

        def energy_axis(series_data):
            """Energy goes on its own axis, as kWh and degrees share no sensible scale; None when no energy series has data."""
            names = [series["name"] for series in series_data if series.get("unit") == "kWh" and series.get("data")]
            return [{"title": "kWh", "series_names": names, "decimals": 1, "opposite": True}] if names else None

        if chart == "PredHeat":
            series_data = [
                {"name": "Internal Temp Actual", "data": self.get_predheat_history(prefix + "internal_temp"), "stroke_width": "2", "color": "#3291a8", "unit": temp_unit},
                {"name": "External Temp Actual", "data": self.get_predheat_history(prefix + "external_temp"), "stroke_width": "2", "color": "#15eb8b", "unit": temp_unit},
                {"name": "Target Temp Actual", "data": self.get_predheat_history(prefix + "target_temp"), "stroke_width": "2", "stroke_curve": "stepline", "color": "#e8972c", "unit": temp_unit},
                {"name": "Volume Temp Actual", "data": self.get_predheat_history(prefix + "volume_temp"), "stroke_width": "2", "color": "#9b59b6", "unit": temp_unit},
                {"name": "Energy Actual", "data": self.get_predheat_history(prefix + "heat_energy"), "stroke_width": "2", "color": "#eb2323", "unit": "kWh"},
                {"name": "Internal Temp Predicted", "data": self.get_predheat_results(prefix + "internal_temp"), "stroke_width": "4", "color": "#3291a8", "unit": temp_unit},
                {"name": "External Temp Predicted", "data": self.get_predheat_results(prefix + "external_temp"), "stroke_width": "2", "color": "#15eb8b", "unit": temp_unit},
                {"name": "Target Temp Predicted", "data": self.get_predheat_results(prefix + "target_temp"), "stroke_width": "2", "stroke_curve": "stepline", "color": "#e8972c", "unit": temp_unit},
                {"name": "Heat To Temperature", "data": self.get_predheat_results(prefix + "heat_to_temp"), "opacity": "0.1", "stroke_width": "3", "stroke_curve": "stepline", "chart_type": "area", "color": "#f5c43d", "unit": temp_unit},
                {"name": "Volume Temp Predicted", "data": self.get_predheat_results(prefix + "volume_temp"), "stroke_width": "2", "color": "#9b59b6", "unit": temp_unit},
                {"name": "Energy Predicted", "data": self.get_predheat_results(prefix + "heat_energy"), "stroke_width": "2", "color": "#eb2323", "unit": "kWh"},
            ]
            return self.render_chart(series_data, temp_unit, "PredHeat Temperature", now_str, extra_yaxis=energy_axis(series_data))
        if chart == "PredHeatCost":
            # PredHeat's costs come from the import rates, so they are in the minor currency unit
            currency = self.currency_symbols[1]
            series_data = [
                {"name": "Actual", "data": self.get_predheat_results(prefix + "cost_today"), "stroke_width": "2", "color": "#3291a8", "unit": currency},
                {"name": "Predicted", "data": self.get_predheat_results(prefix + "cost"), "stroke_width": "2", "color": "#eb2323", "unit": currency},
            ]
            return self.render_chart(series_data, currency, "PredHeat Heating Cost", now_str)
        # Calibration: what PredHeat predicted 1, 2 and 8 hours ahead, each drawn at the time it was forecasting,
        # against what then happened, from midnight yesterday
        series_data = [
            {"name": "Internal Temp Actual", "data": self.get_predheat_history(prefix + "internal_temp", prune_past_days=1), "stroke_width": "3", "stroke_curve": "stepline", "color": "#3291a8", "unit": temp_unit},
            {"name": "Internal Temp +1h", "data": self.get_predheat_history(prefix + "internal_temp_h1", prune_past_days=1, offset_minutes=60), "stroke_curve": "stepline", "color": "#f5a442", "unit": temp_unit},
            {"name": "Internal Temp +2h", "data": self.get_predheat_history(prefix + "internal_temp_h2", prune_past_days=1, offset_minutes=60 * 2), "stroke_curve": "stepline", "color": "#cd23eb", "unit": temp_unit},
            {"name": "Internal Temp +8h", "data": self.get_predheat_history(prefix + "internal_temp_h8", prune_past_days=1, offset_minutes=60 * 8), "stroke_curve": "stepline", "color": "#9b59b6", "unit": temp_unit},
            {"name": "External Temp Actual", "data": self.get_predheat_history(prefix + "external_temp", prune_past_days=1), "stroke_curve": "stepline", "color": "#15eb8b", "unit": temp_unit},
            {"name": "Target Temp Actual", "data": self.get_predheat_history(prefix + "target_temp", prune_past_days=1), "stroke_curve": "stepline", "color": "#e8972c", "unit": temp_unit},
            {"name": "Volume Temp Actual", "data": self.get_predheat_history(prefix + "volume_temp", prune_past_days=1), "stroke_curve": "stepline", "color": "#a8a8a7", "unit": temp_unit},
            {"name": "Energy Actual", "data": self.get_predheat_history(prefix + "heat_energy", prune_past_days=1), "stroke_width": "2", "stroke_curve": "stepline", "color": "#eb2323", "unit": "kWh"},
            {"name": "Energy +1h", "data": self.get_predheat_history(prefix + "heat_energy_h1", prune_past_days=1, offset_minutes=60), "stroke_curve": "stepline", "color": "#e377c2", "unit": "kWh"},
            {"name": "Energy +8h", "data": self.get_predheat_history(prefix + "heat_energy_h8", prune_past_days=1, offset_minutes=60 * 8), "stroke_curve": "stepline", "color": "#8c564b", "unit": "kWh"},
        ]
        return self.render_chart(series_data, temp_unit, "PredHeat Calibration", now_str, extra_yaxis=energy_axis(series_data))

    def get_curves_chart(self):
        """
        The Curves page: a status table for the charge and discharge rate grids, then each grid drawn in 3D (SoC x battery
        temperature x rate as a fraction of the rated rate) with its recent evidence as dots, and a short table of it.
        """
        dashboard_values = getattr(self.base, "dashboard_values", {}) or {}
        charge_grid, discharge_grid = self.base.rate_grids()
        cell = "padding:6px 12px;border:1px solid #555;"
        # The shared header sets p { white-space: nowrap }, a rule on the paragraphs themselves, so the page's container
        # cannot override it by inheritance: a scoped rule for its paragraphs lets the captions wrap
        text = "<style>.curves-page p { white-space: normal; }</style>\n"
        text += "<div class='curves-page' style='max-width:960px;'>\n<br><h2>Battery rate grids</h2>\n"
        text += "<table style='border-collapse:collapse;margin-bottom:16px;font-size:0.95em;'>\n<tr>"
        for heading in ("Grid", "Learned grid in use", "Source", "Cells", "Evidence days", "Temperatures", "Learned at", "Last scan"):
            text += "<th style='{}text-align:left;'>{}</th>".format(cell, heading)
        text += "</tr>\n"
        for title, kind in (("Charge", "charge"), ("Discharge", "discharge")):
            item = dashboard_values.get("binary_sensor.{}_battery_{}_rate_grid".format(self.prefix, kind), {})
            attributes = item.get("attributes", {}) or {}
            learned = item.get("state") == "on"
            temperature_range = attributes.get("temperature_range")
            cells = [
                title,
                "Yes" if learned else ("No" if item else "Not yet run"),
                attributes.get("source", ""),
                attributes.get("cells", ""),
                attributes.get("days", ""),
                "{} to {} C".format(temperature_range[0], temperature_range[1]) if isinstance(temperature_range, list) and len(temperature_range) == 2 else "",
                attributes.get("updated") or "",
                attributes.get("last_scan") or "",
            ]
            text += "<tr>"
            for index, value in enumerate(cells):
                style = cell + ("background:#00B050;color:#fff;" if index == 1 and learned else "")
                text += "<td style='{}'>{}</td>".format(style, html_module.escape(str(value)))
            text += "</tr>\n"
        text += "</table>\n"
        text += "<p>Each grid is the rate the battery reaches, as a fraction of its rated rate, at each SoC and battery temperature. It is learned from runs of {} minutes or more at the full rate (cut into {}-minute segments), and the plan uses it once it has {} cells from {} days; until then, and wherever the evidence does not reach, the curves set in <code>apps.yaml</code> are used. The rate never rises with SoC (charge) or as SoC falls (discharge), or as the temperature falls. Older evidence counts for less, half every {} days.</p>\n".format(
            BATTERY_RATE_GRID_RUN_MINUTES, BATTERY_RATE_GRID_SEGMENT_MINUTES, BATTERY_RATE_GRID_MIN_CELLS, BATTERY_RATE_GRID_MIN_DAYS, BATTERY_RATE_GRID_HALF_LIFE_DAYS
        )
        text += '<script src="{}"></script>\n'.format(PLOTLY_GL3D_URL)
        today = datetime.strptime(charge_day(self.now_utc, 0, getattr(self.base, "local_tz", None)), "%Y-%m-%d").date()
        samples_by_kind = getattr(self.base, "battery_rate_grid_samples", {}) or {}
        learned_by_kind = getattr(self.base, "battery_rate_grid_learned", {}) or {}
        for title, kind, grid in (("Charge", "charge", charge_grid), ("Discharge", "discharge", discharge_grid)):
            evidence = []
            for day, entries in (samples_by_kind.get(kind) or {}).items():
                try:
                    age = (today - datetime.strptime(day, "%Y-%m-%d").date()).days
                except (TypeError, ValueError):
                    continue
                if age <= CURVE_EVIDENCE_DAYS:
                    evidence.extend(entries)
            temperatures = [entry[1] for entry in evidence if entry[1] is not None]
            learned = learned_by_kind.get(kind)
            if learned and learned.get("temp_range"):
                temperatures += learned["temp_range"]
            if temperatures:
                low = max(int(min(temperatures)) - CURVE_TEMPERATURE_MARGIN, BATTERY_RATE_GRID_TEMP_MIN)
                high = min(int(max(temperatures)) + CURVE_TEMPERATURE_MARGIN, BATTERY_RATE_GRID_TEMP_MAX)
            else:
                low, high = -10, 30
            degrees = list(range(low, high + 1))
            # An exact 0 reading means a missing one, so the 0 row is drawn as a real reading just above freezing
            data = {
                "soc": list(range(101)),
                "temperature": degrees,
                "z": [[round(value, 3) for value in rate_grid_curve(grid, degree if degree != 0 else 0.5)[:101]] for degree in degrees],
                "ex": [entry[0] for entry in evidence],
                "ey": [entry[1] if entry[1] is not None else BATTERY_RATE_GRID_UNKNOWN_TEMP for entry in evidence],
                "ez": [entry[2] for entry in evidence],
            }
            text += "<h3>{} rate grid</h3>\n".format(title)
            text += "<div id='curve_grid_{}' style='width:100%;height:560px;'></div>\n".format(kind)
            text += "<script>\nvar curve_grid_{}_data = {};\n".format(kind, web_helper.json_for_script(data))
            text += """(function() {{
  var d = curve_grid_{kind}_data;
  var fg = getComputedStyle(document.body).color || '#888';
  var axis = function(t) {{ return {{title: {{text: t, font: {{color: fg}}}}, tickfont: {{color: fg}}, gridcolor: 'rgba(128,128,128,0.3)', backgroundcolor: 'rgba(0,0,0,0)'}}; }};
  var traces = [{{type: 'surface', x: d.soc, y: d.temperature, z: d.z, cmin: 0, cmax: {cmax}, colorscale: 'Viridis', opacity: 0.85, name: '{title} grid', showlegend: true,
    colorbar: {{title: {{text: 'rate', font: {{color: fg}}}}, tickfont: {{color: fg}}, thickness: 14, len: 0.6, x: 0.98}}, hovertemplate: 'SoC %{{x}}%<br>%{{y}} C<br>rate %{{z:.2f}}<extra></extra>'}}];
  if (d.ex.length) {{
    traces.push({{type: 'scatter3d', mode: 'markers', x: d.ex, y: d.ey, z: d.ez, name: 'evidence (last {days} days)', marker: {{size: 3, color: '#e4572e', opacity: 0.85}},
      hovertemplate: 'SoC %{{x:.0f}}%<br>%{{y:.1f}} C<br>rate %{{z:.2f}}<extra>evidence</extra>'}});
  }}
  if (typeof Plotly === 'undefined') {{ document.getElementById('curve_grid_{kind}').innerText = 'The 3D chart library could not be loaded.'; return; }}
  Plotly.newPlot('curve_grid_{kind}', traces, {{paper_bgcolor: 'rgba(0,0,0,0)', margin: {{l: 0, r: 0, t: 0, b: 0}}, legend: {{font: {{color: fg}}, orientation: 'h', x: 0, y: 0}},
    scene: {{xaxis: axis('SoC %'), yaxis: axis('Battery temperature C'), zaxis: Object.assign(axis('Rate / rated'), {{range: [0, {cmax}]}}), aspectmode: 'manual', aspectratio: {{x: 1.3, y: 1.3, z: 0.8}}, camera: {{eye: {{x: 1.45, y: -1.45, z: 0.85}}}}}}}}, {{responsive: true}});
}})();
</script>
""".format(kind=kind, title=title, cmax=BATTERY_RATE_GRID_MAX, days=CURVE_EVIDENCE_DAYS)
            if not evidence:
                text += "<p>No {} evidence yet: the grid shown is from the curves in <code>apps.yaml</code> (or the full rated rate where none is set).</p>\n".format(kind)
            table = rate_grid_table(grid)
            small = "padding:4px 8px;border:1px solid #555;"
            text += "<table style='border-collapse:collapse;margin:8px 0 20px 0;font-size:0.9em;'>\n<tr><th style='{}'>C \\ SoC %</th>".format(small)
            for soc in table["soc"]:
                text += "<th style='{}'>{}</th>".format(small, soc)
            text += "</tr>\n"
            if table["temperature"] is None:
                labels, rows = ["All"], table["rows"]
            else:
                labels, rows = [], []
                for degree, row in zip(table["temperature"], table["rows"]):
                    if low <= degree <= high:
                        labels.append(degree)
                        rows.append(row)
            for label, row in zip(labels, rows):
                text += "<tr><td style='{}'>{}</td>".format(small, label) + "".join("<td style='{}'>{:.2f}</td>".format(small, value) for value in row) + "</tr>\n"
            text += "</table>\n"
        text += "</div>\n"
        return text

    def get_pv_calibration_chart(self):
        """
        The PV Calibration page: a status table for PV calibration, then each half-hour slot's evidence (actual / forecast for
        every stored day) against the unshrunk and applied slot factors, the same for whole days, and a short table in
        two-hour bands.
        """
        text = "<style>.pv-calibration-page p { white-space: normal; }</style>\n"
        text += "<div class='pv-calibration-page' style='max-width:960px;'>\n<br><h2>PV calibration</h2>\n"
        data = pv_calibration_chart_data(self.base, self.prefix, self.local_tz, self.now_utc)
        cell = "padding:6px 12px;border:1px solid #555;"
        if data["rows"]:
            text += "<table style='border-collapse:collapse;margin-bottom:16px;font-size:0.95em;'>\n"
            for label, value in data["rows"]:
                style = cell + ("background:#00B050;color:#fff;" if label == "Calibration" and data["state"] == "On" else "")
                text += "<tr><th style='{}text-align:left;'>{}</th><td style='{}'>{}</td></tr>\n".format(cell, label, style, html_module.escape(value))
            text += "</table>\n<p>{}</p>\n".format(data["description"])
        if data["message"]:
            text += "<p>{}</p>\n</div>\n".format(data["message"])
            return text

        text += '<script src="{}"></script>\n'.format(PLOTLY_GL3D_URL)
        text += "<h3>Half-hour slots</h3>\n<div id='pv_calibration_slots' style='width:100%;height:420px;'></div>\n"
        text += "<h3>Days</h3>\n<div id='pv_calibration_days' style='width:100%;height:320px;'></div>\n"
        text += "<script>\nvar pv_calibration_slot_data = {};\nvar pv_calibration_day_data = {};\n".format(web_helper.json_for_script(data["slots"]), web_helper.json_for_script(data["days"]))
        text += """(function() {
  var s = pv_calibration_slot_data, d = pv_calibration_day_data;
  if (typeof Plotly === 'undefined') { document.getElementById('pv_calibration_slots').innerText = 'The chart library could not be loaded.'; return; }
  var fg = getComputedStyle(document.body).color || '#888';
  var axis = function(t, extra) { return Object.assign({title: {text: t, font: {color: fg}}, tickfont: {color: fg}, gridcolor: 'rgba(128,128,128,0.3)', zeroline: false}, extra || {}); };
  var hhmm = function(m) { return ('0' + Math.floor(m / 60)).slice(-2) + ':' + ('0' + (m % 60)).slice(-2); };
  var maxF = Math.max.apply(null, s.points.map(function(p) { return p[2]; }).concat([0.001]));
  var minutes = Object.keys(s.adj).map(Number).sort(function(a, b) { return a - b; });
  var shown = {}; s.evidence_minutes.forEach(function(m) { shown[m] = true; });
  var layout = function(xt) { return {paper_bgcolor: 'rgba(0,0,0,0)', plot_bgcolor: 'rgba(0,0,0,0)', margin: {l: 50, r: 10, t: 40, b: 40}, legend: {font: {color: fg}, orientation: 'h', x: 0, y: 1.02, yanchor: 'bottom'},
    xaxis: axis(xt), yaxis: axis('Actual / forecast', {range: [0, 3]})}; };
  Plotly.newPlot('pv_calibration_slots', [
    {type: 'scatter', mode: 'markers', name: 'stored days', x: s.points.map(function(p) { return p[0] / 60; }), text: s.points.map(function(p) { return hhmm(p[0]); }), y: s.points.map(function(p) { return Math.min(p[1], 3); }),
      marker: {size: s.points.map(function(p) { return 6 + 10 * p[2] / maxF; }), color: '#f5c43d', opacity: s.points.map(function(p) { return Math.max(p[3], 0.15); })}},
    {type: 'scatter', mode: 'lines', name: 'unshrunk', x: minutes.map(function(m) { return m / 60; }), y: minutes.map(function(m) { return shown[m] ? s.raw_adj[m] : null; }), line: {color: '#a8a8a7', dash: 'dot'}},
    {type: 'scatter', mode: 'lines', name: 'applied', x: minutes.map(function(m) { return m / 60; }), y: minutes.map(function(m) { return shown[m] ? s.adj[m] : null; }), line: {color: '#e90a0a', width: 3}},
    {type: 'scatter', mode: 'lines', name: 'no correction', x: [0, 24], y: [1, 1], line: {color: fg, dash: 'dash', width: 1}}
  ], (function() { var l = layout('Time of day'); var ticks = [0, 2, 4, 6, 8, 10, 12, 14, 16, 18, 20, 22, 24];
    l.xaxis = Object.assign(l.xaxis, {range: [0, 24], tickvals: ticks, ticktext: ticks.map(function(h) { return hhmm(h * 60); })}); return l; })(), {responsive: true});
  var good = d.points.filter(function(p) { return !p[3] && p[1] !== null; }), down = d.points.filter(function(p) { return p[3] && p[1] !== null; });
  var maxD = Math.max.apply(null, d.points.map(function(p) { return p[2]; }).concat([0.001]));
  var days = d.points.map(function(p) { return p[0]; });
  Plotly.newPlot('pv_calibration_days', [
    {type: 'scatter', mode: 'markers', name: 'days', x: good.map(function(p) { return p[0]; }), y: good.map(function(p) { return Math.min(p[1], 3); }), marker: {size: good.map(function(p) { return 6 + 10 * p[2] / maxD; }), color: '#f5c43d'}},
    {type: 'scatter', mode: 'markers', name: 'down days (skipped)', x: down.map(function(p) { return p[0]; }), y: down.map(function(p) { return Math.min(p[1], 3); }), marker: {size: 8, color: 'rgba(0,0,0,0)', line: {color: '#888', width: 1}}},
    {type: 'scatter', mode: 'lines', name: 'unshrunk', x: [days[0], days[days.length - 1]], y: [d.raw_total, d.raw_total], line: {color: '#a8a8a7', dash: 'dot'}},
    {type: 'scatter', mode: 'lines', name: 'applied', x: [days[0], days[days.length - 1]], y: [d.total, d.total], line: {color: '#e90a0a', width: 3}}
  ], layout('Day'), {responsive: true});
})();
</script>
"""
        small = "padding:4px 8px;border:1px solid #555;"
        text += "<table style='border-collapse:collapse;margin:8px 0 20px 0;font-size:0.9em;'>\n<tr>"
        for heading in ("Time", "Forecast kWh", "Actual kWh", "Unshrunk", "Applied", "Points"):
            text += "<th style='{}'>{}</th>".format(small, heading)
        text += "</tr>\n"
        for band in data["bands"]:
            text += "<tr><td style='{0}'>{time}</td><td style='{0}'>{forecast_kwh:.2f}</td><td style='{0}'>{actual_kwh:.2f}</td><td style='{0}'>{unshrunk:.2f}</td><td style='{0}'>{applied:.2f}</td><td style='{0}'>{points}</td></tr>\n".format(small, **band)
        text += "</table>\n</div>\n"
        return text

    def is_editable_value(self, value):
        """
        Check if a value is editable (numerical, boolean, entity strings, or list with editable items)
        """
        if isinstance(value, bool):
            return True
        if isinstance(value, (int, float)):
            return True
        if isinstance(value, str):
            return True
        if isinstance(value, list):
            # A list is editable if it contains any editable items
            return len(value) > 0 and any(self.is_editable_value(item) for item in value)
        return False

    def secret_row_attr(self, key, value, quote):
        """
        Return the data-secret attribute for a row whose value html_apps() served masked, else "".

        The page holds SECRET_MASK for a credential rather than the credential itself, so the
        browser's Edit has to fetch the real value (/apps_value) before it can offer it - this flag
        is how it knows to. mask_secret_args() replaces a secret key's whole value, list or dict
        included, so a credential container (e.g. redact_strings) is also one masked row and is
        flagged too; /apps_value refuses to hand a container back, so its Edit ends in that
        refusal rather than letting the editor overwrite the whole list with a single string.
        """
        if value == SECRET_MASK and is_secret_key(key):
            return " data-secret={}1{}".format(quote, quote)
        return ""

    async def html_apps_value(self, request):
        """
        Return the real value of one apps.yaml setting, for the /apps editor's Edit on a credential.

        html_apps() serves credentials masked, so without this Edit could only offer "xxx" - the
        user could neither see nor amend the key, and saving it back unchanged is refused. Only
        the one path asked for is returned, and only when it is a single value, so the page itself
        still never carries credentials and a whole container cannot be pulled in the clear. The
        unmasked /debug_apps download already exposes the same values behind the same access.

        The value is returned as stored, not passed through resolve_value_raw(): a credential is
        literal text, and one holding a brace is not a template to fill in.
        """
        path = request.query.get("path", "")
        if not path:
            return web.json_response({"success": False, "message": "No path given"})
        try:
            value = resolve_nested_yaml_value(self.args, path)
        except (KeyError, TypeError, ValueError, IndexError) as e:
            # IndexError: a negative index into an empty list gets past the lookup's range check
            return web.json_response({"success": False, "message": f"Path {path} not found: {str(e)}"})
        if not self.is_editable_value(value) or isinstance(value, list):
            return web.json_response({"success": False, "message": f"{path} is not a single value that can be edited here - edit apps.yaml directly"})
        return web.json_response({"success": True, "value": str(value)})

    def resolve_template(self, value):
        """
        Fill in a {template} for display. Returns the text, and the same with any credential masked:
        the template itself where that can't be filled in. Both are None when the text can't be.
        """
        # Filled in twice, as resolve_arg() does. It isn't used here as it also follows +[name], which can name a credential
        text = masked = value
        masked_args = MaskedArgs(self.base.args)
        try:
            for _repeat in range(2):
                text = text.format_map(self.base.args) if "{" in text else text
        except (ValueError, LookupError, AttributeError, TypeError):
            # Free text can hold a brace that is not a template
            return None, None
        try:
            for _repeat in range(2):
                masked = masked.format_map(masked_args) if "{" in masked else masked
        except (ValueError, LookupError, AttributeError, TypeError):
            # The mask is not the same shape as the credential, such as a list the template takes an item of
            masked = value
        return text, masked

    async def html_apps_display(self, request):
        """
        Return the HTML the /apps page would show for an edited but not yet saved value.

        The browser asks for this instead of drawing the value itself, so an edited cell gets the
        same entity link, state and "not found" styling from render_type() as a freshly loaded one.
        """
        postdata = await request.post()
        value = str(postdata.get("value", ""))
        # A list item is rendered under the name of the setting holding the list, as html_apps() does
        names = [segment for segment in parse_yaml_path(str(postdata.get("path", ""))) if not segment.startswith("[")]
        if not names:
            return web.json_response({"success": False, "message": "No path given"})
        return web.json_response({"success": True, "html": self.render_type(names[-1], value)})

    def resolve_value_raw(self, arg, value):
        """
        Return the value the classic Apps page's editor starts from: a {template} filled in, or as
        written when it names a credential, so that saving an edit cannot write the mask to apps.yaml.
        """
        if isinstance(value, str) and "{" in value:
            text, masked = self.resolve_template(value)
            # Saving an edit of the masked text would lose the credential, so that template is kept as it is
            if text is not None and text == masked:
                value = text
            return value
        elif isinstance(value, list):
            return [self.resolve_value_raw(arg, item) for item in value]
        elif isinstance(value, dict):
            return {key: self.resolve_value_raw(arg, val) for key, val in value.items()}
        else:
            return value

    async def html_apps(self, request):
        """
        Render apps.yaml as an HTML page with edit functionality
        """
        self.default_page = "./apps"
        text = self.get_header("Predbat Apps.yaml", refresh=60 * 5)

        # all_states has all the HA entities and their states
        all_states_data = self.get_state_wrapper()
        all_states = {}
        for entity in all_states_data:
            all_states[entity] = {"state": all_states_data[entity].get("state", ""), "unit_of_measurement": all_states_data[entity].get("attributes", {}).get("unit_of_measurement", "")}

        # Ensure all_states is valid and serializable
        try:
            all_states_json = json.dumps(all_states)
        except (TypeError, ValueError) as e:
            self.log(f"Error serializing all_states for web interface: {e}")
            all_states_json = "{}"

        # Add CSS styles for edit functionality and for the filter box
        text += web_helper.get_apps_css()
        text += web_helper.get_filter_css()
        text += "<body>\n"

        # JavaScript for edit functionality
        text += web_helper.get_apps_js(all_states_json)

        # JavaScript for the filter box
        text += web_helper.get_apps_filter_js()

        # Add message container
        text += '<div id="messageContainer" class="message-container"></div>\n'

        # Add save controls at the top
        text += """
<div id="saveControls" class="save-controls">
    <div class="save-status">
        <span id="changeCount">No unsaved changes</span>
    </div>
    <button id="saveAllButton" class="save-all-button" onclick="saveAllChanges()" disabled>Save All Changes</button>
    <button id="discardAllButton" class="discard-all-button" onclick="discardAllChanges()" disabled>Discard Changes</button>
</div>
"""

        # Filter box, matching the one on the Config page (issue #5210)
        text += """
<div class="filter-container">
    <label for="appsFilter"><strong>Filter settings:</strong></label>
    <input type="text" id="appsFilter" class="filter-input" placeholder="Type to filter settings..." oninput="filterApps()" />
    <button type="button" style="margin-left: 10px; padding: 8px 12px;" onclick="document.getElementById('appsFilter').value=''; filterApps();">Clear</button>
</div>
"""

        warning = ""
        if self.base.arg_errors:
            warning = "&#9888;"
        text += "{}<a href='./debug_apps'>apps.yaml</a> - has {} errors<br>\n".format(warning, len(self.base.arg_errors))
        if self.base.arg_warnings:
            text += "&#9888; apps.yaml has {} credential-like value(s) stored in plain text - consider using '!secret' to reference secrets.yaml: {}<br>\n".format(len(self.base.arg_warnings), html_module.escape(", ".join(sorted(self.base.arg_warnings))))
        text += "<table>\n"
        text += "<tr><th>Name</th><th>Value</th><th>Actions</th></tr>\n"

        # Mask once, here, through the same recursive traversal every other surface uses
        # (mask_secret_args - see utils.py). A top-level `is_secret_key(arg)` test on the loop
        # below only covers credentials whose own apps.yaml key names them: a nested one such as
        # chat.providers.openrouter.api_key or forecast_solar[0].api_key sits under a top-level
        # key that matches nothing, and render_type() recurses into it - so the value, and the
        # data-nested-original attribute built from it, both reached the browser in the clear
        # (#5053 review). Masking the structure instead of the row keeps this route honest as
        # new nested credentials appear, and deep-copies, so self.args (the live object shared
        # with self.base.args) is untouched.
        args = mask_secret_args(self.args)
        row_id = 0
        # Initialise nested values tracking and row counter
        self._nested_values = {}
        row_counter = [1000]  # Start nested rows at 1000 to avoid conflicts

        for arg in args:
            value = args[arg]
            raw_value = self.resolve_value_raw(arg, value)
            arg_errors = html_module.escape(str(self.base.arg_errors.get(arg, "")), quote=True)
            # The filter box and the editor both read the row back through data-arg-name, so an
            # apps.yaml key holding a quote must not be able to truncate the attribute
            arg_attr = html_module.escape(str(arg), quote=True)

            # Determine if this value can be edited
            # Lists should not be editable at the top level - only their individual items
            can_edit = self.is_editable_value(value) and not arg_errors and not isinstance(value, list)

            if arg_errors:
                text += '<tr id="row_{}" data-arg-name="{}" data-original-value="{}"><td bgcolor=#FF7777><span title="{}">&#9888;{}</span></td><td>{}</td><td></td></tr>\n'.format(
                    row_id, arg_attr, html_module.escape(str(raw_value)), arg_errors, arg, self.render_type(arg, value, "", row_counter)
                )
            else:
                actions_cell = ""
                if can_edit:
                    if isinstance(value, bool):
                        # For boolean values, show a toggle button
                        toggle_class = "toggle-button active" if value else "toggle-button"
                        actions_cell = f'<button class="{toggle_class}" onclick="toggleValue({row_id})" data-value="{str(value).lower()}"></button>'
                    else:
                        # For numerical values, show edit button
                        actions_cell = f'<button class="edit-button" onclick="editValue({row_id})">Edit</button>'

                text += '<tr id="row_{}" data-arg-name="{}" data-original-value="{}"{}><td>{}</td><td id="value_{}">{}</td><td>{}</td></tr>\n'.format(
                    row_id, arg_attr, html_module.escape(str(raw_value)), self.secret_row_attr(arg, value, '"'), arg, row_id, self.render_type(arg, value, "", row_counter), actions_cell
                )
            row_id += 1

        args = mask_secret_args(self.base.unmatched_args)
        for arg in args:
            value = args[arg]
            raw_value = self.resolve_value_raw(arg, value)
            text += '<tr id="row_{}" data-arg-name="{}" data-original-value="{}"><td>{}</td><td><span style="background-color:#FFAAAA">{}</span></td><td></td></tr>\n'.format(
                row_id, html_module.escape(str(arg), quote=True), html_module.escape(str(raw_value)), arg, self.render_type(arg, value, "", row_counter)
            )
            row_id += 1

        text += "</table>"

        text += "</body></html>\n"
        return web.Response(content_type="text/html", text=text)

    def _yaml_path_index(self, key, path):
        """
        Return the integer index held by a '[n]' path key, raising KeyError if it is not one
        """
        index = key[1:-1]
        if not index.isdigit():
            raise KeyError(f"Invalid list index '{key}' in path '{path}'")
        return int(index)

    def _navigate_yaml_path(self, data, keys, path):
        """
        Walk YAML data along all but the last key and return the container holding the final key
        """
        current = data
        for key in keys[:-1]:
            if key.startswith("[") and key.endswith("]"):
                # Handle numerical index in square brackets
                index = self._yaml_path_index(key, path)
                if not isinstance(current, list) or index >= len(current):
                    raise KeyError(f"Index '{index}' out of range in path '{path}'")
                current = current[index]
            else:
                current = current[self._yaml_dict_key(current, key, path)]
        return current

    def _yaml_dict_key(self, container, key, path):
        """
        Return the key a path segment names, raising KeyError if there is none. YAML reads a key
        such as 97, -10 or 14.5 as a number, while a path is text
        """
        if key in container:
            return key
        if isinstance(container, dict):
            for number_type in (int, float):
                try:
                    if number_type(key) in container:
                        return number_type(key)
                except ValueError:
                    pass
        raise KeyError(f"Key '{key}' not found in path '{path}'")

    def _yaml_path_sort_key(self, path):
        """
        Return a sort key for a path so that deeper paths and higher list indices sort last
        """
        sort_key = []
        for key in parse_yaml_path(path):
            if key.startswith("[") and key.endswith("]") and key[1:-1].isdigit():
                sort_key.append((0, int(key[1:-1]), ""))
            else:
                sort_key.append((1, 0, str(key)))
        return sort_key

    def _parse_yaml_fragment(self, text):
        """
        Parse a user supplied YAML fragment (a scalar, or a block of key: value lines) into a value
        """
        yaml = YAML()
        yaml.preserve_quotes = True
        value = yaml.load(text)
        if value is None:
            raise ValueError("value is empty")
        return value

    def _delete_nested_yaml_value(self, data, path):
        """
        Delete a nested list item or dictionary key from YAML data using a dot-notation path
        """
        keys = parse_yaml_path(path)
        current = self._navigate_yaml_path(data, keys, path)

        key = keys[-1]
        if key.startswith("[") and key.endswith("]"):
            # Handle numerical index in square brackets
            index = self._yaml_path_index(key, path)
            if not isinstance(current, list) or index >= len(current):
                raise KeyError(f"Index '{index}' out of range in path '{path}'")
            del current[index]
        elif isinstance(current, dict):
            del current[self._yaml_dict_key(current, key, path)]
        else:
            raise KeyError(f"Final key '{key}' not found in path '{path}'")

    def _add_nested_yaml_value(self, data, path, value):
        """
        Add a new list item (path ending in '[]') or dictionary key to YAML data using a dot-notation path
        """
        keys = parse_yaml_path(path)
        current = self._navigate_yaml_path(data, keys, path)

        key = keys[-1]
        if key == "[]":
            if not isinstance(current, list):
                raise KeyError(f"Path '{path}' does not refer to a list")
            current.append(value)
        elif key.startswith("[") and key.endswith("]"):
            raise KeyError(f"Cannot add at an existing list index, use [] to append in path '{path}'")
        elif not isinstance(current, dict):
            raise KeyError(f"Path '{path}' does not refer to a dictionary")
        else:
            # YAML reads a key such as -3 as a number, so a point added to a table must be one too or it can't be sorted.
            # Elsewhere a key can be a serial number, which has to stay text to keep its leading zeros
            is_table = keys[0] == "predheat" or "int_float_dict" in APPS_SCHEMA.get(keys[0], {}).get("type", "") or any(isinstance(name, int) for name in current)
            if is_table and re.fullmatch(r"-?[0-9]+", key):
                key = int(key)
            elif keys[0] == "predheat" and re.fullmatch(r"-?[0-9]+\.[0-9]+", key):
                # Predheat fails to start with one of these in its other tables
                if keys[1] != "weather_compensation":
                    raise KeyError(f"Key '{key}' must be a whole number in path '{path}'")
                key = float(key)
            if key in current or str(key) in current:
                raise KeyError(f"Key '{key}' already exists in path '{path}'")
            current[key] = value

    def _update_nested_yaml_value(self, data, path, value):
        """
        Update a nested value in YAML data using a dot-notation path
        """
        keys = parse_yaml_path(path)
        current = self._navigate_yaml_path(data, keys, path)

        # Set the final value
        key = keys[-1]
        if key.startswith("[") and key.endswith("]"):
            # Handle numerical index in square brackets
            index = self._yaml_path_index(key, path)
            if not isinstance(current, list) or index >= len(current):
                raise KeyError(f"Index '{index}' out of range in path '{path}'")
            current[index] = value
        else:
            current[self._yaml_dict_key(current, key, path)] = value

    def _validate_compare_list(self, compare_list):
        """
        Check every compare_list profile still has the unique id and non-empty name that
        compare.py indexes results by, raising ValueError if a batch has left one without.
        Uses compare.py's own rules, so the editor refuses exactly what a comparison would skip,
        and names every problem at once so they can all be fixed in one go.
        """
        _, problems = check_compare_list(compare_list)
        if problems:
            raise ValueError("; ".join(problems))

    @staticmethod
    def _setting_value_kind(arg):
        """
        Return "number" when a setting's plain values are read as numbers, "text" when only as text,
        and None when either could be meant
        """
        spec = APPS_SCHEMA.get(arg, {})
        types = set(spec.get("type", "").split("|"))
        if types <= {"string", "string_list"} and "type" in spec:
            return "text"
        if types & {"string", "string_list"}:
            return None
        if types & {"integer", "integer_list", "float", "float_list", "int_float_dict"}:
            return "number"
        if types & {"sensor", "sensor_list"} and set((spec.get("sensor_type") or "").split("|")) & {"integer", "float"}:
            return "number"
        return None

    @staticmethod
    def _yaml_text(text):
        """
        Quote text that apps.yaml would be read back from as something else, such as yes or 12:30:
        ruamel writes those bare, as they are text in YAML 1.2 but not in the YAML 1.1 Predbat reads
        """
        from ruamel.yaml.scalarstring import DoubleQuotedScalarString

        try:
            loaded = pyyaml.safe_load(text)
        except (pyyaml.YAMLError, ValueError):  # ValueError: a date that does not exist, such as 2026-02-30
            return text
        return text if isinstance(loaded, (str, dict, list)) else DoubleQuotedScalarString(text)

    async def html_apps_post(self, request):
        """
        Handle POST request for apps page - batch edit values
        """
        try:
            postdata = await request.post()
            changes_json = postdata.get("changes", "")

            if not changes_json:
                return web.json_response({"success": False, "message": "No changes provided"})

            # Parse the changes JSON
            try:
                changes = json.loads(changes_json)
            except json.JSONDecodeError:
                return web.json_response({"success": False, "message": "Invalid changes format"})

            if not changes:
                return web.json_response({"success": False, "message": "No changes to save"})

            # Read and parse the apps.yaml file using ruamel.yaml
            apps_yaml_path = "apps.yaml"
            yaml = YAML()
            yaml.preserve_quotes = True
            yaml.width = YAML_DUMP_WIDTH

            try:
                with open(apps_yaml_path, "r") as f:
                    data = yaml.load(f)
            except Exception as e:
                return web.json_response({"success": False, "message": f"Error reading apps.yaml: {str(e)}"})

            # Navigate to the predbat section
            if ROOT_YAML_KEY not in data:
                return web.json_response({"success": False, "message": "pred_bat section not found in apps.yaml"})

            # Process each change - additions and updates are applied first, then deletions, as
            # deleting a list item shifts the indices every other path was rendered against.
            # Every mutation lands on live_args, a copy of self.args, rather than self.args
            # itself - a batch that fails partway, or whose file write fails, must never leave
            # self.args (which is the same object as self.base.args) reflecting only some of it
            updated_args = []
            deleted_paths = []
            live_args = copy.deepcopy(self.args)
            for path_or_arg, change_info in changes.items():
                change_type = change_info.get("type", "numerical")
                is_nested = change_info.get("isNested", False)
                # Adds are keyed uniquely by the browser so several can target one list, so the
                # path is taken from the change itself rather than from the key
                path_or_arg = change_info.get("path", path_or_arg) if is_nested else path_or_arg

                if change_type in ("add", "delete"):
                    # Determine nesting from the parsed path itself, not the client-supplied
                    # isNested flag, so a delete posted with isNested spoofed true still cannot
                    # reach a bare top-level key
                    if len(parse_yaml_path(path_or_arg)) < 2:
                        return web.json_response({"success": False, "message": f"Only nested values can be added or deleted, not {path_or_arg}"})

                if change_type == "delete":
                    deleted_paths.append(path_or_arg)
                    continue

                new_value = change_info["newValue"]

                if change_type == "add":
                    # Added values are entered as YAML so a whole new list entry can be created at once
                    try:
                        added_value = self._parse_yaml_fragment(new_value)
                    except Exception as e:
                        return web.json_response({"success": False, "message": f"Invalid value format for {path_or_arg}: {str(e)}"})
                    try:
                        self._add_nested_yaml_value(data[ROOT_YAML_KEY], path_or_arg, added_value)
                        self._add_nested_yaml_value(live_args, path_or_arg, copy.deepcopy(added_value))
                    except (KeyError, TypeError) as e:
                        return web.json_response({"success": False, "message": f"Could not add {path_or_arg}: {str(e)}"})
                    updated_args.append(f"added {path_or_arg}")
                    continue

                # The browser takes the type from the old value, which is wrong when a rejected value is
                # corrected: a number typed over a wrong entity name must not be saved as text
                kind = self._setting_value_kind(parse_yaml_path(path_or_arg)[0])
                if change_type in ("string", "entity") and kind == "number" and re.fullmatch(r"-?([0-9]+\.?[0-9]*|\.[0-9]+)", new_value.strip()):
                    change_type = "numerical"
                elif change_type == "numerical" and kind == "text":
                    change_type = "string"

                # Convert the new value to appropriate type
                try:
                    if change_type == "boolean":
                        converted_value = new_value.lower() == "true"
                    elif change_type == "string" or change_type == "entity":
                        # Keep as string (includes entity IDs)
                        converted_value = new_value
                    else:
                        # Try to convert to int first, then float (numerical values)
                        if "." in new_value:
                            converted_value = float(new_value)
                        else:
                            converted_value = int(new_value)
                except ValueError:
                    return web.json_response({"success": False, "message": f"Invalid value format for {path_or_arg}: {new_value}"})

                # The /apps page serves credentials masked as SECRET_MASK (see html_apps), so the
                # browser's data-original-value for a secret row is the mask, not the credential.
                # Saving such a row unchanged would write "xxx" over a live key and destroy it -
                # the same read-modify-write trap find_redacted_secret_overwrite() already refuses
                # on the model's write path (chat_tools.py). Refuse it here too rather than trusting
                # the page not to offer the edit, so the guard holds for any future surface (#5053
                # review). A deliberate change to a real new value is unaffected.
                secret_path = any(is_secret_key(segment) for segment in parse_yaml_path(path_or_arg) if not segment.startswith("["))
                if converted_value == SECRET_MASK and secret_path:
                    return web.json_response({"success": False, "message": f"Refusing to overwrite the credential {path_or_arg} with the redaction placeholder '{SECRET_MASK}' - edit it in apps.yaml or secrets.yaml directly"})

                # Update the value in the YAML data
                yaml_value = self._yaml_text(converted_value) if isinstance(converted_value, str) else converted_value
                if is_nested:
                    # Handle nested paths like "battery_charge_low.normal"
                    try:
                        self._update_nested_yaml_value(data[ROOT_YAML_KEY], path_or_arg, yaml_value)
                        self._update_nested_yaml_value(live_args, path_or_arg, converted_value)
                        updated_args.append(f"{path_or_arg}={converted_value}")
                    except (KeyError, TypeError) as e:
                        return web.json_response({"success": False, "message": f"Path {path_or_arg} not found or invalid: {str(e)}"})
                else:
                    # Handle top-level arguments
                    if path_or_arg in data[ROOT_YAML_KEY]:
                        data[ROOT_YAML_KEY][path_or_arg] = yaml_value
                        live_args[path_or_arg] = converted_value
                        updated_args.append(f"{path_or_arg}={converted_value}")
                    else:
                        return web.json_response({"success": False, "message": f"Argument {path_or_arg} not found in apps.yaml"})

            # Deletions run last, deepest path and highest list index first, so that one deletion
            # never shifts the index another one still refers to
            for path in sorted(deleted_paths, key=self._yaml_path_sort_key, reverse=True):
                try:
                    self._delete_nested_yaml_value(data[ROOT_YAML_KEY], path)
                    self._delete_nested_yaml_value(live_args, path)
                except (KeyError, TypeError) as e:
                    return web.json_response({"success": False, "message": f"Could not delete {path}: {str(e)}"})
                updated_args.append(f"deleted {path}")

            # Compare profiles are indexed by id elsewhere (e.g. compare.py), so a batch that
            # leaves one without an id or name, or with a duplicate id, must be refused
            try:
                self._validate_compare_list(data[ROOT_YAML_KEY].get("compare_list"))
            except ValueError as e:
                return web.json_response({"success": False, "message": str(e)})

            # Write back to the file, preserving comments and formatting
            try:
                stream = StringIO()
                yaml.dump(data, stream)
                write_apps_yaml(stream.getvalue())

                # Only now that the whole batch has validated and the file write has succeeded is
                # the live config published - in place, so self.args (the same object as
                # self.base.args) never reflects a partially applied batch
                self.args.clear()
                self.args.update(live_args)
                # What was wrong with these settings is checked again on the restart, so don't show it beside the new value
                changed = {parse_yaml_path(change.get("path") or key)[0] for key, change in changes.items()}
                self.base.arg_errors = {arg: message for arg, message in self.base.arg_errors.items() if arg not in changed}
                # A credential value or the redact_strings/redact_strings_labelled denylists
                # themselves can change in this batch, so log()'s cached redaction pattern
                # (log_secrets.py, held on self.base - the PredBat instance, not this web component)
                # must be rebuilt on next use, or a newly added/changed secret keeps leaking into
                # the log under the stale pattern until the restart below completes (GH#4770 review).
                self.base._invalidate_log_secret_pattern()

                change_count = len(updated_args)
                self.log(f"Batch updated {change_count} arguments in apps.yaml: {', '.join(updated_args)}")

                return web.json_response({"success": True, "message": f"Successfully saved {change_count} changes to apps.yaml. Predbat will restart to apply changes."})

            except Exception as e:
                return web.json_response({"success": False, "message": f"Error writing to apps.yaml: {str(e)}"})

        except ImportError:
            return web.json_response({"success": False, "message": "ruamel.yaml library not available, update Predbat app first."})
        except Exception as e:
            return web.json_response({"success": False, "message": f"Unexpected error: {str(e)}"})

    def html_config_item_text(self, entity):
        text = ""
        text += "<table>\n"
        text += "<tr><th></th><th>Name</th><th>Entity</th><th>Type</th><th>Current</th><th>Default</th></tr>\n"
        found = False
        for item in self.base.CONFIG_ITEMS:
            if self.base.user_config_item_enabled(item) and item.get("entity") == entity:
                value = item.get("value", "")
                if value is None:
                    value = item.get("default", "")
                friendly = item.get("friendly_name", "")
                itemtype = item.get("type", "")
                default = item.get("default", "")
                icon = self.icon2html(item.get("icon", ""))
                unit = self.base.convert_currency_unit(item.get("unit", ""))
                text += "<tr><td>{}</td><td>{}</td><td>{}</td><td>{}</td>".format(icon, friendly, entity, itemtype)
                if value == default:
                    text += '<td class="cfg_default">{} {}</td><td>{} {}</td>\n'.format(value, unit, default, unit)
                else:
                    text += '<td class="cfg_modified">{} {}</td><td>{} {}</td>\n'.format(value, unit, default, unit)
                text += "</tr>\n"
                found = True
        text += "</table>\n"
        if found:
            return text
        else:
            return None

    async def html_config(self, request):
        """
        Return the Predbat config as an HTML page
        """

        self.default_page = "./config"
        text = self.get_header("Predbat Config", refresh=60)
        text += "<body>\n"
        text += web_helper.get_html_config_css()

        text += """
        <div class="filter-container">
            <label for="configFilter"><strong>Filter settings:</strong></label>
            <input type="text" id="configFilter" class="filter-input" placeholder="Type to filter settings..." oninput="filterConfig()" />
            <button type="button" style="margin-left: 10px; padding: 8px 12px;" onclick="document.getElementById('configFilter').value=''; filterConfig();">Clear</button>
        </div>
        """
        text += '<form class="form-inline" action="./config" method="post" enctype="multipart/form-data" id="configform">\n'
        text += '<table id="configTable">\n'
        text += "<tr><th></th><th>Name</th><th>Entity</th><th>Type</th><th>Current</th><th>Default</th><th>Select</th></tr>\n"

        input_number = """
            <input type="number" id="{}" name="{}" value="{}" min="{}" max="{}" step="{}" onchange="javascript: this.form.submit();">
            """

        for item in self.base.CONFIG_ITEMS:
            if self.base.user_config_item_enabled(item):
                value = item.get("value", "")
                if value is None:
                    value = item.get("default", "")
                entity = item.get("entity")
                if not entity:
                    continue
                friendly = item.get("friendly_name", "")
                itemtype = item.get("type", "")
                default = item.get("default", "")
                useid = entity.replace(".", "__")
                unit = self.base.convert_currency_unit(item.get("unit", ""))
                icon = self.icon2html(item.get("icon", ""))

                if itemtype in ["input_number", "number"] and item.get("step", 1) == 1 and isinstance(value, float) and value.is_integer():
                    value = int(value)

                text += '<tr><td>{}</td><td><a href="./entity?entity_id={}">{}</a></td><td>{}</td><td>{}</td>'.format(icon, entity, friendly, entity, itemtype)
                if value == default:
                    text += '<td class="cfg_default">{} {}</td><td>{} {}</td>\n'.format(value, unit, default, unit)
                else:
                    text += '<td class="cfg_modified">{} {}</td><td>{} {}</td>\n'.format(value, unit, default, unit)

                if itemtype == "switch":
                    toggle_class = "toggle-switch active" if value else "toggle-switch"
                    text += f'<td><form style="display: inline;" method="post" action="./config">'
                    text += f'<button class="{toggle_class}" type="button" onclick="toggleSwitch(this, \'{useid}\')"></button>'
                    text += f"</form></td>\n"
                elif itemtype in ["input_number", "number"]:
                    input_number_with_save = input_number.replace('onchange="javascript: this.form.submit();"', 'onchange="saveFilterValue(); this.form.submit();"')
                    text += '<td><form style="display: inline;" method="post" action="./config">'
                    text += "{}\n".format(input_number_with_save.format(useid, useid, value, item.get("min", 0), item.get("max", 100), item.get("step", 1)))
                    text += f"</form></td>\n"
                elif itemtype == "select":
                    options = item.get("options", [])
                    if value not in options:
                        options.append(value)
                    text += f'<td><form style="display: inline;" method="post" action="./config">'
                    text += '<select name="{}" id="{}" onchange="saveFilterValue(); this.form.submit();">'.format(useid, useid)
                    for option in options:
                        selected = option == value
                        option_label = option if option else "None"
                        text += '<option value="{}" label="{}" {}>{}</option>'.format(option, option_label, "selected" if selected else "", option)
                    text += "</select>\n"
                    text += f"</form></td>\n"
                else:
                    text += "<td>{}</td>\n".format(value)

                text += "</tr>\n"

        text += "</table>"
        text += "</form>"
        text += "</body></html>\n"
        return web.Response(content_type="text/html", text=text)

    async def html_compare_post(self, request):
        """
        Handle post request for html compare
        """
        postdata = await request.post()
        for pitem in postdata:
            if pitem == "run":
                self.log("Starting compare from web page")
                service_data = {}
                service_data["domain"] = "switch"
                service_data["service"] = "turn_on"
                service_data["service_data"] = {"entity_id": "switch.{}_compare_active".format(self.prefix)}
                await self.base.trigger_callback(service_data)

        return await self.html_compare(request)

    def to_pounds(self, cost):
        """
        Convert cost to pounds
        """
        res = ""
        if cost:
            # Convert cost into pounds in format
            res = self.currency_symbols[0] + "{:.2f}".format(cost / 100.0)
            # Pad with leading spaces to align to 6 characters
            res = res.rjust(6)
            # Convert space to &nbsp;
            res = res.replace(" ", "&nbsp;")

        return res

    def get_compare_data(self):
        """Return tariff comparison results and history for the modern interface."""
        actual = history_attribute(self.get_history_wrapper(self.prefix + ".cost_yesterday", 28, required=False), daily=True, offset_days=-1, pounds=True)
        if self.base.num_cars > 0:
            car = history_attribute(self.get_history_wrapper(self.prefix + ".cost_yesterday_car", 28, required=False), daily=True, offset_days=-1, pounds=True)
            actual_no_car = self.subtract_daily(actual, car)
        else:
            actual_no_car = {}

        # Same entries, with the same string ids, as the comparison itself ran on (#5472)
        compare_list, problems = check_compare_list(self.get_arg("compare_list", []))
        tariffs = []
        failed_run = False
        for configured in compare_list:
            tariff_id = configured["id"]
            result = self.base.comparison.get_comparison(tariff_id) if self.base.comparison else {}
            metric_history = {}
            cost_at_1am = {}
            entity_id = result.get("entity_id")
            # Published without figures: the comparison ran, but this tariff failed
            failed_run = failed_run or bool(entity_id and "metric" not in result)
            if entity_id:
                entity_history = self.get_history_wrapper(entity_id, 28, required=False)
                metric_history = history_attribute(entity_history, state_key="metric", attributes=True, daily=True, pounds=True)
                cost_at_1am = self.history_daily_at_hour(entity_history)

            date = result.get("date", "")
            try:
                stamp = datetime.strptime(date, "%Y-%m-%d %H:%M:%S").strftime(TIME_FORMAT_DAILY)
                metric_history[stamp] = dp2(result.get("metric", 0) / 100)
            except (ValueError, TypeError):
                pass

            average, average_days = self.average_cost_window(cost_at_1am, 7)
            rolling = {key: dp2(value / 100) for key, value in self.rolling_7d_average(cost_at_1am).items()}
            tariffs.append(
                {
                    "id": tariff_id,
                    "name": configured["name"],
                    "date": date,
                    "true_cost": dp2(result["metric"] / 100) if "metric" in result else None,
                    "cost": dp2(result["cost"] / 100) if "cost" in result else None,
                    "cost10": dp2(result["cost10"] / 100) if "cost10" in result else None,
                    "average7": dp2(average / 100) if average is not None else None,
                    "average_days": average_days,
                    "export_kwh": result.get("export_kwh"),
                    "import_kwh": result.get("import_kwh"),
                    "soc": result.get("soc"),
                    "final_iboost": result.get("final_iboost"),
                    "final_carbon_g": result.get("final_carbon_g"),
                    "best": result.get("best", False),
                    "existing": result.get("existing_tariff", False),
                    "history": metric_history,
                    "rolling7": rolling,
                    "plan": result.get("raw"),
                }
            )

        return {
            "active": self.get_arg("compare_active", False),
            "configured": bool(tariffs),
            # A failed tariff has no date, but it and its history are still shown when every tariff failed
            "ready": failed_run or any(tariff["date"] for tariff in tariffs),
            "generated_at": self.now_utc.strftime(TIME_FORMAT),
            "currency_symbol": self.currency_symbols[0],
            "currency_code": self.currency_code,
            "show_iboost": self.base.iboost_enable,
            "show_carbon": self.base.carbon_enable,
            "actual": actual,
            "actual_no_car": actual_no_car,
            "tariffs": tariffs,
            "problems": problems,
        }

    async def html_api_compare(self, request):
        """Return tariff comparison data as JSON."""
        return web.json_response(self.get_compare_data())

    async def html_compare(self, request):
        """
        Return the Predbat compare page as an HTML page
        """
        self.default_page = "./compare"

        text = self.get_header("Predbat Compare", refresh=5 * 60)

        text += "<body>\n"

        text += "<style>\n"
        text += "body.dark-mode .comparison-table font { color: #000; }\n"
        text += "</style>\n"

        text += '<form class="form-inline" action="./compare" method="post" enctype="multipart/form-data" id="compareform">\n'
        active = self.get_arg("compare_active", False)

        if not active:
            text += '<button type="submit" form="compareform" value="run">Compare now</button>\n'
        else:
            text += '<button type="submit" form="compareform" value="run" disabled>Running..</button>\n'

        text += '<input type="hidden" name="run" value="run">\n'
        text += "</form>"

        text += "<table class='comparison-table'>\n"
        text += "<tr><th>ID</th><th>Name</th><th>Date</th><th>True cost</th><th>Cost</th><th>Cost 10%</th><th>7d avg</th><th>Export</th><th>Import</th><th>Final SoC</th>"
        if self.base.iboost_enable:
            text += "<th>Iboost</th>"
        if self.base.carbon_enable:
            text += "<th>Carbon</th>"
        text += "<th>Result</th>\n"

        """
        Update the history data
        """
        cost_yesterday_hist = history_attribute(self.get_history_wrapper(self.prefix + ".cost_yesterday", 28, required=False), daily=True, offset_days=-1, pounds=True)
        if self.base.num_cars > 0:
            cost_yesterday_car_hist = history_attribute(self.get_history_wrapper(self.prefix + ".cost_yesterday_car", 28, required=False), daily=True, offset_days=-1, pounds=True)
            cost_yesterday_no_car = self.subtract_daily(cost_yesterday_hist, cost_yesterday_car_hist)
        else:
            cost_yesterday_no_car = cost_yesterday_hist

        # Same entries, with the same string ids, as the comparison itself ran on (#5472)
        configured_compare_list = self.get_arg("compare_list", [])
        compare_list, compare_problems = check_compare_list(configured_compare_list)
        compare_hist = {}
        for item in compare_list:
            id = item.get("id", None)
            if id and self.base.comparison:
                compare_hist[id] = {}
                result = self.base.comparison.get_comparison(id)
                # entity_id is absent when compare declined to publish the tariff, which it does for an id
                # with no characters usable in a Home Assistant entity id and for the second of two ids
                # that slug alike (GH#5133) - there is then no sensor to read history from, so the tariff
                # charts with today's figures only. get_comparison() always returns a dict, never None
                entity_id = result.get("entity_id", "")
                if entity_id:
                    entity_hist = self.get_history_wrapper(entity_id, 28, required=False)
                    compare_hist[id]["cost"] = history_attribute(entity_hist, daily=True, pounds=True)
                    compare_hist[id]["metric"] = history_attribute(entity_hist, state_key="metric", attributes=True, daily=True, pounds=True)
                    compare_hist[id]["cost_1am"] = self.history_daily_at_hour(entity_hist)

        for compare in compare_list:
            name = compare.get("name", "")
            id = compare.get("id", "")

            if self.base.comparison:
                result = self.base.comparison.get_comparison(id)
            else:
                result = {}

            cost = result.get("cost", "")
            cost10 = result.get("cost10", "")
            metric = result.get("metric", "")
            export = result.get("export_kwh", "")
            imported = result.get("import_kwh", "")
            soc = result.get("soc", "")
            final_iboost = result.get("final_iboost", "")
            final_carbon_g = result.get("final_carbon_g", "")
            date = result.get("date", "")
            best = result.get("best", False)
            existing_tariff = result.get("existing_tariff", False)

            try:
                date_timestamp = datetime.strptime(date, "%Y-%m-%d %H:%M:%S")
                stamp = date_timestamp.strftime(TIME_FORMAT_DAILY)
            except (ValueError, TypeError):
                stamp = None

            # Save current datapoint for today
            if stamp and (id in compare_hist):
                if "metric" not in compare_hist[id]:
                    compare_hist[id]["metric"] = {}
                    compare_hist[id]["cost"] = {}
                compare_hist[id]["metric"][stamp] = dp2(metric / 100)
                compare_hist[id]["cost"][stamp] = dp2(cost / 100.0)

            selected = '<font style="background-color:#FFaaaa;>"> Best </font>' if best else ""
            if existing_tariff:
                selected += '<font style="background-color:#aaFFaa;"> Existing </font>'

            metric_str = self.to_pounds(metric)
            cost_str = self.to_pounds(cost)
            cost10_str = self.to_pounds(cost10)
            cost_1am = compare_hist.get(id, {}).get("cost_1am", {})
            avg7, avg7_count = self.average_cost_window(cost_1am, 7)
            if avg7 is not None:
                avg7_pounds = self.currency_symbols[0] + "{:.2f}".format(avg7 / 100.0)
                avg7_str = "{}&nbsp;({}d)".format(avg7_pounds, avg7_count)
            else:
                avg7_str = ""

            text += "<tr><td><a href='#heading-{}'>{}</a></td><td>{}</td><td>{}</td><td>{}</td><td>{}</td><td>{}</td><td>{}</td><td>{}</td><td>{}</td><td>{}</td>".format(id, id, name, date, metric_str, cost_str, cost10_str, avg7_str, export, imported, soc)
            if self.base.iboost_enable:
                text += "<td>{}</td>".format(final_iboost)
            if self.base.carbon_enable:
                text += "<td>{}</td>".format(final_carbon_g)
            text += "<td>{}</td></tr>\n".format(selected)

        text += "</table>\n"

        # The comparison only logs skipped entries when it runs, so say why a configured tariff is missing here
        for problem in compare_problems:
            text += "<p><b>Skipped:</b> {} - fix it in apps.yaml</p>\n".format(html_module.escape(problem))

        # Charts
        text += '<div id="chart"></div>'
        series_data = []
        for compare in compare_list:
            name = compare.get("name", "")
            id = compare.get("id", "")
            series_data.append({"name": name, "data": compare_hist.get(id, {}).get("metric", {}), "chart_type": "bar"})
        series_data.append({"name": "Actual", "data": cost_yesterday_hist, "chart_type": "line", "stroke_width": "2"})
        if self.base.num_cars > 0:
            series_data.append({"name": "Actual (no car)", "data": cost_yesterday_no_car, "chart_type": "line", "stroke_width": "2"})

        now_str = self.now_utc.strftime(TIME_FORMAT)

        if compare_hist:
            text += self.render_chart(series_data, self.currency_symbols[0], "Tariff Comparison - True cost", now_str, daily_chart=False)
        elif not configured_compare_list:
            text += '<br><h2>No tariffs configured yet - see <a href="https://springfall2008.github.io/batpred/compare/" target="_blank" rel="noopener noreferrer">Comparing Energy Tariffs</a> for how to add some to apps.yaml</h2><br>'
        elif compare_list:
            text += "<br><h2>Loading chart (please wait)...</h2><br>"

        # 7-day rolling average chart
        text += '<div id="chart7d"></div>'
        series_7d = []
        for compare in compare_list:
            name = compare.get("name", "")
            id = compare.get("id", "")
            rolling_pence = self.rolling_7d_average(compare_hist.get(id, {}).get("cost_1am", {}))
            # cost_1am is stored in pence; convert to pounds to match the chart axis
            rolling = {k: dp2(v / 100) for k, v in rolling_pence.items()}
            if rolling:
                series_7d.append({"name": name, "data": rolling, "chart_type": "line", "stroke_width": "2"})
        if series_7d:
            text += self.render_chart(series_7d, self.currency_symbols[0], "Tariff Comparison - 7 day rolling average", now_str, tagname="chart7d", daily_chart=False)
        elif not compare_list:
            pass  # Already explained above, by "No tariffs configured" or the skipped entries
        else:
            text += "<br><h2>7 day rolling average chart loading (please wait)...</h2><br>"

        # HTML Plans
        for compare in compare_list:
            name = compare.get("name", "")
            id = compare.get("id", "")
            if self.base.comparison:
                result = self.base.comparison.get_comparison(id)
            else:
                result = {}

            html = result.get("html", "")

            text += "<br>\n"
            text += "<h2 id='heading-{}'>{}</h2>\n".format(id, name)
            if html:
                text += html
            else:
                text += "<br><p>No data yet....</p>"

        text += "</body></html>\n"
        return web.Response(content_type="text/html", text=text)

    async def html_apps_editor(self, request):
        """
        Return the apps.yaml editor as an HTML page
        """
        self.default_page = "./apps_editor"
        text = self.get_header("Predbat Apps.yaml Editor", refresh=0, codemirror=True)

        # Get success/error messages from URL parameters
        args = request.query
        success_message = urllib.parse.unquote(args.get("success", ""))
        error_message = urllib.parse.unquote(args.get("error", ""))

        # Try to read the current apps.yaml file
        apps_yaml_content = ""
        file_error = ""

        try:
            # apps.yaml will always live in the current directory of the script
            apps_yaml_path = "apps.yaml"
            if apps_yaml_path:
                with open(apps_yaml_path, "r") as f:
                    apps_yaml_content = f.read()
                self.log(f"Successfully loaded apps.yaml from {apps_yaml_path}")
            else:
                file_error = f"Could not find apps.yaml file."

        except Exception as e:
            file_error = f"Error reading apps.yaml: {str(e)}"

        # Calculate MD5 checksum of the content for external change detection
        file_checksum = hashlib.md5(apps_yaml_content.encode("utf-8")).hexdigest() if apps_yaml_content else ""

        text += web_helper.get_editor_css()
        text += """

<div class="editor-container">
    <div class="editor-header">
        <h2>Apps.yaml Editor</h2>
        <div id="lintStatus" style="margin-top: 8px;"></div>
"""

        text += f"""
    </div>

    <form id="editorForm" class="editor-form" method="post" action="./apps_editor" data-file-checksum="{file_checksum}">
        <!-- We use a regular textarea that CodeMirror will replace -->
        <textarea class="editor-textarea" name="apps_content" id="appsContent" placeholder="Loading apps.yaml content...">"""

        # Escape the content for HTML

        text += html_module.escape(apps_yaml_content)

        text += """</textarea>

        <div class="editor-controls">
            <button type="submit" class="save-button" id="saveButton" title="Click to save changes">Save</button>
            <button type="button" class="revert-button" id="revertButton" title="Discard changes and reload from disk">Revert</button>
            <span id="saveStatus"></span>
        </div>
    </form>

    <div id="messageContainer">"""

        # Show success message if present
        if success_message:
            text += f'<div class="message success" style="display: block;">{html_module.escape(success_message)}</div>'

        # Show error message if present (from URL or file reading)
        display_error = error_message or file_error
        if display_error:
            text += f'<div class="message error" style="display: block;">{html_module.escape(display_error)}</div>'

        text += """
    </div>
</div>"""
        text += web_helper.get_editor_js()
        text += """
</div>"""

        return web.Response(content_type="text/html", text=text)

    async def html_apps_editor_checksum(self, request):
        """
        Return the current checksum and content of apps.yaml for external change detection
        """
        try:
            apps_yaml_path = "apps.yaml"
            with open(apps_yaml_path, "r") as f:
                content = f.read()
            checksum = hashlib.md5(content.encode("utf-8")).hexdigest()
            return web.json_response({"checksum": checksum, "content": content})
        except Exception as e:
            return web.json_response({"error": str(e)}, status=500)

    def apps_string_details(self, arg, value):
        """
        Return what a string in apps.yaml stands for: the value a {template} resolves to, and the live
        state of the entity it names. Both the classic and the modern Apps page show this.
        """
        details = {}
        masked = value
        if "{" in value:
            value, masked = self.resolve_template(value)
            if value is None:
                return {"missing": True}
            details["resolved"] = masked
        # Only a setting that can be a sensor names an entity: gateway_mqtt_host = "mqtt.predbat.com" does not
        types = APPS_SCHEMA.get(arg, {}).get("type", "")
        if arg == "service" or not re.match(r"^[a-zA-Z_]+\.\S+", value) or (types and not any(item.startswith("sensor") for item in types.split("|"))):
            return details
        entity_id, _, attribute = value.partition("$")
        state = self.get_state_wrapper(entity_id=entity_id, attribute=attribute or None, default=None)
        details["entity_id"] = masked.partition("$")[0]
        if masked != value:
            # The name holds a credential, so it is masked and there is nothing to link to
            details["hidden"] = True
        if state is None:
            details["missing"] = True
        else:
            details["state"] = str(state)
            details["unit"] = "" if attribute else str(self.get_state_wrapper(entity_id=entity_id, attribute="unit_of_measurement", default="") or "")
        return details

    def apps_node(self, arg, value, path):
        """
        Describe one apps.yaml setting, and everything nested in it, for the modern Apps page. The
        paths are the ones html_apps_post() takes.
        """
        if isinstance(value, dict):
            return {"path": path, "type": "dict", "children": [dict(self.apps_node(key, item, f"{path}.{key}"), key=str(key)) for key, item in value.items()]}
        if isinstance(value, list):
            return {"path": path, "type": "list", "children": [self.apps_node(arg, item, f"{path}[{index}]") for index, item in enumerate(value)]}
        if isinstance(value, bool):
            return {"path": path, "type": "boolean", "value": value}
        if isinstance(value, (int, float)) and math.isfinite(value):
            return {"path": path, "type": "number", "value": value}
        if value is None and path.endswith("]"):
            # A blank list item, or a re: pattern that matched nothing, can be filled in without losing its place
            return {"path": path, "type": "string", "value": ""}
        if not isinstance(value, str):
            return {"path": path, "type": "other", "value": str(value)}
        if value == SECRET_MASK and is_secret_key(arg):
            return {"path": path, "type": "string", "value": value, "secret": True}
        return dict(self.apps_string_details(arg, value), path=path, type="string", value=value)

    async def html_api_apps(self, request):
        """Return the live apps.yaml settings, credentials masked, for the modern Apps page."""
        return web.json_response(
            {
                "settings": [dict(self.apps_node(arg, value, str(arg)), key=str(arg)) for arg, value in mask_secret_args(self.args).items()],
                "unmatched": [dict(self.apps_node(arg, value, str(arg)), key=str(arg)) for arg, value in mask_secret_args(self.base.unmatched_args).items()],
                "errors": {str(arg): str(message) for arg, message in dict(self.base.arg_errors).items()},
                "plain_text_secrets": sorted(str(arg) for arg in self.base.arg_warnings),
            }
        )

    async def html_api_apps_schema(self, request):
        """Return JSON Schema used by the modern apps.yaml editor."""
        return web.json_response(build_apps_json_schema())

    async def html_api_apps_yaml(self, request):
        """Return the unmasked apps.yaml content for editing."""
        try:
            with open("apps.yaml", "r") as handle:
                content = handle.read()
            checksum = hashlib.md5(content.encode("utf-8")).hexdigest()
            return web.json_response({"content": content, "checksum": checksum})
        except OSError as error:
            return web.json_response({"error": str(error)}, status=500)

    async def html_api_apps_yaml_post(self, request):
        """Save apps.yaml after checking it has not changed on disk."""
        try:
            payload = await request.json()
            content = payload.get("content")
            if not isinstance(content, str):
                return web.json_response({"error": "No content provided to save"}, status=400)

            with open("apps.yaml", "r") as handle:
                current = handle.read()
            checksum = hashlib.md5(current.encode("utf-8")).hexdigest()
            if payload.get("checksum") != checksum:
                return web.json_response({"error": "apps.yaml changed on disk; reload before saving"}, status=409)

            content = content.replace("\r\n", "\n").replace("\r", "\n")
            write_apps_yaml(content)
            saved_checksum = hashlib.md5(content.encode("utf-8")).hexdigest()
            self.log("Apps.yaml successfully saved to apps.yaml; backup created at apps.yaml.backup")
            return web.json_response({"saved": True, "checksum": saved_checksum})
        except (OSError, ValueError, json.JSONDecodeError) as error:
            self.log("ERROR: Failed to save apps.yaml: {}".format(error))
            return web.json_response({"error": str(error)}, status=500)

    async def html_apps_editor_post(self, request):
        """
        Handle POST request for apps.yaml editor - save the file
        """
        try:
            postdata = await request.post()
            apps_content = postdata.get("apps_content", None)
            if apps_content is None:
                raise web.HTTPFound("./apps_editor?error=" + urllib.parse.quote("No content provided to save"))

            # Remove dos line endings
            apps_content = apps_content.replace("\r\n", "\n").replace("\r", "\n")

            write_apps_yaml(apps_content)
            self.log("Apps.yaml successfully saved to apps.yaml; backup created at apps.yaml.backup")

            # Redirect back to editor with success message
            success_message = "Apps.yaml saved successfully. Backup created at apps.yaml.backup."
            encoded_message = urllib.parse.quote(success_message)
            raise web.HTTPFound(f"./apps_editor?success={encoded_message}")

        except web.HTTPFound:
            raise  # Re-raise HTTP redirects
        except Exception as e:
            error_msg = f"Failed to save apps.yaml: {str(e)}"
            self.log(f"ERROR: {error_msg}")
            encoded_error = urllib.parse.quote(error_msg)
            raise web.HTTPFound(f"./apps_editor?error={encoded_error}")

    async def html_default(self, request):
        """
        Open the modern interface, or the classic one if this browser chose it from the modern menu.

        The page chooses, not the server, as the choice is kept in the browser. An installation without
        the modern interface's files always opens the classic one.
        """
        destination = json.dumps(self.default_page).replace("<", "\\u003c")
        modern_available = json.dumps(self.modern_ui_file("predbat_ui.html") is not None)
        text = """<!doctype html><html><head><title>Predbat</title></head><body>
<script>
const key = 'predbat-interface:' + location.pathname;
let classic = new URLSearchParams(location.search).get('ui') === 'classic';
try {
    if (classic) localStorage.setItem(key, 'classic');
    classic = localStorage.getItem(key) === 'classic';
} catch {}
location.replace(MODERN_AVAILABLE && !classic ? './ui/' : DESTINATION);
</script>
<a href="./dash">Open Predbat</a></body></html>""".replace("MODERN_AVAILABLE", modern_available).replace("DESTINATION", destination)
        return web.Response(text=text, content_type="text/html", headers={"Cache-Control": "no-store"})

    def get_grid_power_icon(self):
        """
        Returns a visual indicator showing if the grid is importing or exporting power
        """
        if not self.base.dashboard_index:
            return ""

        power = self.base.grid_power
        if power >= 10:
            icon_text = "transmission-tower-export"
        elif power <= -10:
            icon_text = "transmission-tower-import"
        else:
            icon_text = "transmission-tower-outline"

        text = '<span class="mdi mdi-{}"></span>'.format(icon_text)
        text += str(dp0(power)) + " W"

        return text

    def get_battery_power_icon(self):
        """
        Returns a visual indicator showing if the battery is charging or discharging
        """
        if not self.base.dashboard_index:
            return ""

        power = self.base.battery_power
        if power >= 10:
            icon_text = "battery-arrow-down"
        elif power <= -10:
            icon_text = "battery-arrow-up"
        else:
            icon_text = "battery-outline"

        text = '<span class="mdi mdi-{}"></span>'.format(icon_text)
        text += str(dp0(power)) + " W"

        return text

    def get_pv_power_icon(self):
        """
        Returns a visual indicator showing if the PV is producing power
        """
        if not self.base.dashboard_index:
            return ""

        power = self.base.pv_power
        if power > 0:
            icon_text = "solar-power"
        else:
            icon_text = "solar-power-outline"

        text = '<span class="mdi mdi-{}"></span>'.format(icon_text)
        text += str(dp0(power)) + " W"

        return text

    def get_battery_status_icon(self):
        """
        Returns a visual indicator showing if the battery is charging or exporting
        """
        if not self.base.dashboard_index:
            return '<span class="mdi mdi-battery-sync"></span>'

        soc_now = self.get_state_wrapper(self.prefix + ".soc_kw", attribute="soc_now", default=None)
        soc_max = self.get_state_wrapper(self.prefix + ".soc_kw", attribute="soc_max", default=None)
        if soc_now is None or not soc_max:
            return '<span class="mdi mdi-battery-sync"></span>'

        percent = calc_percent_limit(soc_now, soc_max)
        percent_rounded_to_nearest_10 = round(float(percent) / 10) * 10
        is_charging = self.get_state_wrapper("binary_sensor." + self.prefix + "_charging", default="off") == "on"
        is_exporting = self.get_state_wrapper("binary_sensor." + self.prefix + "_exporting", default="off") == "on"
        if is_charging:
            if percent_rounded_to_nearest_10 == 0:
                icon_text = "battery-charging-outline"
            else:
                icon_text = "battery-charging-{}".format(percent_rounded_to_nearest_10)
        else:
            if percent_rounded_to_nearest_10 == 0:
                icon_text = "battery-outline"
            elif percent_rounded_to_nearest_10 == 100:
                icon_text = "battery"
            else:
                icon_text = "battery-{}".format(percent_rounded_to_nearest_10)

        text = '<span class="mdi mdi-{}"></span>'.format(icon_text)
        text += str(dp2(percent)) + "%"

        if is_exporting:
            # Colour the export icon by which kind of export is running - both look identical otherwise, so
            # freeze export (PV surplus only) reads as if stored capacity were being sold (#5125). An
            # unrecognised/absent mode keeps the original uncoloured icon.
            export_status = self.get_state_wrapper("binary_sensor." + self.prefix + "_exporting", attribute="export_status", default=EXPORT_STATUS_NONE)
            if export_status == EXPORT_STATUS_TARGET:
                export_class = " export-active"
                export_title = "Active export - discharging stored battery capacity to the grid"
            elif export_status == EXPORT_STATUS_FREEZE:
                export_class = " export-freeze"
                export_title = "Freeze export - exporting solar surplus only, stored battery capacity is held"
            else:
                export_class = ""
                export_title = "Exporting"
            text += '<span class="mdi mdi-transmission-tower-export{}" title="{}"></span>'.format(export_class, export_title)
        return text

    async def html_api_login(self, request):
        try:
            data = await request.json()
        except Exception:
            return web.json_response({"error": "Invalid JSON body"}, status=400)

        token = data.get("token")
        redirect_url = data.get("redirect", "/")

        if not token:
            return web.json_response({"error": "Missing 'token'"}, status=400)

        # Extract domain from Host header
        host = request.headers.get("Host", "")
        domain = host.split(":")[0]  # Remove port if present

        if not domain:
            return web.json_response({"error": "Could not determine request domain"}, status=400)

        response = web.HTTPFound(location=redirect_url)
        response.set_cookie(name="access-token", value=token, path="/", domain=domain, secure=True, httponly=True, samesite="Lax", max_age=60 * 60 * 24 * 7)  # 7 days

        return response

    def _parse_override_times(self, time_str):
        """
        Split a comma-separated override time string into individual values.
        """
        if not time_str:
            return []
        return [item.strip() for item in time_str.split(",") if item.strip()]

    async def html_rate_override(self, request):
        """
        Handle POST request for rate overrides
        """
        try:
            # Parse form data
            data = await request.post()
            time_str = data.get("time")
            action = data.get("action")
            rate = data.get("rate")

            try:
                rate = float(rate)
            except (TypeError, ValueError):
                rate = math.nan
            rate_valid = math.isfinite(rate)
            if not rate_valid:
                rate = 0.0

            # Log the override request
            self.log(f"Rate override requested: {action} at {time_str} value {rate}")

            # Validate inputs
            if not time_str or not action:
                self.log("ERROR: Missing required parameters for override")
                return web.json_response({"success": False, "message": "Missing required parameters"}, status=400)

            # Clear actions look up the stored value, so only Set needs a number. 0 is a real rate, never a fallback
            if action.startswith("Set") and not rate_valid:
                self.log("ERROR: Missing or invalid value for override")
                return web.json_response({"success": False, "message": "Enter a valid number"}, status=400)

            now_utc = self.now_utc
            override_time = get_override_time_from_string(now_utc, time_str, self.plan_interval_minutes)

            minutes_from_now = (override_time - now_utc).total_seconds() / 60
            if minutes_from_now >= MANUAL_RATE_MAX_MINUTES:
                max_hours = MANUAL_RATE_MAX_MINUTES // 60
                return web.json_response({"success": False, "message": f"Override time must be within {max_hours} hours from now."}, status=400)

            # Calculate minutes from midnight for looking up existing rates
            minutes_from_midnight = int((override_time - self.midnight_utc).total_seconds() / 60)

            selection_option = "{}={}".format(override_time.strftime("%a %H:%M"), rate)

            # For clear operations, we need to use the actual stored rate value, not the passed rate
            if action == "Clear Import":
                manual_import_rates = self.base.manual_rates("manual_import_rates", update=False)
                actual_rate = manual_import_rates.get(minutes_from_midnight, rate)
                clear_option = "[{}={}]".format(override_time.strftime("%a %H:%M"), actual_rate)
                await self.base.async_manual_select("manual_import_rates", clear_option)
            elif action == "Set Import":
                item = self.base.config_index.get("manual_import_value", {})
                await self.set_state_external(item.get("entity", None), rate)
                await self.base.async_manual_select("manual_import_rates", selection_option)
            elif action == "Clear Export":
                manual_export_rates = self.base.manual_rates("manual_export_rates", update=False)
                actual_rate = manual_export_rates.get(minutes_from_midnight, rate)
                clear_option = "[{}={}]".format(override_time.strftime("%a %H:%M"), actual_rate)
                await self.base.async_manual_select("manual_export_rates", clear_option)
            elif action == "Set Export":
                item = self.base.config_index.get("manual_export_value", {})
                await self.set_state_external(item.get("entity", None), rate)
                await self.base.async_manual_select("manual_export_rates", selection_option)
            elif action == "Set Load":
                item = self.base.config_index.get("manual_load_value", {})
                await self.set_state_external(item.get("entity", None), rate)
                await self.base.async_manual_select("manual_load_adjust", selection_option)
            elif action == "Clear Load":
                manual_load_adjust = self.base.manual_rates("manual_load_adjust", update=False)
                actual_rate = manual_load_adjust.get(minutes_from_midnight, rate)
                clear_option = "[{}={}]".format(override_time.strftime("%a %H:%M"), actual_rate)
                await self.base.async_manual_select("manual_load_adjust", clear_option)
            elif action == "Set SOC":
                item = self.base.config_index.get("manual_soc_value", {})
                await self.set_state_external(item.get("entity", None), rate)
                await self.base.async_manual_select("manual_soc", selection_option)
            elif action == "Clear SOC":
                manual_soc = self.base.manual_rates("manual_soc", update=False)
                actual_rate = manual_soc.get(minutes_from_midnight, rate)
                clear_option = "[{}={}]".format(override_time.strftime("%a %H:%M"), actual_rate)
                await self.base.async_manual_select("manual_soc", clear_option)
            elif action == "Set SOC Max":
                item = self.base.config_index.get("manual_soc_max_value", {})
                await self.set_state_external(item.get("entity", None), rate)
                await self.base.async_manual_select("manual_soc_max", selection_option)
            elif action == "Clear SOC Max":
                manual_soc_max = self.base.manual_rates("manual_soc_max", update=False)
                actual_rate = manual_soc_max.get(minutes_from_midnight, rate)
                clear_option = "[{}={}]".format(override_time.strftime("%a %H:%M"), actual_rate)
                await self.base.async_manual_select("manual_soc_max", clear_option)
            else:
                self.log("ERROR: Unknown action for rate override")
                return web.json_response({"success": False, "message": "Unknown action"}, status=400)

            # Return html plan again
            self.log("Rate override processed successfully")
            return web.json_response({"success": True}, status=200)

        except Exception as e:
            self.log(f"ERROR: Failed to process rate override: {str(e)}")
            return web.json_response({"success": False, "message": str(e)}, status=500)

    async def html_plan_override(self, request):
        """
        Handle POST request for plan overrides
        """
        try:
            # Parse form data
            data = await request.post()
            time_str = data.get("time")
            action = data.get("action")

            # Log the override request
            self.log(f"Plan override requested: {action} at {time_str}")

            # Validate inputs
            if not time_str or not action:
                return web.json_response({"success": False, "message": "Missing required parameters"}, status=400)

            time_values = self._parse_override_times(time_str)
            if not time_values:
                return web.json_response({"success": False, "message": "Invalid time format"}, status=400)

            action_selects = {
                "Manual Demand": "manual_demand",
                "Manual Charge": "manual_charge",
                "Manual Export": "manual_export",
                "Manual Freeze Charge": "manual_freeze_charge",
                "Manual Freeze Export": "manual_freeze_export",
            }
            if action != "Clear" and action not in action_selects:
                return web.json_response({"success": False, "message": "Unknown action"}, status=400)

            # Validate every slot before applying any, so one bad slot can't leave a batch half-applied
            now_utc = self.now_utc
            override_times = []
            for time_value in time_values:
                override_time = get_override_time_from_string(now_utc, time_value, self.plan_interval_minutes)
                if not override_time:
                    return web.json_response({"success": False, "message": "Invalid time format"}, status=400)

                minutes_from_now = (override_time - now_utc).total_seconds() / 60
                if minutes_from_now >= MANUAL_TIME_MAX_MINUTES:
                    max_hours = MANUAL_TIME_MAX_MINUTES // 60
                    return web.json_response({"success": False, "message": f"Override time must be within {max_hours} hours from now."}, status=400)
                override_times.append(override_time)

            # All the slots in one call, so Predbat can't re-plan with only part of a batch
            slots = ",".join(override_time.strftime("%a %H:%M") for override_time in override_times)
            if action == "Clear":
                # Selecting demand removes the slots from every other dropdown first
                await self.base.async_manual_select("manual_demand", slots)
                await self.base.async_manual_select("manual_demand", "[" + slots + "]")
            else:
                await self.base.async_manual_select(action_selects[action], slots)

            # Return html plan again
            return web.json_response({"success": True}, status=200)

        except Exception as e:
            self.log(f"ERROR: Failed to process plan override: {str(e)}")
            return web.json_response({"success": False, "message": str(e)}, status=500)

    def count_entities_matching_filter(self, event_filter):
        """
        Count the number of entities that match the given event filter pattern
        """
        count = 0
        try:
            # Get all entities from Home Assistant
            all_entities = self.get_state_wrapper()
            if all_entities:
                for entity_id in all_entities.keys():
                    if event_filter in entity_id:
                        count += 1
        except Exception as e:
            self.log(f"Error counting entities for filter '{event_filter}': {e}")
        return count

    def get_entities_matching_filter(self, event_filter):
        """
        Get a list of entities that match the given event filter pattern.
        Returns a list of dicts with entity_id, state, unit_of_measurement, and friendly_name.
        Sorted by entity_id.
        """
        entities = []
        try:
            # Get all entities from Home Assistant
            all_entities = self.get_state_wrapper()
            if all_entities:
                for entity_id in all_entities.keys():
                    if event_filter in entity_id:
                        entity_data = all_entities[entity_id]
                        state = entity_data.get("state", "")
                        attributes = entity_data.get("attributes", {})
                        unit_of_measurement = attributes.get("unit_of_measurement", "")
                        friendly_name = attributes.get("friendly_name", entity_id)

                        entities.append({"entity_id": entity_id, "state": str(state), "unit_of_measurement": str(unit_of_measurement) if unit_of_measurement else "", "friendly_name": friendly_name})

                # Sort by entity_id
                entities.sort(key=lambda x: x["entity_id"])
        except Exception as e:
            self.log(f"Error getting entities for filter '{event_filter}': {e}")

        return entities

    async def html_component_entities(self, request):
        """
        API endpoint to return entities matching a filter as JSON
        """
        try:
            args = request.query
            event_filter = args.get("filter", "")

            if not event_filter:
                return web.json_response({"entities": []}, status=200)

            entities = self.get_entities_matching_filter(event_filter)
            return web.json_response({"entities": entities}, status=200)

        except Exception as e:
            self.log(f"Error in html_component_entities: {e}")
            return web.json_response({"error": str(e)}, status=500)

    def _coordinator(self):
        """Return the discovery coordinator, or None when there is no component registry."""
        components = getattr(self.base, "components", None)
        return getattr(components, "coordinator", None) if components else None

    async def html_api_discovery(self, request):
        """Return the redacted discovery catalogue, or raw values when explicitly requested."""
        coordinator = self._coordinator()
        if coordinator is None:
            return web.json_response({"error": "The discovery catalogue is not available yet."}, status=503)

        raw = str(request.query.get("raw", "")).lower() in ("1", "true", "yes", "on")
        try:
            return web.json_response(coordinator.catalogue_raw() if raw else coordinator.catalogue())
        except Exception as e:
            self.log("Warn: Web: failed to read the discovery catalogue: {}".format(e))
            return web.json_response({"error": "Unable to read the discovery catalogue."}, status=500)

    def _discovery_value_html(self, value):
        """Render one catalogue value - a scalar, a list or a nested container - as HTML.

        Deliberately generic: it renders whatever shape it is handed rather than knowing the
        catalogue's fields. The catalogue is designed to grow, and a renderer written against a
        fixed field list would silently omit anything added later - which is precisely the kind of
        gap an observe-only release exists to catch. Every value is escaped: info strings come from
        third-party vendor APIs, not from Predbat.
        """
        if isinstance(value, dict):
            return self._discovery_fields_html(value)
        if isinstance(value, list):
            if not value:
                return "<span class='discovery-token'>none</span>"
            if all(not isinstance(item, (dict, list)) for item in value):
                return " ".join("<span class='discovery-token'>{}</span>".format(html_module.escape(str(item))) for item in value)
            return "".join("<div class='discovery-nested'>{}</div>".format(self._discovery_value_html(item)) for item in value)
        return "<span class='discovery-token'>{}</span>".format(html_module.escape(str(value)))

    def _discovery_fields_html(self, mapping, skip=()):
        """Render a mapping as labelled rows, recursing into whatever it nests."""
        text = ""
        for key in mapping:
            if key in skip:
                continue
            value = mapping[key]
            label = html_module.escape(str(key))
            nested = isinstance(value, dict) and value
            nested = nested or (isinstance(value, list) and value and any(isinstance(item, (dict, list)) for item in value))
            if nested:
                text += "<div class='discovery-field'><span class='discovery-key'>{}</span>:</div>\n".format(label)
                text += "<div class='discovery-nested'>{}</div>\n".format(self._discovery_value_html(value))
            else:
                text += "<div class='discovery-field'><span class='discovery-key'>{}</span>: {}</div>\n".format(label, self._discovery_value_html(value))
        return text

    def _discovery_record_html(self, record):
        """Render one catalogue record as a card, titled by its device_id and reporting source."""
        text = "<div class='discovery-card'>\n"
        text += "<div class='discovery-card-title'>{}".format(html_module.escape(str(record.get("device_id", "(no device_id)"))))
        source = record.get("source")
        if source:
            text += "<span class='discovery-source'>{}</span>".format(html_module.escape(str(source)))
        text += "</div>\n"
        # entities is much the largest container on a real inverter - collapsed so one record does
        # not push every other section off the screen.
        entities = record.get("entities")
        text += self._discovery_fields_html(record, skip=("device_id", "source", "entities"))
        if entities:
            text += "<details><summary>{} entities</summary><div class='discovery-nested'>{}</div></details>\n".format(len(entities), self._discovery_fields_html(entities))
        text += "</div>\n"
        return text

    def _discovery_document_html(self, catalogue):
        """Render the whole catalogue as the YAML a bug report would carry, for copying out."""
        try:
            stream = StringIO()
            YAML().dump(json.loads(json.dumps(catalogue, default=str)), stream)
            body = stream.getvalue()
        except Exception as e:
            self.log("Warn: Web: could not render the discovery document as YAML: {}".format(e))
            body = json.dumps(catalogue, indent=2, default=str)
        return "<details><summary>Full document</summary><pre class='discovery-raw'>{}</pre></details>\n".format(html_module.escape(body))

    async def html_discovery(self, request):
        """
        Return the discovery catalogue as an HTML page

        The published catalogue by default - what a debug dump would carry, email addresses scrubbed -
        with ?raw=1 for the view with email addresses left in. Identifiers are published in both.
        Reads the coordinator directly rather than parsing sensor.predbat_discovery's attributes
        back out: that entity deliberately carries only a summary, and the coordinator is the
        better coupling anyway (see Coordinator.publish()).
        """
        raw = str(request.query.get("raw", "")).lower() in ("1", "true", "yes", "on")
        self.default_page = "./discovery"
        text = self.get_header("Predbat Discovery", refresh=60)
        text += "<body>\n"
        text += web_helper.get_discovery_css()
        text += "<h2>Discovery Catalogue</h2>\n"

        coordinator = self._coordinator()
        catalogue = None
        if coordinator is not None:
            try:
                catalogue = coordinator.catalogue_raw() if raw else coordinator.catalogue()
            except Exception as e:
                self.log("Warn: Web: failed to read the discovery catalogue: {}".format(e))

        if catalogue is None:
            text += "<div class='discovery-empty'>The discovery catalogue is not available - no component coordinator is running yet.</div>\n"
            text += "</body></html>\n"
            return web.Response(content_type="text/html", text=text)

        # Any list at the top level is a section of records, so a section added to the catalogue
        # later appears here without this page being taught about it.
        meta_keys = ("schema_version", "generated", "components", "observations")
        sections = [key for key, value in catalogue.items() if key not in meta_keys and isinstance(value, list)]

        text += "<div class='discovery-bar'>\n"
        text += "<div class='discovery-counts'>\n"
        text += "<span class='discovery-count'>schema {}</span>\n".format(html_module.escape(str(catalogue.get("schema_version", "?"))))
        text += "<span class='discovery-count'>generated {}</span>\n".format(html_module.escape(str(catalogue.get("generated", "?"))))
        for section in sections:
            text += "<span class='discovery-count'>{} {}</span>\n".format(len(catalogue[section]), html_module.escape(section))
        text += "</div>\n"
        if raw:
            text += "<a class='discovery-toggle' href='./discovery'>Show redacted</a>\n"
        else:
            text += "<a class='discovery-toggle' href='./discovery?raw=1'>Show raw values</a>\n"
        text += "</div>\n"

        if raw:
            text += "<div class='discovery-warning'><strong>Raw view.</strong> Email addresses are shown unredacted - this view is <strong>not safe to share</strong>. Use the default view for anything you post in a bug report.</div>\n"

        conflicts = catalogue.get("observations", {}).get("conflicts", [])
        if conflicts:
            text += "<div class='discovery-conflicts'>\n"
            text += "<strong>{} conflict(s)</strong> - two components describing the same hardware, or competing for the same slot.\n".format(len(conflicts))
            for conflict in conflicts:
                text += "<div class='discovery-nested'>{}</div>\n".format(self._discovery_fields_html(conflict))
            text += "</div>\n"
        else:
            text += "<div class='discovery-clear'>No conflicts - no two components are describing the same hardware.</div>\n"

        components = catalogue.get("components", {})
        if components:
            text += "<h3>Components</h3>\n"
            text += "<div class='discovery-grid'>\n"
            for name in sorted(components):
                text += "<div class='discovery-card'>\n"
                text += "<div class='discovery-card-title'>{}</div>\n".format(html_module.escape(str(name)))
                text += self._discovery_fields_html(components[name] if isinstance(components[name], dict) else {"status": components[name]})
                text += "</div>\n"
            text += "</div>\n"

        for section in sections:
            records = catalogue[section]
            if not records:
                continue
            text += "<h3>{} <span class='discovery-count'>{}</span></h3>\n".format(html_module.escape(section.title()), len(records))
            text += "<div class='discovery-grid'>\n"
            for record in records:
                text += self._discovery_record_html(record if isinstance(record, dict) else {"device_id": record})
            text += "</div>\n"

        text += self._discovery_document_html(catalogue)
        text += "</body></html>\n"
        return web.Response(content_type="text/html", text=text)

    async def html_api_components(self, request):
        """Return component status and display-safe configuration as JSON."""
        from components import COMPONENT_LIST

        active_components = set(self.base.components.get_active())
        # Discovery status per component: the ones listed here get the Discovery line and info button
        discovery_status = self._discovery_status_map()
        result = []

        for component_name in self.base.components.get_all():
            component_info = COMPONENT_LIST.get(component_name, {})
            is_active = component_name in active_components
            is_alive = self.base.components.is_alive(component_name)
            load_error = self.base.components.load_error(component_name)
            status = "error" if load_error or (is_active and not is_alive) else "active" if is_active else "disabled"
            event_filter = component_info.get("event_filter", "")
            settings = []

            for arg_info in component_info.get("args", {}).values():
                config_key = arg_info.get("config", "")
                if not config_key:
                    continue
                value = self.get_arg(config_key, arg_info.get("default", ""), indirect=False)
                if arg_info.get("secret"):
                    value = "Configured" if value else "Not set"
                elif isinstance(value, (dict, list)):
                    value = "Configured" if value else "Not set"
                elif value is None or value == "":
                    value = "Not set"
                else:
                    # A setting can refer to a credential by name
                    value = redact_log_line(str(value), self.base._log_secret_pattern())
                settings.append({"name": config_key, "required": bool(arg_info.get("required")), "value": value})

            result.append(
                {
                    "id": component_name,
                    "name": component_info.get("name", component_name),
                    "status": status,
                    "can_restart": bool(component_info.get("can_restart", True)) and (is_active or bool(load_error)),
                    "last_updated": format_time_ago(self.base.components.last_updated_time(component_name)),
                    "error": load_error,
                    "error_count": self.base.components.get_error_count(component_name),
                    "entity_count": self.count_entities_matching_filter(event_filter) if event_filter else None,
                    "event_filter": event_filter or None,
                    "settings": settings,
                    "discovery": self._discovery_status_text(discovery_status[component_name]) if component_name in discovery_status else None,
                }
            )

        order = {"error": 0, "active": 1, "disabled": 2}
        result.sort(key=lambda component: (order[component["status"]], component["name"].lower()))
        return web.json_response({"components": result})

    async def html_api_config(self, request):
        """Return enabled Home Assistant configuration controls as JSON."""
        items = []
        schema = build_apps_json_schema()["$defs"]["predbatApp"]["properties"]
        for item in self.base.CONFIG_ITEMS:
            if not self.base.user_config_item_enabled(item) or not item.get("entity"):
                continue
            value = item.get("value")
            if value is None:
                value = item.get("default", "")
            options = list(item.get("options", []))
            if item.get("type") == "select" and value not in options:
                options.append(value)
            friendly_name = item.get("friendly_name", "")
            description = schema.get(item.get("name", ""), {}).get("description", "")
            if not description or description == friendly_name:
                if item.get("type") == "switch":
                    description = f"Turns {friendly_name.lower()} on or off."
                elif item.get("type") in ["input_number", "number"]:
                    description = f"Sets {friendly_name.lower()} between {item.get('min', 0)} and {item.get('max', 100)}."
                elif item.get("type") == "select":
                    description = f"Selects the value used for {friendly_name.lower()}."
                else:
                    description = f"Shows the current value of {friendly_name.lower()}."
            items.append(
                {
                    "name": item.get("name", ""),
                    "friendly_name": friendly_name,
                    "description": description,
                    "entity": item["entity"],
                    "type": item.get("type", ""),
                    "value": value,
                    "default": item.get("default", ""),
                    "unit": self.base.convert_currency_unit(item.get("unit", "")),
                    "min": item.get("min"),
                    "max": item.get("max"),
                    "step": item.get("step"),
                    "options": options,
                }
            )
        return web.json_response({"items": items, "errors": dict(self.base.arg_errors)})

    def _discovery_status_map(self):
        """The catalogue's per-component status map, or {} when there is no catalogue to read."""
        coordinator = self._coordinator()
        if coordinator is None:
            return {}
        try:
            return coordinator.catalogue().get("components", {})
        except Exception as e:
            self.log("Warn: Web: failed to read the discovery catalogue: {}".format(e))
            return {}

    def _discovery_status_text(self, status):
        """One component's status-map entry in words: what it reported, or why it has nothing to show."""
        if status.get("status") != "ok":
            return DISCOVERY_STATUS_TEXT.get(status.get("status"), str(status.get("status")))
        counts = status.get("counts") or {}
        parts = ["{} {}".format(count, section[:-1] if count == 1 and section.endswith("s") else section) for section, count in counts.items()]
        return ", ".join(parts) if parts else "nothing reported"

    def _discovery_chips_html(self, items, off=()):
        """Render values as chips, struck through for any in `off`. Values are escaped."""
        return "".join("<span class='discovery-chip{}'>{}</span>".format(" discovery-chip-off" if item in off else "", html_module.escape(str(item))) for item in items)

    def _discovery_glance_value_html(self, value):
        """Render one summary value: a list as chips, a mapping as labelled rows, anything else as plain text."""
        if isinstance(value, dict):
            return self._discovery_fields_html(value)
        if isinstance(value, list):
            if all(not isinstance(item, (dict, list)) for item in value):
                return self._discovery_chips_html(value)
            return self._discovery_value_html(value)
        return html_module.escape(str(value))

    def _discovery_glance_rows(self, record):
        """Return one record's at-a-glance summary as (label, value, off) rows: what it is, how big it is, and what it does.

        Built by rule from the record's own shape, never from a list of field names, so a field a
        reporter adds later appears here with no change to this page. Identity containers come
        first (serial, account ids, model, firmware), then the record's own top-level facts and
        lists (type, composition, functions, flags), then its sizes and the rest of the summary
        containers in DISCOVERY_GLANCE_CONTAINERS order, then any container this page has never
        been told about, and finally "Predbat controls": the entities it can write to. Labels are
        field names with underscores as spaces, unescaped; values are as reported. `off` is None
        except on the capabilities row, where it lists the capabilities reported false, so a
        renderer can draw them struck through. Shared by the classic pop-up and /api/components/discovery.
        """
        placed = set(DISCOVERY_GLANCE_CONTAINERS) | set(DISCOVERY_FOLDED_CONTAINERS)
        identity = ("hardware_ids", "account_ids", "info")
        rows = []

        def label(key):
            """A field name as a label: underscores become spaces, and the name is otherwise as reported."""
            return str(key).replace("_", " ")

        def add_container(container):
            """Add one summary row per key of a mapping-valued container."""
            for key, value in container.items():
                rows.append((label(key), value, None))

        for name in identity:
            if isinstance(record.get(name), dict):
                add_container(record[name])
        for key, value in record.items():
            if key in ("device_id", "source") or key in placed or isinstance(value, dict):
                continue
            rows.append((label(key), value, None))
        for name in DISCOVERY_GLANCE_CONTAINERS:
            value = record.get(name)
            if name in identity or not isinstance(value, dict):
                continue
            if name == "capabilities":
                rows.append((label(name), [label(key) for key in value], [label(key) for key, flag in value.items() if not flag]))
            else:
                add_container(value)
        for key, value in record.items():
            if key not in placed and isinstance(value, dict):
                add_container(value)
        entities = record.get("entities")
        if isinstance(entities, dict):
            controls = [label(key) for key, descriptor in entities.items() if isinstance(descriptor, dict) and descriptor.get("access") == "rw"]
            if controls:
                rows.append(("Predbat controls", controls, None))
        return rows

    def _discovery_glance_html(self, record):
        """Render one record's at-a-glance summary (see _discovery_glance_rows) as a table; labels and values are escaped."""
        text = "<table class='discovery-glance'>\n"
        for label, value, off in self._discovery_glance_rows(record):
            rendered = self._discovery_chips_html(value, off=set(off)) if off is not None else self._discovery_glance_value_html(value)
            text += "<tr><td>{}</td><td>{}</td></tr>\n".format(html_module.escape(label), rendered)
        text += "</table>\n"
        return text

    def _discovery_component_meta(self, catalogue, name):
        """The pop-up's status line for one component: when and what it reported, or why it has nothing to show."""
        status = catalogue.get("components", {}).get(name)
        if status is None:
            return "This component has no discovery reporter."
        if status.get("status") != "ok":
            return DISCOVERY_STATUS_SENTENCE.get(status.get("status"), "This component's discovery status is {}.".format(status.get("status")))
        meta = []
        reported_at = status.get("reported_at")
        if reported_at:
            try:
                meta.append("Reported {}".format(format_time_ago(datetime.fromisoformat(reported_at)).lower()))
            except (TypeError, ValueError):
                meta.append("Reported {}".format(reported_at))
        if "automatic" in status:
            meta.append("automatic: {}".format("yes" if status["automatic"] else "no"))
        meta.append(self._discovery_status_text(status))
        return " · ".join(meta)

    def _discovery_component_records(self, catalogue, name):
        """Every record the named component reported, as (section, record) with the section in the singular."""
        meta_keys = ("schema_version", "generated", "components", "observations")
        found = []
        for section, records in catalogue.items():
            if section in meta_keys or not isinstance(records, list):
                continue
            for record in records:
                if isinstance(record, dict) and record.get("source") == name:
                    found.append((section[:-1] if section.endswith("s") else section, record))
        return found

    def _discovery_component_html(self, catalogue, name):
        """Render the Components page pop-up body for one component: its status, then each record it reported.

        Each record gets the at-a-glance summary, with the full record (entities included) folded
        beneath it. Reads the published catalogue, so this shows what a debug dump would carry.
        """
        from components import COMPONENT_LIST

        display_name = COMPONENT_LIST.get(name, {}).get("name", name)
        text = "<h2 class='discovery-modal-title'>{} · discovery</h2>\n".format(html_module.escape(str(display_name)))
        text += "<div class='discovery-meta'>{}</div>\n".format(html_module.escape(self._discovery_component_meta(catalogue, name)))

        for section, record in self._discovery_component_records(catalogue, name):
            text += "<div class='discovery-card'>\n"
            text += "<div class='discovery-card-title'>{}<span class='discovery-source'>{}</span></div>\n".format(html_module.escape(str(record.get("device_id", "(no device_id)"))), html_module.escape(section))
            text += self._discovery_glance_html(record)
            text += "<details><summary>Full record</summary>\n{}</details>\n".format(self._discovery_record_html(record))
            text += "</div>\n"

        text += "<p><a href='./discovery'>Open the full discovery page &rarr;</a></p>\n"
        return text

    async def html_component_discovery(self, request):
        """Return one component's discovery info as an HTML fragment, for the Components page pop-up."""
        name = str(request.query.get("name", ""))
        coordinator = self._coordinator()
        catalogue = None
        if coordinator is not None:
            try:
                catalogue = coordinator.catalogue()
            except Exception as e:
                self.log("Warn: Web: failed to read the discovery catalogue: {}".format(e))
        if catalogue is None:
            return web.Response(content_type="text/html", text="<div class='discovery-empty'>Discovery is not available - no component coordinator is running yet.</div>\n")
        return web.Response(content_type="text/html", text=self._discovery_component_html(catalogue, name))

    async def html_api_component_discovery(self, request):
        """Return one component's discovery info as JSON, for the new interface's Components page pop-up.

        Carries the same content as html_component_discovery: the status line, then per record its
        glance rows (see _discovery_glance_rows) and the full record. Reads the redacted catalogue.
        """
        from components import COMPONENT_LIST

        name = str(request.query.get("name", ""))
        coordinator = self._coordinator()
        catalogue = None
        if coordinator is not None:
            try:
                catalogue = coordinator.catalogue()
            except Exception as e:
                self.log("Warn: Web: failed to read the discovery catalogue: {}".format(e))
        if catalogue is None:
            return web.json_response({"error": "Discovery is not available - no component coordinator is running yet."}, status=503)
        records = [
            {
                "device_id": str(record.get("device_id", "(no device_id)")),
                "section": section,
                "glance": [{"label": label, "value": value, "off": off} for label, value, off in self._discovery_glance_rows(record)],
                "record": record,
            }
            for section, record in self._discovery_component_records(catalogue, name)
        ]
        return web.json_response(
            {"name": name, "display_name": COMPONENT_LIST.get(name, {}).get("name", name), "meta": self._discovery_component_meta(catalogue, name), "records": records},
            dumps=lambda data: json.dumps(data, default=str),
        )

    async def html_components(self, request):
        """
        Return the Components view as an HTML page showing status of all components
        """
        self.default_page = "./components"
        text = self.get_header("Predbat Components", refresh=60)
        text += "<body>\n"
        text += web_helper.get_components_css()
        text += web_helper.get_entity_modal_css()
        text += web_helper.get_component_edit_modal_css()
        text += web_helper.get_entity_modal_js()
        text += web_helper.get_component_edit_modal_js()
        text += web_helper.get_discovery_css()
        text += web_helper.get_discovery_modal_js()

        # Discovery status per component: the ones listed here get an info button (see html_component_discovery)
        discovery_status = self._discovery_status_map()

        # Get all component information
        all_components = self.base.components.get_all()
        active_components = self.base.components.get_active()

        # Count components by status
        error_components = []
        active_healthy_components = []
        disabled_components = []

        for component_name in all_components:
            is_alive = self.base.components.is_alive(component_name)
            is_active = component_name in active_components

            if (is_active and not is_alive) or self.base.components.load_error(component_name):
                error_components.append(component_name)
            elif is_active and is_alive:
                active_healthy_components.append(component_name)
            else:
                disabled_components.append(component_name)

        # Add heading with checkbox and totals on the same line
        text += "<div style='display: flex; flex-wrap: wrap; align-items: center; gap: 8px 0; margin-bottom: 15px;'>\n"
        text += "<h2 style='margin: 0; margin-right: 20px;'>Component Status</h2>\n"
        text += "<label style='cursor: pointer; margin-right: 20px; white-space: nowrap;'>\n"
        text += "<input type='checkbox' id='showDisabledCheckbox' onclick='toggleDisabledComponents()' style='margin-right: 8px;'>\n"
        text += "Show disabled components\n"
        text += "</label>\n"
        text += "<div style='white-space: nowrap;'>\n"
        text += f"<span style='color: #d32f2f; font-weight: bold;'>{len(error_components)} Error</span> | \n"
        text += f"<span style='color: #4CAF50; font-weight: bold;'>{len(active_healthy_components)} Active</span> | \n"
        text += f"<span style='color: #666; font-weight: bold;'>{len(disabled_components)} Disabled</span>\n"
        text += "</div>\n"
        text += "</div>\n"

        text += "<div class='components-grid'>\n"

        # Sort components: errors first, then active, then disabled
        sorted_components = error_components + active_healthy_components + disabled_components

        for component_name in sorted_components:
            from components import COMPONENT_LIST

            component_info = COMPONENT_LIST.get(component_name, {})
            is_alive = self.base.components.is_alive(component_name)
            can_restart = self.base.components.can_restart(component_name)
            is_active = component_name in active_components
            # Configured but failed to import or construct: inactive, yet shown as an error
            load_error = self.base.components.load_error(component_name)

            # Get last updated time
            last_updated_time = self.base.components.last_updated_time(component_name)
            time_ago_text = format_time_ago(last_updated_time)

            # Create component card
            if load_error:
                # Not "inactive" as well: that rule would paint over the error border
                card_class = "error"
            elif is_active and not is_alive:
                card_class = "active error"
            elif is_active:
                card_class = "active"
            else:
                card_class = "inactive"

            # Add data-disabled attribute for filtering
            disabled_attr = 'data-disabled="true"' if not (is_active or load_error) else 'data-disabled="false"'

            text += f'<div class="component-card {card_class}" {disabled_attr}>\n'
            text += f'<div class="component-header">\n'
            text += f'<h3>{component_info.get("name", component_name)}</h3>\n'

            # Status indicator
            if is_active and is_alive:
                text += '<span class="status-indicator status-healthy">●</span><span class="status-text">Active</span>\n'
            elif (is_active and not is_alive) or load_error:
                text += '<span class="status-indicator status-error">●</span><span class="status-text">Error</span>\n'
            else:
                text += '<span class="status-indicator status-inactive">●</span><span class="status-text">Disabled</span>\n'

            # Add restart button for active and failed components
            if (is_active or load_error) and can_restart:
                text += f'<button class="restart-button" onclick="restartComponent(\'{component_name}\')" title="Restart this component">Restart</button>\n'

            # Add edit button for all components
            text += f'<button class="edit-button" onclick="showComponentEditModal(\'{component_name}\')" title="Edit component configuration">&#9998;</button>\n'

            # Add a discovery info button for every component the catalogue has a status for
            if component_name in discovery_status:
                text += f'<button class="info-button" onclick="showDiscoveryModal(\'{component_name}\')" title="Show what this component discovered">&#9432;</button>\n'

            text += f"</div>\n"

            # Component details
            text += f'<div class="component-details">\n'

            # Add last updated time
            text += f'<p><strong>Last Updated:</strong> <span class="last-updated-time">{time_ago_text}</span></p>\n'

            # Say why a component could not be initialised
            if load_error:
                text += f'<p><strong>Error:</strong> <span class="error-count-high">{html_module.escape(load_error)}</span></p>\n'

            # Add error count
            error_count = self.base.components.get_error_count(component_name)
            if error_count is not None:
                error_class = "error-count-high" if error_count > 0 else "error-count-none"
                text += f'<p><strong>Error Count:</strong> <span class="{error_class}">{error_count}</span></p>\n'

            # Summarise what the component discovered; the summary opens the same pop-up as the info button
            if component_name in discovery_status:
                discovery_text = html_module.escape(self._discovery_status_text(discovery_status[component_name]))
                text += f'<p><strong>Discovery:</strong> <span class="discovery-summary-link" onclick="showDiscoveryModal(\'{component_name}\')">{discovery_text}</span></p>\n'

            # Show args and their current values
            args_info = component_info.get("args", {})
            if args_info:
                text += f'<div class="component-args">\n'
                text += f"<h4>Configuration:</h4>\n"
                text += f'<table class="args-table">\n'
                text += f"<tr><th>Setting</th><th>Required</th><th>Current Value</th></tr>\n"

                for arg_name, arg_info in args_info.items():
                    required = arg_info.get("required", False)
                    config_key = arg_info.get("config", "")
                    default = arg_info.get("default", "")

                    # Get current value
                    current_value = self.get_arg(config_key, default, indirect=False)

                    if isinstance(current_value, (dict, list)):
                        current_value = "{...}"

                    # Hide sensitive values
                    display_value = current_value
                    if any(sensitive in arg_name.lower() for sensitive in ["password", "key", "secret", "token"]):
                        if current_value:
                            display_value = "***configured***"
                        else:
                            display_value = "***not set***"
                    elif current_value is None:
                        display_value = "Not set"
                    elif current_value == "":
                        display_value = "Empty"
                    else:
                        # A setting can refer to a credential by name
                        display_value = redact_log_line(str(current_value), self.base._log_secret_pattern())

                    required_text = "Yes" if required else "No"
                    text += f'<tr class="{"required-arg" if required else "optional-arg"}">\n'
                    text += f"<td>{config_key}</td>\n"
                    text += f"<td>{required_text}</td>\n"
                    text += f"<td>{html_module.escape(display_value)}</td>\n"
                    text += f"</tr>\n"

                text += f"</table>\n"
                text += f"</div>\n"

            # Event filter info - count matching entities
            event_filter = component_info.get("event_filter", "")
            if event_filter:
                # Count entities that match the filter
                entity_count = self.count_entities_matching_filter(event_filter)
                count_class = "entity-count-zero" if entity_count == 0 else "entity-count-positive"

                # Make entity count clickable only if count > 0
                if entity_count > 0:
                    onclick_attr = f"onclick=\"showEntityModal('{html_module.escape(web_helper.js_str(event_filter))}')\""
                    style_attr = 'style="cursor: pointer; text-decoration: underline;"'
                    text += f'<p><strong>Entities:</strong> <span class="{count_class}" {style_attr} {onclick_attr}> num_entities: {entity_count}</span></p>\n'
                else:
                    text += f'<p><strong>Entities:</strong> <span class="{count_class}">num_entities: {entity_count}</span></p>\n'

            text += f"</div>\n"
            text += f"</div>\n"

        text += "</div>\n"

        # Add entity modal container
        text += """
<!-- Entity Modal -->
<div id="entityModal" class="entity-modal">
    <div class="entity-modal-content">
        <span class="entity-modal-close" onclick="closeEntityModal()">&times;</span>
        <h2 id="entityModalTitle">Entities</h2>
        <input type="text" id="entitySearchInput" class="entity-search-input" placeholder="Search entities..." oninput="filterEntityTable()">
        <div class="entity-list-table-container">
            <table class="entity-list-table" id="entityTable">
                <thead>
                    <tr>
                        <th>Entity ID</th>
                        <th>Friendly Name</th>
                        <th>State</th>
                    </tr>
                </thead>
                <tbody id="entityTableBody">
                </tbody>
            </table>
        </div>
        <div id="entityEmptyState" class="entity-empty-state" style="display: none;">No entities found</div>
    </div>
</div>

<!-- Discovery Modal -->
<div id="discoveryModal" class="entity-modal">
    <div class="entity-modal-content">
        <span class="entity-modal-close" onclick="closeDiscoveryModal()">&times;</span>
        <div id="discoveryModalBody"></div>
    </div>
</div>

<!-- Component Edit Modal -->
<div id="componentEditModal" class="entity-modal">
    <div class="entity-modal-content component-edit-modal-content">
        <span class="entity-modal-close" onclick="closeComponentEditModal()">&times;</span>
        <h2 id="componentEditModalTitle">Edit Component Configuration</h2>
        <div id="componentEditForm" class="component-edit-form">
            <!-- Form will be populated dynamically -->
        </div>
        <div id="componentEditError" class="component-edit-error"></div>
        <div class="component-edit-buttons">
            <button id="componentEditSaveBtn" class="save-button" onclick="saveComponentConfig()">Save</button>
            <button class="cancel-button" onclick="closeComponentEditModal()">Cancel</button>
        </div>
    </div>
</div>
"""

        text += web_helper.get_restart_button_js()

        # Add JavaScript for toggling disabled components
        text += """
<script>
function toggleDisabledComponents() {
    const checkbox = document.getElementById('showDisabledCheckbox');
    const showDisabled = checkbox.checked;

    // Save preference to sessionStorage
    sessionStorage.setItem('showDisabledComponents', showDisabled);

    // Get all component cards
    const cards = document.querySelectorAll('.component-card[data-disabled="true"]');

    // Show or hide disabled components
    cards.forEach(card => {
        card.style.display = showDisabled ? '' : 'none';
    });
}

// On page load, restore checkbox state from sessionStorage
document.addEventListener('DOMContentLoaded', function() {
    const checkbox = document.getElementById('showDisabledCheckbox');
    const savedState = sessionStorage.getItem('showDisabledComponents');

    // Default to false (unchecked) if no saved state
    const showDisabled = savedState === 'true';
    checkbox.checked = showDisabled;

    // Apply the initial state
    toggleDisabledComponents();
});
</script>
"""

        text += "</body></html>\n"
        return web.Response(content_type="text/html", text=text)

    async def html_inverter_refresh(self, request):
        """
        Handle inverter refresh request by resetting the last fetch time
        """
        try:
            self.log("Inverter refresh requested from web interface")
            self.base.inverter_data_last_fetch = None
            return web.json_response({"success": True, "message": "Inverter refresh initiated"})
        except Exception as e:
            self.log(f"ERROR: Failed to initiate inverter refresh: {str(e)}")
            return web.json_response({"success": False, "message": str(e)}, status=500)

    async def html_restart(self, request):
        """
        Handle restart request by setting fatal_error to trigger restart
        """
        try:
            self.log("Restart requested from web interface")
            self.base.fatal_error = True
            return web.json_response({"success": True, "message": "Restart initiated"})
        except Exception as e:
            self.log(f"ERROR: Failed to initiate restart: {str(e)}")
            return web.json_response({"success": False, "message": str(e)}, status=500)

    async def html_component_restart(self, request):
        """
        Handle component restart request
        """
        try:
            # Parse form data
            data = await request.post()
            component_name = data.get("component")

            if not component_name:
                return web.json_response({"success": False, "message": "Missing component name"}, status=400)

            # Validate that the component exists and is active
            all_components = self.base.components.get_all()
            active_components = self.base.components.get_active()

            if component_name not in all_components:
                return web.json_response({"success": False, "message": f"Component '{component_name}' not found"}, status=400)

            if component_name not in active_components:
                return web.json_response({"success": False, "message": f"Component '{component_name}' is not active"}, status=400)

            self.log(f"Component restart requested from web interface: {component_name}")

            # Restart the specific component
            await self.base.components.restart(only=component_name)

            return web.json_response({"success": True, "message": f"Component '{component_name}' restarted successfully"})

        except Exception as e:
            self.log(f"ERROR: Failed to restart component: {str(e)}")
            return web.json_response({"success": False, "message": str(e)}, status=500)

    async def html_component_config(self, request):
        """
        Get component configuration for editing
        """
        try:
            from components import COMPONENT_LIST

            args = request.query
            component_name = args.get("component_name")

            if not component_name:
                return web.json_response({"success": False, "message": "Missing component_name parameter"}, status=400)

            if component_name not in COMPONENT_LIST:
                return web.json_response({"success": False, "message": f"Component '{component_name}' not found"}, status=404)

            component_info = COMPONENT_LIST[component_name]
            args_info = component_info.get("args", {})
            required_or = component_info.get("required_or", [])
            display_name = component_info.get("name", component_name)

            result_args = []

            for arg_name, arg_info in args_info.items():
                config_key = arg_info.get("config", "")
                if not config_key:
                    continue

                required = arg_info.get("required", False)
                default = arg_info.get("default", None)

                # Get current value from self.args
                current_value = self.args.get(config_key, None)

                field_type = component_field_type(config_key)

                # Check if in required_or list
                is_required_or = config_key in required_or or arg_name in required_or

                # A credential's registry default can itself be a credential (ha_key defaults to the
                # add-on's SUPERVISOR_TOKEN), and both editors print the default, so withhold it.
                # A dictionary (alerts) has no readable form in one line, so it is not sent either.
                secret = bool(arg_info.get("secret"))
                if secret or isinstance(default, dict):
                    default = None

                result_args.append(
                    {"config_key": config_key, "required": required, "required_or": is_required_or, "secret": secret, "current_value": current_value, "default": default, "type": field_type, "options": APPS_SCHEMA.get(config_key, {}).get("allowed")}
                )

            return web.json_response({"success": True, "component_name": component_name, "display_name": display_name, "args": result_args})

        except Exception as e:
            self.log(f"ERROR: Failed to get component config: {str(e)}")
            traceback.print_exc()
            return web.json_response({"success": False, "message": str(e)}, status=500)

    async def html_component_config_save(self, request):
        """
        Save component configuration using ruamel.yaml
        """
        try:
            json_data = await request.json()
            component_name = json_data.get("component_name")
            changes = json_data.get("changes", {})
            deletions = json_data.get("deletions", [])

            if not component_name:
                return web.json_response({"success": False, "message": "Missing component_name"}, status=400)

            self.log(f"Component config save requested: {component_name}, changes={list(changes.keys())}, deletions={deletions}")

            # Read and parse apps.yaml
            apps_yaml_path = "apps.yaml"
            yaml = YAML()
            yaml.preserve_quotes = True
            yaml.default_flow_style = False
            yaml.width = YAML_DUMP_WIDTH

            try:
                with open(apps_yaml_path, "r") as f:
                    data = yaml.load(f)
            except Exception as e:
                return web.json_response({"success": False, "message": f"Error reading apps.yaml: {str(e)}"}, status=500)

            if not data:
                data = {}

            if ROOT_YAML_KEY not in data:
                return web.json_response({"success": False, "message": f"{ROOT_YAML_KEY} section not found in apps.yaml"}, status=500)

            # Process changes
            for config_key, new_value in changes.items():
                field_type = component_field_type(config_key)

                # Convert value based on type
                try:
                    if field_type == "boolean":
                        if isinstance(new_value, bool):
                            converted_value = new_value
                        else:
                            converted_value = str(new_value).lower() == "true"
                    elif field_type == "integer":
                        converted_value = int(new_value)
                    elif field_type == "float":
                        converted_value = float(new_value)
                    elif field_type == "string_list":
                        # Already should be a list from JSON
                        converted_value = new_value if isinstance(new_value, list) else [new_value]
                    elif field_type == "integer_list":
                        # The classic editor sends its one text box: "1, 2, 7"
                        items = new_value if isinstance(new_value, list) else str(new_value).split(",")
                        converted_value = [int(item) for item in items]
                    elif field_type == "dict":
                        # Parse JSON/YAML string from frontend
                        if isinstance(new_value, dict):
                            converted_value = new_value
                        elif isinstance(new_value, list):
                            converted_value = new_value
                        else:
                            # Try JSON first, then fall back to YAML
                            try:
                                converted_value = json.loads(str(new_value))
                            except json.JSONDecodeError:
                                # Fall back to YAML parser
                                yaml_parser = YAML()
                                stream = StringIO(str(new_value))
                                converted_value = yaml_parser.load(stream)
                        # Some, such as dummy_inverter, also take true for the defaults
                        takes_boolean = "boolean" in APPS_SCHEMA[config_key]["type"].split("|")
                        if not isinstance(converted_value, (dict, list)) and not (takes_boolean and isinstance(converted_value, bool)):
                            raise ValueError("expected a dictionary or a list" + (", or true or false" if takes_boolean else ""))
                    else:
                        # String type - always quote strings for safety
                        from ruamel.yaml.scalarstring import DoubleQuotedScalarString

                        converted_value = DoubleQuotedScalarString(str(new_value))

                    data[ROOT_YAML_KEY][config_key] = converted_value

                    # The log's own redaction only knows the values already in use, not this new one
                    self.log(f"Setting {config_key} = {mask_secret_args({config_key: converted_value})[config_key]}")

                except ValueError as e:
                    return web.json_response({"success": False, "message": f"Invalid {field_type} value for {config_key}: {str(e)}"}, status=400)

            # Process deletions
            for config_key in deletions:
                if config_key in data[ROOT_YAML_KEY]:
                    del data[ROOT_YAML_KEY][config_key]
                    self.log(f"Deleted {config_key}")

            # Write back to file
            try:
                stream = StringIO()
                yaml.dump(data, stream)
                write_apps_yaml(stream.getvalue())

                self.log(f"Component {component_name} config updated successfully")

                return web.json_response({"success": True, "message": "Configuration saved. Predbat will restart automatically."})

            except Exception as e:
                return web.json_response({"success": False, "message": f"Error writing to apps.yaml: {str(e)}"}, status=500)

        except Exception as e:
            self.log(f"ERROR: Failed to save component config: {str(e)}")
            traceback.print_exc()
            return web.json_response({"success": False, "message": str(e)}, status=500)

    async def html_api_browse(self, request):
        """List one directory for the modern read-only file browser."""
        requested_path = request.query.get("path", "").strip("/")
        base_dir = os.path.realpath(os.getcwd())
        safe_path = os.path.realpath(os.path.join(base_dir, requested_path))

        if os.path.commonpath([base_dir, safe_path]) != base_dir:
            return web.json_response({"error": "Access denied"}, status=403)
        if not os.path.isdir(safe_path):
            return web.json_response({"error": "Directory not found"}, status=404)

        files = []
        try:
            for name in os.listdir(safe_path):
                if name.startswith("."):
                    continue
                item_path = os.path.join(safe_path, name)
                item_real_path = os.path.realpath(item_path)
                if os.path.commonpath([base_dir, item_real_path]) != base_dir:
                    continue
                try:
                    stat_info = os.stat(item_real_path)
                except (OSError, PermissionError):
                    continue
                relative_path = os.path.relpath(item_real_path, base_dir).replace("\\", "/")
                files.append(
                    {
                        "name": name,
                        "isDirectory": os.path.isdir(item_real_path),
                        "path": "/" + relative_path,
                        "updatedAt": datetime.fromtimestamp(stat_info.st_mtime).astimezone().isoformat(),
                        "size": None if os.path.isdir(item_real_path) else stat_info.st_size,
                    }
                )
        except PermissionError:
            return web.json_response({"error": "Permission denied"}, status=403)

        return web.json_response({"files": files})

    async def html_browse(self, request):
        """
        Return the Browse page as an HTML page with file browsing functionality
        """
        self.default_page = "./browse"

        # Get query parameters for navigation and file viewing
        args = request.query
        current_path = args.get("path", ".")
        view_file = args.get("file", None)

        # The query and file names are reflected into this page, so every one is escaped (reflected XSS)
        def esc(value):
            """Escape a value for HTML text."""
            return html_module.escape(str(value))

        def url(value):
            """Encode a value for a query string inside an HTML attribute."""
            return html_module.escape(urllib.parse.quote(str(value), safe="/."))

        # Security check - prevent directory traversal attacks
        # Normalize the path and ensure it's within the current working directory
        base_dir = os.path.realpath(os.getcwd())
        safe_path = os.path.realpath(os.path.join(base_dir, current_path))

        # Ensure the path is within the base directory
        if os.path.commonpath([base_dir, safe_path]) != base_dir:
            safe_path = base_dir
            current_path = "."

        text = self.get_header("Predbat File Browser", refresh=0)
        text += "<body>\n"
        text += web_helper.get_browse_css()

        # Breadcrumb navigation
        text += '<div class="breadcrumb-container">\n'
        text += "<h2>File Browser</h2>\n"
        text += '<div class="breadcrumb">\n'

        # Build breadcrumb trail
        path_parts = []
        if current_path != ".":
            path_parts = current_path.split("/")
            path_parts = [part for part in path_parts if part]  # Remove empty parts

        # Root directory link
        text += '<a href="./browse?path=." class="breadcrumb-item">Root</a>'

        # Build each level of the path
        accumulated_path = "."
        for part in path_parts:
            accumulated_path = os.path.join(accumulated_path, part).replace("\\", "/")
            text += f' / <a href="./browse?path={url(accumulated_path)}" class="breadcrumb-item">{esc(part)}</a>'

        text += "</div>\n"
        text += "</div>\n"

        if view_file:
            # File viewing mode
            file_path = os.path.join(safe_path, view_file) if current_path != "." else view_file
            try:
                # Security check for file path
                file_abs_path = os.path.realpath(file_path)
                if os.path.commonpath([base_dir, file_abs_path]) != base_dir:
                    raise PermissionError("Access denied")

                download_url = f"./download?path={url(current_path)}&amp;file={url(view_file)}"
                if os.path.isfile(file_abs_path) and os.path.getsize(file_abs_path) > BROWSE_PREVIEW_MAX_BYTES:
                    # Rendering a multi-MB log into the page ties up the handler and freezes the browser
                    size_mb = os.path.getsize(file_abs_path) / (1024 * 1024)
                    text += f'<div class="error">{esc(view_file)} is {size_mb:.1f} MB, too large to preview. <a href="{download_url}" download>Download it</a> instead.</div>\n'
                elif os.path.isfile(file_abs_path):
                    # Read file content
                    with open(file_abs_path, "r", encoding="utf-8", errors="replace") as f:
                        content = f.read()
                    if "\0" in content:
                        # errors="replace" never raises, so report binary content through the existing handler
                        raise UnicodeDecodeError("utf-8", b"\0", 0, 1, "binary file")

                    # Escape HTML content
                    content = html_module.escape(content)

                    # Determine file type for syntax highlighting
                    file_ext = os.path.splitext(view_file)[1].lower()

                    text += f'<div class="file-viewer">\n'
                    text += f'<div class="file-header">\n'
                    text += f"<h3>Viewing: {esc(view_file)}</h3>\n"
                    text += f'<div class="file-actions">\n'
                    text += f'<a href="{download_url}" class="download-button" download><span class="mdi mdi-download"></span> Download</a>\n'
                    text += f'<a href="./browse?path={url(current_path)}" class="back-button">← Back to Directory</a>\n'
                    text += f"</div>\n"
                    text += f"</div>\n"

                    # File content with basic syntax highlighting
                    syntax_class = "code-content"
                    if file_ext in [".yaml", ".yml"]:
                        syntax_class += " yaml"
                    elif file_ext in [".py"]:
                        syntax_class += " python"
                    elif file_ext in [".json"]:
                        syntax_class += " json"
                    elif file_ext in [".log"]:
                        syntax_class += " log"

                    text += f'<pre class="{syntax_class}">{content}</pre>\n'
                    text += f"</div>\n"
                else:
                    text += f'<div class="error">File not found: {esc(view_file)}</div>\n'
            except PermissionError:
                text += f'<div class="error">Permission denied: {esc(view_file)}</div>\n'
            except UnicodeDecodeError:
                text += f'<div class="error">Cannot display binary file: {esc(view_file)}. <a href="{download_url}" download>Download it</a> instead.</div>\n'
            except Exception as e:
                text += f'<div class="error">Error reading file: {esc(e)}</div>\n'
        else:
            # Directory listing mode
            try:
                items = []

                # Add parent directory link if not at root
                if current_path != ".":
                    parent_path = os.path.dirname(current_path) if current_path != "." else "."
                    if parent_path == "":
                        parent_path = "."
                    items.append({"name": "..", "type": "parent", "path": parent_path, "size": "", "modified": ""})

                # List directory contents
                for item in os.listdir(safe_path):
                    item_path = os.path.realpath(os.path.join(safe_path, item))
                    if os.path.commonpath([base_dir, item_path]) != base_dir:
                        continue

                    # Skip hidden files and directories
                    if item.startswith(".") and item not in [".."]:
                        continue

                    try:
                        stat_info = os.stat(item_path)
                        size = ""
                        if os.path.isfile(item_path):
                            # Format file size
                            size_bytes = stat_info.st_size
                            if size_bytes < 1024:
                                size = f"{size_bytes} B"
                            elif size_bytes < 1024 * 1024:
                                size = f"{size_bytes / 1024:.1f} KB"
                            else:
                                size = f"{size_bytes / (1024 * 1024):.1f} MB"

                        # Format modification time
                        modified = datetime.fromtimestamp(stat_info.st_mtime).strftime("%Y-%m-%d %H:%M")

                        items.append({"name": item, "type": "directory" if os.path.isdir(item_path) else "file", "path": os.path.join(current_path, item).replace("\\", "/"), "size": size, "modified": modified})
                    except (OSError, PermissionError):
                        # Skip items we can't access
                        continue

                # Sort items: directories first, then files, both alphabetically
                items.sort(key=lambda x: (x["type"] != "parent", x["type"] != "directory", x["name"].lower()))

                # Display file list
                text += '<div class="file-list">\n'
                text += '<table class="files-table">\n'
                text += "<thead>\n"
                text += "<tr><th>Name</th><th>Size</th><th>Modified</th></tr>\n"
                text += "</thead>\n"
                text += "<tbody>\n"

                for item in items:
                    icon = ""
                    link_target = ""
                    css_class = ""

                    if item["type"] == "parent":
                        icon = '<span class="mdi mdi-arrow-up-bold"></span>'
                        link_target = f"./browse?path={url(item['path'])}"
                        css_class = "parent-dir"
                    elif item["type"] == "directory":
                        icon = '<span class="mdi mdi-folder"></span>'
                        link_target = f"./browse?path={url(item['path'])}"
                        css_class = "directory"
                    else:
                        # File icons based on extension
                        file_ext = os.path.splitext(item["name"])[1].lower()
                        if file_ext in [".yaml", ".yml"]:
                            icon = '<span class="mdi mdi-code-braces"></span>'
                        elif file_ext in [".py"]:
                            icon = '<span class="mdi mdi-language-python"></span>'
                        elif file_ext in [".json"]:
                            icon = '<span class="mdi mdi-code-json"></span>'
                        elif file_ext in [".log"]:
                            icon = '<span class="mdi mdi-text-box-outline"></span>'
                        elif file_ext in [".txt", ".md"]:
                            icon = '<span class="mdi mdi-file-document-outline"></span>'
                        else:
                            icon = '<span class="mdi mdi-file-outline"></span>'

                        link_target = f"./browse?path={url(current_path)}&amp;file={url(item['name'])}"
                        css_class = "file"

                    text += f'<tr class="{css_class}">\n'
                    text += f'<td><a href="{link_target}">{icon} {esc(item["name"])}</a></td>\n'
                    text += f'<td>{item["size"]}</td>\n'
                    text += f'<td>{item["modified"]}</td>\n'
                    text += f"</tr>\n"

                text += "</tbody>\n"
                text += "</table>\n"
                text += "</div>\n"

            except PermissionError:
                text += '<div class="error">Permission denied accessing directory</div>\n'
            except Exception as e:
                text += f'<div class="error">Error listing directory: {esc(e)}</div>\n'

        text += "</body></html>\n"
        return web.Response(content_type="text/html", text=text)

    async def html_download_file(self, request):
        """
        Download a file from the filesystem
        """
        args = request.query
        current_path = args.get("path", ".")
        download_file = args.get("file", None)

        if not download_file:
            return web.Response(text="File not specified", status=400)

        # Security check - prevent directory traversal attacks
        base_dir = os.path.realpath(os.getcwd())
        safe_path = os.path.realpath(os.path.join(base_dir, current_path))

        # Ensure the path is within the base directory
        if os.path.commonpath([base_dir, safe_path]) != base_dir:
            return web.Response(text="Access denied", status=403)

        file_path = os.path.join(safe_path, download_file)

        try:
            # Security check for file path
            file_abs_path = os.path.realpath(file_path)
            if os.path.commonpath([base_dir, file_abs_path]) != base_dir:
                return web.Response(text="Access denied", status=403)

            if os.path.isfile(file_abs_path):
                # Set appropriate content type based on file extension
                file_ext = os.path.splitext(download_file)[1].lower()
                content_type = "application/octet-stream"

                if file_ext in [".yaml", ".yml"]:
                    content_type = "text/yaml"
                elif file_ext in [".py"]:
                    content_type = "text/x-python"
                elif file_ext in [".json"]:
                    content_type = "application/json"
                elif file_ext in [".log", ".txt"]:
                    content_type = "text/plain"
                elif file_ext in [".html"]:
                    content_type = "text/html"
                elif file_ext in [".md"]:
                    content_type = "text/markdown"

                # Stream from disk: Browse sends files too large to preview here, so don't read them into memory
                # (aiohttp answers 403 on a permission error and 404 if the file has gone)
                return BrowseFileResponse(file_abs_path, headers={"Content-Type": content_type, "Content-Disposition": f'attachment; filename="{download_file}"'})
            else:
                return web.Response(text="File not found", status=404)
        except PermissionError:
            return web.Response(text="Permission denied", status=403)
        except Exception as e:
            self.log(f"Error downloading file: {str(e)}")
            return web.Response(text=f"Error downloading file: {str(e)}", status=500)

    async def html_logo_image(self, request):
        """
        Serve the bundled Predbat logo images locally.

        The logos used to be loaded from raw.githubusercontent.com, which left the
        dashboard hanging for ~15s whenever GitHub was unreachable or rate-limiting
        (issue #4562). They now ship alongside the other app files so the page never
        depends on internet access to render.
        """
        content_types = {
            "bat_logo.svg": "image/svg+xml",
            "bat_logo_light.png": "image/png",
            "bat_logo_dark.png": "image/png",
        }
        filename = request.match_info.get("filename")
        content_type = content_types.get(filename)
        if not content_type:
            return web.Response(text="Not found", status=404)

        file_path = os.path.join(os.path.dirname(os.path.abspath(__file__)), filename)
        try:
            with open(file_path, "rb") as handle:
                content = handle.read()
        except OSError:
            return web.Response(text="Not found", status=404)

        return web.Response(body=content, content_type=content_type, headers={"Cache-Control": "public, max-age=604800"})

    async def html_metrics_dashboard(self, request):
        """
        Return the Metrics Dashboard page rendered inside the standard PredBat web shell.
        """
        self.default_page = "./metrics_dashboard"

        if not PROMETHEUS_AVAILABLE:
            text = self.get_header("Predbat Metrics", refresh=0)
            text += "<body>\n"
            text += """<div style="display:flex;flex-direction:column;align-items:center;justify-content:center;min-height:60vh;text-align:center;padding:2rem;">
<h1>Metrics Dashboard Unavailable</h1>
<p><code>prometheus_client</code> is not installed.</p>
<p>Install it with: <code>pip install prometheus_client</code></p>
<p style="margin-top:1.5rem;"><a href="./dash" style="padding:10px 20px;background:#4CAF50;color:white;text-decoration:none;border-radius:4px;font-size:16px;">&larr; Back to Dashboard</a></p>
</div>
"""
            text += "</body></html>\n"
            return web.Response(text=text, content_type="text/html")

        data_json = web_helper.json_for_script(metrics().to_dict())

        text = self.get_header("Predbat Metrics", refresh=0)
        text += "<body>\n"
        text += get_metrics_dashboard_css()
        text += get_metrics_dashboard_body(data_json)
        text += "</body></html>\n"
        return web.Response(content_type="text/html", text=text)

    async def html_kraken_key(self, request):
        """
        Return the Kraken API key generator page (Advanced -> Kraken API Key)

        No auto-refresh: a refresh would wipe a token the user has just pasted.
        """
        self.default_page = "./kraken_key"
        text = self.get_header("Predbat Kraken API Key", refresh=0)
        text += "<body>\n"
        text += web_helper.get_kraken_key_page_html()
        text += "</body></html>\n"
        return web.Response(content_type="text/html", text=text, headers={"Cache-Control": "no-store"})

    async def html_api_kraken_key(self, request):
        """
        Check an account's Kraken API key, or generate a new one, using a token pasted from the user's browser.

        Body: {"provider": "eon"|"edf", "token": "...", "action": "check"|"generate"}. The token and the key are
        passed straight through and never logged or kept; responses are marked no-store.
        """
        # Imported here so the Kraken code is only loaded when someone uses this page
        import kraken_key
        from kraken import KRAKEN_BASE_URLS

        headers = {"Cache-Control": "no-store"}
        try:
            data = await request.json()
        except (ValueError, UnicodeDecodeError):
            return web.json_response({"status": "error", "error": "Invalid request"}, status=400, headers=headers)
        if not isinstance(data, dict):
            return web.json_response({"status": "error", "error": "Invalid request"}, status=400, headers=headers)

        provider = data.get("provider")
        base_url = KRAKEN_BASE_URLS.get(provider) if isinstance(provider, str) else None
        if not base_url:
            return web.json_response({"status": "error", "error": "Choose E.ON Next or EDF"}, status=400, headers=headers)
        token = kraken_key.normalise_kraken_token(data.get("token"))
        if not token:
            return web.json_response({"status": "error", "error": "Paste the token from your browser first"}, status=400, headers=headers)

        action = data.get("action")
        if action == "check":
            result = await kraken_key.check_kraken_key(base_url, token, session_factory=self.http_session)
        elif action == "generate":
            result = await kraken_key.generate_kraken_key(base_url, token, session_factory=self.http_session)
        else:
            return web.json_response({"status": "error", "error": "Unknown action"}, status=400, headers=headers)

        # Outcome only - never the token or the key
        if result.get("status") == "generated":
            self.log("Web: Kraken API key generated for {} (sign-in check {})".format(provider, "passed" if result.get("verified") else "failed"))
        elif result.get("status") == "error":
            self.log("Warn: Web: Kraken API key {} for {} failed: {}".format(action, provider, result.get("error")))
        return web.json_response(result, headers=headers)

    async def html_internals(self, request):
        """
        Return the Internals page showing the class hierarchy and object inspection
        """
        self.default_page = "./internals"

        text = self.get_header("Predbat Internals", refresh=0)
        text += "<body>\n"
        text += web_helper.get_internals_css()
        text += web_helper.get_internals_js()

        text += '<div class="internals-container">\n'
        text += '<div class="breadcrumb-container">\n'
        text += "<h2>Predbat Internals Browser</h2>\n"
        text += '<div class="breadcrumb">Browse the internal object hierarchy starting from predbat</div>\n'
        text += "</div>\n"

        # Add thread stack frames section
        text += '<div class="threads-section">\n'
        text += "<h3>Thread Stack Frames</h3>\n"
        text += '<div class="threads-container">\n'
        text += self._get_thread_stacks_html()
        text += "</div>\n"
        text += "</div>\n"

        # Object tree in a panel
        text += '<div class="tree-section">\n'
        text += "<h3>Object Hierarchy</h3>\n"
        text += '<div class="tree-container">\n'
        text += '<div class="tree-view">\n'

        # Create a single root node for 'predbat' pointing to self.base
        text += '<div class="tree-item" title="predbat" onclick="toggleNode(this, \'predbat\')">\n'
        text += '<span class="expand-icon expandable">+</span>'
        text += '<button class="refresh-icon" title="Refresh this node" onclick="event.stopPropagation(); refreshNode(this, \'predbat\')">🔄</button>'
        text += '<a href="./api/internals/download?path=predbat" class="download-icon" title="Download as YAML" onclick="event.stopPropagation()">⬇</a>'
        text += '<span class="key">predbat</span>'
        text += f'<span class="type">&lt;{type(self.base).__name__}&gt;</span>'
        text += "</div>\n"
        text += '<div class="tree-children"></div>\n'

        text += "</div>\n"  # tree-view
        text += "</div>\n"  # tree-container
        text += "</div>\n"  # tree-section
        text += "</div>\n"  # internals-container

        text += "</body></html>\n"
        return web.Response(content_type="text/html", text=text)

    def _get_thread_stacks_html(self):
        """
        Get HTML representation of all thread stack frames
        """
        text = ""

        try:
            # Get all thread frames
            frames = sys._current_frames()
            threads = {thread.ident: thread for thread in threading.enumerate()}

            # Sort threads by name for consistent display
            thread_list = []
            for thread_id, frame in frames.items():
                thread = threads.get(thread_id)
                thread_name = thread.name if thread else f"Thread-{thread_id}"
                thread_list.append((thread_name, thread_id, frame, thread))

            thread_list.sort(key=lambda x: x[0])

            if not thread_list:
                text += '<div class="thread-item">No threads found</div>'
                return text

            for thread_name, thread_id, frame, thread in thread_list:
                # Thread header
                text += f'<div class="thread-item">'
                text += f'<div class="thread-header" onclick="toggleThreadStack(this)">'
                text += f'<span class="expand-icon expandable">+</span>'
                text += f'<span class="thread-name">{thread_name}</span>'
                text += f'<span class="thread-id">ID: {thread_id}</span>'
                if thread:
                    alive_status = "alive" if thread.is_alive() else "dead"
                    daemon_status = "daemon" if thread.daemon else "normal"
                    text += f'<span class="thread-status">{alive_status}, {daemon_status}</span>'
                text += "</div>"

                # Stack trace (collapsed by default)
                text += f'<div class="thread-stack collapsed">'

                # Extract all stack frames
                stack = traceback.extract_stack(frame)

                text += '<div class="stack-frames">'
                for i, frame_info in enumerate(stack):
                    frame_num = i
                    text += f'<div class="stack-frame">'
                    text += f'<span class="frame-number">#{frame_num}</span>'
                    text += f'<span class="frame-file">{frame_info.filename}:{frame_info.lineno}</span>'
                    text += f'<span class="frame-function">in {frame_info.name}()</span>'
                    if frame_info.line:
                        text += f'<div class="frame-code">{html_module.escape(frame_info.line.strip())}</div>'
                    text += "</div>"
                text += "</div>"

                # Check if this thread has an asyncio event loop with tasks
                asyncio_tasks = self._get_thread_asyncio_tasks(frame)
                if asyncio_tasks:
                    text += '<div class="asyncio-tasks">'
                    text += "<h4>Asyncio Tasks in this thread:</h4>"
                    for task_info in asyncio_tasks:
                        text += '<div class="asyncio-task">'
                        text += f'<div class="task-header">'
                        text += f'<span class="task-name">{task_info["name"]}</span>'
                        text += f'<span class="task-state">{task_info["state"]}</span>'
                        text += "</div>"
                        if task_info.get("stack"):
                            text += '<div class="task-stack">'
                            for frame_info in task_info["stack"]:
                                text += f'<div class="stack-frame">'
                                text += f'<span class="frame-file">{frame_info["file"]}:{frame_info["line"]}</span>'
                                text += f'<span class="frame-function">in {frame_info["name"]}()</span>'
                                if frame_info.get("code"):
                                    text += f'<div class="frame-code">{html_module.escape(frame_info["code"])}</div>'
                                text += "</div>"
                            text += "</div>"
                        text += "</div>"
                    text += "</div>"

                text += "</div>"  # thread-stack
                text += "</div>"  # thread-item

        except Exception as e:
            self.log(f"Error getting thread stacks: {e}")
            text += f'<div class="error">Error retrieving thread information: {html_module.escape(str(e))}</div>'

        return text

    def _get_thread_asyncio_tasks(self, frame):
        """
        Extract asyncio tasks from a thread's frame if it's running an event loop
        """
        tasks_info = []

        try:
            # Try to find the event loop in this thread's frame locals
            current_frame = frame
            event_loop = None

            # Walk up the stack to find the event loop
            while current_frame is not None:
                if "self" in current_frame.f_locals:
                    obj = current_frame.f_locals["self"]
                    if isinstance(obj, asyncio.AbstractEventLoop):
                        event_loop = obj
                        break
                current_frame = current_frame.f_back

            if not event_loop:
                return tasks_info

            # Get all tasks for this event loop
            all_tasks = asyncio.all_tasks(event_loop)

            for task in all_tasks:
                task_name = task.get_name()

                # Get task state
                if task.done():
                    if task.cancelled():
                        state = "cancelled"
                    else:
                        state = "done"
                else:
                    state = "running"

                task_info = {"name": task_name, "state": state, "stack": []}

                # Get the coroutine stack
                try:
                    coro = task.get_coro()
                    if coro:
                        # Get the stack frames for this coroutine
                        stack = []
                        cr_frame = getattr(coro, "cr_frame", None)
                        if cr_frame:
                            # Extract stack from coroutine frame
                            frames_list = []
                            current = cr_frame
                            while current:
                                frames_list.append(current)
                                current = current.f_back

                            # Reverse to show from oldest to newest
                            frames_list.reverse()

                            for fr in frames_list:
                                code = fr.f_code
                                line_no = fr.f_lineno

                                # Try to get the actual line of code
                                try:
                                    import linecache

                                    line_code = linecache.getline(code.co_filename, line_no).strip()
                                except Exception:
                                    line_code = ""

                                stack.append({"file": code.co_filename, "line": line_no, "name": code.co_name, "code": line_code})

                            task_info["stack"] = stack
                except Exception:
                    # If we can't get the coroutine stack, just skip it
                    pass

                tasks_info.append(task_info)

        except Exception as e:
            self.log(f"Error extracting asyncio tasks: {e}")

        return tasks_info

    async def html_api_internals(self, request):
        """
        API endpoint to get object members for a given path
        """
        args = request.query
        path = args.get("path", "")

        try:
            # Navigate to the requested object
            obj = self.base
            if path and path != "predbat":
                parts = path.split("::")
                # Skip 'predbat' if it's the first part
                if parts[0] == "predbat":
                    parts = parts[1:]
                for part in parts:
                    # Check dict first before hasattr to avoid accessing dict methods
                    if isinstance(obj, dict):
                        if part in obj:
                            obj = obj[part]
                        else:
                            return web.Response(content_type="application/json", text=json.dumps({"success": False, "error": f"Key not found: {part}"}))
                    elif isinstance(obj, (list, tuple)):
                        try:
                            # Strip brackets if present (e.g., "[0]" -> "0")
                            index_str = part.strip("[]")
                            index = int(index_str)
                            obj = obj[index]
                        except (ValueError, IndexError):
                            return web.Response(content_type="application/json", text=json.dumps({"success": False, "error": f"Invalid index: {part}"}))
                    elif hasattr(obj, part):
                        obj = getattr(obj, part)
                    else:
                        return web.Response(content_type="application/json", text=json.dumps({"success": False, "error": f"Path not found: {path}"}))
                    # A packed rate series is browsed as the dict it stands for
                    obj = PackedRates.unpack(obj)

            # Get members of the object
            members = self._get_object_members(obj, path)

            return web.Response(content_type="application/json", text=json.dumps({"success": True, "members": members}))
        except Exception as e:
            self.log(f"Error in internals API: {str(e)}")
            return web.Response(content_type="application/json", text=json.dumps({"success": False, "error": str(e)}))

    async def html_api_internals_threads(self, request):
        """Return thread stacks and asyncio tasks as JSON."""
        try:
            frames = sys._current_frames()
            known_threads = {thread.ident: thread for thread in threading.enumerate()}
            threads = []

            for thread_id, frame in frames.items():
                thread = known_threads.get(thread_id)
                stack = [{"file": item.filename, "line": item.lineno, "name": item.name, "code": item.line or ""} for item in traceback.extract_stack(frame)]
                threads.append(
                    {
                        "name": thread.name if thread else f"Thread-{thread_id}",
                        "id": thread_id,
                        "alive": thread.is_alive() if thread else None,
                        "daemon": thread.daemon if thread else None,
                        "stack": stack,
                        "tasks": self._get_thread_asyncio_tasks(frame),
                    }
                )

            threads.sort(key=lambda item: item["name"].lower())
            return web.json_response({"success": True, "threads": threads})
        except Exception as e:
            self.log(f"Error getting thread stacks: {e}")
            return web.json_response({"success": False, "error": str(e)}, status=500)

    async def html_api_internals_download(self, request):
        """
        API endpoint to download object as YAML
        """
        args = request.query
        path = args.get("path", "")

        try:
            # Navigate to the requested object
            obj = self.base
            if path and path != "predbat":
                parts = path.split("::")
                # Skip 'predbat' if it's the first part
                if parts[0] == "predbat":
                    parts = parts[1:]
                for part in parts:
                    # Check dict first before hasattr to avoid accessing dict methods
                    if isinstance(obj, dict):
                        if part in obj:
                            obj = obj[part]
                        else:
                            return web.Response(content_type="text/plain", text=f"Error: Key not found: {part}")
                    elif isinstance(obj, (list, tuple)):
                        try:
                            # Strip brackets if present (e.g., "[0]" -> "0")
                            index_str = part.strip("[]")
                            index = int(index_str)
                            obj = obj[index]
                        except (ValueError, IndexError):
                            return web.Response(content_type="text/plain", text=f"Error: Invalid index: {part}")
                    elif hasattr(obj, part):
                        obj = getattr(obj, part)
                    else:
                        return web.Response(content_type="text/plain", text=f"Error: Attribute not found: {part}")

            # Convert object to YAML-serializable format
            try:
                yaml_data = self._object_to_yaml_dict(obj, visited=set())
            except Exception as e:
                self.log(f"Error converting object to YAML dict: {e}")
                return web.Response(content_type="text/plain", text=f"Error: Failed to convert object to YAML-serializable format: {str(e)}")

            # Convert to YAML
            try:
                yaml = YAML()
                yaml.default_flow_style = False
                yaml.preserve_quotes = True

                stream = io.StringIO()
                yaml.dump(yaml_data, stream)
                yaml_content = stream.getvalue()
            except Exception as e:
                self.log(f"Error dumping YAML: {e}")
                return web.Response(content_type="text/plain", text=f"Error: Failed to serialize to YAML format: {str(e)}\n\nThis object may contain types that are not YAML-serializable.")

            # Generate filename from path
            if path:
                filename = path.replace("::", "_") + ".yaml"
            else:
                filename = "predbat_root.yaml"

            # Return as downloadable file
            return web.Response(content_type="application/x-yaml", headers={"Content-Disposition": f'attachment; filename="{filename}"'}, text=yaml_content)

        except Exception as e:
            self.log(f"Error downloading internals as YAML: {e}")
            return web.Response(content_type="text/plain", text=f"Error: {str(e)}")

    def _object_to_yaml_dict(self, obj, max_depth=10, current_depth=0, visited=None):
        """
        Convert an object to a YAML-serializable dictionary
        Handles nested objects, lists, dicts, etc.
        Detects circular references to prevent infinite loops
        """
        if visited is None:
            visited = set()

        if current_depth >= max_depth:
            return f"<max depth {max_depth} reached>"

        # Handle None
        if obj is None:
            return None

        # A packed rate series is written as the dict it stands for
        obj = PackedRates.unpack(obj)

        # Handle primitives (no circular reference check needed)
        if isinstance(obj, (str, int, float, bool)):
            return obj

        # Check for circular references for complex objects
        obj_id = id(obj)
        if obj_id in visited:
            return f"<circular reference to {type(obj).__name__}>"

        # Add to visited set
        visited.add(obj_id)

        # Handle lists and tuples
        if isinstance(obj, (list, tuple)):
            result = []
            for i, item in enumerate(obj[:100]):  # Limit to 100 items
                try:
                    result.append(self._object_to_yaml_dict(item, max_depth, current_depth + 1, visited))
                except Exception as e:
                    result.append(f"<error at index {i}: {type(e).__name__}>")
            # Remove from visited after processing to allow same object in different branches
            visited.discard(obj_id)
            return result

        # Handle dictionaries
        if isinstance(obj, dict):
            result = {}
            for key, value in list(obj.items())[:100]:  # Limit to 100 items
                try:
                    # Ensure key is YAML-serializable
                    yaml_key = str(key) if not isinstance(key, (str, int, float, bool)) else key
                    result[yaml_key] = self._object_to_yaml_dict(value, max_depth, current_depth + 1, visited)
                except Exception as e:
                    try:
                        yaml_key = str(key)
                    except Exception:
                        yaml_key = f"<unprintable_key_{hash(key)}>"
                    result[yaml_key] = f"<error: {type(e).__name__}>"
            # Remove from visited after processing to allow same object in different branches
            visited.discard(obj_id)
            return result

        # Handle objects with __dict__
        if hasattr(obj, "__dict__"):
            result = {}
            try:
                obj_dict = obj.__dict__
                for key, value in list(obj_dict.items())[:100]:  # Limit to 100 items
                    if not key.startswith("_"):
                        try:
                            result[key] = self._object_to_yaml_dict(value, max_depth, current_depth + 1, visited)
                        except Exception as e:
                            result[key] = f"<error: {type(e).__name__}>"
            except Exception as e:
                visited.discard(obj_id)
                return f"<{type(obj).__name__} object - error accessing __dict__: {type(e).__name__}>"
            # Remove from visited after processing to allow same object in different branches
            visited.discard(obj_id)
            return result if result else f"<{type(obj).__name__} object>"

        # Fallback: try to convert to string
        try:
            str_value = str(obj)
            if len(str_value) > 200:
                return str_value[:200] + "..."
            return str_value
        except Exception:
            return f"<{type(obj).__name__}>"

    def _get_object_members(self, obj, path):
        """
        Get members of an object for display in the internals browser
        Returns a list of dictionaries with key, type, value, and expandable flag
        """
        members = []

        try:
            # Handle dictionaries
            if isinstance(obj, dict):
                for key in sorted(obj.keys())[:100]:  # Limit to first 100 items
                    try:
                        value = obj[key]
                        member_info = self._analyze_value(str(key), value, path)
                        members.append(member_info)
                    except Exception as e:
                        members.append({"key": str(key), "type": "error", "value": f"Error: {str(e)}", "expandable": False})

                if len(obj) > 100:
                    members.append({"key": "...", "type": "info", "value": f"({len(obj) - 100} more items)", "expandable": False})

            # Handle lists/tuples
            elif isinstance(obj, (list, tuple)):
                for i, value in enumerate(obj[:100]):  # Limit to first 100 items
                    try:
                        member_info = self._analyze_value(f"[{i}]", value, path)
                        members.append(member_info)
                    except Exception as e:
                        members.append({"key": f"[{i}]", "type": "error", "value": f"Error: {str(e)}", "expandable": False})

                if len(obj) > 100:
                    members.append({"key": "...", "type": "info", "value": f"({len(obj) - 100} more items)", "expandable": False})

            # Handle objects with attributes
            else:
                # Get all attributes
                attrs = []
                for attr in dir(obj):
                    # Skip private attributes and methods
                    if attr.startswith("_"):
                        continue
                    attrs.append(attr)

                # Sort and limit
                for attr in sorted(attrs)[:200]:  # Limit to 200 attributes
                    try:
                        value = getattr(obj, attr)
                        # Skip methods for now (could make them expandable later)
                        if callable(value):
                            continue
                        member_info = self._analyze_value(attr, value, path)
                        members.append(member_info)
                    except Exception as e:
                        members.append({"key": attr, "type": "error", "value": f"Error: {str(e)}", "expandable": False})

        except Exception as e:
            self.log(f"Error getting object members: {str(e)}")
            members.append({"key": "error", "type": "error", "value": str(e), "expandable": False})

        return members

    def _analyze_value(self, key, value, path):
        """
        Analyze a value and return information about it
        """
        # A packed rate series is shown as the dict it stands for
        value = PackedRates.unpack(value)
        value_type = type(value).__name__
        expandable = False
        display_value = None
        type_size = None

        # Check if expandable
        if isinstance(value, dict):
            expandable = len(value) > 0
            display_value = f"{{{len(value)} items}}"
            type_size = len(value)
        elif isinstance(value, (list, tuple)):
            expandable = len(value) > 0
            display_value = f"[{len(value)} items]"
            type_size = len(value)
        elif hasattr(value, "__dict__") and not isinstance(value, (str, int, float, bool, type(None))):
            # Object with attributes
            expandable = True
            display_value = f"<{value_type} object>"
        elif isinstance(value, (str, int, float, bool, type(None))):
            # Scalar types
            expandable = False
            if isinstance(value, str):
                # Truncate long strings
                if len(value) > 100:
                    display_value = value[:100] + "..."
                else:
                    display_value = value
            else:
                display_value = value
        else:
            # Other types
            try:
                str_value = str(value)
                if len(str_value) > 100:
                    display_value = str_value[:100] + "..."
                else:
                    display_value = str_value
            except Exception:
                display_value = f"<{value_type}>"

        # Build the full path for this item using :: as separator
        full_path = f"{path}::{key}" if path else key

        result = {"key": key, "type": value_type, "value": display_value, "expandable": expandable, "path": full_path}

        # Add size for collections
        if type_size is not None:
            result["size"] = type_size

        return result
