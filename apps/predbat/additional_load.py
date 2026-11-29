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
from utils import dp2, dp4, time_string_to_stamp, minutes_to_time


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
        value = load_item.get(key, default)
        if value is None:
            return None
        value = self.resolve_arg(key, value, default)
        if value is None:
            return None
        value = str(value)
        if value.count(":") < 2:
            value += ":00"
        try:
            stamp = time_string_to_stamp(value)
        except (ValueError, TypeError):
            stamp = None
        if stamp is None:
            # time_string_to_stamp() returns None rather than raising for an unparseable time ("8pm", or a sensor
            # reading "unknown"); passing that on to minutes_to_time() raised and aborted every update cycle
            self.log("Warn: Bad {} {} provided in house_load_additional_forecast".format(key, value))
            self.record_status("Warn: Bad {} {} provided in house_load_additional_forecast".format(key, value), had_errors=True)
            return None
        return minutes_to_time(stamp, time_string_to_stamp("00:00:00"))

    def additional_load_time_origin(self):
        """
        Return (midnight, minutes_now) for additional load forecasts, derived from now_utc.

        Select and button events rebuild forecasts on an event thread, while calculate_yesterday()
        temporarily rewrites self.midnight_utc / self.minutes_now on the shared instance (#4900).
        """
        if getattr(self, "now_utc", None) is None:
            return self.midnight_utc, self.minutes_now
        return self.manual_time_origin()

    def additional_load_weighting_value(self, weighting):
        """
        Return a weighting as given when it is a literal list of numbers, otherwise resolve it as an entity.
        """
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

    def additional_load_name_from_entity(self, entity_id):
        """
        Return additional load forecast name from a binary sensor or button entity id.
        """
        marker = "_load_forecast_delta_"
        if entity_id and marker in entity_id:
            safe_name = entity_id.split(marker, 1)[1]
            if entity_id.startswith("button.") and safe_name.endswith("_delete"):
                safe_name = safe_name[: -len("_delete")]
            for name in list(getattr(self, "house_load_additional_forecasts", {}).keys()) + list(getattr(self, "house_load_additional_forecast_overrides", {}).keys()):
                if self.additional_load_safe_name(name) == safe_name:
                    return str(name)
            return self.resolve_additional_load_name(safe_name)
        return None

    def additional_load_command_name(self, value):
        """
        Return the forecast name from a load_forecast_delta_api command.
        """
        return value.split("?", 1)[0].split("=", 1)[0].replace("[", "").replace("]", "")

    def additional_load_state_metadata_keys(self):
        """
        Return metadata keys small enough to persist safely in the selector state.
        """
        return ["_requested_start", "_expires_at"]

    def additional_load_command_args(self, value):
        """
        Return a load_forecast_delta_api command name and query arguments.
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
        args = {key: arg_value for key, arg_value in args.items() if not str(key).startswith("_") or key in self.additional_load_state_metadata_keys()}
        return name, args

    def additional_load_build_api_command(self, name, args):
        """
        Build a load_forecast_delta_api command from a name and arguments.
        """
        return "{}?{}".format(name, "&".join("{}={}".format(key, value) if value is not True else key for key, value in args.items()))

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

    def additional_load_forecast_record(
        self,
        entity_id,
        enabled,
        mode,
        energy_total,
        slot_energy,
        duration,
        weighting,
        load_mode,
        plan_interval,
        requested_start_minutes,
        requested_end_minutes,
        periods,
        weights,
        weight_total,
        source,
        auto_expire,
        expires_minutes,
        target_times=None,
        total_energy=0.0,
        state=None,
    ):
        """
        Build the published and internal metadata for one additional load forecast.
        """
        if target_times is None:
            target_times = []
        if state is None:
            state = "on" if target_times else "off"
        return {
            "entity_id": entity_id,
            "state": state,
            "target_times": target_times,
            "enabled": enabled,
            "mode": mode,
            "energy": energy_total,
            "slot_energy": slot_energy,
            "duration": duration,
            "weighting": weighting,
            "load_mode": load_mode,
            "plan_interval_minutes": plan_interval,
            "slots": len(target_times),
            "total_energy": dp4(total_energy),
            "requested_start": self.additional_load_minutes_to_iso(requested_start_minutes),
            "requested_end": self.additional_load_minutes_to_iso(requested_end_minutes),
            "source": source,
            "auto_expire": auto_expire,
            "expires_at": self.additional_load_minutes_to_iso(expires_minutes),
            "_requested_start_minutes": requested_start_minutes,
            "_requested_end_minutes": requested_end_minutes,
            "_periods": periods,
            "_weights": weights,
            "_weight_total": weight_total,
        }

    def additional_load_api_metadata(self, name):
        """
        Return persisted hidden metadata for a stored load_forecast_delta_api command.
        """
        item = self.config_index.get("load_forecast_delta_api") if "load_forecast_delta_api" in self.config_index else None
        if not item:
            return {}
        values = (item.get("value", "") or "").replace("+", "")
        for value in values.split(",") if values else []:
            command_name, args = self.additional_load_command_args(value)
            if command_name == name or self.additional_load_safe_name(command_name) == self.additional_load_safe_name(name):
                return {key: value for key, value in args.items() if key in self.additional_load_state_metadata_keys()}
        return {}

    def preserve_additional_load_api_metadata(self, value):
        """
        Preserve hidden one-shot metadata when an active API command is sent again.
        """
        name, args = self.additional_load_command_args(value)
        metadata = self.additional_load_api_metadata(name)
        # Only the frozen start of a load sent without start_time is carried across. _expires_at is derived from
        # the window, which the new command may move or lengthen, so it is recomputed rather than kept.
        if "start_time" in args or "_requested_start" not in metadata:
            return value
        args.setdefault("_requested_start", metadata["_requested_start"])
        return self.additional_load_build_api_command(name, args)

    def remove_additional_load_runtime_override(self, name):
        """
        Remove runtime metadata for a forecast name or HA-safe equivalent.
        """
        safe_name = self.additional_load_safe_name(name)
        removed = False
        for override_name in list(self.house_load_additional_forecast_overrides):
            if str(override_name) == str(name) or self.additional_load_safe_name(override_name) == safe_name:
                self.house_load_additional_forecast_overrides.pop(override_name, None)
                removed = True
        return removed

    def update_additional_load_api_command_metadata(self, name, metadata):
        """
        Persist one-shot runtime metadata into the stored API selector command.
        """
        item = self.config_index.get("load_forecast_delta_api") if "load_forecast_delta_api" in self.config_index else None
        if not item:
            return
        values = (item.get("value", "") or "").replace("+", "")
        if not values:
            return
        changed = False
        new_values = []
        for value in values.split(","):
            if value == "off":
                continue
            command_name, args = self.additional_load_command_args(value)
            if command_name == name or self.additional_load_safe_name(command_name) == self.additional_load_safe_name(name):
                for key, metadata_value in metadata.items():
                    if key not in self.additional_load_state_metadata_keys():
                        continue
                    if metadata_value is not None and args.get(key) != str(metadata_value):
                        args[key] = str(metadata_value)
                        changed = True
                value = self.additional_load_build_api_command(command_name, args)
            new_values.append(value)
        if changed:
            self.api_select_update("load_forecast_delta_api", new_value="+" + ",".join(new_values) if new_values else "off")

    def resolve_additional_load_name(self, name):
        """
        Resolve a forecast name or safe entity suffix to the active configured name.
        """
        name = str(name)
        safe_name = self.additional_load_safe_name(name)
        candidates = list(getattr(self, "house_load_additional_forecasts", {}).keys()) + list(getattr(self, "house_load_additional_forecast_overrides", {}).keys())
        item = self.config_index.get("load_forecast_delta_api") if "load_forecast_delta_api" in self.config_index else None
        if item:
            values = (item.get("value", "") or "").replace("+", "")
            candidates += [self.additional_load_command_name(value) for value in values.split(",") if value and value != "off"]
        for candidate in candidates:
            if str(candidate) == name or self.additional_load_safe_name(candidate) == safe_name:
                return str(candidate)
        return name

    def delete_additional_load_forecast(self, name):
        """
        Delete a named one-shot additional load forecast.
        """
        with self.additional_load_lock:
            name = self.resolve_additional_load_name(name)
            if not self.has_additional_load_api_command(name) and name not in self.house_load_additional_forecast_overrides:
                self.log("Warn: Ignoring delete for inactive additional load forecast {}".format(name))
                self.unpublish_additional_load_name(name)
                return False
            self.remove_additional_load_runtime_override(name)
            self.remove_additional_load_api_command(name)
            self.refresh_additional_load_forecast_api()
            return True

    def unpublish_additional_load_name(self, name):
        """
        Remove stale additional load forecast entities for a named forecast without replanning.
        """
        for entity_id in [self.additional_load_entity_name(name), self.additional_load_delete_entity_name(name)]:
            self.unpublish_additional_load_entity(entity_id)
            if hasattr(self, "house_load_additional_forecast_entities"):
                self.house_load_additional_forecast_entities.discard(entity_id)

    def has_additional_load_api_command(self, name):
        """
        Return True if a named forecast command is active in the load_forecast_delta_api selector.
        """
        item = self.config_index.get("load_forecast_delta_api") if "load_forecast_delta_api" in self.config_index else None
        if not item:
            return False
        values = item.get("value", "") or ""
        values = values.replace("+", "")
        values_list = values.split(",") if values else []
        for value in values_list:
            if value == "off":
                continue
            command_name = self.additional_load_command_name(value)
            if command_name == name or self.additional_load_safe_name(command_name) == self.additional_load_safe_name(name):
                return True
        return False

    def remove_additional_load_api_command(self, name):
        """
        Remove a named forecast command from the load_forecast_delta_api selector.
        """
        item = self.config_index.get("load_forecast_delta_api") if "load_forecast_delta_api" in self.config_index else None
        if not item:
            return
        values = item.get("value", "") or ""
        values = values.replace("+", "")
        values_list = values.split(",") if values else []
        new_values_list = []
        for value in values_list:
            if value == "off":
                continue
            command_name = self.additional_load_command_name(value)
            if command_name != name and self.additional_load_safe_name(command_name) != self.additional_load_safe_name(name):
                new_values_list.append(value)
        new_value = "+" + ",".join(new_values_list) if new_values_list else "off"
        self.api_select_update("load_forecast_delta_api", new_value=new_value)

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
        """
        explicit_start = "start_time" in load_item
        start_time_minutes = self.get_additional_load_time_minutes(load_item, "start_time") if explicit_start else None
        end_time_minutes = self.get_additional_load_time_minutes(load_item, "end_time") if "end_time" in load_item else None
        duration_minutes = self.additional_load_duration_minutes(duration)
        anchored_start = load_item.get("_requested_start_minutes", None) if load_item.get("_source", "yaml") != "yaml" else None
        # An API override without start_time merged into a YAML entry that has one keeps the YAML's daily start
        use_anchor = (start_time_minutes is not None and load_item.get("_anchored_start", False)) or not explicit_start

        if anchored_start is not None and use_anchor:
            # A one-shot API load is pinned to the absolute start fixed when it was received; it never repeats,
            # so it is not moved to another day once it ends (expiry removes it instead)
            span_from = start_time_minutes if start_time_minutes is not None else anchored_start
            span = self.additional_load_window_span(span_from, end_time_minutes, duration_minutes)
            return anchored_start, anchored_start + span

        start_minutes = start_time_minutes if explicit_start else load_item.get("_requested_start_minutes", None)
        if start_minutes is None:
            return None, end_time_minutes
        return self.additional_load_occurrence(start_minutes, start_minutes + self.additional_load_window_span(start_minutes, end_time_minutes, duration_minutes), minutes_now_slot)

    def additional_load_window_span(self, start_minutes, end_time_minutes, duration_minutes):
        """
        Return a window's length in minutes: from start to the next end_time, or the duration when no end_time is set.
        """
        if end_time_minutes is None:
            return duration_minutes
        span = (end_time_minutes - start_minutes) % (24 * 60)
        return span if span > 0 else 24 * 60

    def additional_load_occurrence(self, start_minutes, end_minutes, minutes_now_slot):
        """
        Pick the occurrence of a daily window to plan: yesterday's while it is still running, else today's, else tomorrow's.
        """
        if end_minutes - 24 * 60 > minutes_now_slot:
            # Crossed midnight and still running, e.g. 23:00-01:00 seen at 00:30
            return start_minutes - 24 * 60, end_minutes - 24 * 60
        if end_minutes <= minutes_now_slot:
            return start_minutes + 24 * 60, end_minutes + 24 * 60
        return start_minutes, end_minutes

    def parse_additional_load_api_command(self, api_command):
        """
        Parse one load_forecast_delta_api command into a forecast override.
        """
        if "?" not in api_command:
            self.log("Warn: Bad load_forecast_delta_api command {}, expected name?start_time=...&duration=...".format(api_command))
            return None

        name, command_args = self.additional_load_command_args(api_command)
        if not name:
            self.log("Warn: Bad load_forecast_delta_api command {}, missing name".format(api_command))
            return None

        override = {"name": name, "_source": "api", "_auto_expire": True}
        override.update(command_args)
        requested_start_minutes = self.additional_load_stamp_to_minutes(override.get("_requested_start", None)) if "_requested_start" in override else None
        expires_minutes = self.additional_load_stamp_to_minutes(override.get("_expires_at", None)) if "_expires_at" in override else None
        if requested_start_minutes is not None:
            override["_requested_start_minutes"] = requested_start_minutes
        if expires_minutes is not None:
            override["_expires_minutes"] = expires_minutes
        if "start_time" in override:
            # A one-shot load with a start_time is fixed to the occurrence current when it is received, so after
            # midnight it neither drops its running part nor jumps to tonight
            override["_anchored_start"] = True
            if requested_start_minutes is None:
                start_time_minutes = self.get_additional_load_time_minutes(override, "start_time")
                if start_time_minutes is not None:
                    plan_interval = self.get_arg("plan_interval_minutes", 30)
                    _, minutes_now = self.additional_load_time_origin()
                    minutes_now_slot = int(minutes_now / plan_interval) * plan_interval
                    end_time_minutes = self.get_additional_load_time_minutes(override, "end_time") if "end_time" in override else None
                    duration_minutes = self.additional_load_duration_minutes(self.get_additional_load_float(override, "duration", 0.0))
                    span = self.additional_load_window_span(start_time_minutes, end_time_minutes, duration_minutes)
                    requested_start_minutes, _ = self.additional_load_occurrence(start_time_minutes, start_time_minutes + span, minutes_now_slot)
                    override["_requested_start_minutes"] = requested_start_minutes
                    requested_start = self.additional_load_minutes_to_stamp(requested_start_minutes)
                    self.house_load_additional_forecast_overrides.setdefault(str(name), {"name": str(name)})["_requested_start"] = requested_start
                    self.update_additional_load_api_command_metadata(str(name), {"_requested_start": requested_start})
        else:
            existing_override = self.house_load_additional_forecast_overrides.get(str(name), {})
            requested_start_minutes = override.get("_requested_start_minutes", None)
            if requested_start_minutes is None and "_requested_start" in existing_override:
                requested_start_minutes = self.additional_load_stamp_to_minutes(existing_override["_requested_start"])
            if requested_start_minutes is None:
                plan_interval = self.get_arg("plan_interval_minutes", 30)
                _, minutes_now = self.additional_load_time_origin()
                requested_start_minutes = int(minutes_now / plan_interval) * plan_interval
            override["_requested_start_minutes"] = requested_start_minutes
            requested_start = self.additional_load_minutes_to_stamp(requested_start_minutes)
            # The runtime cache holds absolute timestamps: minute offsets would be relative to a midnight that rolls over
            self.house_load_additional_forecast_overrides.setdefault(str(name), {"name": str(name)})["_requested_start"] = requested_start
            self.update_additional_load_api_command_metadata(str(name), {"_requested_start": requested_start})
        return override

    def expire_additional_load_api_commands(self):
        """
        Remove expired one-shot additional load forecast API commands.
        """
        expired_names = []
        plan_interval = self.get_arg("plan_interval_minutes", 30)
        _, minutes_now = self.additional_load_time_origin()
        minutes_now_slot = int(minutes_now / plan_interval) * plan_interval
        item = self.config_index.get("load_forecast_delta_api") if "load_forecast_delta_api" in self.config_index else None
        values = (item.get("value", "") or "").replace("+", "") if item else ""
        for value in values.split(",") if values else []:
            name, args = self.additional_load_command_args(value)
            expires_minutes = self.additional_load_stamp_to_minutes(args.get("_expires_at", None)) if "_expires_at" in args else None
            if expires_minutes is not None and expires_minutes <= minutes_now_slot:
                expired_names.append(name)
        for name, override in list(self.house_load_additional_forecast_overrides.items()):
            expires_minutes = self.additional_load_stamp_to_minutes(override["_expires_at"]) if "_expires_at" in override else None
            if expires_minutes is not None and expires_minutes <= minutes_now_slot:
                expired_names.append(name)
        for name in set(expired_names):
            self.log("Expired additional load forecast {}".format(name))
            self.remove_additional_load_runtime_override(name)
            self.remove_additional_load_api_command(name)
            self.unpublish_additional_load_name(name)

    def get_additional_load_api_overrides(self):
        """
        Return load_forecast_delta_api overrides by name.
        """
        api_forecast_overrides = {}
        api_overrides = self.api_select_update("load_forecast_delta_api") if "load_forecast_delta_api" in self.config_index else []
        for api_command in api_overrides:
            override = self.parse_additional_load_api_command(api_command)
            if override:
                api_forecast_overrides[str(override["name"])] = override
        return api_forecast_overrides

    def refresh_additional_load_forecast_api(self):
        """
        Rebuild additional load forecast data after the HA select API changes.
        """
        with self.additional_load_lock:
            self.load_forecast_delta_api = self.read_additional_load_api_commands()
            self.rebuild_additional_load_forecasts()

    def read_additional_load_api_commands(self):
        """
        Return the stored load_forecast_delta_api commands.

        api_select_update() writes the de-duplicated value back, so it runs under the lock that select events
        and rebuilds hold while they change the same value.
        """
        with self.additional_load_lock:
            return self.api_select_update("load_forecast_delta_api") if "load_forecast_delta_api" in self.config_index else []

    def rebuild_additional_load_forecasts(self):
        """
        Rebuild and publish the named additional load forecasts.

        Called from the update cycle and from select/button events on another thread; the lock keeps one
        rebuild, and the runtime override cache it reads and writes, from interleaving with another.
        """
        with self.additional_load_lock:
            self.house_load_additional_forecast_adjust, self.house_load_additional_forecasts = self.fetch_additional_load_forecast()
            self.publish_additional_load_forecasts()

    def get_additional_load_forecast_config(self):
        """
        Return additional load forecast config with runtime API overrides applied by name.
        """
        config = self.get_arg("house_load_additional_forecast", [], indirect=False)
        if not config:
            config = []
        if isinstance(config, dict):
            config = [config]
        if isinstance(config, str):
            self.log("Warn: house_load_additional_forecast should be a list of dictionaries")
            return []

        forecast_items = []
        safe_names = {}
        for load_item in config:
            if not isinstance(load_item, dict):
                self.log("Warn: Bad house_load_additional_forecast item {}, expected dictionary".format(load_item))
                continue
            load_item = load_item.copy()
            name = load_item.get("name", "")
            safe_name = self.additional_load_safe_name(name)
            if safe_name in safe_names:
                warning = "Warn: Duplicate house_load_additional_forecast safe name {} for {} conflicts with {}, skipping".format(safe_name, name, safe_names[safe_name])
                self.log(warning)
                self.record_status(warning, had_errors=True)
                continue
            safe_names[safe_name] = name
            load_item["_source"] = "yaml"
            load_item["_auto_expire"] = False
            forecast_items.append(load_item)

        self.expire_additional_load_api_commands()
        runtime_overrides = self.get_additional_load_api_overrides()
        cache_stamp_keys = {"_requested_start": "_requested_start_minutes", "_expires_at": "_expires_minutes"}
        for name, cached in list(self.house_load_additional_forecast_overrides.items()):
            override = runtime_overrides.setdefault(name, {})
            # Values decoded from the stored command win; the cache only fills gaps, converted against today's midnight
            for stamp_key, minutes_key in cache_stamp_keys.items():
                if stamp_key in cached and minutes_key not in override:
                    minutes = self.additional_load_stamp_to_minutes(cached[stamp_key])
                    if minutes is not None:
                        override[minutes_key] = minutes
            for key, value in cached.items():
                if key not in cache_stamp_keys:
                    override.setdefault(key, value)
        for name, override in runtime_overrides.items():
            safe_name = self.additional_load_safe_name(name)
            if safe_name in safe_names and str(safe_names[safe_name]) != str(name):
                warning = "Warn: Duplicate load_forecast_delta_api safe name {} for {} conflicts with {}, skipping".format(safe_name, name, safe_names[safe_name])
                self.log(warning)
                self.record_status(warning, had_errors=True)
                continue
            found = False
            for index, load_item in enumerate(forecast_items):
                if str(load_item.get("name", "")) == name:
                    # An override that sets only one of duration / end_time replaces the YAML's other one,
                    # rather than leaving both set with the window and the slot count disagreeing
                    if "duration" in override and "end_time" not in override:
                        forecast_items[index].pop("end_time", None)
                    if "end_time" in override and "duration" not in override:
                        forecast_items[index].pop("duration", None)
                    forecast_items[index].update(override)
                    found = True
                    break
            if not found:
                forecast_items.append(override.copy())
                safe_names[safe_name] = name
        return forecast_items

    def fetch_additional_load_forecast(self):
        """
        Build per-minute additional load adjustments from named forecast config.
        """
        load_adjust = {}
        forecasts = {}
        plan_interval = self.get_arg("plan_interval_minutes", 30)
        _, minutes_now = self.additional_load_time_origin()
        minutes_now_slot = int(minutes_now / plan_interval) * plan_interval

        for load_item in self.get_additional_load_forecast_config():
            name = load_item.get("name")
            if not name:
                self.log("Warn: house_load_additional_forecast item missing name")
                continue
            name = str(name)
            entity_id = self.additional_load_entity_name(name)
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
            auto_expire = load_item.get("_auto_expire", False)
            expires_minutes = load_item.get("_expires_minutes", None)
            target_times = []
            load_mode = "total_energy" if energy_total is not None else "slot_energy"
            total_energy = 0.0
            start_minutes, end_minutes = self.get_additional_load_window(load_item, duration, minutes_now_slot)
            requested_start_minutes = load_item.get("_requested_start_minutes", start_minutes) if "start_time" not in load_item else start_minutes
            requested_end_minutes = end_minutes
            if start_minutes is not None and end_minutes is not None and ("end_time" in load_item or (duration <= 0 and not duration_configured)):
                # end_time sets the window, so the slot count follows it even when a duration is also given
                duration = (end_minutes - start_minutes) / 60.0
            duration_minutes = self.additional_load_duration_minutes(duration)
            periods = (duration_minutes + plan_interval - 1) // plan_interval if duration_minutes > 0 else 0
            weights = self.parse_additional_load_weighting(weighting, periods)
            weight_total = sum(weights)

            if auto_expire and expires_minutes is None and end_minutes is not None:
                expires_minutes = end_minutes
            if auto_expire and source != "yaml" and expires_minutes is not None:
                expires_at = self.additional_load_minutes_to_stamp(expires_minutes)
                self.house_load_additional_forecast_overrides.setdefault(name, {"name": name})["_expires_at"] = expires_at
                self.update_additional_load_api_command_metadata(name, {"_expires_at": expires_at})

            if source == "yaml" and energy_total is None and slot_energy == 0 and duration == 0 and not duration_configured:
                continue

            # Positional arguments shared by every published record variant for this load
            record_args = (
                entity_id,
                enabled,
                mode,
                energy_total,
                slot_energy,
                duration,
                weighting,
                load_mode,
                plan_interval,
                requested_start_minutes,
                requested_end_minutes,
                periods,
                weights,
                weight_total,
                source,
                auto_expire,
                expires_minutes,
            )
            if not enabled or start_minutes is None or (energy_total is None and slot_energy == 0) or (energy_total == 0) or duration == 0 or end_minutes is None:
                forecasts[name] = self.additional_load_forecast_record(*record_args, state="off")
                continue

            for period in range(periods):
                slot_start = start_minutes + period * plan_interval
                slot_end = min(slot_start + plan_interval, end_minutes)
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
                target_times.append(
                    {
                        "start": self.additional_load_minutes_to_iso(slot_start),
                        "end": self.additional_load_minutes_to_iso(slot_end),
                        "energy": energy,
                    }
                )

            forecasts[name] = self.additional_load_forecast_record(
                *record_args,
                target_times=target_times,
                total_energy=total_energy,
            )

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
            attributes = {
                "friendly_name": "Predbat load forecast delta {}".format(name),
                "icon": "mdi:home-lightning-bolt",
                "name": name,
                "enabled": forecast.get("enabled", False),
                "mode": forecast.get("mode", "fixed"),
                "energy": forecast.get("energy", None),
                "slot_energy": forecast.get("slot_energy", 0.0),
                "duration": forecast.get("duration", 0.0),
                "weighting": forecast.get("weighting", None),
                "load_mode": forecast.get("load_mode", "total_energy"),
                "plan_interval_minutes": forecast.get("plan_interval_minutes", self.plan_interval_minutes),
                "slots": forecast.get("slots", 0),
                "total_energy": forecast.get("total_energy", 0.0),
                "requested_start": forecast.get("requested_start", None),
                "requested_end": forecast.get("requested_end", None),
                "source": forecast.get("source", "yaml"),
                "auto_expire": forecast.get("auto_expire", False),
                "expires_at": forecast.get("expires_at", None),
                "target_times": forecast.get("target_times", []),
            }
            self.dashboard_item(forecast["entity_id"], state=forecast.get("state", "off"), attributes=attributes)
            published_entities.add(forecast["entity_id"])
            if forecast.get("source", "yaml") != "yaml":
                delete_entity = self.additional_load_delete_entity_name(name)
                self.dashboard_item(
                    delete_entity,
                    state="idle",
                    attributes={
                        "friendly_name": "Delete Predbat load forecast delta {}".format(name),
                        "icon": "mdi:delete",
                        "name": name,
                        "source": forecast.get("source", "api"),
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
            end = target_times[-1].get("end")
            if not start or not end:
                continue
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
