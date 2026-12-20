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
import time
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

# Training runs as a background task outside run()'s run_timeout, because a first curriculum on
# slow hardware can legitimately take longer than any fixed cap - and a cancelled run is thrown
# away, so a cap it always exceeds means that model never exists. It is judged on progress instead:
# no completed epoch for this long means it is stuck.
TRAINING_STALL_SECONDS = 2 * 60 * 60
# A run still progressing after this long is logged once, so slow training is visible, not silent
TRAINING_SLOW_WARN_SECONDS = 2 * 60 * 60
# Wait after a run that failed or was abandoned before trying again, rather than relaunching the
# same doomed run every minute
TRAINING_RETRY_SECONDS = 30 * 60

# Database schema version - increment when the saved format changes to force a clean rebuild
DATABASE_VERSION = 1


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
        # Curriculum learning: expand training window from oldest week forward
        self.ml_curriculum_window_days = 7  # Initial window size in days
        self.ml_curriculum_step_days = 1  # Days added per subsequent pass
        self.ml_curriculum_max_passes = 4  # Max intermediate passes (0 = no limit)
        self.load_ml_database_days = load_ml_database_days
        self.ml_validation_holdout_hours = 48
        self.run_timeout = 2 * 60 * 60  # 2 hours timeout for one run() - training is not under it, see TRAINING_STALL_SECONDS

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

        # In-flight training state. training_task is the background task run() launches training as.
        # training_running is owned by the worker thread (it clears it when the synchronous
        # curriculum truly returns, not when the awaiting task goes away), and training_cancelled is
        # the component's own cancel signal for a run that has been given up on - see _do_training.
        # The time.monotonic() stamps and flags feed _watch_training's stall and slow-run checks -
        # monotonic so a host suspend or clock step is not read as a stall - and
        # training_retry_after holds off a new run after one fails.
        self.training_task = None
        self.training_running = False
        self.training_cancelled = False
        self.training_started_monotonic = None
        self.training_progress_monotonic = None
        self.training_stalled = False
        self.training_slow_warned = False
        self.training_retry_after = None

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
        """Return whether the component is currently doing NumPy-heavy work.

        training_running is part of the answer because training runs in a background thread long
        after the run() that launched it has cleared load_ml_calculating.
        """
        return self.load_ml_calculating or self.training_running

    def training_in_flight(self):
        """Return True while a training run's task or worker thread has not finished.

        Both, because either can outlive the other: the thread keeps going after its task is
        cancelled at shutdown, and the task has work of its own before and after the thread.
        """
        return self.training_running or (self.training_task is not None and not self.training_task.done())

    def training_status(self):
        """Return idle, training or stalled, for the stats sensor."""
        if self.training_stalled:
            return "stalled"
        if self.training_in_flight():
            return "training"
        return "idle"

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
            # Fetch warns about a badly formed setting, so it is read quietly here
            exclude_entities, _ = load_exclude_entity_ids(self.get_arg("load_exclude_energy", None, indirect=False))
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
        self.load_minutes_now = load_minutes_now
        self.load_minutes_now_time = self.now_utc
        self.last_data_fetch = self.now_utc
        self.data_ready = True

    async def _do_fetch(self):
        """
        Shift the in-memory data to 'now', fetch fresh sensor history and merge the two.

        Re-anchors every channel plus the load_minutes_now baseline to the current time,
        so anything computed afterwards (predictions, published entity) uses data that
        belongs to the same moment as self.minutes_now.
        """
        async with self.data_lock:
            self._shift_fetch_data()
            load_data, age_days, load_minutes_now, pv_data, temperature_data, import_rates_data, export_rates_data = await self._fetch_load_data()
            if load_data:
                self._merge_fetch_data(load_data, age_days, load_minutes_now, pv_data, temperature_data, import_rates_data, export_rates_data)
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

        # A run launched by an earlier tick may have finished, swapping in a new model, or still be
        # going. It trains a clone, so this tick's own fetch and prediction are free to proceed.
        training_finished = self._collect_training()
        training_in_flight = self.training_in_flight()
        stall_flagged = self._watch_training() if training_in_flight else False
        if not training_in_flight:
            # Cleared here rather than when the task is collected: a thread can outlive its task
            self.training_stalled = False
        retry_wait = self.training_retry_after is not None and self.now_utc < self.training_retry_after

        # Determine if training is needed
        is_initial = not self.initial_training_done

        # Retrain if the model is older than the retrain interval (rather than on a fixed tick)
        retrain_age_seconds = (self.now_utc - self.last_train_time).total_seconds() if self.last_train_time else self.ml_retrain_interval_seconds
        should_train = not first and not training_in_flight and not retry_wait and (retrain_age_seconds >= self.ml_retrain_interval_seconds)

        # Fetch fresh load data periodically (every N minutes), and straight after a training run
        # lands so its model is published on current data rather than data fetched before a run
        # that may have taken hours - one that crossed midnight would otherwise publish yesterday's
        # daily total as today's baseline.
        should_fetch = first or should_train or training_finished or stall_flagged or ((seconds % PREDICTION_INTERVAL_SECONDS) == 0)

        # Load database
        if not self.database_history_loaded and self.load_ml_database_days:
            async with self.data_lock:
                await self.load_database_history()
            should_fetch = True
            # A saved history that already spans the whole window needs only the days since it was saved, plus one of overlap
            if self.data_ready and self.last_data_fetch and self.load_data_age_days >= max(self.ml_max_days_history, self.ml_min_days):
                self.startup_fetch_days = max(0, (self.now_utc - self.last_data_fetch).days) + 2

        if should_fetch:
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
            elif training_in_flight or retry_wait:
                # Nothing to predict with until the first run lands, but the component itself is
                # working: the run is watched by _watch_training and a failure has logged its retry.
                # The stats sensor still carries the run's progress, a stall or the retry time.
                if should_fetch:
                    self._update_model_status()
                    self._publish_entity()
                self.update_success_timestamp()
                return True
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
            if training_in_flight:
                self.log("ML Component: Training in progress, model age is {} hours".format(dp2(retrain_age_seconds / 3600.0)))
            elif retry_wait:
                self.log("ML Component: Training will be retried after {}, model age is {} hours".format(self.training_retry_after.strftime(TIME_FORMAT), dp2(retrain_age_seconds / 3600.0)))
            else:
                self.log("ML Component: No training needed, model age is {} hours".format(dp2(retrain_age_seconds / 3600.0)))

        if should_train or should_fetch:
            # Set load_ml_calculating across all NumPy-heavy work (training + predict + save). This used
            # to gate the plan's multiprocessing pool off while NumPy threads were active (fork() is
            # unsafe with live threads); the pool is gone, so this is now purely a status flag surfaced
            # via is_calculating() and logged by calculate_plan().
            if self.base.prediction_started:
                self.log("ML Component: Waiting for current prediction cycle to complete before running ML work")
                # api_stop is part of the condition because a plan cycle is itself minutes long: a
                # stop landing while one runs would otherwise be held here until it finished, which
                # is the same delay class #5075 set out to remove.
                while self.base.prediction_started and not self.api_stop:
                    await asyncio.sleep(0.5)
            try:
                self.load_ml_calculating = True

                if self.api_stop:
                    # A prediction cycle or a new training run would just add their own delay to the
                    # stop we are already answering
                    self.log("ML Component: Stopping, skipping this cycle's ML work")
                    should_fetch = False
                    should_train = False

                if should_train:
                    self._start_training(is_initial)

                # Update model validity status
                self._update_model_status()

                if should_fetch:
                    # Get predictions for the current cycle (will be used by fetch.py to publish forecast entity)
                    self._get_predictions(self.now_utc, self.midnight_utc)

                    # Publish entity with current state, including whether training is running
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
                # diverter's energy unlike every fresh fetch, so discard it rather than train on a mixed series
                saved_iboost_subtracted = metadata.get("iboost_subtracted", False)
                iboost_subtracted = self.iboost_subtract_active()
                if saved_iboost_subtracted != iboost_subtracted:
                    self.log("Warn: ML Component: Database iBoost subtraction mismatch (saved={}, current={}), discarding".format(saved_iboost_subtracted, iboost_subtracted))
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

    def training_stop_requested(self):
        """Return True when this training run has been cancelled, so the worker thread abandons it.

        Three sources, because a training run outlives its task: api_stop for an ordinary shutdown,
        fatal_error because ComponentBase.start() exits on it without ever calling stop(), and
        training_cancelled for a run given up on while the component carries on - one that stalled,
        or whose task was cancelled - where api_stop is still False, so without it the worker
        thread would train on unwatched.
        """
        return self.api_stop or self.fatal_error or self.training_cancelled

    def _start_training(self, is_initial):
        """Launch a training run as a background task on this component's loop, without awaiting it.

        Awaiting it would put the run under run()'s run_timeout, and the watchdog would cancel - and
        so throw away - any curriculum longer than that, which a first run on slow hardware can
        legitimately be, every time, so that model would never exist. It trains a clone, so later
        ticks keep predicting from the live model meanwhile, and _watch_training judges it on
        progress instead of a deadline.
        """
        self.training_started_monotonic = time.monotonic()
        self.training_progress_monotonic = self.training_started_monotonic
        self.training_stalled = False
        self.training_slow_warned = False
        self.training_retry_after = None
        self.log("ML Component: Doing training...")
        self.training_task = asyncio.ensure_future(self._do_training(is_initial))

    def _training_progress(self):
        """Per-epoch heartbeat from the worker thread, for _watch_training's stall check."""
        self.training_progress_monotonic = time.monotonic()

    def _watch_training(self):
        """Check an in-flight training run for a stall, and log one that is slow but progressing.

        A run with no completed epoch for TRAINING_STALL_SECONDS is told to abandon itself and
        flagged on the stats sensor. The live model keeps serving either way. A thread stuck inside a
        single epoch will not see the request until it gets out, so the flag stays up until it does.

        Returns:
            True when this call newly flagged a stall, so the caller can publish it
        """
        if self.training_stalled:
            return False

        now = time.monotonic()
        silent_seconds = now - self.training_progress_monotonic if self.training_progress_monotonic is not None else 0
        if silent_seconds >= TRAINING_STALL_SECONDS:
            self.training_stalled = True
            self.training_cancelled = True
            self.log("Error: ML Component: Training has made no progress for {} minutes, asking it to abandon the run - the current model stays in use".format(int(silent_seconds // 60)))
            return True

        running_seconds = now - self.training_started_monotonic if self.training_started_monotonic is not None else 0
        if running_seconds >= TRAINING_SLOW_WARN_SECONDS and not self.training_slow_warned:
            self.training_slow_warned = True
            self.log("Warn: ML Component: Training has been running for {:.1f} hours and is still progressing (last epoch {:.0f} minutes ago)".format(running_seconds / 3600.0, silent_seconds / 60.0))
        return False

    def _training_time_iso(self, monotonic_stamp):
        """Render a time.monotonic() stamp from the in-flight run as a wall-clock ISO time, or None."""
        if monotonic_stamp is None or not self.training_in_flight():
            return None
        return (datetime.now(timezone.utc) - timedelta(seconds=time.monotonic() - monotonic_stamp)).isoformat()

    def _collect_training(self):
        """Clear a finished training task, returning True when one has finished since the last tick."""
        task = self.training_task
        if task is None or not task.done():
            return False
        self.training_task = None
        if not task.cancelled() and task.exception() is not None:
            # _do_training catches its own exceptions, so this is a bug in that handling - report
            # it rather than letting it vanish with the task
            self.log("Error: ML Component: Training task failed: {}".format(task.exception()))
        return True

    def _schedule_training_retry(self):
        """Hold off the next training run after one that failed or was abandoned."""
        self.training_retry_after = self.now_utc + timedelta(seconds=TRAINING_RETRY_SECONDS)
        self.log("ML Component: Will retry training after {}".format(self.training_retry_after.strftime(TIME_FORMAT)))

    async def _do_training(self, is_initial):
        """
        Perform one model training run, as the background task _start_training launches.

        Trains a clone of the live predictor on a worker thread and swaps it in only if the run
        succeeds, scheduling a retry if it fails or is abandoned.

        Args:
            is_initial: True for full training, False for fine-tuning
        """
        # Snapshot data under the lock so we can release it before the CPU-bound
        # training call.  A curriculum run is many passes of many epochs and routinely takes
        # minutes, so it must NOT run while holding data_lock, and must not run on the event
        # loop either - see the to_thread call below.
        async with self.data_lock:
            if not self.load_data:
                self.log("Warn: ML Component: No data for training")
                self._schedule_training_retry()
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
            window_days = self.ml_curriculum_window_days
            # The initial curriculum walks the window out in fixed wider steps with a capped pass
            # count rather than following the configured fine-tune sizing, so the first model is
            # built from the oldest data forward without the run growing unbounded with history.
            if is_initial:
                step_days = 5
                max_intermediate_passes = 8
            else:
                step_days = self.ml_curriculum_step_days
                max_intermediate_passes = self.ml_curriculum_max_passes
        # Lock released

        # Train a clone, not the live predictor. Training mutates the model in place for the whole
        # run, so the live one would be part-trained and racing the thread for anything that reads
        # it in the meantime, and left part-trained by a run that is abandoned, fails or raises.
        # The clone replaces it only once a run succeeds; otherwise it is simply dropped. It is
        # taken on the worker thread, keeping the deep copy off the loop and inside the error
        # handling below.
        live_predictor = self.predictor

        # Tracks whether the stop hook ever actually answered True during this run. train() and
        # train_curriculum() both return None for "aborted" and for "every pass failed", so reading
        # the hook again after the fact would file a genuine data failure as an abandonment whenever
        # a stop happened to land in between - and then never count the error or warn about it.
        stop_signalled = {"tripped": False}

        def stop_hook():
            """Answer the trainer's abort question, remembering a True so the caller can tell why."""
            if self.training_stop_requested():
                stop_signalled["tripped"] = True
                return True
            return False

        def run_training():
            """Run the curriculum on this worker thread, owning the in-flight flag for its lifetime.

            The flag is raised and cleared here rather than in the awaiting coroutine because a
            cancelled coroutine never reaches its own cleanup, while this thread always finishes.
            """
            self.training_running = True
            try:
                trainee = live_predictor.clone()
                return trainee, trainee.train_curriculum(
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
                    progress_callback=self._training_progress,
                    stop_callback=stop_hook,
                )
            finally:
                self.training_running = False

        self.training_cancelled = False
        try:
            # Run the curriculum on a worker thread. It is synchronous, CPU-bound and minutes long,
            # so calling it directly would pin this component's event loop for its whole duration:
            # api_stop would go unnoticed and a shutdown landing mid-training would sit waiting on
            # this component's thread (#5075).
            try:
                trainee, val_mae = await asyncio.to_thread(run_training)
            except asyncio.CancelledError:
                # Cancelling this task - the component's loop being torn down at shutdown, say -
                # does nothing to the worker thread already inside train_curriculum. Trip our own
                # stop signal so the thread abandons itself at its next epoch check instead of
                # training on unwatched, then let the cancellation propagate.
                self.training_cancelled = True
                self.log("Warn: ML Component: Training task was cancelled - asking the training thread to abandon the run")
                raise

            if val_mae is None and stop_signalled["tripped"]:
                # Abandoned on purpose, not a failure. The part-trained clone is dropped, and the
                # live model is exactly as it was before the run
                self.log("ML Component: Training abandoned because the run stalled, was cancelled or the component is stopping")
                if not self.api_stop and not self.fatal_error:
                    self._schedule_training_retry()
                return

            if val_mae is not None:
                self.predictor = trainee
                self.training_retry_after = None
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
                self._schedule_training_retry()

        except Exception as e:
            self.log("Error: ML Component: Training exception: {}".format(e))
            self.log("Error: " + traceback.format_exc())
            self._schedule_training_retry()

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
                "training_status": self.training_status(),
                "training_started": self._training_time_iso(self.training_started_monotonic),
                "training_last_progress": self._training_time_iso(self.training_progress_monotonic),
                "training_retry_after": self.training_retry_after.isoformat() if self.training_retry_after else None,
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
