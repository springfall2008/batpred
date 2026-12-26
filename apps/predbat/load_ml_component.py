# -----------------------------------------------------------------------------
# Predbat Home Battery System
# Copyright Trefor Southwell 2026 - All Rights Reserved
# This application maybe used for personal use only and not for commercial use
# -----------------------------------------------------------------------------
# ML Load Forecaster Component - ComponentBase wrapper for LoadPredictor
# -----------------------------------------------------------------------------
# fmt off
# pylint: disable=consider-using-f-string
# pylint: disable=line-too-long
# pylint: disable=attribute-defined-outside-init


"""ML load forecasting component integrating LoadPredictor with PredBat.

ComponentBase wrapper that manages the LoadPredictor lifecycle including
data fetching, periodic training/fine-tuning, prediction generation, and
status sensor publishing. Retrains every 2 hours by default and updates predictions
every 30 minutes.
"""

import asyncio
import os
from collections import deque
from datetime import datetime, timezone, timedelta
from component_base import ComponentBase
from utils import get_now_from_cumulative, dp2, dp4, minute_data, load_exclude_entity_ids, load_exclude_split
from load_predictor import LoadPredictor, MODEL_VERSION
from const import TIME_FORMAT, PREDICT_STEP
import json
import traceback
import numpy as np

# Training intervals
PREDICTION_INTERVAL_SECONDS = 30 * 60  # 30 minutes between predictions

# Database schema version - increment when the saved format changes to force a clean rebuild
DATABASE_VERSION = 1

# Options of select.<prefix>_load_ml_reset, each acted on once before the select returns to Off
RESET_OFF = "Off"
RESET_RETRAIN = "Retrain from scratch"
RESET_LIST_UNUSUAL = "List unusual days"
RESET_REMOVE_UNUSUAL = "Remove unusual days"
RESET_REMOVE_OLD = "Remove days older than HA's history"
RESET_ALL = "Reset history and model"
RESET_OPTIONS = [RESET_OFF, RESET_RETRAIN, RESET_LIST_UNUSUAL, RESET_REMOVE_UNUSUAL, RESET_REMOVE_OLD, RESET_ALL]

# A stored day is unusual when an hour of it, or its total, is above the typical (median) value by more than both the
# floor, so a quiet house isn't over-flagged, and UNUSUAL_SPREADS times the usual day-to-day spread
UNUSUAL_HOUR_FLOOR_KWH = 3.0  # Above a cooker or other normal house load, below an hour of 3.6 kW car charging
UNUSUAL_DAY_FLOOR_KWH = 10.0
UNUSUAL_SPREADS = 4.0
UNUSUAL_MIN_DAYS = 7  # Fewer days than this with data for an hour, or fewer full days, is too few to say what is typical
UNUSUAL_NOTIFY_DAYS = 10  # Most days named in a notification, the log has them all
SHORT_READ_MINUTES = 24 * 60  # A read this much shorter than the last normal one is missing data, rather than the recorder's daily purge
STEPS_PER_HOUR = 60 // PREDICT_STEP
UNUSUAL_MIN_HOUR_STEPS = STEPS_PER_HOUR // 2  # An hour with less data than this is not judged
UNUSUAL_MIN_DAY_STEPS = 24 * STEPS_PER_HOUR * 9 // 10  # A day with less data than this, such as today, has no say in the typical total


class LoadMLComponent(ComponentBase):
    """
    ML Load Forecaster component that predicts household load for the next 48 hours.

    This component:
    - Fetches load history from configured sensor
    - Optionally fills gaps using load_power sensor
    - Subtracts configured sensors (e.g., car charging) from load
    - Trains/fine-tunes an MLP model on historical load data
    - Generates predictions in the same format as load_forecast
    - Falls back to empty predictions when validation fails or model is stale
    """

    def initialize(self, load_ml_enable, load_ml_source=True, load_ml_max_days_history=28, load_ml_database_days=90, load_ml_retrain_interval_hours=2):
        """
        Initialise the ML load forecaster component.

        Args:
            load_ml_enable: Whether ML forecasting is enabled
            load_ml_source: Whether using ML as the data source is enabled or not
            load_ml_max_days_history: Maximum number of days of load history to fetch
            load_ml_database_days: Number of days of historical data to store in the database, maximum length for training
            load_ml_retrain_interval_hours: Hours between training cycles, clamped to 1-48
        """

        self.ml_enable = load_ml_enable
        self.ml_source = load_ml_source
        self.ml_load_sensor = self.get_arg("load_today", default=[], indirect=False)
        self.ml_load_power_sensor = self.get_arg("load_power", default=[], indirect=False)
        self.ml_pv_sensor = self.get_arg("pv_today", default=[], indirect=False)
        self.ml_subtract_sensors = self.get_arg("car_charging_energy", default=[], indirect=False)
        self.car_charging_hold = self.get_arg("car_charging_hold", True)
        self.car_energy_reported_load = self.get_arg("car_energy_reported_load", True)
        if not self.car_energy_reported_load:
            self.car_charging_hold = False
        self.car_charging_threshold = float(self.get_arg("car_charging_threshold", 6.0)) / 60.0
        self.car_charging_energy_scale = self.get_arg("car_charging_energy_scale", 1.0)

        self.ml_learning_rate = 0.001
        self.ml_epochs_initial = 100
        self.ml_epochs_update = 30
        self.ml_patience_initial = 10
        self.ml_patience_update = 10
        self.ml_min_days = 1
        self.ml_validation_threshold = 2.0
        self.ml_time_decay_days = 30
        self.ml_max_load_kw = 50.0
        self.ml_max_model_age_hours = 48
        self.ml_retrain_interval_seconds = max(1, min(self.ml_max_model_age_hours, load_ml_retrain_interval_hours)) * 60 * 60
        self.ml_weight_decay = 0.01
        self.ml_dropout_rate = 0.1
        self.ml_max_days_history = load_ml_max_days_history
        # Curriculum learning, for the initial training only: expand training window from oldest week forward
        self.ml_curriculum_window_days = 7  # Initial window size in days
        self.ml_curriculum_step_days = 5  # Days added per subsequent pass
        self.ml_curriculum_max_passes = 8  # Max intermediate passes (0 = no limit)
        self.load_ml_database_days = load_ml_database_days
        self.ml_validation_holdout_hours = 48
        self.run_timeout = 2 * 60 * 60  # 2 hours timeout for the whole run to prevent runaway execution

        # Data state
        self.load_data = None
        self.load_data_age_days = 0
        self.pv_data = None
        self.temperature_data = None
        self.import_rates_data = None
        self.export_rates_data = None
        self.data_ready = False
        self.data_lock = asyncio.Lock()
        self.last_data_fetch = None
        # Days the first fetch after loading the saved history needs, None for a full fetch
        self.startup_fetch_days = None
        # Minutes of load history the last successful fetch read from Home Assistant
        self.fetched_history_minutes = 0
        # The same for the last full fetch not made by the reset select, to tell when one made by it came back short
        self.normal_history_minutes = 0
        # Options chosen on the reset select, waiting for run() to act on them
        self.reset_requests = deque()
        # The load_exclude_energy sensors last logged as removed, so the line is logged again only when they change
        self.load_exclude_logged = None
        self.load_ml_calculating = False
        # Cumulative load since local midnight, captured at fetch time along with the timestamp
        # it refers to so a stale snapshot can be detected if publishing is delayed across midnight
        self.load_minutes_now = 0
        self.load_minutes_now_time = None

        # Model state
        self.predictor = None
        self.model_valid = False
        self.model_status = "not_initialized"
        self.last_train_time = None
        self.initial_training_done = False
        self.database_history_loaded = False

        # Predictions cache
        self.current_predictions = {}

        # Model and database file paths
        self.model_filepath = None
        self.database_filepath = None

        # Validate configuration
        if self.ml_enable and not self.ml_load_sensor:
            self.log("Error: ML Component: ml_load_sensor must be configured when ml_enable is True")
            self.ml_enable = False

        # Initialise predictor
        self._init_predictor()

    def _init_predictor(self):
        """Initialise or reinitialise the predictor."""
        self.predictor = LoadPredictor(log_func=self.log, learning_rate=self.ml_learning_rate, max_load_kw=self.ml_max_load_kw, weight_decay=self.ml_weight_decay, dropout_rate=self.ml_dropout_rate)

        # Determine model save path
        if self.config_root:
            self.model_filepath = os.path.join(self.config_root, "predbat_ml_model.npz")
            self.database_filepath = os.path.join(self.config_root, "predbat_ml_history.npz")
        else:
            self.model_filepath = None
            self.database_filepath = None

        # Try to load existing model
        if self.model_filepath and os.path.exists(self.model_filepath):
            load_success = self.predictor.load(self.model_filepath)
            if load_success:
                self.log("ML Component: Loaded existing model")
                # Until it next trains the model only predicts: keep the float16 copy and free the rest, which train() reloads from the file
                self.predictor.release_training_state()
                # Check if model is still valid
                is_valid, reason = self.predictor.is_valid(validation_threshold=self.ml_validation_threshold, max_age_hours=self.ml_max_model_age_hours)
                if is_valid:
                    self.model_valid = True
                    self.model_status = "active"
                    self.initial_training_done = True
                    self.last_train_time = self.predictor.training_timestamp
                else:
                    self.log("ML Component: Loaded model is invalid ({}), will retrain".format(reason))
                    self.model_status = "fallback_" + reason
            else:
                # Model load failed (version mismatch, architecture change, etc.)
                # Reinitialise predictor to ensure clean state
                self.log("ML Component: Failed to load model, reinitialising predictor")
                self.predictor = LoadPredictor(log_func=self.log, learning_rate=self.ml_learning_rate, max_load_kw=self.ml_max_load_kw, weight_decay=self.ml_weight_decay, dropout_rate=self.ml_dropout_rate)

    def is_calculating(self):
        """Return whether the component is currently calculating predictions."""
        return self.load_ml_calculating

    def get_from_incrementing(self, data, index, step, backwards=True):
        """
        Get a single value from an incrementing series e.g. kWh today -> kWh this minute
        """
        while index < 0:
            index += 24 * 60
        if backwards:
            return max(data.get(index, 0) - data.get(index + step, 0), 0)
        else:
            return max(data.get(index + step, 0) - data.get(index, 0), 0)

    def car_subtraction(self, load_cumulative, car_cumulative, step=PREDICT_STEP, interpolate_gaps=True, max_gap_minutes=60, smoothing_window=3):
        """
        Improved car charging subtraction that handles timing misalignment and gaps.

        Args:
            load_cumulative: Dict of {minute: cumulative_kwh} for load (backwards format)
            car_cumulative: Dict of {minute: cumulative_kwh} for car charging (backwards format)
            step: Step size in minutes (default 5)
            interpolate_gaps: Whether to interpolate missing car data
            max_gap_minutes: Maximum gap to interpolate (minutes)
            smoothing_window: Number of steps for smoothing car data

        Returns:
            Dict of {minute: cumulative_kwh} with improved car subtraction
        """
        if not car_cumulative:
            return load_cumulative
        if not load_cumulative:
            return load_cumulative

        # Step 1: Fill gaps in car charging data with interpolation
        car_filled = dict(car_cumulative)

        if interpolate_gaps:
            car_minutes = sorted(car_cumulative.keys())
            for i in range(len(car_minutes) - 1):
                current_minute = car_minutes[i]
                next_minute = car_minutes[i + 1]
                gap = next_minute - current_minute

                if gap > step and gap <= max_gap_minutes:
                    # Interpolate linearly between the two points
                    current_value = car_cumulative[current_minute]
                    next_value = car_cumulative[next_minute]

                    for m in range(current_minute + step, next_minute, step):
                        # Linear interpolation
                        alpha = (m - current_minute) / (next_minute - current_minute)
                        car_filled[m] = current_value + alpha * (next_value - current_value)

        # Step 2: Calculate per-step deltas with smoothing
        car_deltas = {}
        load_deltas = {}

        max_minute = max(load_cumulative.keys())
        max_minute = (max_minute // step) * step  # Align to step intervals

        for minute in range(0, max_minute + step, step):
            # Calculate load delta
            load_delta = self.get_from_incrementing(load_cumulative, minute, step, backwards=True)
            load_deltas[minute] = max(0, load_delta)

            # Calculate car delta
            car_delta = self.get_from_incrementing(car_filled, minute, step, backwards=True)
            car_deltas[minute] = max(0, car_delta)

        # Step 3: Apply smoothing to car deltas to handle timing misalignment
        car_deltas_smoothed = {}
        car_minutes_sorted = sorted(car_deltas.keys())

        for i, minute in enumerate(car_minutes_sorted):
            # Collect values within smoothing window
            values = []
            for offset in range(-smoothing_window // 2, smoothing_window // 2 + 1):
                idx = i + offset
                if 0 <= idx < len(car_minutes_sorted):
                    other_minute = car_minutes_sorted[idx]
                    values.append(car_deltas[other_minute])

            # Use median for robust smoothing (less affected by outliers)
            if values:
                car_deltas_smoothed[minute] = np.median(values)
            else:
                car_deltas_smoothed[minute] = car_deltas[minute]

        # Step 4: Adaptive subtraction - look at nearby intervals for better matching
        result = {}
        total_energy = 0.0
        search_window = 2  # Look ±2 intervals for best match

        for minute in range(max_minute, -step, -step):
            load_delta = load_deltas.get(minute, 0.0)

            # Find best matching car delta within search window
            best_car_delta = 0.0

            # Check current and nearby minutes
            for offset in range(-search_window * step, (search_window + 1) * step, step):
                check_minute = minute + offset
                if check_minute in car_deltas_smoothed:
                    car_delta_candidate = car_deltas_smoothed[check_minute]

                    # Prefer car delta that's close to but not exceeding load delta
                    if car_delta_candidate <= load_delta:
                        # Good match - car charging doesn't exceed load
                        if car_delta_candidate > best_car_delta:
                            best_car_delta = car_delta_candidate
                    elif best_car_delta == 0:
                        # Only use exceeding value if we have no better option
                        # Take minimum to avoid negative result
                        best_car_delta = min(car_delta_candidate, load_delta * 0.95)

            # Subtract car charging from load
            adjusted_delta = max(0.0, load_delta - best_car_delta)

            total_energy += adjusted_delta
            result[minute] = total_energy
        return result

    def iboost_subtraction(self, load_cumulative, iboost_cumulative, step=PREDICT_STEP):
        """
        Subtract iBoost/diverter energy from cumulative load, step by step, flooring each step at zero.

        Both inputs and the result are {minute: cumulative_kwh} in backwards format (minute 0 = now, highest value).
        """
        result = {}
        if not load_cumulative:
            return result
        max_minute = max(load_cumulative.keys())
        max_minute = (max_minute // step) * step
        total_energy = 0.0
        for minute in range(max_minute, -step, -step):
            load_delta = self.get_from_incrementing(load_cumulative, minute, step, backwards=True)
            iboost_delta = self.get_from_incrementing(iboost_cumulative, minute, step, backwards=True)
            total_energy += max(0.0, load_delta - iboost_delta)
            result[minute] = dp4(total_energy)
        return result

    def iboost_subtract_active(self):
        """True when iBoost/diverter energy is to be subtracted from load history, re-read so a switch change is picked up without a restart."""
        return bool(self.get_arg("iboost_energy_subtract", True) and self.get_arg("iboost_energy_today", default=None, indirect=False))

    def load_exclude_ids(self):
        """The load_exclude_energy entity ids taken out of the load history. Fetch warns about a badly formed setting, so it is read quietly here."""
        exclude_entities, _ = load_exclude_entity_ids(self.get_arg("load_exclude_energy", None, indirect=False))
        return exclude_entities

    def car_subtract_ids(self):
        """The car_charging_energy entity ids taken out of the load history, empty while car energy is not being subtracted."""
        if not self.get_arg("car_charging_hold", True) or not self.get_arg("car_energy_reported_load", True):
            return []
        return self.configured_entity_ids("car_charging_energy")

    def iboost_subtract_ids(self):
        """The iboost_energy_today entity ids taken out of the load history, empty while iBoost energy is not being subtracted."""
        return self.configured_entity_ids("iboost_energy_today") if self.iboost_subtract_active() else []

    def configured_entity_ids(self, name):
        """The entity ids in a setting that holds a sensor or a list of them."""
        value = self.get_arg(name, None, indirect=False)
        values = [value] if isinstance(value, str) else (value if isinstance(value, list) else [])
        return [entity for entity in values if isinstance(entity, str)]

    def load_exclude_changed(self, metadata):
        """
        The entity ids whose energy is in the saved load history but not in fresh fetches, or the other way round.

        A sensor also in car_charging_energy or iboost_energy_today is removed either way, so adding it to or taking it out of
        load_exclude_energy is not a change. A file saved before this was recorded cannot be compared, so nothing is reported for it.
        """
        if "load_excluded" not in metadata:
            return []
        current = set(self.load_exclude_ids())
        saved = set(metadata["load_excluded"])
        current_all = current | set(self.car_subtract_ids()) | set(self.iboost_subtract_ids())
        saved_all = saved | set(metadata.get("load_car_subtracted", [])) | set(metadata.get("load_iboost_subtracted", []))
        return sorted((current - saved_all) | (saved - current_all))

    def discard_model(self):
        """Forget the trained model, so the next training starts afresh rather than fine-tuning weights learnt from other data."""
        self.predictor = LoadPredictor(log_func=self.log, learning_rate=self.ml_learning_rate, max_load_kw=self.ml_max_load_kw, weight_decay=self.ml_weight_decay, dropout_rate=self.ml_dropout_rate)
        self.initial_training_done = False
        self.model_valid = False
        self.model_status = "not_initialized"
        self.last_train_time = None

    def _publish_reset_select(self, option):
        """Publish the reset select showing option."""
        self.dashboard_item(
            "select." + self.prefix + "_load_ml_reset",
            state=option,
            attributes={"options": RESET_OPTIONS, "friendly_name": "ML Load Reset", "icon": "mdi:database-refresh"},
            app="load_ml",
        )

    async def select_event(self, entity_id, value):
        """
        Queue the option chosen on the reset select for run() to act on, within a minute or once the current training ends.

        This is called on another thread, and a training in progress would finish by marking the model it trained on the
        old history as good, so nothing is changed here. Choosing Off drops anything still waiting.
        """
        if entity_id != "select." + self.prefix + "_load_ml_reset":
            return
        if value not in RESET_OPTIONS:
            self.log("Warn: ML Component: {} is not an option of {}".format(value, entity_id))
            return
        # Published before it is queued, so run() can't have set the select back to Off already
        self._publish_reset_select(value)
        if value == RESET_OFF:
            self.reset_requests.clear()
        else:
            self.reset_requests.append(value)

    async def _process_reset_requests(self):
        """
        Act on every option waiting from the reset select, then return it to Off.

        Returns whether the stored data was freshly fetched on the way, so that run() need not read it all again.
        """
        self.fetched_history_minutes = 0
        while True:
            try:
                option = self.reset_requests.popleft()
            except IndexError:
                break
            self.log("ML Component: '{}' was chosen on the reset select".format(option))
            try:
                await self._do_reset(option)
            except Exception:
                self.log("Error: ML Component: '{}' failed: {}".format(option, traceback.format_exc()))
        self._publish_reset_select(RESET_OFF)
        return self.fetched_history_minutes > 0

    async def _do_reset(self, option):
        """
        Act on one option of the reset select.

        The in-memory data is changed and then saved, as every save writes all of it back over the file. When the model is
        discarded, run() goes straight on to train a new one.
        """
        if option in (RESET_LIST_UNUSUAL, RESET_REMOVE_UNUSUAL, RESET_REMOVE_OLD):
            # These depend on how far back Home Assistant's history goes, so read all of it
            self.startup_fetch_days = None
            self.fetched_history_minutes = 0
            await self._do_fetch(for_reset=True)
            if not self.fetched_history_minutes:
                self.log("Warn: ML Component: '{}' did nothing, as the load history could not be read from Home Assistant".format(option))
                return

        async with self.data_lock:
            if option == RESET_LIST_UNUSUAL:
                self._report_unusual_days()
                return
            if option == RESET_REMOVE_UNUSUAL and not self._remove_unusual_days():
                return
            if option == RESET_REMOVE_OLD and not self._remove_old_history():
                return
            if option == RESET_ALL:
                self._clear_history()
            elif option != RESET_RETRAIN and self.load_ml_database_days:
                await self.save_database_history()

            self.discard_model()
            self.current_predictions = {}
            self._delete_file(self.model_filepath)
        self.log("ML Component: Discarded the model, it will be trained from scratch")

    def _delete_file(self, filepath):
        """Delete a saved file if there is one."""
        if filepath and os.path.exists(filepath):
            try:
                os.remove(filepath)
            except OSError as e:
                self.log("Warn: ML Component: Unable to delete {}: {}".format(filepath, e))

    def _clear_history(self):
        """Forget all of the stored history, in memory and on disk."""
        self.load_data = None
        self.pv_data = None
        self.temperature_data = None
        self.import_rates_data = None
        self.export_rates_data = None
        self.load_data_age_days = 0
        self.data_ready = False
        self.last_data_fetch = None
        self.startup_fetch_days = None
        self.fetched_history_minutes = 0
        self._delete_file(self.database_filepath)
        self.log("ML Component: Discarded the stored history")

    def _notify_reset(self, message):
        """Notify the user what an option of the reset select did."""
        self.call_notify("{}: Load ML: {}".format(self.prefix.capitalize(), message))

    def _remove_old_history(self):
        """
        Drop the history from before the last fetch's, returning whether there was any.

        Nothing is dropped if that fetch reached back less far than the last normal one, as Home Assistant may still hold
        the days it left out, and days dropped here can't be brought back.
        """
        limit = self.fetched_history_minutes
        limit_days = "{:.1f} days".format(limit / (24 * 60))
        if limit < self.normal_history_minutes - SHORT_READ_MINUTES or not self.normal_history_minutes:
            if self.normal_history_minutes:
                reason = "only {} of Home Assistant's history could be read, but the last normal read had {:.1f} days".format(limit_days, self.normal_history_minutes / (24 * 60))
            else:
                reason = "{} of Home Assistant's history were read, but there has been no normal full read since Predbat started to check that against".format(limit_days)
            message = "Nothing was removed, as {}. Try again later".format(reason)
            self.log("Warn: ML Component: {}".format(message))
            self._notify_reset(message)
            return False
        if max(self.load_data) < limit:
            message = "No stored days are older than Home Assistant's history ({}), so nothing was removed".format(limit_days)
            self.log("ML Component: {}".format(message))
            self._notify_reset(message)
            return False

        def recent(channel):
            """The part of a channel dict Home Assistant can still give again, with any forecast (negative keys)."""
            return {minute: value for minute, value in channel.items() if minute < limit} if channel else channel

        old_age_days = self.load_data_age_days
        self.load_data = recent(self.load_data)
        self.pv_data = recent(self.pv_data)
        self.temperature_data = recent(self.temperature_data)
        self.import_rates_data = recent(self.import_rates_data)
        self.export_rates_data = recent(self.export_rates_data)
        self._recompute_age_days()
        message = "Removed the days older than Home Assistant's history ({}), leaving {} of {} days".format(limit_days, self.load_data_age_days, old_age_days)
        self.log("ML Component: {}".format(message))
        self._notify_reset(message)
        return True

    def _remove_unusual_days(self):
        """Drop the load of the days _report_unusual_days() lists, returning whether there were any. Training skips the gaps this leaves."""
        unusual_days = self._report_unusual_days(removing=True)
        for day in unusual_days:
            for minute in day["old_minutes"]:
                del self.load_data[minute]
        self._recompute_age_days()
        return bool(unusual_days)

    def _report_unusual_days(self, removing=False):
        """Log and notify the unusual days that can be removed, and why, and return them."""
        unusual_days = self._find_unusual_days()
        old_days = [day for day in unusual_days if day["old_minutes"]]
        lines = []
        for day in old_days:
            lines.append(
                "{}: {} kWh (typical {}), {} kWh in the hour from {:02d}:00 (typical {})".format(
                    day["date"].strftime("%a %Y-%m-%d"), dp2(day["total"]), "unknown" if day["typical_total"] is None else dp2(day["typical_total"]), dp2(day["hour_kwh"]), day["hour"], dp2(day["typical_hour_kwh"])
                )
            )
            self.log("ML Component: {} {}, because of {}".format("Removing unusual day" if removing else "Unusual day", lines[-1], day["reason"]))

        summary = "{} unusual {} {} the stored load history older than Home Assistant's own ({:.1f} days)".format(
            len(old_days) or "No", "day" if len(old_days) == 1 else "days", "removed from" if removing and old_days else "in", self.fetched_history_minutes / (24 * 60)
        )
        self.log("ML Component: {}".format(summary))
        kept = [day["date"].isoformat() for day in unusual_days if not day["old_minutes"]]
        if kept:
            self.log("Warn: ML Component: These days are also unusual, but are still inside Home Assistant's history and would only be read again. If their load is wrong, check the sensors in apps.yaml: {}".format(", ".join(kept)))
        if len(lines) > UNUSUAL_NOTIFY_DAYS:
            lines = lines[:UNUSUAL_NOTIFY_DAYS] + ["and {} more, see the log".format(len(lines) - UNUSUAL_NOTIFY_DAYS)]
        self._notify_reset("\n".join([summary] + lines))
        return old_days

    @staticmethod
    def _unusual_limit(values, floor):
        """Return the typical value and the level above which a value is unusual, or (None, None) with too few values to say."""
        if len(values) < UNUSUAL_MIN_DAYS:
            return None, None
        typical = float(np.median(values))
        # The median absolute deviation, scaled to match a standard deviation: a few faulty days barely move either median
        spread = 1.4826 * float(np.median(np.abs(np.array(values) - typical)))
        return typical, typical + max(floor, UNUSUAL_SPREADS * spread)

    def _load_by_day(self):
        """
        Group the stored load by local calendar day.

        Returns:
            Dict of {date: {"minutes": its load_data keys, "total": kWh, "hours": {hour: kWh}}}, hours with too little data left out.
            The hour that is repeated when the clocks go back has the larger of its two values
        """
        # In UTC, as subtracting from a local time gives the wrong time across a clock change
        now_utc = (self.last_data_fetch or self.now_utc).astimezone(timezone.utc)
        days = {}
        for minute, energy in self.load_data.items():
            # The energy is that used in the PREDICT_STEP minutes up to this many minutes ago
            start = (now_utc - timedelta(minutes=minute + PREDICT_STEP)).astimezone(self.local_tz)
            day = days.setdefault(start.date(), {"minutes": [], "total": 0.0, "hours": {}})
            day["minutes"].append(minute)
            day["total"] += energy
            # The UTC offset keeps the two hours with the same number apart when the clocks go back
            day["hours"].setdefault((start.hour, start.utcoffset()), []).append(energy)
        for day in days.values():
            hours = {}
            for (hour, _), steps in day["hours"].items():
                if len(steps) >= UNUSUAL_MIN_HOUR_STEPS:
                    hours[hour] = max(hours.get(hour, 0.0), sum(steps) / len(steps) * STEPS_PER_HOUR)
            day["hours"] = hours
        return days

    def _find_unusual_days(self):
        """
        Find the stored days whose load is far above the typical level, newest first.

        Each day is judged on its total and on each of its hours, against the same hour of the other days.

        Returns:
            List of dicts: date, total and typical_total (kWh, None if unknown), the hour furthest above its typical level with its
            hour_kwh and typical_hour_kwh, the reason, and old_minutes, the load_data keys older than Home Assistant's history
        """
        days = self._load_by_day()
        typical_total, total_limit = self._unusual_limit([day["total"] for day in days.values() if len(day["minutes"]) >= UNUSUAL_MIN_DAY_STEPS], UNUSUAL_DAY_FLOOR_KWH)
        if typical_total is None:
            self.log("Warn: ML Component: Fewer than {} full days of load history are stored, too few to judge a day's total".format(UNUSUAL_MIN_DAYS))
        hour_limits = {}
        for hour in range(24):
            typical, limit = self._unusual_limit([day["hours"][hour] for day in days.values() if hour in day["hours"]], UNUSUAL_HOUR_FLOOR_KWH)
            if typical is not None:
                hour_limits[hour] = (typical, limit)

        unusual_days = []
        for date in sorted(days, reverse=True):
            total = days[date]["total"]
            hours = {hour: energy for hour, energy in days[date]["hours"].items() if hour in hour_limits}
            if not hours:
                continue
            reasons = ["{:02d}:00".format(hour) for hour in sorted(hours) if hours[hour] > hour_limits[hour][1]]
            if total_limit is not None and total > total_limit:
                reasons.append("the day's total")
            if reasons:
                worst = max(hours, key=lambda hour: hours[hour] - hour_limits[hour][0])  # pylint: disable=cell-var-from-loop
                unusual_days.append(
                    {
                        "date": date,
                        "total": total,
                        "typical_total": typical_total,
                        "hour": worst,
                        "hour_kwh": hours[worst],
                        "typical_hour_kwh": hour_limits[worst][0],
                        "reason": ", ".join(reasons),
                        "old_minutes": [minute for minute in days[date]["minutes"] if minute >= self.fetched_history_minutes],
                    }
                )
        return unusual_days

    async def _fetch_load_data(self):
        """
        Fetch and process load data from configured sensors.

        Returns:
            Tuple of (load_minutes_dict, age_days, load_minutes_now, pv_data, temperature_data, import_rates_data, export_rates_data)
            or (None, 0, 0, None, None, None, None) on failure
        """
        if not self.ml_load_sensor:
            self.log("Warn: ML Component: No load sensor configured, cannot fetch load data")
            return None, 0, 0, None, None, None, None

        try:
            # Determine how many days of history to fetch, up to N days back
            days_to_fetch = max(self.ml_max_days_history, self.ml_min_days)
            if self.startup_fetch_days:
                # The saved history already covers the older days, so only fetch what it is missing
                days_to_fetch = min(days_to_fetch, self.startup_fetch_days)
                self.startup_fetch_days = None

            # Fetch load sensor history
            self.log("ML Component: Fetching {} days of load history from {}".format(days_to_fetch, self.ml_load_sensor))

            # Use the same reference time for both histories and gap warnings, even if the main loop advances the clock during a read.
            load_time = self.now_utc
            load_minutes, load_minutes_age = self.base.minute_data_load(load_time, "load_today", days_to_fetch, required_unit="kWh", load_scaling=1.0, interpolate=True, pad=False)
            if not load_minutes:
                self.log("Warn: ML Component: Failed to convert load history to minute data")
                return None, 0, 0, None, None, None, None
            days_to_fetch = min(days_to_fetch, load_minutes_age)

            load_power_data = None
            if self.get_arg("load_power", default=None, indirect=False) and self.get_arg("load_power_fill_enable", True):
                # clean_increment=False: power sensors report instantaneous W, not cumulative kWh.
                # clean_incrementing_reverse would distort fluctuating power readings into an
                # ever-growing cumulative series, inflating fill_load_from_power gap-fills.
                load_power_data, load_minutes_age = self.base.minute_data_load(load_time, "load_power", days_to_fetch, required_unit="W", load_scaling=1.0, interpolate=True, pad=False, clean_increment=False)
                load_minutes = self.base.fill_load_from_power(load_minutes, load_power_data, load_time=load_time)

            # Subtract iBoost/diverter energy as the standard load forecast does (get_filtered_load_window),
            # whether or not Predbat controls the diverter. Done before the car step so the car threshold test
            # judges diverter-free load, the same order as the standard path.
            iboost_energy = {}
            if self.iboost_subtract_active():
                iboost_energy = self.base.minute_data_import_export(days_to_fetch, self.now_utc, "iboost_energy_today", required_unit="kWh", pad=False)
                if iboost_energy:
                    self.log("ML Component: Applying iBoost energy subtraction")
                    load_minutes = self.iboost_subtraction(load_minutes, iboost_energy, step=PREDICT_STEP)

            # Re-read car charging settings dynamically so switch changes are picked up without a restart.
            # Note: car_charging_from_battery does not affect EV subtraction from load history; it only controls
            # whether the battery is allowed to discharge for car charging in the prediction model.
            car_charging_hold = self.get_arg("car_charging_hold", True)
            car_energy_reported_load = self.get_arg("car_energy_reported_load", True)
            if not car_energy_reported_load:
                # Car energy is not part of the house load (outside CT clamp), so don't subtract it
                car_charging_hold = False
            car_charging_energy_scale = self.get_arg("car_charging_energy_scale", 1.0)
            self.log("ML Component: Car charging hold {}, car energy reported load {}".format(car_charging_hold, car_energy_reported_load))

            car_charging_energy = {}
            if self.get_arg("car_charging_energy", default=None, indirect=False):
                car_charging_energy = self.base.minute_data_import_export(days_to_fetch, self.now_utc, "car_charging_energy", scale=car_charging_energy_scale, required_unit="kWh", pad=False)

            # Other loads the user takes out of the load history (load_exclude_energy), whatever car_charging_hold
            # is set to, as get_filtered_load_window does. iboost_subtraction() takes any incrementing series.
            exclude_entities = self.load_exclude_ids()
            # A sensor also subtracted as car or iBoost energy is left to that, so it is removed once (Fetch logs it).
            # Decided on the history actually loaded: a car or iBoost list with none is not subtracted, so must not take the sensor
            exclude_entities, _ = load_exclude_split(
                exclude_entities,
                self.get_arg("car_charging_energy", None, indirect=False) if car_charging_hold and car_charging_energy else None,
                self.get_arg("iboost_energy_today", None, indirect=False) if iboost_energy else None,
            )
            if exclude_entities:
                # Padded, so a sensor with less history than another holds its oldest value rather than leaving a step
                # in the summed series that would read as one interval's worth of excluded energy
                exclude_energy = self.base.minute_data_import_export(int(days_to_fetch), self.now_utc, exclude_entities, required_unit="kWh")
                if exclude_energy:
                    if exclude_entities != self.load_exclude_logged:
                        self.log("ML Component: Removing load_exclude_energy {} from the load history".format(exclude_entities))
                        self.load_exclude_logged = exclude_entities
                    load_minutes = self.iboost_subtraction(load_minutes, exclude_energy, step=PREDICT_STEP)

            max_minute = max(load_minutes.keys()) if load_minutes else 0
            max_minute = (max_minute // 5) * 5  # Align to 5-minute intervals
            load_minutes_new = {}

            if car_charging_hold and car_charging_energy:
                # Use improved car subtraction method that handles timing misalignment and gaps
                self.log("ML Component: Applying improved car charging subtraction with hold and interpolation")
                load_minutes_new = self.car_subtraction(load_minutes, car_charging_energy, step=PREDICT_STEP, interpolate_gaps=True, max_gap_minutes=60, smoothing_window=3)
                self.log("ML Component: Car charging subtraction applied, {} data points after subtraction".format(len(load_minutes_new)))
            else:
                # Filter car charging based on threshold if enabled
                total_load_energy = 0
                car_rate_per_minute = 0.0
                if car_charging_hold:
                    # The estimated car load is the car's charging rate capped at its own maximum (car_charging_max_rate)
                    # as Fetch does; both are read now, as either can change at runtime
                    car_rate_per_minute = self.car_rate_capped(0, float(self.get_arg("car_charging_rate", 7.5))) / 60.0
                for minute in range(max_minute, -PREDICT_STEP, -PREDICT_STEP):
                    car_delta = 0.0
                    if car_charging_hold:
                        load_now = self.get_from_incrementing(load_minutes, minute, PREDICT_STEP, backwards=True)
                        if load_now >= self.car_charging_threshold * PREDICT_STEP:
                            car_delta = car_rate_per_minute * PREDICT_STEP

                    # Work out load delta and subtract car delta
                    load_delta = self.get_from_incrementing(load_minutes, minute, PREDICT_STEP, backwards=True)
                    load_delta = max(0.0, load_delta - car_delta)

                    # Store at 5-minute intervals (ML only uses PREDICT_STEP data)
                    load_minutes_new[minute] = dp4(total_load_energy + load_delta)
                    total_load_energy += load_delta

            # Get current cumulative load value (excludes car and iBoost) before converting to per-step
            # Back to the real start of the day: the history is keyed by real minutes back from now (GH#5760)
            load_minutes_now = get_now_from_cumulative(load_minutes_new, self.minutes_since_day_start(), backwards=True)

            # Convert cumulative load data to per-5-min energy for the predictor
            # Positive keys: historical, minute 0 = most recent; energy = delta per PREDICT_STEP interval
            load_max_minute = max(load_minutes_new.keys()) if load_minutes_new else 0
            load_energy_per_step = {}
            for m in range(0, load_max_minute, PREDICT_STEP):
                energy = self.get_from_incrementing(load_minutes_new, m, PREDICT_STEP, backwards=True)
                load_energy_per_step[m] = dp4(energy)
            load_minutes_new = load_energy_per_step

            # PV Data
            if self.ml_pv_sensor:
                pv_data_hist, pv_minutes_age = self.base.minute_data_load(self.now_utc, "pv_today", days_to_fetch, required_unit="kWh", load_scaling=1.0, interpolate=True, pad=False)
                days_to_fetch = min(days_to_fetch, pv_minutes_age)
            else:
                pv_data_hist = {}

            # Build per-minute cumulative PV history resampled to 30-min aligned boundaries.
            # This normalises the data regardless of how frequently the sensor is sampled.
            pv_data_cumulative = {}
            alignment = self.minutes_now % 30  # e.g. we are 17 minutes past a 30 minute boundary
            current_value = 0
            for minute_align in range(max_minute - alignment, -30, -30):
                new_value = pv_data_hist.get(minute_align, current_value)
                delta_per_minute = max(new_value - current_value, 0) / 30.0
                for m in range(29, -1, -1):
                    minute = minute_align + m
                    if minute >= 0:
                        pv_data_cumulative[minute] = dp4(new_value - (delta_per_minute * m))
                current_value = new_value

            # Convert cumulative per-minute PV history to per-5-min energy
            # Positive keys: historical; minute 0 = most recent
            pv_data = {}
            pv_hist_max = max(pv_data_cumulative.keys()) if pv_data_cumulative else 0
            for m in range(0, pv_hist_max, PREDICT_STEP):
                energy = self.get_from_incrementing(pv_data_cumulative, m, PREDICT_STEP, backwards=True)
                pv_data[m] = dp4(energy)

            pv_forecast_minute, pv_forecast_minute10, _ = self.base.fetch_pv_forecast()
            # Add future PV forecast as per-5-min energy with negative keys (negative = future)
            # key -5 = first future step (minutes_now .. minutes_now+4), -10 = second, etc.
            # pv_forecast_minute holds kWh per minute, so each step sums the PREDICT_STEP minutes it covers
            if pv_forecast_minute:
                max_minute = max(pv_forecast_minute.keys()) + PREDICT_STEP + 1
                for minute in range(self.minutes_now + PREDICT_STEP, max_minute, PREDICT_STEP):
                    step_energy = sum(pv_forecast_minute.get(step_minute, 0.0) for step_minute in range(minute - PREDICT_STEP, minute))
                    pv_data[-(minute - self.minutes_now)] = dp4(step_energy)

            # Temperature predictions
            temp_entity = "sensor." + self.prefix + "_temperature"
            temperature_info = self.get_state_wrapper(temp_entity, attribute="results")
            temperature_data = {}
            if isinstance(temperature_info, dict):
                data_array = []
                for key, value in temperature_info.items():
                    data_array.append({"state": value, "last_updated": key})

                # Load data from past and future predictions, base backwards around now_utc
                # We also get the last N days in the past to help the model learn the daily pattern
                temperature_data, _ = minute_data(
                    data_array,
                    days_to_fetch,
                    self.now_utc,
                    "state",
                    "last_updated",
                    backwards=True,
                    clean_increment=False,
                    smoothing=True,
                    divide_by=1.0,
                    scale=1.0,
                )
                self.log("ML Temperature data points: {}".format(len(temperature_data)))

            # Import and export prices
            # The results attribute only starts at yesterday's midnight, so it is not padded back over the rest of the
            # window: older minutes come from the rate history below or the stored database instead (#6147)
            import_entity = self.prefix + ".rates"
            export_entity = self.prefix + ".rates_export"
            import_rates_future = self.get_state_wrapper(import_entity, attribute="results")
            import_rates_data = {}
            if import_rates_future:
                data_array = []
                for key, value in import_rates_future.items():
                    data_array.append({"state": value, "last_updated": key})
                import_rates_data, _ = minute_data(
                    data_array,
                    days_to_fetch,
                    self.now_utc,
                    "state",
                    "last_updated",
                    backwards=True,
                    clean_increment=False,
                    smoothing=False,
                    divide_by=1.0,
                    scale=1.0,
                    pad=False,
                )
            export_rates_future = self.get_state_wrapper(export_entity, attribute="results")
            export_rates_data = {}
            if export_rates_future:
                data_array = []
                for key, value in export_rates_future.items():
                    data_array.append({"state": value, "last_updated": key})
                export_rates_data, _ = minute_data(
                    data_array,
                    days_to_fetch,
                    self.now_utc,
                    "state",
                    "last_updated",
                    backwards=True,
                    clean_increment=False,
                    smoothing=False,
                    divide_by=1.0,
                    scale=1.0,
                    pad=False,
                )

            # try to retrieve import and export rate history to detect rate-based load patterns
            # This is optional - it only adds features to the model, and Home Assistant has no history
            # for these entities unless its recorder is configured to store them
            import_rates_history = self.base.minute_data_import_export(days_to_fetch, self.now_utc, import_entity, scale=1.0, increment=False, smoothing=False, pad=False, required=False)
            export_rates_history = self.base.minute_data_import_export(days_to_fetch, self.now_utc, export_entity, scale=1.0, increment=False, smoothing=False, pad=False, required=False)

            # Merge import_rates_history with import_rates_data
            if import_rates_history is None:
                import_rates_history = {}
            if export_rates_history is None:
                export_rates_history = {}

            # Merge the two dicts, with import_rates_data (from minute_data) taking priority over import_rates_history (raw import)
            for minute in range(int(days_to_fetch * 24 * 60) - PREDICT_STEP, -PREDICT_STEP, -PREDICT_STEP):
                value = import_rates_history.get(max(minute - 3, 0), None)
                if value is not None and minute not in import_rates_data:
                    import_rates_data[minute] = value
                value = export_rates_history.get(max(minute - 3, 0), None)
                if value is not None and minute not in export_rates_data:
                    export_rates_data[minute] = value

            self.log("ML Component: Fetched {} load data points, {:.1f} days of history".format(len(load_minutes_new), days_to_fetch))
            if 0:
                with open("ml_load_debug.json", "w") as f:
                    json.dump(
                        {
                            "now_utc": self.now_utc.isoformat(),
                            "midnight_utc": self.midnight_utc.isoformat(),
                            "minutes_now": self.minutes_now,
                            "age_days": days_to_fetch,
                            "load_minutes_now": load_minutes_now,
                            "load_minutes": load_minutes_new,
                            "load_power": load_power_data,
                            "original_load_minutes": load_minutes,
                            "car_charging_energy": car_charging_energy,
                            "pv_data": pv_data,
                            "temperature_data": temperature_data,
                            "import_rates": import_rates_data,
                            "export_rates": export_rates_data,
                        },
                        f,
                        indent=2,
                    )
            return load_minutes_new, days_to_fetch, load_minutes_now, pv_data, temperature_data, import_rates_data, export_rates_data

        except Exception as e:
            self.log("Error: ML Component: Failed to fetch load data: {}".format(e))
            self.log("Error: ML Component: {}".format(traceback.format_exc()))
            return None, 0, 0, None, None, None, None

    @staticmethod
    def _shift_channel(d, elapsed_minutes, max_minutes):
        """
        Shift historical {minute: value} keys (k >= 0) forward by elapsed time, dropping entries
        that fall beyond max_minutes. Negative keys (future data) are not shifted to avoid
        promoting future entries into persisted history.
        """
        if not d or elapsed_minutes <= 0:
            return d
        shift = round(elapsed_minutes / PREDICT_STEP) * PREDICT_STEP
        shifted = {}
        for k, v in d.items():
            # Only shift historical entries; future (negative) keys are ignored here and should be re-fetched
            if k < 0:
                continue
            new_k = k + shift
            if new_k < max_minutes:
                shifted[new_k] = v
        return shifted

    @staticmethod
    def _merge_channel(old, new):
        """Merge two channel dicts, with new values taking priority over old."""
        if old:
            merged = dict(old)
            merged.update(new)
            return merged
        return new

    def _recompute_age_days(self):
        """Recompute load_data_age_days from the actual extent of load_data keys."""
        if self.load_data:
            self.load_data_age_days = max(self.load_data.keys()) // (24 * 60)

    def _shift_fetch_data(self):
        """
        Shift existing in-memory channel dicts by the time elapsed since the last fetch to keep keys anchored to 'minutes ago from now'.
        """
        max_history_minutes = self.load_ml_database_days * 24 * 60 if self.load_ml_database_days else self.ml_max_days_history * 24 * 60

        if self.last_data_fetch:
            elapsed = (self.now_utc - self.last_data_fetch).total_seconds() / 60.0
            self.load_data = self._shift_channel(self.load_data, elapsed, max_history_minutes)
            self.pv_data = self._shift_channel(self.pv_data, elapsed, max_history_minutes)
            self.temperature_data = self._shift_channel(self.temperature_data, elapsed, max_history_minutes)
            self.import_rates_data = self._shift_channel(self.import_rates_data, elapsed, max_history_minutes)
            self.export_rates_data = self._shift_channel(self.export_rates_data, elapsed, max_history_minutes)
            self._recompute_age_days()
            # Update the reference time so the same elapsed interval is not applied more than once
            self.last_data_fetch = self.now_utc

    def _merge_fetch_data(self, load_data, age_days, load_minutes_now, pv_data, temperature_data, import_rates_data, export_rates_data):
        """
        Merge newly fetched data with existing in-memory data
        """
        self.load_data = self._merge_channel(self.load_data, load_data)
        self.pv_data = self._merge_channel(self.pv_data, pv_data) if pv_data else self.pv_data
        self.temperature_data = self._merge_channel(self.temperature_data, temperature_data) if temperature_data else self.temperature_data
        self.import_rates_data = self._merge_channel(self.import_rates_data, import_rates_data) if import_rates_data else self.import_rates_data
        self.export_rates_data = self._merge_channel(self.export_rates_data, export_rates_data) if export_rates_data else self.export_rates_data
        self._recompute_age_days()
        self.fetched_history_minutes = max(load_data) + PREDICT_STEP
        self.load_minutes_now = load_minutes_now
        self.load_minutes_now_time = self.now_utc
        self.last_data_fetch = self.now_utc
        self.data_ready = True

    async def _do_fetch(self, for_reset=False):
        """
        Shift the in-memory data to 'now', fetch fresh sensor history and merge the two.

        Re-anchors every channel plus the load_minutes_now baseline to the current time,
        so anything computed afterwards (predictions, published entity) uses data that
        belongs to the same moment as self.minutes_now.

        Args:
            for_reset: True for the reset select's own fetch, which is judged against the depth of the last normal full one
        """
        normal_full_fetch = not for_reset and not self.startup_fetch_days
        async with self.data_lock:
            self._shift_fetch_data()
            load_data, age_days, load_minutes_now, pv_data, temperature_data, import_rates_data, export_rates_data = await self._fetch_load_data()
            if load_data:
                self._merge_fetch_data(load_data, age_days, load_minutes_now, pv_data, temperature_data, import_rates_data, export_rates_data)
                if normal_full_fetch:
                    self.normal_history_minutes = self.fetched_history_minutes
            else:
                self.log("Warn: ML Component: Failed to fetch load data, no data was returned.")
        self.log("ML Component: Data fetch completed, load data age {:.1f} days, {} data points".format(self.load_data_age_days, len(self.load_data) if self.load_data else 0))

    def get_current_prediction(self):
        """
        Returns the current ML load predictions.

        Output format:
            Dict of {minute: cumulative_kwh}
        """
        return self.current_predictions

    def _log_prediction_input_table(self, now_utc):
        """
        Log a compact table of the last 288 five-minute samples (24 hours) used as input to the prediction.

        Each row shows: datetime | load(kWh) | pv(kWh) | temp(°C) | import(p/kWh) | export(p/kWh)
        Keys in the data dicts are minutes-ago from now (0 = most recent, 5 = 5 min ago, etc.).
        """
        LOOKBACK_ROWS = 288  # 24 hours at 5-min resolution
        STEP = 5

        self.log("ML Component: Prediction input table (last 24h, oldest first):")
        self.log("  {:<20} {:>10} {:>10} {:>8} {:>14} {:>14}".format("datetime", "load(kWh)", "pv(kWh)", "temp(C)", "import(p/kWh)", "export(p/kWh)"))

        for i in range(LOOKBACK_ROWS - 1, -1, -1):
            minutes_ago = i * STEP
            row_time = now_utc - timedelta(minutes=minutes_ago)
            load_val = self.load_data.get(minutes_ago, 0.0) if self.load_data else 0.0
            pv_val = self.pv_data.get(minutes_ago, 0.0) if self.pv_data else 0.0
            temp_val = self.temperature_data.get(minutes_ago, 0.0) if self.temperature_data else 0.0
            import_val = self.import_rates_data.get(minutes_ago, 0.0) if self.import_rates_data else 0.0
            export_val = self.export_rates_data.get(minutes_ago, 0.0) if self.export_rates_data else 0.0
            self.log("  {:<20} {:>10.4f} {:>10.4f} {:>8.1f} {:>14.4f} {:>14.4f}".format(row_time.strftime("%Y-%m-%d %H:%M"), load_val, pv_val, temp_val, import_val, export_val))

    def _get_predictions(self, now_utc, midnight_utc, exog_features=None):
        """
        Get current predictions for integration with load_forecast.

        Called from fetch.py to retrieve ML predictions.

        Args:
            now_utc: Current UTC timestamp
            midnight_utc: Today's midnight UTC timestamp
            exog_features: Optional dict with future exogenous data

        Returns:
            Dict of {minute: cumulative_kwh} or empty dict on fallback
        """
        if not self.ml_enable:
            self.log("ML Component: ML forecasting disabled, returning empty predictions")
            return {}

        if not self.data_ready:
            self.log("ML Component: No load data available for prediction")
            return {}

        if not self.model_valid:
            self.log("ML Component: Model not valid ({}), returning empty predictions".format(self.model_status))
            return {}

        # Generate predictions using current model
        try:
            self.log("ML Component: Generating predictions load data age {:.1f} days, {} data points".format(self.load_data_age_days, len(self.load_data) if self.load_data else 0))
            if 0:
                self._log_prediction_input_table(now_utc)
            predictions = self.predictor.predict(
                self.load_data,
                now_utc,
                midnight_utc,
                pv_minutes=self.pv_data,
                temp_minutes=self.temperature_data,
                import_rates=self.import_rates_data,
                export_rates=self.export_rates_data,
                exog_features=exog_features,
            )

            if predictions:
                self.current_predictions = predictions
                self.log("ML Component: Generated {} predictions (total {:.2f} kWh over 48h)".format(len(predictions), max(predictions.values()) if predictions else 0))
            else:
                self.log("ML Component: Predictor returned no predictions, returning previous dict")

            return self.current_predictions

        except Exception as e:
            self.log("Error: ML Component: Prediction failed: {}".format(e))
            return {}

    async def run(self, seconds, first):
        """
        Main component loop - handles data fetching, training and prediction cycles.

        Args:
            seconds: Seconds since component start
            first: True if this is the first run

        Returns:
            True if successful, False otherwise
        """
        if not self.ml_enable:
            self.api_started = True
            return True

        # Not on the first run, which loads the saved history they act on
        already_fetched = False
        if self.reset_requests and not first:
            already_fetched = await self._process_reset_requests()
        elif not self.reset_requests and (first or (seconds % PREDICTION_INTERVAL_SECONDS) == 0):
            # Again every so often, as Home Assistant forgets the select when it restarts
            self._publish_reset_select(RESET_OFF)

        # Determine if training is needed
        is_initial = not self.initial_training_done

        # Retrain if the model is older than the retrain interval (rather than on a fixed tick)
        retrain_age_seconds = (self.now_utc - self.last_train_time).total_seconds() if self.last_train_time else self.ml_retrain_interval_seconds
        should_train = not first and (retrain_age_seconds >= self.ml_retrain_interval_seconds)

        # Fetch fresh load data periodically (every N minutes)
        should_fetch = first or should_train or ((seconds % PREDICTION_INTERVAL_SECONDS) == 0)

        # Load database
        if not self.database_history_loaded and self.load_ml_database_days:
            async with self.data_lock:
                await self.load_database_history()
            is_initial = not self.initial_training_done  # loading can discard the model with the history
            should_fetch = True
            # A saved history that already spans the whole window needs only the days since it was saved, plus one of overlap
            if self.data_ready and self.last_data_fetch and self.load_data_age_days >= max(self.ml_max_days_history, self.ml_min_days):
                self.startup_fetch_days = max(0, (self.now_utc - self.last_data_fetch).days) + 2

        if should_fetch and not already_fetched:
            # Shift existing data to keep it anchored to 'minutes ago from now' before fetching new data, so that we can merge them and preserve historical depth even if the fetch returns limited history
            await self._do_fetch()

        # Check if we have data
        if not self.data_ready:
            self.log("ML Component: Waiting for load data from sensors")
            return True  # Not an error, just waiting

        # Check if we have enough data
        if self.load_data_age_days < self.ml_min_days:
            self.model_status = "insufficient_data"
            self.model_valid = False
            self.log("ML Component: Insufficient data ({:.1f} days, need {})".format(self.load_data_age_days, self.ml_min_days))
            return True

        if is_initial:
            if should_train:
                self.log("ML Component: Starting initial training")
            else:
                self.log("ML Component: Initial training is required, delaying until component has started")
                # Deferring is healthy: without a success timestamp components.is_alive() reads the
                # component as dead and the next plan run reports it as a component error until
                # training starts on the following tick (e.g. after a MODEL_VERSION bump).
                self.update_success_timestamp()
                return True
        elif should_train:
            self.log("ML Component: Starting fine-tune training ({:g}h interval), model age is {} hours".format(self.ml_retrain_interval_seconds / 3600.0, retrain_age_seconds / 3600.0))
        elif should_fetch:
            # If not training either then no need to print anything
            self.log("ML Component: No training needed, model age is {} hours".format(dp2(retrain_age_seconds / 3600.0)))

        if should_train or should_fetch:
            # Set load_ml_calculating across all NumPy-heavy work (training + predict + save). This used
            # to gate the plan's multiprocessing pool off while NumPy threads were active (fork() is
            # unsafe with live threads); the pool is gone, so this is now purely a status flag surfaced
            # via is_calculating() and logged by calculate_plan().
            if self.base.prediction_started:
                self.log("ML Component: Waiting for current prediction cycle to complete before running ML work")
                while self.base.prediction_started:
                    await asyncio.sleep(0.5)
            try:
                self.load_ml_calculating = True

                if should_train:
                    self.log("ML Component: Doing training...")
                    await self._do_training(is_initial)

                    # Training can run for many minutes, during which the data fetched above
                    # goes stale - both the lookback window feeding the prediction and the
                    # load_minutes_now baseline still refer to the pre-training time. Re-fetch
                    # so everything is anchored to the current time again. Without this a
                    # training run that straddles midnight publishes yesterday's daily total
                    # as today's baseline, inflating the forecast by a whole day of load.
                    stale_minutes = (self.now_utc - self.last_data_fetch).total_seconds() / 60.0 if self.last_data_fetch else 0
                    if stale_minutes >= PREDICT_STEP:
                        self.log("ML Component: Data is {:.0f} minutes stale after training, re-fetching before prediction".format(stale_minutes))
                        await self._do_fetch()

                # Update model validity status
                self._update_model_status()

                if should_fetch:
                    # Get predictions for the current cycle (will be used by fetch.py to publish forecast entity)
                    self._get_predictions(self.now_utc, self.midnight_utc)

                    # Publish entity with current state
                    self._publish_entity()
                    self.log("ML Component: Prediction cycle completed")

                    # Write database if enabled (uses np.savez_compressed - keep inside guard)
                    if self.load_ml_database_days:
                        await self.save_database_history()

            except Exception:
                self.log("Error: ML Component: Failed during ML work: {}".format(traceback.format_exc()))
            finally:
                self.load_ml_calculating = False
        else:
            # Update model validity status when no ML work needed
            self.load_ml_calculating = False
            self._update_model_status()

        self.update_success_timestamp()
        return True

    async def save_database_history(self):
        """Save historical channel data to a compact compressed binary file.

        Each channel (load, pv, temp, import_rate, export_rate) is stored as a dense
        float32 array indexed by step number (index i = minute i*PREDICT_STEP from now).
        A JSON metadata blob captures the save timestamp and schema version so that on
        reload we can shift the arrays to align them with the current time.

        Only historical (positive-key) data is persisted; future forecast values
        (negative keys in pv_data) are always re-fetched fresh.
        """
        if not self.database_filepath or not self.load_data:
            return

        max_steps = self.load_ml_database_days * 24 * 60 // PREDICT_STEP

        def dict_to_array(data_dict):
            """Convert sparse {minute: value} dictionary into a fixed-size numpy array."""
            arr = np.full(max_steps, np.nan, dtype=np.float32)
            if data_dict:
                for minute, value in data_dict.items():
                    # Only persist historical data (non-negative integer keys)
                    if isinstance(minute, int) and minute >= 0:
                        idx = minute // PREDICT_STEP
                        if 0 <= idx < max_steps and value is not None:
                            try:
                                val = float(value)
                                if np.isfinite(val):
                                    arr[idx] = val
                            except (ValueError, TypeError):
                                pass
            return arr

        total_steps = len(self.load_data) if self.load_data else 0

        metadata = json.dumps(
            {
                "version": DATABASE_VERSION,
                "saved_utc": self.now_utc.isoformat(),
                "step_minutes": PREDICT_STEP,
                "n_steps": total_steps,
                "age_days": float(self.load_data_age_days),
                "nan_sentinel": True,
                "iboost_subtracted": self.iboost_subtract_active(),
                "load_excluded": self.load_exclude_ids(),
                "load_car_subtracted": self.car_subtract_ids(),
                "load_iboost_subtracted": self.iboost_subtract_ids(),
            }
        )

        save_kwargs = dict(
            metadata_json=np.array(metadata),
            load=dict_to_array(self.load_data),
            pv=dict_to_array(self.pv_data),
            temp=dict_to_array(self.temperature_data),
            import_rate=dict_to_array(self.import_rates_data),
            export_rate=dict_to_array(self.export_rates_data),
        )
        np.savez_compressed(self.database_filepath, **save_kwargs)
        self.log("ML Component: Saved {} steps ({} days) of history to {}".format(total_steps, self.load_data_age_days, self.database_filepath))

    async def load_database_history(self):
        """Load and time-shift historical channel data from the compressed binary database.

        The arrays are shifted rightward by the number of 5-min steps that have elapsed
        since the file was saved, so that old data appears at the correct historical offset
        relative to the current time.  The fresh sensor fetch that follows will overwrite
        the most recent portion of each channel.
        """
        self.database_history_loaded = True

        if not self.database_filepath or not os.path.exists(self.database_filepath):
            self.log("ML Component: No database history file found, starting fresh")
            return

        try:
            # np.load is blocking disk IO - run in executor so the event loop stays alive
            with np.load(self.database_filepath, allow_pickle=False) as data:
                metadata = json.loads(str(data["metadata_json"]))

                version = metadata.get("version", 0)
                if version != DATABASE_VERSION:
                    self.log("Warn: ML Component: Database version mismatch (saved={}, current={}), discarding".format(version, DATABASE_VERSION))
                    return

                step_minutes = metadata.get("step_minutes", PREDICT_STEP)
                if step_minutes != PREDICT_STEP:
                    self.log("Warn: ML Component: Database step size mismatch (saved={}min, current={}min), discarding".format(step_minutes, PREDICT_STEP))
                    return

                # The saved load channel is already prepped; if it was saved with a different iBoost subtraction
                # (including any database from before LoadML subtracted iBoost at all) old rows would keep or lose the
                # diverter's energy unlike every fresh fetch, so discard it rather than train on a mixed series.
                # The model learnt from those rows, so it starts again too rather than forecasting that load until it unlearns it
                saved_iboost_subtracted = metadata.get("iboost_subtracted", False)
                iboost_subtracted = self.iboost_subtract_active()
                if saved_iboost_subtracted != iboost_subtracted:
                    self.log("Warn: ML Component: Database iBoost subtraction mismatch (saved={}, current={}), discarding the saved history and model".format(saved_iboost_subtracted, iboost_subtracted))
                    self.discard_model()
                    return

                # The same for loads taken out of the history: rows saved before a sensor was excluded still hold its energy
                changed = self.load_exclude_changed(metadata)
                if changed:
                    self.log("Warn: ML Component: The loads taken out of the history have changed ({}), discarding the saved history and model".format(", ".join(changed)))
                    self.discard_model()
                    return

                saved_utc = datetime.fromisoformat(metadata["saved_utc"])
                age_days = float(metadata.get("age_days", 0))
                use_nan_sentinel = metadata.get("nan_sentinel", False)

                def array_to_dict(arr):
                    """Reconstruct a sparse {minute: value} dict with keys as stored"""
                    result = {}
                    nan_format = use_nan_sentinel or np.isnan(arr).any()
                    for i in range(len(arr)):
                        val = float(arr[i])
                        if nan_format:
                            if not np.isnan(val) and np.isfinite(val):
                                result[i * PREDICT_STEP] = val
                        else:
                            if val != 0.0:
                                result[i * PREDICT_STEP] = val
                    return result

                self.load_data = array_to_dict(data["load"])
                self.pv_data = array_to_dict(data["pv"])
                self.temperature_data = array_to_dict(data["temp"])
                self.import_rates_data = array_to_dict(data["import_rate"])
                self.export_rates_data = array_to_dict(data["export_rate"])
                self.load_data_age_days = age_days
                # Restore last_data_fetch to the save time so that run()'s _shift() will
                # compute the correct elapsed time and apply the shift exactly once.
                self.last_data_fetch = saved_utc

                if self.load_data:
                    self.data_ready = True

                elapsed_minutes = (self.now_utc - saved_utc).total_seconds() / 60.0
                self.log("ML Component: Loaded database history: {} load points, {:.1f}h elapsed since save, age {:.1f} days (shift will be applied on next fetch)".format(len(self.load_data), elapsed_minutes / 60.0, self.load_data_age_days))

        except Exception as e:
            self.log("Warn: ML Component: Failed to load database history: {} - {}".format(e, traceback.format_exc()))
            # Reset any partial state
            self.load_data = None
            self.pv_data = None
            self.temperature_data = None
            self.import_rates_data = None
            self.export_rates_data = None
            self.data_ready = False

    async def _do_training(self, is_initial):
        """
        Perform model training.

        Args:
            is_initial: True for full training, False for fine-tuning
        """
        # Snapshot data under the lock so we can release it before the CPU-bound
        # training call.  predictor.train() can take 30-120 seconds on slow hardware
        # and must NOT run while holding data_lock or the asyncio event loop will freeze.
        async with self.data_lock:
            if not self.load_data:
                self.log("Warn: ML Component: No data for training")
                return

            if self.load_data_age_days < 3:
                self.log("Warn: ML Component: Training with only {} days of data, recommend 3+ days for better accuracy".format(self.load_data_age_days))

            # Shallow copies are sufficient - predictor.train() only reads the dicts
            load_data_snap = dict(self.load_data)
            pv_data_snap = dict(self.pv_data) if self.pv_data else {}
            temp_data_snap = dict(self.temperature_data) if self.temperature_data else {}
            import_rates_snap = dict(self.import_rates_data) if self.import_rates_data else {}
            export_rates_snap = dict(self.export_rates_data) if self.export_rates_data else {}
            now_utc_snap = self.now_utc
            epochs = self.ml_epochs_initial if is_initial else self.ml_epochs_update
            time_decay = min(self.ml_time_decay_days, self.load_data_age_days)
            holdout_hours = self.ml_validation_holdout_hours
            patience = self.ml_patience_initial if is_initial else self.ml_patience_update
            max_intermediate_passes = self.ml_curriculum_max_passes
            window_days = self.ml_curriculum_window_days
            step_days = self.ml_curriculum_step_days
        # Lock released - event loop is free during training

        try:
            if is_initial:
                # Curriculum: progressively expand the training window from oldest week
                # forward so the model learns gradually from historical structure.
                val_mae = self.predictor.train_curriculum(
                    load_data_snap,
                    now_utc_snap,
                    pv_minutes=pv_data_snap,
                    temp_minutes=temp_data_snap,
                    import_rates=import_rates_snap,
                    export_rates=export_rates_snap,
                    epochs=epochs,
                    time_decay_days=time_decay,
                    validation_holdout_hours=holdout_hours,
                    patience=patience,
                    curriculum_window_days=window_days,
                    curriculum_step_days=step_days,
                    max_intermediate_passes=max_intermediate_passes,
                    progress_callback=self.update_success_timestamp,
                )
            else:
                # One pass over the full dataset. The weights are already trained, so there is nothing for a
                # curriculum to build up: its windows leave out the newest days, which are what a fine-tune is
                # for, and each costs as much as this whole pass (GH#3896)
                val_mae = self.predictor.train(
                    load_data_snap,
                    now_utc_snap,
                    pv_minutes=pv_data_snap,
                    temp_minutes=temp_data_snap,
                    import_rates=import_rates_snap,
                    export_rates=export_rates_snap,
                    is_initial=False,
                    epochs=epochs,
                    time_decay_days=time_decay,
                    validation_holdout_hours=holdout_hours,
                    patience=patience,
                    progress_callback=self.update_success_timestamp,
                )

            if val_mae is not None:
                self.last_train_time = datetime.now(timezone.utc)
                self.initial_training_done = True

                # Check validation threshold
                if val_mae <= self.ml_validation_threshold:
                    self.model_valid = True
                    self.model_status = "active"
                    self.log("ML Component: Training successful, val_mae={:.4f} kWh".format(val_mae))
                else:
                    self.model_valid = False
                    self.model_status = "fallback_validation"
                    self.log("Warn: ML Component: Validation MAE ({:.4f}) exceeds threshold ({:.4f})".format(val_mae, self.ml_validation_threshold))

                # Save model (fast - no lock needed), then free the training state until the next training reloads it from the file
                if self.model_filepath and self.predictor.save(self.model_filepath):
                    self.predictor.release_training_state()
            else:
                self.log("Warn: ML Component: Training failed")

        except Exception as e:
            self.log("Error: ML Component: Training exception: {}".format(e))
            self.log("Error: " + traceback.format_exc())

    def _update_model_status(self):
        """Update model validity status based on current state."""
        if not self.predictor or not self.predictor.model_initialized:
            self.model_valid = False
            self.model_status = "not_initialized"
            return

        is_valid, reason = self.predictor.is_valid(validation_threshold=self.ml_validation_threshold, max_age_hours=self.ml_max_model_age_hours)

        if is_valid:
            self.model_valid = True
            self.model_status = "active"
        else:
            self.model_valid = False
            self.model_status = "fallback_" + reason

    def _load_baseline_now(self):
        """
        Return the cumulative load since local midnight to use as the forecast baseline.

        Normally this is the snapshot captured during the last data fetch. If that snapshot
        was taken on a previous day then the daily counter has since reset, and carrying it
        forward would add a whole day of load on top of every forecast point, so in that case
        it is re-derived from the per-step load history instead.

        Returns:
            Cumulative load in kWh since local midnight
        """
        if self.load_minutes_now_time is None or self.load_minutes_now_time.date() == self.now_utc.date():
            return self.load_minutes_now

        derived_baseline = 0.0
        if self.load_data:
            for minute in range(0, self.minutes_since_day_start(), PREDICT_STEP):
                derived_baseline += self.load_data.get(minute, 0.0)
        derived_baseline = dp4(derived_baseline)
        self.log(
            "Warn: ML Component: Load baseline of {} kWh was captured on {} which is a previous day, " "re-derived load so far today as {} kWh".format(dp2(self.load_minutes_now), self.load_minutes_now_time.strftime("%Y-%m-%d %H:%M"), dp2(derived_baseline))
        )
        return derived_baseline

    def _publish_entity(self):
        """Publish the load_forecast_ml entity with current predictions."""
        # Convert predictions to timestamp format for entity
        results = {}
        reset_amount = 0
        load_today_h1 = 0
        load_today_h8 = 0
        power_today_now = 0
        power_today_h1 = 0
        power_today_h8 = 0
        # The predictor's values are numpy, and round() keeps them numpy: publish plain floats, as a numpy
        # scalar in an attribute reaches the debug yaml as a pickled object
        load_minutes_now = float(self._load_baseline_now())
        # Future predictions
        if self.current_predictions:
            prev_value = 0
            for minute, value in self.current_predictions.items():
                value = float(value)
                timestamp = self.midnight_utc + timedelta(minutes=minute + self.minutes_now)
                timestamp_str = timestamp.strftime(TIME_FORMAT)
                # Reset at midnight
                if minute > 0 and ((minute + self.minutes_now) % (24 * 60) == 0):
                    reset_amount = value + load_minutes_now
                output_value = round(value - reset_amount + load_minutes_now, 4)
                results[timestamp_str] = output_value
                delta_value = (value - prev_value) / PREDICT_STEP * 60.0
                if minute == 0:
                    power_today_now = delta_value
                if minute == 60:
                    load_today_h1 = output_value
                    power_today_h1 = delta_value
                if minute == 60 * 8:
                    load_today_h8 = output_value
                    power_today_h8 = delta_value
                prev_value = value

        # Get model age
        model_age_hours = self.predictor.get_model_age_hours() if self.predictor else None

        # Calculate total predicted load
        total_kwh = float(max(self.current_predictions.values())) if self.current_predictions else 0

        self.dashboard_item(
            "sensor." + self.prefix + "_load_ml_forecast",
            state=self.model_status,
            attributes={
                "results": results,
                "friendly_name": "ML Load Forecast",
                "icon": "mdi:chart-line",
            },
            app="load_ml",
        )
        self.dashboard_item(
            "sensor." + self.prefix + "_load_ml_stats",
            state=round(total_kwh, 2),
            attributes={
                "load_today": dp2(load_minutes_now),
                "load_today_h1": dp2(load_today_h1),
                "load_today_h8": dp2(load_today_h8),
                "load_total": dp2(total_kwh),
                "power_today_now": dp2(power_today_now),
                "power_today_h1": dp2(power_today_h1),
                "power_today_h8": dp2(power_today_h8),
                "mae_kwh": round(float(self.predictor.validation_mae), 4) if self.predictor and self.predictor.validation_mae is not None else None,
                # Multi-step rollout error and the daily-pattern baseline it is scored against.
                # mae_kwh above is teacher-forced and stays small even when the rollout collapses.
                "rollout_mae_kwh": round(float(self.predictor.rollout_mae), 4) if self.predictor and self.predictor.rollout_mae is not None else None,
                "pattern_mae_kwh": round(float(self.predictor.pattern_mae), 4) if self.predictor and self.predictor.pattern_mae is not None else None,
                "bias_kwh": round(self.predictor.validation_bias, 4) if self.predictor and self.predictor.validation_bias is not None else None,
                "last_trained": self.last_train_time.isoformat() if self.last_train_time else None,
                "model_age_hours": round(model_age_hours, 1) if model_age_hours is not None else None,
                "training_days": self.load_data_age_days,
                "status": self.model_status,
                "load_ml_source": self.ml_source,
                "model_version": MODEL_VERSION,
                "epochs_trained": self.predictor.epochs_trained if self.predictor else 0,
                "friendly_name": "ML Load Stats",
                "state_class": "measurement",
                "unit_of_measurement": "kWh",
                "icon": "mdi:chart-line",
            },
            app="load_ml",
        )
