# -----------------------------------------------------------------------------
# Predbat Home Battery System
# Copyright Trefor Southwell 2026 - All Rights Reserved
# This application maybe used for personal use only and not for commercial use
# -----------------------------------------------------------------------------
# fmt off
# pylint: disable=consider-using-f-string
# pylint: disable=line-too-long
# pylint: disable=attribute-defined-outside-init
# pyright: reportAttributeAccessIssue=false


"""Named additional house load forecasts.

Handles static apps.yaml and dynamic Home Assistant API load forecast deltas:
parsing and windowing of named fixed loads, slot energy distribution, one-shot
expiry, and HA publishing.
"""

import copy
import re
from datetime import datetime, timedelta
from const import PREDICT_STEP
from utils import dp2, dp4, time_string_to_stamp, minutes_to_time, yaml_time_to_string, DAY_OF_WEEK_MAP


class AdditionalLoad:
    """Mixin providing named additional house load forecast handling for PredBat."""

    def parse_additional_load_weighting(self, weighting, periods):
        """
        Parse additional load forecast weighting into per-slot multipliers.
        """
        if periods <= 0:
            return []
        if weighting is None:
            return [1.0 for _ in range(periods)]
        if isinstance(weighting, (int, float)):
            return [float(weighting) for _ in range(periods)]

        weighting = str(weighting).strip()
        if not weighting:
            return [1.0 for _ in range(periods)]

        weights = []
        weight_separator = ","
        if "|" in weighting:
            weight_separator = "|"
        for weight in weighting.split(weight_separator):
            weight = weight.strip()
            if weight == "*":
                weights.append(1.0)
            else:
                try:
                    weights.append(float(weight))
                except (ValueError, TypeError):
                    self.log("Warn: Bad weighting {} provided in house_load_additional_forecast, using 1.0".format(weight))
                    weights.append(1.0)

        if not weights:
            weights = [1.0]
        while len(weights) < periods:
            weights.append(weights[-1])
        return weights[:periods]

    def get_additional_load_time_minutes(self, load_item, key, default=None):
        """
        Resolve a time field on an additional load forecast item to minutes from midnight.
        """
        return self.get_additional_load_day_and_time(load_item, key, default)[1]

    def additional_load_split_day(self, value):
        """
        Split a weekday prefix, as in the manual override selects' "Mon 13:00", from a time; returns (weekday or None, time).
        """
        match = re.match(r"^\s*([A-Za-z]{3})\s*(\d.*)$", value)
        if match and match.group(1).lower() in DAY_OF_WEEK_MAP:
            return DAY_OF_WEEK_MAP[match.group(1).lower()], match.group(2).strip()
        return None, value

    def get_additional_load_day_and_time(self, load_item, key, default=None, allow_day=False):
        """
        Resolve a time field to (weekday or None, minutes from midnight); (None, None) when it is unset or unparseable.

        A weekday prefix ("Mon 13:00") is only accepted with allow_day, for a one-shot API command: on a daily apps.yaml
        entry it would have to mean "only on that weekday", which is not supported.
        """
        value = load_item.get(key, default)
        if value is None:
            return None, None
        value = self.resolve_arg(key, value, default)
        if value is None:
            return None, None
        value = yaml_time_to_string(value)
        day, time_value = self.additional_load_split_day(value)
        if day is not None and not allow_day:
            warning = "Warn: Bad {} {} provided in house_load_additional_forecast, a day can only be given in the start_time of a load_forecast_delta_api command".format(key, value)
            self.log(warning)
            self.record_status(warning, had_errors=True)
            return None, None
        if time_value.count(":") < 2:
            time_value += ":00"
        try:
            stamp = time_string_to_stamp(time_value)
        except (ValueError, TypeError):
            stamp = None
        if stamp is None:
            # time_string_to_stamp() returns None rather than raising for an unparseable time ("8pm", or a sensor
            # reading "unknown"); passing that on to minutes_to_time() raised and aborted every update cycle
            self.log("Warn: Bad {} {} provided in house_load_additional_forecast".format(key, value))
            self.record_status("Warn: Bad {} {} provided in house_load_additional_forecast".format(key, value), had_errors=True)
            return None, None
        return day, minutes_to_time(stamp, time_string_to_stamp("00:00:00"))

    def additional_load_time_origin(self):
        """
        Return (midnight, minutes_now) for additional load forecasts, derived from now_utc.

        Select and button events anchor and remove commands on an event thread, while calculate_yesterday()
        temporarily rewrites self.midnight_utc / self.minutes_now on the shared instance (#4900).
        """
        if getattr(self, "now_utc", None) is None:
            return self.midnight_utc, self.minutes_now
        return self.manual_time_origin()

    def additional_load_weighting_value(self, weighting):
        """
        Return a weighting as given when it is a literal list of numbers, otherwise resolve it as an entity.
        """
        if isinstance(weighting, (list, tuple)):
            # A YAML list such as [2, 2, "*"] is the same as the string "2,2,*"
            return ",".join(str(weight).strip() for weight in weighting)
        if isinstance(weighting, str):
            tokens = [token.strip() for token in weighting.replace("|", ",").split(",")]
            try:
                for token in tokens:
                    if token != "*":
                        float(token)
                # A literal such as "1.5|1|0.5" contains a "." and would otherwise be looked up as an entity id
                return weighting
            except ValueError:
                pass
        return self.resolve_arg("weighting", weighting, None)

    def get_additional_load_float(self, load_item, key, default=0.0):
        """
        Resolve a numeric field on an additional load forecast item.
        """
        value = load_item.get(key, default)
        if isinstance(value, str):
            try:
                return float(value)
            except (ValueError, TypeError):
                pass
        value = self.resolve_arg(key, value, default)
        try:
            return float(value)
        except (ValueError, TypeError):
            self.log("Warn: Bad {} {} provided in house_load_additional_forecast".format(key, value))
            self.record_status("Warn: Bad {} {} provided in house_load_additional_forecast".format(key, value), had_errors=True)
            return float(default)

    def get_additional_load_bool(self, load_item, key, default=True):
        """
        Resolve a boolean field on an additional load forecast item.
        """
        value = load_item.get(key, default)
        value = self.resolve_arg(key, value, default)
        if isinstance(value, str) and value.strip() in ("1", "0"):
            # API query strings send enabled=1 / enabled=0; kept out of the shared get_arg_bool() so other boolean args are unchanged
            return value.strip() == "1"
        return self.get_arg_bool(value)

    def additional_load_duration_minutes(self, duration):
        """
        Convert an hours duration to the nearest whole minute.
        """
        try:
            return max(0, int(round(float(duration) * 60)))
        except (TypeError, ValueError):
            return 0

    def additional_load_parse_datetime(self, value):
        """
        Parse an aware ISO timestamp, rejecting ambiguous naive values.
        """
        try:
            parsed = datetime.fromisoformat(str(value))
        except (TypeError, ValueError):
            return None
        if parsed.tzinfo is None or parsed.utcoffset() is None:
            return None
        return parsed

    def additional_load_entity_name(self, name):
        """
        Make the binary sensor entity name for a named additional load forecast.
        """
        safe_name = self.additional_load_safe_name(name)
        return "binary_sensor.{}_load_forecast_delta_{}".format(self.prefix, safe_name)

    def additional_load_safe_name(self, name):
        """
        Return the Home Assistant-safe suffix for a named additional load forecast.
        """
        safe_name = re.sub(r"[^a-z0-9_]+", "_", str(name).lower()).strip("_")
        if not safe_name:
            safe_name = "unknown"
        return safe_name

    def additional_load_delete_entity_name(self, name):
        """
        Make the delete button entity name for a named additional load forecast.
        """
        return self.additional_load_entity_name(name).replace("binary_sensor.", "button.", 1) + "_delete"

    def additional_load_names_match(self, name, other):
        """
        Return True when two forecast names are the same, or the same once made Home Assistant-safe.
        """
        return str(name) == str(other) or self.additional_load_safe_name(name) == self.additional_load_safe_name(other)

    def additional_load_name_from_entity(self, entity_id):
        """
        Return additional load forecast name from a binary sensor or button entity id.
        """
        marker = "_load_forecast_delta_"
        if not entity_id or marker not in entity_id:
            return None
        safe_name = entity_id.split(marker, 1)[1]
        if entity_id.startswith("button.") and safe_name.endswith("_delete"):
            safe_name = safe_name[: -len("_delete")]
        for name in list(self.house_load_additional_forecasts) + [name for name, _ in self.additional_load_api_commands()]:
            if self.additional_load_safe_name(name) == safe_name:
                return str(name)
        return safe_name

    def additional_load_command_name(self, value):
        """
        Return the forecast name from a load_forecast_delta_api command.
        """
        return value.split("?", 1)[0].split("=", 1)[0].replace("[", "").replace("]", "")

    def additional_load_command_args(self, value):
        """
        Return a load_forecast_delta_api command name and query arguments.

        Internal keys (leading underscore) are dropped, apart from _requested_start, the absolute start a stored
        one-shot command is planned from.
        """
        value = value.replace("[", "").replace("]", "")
        if "?" not in value:
            return self.additional_load_command_name(value), {}
        name, command_args = value.split("?", 1)
        args = {}
        for arg in command_args.split("&"):
            arg_split = arg.split("=", 1)
            if len(arg_split) > 1:
                args[arg_split[0]] = arg_split[1]
            else:
                args[arg_split[0]] = True
        args = {key: arg_value for key, arg_value in args.items() if not str(key).startswith("_") or key == "_requested_start"}
        return name, args

    def additional_load_build_api_command(self, name, args):
        """
        Build a load_forecast_delta_api command from a name and arguments.
        """
        if not args:
            return str(name)
        return "{}?{}".format(name, "&".join("{}={}".format(key, value) if value is not True else key for key, value in args.items()))

    def additional_load_api_commands(self):
        """
        Return the stored load_forecast_delta_api commands as (name, args) pairs, in order.
        """
        item = self.config_index.get("load_forecast_delta_api")
        values = ((item.get("value", "") or "") if item else "").replace("+", "")
        return [self.additional_load_command_args(value) for value in values.split(",") if value and value != "off"]

    def additional_load_store_api_commands(self, commands):
        """
        Write (name, args) pairs back as the stored load_forecast_delta_api commands.
        """
        values = [self.additional_load_build_api_command(name, args) for name, args in commands]
        self.api_select_update("load_forecast_delta_api", new_value="+" + ",".join(values) if values else "off")

    def has_additional_load_api_command(self, name):
        """
        Return True if a named forecast command is active in the load_forecast_delta_api selector.
        """
        return any(self.additional_load_names_match(command_name, name) for command_name, _ in self.additional_load_api_commands())

    def remove_additional_load_api_commands(self, names):
        """
        Remove the named forecast commands from the load_forecast_delta_api selector.

        Matches by name, not by the full string: a stored command carries the _requested_start it was given on
        receipt, so the string an automation sends back to remove it no longer matches it exactly.
        """
        commands = self.additional_load_api_commands()
        kept = [(command_name, args) for command_name, args in commands if not any(self.additional_load_names_match(command_name, name) for name in names)]
        if len(kept) != len(commands):
            self.additional_load_store_api_commands(kept)

    def additional_load_minutes_to_stamp(self, minutes):
        """
        Convert forecast minutes from midnight into a durable timestamp string.
        """
        midnight_utc, _ = self.additional_load_time_origin()
        return str(int((midnight_utc + timedelta(minutes=int(minutes))).timestamp()))

    def additional_load_stamp_to_minutes(self, stamp):
        """
        Convert a durable timestamp string into forecast minutes from the current midnight.
        """
        if stamp is None:
            return None
        midnight_utc, _ = self.additional_load_time_origin()
        if str(stamp).isdigit():
            try:
                stamp_datetime = datetime.fromtimestamp(int(stamp), tz=midnight_utc.tzinfo)
            except (ValueError, TypeError, OverflowError):
                return None
        else:
            stamp_datetime = self.additional_load_parse_datetime(stamp)
        if stamp_datetime is None:
            return None
        try:
            return int((stamp_datetime - midnight_utc).total_seconds() / 60)
        except TypeError:
            return None

    def additional_load_minutes_to_iso(self, minutes):
        """
        Convert forecast minutes from midnight into an ISO timestamp.
        """
        midnight_utc, _ = self.additional_load_time_origin()
        return (midnight_utc + timedelta(minutes=minutes)).isoformat() if minutes is not None else None

    def additional_load_now_slot(self):
        """
        Return the start of the current plan slot, in minutes from midnight.
        """
        plan_interval = self.get_arg("plan_interval_minutes", 30)
        _, minutes_now = self.additional_load_time_origin()
        return int(minutes_now / plan_interval) * plan_interval

    def additional_load_yaml_items(self, report=True):
        """
        Return the apps.yaml house_load_additional_forecast entries, skipping any whose HA-safe name repeats an earlier one.
        """
        config = self.get_arg("house_load_additional_forecast", [], indirect=False)
        if not config:
            config = []
        if isinstance(config, dict):
            config = [config]
        if isinstance(config, str):
            if report:
                self.log("Warn: house_load_additional_forecast should be a list of dictionaries")
            return []

        forecast_items = []
        safe_names = {}
        for load_item in config:
            if not isinstance(load_item, dict):
                if report:
                    self.log("Warn: Bad house_load_additional_forecast item {}, expected dictionary".format(load_item))
                continue
            load_item = load_item.copy()
            name = load_item.get("name", "")
            safe_name = self.additional_load_safe_name(name)
            if safe_name in safe_names:
                if report:
                    warning = "Warn: Duplicate house_load_additional_forecast safe name {} for {} conflicts with {}, skipping".format(safe_name, name, safe_names[safe_name])
                    self.log(warning)
                    self.record_status(warning, had_errors=True)
                continue
            safe_names[safe_name] = name
            load_item["_source"] = "yaml"
            forecast_items.append(load_item)
        return forecast_items

    def additional_load_merge(self, load_item, args):
        """
        Return a copy of a YAML load with an API command's arguments applied over it.
        """
        merged = dict(load_item)
        # An override that sets only one of duration / end_time replaces the YAML's other one,
        # rather than leaving both set with the window and the slot count disagreeing
        if "duration" in args and "end_time" not in args:
            merged.pop("end_time", None)
        if "end_time" in args and "duration" not in args:
            merged.pop("duration", None)
        merged.update(args)
        return merged

    def additional_load_api_item(self, name, args):
        """
        Return the load an API command describes: its arguments over the YAML entry of the same name, if any.
        """
        item = {"name": name}
        for load_item in self.additional_load_yaml_items(report=False):
            if str(load_item.get("name", "")) == str(name):
                item = load_item
                break
        merged = self.additional_load_merge(item, args)
        merged["_source"] = "api"
        merged["_api_start_time"] = "start_time" in args
        return merged

    def additional_load_anchor_command(self, name, args, previous_args=None):
        """
        Return a one-shot API command's arguments with _requested_start, the absolute start it is planned from.

        It is fixed once, when the command arrives, so the load neither moves at midnight nor repeats: without a
        start_time that is the current plan slot, with one (its own or its YAML entry's) the occurrence running now,
        else the next. A command's own start_time with a weekday ("Mon 13:00") picks that day's occurrence instead; a
        weekday inherited from the YAML entry is refused. A command
        re-sent while active without a start_time keeps the start it was first given.
        """
        args = dict(args)
        if "start_time" not in args and previous_args and "_requested_start" in previous_args:
            args["_requested_start"] = previous_args["_requested_start"]
        if self.additional_load_stamp_to_minutes(args.get("_requested_start")) is not None:
            return args
        args.pop("_requested_start", None)
        load_item = self.additional_load_api_item(name, args)
        minutes_now_slot = self.additional_load_now_slot()
        # A day is only honoured when this command gave the start_time: one inherited from the YAML entry is refused there too
        start_day, start_time_minutes = self.get_additional_load_day_and_time(load_item, "start_time", allow_day=load_item["_api_start_time"]) if "start_time" in load_item else (None, None)
        if start_time_minutes is None:
            start_minutes = minutes_now_slot
        else:
            end_time_minutes = self.get_additional_load_time_minutes(load_item, "end_time") if "end_time" in load_item else None
            duration_minutes = self.additional_load_duration_minutes(self.get_additional_load_float(load_item, "duration", 0.0))
            span = self.additional_load_window_span(start_time_minutes, end_time_minutes, duration_minutes)
            if start_day is None:
                start_minutes, _ = self.additional_load_occurrence(start_time_minutes, start_time_minutes + span, minutes_now_slot)
            else:
                # That weekday's window this week, read as a weekly window: the one running now (even if it began on
                # that weekday and crossed midnight into today), else the next, which is next week once today's has ended
                midnight_utc, _ = self.additional_load_time_origin()
                start_time_minutes += ((start_day - midnight_utc.weekday()) % 7) * 24 * 60
                start_minutes, _ = self.additional_load_occurrence(start_time_minutes, start_time_minutes + span, minutes_now_slot, period=7 * 24 * 60)
                if self.forecast_minutes and start_minutes - minutes_now_slot >= self.forecast_minutes:
                    self.log("Additional load forecast {} starts at {}, beyond the {} hour plan; it will be planned once it is in range".format(name, self.additional_load_minutes_to_iso(start_minutes), dp2(self.forecast_minutes / 60.0)))
        args["_requested_start"] = self.additional_load_minutes_to_stamp(start_minutes)
        return args

    def additional_load_api_select(self, value):
        """
        Handle a load_forecast_delta_api selection before it is stored.

        Returns the command to store, with its start anchored, or None when the selection was a removal or is invalid.
        """
        name = self.additional_load_command_name(value)
        if "[" in value:
            self.remove_additional_load_api_commands([name])
            return None
        if "?" not in value or not name:
            self.log("Warn: Bad load_forecast_delta_api command {}, expected name?start_time=...&duration=...".format(value))
            return None
        name, args = self.additional_load_command_args(value)
        previous = next(((stored_name, stored_args) for stored_name, stored_args in self.additional_load_api_commands() if self.additional_load_names_match(stored_name, name)), None)
        previous_args = previous[1] if previous else None
        if previous and str(previous[0]) != str(name):
            # api_select_update() replaces only a command with exactly the same name, so drop one that differs only in
            # case or punctuation; left in place it would win the safe-name check and the new command would be ignored
            self.remove_additional_load_api_commands([name])
        # api_select_update() keeps one command per name, so this replaces any earlier one
        return self.additional_load_build_api_command(name, self.additional_load_anchor_command(name, args, previous_args))

    def delete_additional_load_forecast(self, name):
        """
        Delete a named one-shot additional load forecast; returns True if it was active.
        """
        active = self.has_additional_load_api_command(name)
        if active:
            self.remove_additional_load_api_commands([name])
        else:
            self.log("Warn: Ignoring delete for inactive additional load forecast {}".format(name))
        self.unpublish_additional_load_name(name)
        return active

    def unpublish_additional_load_name(self, name):
        """
        Remove stale additional load forecast entities for a named forecast without replanning.
        """
        for entity_id in [self.additional_load_entity_name(name), self.additional_load_delete_entity_name(name)]:
            self.unpublish_additional_load_entity(entity_id)
            if hasattr(self, "house_load_additional_forecast_entities"):
                self.house_load_additional_forecast_entities.discard(entity_id)

    def additional_load_slot_energies(self, energy_total, slot_energy, weights, weight_total, period, slot_minutes, plan_interval):
        """
        Return the published slot energy and adjustment rate for one forecast slot.
        """
        if energy_total is not None:
            target_energy = dp4(energy_total * weights[period] / weight_total) if weight_total else 0.0
        else:
            target_energy = dp4(slot_energy * weights[period])
        adjustment_energy = dp4(target_energy * plan_interval / float(slot_minutes)) if slot_minutes else 0.0
        return target_energy, adjustment_energy

    def get_additional_load_window(self, load_item, duration, minutes_now_slot):
        """
        Return start/end minutes for a fixed additional load.

        A YAML load repeats daily; an API load is pinned to the absolute start it was given on receipt.
        """
        # Only an API command's own start_time may carry a day, not one inherited from the YAML entry it overrides
        allow_day = load_item.get("_source", "yaml") != "yaml" and load_item.get("_api_start_time", False)
        _, start_time_minutes = self.get_additional_load_day_and_time(load_item, "start_time", allow_day=allow_day) if "start_time" in load_item else (None, None)
        end_time_minutes = self.get_additional_load_time_minutes(load_item, "end_time") if "end_time" in load_item else None
        duration_minutes = self.additional_load_duration_minutes(duration)
        if "start_time" in load_item and start_time_minutes is None:
            # Unparseable start_time: the load stays off
            return None, end_time_minutes
        if load_item.get("_source", "yaml") != "yaml":
            start_minutes = self.additional_load_stamp_to_minutes(load_item.get("_requested_start"))
        elif start_time_minutes is not None:
            start_minutes = start_time_minutes
        else:
            return None, end_time_minutes
        if start_minutes is None:
            return None, end_time_minutes
        end_minutes = start_minutes + self.additional_load_window_span(start_minutes, end_time_minutes, duration_minutes)
        if load_item.get("_source", "yaml") != "yaml":
            return start_minutes, end_minutes
        return self.additional_load_occurrence(start_minutes, end_minutes, minutes_now_slot)

    def additional_load_window_span(self, start_minutes, end_time_minutes, duration_minutes):
        """
        Return a window's length in minutes: from start to the next end_time, or the duration when no end_time is set.
        """
        if end_time_minutes is None:
            return duration_minutes
        span = (end_time_minutes - start_minutes) % (24 * 60)
        return span if span > 0 else 24 * 60

    def additional_load_occurrence(self, start_minutes, end_minutes, minutes_now_slot, period=24 * 60):
        """
        Pick the occurrence of a repeating window to plan: the previous one while it is still running, else this one, else the next.

        The period is a day unless given, so by default that is yesterday's, today's or tomorrow's.
        """
        if end_minutes - period > minutes_now_slot:
            # Crossed midnight and still running, e.g. 23:00-01:00 seen at 00:30
            return start_minutes - period, end_minutes - period
        if end_minutes <= minutes_now_slot:
            return start_minutes + period, end_minutes + period
        return start_minutes, end_minutes

    def additional_load_anchored_api_commands(self):
        """
        Return the stored API commands, anchoring any that arrived without a _requested_start.

        Commands are anchored as they are selected, so this only catches ones stored by an earlier version.
        """
        commands = []
        changed = False
        for name, args in self.additional_load_api_commands():
            if args and name and "_requested_start" not in args:
                args = self.additional_load_anchor_command(name, args)
                changed = True
            commands.append((name, args))
        if changed:
            self.additional_load_store_api_commands(commands)
        return commands

    def rebuild_additional_load_forecasts(self):
        """
        Rebuild and publish the named additional load forecasts, once per update cycle.
        """
        load_adjust, self.house_load_additional_forecasts = self.fetch_additional_load_forecast()
        self.house_load_additional_forecast_adjust = self.additional_load_keep_elapsed(load_adjust)
        self.publish_additional_load_forecasts()

    def additional_load_keep_elapsed(self, load_adjust):
        """
        Return load_adjust with the minutes of today that have passed carried over from the last rebuild.

        The forecast only covers slots that have not ended, but today's predicted and adjusted load totals
        (load_today_comparison) cover the whole day, so named loads that have run, including one-shot API loads that
        have since expired, are remembered until midnight. The plan starts at minutes_now and never reads them.
        """
        midnight_utc, _ = self.additional_load_time_origin()
        day = midnight_utc.isoformat()
        minutes_now_slot = self.additional_load_now_slot()
        previous = getattr(self, "house_load_additional_forecast_today", None) or {}
        combined = dict(load_adjust)
        if previous.get("day") == day:
            for minute, energy in previous.get("adjust", {}).items():
                if minute < minutes_now_slot and minute not in combined:
                    combined[minute] = energy
        self.house_load_additional_forecast_today = {"day": day, "adjust": combined}
        return combined

    def get_additional_load_forecast_config(self):
        """
        Return additional load forecast config with API commands applied over the YAML entries by name.
        """
        forecast_items = self.additional_load_yaml_items()
        safe_names = {self.additional_load_safe_name(load_item.get("name", "")): load_item.get("name", "") for load_item in forecast_items}

        for name, args in self.additional_load_anchored_api_commands():
            if not name or "_requested_start" not in args:
                self.log("Warn: Bad load_forecast_delta_api command {}, expected name?start_time=...&duration=...".format(self.additional_load_build_api_command(name, args)))
                continue
            safe_name = self.additional_load_safe_name(name)
            if safe_name in safe_names and str(safe_names[safe_name]) != str(name):
                warning = "Warn: Duplicate load_forecast_delta_api safe name {} for {} conflicts with {}, skipping".format(safe_name, name, safe_names[safe_name])
                self.log(warning)
                self.record_status(warning, had_errors=True)
                continue
            for index, load_item in enumerate(forecast_items):
                if str(load_item.get("name", "")) == str(name):
                    forecast_items[index] = self.additional_load_merge(load_item, args)
                    forecast_items[index]["_source"] = "api"
                    forecast_items[index]["_api_start_time"] = "start_time" in args
                    break
            else:
                forecast_items.append(dict(args, name=name, _source="api", _api_start_time="start_time" in args))
                safe_names[safe_name] = name
        return forecast_items

    def fetch_additional_load_forecast(self):
        """
        Build per-minute additional load adjustments from named forecast config.

        One-shot API loads whose window has ended are removed from the selector here.
        """
        load_adjust = {}
        forecasts = {}
        expired = []
        plan_interval = self.get_arg("plan_interval_minutes", 30)
        minutes_now_slot = self.additional_load_now_slot()

        for load_item in self.get_additional_load_forecast_config():
            name = load_item.get("name")
            if not name:
                self.log("Warn: house_load_additional_forecast item missing name")
                continue
            name = str(name)
            mode = str(self.resolve_arg("mode", load_item.get("mode", "fixed"), "fixed")).lower()
            if mode != "fixed":
                self.log("Warn: Unsupported mode {} provided in house_load_additional_forecast {}, only fixed loads are supported".format(mode, name))
                continue
            enabled = self.get_additional_load_bool(load_item, "enabled", True)
            duration_configured = "duration" in load_item
            duration = self.get_additional_load_float(load_item, "duration", 0.0)
            slot_energy = self.get_additional_load_float(load_item, "slot_energy", 0.0)
            energy_total = self.get_additional_load_float(load_item, "energy", 0.0) if "energy" in load_item else None
            if (energy_total is not None and energy_total < 0) or (energy_total is None and slot_energy < 0):
                # A negative energy would publish an active load that add_additional_load_to_step_data() then drops
                warning = "Warn: Negative energy for house_load_additional_forecast {} is not supported, treating it as off".format(name)
                self.log(warning)
                self.record_status(warning, had_errors=True)
                energy_total = 0.0 if energy_total is not None else None
                slot_energy = 0.0
            weighting = self.additional_load_weighting_value(load_item.get("weighting", None))
            source = load_item.get("_source", "yaml")
            auto_expire = source != "yaml"
            start_minutes, end_minutes = self.get_additional_load_window(load_item, duration, minutes_now_slot)
            if auto_expire and end_minutes is not None and start_minutes is not None and end_minutes <= minutes_now_slot:
                expired.append(name)
                continue
            if start_minutes is not None and end_minutes is not None and ("end_time" in load_item or (duration <= 0 and not duration_configured)):
                # end_time sets the window, so the slot count follows it even when a duration is also given
                duration = (end_minutes - start_minutes) / 60.0
            duration_minutes = self.additional_load_duration_minutes(duration)
            periods = (duration_minutes + plan_interval - 1) // plan_interval if duration_minutes > 0 else 0
            weights = self.parse_additional_load_weighting(weighting, periods)
            weight_total = sum(weights)

            if source == "yaml" and energy_total is None and slot_energy == 0 and duration == 0 and not duration_configured:
                continue

            forecast = {
                "entity_id": self.additional_load_entity_name(name),
                "state": "off",
                "target_times": [],
                "enabled": enabled,
                "mode": mode,
                "energy": energy_total,
                "slot_energy": slot_energy,
                "duration": duration,
                "weighting": weighting,
                "load_mode": "total_energy" if energy_total is not None else "slot_energy",
                "plan_interval_minutes": plan_interval,
                "slots": 0,
                "total_energy": 0.0,
                "requested_start": self.additional_load_minutes_to_iso(start_minutes),
                "requested_end": self.additional_load_minutes_to_iso(end_minutes),
                "source": source,
                "auto_expire": auto_expire,
                "expires_at": self.additional_load_minutes_to_iso(end_minutes) if auto_expire else None,
            }
            forecasts[name] = forecast
            if not enabled or start_minutes is None or (energy_total is None and slot_energy == 0) or (energy_total == 0) or duration == 0 or end_minutes is None:
                continue

            # A YAML load repeats daily, so it is added on every day the plan reaches; an API load runs once
            occurrence_starts = [start_minutes]
            while source == "yaml" and occurrence_starts[-1] + 24 * 60 - minutes_now_slot < self.forecast_minutes:
                occurrence_starts.append(occurrence_starts[-1] + 24 * 60)
            total_energy = 0.0
            for occurrence_start in occurrence_starts:
                occurrence_end = occurrence_start + (end_minutes - start_minutes)
                for period in range(periods):
                    slot_start = occurrence_start + period * plan_interval
                    slot_end = min(slot_start + plan_interval, occurrence_end)
                    slot_minutes = slot_end - slot_start
                    if slot_minutes <= 0:
                        continue
                    energy, adjustment_energy = self.additional_load_slot_energies(energy_total, slot_energy, weights, weight_total, period, slot_minutes, plan_interval)
                    if slot_end <= minutes_now_slot:
                        continue
                    if (slot_start - minutes_now_slot) >= self.forecast_minutes:
                        continue
                    total_energy += energy
                    for minute in range(slot_start, slot_end):
                        load_adjust[minute] = dp4(load_adjust.get(minute, 0.0) + adjustment_energy)
                    forecast["target_times"].append(
                        {
                            "start": self.additional_load_minutes_to_iso(slot_start),
                            "end": self.additional_load_minutes_to_iso(slot_end),
                            "energy": energy,
                        }
                    )
            forecast["slots"] = len(forecast["target_times"])
            forecast["total_energy"] = dp4(total_energy)
            forecast["state"] = "on" if forecast["target_times"] else "off"

        if expired:
            for name in expired:
                self.log("Expired additional load forecast {}".format(name))
                self.unpublish_additional_load_name(name)
            self.remove_additional_load_api_commands(expired)
        return load_adjust, forecasts

    def publish_additional_load_forecasts(self):
        """
        Publish named additional load forecast binary sensors for visibility and automation targeting.
        """
        if not hasattr(self, "house_load_additional_forecast_entities"):
            # First publish since Predbat started: adopt what an earlier run left behind, so a load removed
            # across a restart is unpublished below instead of lingering (in HA, or forever in a DB-primary store)
            self.house_load_additional_forecast_entities = self.find_existing_additional_load_entities()
        published_entities = set()
        for name, forecast in self.house_load_additional_forecasts.items():
            attributes = {"friendly_name": "Predbat load forecast delta {}".format(name), "icon": "mdi:home-lightning-bolt", "name": name}
            attributes.update({key: value for key, value in forecast.items() if key not in ("entity_id", "state")})
            self.dashboard_item(forecast["entity_id"], state=forecast["state"], attributes=attributes)
            published_entities.add(forecast["entity_id"])
            if forecast["source"] != "yaml":
                delete_entity = self.additional_load_delete_entity_name(name)
                self.dashboard_item(
                    delete_entity,
                    state="idle",
                    attributes={
                        "friendly_name": "Delete Predbat load forecast delta {}".format(name),
                        "icon": "mdi:delete",
                        "name": name,
                        "source": forecast["source"],
                    },
                )
                published_entities.add(delete_entity)
        for entity_id in self.house_load_additional_forecast_entities - published_entities:
            self.unpublish_additional_load_entity(entity_id)
        self.house_load_additional_forecast_entities = published_entities

    def find_existing_additional_load_entities(self):
        """
        Return the additional load forecast entities, for this prefix, already present in the state store.
        """
        states = self.get_state_wrapper() if hasattr(self, "get_state_wrapper") else None
        if not isinstance(states, dict):
            return set()
        sensor_prefix = "binary_sensor.{}_load_forecast_delta_".format(self.prefix)
        button_prefix = "button.{}_load_forecast_delta_".format(self.prefix)
        existing = set()
        for entity_id in states:
            entity_id = str(entity_id).lower()
            if entity_id.startswith(sensor_prefix) or (entity_id.startswith(button_prefix) and entity_id.endswith("_delete")):
                existing.add(entity_id)
        return existing

    def unpublish_additional_load_entity(self, entity_id):
        """
        Remove a stale additional load forecast entity from HA and the local dashboard cache.
        """
        if hasattr(self, "delete_state_wrapper"):
            self.delete_state_wrapper(entity_id)
        self.dashboard_values.pop(entity_id, None)
        self.dashboard_index_app.pop(entity_id, None)
        if entity_id in self.dashboard_index:
            self.dashboard_index.remove(entity_id)

    def add_additional_load_to_step_data(self, load_minutes_step, load_adjust):
        """
        Add absolute-minute additional load adjustment into prediction step data.
        """
        modified_load = copy.deepcopy(load_minutes_step)
        if not load_adjust:
            return modified_load
        for minute_relative in range(0, self.forecast_minutes, PREDICT_STEP):
            minute_absolute = self.minutes_now + minute_relative
            bucket_energy = 0
            for offset in range(PREDICT_STEP):
                bucket_energy += load_adjust.get(minute_absolute + offset, 0.0) / float(self.plan_interval_minutes)
            if bucket_energy <= 0:
                continue
            modified_load[minute_relative] = dp4(modified_load.get(minute_relative, 0.0) + bucket_energy)
        return modified_load

    def additional_load_plan_time(self, timestamp):
        """
        Return a compact local time string for an additional load timestamp.
        """
        return datetime.fromisoformat(timestamp).strftime("%H:%M")

    def get_additional_load_text(self):
        """
        Return a textual summary of fixed additional load forecasts.
        """
        planned_loads = []
        for name, forecast in sorted(getattr(self, "house_load_additional_forecasts", {}).items()):
            if not forecast.get("enabled", False):
                continue
            target_times = forecast.get("target_times", [])
            total_energy = forecast.get("total_energy", 0.0)
            if not target_times or total_energy <= 0:
                continue
            start = target_times[0].get("start")
            if not start:
                continue
            # A daily load can be planned on more than one day: describe the next run only
            next_day = datetime.fromisoformat(start) + timedelta(days=1)
            next_run = [slot for slot in target_times if slot.get("start") and datetime.fromisoformat(slot["start"]) < next_day]
            end = next_run[-1].get("end")
            if not end:
                continue
            total_energy = sum(slot.get("energy", 0.0) for slot in next_run)
            text = "{} from {} to {} using {:.2f} kWh is planned".format(name, self.additional_load_plan_time(start), self.additional_load_plan_time(end), dp2(total_energy))
            planned_loads.append(
                {
                    "name": name,
                    "start": start,
                    "end": end,
                    "status": "planned",
                    "text": text,
                }
            )

        if not planned_loads:
            return ""

        planned_loads = sorted(planned_loads, key=lambda load: load["start"])
        if len(planned_loads) == 1:
            return "- Additional load {}.\n".format(planned_loads[0]["text"])
        return "- Additional loads are planned: {}.\n".format("; ".join(load["text"] for load in planned_loads))
