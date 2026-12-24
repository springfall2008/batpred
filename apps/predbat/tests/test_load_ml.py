# -----------------------------------------------------------------------------
# Predbat Home Battery System
# Copyright Trefor Southwell 2026 - All Rights Reserved
# This application maybe used for personal use only and not for commercial use
# -----------------------------------------------------------------------------
# fmt: off
# pylint: disable=consider-using-f-string
# pylint: disable=line-too-long
# pylint: disable=attribute-defined-outside-init
# fmt: on

from utils import dp4
import copy
import numpy as np
from datetime import datetime, timezone, timedelta
import tempfile
import os
from dateutil import parser

from load_predictor import LoadPredictor, OUTPUT_STEPS, HIDDEN_SIZES, TOTAL_FEATURES, STEP_MINUTES, CHUNK_MINUTES, relu, huber_loss


def test_load_ml(my_predbat=None):
    """
    Comprehensive test suite for ML Load Forecaster.

    Tests all major functionality including:
    - MLP forward/backward pass correctness
    - Dataset creation with cyclical features
    - Training convergence on synthetic data
    - Model save/load with version check
    - Cold-start and fine-tune scenarios
    - Validation failure fallback
    """

    # Registry of all sub-tests
    sub_tests = [
        ("relu_functions", _test_relu_functions, "ReLU activation"),
        ("huber_loss_functions", _test_huber_loss_functions, "Huber loss computation"),
        ("forward_pass", _test_forward_pass, "Forward pass computation"),
        ("backward_pass", _test_backward_pass, "Backward pass gradient computation"),
        ("cyclical_features", _test_cyclical_features, "Cyclical time feature encoding"),
        ("load_to_energy", _test_load_to_energy, "Convert cumulative load to energy per step"),
        ("pv_energy_conversion", _test_pv_energy_conversion, "Convert PV data including future forecasts"),
        ("dataset_creation", _test_dataset_creation, "Dataset creation from load data"),
        ("dataset_with_pv", _test_dataset_with_pv, "Dataset creation with PV features"),
        ("dataset_with_temp", _test_dataset_with_temp, "Dataset creation with temperature features"),
        ("normalization", _test_normalization, "Z-score normalization correctness"),
        ("ema_normalization", _test_ema_normalization, "EMA normalization drift tracking during fine-tuning"),
        ("normalization_bounded", _test_normalization_bounded, "Normalised features held within FEATURE_Z_LIMIT on every normalisation path"),
        ("rate_spike_bounded_inputs", _test_rate_spike_bounded_inputs, "A rate spike reaches the network bounded, in training and in prediction"),
        ("adam_optimizer", _test_adam_optimizer, "Adam optimiser step"),
        ("training_convergence", _test_training_convergence, "Training convergence on synthetic data"),
        ("training_with_pv", _test_training_with_pv, "Training with PV input features"),
        ("training_with_temp", _test_training_with_temp, "Training with temperature input features"),
        ("model_persistence", _test_model_persistence, "Model save/load with version check"),
        ("model_version_discards_unbounded", _test_model_version_discards_unbounded, "A model saved before the inputs were bounded is discarded on load"),
        ("model_limit_mismatch_discards", _test_model_limit_mismatch_discards, "A model saved under a different input limit is discarded on load"),
        ("cold_start", _test_cold_start, "Cold start with insufficient data"),
        ("fine_tune", _test_fine_tune, "Fine-tune on recent data"),
        ("curriculum_training", _test_curriculum_training, "Curriculum training with progressive window expansion"),
        ("training_progress_callback", _test_training_progress_callback, "Training reports liveness through progress_callback"),
        ("training_progress_reported", _test_component_records_training_progress, "Component records training progress from every epoch"),
        ("training_stop_callback", _test_training_stops_on_stop_callback, "Training abandons a run when the stop hook trips"),
        ("training_off_event_loop", _test_component_training_does_not_block_event_loop, "Component training leaves its event loop free to run"),
        ("training_abandoned_on_stop", _test_component_training_abandons_run_on_stop, "Component abandons an in-flight training run when stopping"),
        ("clone_is_independent", _test_clone_is_independent, "Training a clone leaves the original model untouched"),
        ("training_swaps_clone_on_success", _test_component_training_swaps_in_clone_only_on_success, "Component swaps in its trained clone only when the run succeeds"),
        ("untrained_model_not_valid", _test_untrained_model_is_not_valid, "A model that never completed a training does not read as valid"),
        ("training_task_cancel", _test_component_training_survives_task_cancel, "A cancelled training task stops the training thread instead of orphaning it"),
        ("training_in_background", _test_component_training_runs_in_background, "run() trains in the background and keeps predicting meanwhile"),
        ("initial_training_published", _test_component_initial_training_is_published, "Ticks during a first training run keep the stats sensor current"),
        ("training_stall_and_slow", _test_component_training_stall_and_slow_run, "A slow training run is logged once and a stalled one abandoned and reported"),
        ("training_retry_backoff", _test_component_training_retry_backoff, "A failed training run is retried after a backoff, not on the next tick"),
        ("training_failure_not_abandon", _test_component_training_failure_is_not_reported_as_abandoned, "An all-passes-failed run is reported as a failure, not an abandonment"),
        ("prediction", _test_prediction, "End-to-end prediction"),
        ("prediction_with_pv", _test_prediction_with_pv, "Prediction with PV forecast data"),
        ("prediction_with_temp", _test_prediction_with_temp, "Prediction with temperature forecast data"),
        ("component_fetch_load_data", _test_component_fetch_load_data, "LoadMLComponent _fetch_load_data method"),
        ("component_publish_entity", _test_component_publish_entity, "LoadMLComponent _publish_entity method"),
        ("component_stale_midnight_baseline", _test_component_stale_midnight_baseline, "LoadMLComponent baseline handling when publishing crosses midnight"),
        ("car_subtraction_direct", _test_car_subtraction_direct, "Direct car_subtraction method with interpolation and smoothing"),
        ("component_startup_fetch_days", _test_component_startup_fetch_days, "LoadMLComponent first fetch after loading saved history only covers the days since the save"),
        ("component_run_data_merge", _test_component_run_data_merge, "LoadMLComponent run() data fetch, save and merge across two runs"),
        ("component_retrain_interval", _test_component_retrain_interval, "YAML retraining interval, boundaries, startup and prediction cadence"),
        ("component_init_predictor_last_train_time", _test_component_init_predictor_sets_last_train_time, "LoadMLComponent _init_predictor sets last_train_time from embedded training_timestamp"),
        ("nan_inf_robustness", _test_nan_inf_robustness, "LoadPredictor handles NaN, Inf, and None across input channels without NaN loss"),
        ("database_zero_preservation", _test_database_zero_preservation, "Database save/load preserves 0.0 values across roundtrip"),
        ("database_iboost_prep_mismatch", _test_database_iboost_prep_mismatch, "Database is discarded when its iBoost subtraction differs from the current config"),
        ("curriculum_90day_intermediate_passes", _test_curriculum_90day_intermediate_passes, "Curriculum training across 90-day window with 8 intermediate passes"),
        # ("real_data_training", _test_real_data_training, "Train on real data with chart"),
        # ("pretrained_model_prediction", _test_pretrained_model_prediction, "Load pre-trained model and generate predictions with chart"),
    ]

    failed_tests = []
    passed_count = 0

    for name, test_func, description in sub_tests:
        try:
            print(f"  Running {name}: {description}...", end=" ")
            test_func()
            print("PASS")
            passed_count += 1
        except Exception as e:
            print(f"FAIL: {e}")
            import traceback

            traceback.print_exc()
            failed_tests.append((name, str(e)))

    print(f"\nML Load Forecaster Tests: {passed_count}/{len(sub_tests)} passed")
    if failed_tests:
        print("Failed tests:")
        for name, error in failed_tests:
            print(f"  - {name}: {error}")
        assert False, f"ML Load Forecaster: {len(failed_tests)} tests failed"


def _test_relu_functions():
    """Test ReLU activation"""
    # Test ReLU
    x = np.array([-2, -1, 0, 1, 2])
    expected = np.array([0, 0, 0, 1, 2])
    result = relu(x)
    assert np.allclose(result, expected), f"ReLU output mismatch: {result} vs {expected}"


def _test_huber_loss_functions():
    """Test Huber loss computation"""
    # Test with small error (L2 region)
    y_true = np.array([[1.0, 2.0, 3.0]])
    y_pred = np.array([[1.1, 2.1, 3.1]])  # Error = 0.1
    loss = huber_loss(y_true, y_pred, delta=1.0)
    # For small errors, Huber is 0.5 * error^2
    expected = 0.5 * (0.1**2)
    assert abs(loss - expected) < 0.01, f"Huber loss for small error: expected {expected}, got {loss}"

    # Test with large error (L1 region)
    y_pred_large = np.array([[3.0, 4.0, 5.0]])  # Error = 2.0
    loss_large = huber_loss(y_true, y_pred_large, delta=1.0)
    # For large errors, Huber is delta * (|error| - 0.5 * delta)
    expected_large = 1.0 * (2.0 - 0.5)
    assert abs(loss_large - expected_large) < 0.1, f"Huber loss for large error: expected {expected_large}, got {loss_large}"


def _test_forward_pass():
    """Test that forward pass produces expected output shape and values"""
    predictor = LoadPredictor(learning_rate=0.001)

    # Initialize weights
    predictor._initialize_weights()

    # Create test input: batch of 2, with TOTAL_FEATURES features
    X = np.random.randn(2, TOTAL_FEATURES).astype(np.float32)

    # Forward pass
    output, activations, pre_activations, dropout_masks = predictor._forward(X)

    # Check output shape: should be (batch_size, OUTPUT_STEPS)
    assert output.shape == (2, OUTPUT_STEPS), f"Expected output shape (2, {OUTPUT_STEPS}), got {output.shape}"

    # Check that output is finite
    assert np.all(np.isfinite(output)), "Forward pass produced non-finite values"

    # Check activations structure
    assert len(activations) == len(HIDDEN_SIZES) + 2, "Wrong number of activations"
    assert len(pre_activations) == len(HIDDEN_SIZES) + 1, "Wrong number of pre-activations"


def _test_backward_pass():
    """Test that backward pass produces gradients with correct shapes"""
    predictor = LoadPredictor(learning_rate=0.001)
    predictor._initialize_weights()

    # Forward pass
    np.random.seed(42)
    X = np.random.randn(4, TOTAL_FEATURES).astype(np.float32)
    y_true = np.random.randn(4, OUTPUT_STEPS).astype(np.float32)

    output, activations, pre_activations, dropout_masks = predictor._forward(X)

    # Backward pass
    weight_grads, bias_grads = predictor._backward(y_true, activations, pre_activations)

    # Check that gradients exist for all weight layers
    assert len(weight_grads) == len(HIDDEN_SIZES) + 1, "Wrong number of weight gradients"
    assert len(bias_grads) == len(HIDDEN_SIZES) + 1, "Wrong number of bias gradients"

    # Check gradient shapes match weight shapes
    for i, (w_grad, w) in enumerate(zip(weight_grads, predictor.weights)):
        assert w_grad.shape == w.shape, f"Weight gradient {i} shape mismatch: {w_grad.shape} vs {w.shape}"

    for i, (b_grad, b) in enumerate(zip(bias_grads, predictor.biases)):
        assert b_grad.shape == b.shape, f"Bias gradient {i} shape mismatch: {b_grad.shape} vs {b.shape}"


def _test_cyclical_features():
    """Test cyclical time feature encoding"""
    predictor = LoadPredictor()

    # Test midnight (minute 0)
    features = predictor._create_time_features(0, 0)
    assert len(features) == 6, "Should have 6 time features"
    assert abs(features[0] - 0.0) < 1e-6, "Midnight sin should be 0"
    assert abs(features[1] - 1.0) < 1e-6, "Midnight cos should be 1"

    # Test noon (minute 720)
    features = predictor._create_time_features(720, 0)
    assert abs(features[0] - 0.0) < 1e-6, "Noon sin should be 0"
    assert abs(features[1] - (-1.0)) < 1e-6, "Noon cos should be -1"

    # Test 6 AM (minute 360) - sin should be 1, cos should be 0
    features = predictor._create_time_features(360, 0)
    assert abs(features[0] - 1.0) < 1e-6, "6 AM sin should be 1"
    assert abs(features[1] - 0.0) < 1e-6, "6 AM cos should be 0"

    # Test Monday (dow 0) vs Thursday (dow 3)
    features_mon = predictor._create_time_features(0, 0)
    features_thu = predictor._create_time_features(0, 3)
    assert features_mon[2] != features_thu[2], "Different days should have different encodings"

    # Test seasonality features (day_of_year): day 1 (Jan 1) vs day 183 (~Jul 2)
    features_jan = predictor._create_time_features(0, 0, day_of_year=1)
    features_jul = predictor._create_time_features(0, 0, day_of_year=183)
    assert abs(features_jan[4] - 0.0) < 1e-4, "Jan 1 season_sin should be ~0"
    assert abs(features_jan[5] - 1.0) < 1e-4, "Jan 1 season_cos should be ~1"
    assert features_jan[4] != features_jul[4], "Different seasons should have different sin encodings"
    assert features_jan[5] != features_jul[5], "Different seasons should have different cos encodings"


def _test_load_to_energy():
    """Test conversion of cumulative load to energy per step"""
    predictor = LoadPredictor()

    # Create synthetic cumulative load data
    # Cumulative: minute 0 = 10, minute 5 = 9, minute 10 = 8, etc.
    load_minutes = {0: 10.0, 5: 9.0, 10: 8.0, 15: 7.5, 20: 7.0}

    energy_per_step = predictor._load_to_energy_per_step(load_minutes)

    # Energy from 0-5: 10 - 9 = 1
    assert abs(energy_per_step.get(0, -1) - 1.0) < 1e-6, "Energy 0-5 should be 1.0"
    # Energy from 5-10: 9 - 8 = 1
    assert abs(energy_per_step.get(5, -1) - 1.0) < 1e-6, "Energy 5-10 should be 1.0"
    # Energy from 10-15: 8 - 7.5 = 0.5
    assert abs(energy_per_step.get(10, -1) - 0.5) < 1e-6, "Energy 10-15 should be 0.5"
    # Energy from 15-20: 7.5 - 7 = 0.5
    assert abs(energy_per_step.get(15, -1) - 0.5) < 1e-6, "Energy 15-20 should be 0.5"


def _test_pv_energy_conversion():
    """Test conversion of PV data including future forecasts (negative minutes)"""
    predictor = LoadPredictor()

    # Create PV data with both historical (positive) and future (negative) minutes
    # Historical: minute 0-20 (backwards in time)
    # Future: minute -5 to -20 (forward in time)
    pv_minutes = {
        # Historical (cumulative decreasing as we go back in time)
        0: 10.0,
        5: 9.0,
        10: 8.0,
        15: 7.0,
        20: 6.0,
        # Future forecasts (cumulative increasing as we go forward)
        -5: 11.0,
        -10: 12.5,
        -15: 14.0,
        -20: 15.0,
    }

    pv_energy_per_step = predictor._load_to_energy_per_step(pv_minutes)

    # Historical energy (positive minutes, going backwards)
    # Energy from 0-5: 10 - 9 = 1
    assert abs(pv_energy_per_step.get(0, -1) - 1.0) < 1e-6, "PV energy 0-5 should be 1.0"
    # Energy from 5-10: 9 - 8 = 1
    assert abs(pv_energy_per_step.get(5, -1) - 1.0) < 1e-6, "PV energy 5-10 should be 1.0"

    # Future energy (negative minutes, going forward)
    # Energy from -20 to -15: 15.0 - 14.0 = 1.0
    assert abs(pv_energy_per_step.get(-20, -1) - 1.0) < 1e-6, f"PV future energy -20 to -15 should be 1.0, got {pv_energy_per_step.get(-20, -1)}"
    # Energy from -15 to -10: 14.0 - 12.5 = 1.5
    assert abs(pv_energy_per_step.get(-15, -1) - 1.5) < 1e-6, f"PV future energy -15 to -10 should be 1.5, got {pv_energy_per_step.get(-15, -1)}"
    # Energy from -10 to -5: 12.5 - 11.0 = 1.5
    assert abs(pv_energy_per_step.get(-10, -1) - 1.5) < 1e-6, f"PV future energy -10 to -5 should be 1.5, got {pv_energy_per_step.get(-10, -1)}"
    # Energy from -5 to 0: 11.0 - 10.0 = 1.0
    assert abs(pv_energy_per_step.get(-5, -1) - 1.0) < 1e-6, f"PV future energy -5 to 0 should be 1.0, got {pv_energy_per_step.get(-5, -1)}"


def _create_synthetic_pv_data(n_days=7, now_utc=None, forecast_hours=48):
    """Create synthetic PV data for testing (historical + forecast).

    Returns per-5-min energy (kWh per step) -- not cumulative.
    Positive keys = historical (minute 0 = now), negative keys = future.
    """
    if now_utc is None:
        now_utc = datetime.now(timezone.utc)

    pv_minutes = {}

    # Historical PV (positive minutes, backwards from now)
    n_minutes = n_days * 24 * 60
    # Start from a multiple of STEP_MINUTES and go down to 0
    start_minute = (n_minutes // STEP_MINUTES) * STEP_MINUTES
    for minute in range(start_minute, -STEP_MINUTES, -STEP_MINUTES):
        dt = now_utc - timedelta(minutes=minute)
        hour = dt.hour

        # PV generation pattern: 0 at night, peak at midday
        if 6 <= hour < 18:
            # Peak around noon (hour 12)
            hour_offset = abs(hour - 12)
            energy = max(0, 0.5 - hour_offset * 0.08 + 0.05 * np.random.randn())
        else:
            energy = 0.0

        # Store per-step energy directly (not cumulative)
        pv_minutes[minute] = max(0.0, energy)

    # Future PV forecast (negative minutes, forward from now)
    # Negative key -5 = first future step, -10 = second, etc.
    for step in range(1, (forecast_hours * 60 // STEP_MINUTES) + 1):
        minute = -step * STEP_MINUTES
        dt = now_utc + timedelta(minutes=step * STEP_MINUTES)
        hour = dt.hour

        # Same pattern for forecast
        if 6 <= hour < 18:
            hour_offset = abs(hour - 12)
            energy = max(0, 0.5 - hour_offset * 0.08 + 0.05 * np.random.randn())
        else:
            energy = 0.0

        # Store per-step energy for each future step (not cumulative)
        pv_minutes[minute] = max(0.0, energy)

    return pv_minutes


def _create_synthetic_temp_data(n_days=7, now_utc=None, forecast_hours=48):
    """Create synthetic temperature data for testing (historical + forecast)"""
    if now_utc is None:
        now_utc = datetime.now(timezone.utc)

    temp_minutes = {}

    # Historical temperature (positive minutes, backwards from now)
    n_minutes = n_days * 24 * 60
    start_minute = (n_minutes // STEP_MINUTES) * STEP_MINUTES
    for minute in range(start_minute, -STEP_MINUTES, -STEP_MINUTES):
        dt = now_utc - timedelta(minutes=minute)
        hour = dt.hour + dt.minute / 60.0  # Fractional hour for smooth variation

        # Smooth sinusoidal daily temperature pattern
        # Temperature peaks around 1pm (hour 13) and minimum around 1am (hour 1)
        # Using cosine wave shifted so maximum is at hour 13
        hours_since_peak = (hour - 13.0) % 24.0
        daily_cycle = np.cos(2 * np.pi * hours_since_peak / 24.0)

        # Base temp 6°C, amplitude 4°C, so range is 2°C to 10°C
        # Add small multi-day variation (0.5°C amplitude over 3-day cycle)
        day_num = minute / (24 * 60)
        multi_day_variation = 0.5 * np.sin(2 * np.pi * day_num / 3.0)

        temp = 6.0 + 4.0 * daily_cycle + multi_day_variation

        temp = max(-10.0, min(40.0, temp))  # Reasonable bounds
        temp_minutes[minute] = temp

    # Future temperature forecast (negative minutes, forward from now)
    for step in range(1, (forecast_hours * 60 // STEP_MINUTES) + 1):
        minute = -step * STEP_MINUTES
        dt = now_utc + timedelta(minutes=step * STEP_MINUTES)
        hour = dt.hour + dt.minute / 60.0  # Fractional hour for smooth variation

        # Same smooth pattern for forecast
        hours_since_peak = (hour - 13.0) % 24.0
        daily_cycle = np.cos(2 * np.pi * hours_since_peak / 24.0)

        # Continue the multi-day variation into the future
        day_num = -minute / (24 * 60)  # Negative minute means future
        multi_day_variation = 0.5 * np.sin(2 * np.pi * day_num / 3.0)

        temp = 6.0 + 4.0 * daily_cycle + multi_day_variation

        temp = max(-10.0, min(40.0, temp))
        temp_minutes[minute] = temp

    return temp_minutes


def _create_synthetic_load_data(n_days=7, now_utc=None):
    """Create synthetic load data for testing.

    Returns per-5-min energy (kWh per step) -- not cumulative.
    Positive keys = historical, minute 0 = most recent.
    """
    if now_utc is None:
        now_utc = datetime.now(timezone.utc)

    n_minutes = n_days * 24 * 60
    load_minutes = {}

    # Build backwards from now (minute 0 = now)
    # Start from a multiple of STEP_MINUTES and go down to 0
    start_minute = (n_minutes // STEP_MINUTES) * STEP_MINUTES
    for minute in range(start_minute, -STEP_MINUTES, -STEP_MINUTES):
        # Time for this minute
        dt = now_utc - timedelta(minutes=minute)
        hour = dt.hour

        # Simple daily pattern: higher during day
        if 6 <= hour < 22:
            energy = 0.2 + 0.1 * np.random.randn()  # ~0.2 kWh per 5 min during day
        else:
            energy = 0.05 + 0.02 * np.random.randn()  # ~0.05 kWh at night

        # Store per-step energy directly (not cumulative)
        load_minutes[minute] = max(0.0, energy)

    return load_minutes


def _test_dataset_creation():
    """Test dataset creation from load minute data with train/val split"""
    predictor = LoadPredictor()
    now_utc = datetime.now(timezone.utc)

    # Create synthetic load data: 7 days
    np.random.seed(42)
    load_data = _create_synthetic_load_data(n_days=7, now_utc=now_utc)

    # Create dataset - now returns 5 values (train + val split)
    X_train, y_train, train_weights, X_val, y_val = predictor._create_dataset(load_data, now_utc, time_decay_days=7)

    # Should have valid training samples
    assert X_train is not None, "Training X should not be None"
    assert X_train.shape[0] > 0, "Training should have samples"
    assert X_train.shape[0] == y_train.shape[0], "X_train and y_train should have same number of samples"
    assert train_weights.shape[0] == X_train.shape[0], "Train weights should match training samples"

    # Should have validation samples
    assert X_val is not None, "Validation X should not be None"
    assert X_val.shape[0] > 0, "Validation should have samples"
    assert X_val.shape[0] == y_val.shape[0], "X_val and y_val should have same number of samples"

    # Feature dimension: TOTAL_FEATURES
    assert X_train.shape[1] == TOTAL_FEATURES, f"Expected {TOTAL_FEATURES} features, got {X_train.shape[1]}"

    # Output dimension: OUTPUT_STEPS (1 for autoregressive)
    assert y_train.shape[1] == OUTPUT_STEPS, f"Expected {OUTPUT_STEPS} outputs, got {y_train.shape[1]}"

    # Validation should be approximately 24h worth of chunks (48 at 30-min intervals)
    expected_val_samples = 24 * 60 // CHUNK_MINUTES
    assert abs(X_val.shape[0] - expected_val_samples) < 5, f"Expected ~{expected_val_samples} val samples, got {X_val.shape[0]}"


def _test_dataset_with_pv():
    """Test dataset creation includes PV features correctly"""
    predictor = LoadPredictor()
    # Use a fixed daytime hour to ensure PV generation
    now_utc = datetime(2024, 6, 15, 12, 0, 0, tzinfo=timezone.utc)  # Noon on summer day

    # Create synthetic load and PV data
    np.random.seed(42)
    load_data = _create_synthetic_load_data(n_days=7, now_utc=now_utc)
    pv_data = _create_synthetic_pv_data(n_days=7, now_utc=now_utc, forecast_hours=0)  # Historical only for training

    # Create dataset with PV data
    X_train, y_train, train_weights, X_val, y_val = predictor._create_dataset(load_data, now_utc, pv_minutes=pv_data, time_decay_days=7)
    X_train = np.asarray(X_train)  # inspecting feature blocks by column needs the assembled rows

    # Should have valid samples
    assert X_train is not None, "Training X should not be None"
    assert X_train.shape[0] > 0, "Training should have samples"

    # Feature dimension should include PV features: load + PV + temp + import_rates + export_rates + time = TOTAL_FEATURES
    from load_predictor import NUM_LOAD_FEATURES, NUM_PV_FEATURES, NUM_TEMP_FEATURES, NUM_IMPORT_RATE_FEATURES, NUM_EXPORT_RATE_FEATURES, NUM_TIME_FEATURES

    expected_features = NUM_LOAD_FEATURES + NUM_PV_FEATURES + NUM_TEMP_FEATURES + NUM_IMPORT_RATE_FEATURES + NUM_EXPORT_RATE_FEATURES + NUM_TIME_FEATURES
    assert X_train.shape[1] == expected_features, f"Expected {expected_features} features with PV, got {X_train.shape[1]}"
    assert X_train.shape[1] == TOTAL_FEATURES, f"TOTAL_FEATURES should be {expected_features}, is {TOTAL_FEATURES}"

    # Verify PV features are not all zeros (unless no PV data provided)
    # PV features are in the middle section: indices NUM_LOAD_FEATURES to NUM_LOAD_FEATURES+NUM_PV_FEATURES
    pv_feature_section = X_train[:, NUM_LOAD_FEATURES : NUM_LOAD_FEATURES + NUM_PV_FEATURES]
    # At least some PV values should be non-zero (during daylight hours)
    assert np.any(pv_feature_section > 0), "PV features should contain some non-zero values"

    # Temperature features should be all zeros since we didn't provide temp_minutes
    temp_feature_section = X_train[:, NUM_LOAD_FEATURES + NUM_PV_FEATURES : NUM_LOAD_FEATURES + NUM_PV_FEATURES + NUM_TEMP_FEATURES]
    assert np.all(temp_feature_section == 0), "Temperature features should be zero when no temp data provided"

    # Import/export rate features should be all zeros since we didn't provide rate data
    import_rate_section = X_train[:, NUM_LOAD_FEATURES + NUM_PV_FEATURES + NUM_TEMP_FEATURES : NUM_LOAD_FEATURES + NUM_PV_FEATURES + NUM_TEMP_FEATURES + NUM_IMPORT_RATE_FEATURES]
    export_rate_section = X_train[:, NUM_LOAD_FEATURES + NUM_PV_FEATURES + NUM_TEMP_FEATURES + NUM_IMPORT_RATE_FEATURES : NUM_LOAD_FEATURES + NUM_PV_FEATURES + NUM_TEMP_FEATURES + NUM_IMPORT_RATE_FEATURES + NUM_EXPORT_RATE_FEATURES]
    assert np.all(import_rate_section == 0), "Import rate features should be zero when no rate data provided"
    assert np.all(export_rate_section == 0), "Export rate features should be zero when no rate data provided"


def _test_dataset_with_temp():
    """Test dataset creation includes temperature features correctly"""
    predictor = LoadPredictor()
    now_utc = datetime(2024, 6, 15, 12, 0, 0, tzinfo=timezone.utc)

    # Create synthetic load and temperature data
    np.random.seed(42)
    load_data = _create_synthetic_load_data(n_days=7, now_utc=now_utc)
    temp_data = _create_synthetic_temp_data(n_days=7, now_utc=now_utc, forecast_hours=0)  # Historical only

    # Create dataset with temperature data
    X_train, y_train, train_weights, X_val, y_val = predictor._create_dataset(load_data, now_utc, temp_minutes=temp_data, time_decay_days=7)
    X_train = np.asarray(X_train)  # inspecting feature blocks by column needs the assembled rows

    # Should have valid samples
    assert X_train is not None, "Training X should not be None"
    assert X_train.shape[0] > 0, "Training should have samples"

    # Feature dimension should include temperature features
    from load_predictor import NUM_LOAD_FEATURES, NUM_PV_FEATURES, NUM_TEMP_FEATURES, NUM_IMPORT_RATE_FEATURES, NUM_EXPORT_RATE_FEATURES, NUM_TIME_FEATURES

    expected_features = NUM_LOAD_FEATURES + NUM_PV_FEATURES + NUM_TEMP_FEATURES + NUM_IMPORT_RATE_FEATURES + NUM_EXPORT_RATE_FEATURES + NUM_TIME_FEATURES
    assert X_train.shape[1] == expected_features, f"Expected {expected_features} features with temp, got {X_train.shape[1]}"
    assert X_train.shape[1] == TOTAL_FEATURES, f"TOTAL_FEATURES should be {expected_features}, is {TOTAL_FEATURES}"

    # Verify temperature features are not all zeros
    # Temperature features are after load and PV: indices NUM_LOAD_FEATURES+NUM_PV_FEATURES to NUM_LOAD_FEATURES+NUM_PV_FEATURES+NUM_TEMP_FEATURES
    temp_feature_section = X_train[:, NUM_LOAD_FEATURES + NUM_PV_FEATURES : NUM_LOAD_FEATURES + NUM_PV_FEATURES + NUM_TEMP_FEATURES]
    # At least some temperature values should be non-zero
    assert np.any(temp_feature_section != 0), "Temperature features should contain non-zero values"
    # Check temperature values are in reasonable range (after normalization they won't be in Celsius range)
    assert np.min(temp_feature_section) > -50, "Temperature features should be reasonable"
    assert np.max(temp_feature_section) < 50, "Temperature features should be reasonable"

    # PV features should be all zeros since we didn't provide pv_minutes
    pv_feature_section = X_train[:, NUM_LOAD_FEATURES : NUM_LOAD_FEATURES + NUM_PV_FEATURES]
    assert np.all(pv_feature_section == 0), "PV features should be zero when no PV data provided"

    # Import/export rate features should be all zeros since we didn't provide rate data
    import_rate_section = X_train[:, NUM_LOAD_FEATURES + NUM_PV_FEATURES + NUM_TEMP_FEATURES : NUM_LOAD_FEATURES + NUM_PV_FEATURES + NUM_TEMP_FEATURES + NUM_IMPORT_RATE_FEATURES]
    export_rate_section = X_train[:, NUM_LOAD_FEATURES + NUM_PV_FEATURES + NUM_TEMP_FEATURES + NUM_IMPORT_RATE_FEATURES : NUM_LOAD_FEATURES + NUM_PV_FEATURES + NUM_TEMP_FEATURES + NUM_IMPORT_RATE_FEATURES + NUM_EXPORT_RATE_FEATURES]
    assert np.all(import_rate_section == 0), "Import rate features should be zero when no rate data provided"
    assert np.all(export_rate_section == 0), "Export rate features should be zero when no rate data provided"


def _test_normalization():
    """Test Z-score normalization correctness"""
    predictor = LoadPredictor()

    # Create test data
    np.random.seed(42)
    X = np.random.randn(100, TOTAL_FEATURES).astype(np.float32) * 10 + 5  # Mean ~5, std ~10

    # Normalize with fit
    X_norm = predictor._normalize_features(X, fit=True)

    # Check mean ~0 and std ~1 along each feature
    assert np.allclose(np.mean(X_norm, axis=0), 0, atol=0.1), "Normalized mean should be ~0"
    assert np.allclose(np.std(X_norm, axis=0), 1, atol=0.1), "Normalized std should be ~1"

    # Test target normalization
    y = np.random.randn(100, OUTPUT_STEPS).astype(np.float32) * 2 + 3
    y_norm = predictor._normalize_targets(y, fit=True)

    # Check denormalization
    y_denorm = predictor._denormalize_predictions(y_norm)
    assert np.allclose(y, y_denorm, atol=1e-5), "Denormalization should recover original"


def _test_normalization_bounded():
    """Normalised features are held within +/- FEATURE_Z_LIMIT on every normalisation path: prediction and validation
    (_normalize_features, copied or in place) and training batches (WindowedFeatures rows and its full matrix) (#6147)"""
    import load_predictor
    from load_predictor import WindowedFeatures, FEATURE_Z_LIMIT, LOOKBACK_STEPS, NUM_TIME_FEATURES

    assert FEATURE_Z_LIMIT == 5.0, f"Expected FEATURE_Z_LIMIT 5.0, got {FEATURE_Z_LIMIT}"
    predictor = LoadPredictor()
    predictor.feature_mean = np.zeros(TOTAL_FEATURES, dtype=np.float32)
    predictor.feature_std = np.ones(TOTAL_FEATURES, dtype=np.float32)
    import_start = 3 * LOOKBACK_STEPS

    # A +/-100p rate against a 1p spread, and an ordinary load value that must pass untouched
    X = np.zeros((2, TOTAL_FEATURES), dtype=np.float32)
    X[0, import_start] = 100.0
    X[1, import_start] = -100.0
    X[0, 0] = 2.5
    out = predictor._normalize_features(X)
    assert out[0, import_start] == FEATURE_Z_LIMIT and out[1, import_start] == -FEATURE_Z_LIMIT, f"The spike should be held at +/-{FEATURE_Z_LIMIT}, got {out[:, import_start]}"
    assert out[0, 0] == 2.5, f"A value inside the limit should pass untouched, got {out[0, 0]}"
    assert X[0, import_start] == 100.0, "Normalising a copy should leave the input alone"
    assert np.array_equal(predictor._normalize_features(X.copy(), in_place=True), out), "In-place normalisation should be bounded the same way"

    # Training batches come from WindowedFeatures, which normalises as it assembles rows
    steps = LOOKBACK_STEPS + 10
    channels = [np.zeros(steps, dtype=np.float32) for _ in range(5)]
    channels[3][5] = 100.0  # import channel: inside every window of the five targets below
    windows = WindowedFeatures(channels, np.zeros((steps, NUM_TIME_FEATURES), dtype=np.float32), np.arange(5, dtype=np.int64))
    windows.mean = predictor.feature_mean
    windows.std = predictor.feature_std
    assert np.max(np.abs(windows[np.arange(5)])) == FEATURE_Z_LIMIT, "Training batch rows should be bounded"
    assert np.max(np.abs(np.asarray(windows))) == FEATURE_Z_LIMIT, "The materialised training matrix should be bounded"

    # With the limit off the spike goes through, so it is the limit that holds it
    saved_limit = load_predictor.FEATURE_Z_LIMIT
    try:
        load_predictor.FEATURE_Z_LIMIT = 0
        assert predictor._normalize_features(X)[0, import_start] == 100.0, "With the limit off the spike should pass through"
        assert np.max(windows[np.arange(5)]) == 100.0, "With the limit off training rows should pass the spike through"
    finally:
        load_predictor.FEATURE_Z_LIMIT = saved_limit


def _test_rate_spike_bounded_inputs():
    """A rate spike far outside training (a saving session in the history, an Axle event in the forecast) reaches the
    network no further than FEATURE_Z_LIMIT from normal, in training and in prediction (#6147, #6259)"""
    from load_predictor import FEATURE_Z_LIMIT

    now_utc = datetime(2026, 11, 18, 12, 0, tzinfo=timezone.utc)
    midnight_utc = now_utc.replace(hour=0, minute=0, second=0, microsecond=0)
    np.random.seed(42)
    load_data = _create_synthetic_load_data(n_days=3, now_utc=now_utc)
    history_minutes = range(0, 3 * 24 * 60 + STEP_MINUTES, STEP_MINUTES)
    # A flat 6.6p / 12p tariff, with a one-hour 106.6p saving session ten hours ago
    import_rates = {minute: 106.6 if 600 <= minute < 660 else 6.6 for minute in history_minutes}
    export_rates = {minute: 12.0 for minute in history_minutes}

    predictor = LoadPredictor(learning_rate=0.005)
    seen = []
    real_forward = predictor._forward

    def recording_forward(X, training=False):
        """Note the largest normalised input reaching the network, then run the real forward pass."""
        seen.append(float(np.max(np.abs(X))))
        return real_forward(X, training=training)

    predictor._forward = recording_forward
    predictor.train(load_data, now_utc, import_rates=import_rates, export_rates=export_rates, is_initial=True, epochs=2, time_decay_days=7)
    assert seen, "Training should run the network"
    assert max(seen) <= FEATURE_Z_LIMIT + 1e-5, f"Training inputs should be bounded, got {max(seen)}"
    assert max(seen) >= FEATURE_Z_LIMIT - 1e-5, f"The saving session should have reached the limit in training, got {max(seen)}"

    # A +100p event eight hours ahead on both rates, as an Axle VPP event is published
    seen.clear()
    future_import = dict(import_rates)
    future_export = dict(export_rates)
    for minute in range(STEP_MINUTES, 48 * 60 + STEP_MINUTES, STEP_MINUTES):
        event = 100.0 if 8 * 60 < minute <= 9 * 60 else 0.0
        future_import[-minute] = 6.6 + event
        future_export[-minute] = 12.0 + event
    predictions = predictor.predict(load_data, now_utc, midnight_utc, import_rates=future_import, export_rates=future_export)
    assert predictions, "Prediction should succeed"
    assert max(seen) <= FEATURE_Z_LIMIT + 1e-5, f"Prediction inputs should be bounded, got {max(seen)}"
    assert max(seen) >= FEATURE_Z_LIMIT - 1e-5, f"The forecast event should have reached the limit, got {max(seen)}"


def _test_ema_normalization():
    """Test EMA normalization drift tracking during fine-tuning.

    Verifies:
    - EMA blends feature stats proportional to alpha
    - alpha=0.0 freezes normalization
    - alpha=1.0 fully replaces normalization
    - EMA-updated params persist through save/load
    - train() with is_initial=False applies EMA when alpha>0
    """
    np.random.seed(42)
    now_utc = datetime.now(timezone.utc)
    midnight_utc = now_utc.replace(hour=0, minute=0, second=0, microsecond=0)

    # --- Part 1: Direct EMA blending math ---
    # Use constant arrays so we know the exact new_mean that _normalize_features will compute
    X_initial = np.ones((200, TOTAL_FEATURES), dtype=np.float32)  # mean=1.0 per feature
    X_shifted = np.ones((200, TOTAL_FEATURES), dtype=np.float32) * 10.0  # mean=10.0 per feature

    predictor = LoadPredictor()
    predictor._normalize_features(X_initial, fit=True)
    initial_mean = predictor.feature_mean.copy()

    alpha = 0.1
    predictor._normalize_features(X_shifted, fit=False, ema_alpha=alpha)

    # EMA formula: new = alpha * new_data_mean + (1-alpha) * old_mean
    expected_load_mean = alpha * 10.0 + (1 - alpha) * initial_mean[0]  # load group, idx 0
    assert np.allclose(predictor.feature_mean[0], expected_load_mean, atol=1e-4), "EMA mean should blend: alpha*new_data_mean + (1-alpha)*old_mean, " "got {:.4f} expected {:.4f}".format(predictor.feature_mean[0], expected_load_mean)
    assert predictor.feature_mean[0] > initial_mean[0], "Feature mean should move toward higher-value distribution"

    # --- Part 2: alpha=0.0 freezes normalization ---
    predictor2 = LoadPredictor()
    predictor2._normalize_features(X_initial, fit=True)
    frozen_mean = predictor2.feature_mean.copy()
    frozen_std = predictor2.feature_std.copy()

    predictor2._normalize_features(X_shifted, fit=False, ema_alpha=0.0)

    assert np.allclose(predictor2.feature_mean, frozen_mean), "alpha=0.0 should freeze feature_mean (no EMA update)"
    assert np.allclose(predictor2.feature_std, frozen_std), "alpha=0.0 should freeze feature_std (no EMA update)"

    # --- Part 3: alpha=1.0 fully replaces normalization ---
    predictor3 = LoadPredictor()
    predictor3._normalize_features(X_initial, fit=True)

    predictor3._normalize_features(X_shifted, fit=False, ema_alpha=1.0)

    assert np.allclose(predictor3.feature_mean, 10.0), "alpha=1.0 should fully replace feature_mean with new data mean"

    # --- Part 4: EMA-updated params persist through save/load ---
    predictor4 = LoadPredictor()
    predictor4._normalize_features(X_initial, fit=True)
    predictor4._normalize_targets(np.ones((200, 1), dtype=np.float32) * 0.5, fit=True)
    predictor4._initialize_weights()
    predictor4.training_timestamp = datetime.now(timezone.utc)
    predictor4.validation_mae = 0.1

    predictor4._normalize_features(X_shifted, fit=False, ema_alpha=alpha)
    updated_mean = predictor4.feature_mean.copy()

    with tempfile.NamedTemporaryFile(suffix=".npz", delete=False) as f:
        temp_path = f.name
    try:
        predictor4.save(temp_path)
        predictor4b = LoadPredictor()
        assert predictor4b.load(temp_path), "Save/load should succeed for EMA-updated model"
        assert np.allclose(predictor4b.feature_mean, updated_mean), "EMA-updated normalization params should survive save/load"
    finally:
        if os.path.exists(temp_path):
            os.unlink(temp_path)

    # --- Part 5: Integration - train() applies EMA, predictions remain valid ---
    predictor5 = LoadPredictor(learning_rate=0.01)
    load_data = _create_synthetic_load_data(n_days=7, now_utc=now_utc)
    predictor5.train(load_data, now_utc, is_initial=True, epochs=5, time_decay_days=7)
    mean_after_initial = predictor5.feature_mean.copy()

    # Fine-tune with alpha=0.0 on same data - feature_mean must not change
    predictor5.train(load_data, now_utc, is_initial=False, epochs=3, time_decay_days=7, norm_ema_alpha=0.0)
    assert np.allclose(predictor5.feature_mean, mean_after_initial), "norm_ema_alpha=0.0 should not modify feature_mean during fine-tuning"

    # Fine-tune with alpha=0.1 on 5x-scaled data - feature_mean must shift toward higher values
    load_data_shifted = {k: v * 5.0 for k, v in load_data.items()}
    predictor5.train(load_data_shifted, now_utc, is_initial=False, epochs=3, time_decay_days=7, norm_ema_alpha=0.1)
    assert not np.allclose(predictor5.feature_mean, mean_after_initial), "norm_ema_alpha=0.1 with shifted data should update feature_mean"
    # Mean should have increased (load features shifted to higher values)
    assert predictor5.feature_mean[0] > mean_after_initial[0], "Feature mean should increase after fine-tuning on higher-load data"

    # Predictions must still function correctly after EMA normalization update
    predictions = predictor5.predict(load_data, now_utc, midnight_utc)
    assert isinstance(predictions, dict), "Predictions should return a dict after EMA normalization update"
    assert len(predictions) > 0, "Should produce non-empty predictions after EMA normalization update"
    for minute, val in predictions.items():
        assert val >= 0, "Prediction at minute {} should be non-negative".format(minute)


def _test_adam_optimizer():
    """Test Adam optimiser update step"""
    predictor = LoadPredictor(learning_rate=0.01)
    predictor._initialize_weights()

    # Store original weights
    orig_weight = predictor.weights[0].copy()

    # Create dummy gradients
    weight_grads = [np.ones_like(w) * 0.1 for w in predictor.weights]
    bias_grads = [np.ones_like(b) * 0.1 for b in predictor.biases]

    # Perform Adam update
    predictor._adam_update(weight_grads, bias_grads)

    # Weight should have changed
    assert not np.allclose(orig_weight, predictor.weights[0]), "Adam update should change weights"

    # adam_t should have incremented
    assert predictor.adam_t == 1, "Adam timestep should be 1"


def _test_training_convergence():
    """Test that training converges on simple synthetic data"""
    predictor = LoadPredictor(learning_rate=0.01)
    now_utc = datetime.now(timezone.utc)

    # Create simple repeating daily pattern
    np.random.seed(42)
    load_data = _create_synthetic_load_data(n_days=7, now_utc=now_utc)

    # Train with few epochs
    val_mae = predictor.train(load_data, now_utc, pv_minutes=None, is_initial=True, epochs=10, time_decay_days=7)

    # Training should complete and return a validation MAE
    assert val_mae is not None, "Training should return validation MAE"
    assert predictor.model_initialized, "Model should be initialized after training"
    assert predictor.epochs_trained > 0, "Should have trained some epochs"


def _test_training_with_pv():
    """Test that training works correctly with PV input features"""
    predictor = LoadPredictor(learning_rate=0.01)
    now_utc = datetime.now(timezone.utc)

    # Create load and PV data
    np.random.seed(42)
    load_data = _create_synthetic_load_data(n_days=7, now_utc=now_utc)
    pv_data = _create_synthetic_pv_data(n_days=7, now_utc=now_utc, forecast_hours=0)  # Historical only for training

    # Train with PV data
    val_mae = predictor.train(load_data, now_utc, pv_minutes=pv_data, is_initial=True, epochs=10, time_decay_days=7)

    # Training should complete successfully
    assert val_mae is not None, "Training with PV should return validation MAE"
    assert predictor.model_initialized, "Model should be initialized after training with PV"
    assert predictor.epochs_trained > 0, "Should have trained some epochs with PV data"

    # Verify the model can accept correct input size (with PV features)
    test_input = np.random.randn(1, TOTAL_FEATURES).astype(np.float32)
    output, _, _, _ = predictor._forward(test_input)
    assert output.shape == (1, OUTPUT_STEPS), "Model should produce correct output shape with PV features"


def _test_training_with_temp():
    """Test that training works correctly with temperature input features"""
    predictor = LoadPredictor(learning_rate=0.01)
    now_utc = datetime.now(timezone.utc)

    # Create load and temperature data
    np.random.seed(42)
    load_data = _create_synthetic_load_data(n_days=7, now_utc=now_utc)
    temp_data = _create_synthetic_temp_data(n_days=7, now_utc=now_utc, forecast_hours=0)  # Historical only for training

    # Train with temperature data
    val_mae = predictor.train(load_data, now_utc, temp_minutes=temp_data, is_initial=True, epochs=10, time_decay_days=7)

    # Training should complete successfully
    assert val_mae is not None, "Training with temperature should return validation MAE"
    assert predictor.model_initialized, "Model should be initialized after training with temperature"
    assert predictor.epochs_trained > 0, "Should have trained some epochs with temperature data"

    # Verify the model can accept correct input size (with temperature features)
    test_input = np.random.randn(1, TOTAL_FEATURES).astype(np.float32)
    output, _, _, _ = predictor._forward(test_input)
    assert output.shape == (1, OUTPUT_STEPS), "Model should produce correct output shape with temperature features"


def _test_model_persistence():
    """Test model save/load with version check"""
    predictor = LoadPredictor(learning_rate=0.005)
    now_utc = datetime.now(timezone.utc)

    # Train briefly
    np.random.seed(42)
    load_data = _create_synthetic_load_data(n_days=5, now_utc=now_utc)
    predictor.train(load_data, now_utc, pv_minutes=None, is_initial=True, epochs=5, time_decay_days=7)

    # Save to temp file
    with tempfile.NamedTemporaryFile(suffix=".npz", delete=False) as f:
        temp_path = f.name

    try:
        predictor.save(temp_path)

        # Load into new predictor
        predictor2 = LoadPredictor(learning_rate=0.005)
        success = predictor2.load(temp_path)

        assert success, "Model load should succeed"
        assert predictor2.model_initialized, "Loaded model should be marked as initialized"

        # Compare weights
        for w1, w2 in zip(predictor.weights, predictor2.weights):
            assert np.allclose(w1, w2), "Weights should match after load"

        # Test prediction produces same result
        np.random.seed(123)
        test_input = np.random.randn(1, TOTAL_FEATURES).astype(np.float32)
        out1, _, _, _ = predictor._forward(test_input)
        out2, _, _, _ = predictor2._forward(test_input)
        assert np.allclose(out1, out2), "Predictions should match after load"

    finally:
        if os.path.exists(temp_path):
            os.unlink(temp_path)


def _test_model_version_discards_unbounded():
    """A model saved before the normalised inputs were bounded (version 10) is discarded on load, so it is retrained
    from the saved history: bounding the inputs does not revive the ReLU units unbounded rate spikes killed (#6147)"""
    import json
    from load_predictor import MODEL_VERSION

    assert MODEL_VERSION == 11, f"Expected MODEL_VERSION 11, got {MODEL_VERSION}"
    predictor = LoadPredictor()
    predictor._initialize_weights()
    predictor.feature_mean = np.zeros(TOTAL_FEATURES, dtype=np.float32)
    predictor.feature_std = np.ones(TOTAL_FEATURES, dtype=np.float32)

    with tempfile.NamedTemporaryFile(suffix=".npz", delete=False) as f:
        temp_path = f.name
    try:
        assert predictor.save(temp_path), "Model save should succeed"
        assert LoadPredictor().load(temp_path), "A model saved at the current version should load"

        # Rewrite it as a version 10 model, as saved by the previous release
        with np.load(temp_path, allow_pickle=True) as data:
            arrays = {key: data[key] for key in data.files}
        metadata = json.loads(str(arrays["metadata_json"]))
        metadata["model_version"] = 10
        arrays["metadata_json"] = json.dumps(metadata)
        np.savez(temp_path, **arrays)

        logged = []
        old = LoadPredictor(log_func=logged.append)
        assert not old.load(temp_path), "A version 10 model should be discarded"
        assert not old.model_initialized, "A discarded model should leave the predictor untrained"
        assert any("version mismatch" in line for line in logged), f"The discard should be logged, got {logged}"
    finally:
        if os.path.exists(temp_path):
            os.unlink(temp_path)


def _test_model_limit_mismatch_discards():
    """The input limit a model was trained under is saved with it, and a model saved under a different limit (or none)
    is discarded on load, so tuning FEATURE_Z_LIMIT can't leave old weights predicting under a transform they never saw"""
    import json
    import load_predictor

    predictor = LoadPredictor()
    predictor._initialize_weights()
    predictor.feature_mean = np.zeros(TOTAL_FEATURES, dtype=np.float32)
    predictor.feature_std = np.ones(TOTAL_FEATURES, dtype=np.float32)

    def rewrite(path, change):
        """Rewrite a saved model's metadata with change applied."""
        with np.load(path, allow_pickle=True) as data:
            arrays = {key: data[key] for key in data.files}
        metadata = json.loads(str(arrays["metadata_json"]))
        change(metadata)
        arrays["metadata_json"] = json.dumps(metadata)
        np.savez(path, **arrays)

    def refused(path):
        """True when a fresh predictor refuses the model at path and logs the limit mismatch."""
        logged = []
        fresh = LoadPredictor(log_func=logged.append)
        return not fresh.load(path) and not fresh.model_initialized and any("input limit mismatch" in line for line in logged)

    with tempfile.NamedTemporaryFile(suffix=".npz", delete=False) as f:
        temp_path = f.name
    saved_limit = load_predictor.FEATURE_Z_LIMIT
    try:
        assert predictor.save(temp_path), "Model save should succeed"
        with np.load(temp_path, allow_pickle=True) as data:
            assert json.loads(str(data["metadata_json"])).get("feature_z_limit") == saved_limit, "The limit should be saved with the model"
        assert LoadPredictor().load(temp_path), "A model saved under the current limit should load"

        # The constant is tuned after the model was saved
        load_predictor.FEATURE_Z_LIMIT = 4.0
        assert refused(temp_path), "A model saved under 5.0 should be discarded once the limit is 4.0"
        load_predictor.FEATURE_Z_LIMIT = saved_limit

        # The saved metadata names another limit, or none at all
        rewrite(temp_path, lambda metadata: metadata.update(feature_z_limit=4.0))
        assert refused(temp_path), "A model saved under limit 4.0 should be discarded"
        rewrite(temp_path, lambda metadata: metadata.pop("feature_z_limit"))
        assert refused(temp_path), "A model saved without a limit should be discarded"
    finally:
        load_predictor.FEATURE_Z_LIMIT = saved_limit
        if os.path.exists(temp_path):
            os.unlink(temp_path)


def _test_cold_start():
    """Test cold start with insufficient data returns None"""
    predictor = LoadPredictor()
    now_utc = datetime.now(timezone.utc)

    # Only 1 day of data (insufficient for 48h horizon + lookback)
    np.random.seed(42)
    load_data = _create_synthetic_load_data(n_days=1, now_utc=now_utc)

    # Training should fail or return None
    predictor.train(load_data, now_utc, pv_minutes=None, is_initial=True, epochs=5, time_decay_days=7)

    # With only 1 day of data, we can't create a valid dataset for 48h prediction
    # The result depends on actual data coverage
    # Just verify it doesn't crash
    assert True, "Cold start should not crash"


def _test_fine_tune():
    """Test fine-tuning on recent data only"""
    predictor = LoadPredictor(learning_rate=0.01)
    now_utc = datetime.now(timezone.utc)

    # Initial training on 7 days
    np.random.seed(42)
    load_data = _create_synthetic_load_data(n_days=7, now_utc=now_utc)
    predictor.train(load_data, now_utc, pv_minutes=None, is_initial=True, epochs=5, time_decay_days=7)

    # Fine-tune with same data but as fine-tune mode
    # Note: Fine-tune uses is_finetune=True which only looks at last 24h
    # For the test to work, we need enough data for the full training
    predictor.train(load_data, now_utc, pv_minutes=None, is_initial=False, epochs=3, time_decay_days=7)

    # Even if fine-tune has insufficient data, initial training should have worked
    # The test validates that fine-tune doesn't crash and model is still valid
    assert predictor.model_initialized, "Model should still be initialized after fine-tune attempt"


def _test_curriculum_training():
    """Test train_curriculum() with multiple passes and fallback behaviour"""
    from load_predictor import LoadPredictor

    now_utc = datetime.now(timezone.utc)

    # ── Happy-path: 28 days of data -> 3 intermediate passes + 1 final ────────
    np.random.seed(42)
    load_data_28 = _create_synthetic_load_data(n_days=28, now_utc=now_utc)

    predictor = LoadPredictor(learning_rate=0.01)
    val_mae = predictor.train_curriculum(
        load_data_28,
        now_utc,
        epochs=3,
        patience=3,
        curriculum_window_days=7,
        curriculum_step_days=7,
    )

    assert val_mae is not None, "train_curriculum should return a float MAE with 28 days of data, got None"
    assert isinstance(val_mae, float), f"val_mae should be float, got {type(val_mae)}"
    assert val_mae >= 0, f"val_mae should be non-negative, got {val_mae}"
    assert predictor.model_initialized, "Model should be initialised after curriculum training"

    # Verify the trained model can produce a prediction
    midnight_utc = now_utc.replace(hour=0, minute=0, second=0, microsecond=0)
    predictions = predictor.predict(load_data_28, now_utc, midnight_utc)
    assert isinstance(predictions, dict), "predict() should return a dict after curriculum training"
    assert len(predictions) > 0, "predict() should return a non-empty dict"
    for minute, val in predictions.items():
        assert val >= 0, f"Prediction at minute {minute} should be non-negative"

    # ── _slice_data_dict correctness ──────────────────────────────────────────
    # Verify slice + re-index produces expected key range
    max_minute = max(k for k in load_data_28 if k > 0)
    day_minutes = 24 * 60  # 1 440
    sliced = LoadPredictor._slice_data_dict(load_data_28, max_minute - 7 * day_minutes, max_minute)
    assert 0 in sliced or min(sliced.keys()) == 0, "Slice start should map to key 0"
    assert max(sliced.keys()) <= 7 * day_minutes, f"Slice end should be at most {7 * day_minutes}, got {max(sliced.keys())}"
    # All values should be non-negative (same as input)
    for v in sliced.values():
        assert v >= 0, f"Sliced value should be non-negative, got {v}"

    # ── max_intermediate_passes cap ──────────────────────────────────────────
    # 28 days / 7 day step = 3 intermediate windows; cap to 2 means only the
    # last 2 (14- and 21-day slices) run before the final full-data pass.
    np.random.seed(0)
    predictor3 = LoadPredictor(learning_rate=0.01)
    val_mae3 = predictor3.train_curriculum(
        load_data_28,
        now_utc,
        epochs=2,
        patience=2,
        curriculum_window_days=7,
        curriculum_step_days=7,
        max_intermediate_passes=2,
    )
    assert val_mae3 is None or isinstance(val_mae3, float), f"Capped curriculum should return float or None, got {type(val_mae3)}"
    assert predictor3.model_initialized, "Model should be initialised after capped curriculum training"

    # ── Fallback: insufficient data (5 days < 2 weeks initial window) ─────────
    np.random.seed(42)
    load_data_5 = _create_synthetic_load_data(n_days=5, now_utc=now_utc)
    predictor2 = LoadPredictor(learning_rate=0.01)
    val_mae2 = predictor2.train_curriculum(
        load_data_5,
        now_utc,
        epochs=3,
        patience=3,
        curriculum_window_days=14,  # Requires 14 days; only 5 days available -> fallback
        curriculum_step_days=7,
    )
    # Fallback should complete without crashing and return a MAE or None (if still
    # insufficient for even a single pass with 5 days of data)
    assert val_mae2 is None or isinstance(val_mae2, float), f"Fallback should return float or None, got {type(val_mae2)}"
    assert predictor2.model_initialized, "Model should be initialised after curriculum fallback"


def _test_prediction():
    """Test end-to-end prediction"""
    predictor = LoadPredictor(learning_rate=0.01)
    now_utc = datetime.now(timezone.utc)
    midnight_utc = now_utc.replace(hour=0, minute=0, second=0, microsecond=0)

    # Train on synthetic data
    np.random.seed(42)
    load_data = _create_synthetic_load_data(n_days=7, now_utc=now_utc)
    predictor.train(load_data, now_utc, pv_minutes=None, is_initial=True, epochs=10, time_decay_days=7)

    # Make prediction
    predictions = predictor.predict(load_data, now_utc, midnight_utc, pv_minutes=None)

    # Should return dict with minute keys
    if predictions:  # May return empty dict if validation fails
        assert isinstance(predictions, dict), "Predictions should be a dict"
        # Check some predictions exist
        assert len(predictions) > 0, "Should have some predictions"
        # All values should be non-negative
        for minute, val in predictions.items():
            assert val >= 0, f"Prediction at minute {minute} should be non-negative"


def _test_prediction_with_pv():
    """Test end-to-end prediction with PV forecast data"""
    predictor = LoadPredictor(learning_rate=0.01)
    now_utc = datetime.now(timezone.utc)
    midnight_utc = now_utc.replace(hour=0, minute=0, second=0, microsecond=0)

    # Create load and PV data (with 48h forecast)
    np.random.seed(42)
    load_data = _create_synthetic_load_data(n_days=7, now_utc=now_utc)
    pv_data = _create_synthetic_pv_data(n_days=7, now_utc=now_utc, forecast_hours=48)  # Include forecast

    # Train with PV data
    predictor.train(load_data, now_utc, pv_minutes=pv_data, is_initial=True, epochs=10, time_decay_days=7)

    # Make prediction with PV forecast
    predictions = predictor.predict(load_data, now_utc, midnight_utc, pv_minutes=pv_data)

    # Should return predictions
    if predictions:
        assert isinstance(predictions, dict), "Predictions should be a dict"
        assert len(predictions) > 0, "Should have predictions with PV data"

        # Verify all values are non-negative
        for minute, val in predictions.items():
            assert val >= 0, f"Prediction at minute {minute} should be non-negative"

        # Verify predictions span 48 hours (576 steps at 5-min intervals)
        max_minute = max(predictions.keys())
        assert max_minute >= 2800, f"Predictions should span ~48h (2880 min), got {max_minute} min"


def _test_prediction_with_temp():
    """Test end-to-end prediction with temperature forecast data"""
    predictor = LoadPredictor(learning_rate=0.01)
    now_utc = datetime.now(timezone.utc)
    midnight_utc = now_utc.replace(hour=0, minute=0, second=0, microsecond=0)

    # Create load and temperature data (with 48h forecast)
    np.random.seed(42)
    load_data = _create_synthetic_load_data(n_days=7, now_utc=now_utc)
    temp_data = _create_synthetic_temp_data(n_days=7, now_utc=now_utc, forecast_hours=48)  # Include forecast

    # Train with temperature data
    predictor.train(load_data, now_utc, temp_minutes=temp_data, is_initial=True, epochs=10, time_decay_days=7)

    # Make prediction with temperature forecast
    predictions = predictor.predict(load_data, now_utc, midnight_utc, temp_minutes=temp_data)

    # Should return predictions
    if predictions:
        assert isinstance(predictions, dict), "Predictions should be a dict"
        assert len(predictions) > 0, "Should have predictions with temperature data"

        # Verify all values are non-negative
        for minute, val in predictions.items():
            assert val >= 0, f"Prediction at minute {minute} should be non-negative"

        # Verify predictions span 48 hours (576 steps at 5-min intervals)
        max_minute = max(predictions.keys())
        assert max_minute >= 2800, f"Predictions should span ~48h (2880 min), got {max_minute} min"


def _test_component_retrain_interval():
    """Exercise YAML-to-component wiring and age-based scheduling without expensive training."""
    import asyncio
    from unittest.mock import AsyncMock, Mock
    from components import Components
    from mock_base import MockBase

    async def run_test():
        """Check defaults, configured bounds, clamping and the independent prediction timer."""
        key = "load_ml_retrain_interval_hours"
        for args, expected_hours in (({}, 2), ({key: 24}, 24), ({key: 1}, 1), ({key: 48}, 48), ({key: 0}, 1), ({key: -1}, 1), ({key: 49}, 48)):
            base = MockBase(config_root=None, load_ml_enable=True, load_ml_database_days=0, load_today=["sensor.load_today"], **args)
            base.log = Mock()
            base.prediction_started = False
            registry = Components(base)
            registry.initialize(only="load_ml", phase=2)
            component = registry.get_component("load_ml")
            assert component is not None, registry.component_errors
            assert component.ml_retrain_interval_seconds == expected_hours * 3600
            component.data_ready = True
            component.load_data_age_days = 7
            component.database_history_loaded = True
            component._do_fetch = AsyncMock()
            component._do_training = AsyncMock()
            component._get_predictions = Mock(return_value={})
            component._update_model_status = Mock()
            component._publish_entity = Mock()

            # Use a non-prediction tick to prove retraining follows model age, not uptime.
            for age_seconds, seconds, first, expected_train, expected_predict in (
                (expected_hours * 3600 - 1, 30, False, False, False),
                (expected_hours * 3600, 30, False, True, True),
                (expected_hours * 3600 + 1, 30, False, True, True),
                (1800, 1800, False, False, True),
                (None, 0, True, False, False),
                (None, 30, False, True, True),
            ):
                component.initial_training_done = age_seconds is not None
                component.last_train_time = base.now_utc - timedelta(seconds=age_seconds) if age_seconds is not None else None
                component._do_fetch.reset_mock()
                component._do_training.reset_mock()
                component._get_predictions.reset_mock()
                base.log.reset_mock()
                assert await component.run(seconds=seconds, first=first)
                if component.training_task is not None:
                    # run() launches training as a background task rather than awaiting it: let it
                    # run, then clear it so the next case starts with no run in flight
                    await component.training_task
                    component.training_task = None
                assert component._do_training.await_count == int(expected_train), (args, age_seconds, first)
                assert component._get_predictions.call_count == int(expected_predict), (args, age_seconds, first)
                assert component._do_fetch.await_count == int(first or expected_predict), (args, age_seconds, first)
                if expected_train:
                    component._do_training.assert_awaited_once_with(age_seconds is None)
                    if age_seconds is not None:
                        assert any("({}h interval)".format(expected_hours) in call.args[0] for call in base.log.call_args_list)

    asyncio.run(run_test())


def _test_component_run_data_merge():
    """Test LoadMLComponent.run() - mocks _fetch_load_data and verifies:
    1. Run 1 (first=True): data is fetched and stored, but training is deferred (no save) and
       the run still records a success so the component is not reported as failed.
    2. Run 2 (first=False, last_train_time=None): initial training fires because the model
       has never been trained; old keys are shifted before new data is merged.
    3. Run 3 (first=False, model just trained): only a fetch+predict cycle runs (no retrain),
       save_database_history is called again.
    """
    import asyncio
    from datetime import datetime, timezone, timedelta
    from load_ml_component import LoadMLComponent, PREDICTION_INTERVAL_SECONDS
    from unittest.mock import AsyncMock

    def run_async(coro):
        try:
            loop = asyncio.get_event_loop()
        except RuntimeError:
            loop = asyncio.new_event_loop()
            asyncio.set_event_loop(loop)
        return loop.run_until_complete(coro)

    class MockBase:
        def __init__(self):
            self.prefix = "predbat"
            self.config_root = None
            self.now_utc = datetime(2026, 1, 1, 12, 0, 0, tzinfo=timezone.utc)
            self.midnight_utc = datetime(2026, 1, 1, 0, 0, 0, tzinfo=timezone.utc)
            self.minutes_now = 720
            self.local_tz = timezone.utc
            self.args = {}
            self.log_messages = []
            self.prediction_started = False

        def log(self, msg):
            self.log_messages.append(msg)

        def get_arg(self, key, default=None, indirect=True, combine=False, attribute=None, index=None, domain=None, can_override=True, required_unit=None):
            return {
                "load_today": ["sensor.load_today"],
                "load_power": None,
                "car_charging_energy": None,
                "load_scaling": 1.0,
                "car_charging_energy_scale": 1.0,
            }.get(key, default)

        def dashboard_item(self, entity_id, state, attributes, app=None):
            pass

        def get_state_wrapper(self, entity_id, default=None, attribute=None, refresh=False, required_unit=None, raw=False):
            return default

    # Initial fetch: history covering minutes 0..995 at 0.1 kWh, plus a distant point at 2000
    ELAPSED_MINUTES = 30  # Simulate 30 minutes passing between run 1 and run 2
    SHIFT = ELAPSED_MINUTES

    fetch_data_1 = {m: 0.1 for m in range(0, 1000, 5)}
    fetch_data_1[2000] = 0.05

    # Second fetch (run 2): recent steps only
    fetch_data_2 = {m: round(0.9 - m * 0.1, 1) for m in range(0, 25, 5)}  # {0:0.9, 5:0.8, ...}

    # Third fetch (run 3): same shape as fetch_data_2
    fetch_data_3 = {m: 0.2 for m in range(0, 25, 5)}

    save_call_count = [0]
    training_call_count = [0]

    async def run_test():
        mock_base = MockBase()
        component = LoadMLComponent(mock_base, load_ml_enable=True)

        async def mock_load_database_history():
            component.database_history_loaded = True

        async def mock_do_training(is_initial):
            training_call_count[0] += 1
            component.initial_training_done = True
            component.model_valid = True
            component.model_status = "active"
            component.last_train_time = component.now_utc

        def mock_update_model_status():
            component.model_valid = True
            component.model_status = "active"

        def mock_get_predictions(now_utc, midnight_utc, exog_features=None):
            return {}

        def mock_publish_entity():
            pass

        async def mock_save_database_history():
            save_call_count[0] += 1

        component.load_database_history = mock_load_database_history
        component._do_training = mock_do_training
        component._update_model_status = mock_update_model_status
        component._get_predictions = mock_get_predictions
        component._publish_entity = mock_publish_entity
        component.save_database_history = mock_save_database_history

        # ── Run 1 (first=True, seconds=0) ───────────────────────────────────────
        # Expect: data fetched and stored, but training deferred -> no save, no training.
        component._fetch_load_data = AsyncMock(return_value=(fetch_data_1, 28, 5.0, None, None, None, None))

        result = await component.run(seconds=0, first=True)

        assert result is True, "First run should return True"
        assert component.load_data is not None, "load_data should be populated after first run"
        assert component.load_data.get(0) == 0.1, "Expected 0.1 at key 0 after first run"
        assert component.load_data.get(2000) == 0.05, "Expected history point 0.05 at key 2000"
        assert component.data_ready is True, "data_ready should be True after first run"
        assert component.database_history_loaded is True, "database_history_loaded should be True"
        assert component.initial_training_done is False, "initial_training_done should still be False after first run"
        assert save_call_count[0] == 0, f"save_database_history should NOT be called on first run (deferred), called {save_call_count[0]} times"
        assert training_call_count[0] == 0, f"Training should NOT run on first run, ran {training_call_count[0]} times"
        # Deferring initial training is a healthy state, not a failure: without a success timestamp
        # components.is_alive() reads the component as dead and the next plan run reports
        # "component errors: ML Load Forecaster" until training starts a minute later.
        assert component.last_updated_time() is not None, "Deferred initial training must still record a success so the component reads as alive"

        print("    PASS: Run 1: data populated, training deferred, no save, success recorded")

        # ── Advance time by ELAPSED_MINUTES ─────────────────────────────────────
        mock_base.now_utc = mock_base.now_utc + timedelta(minutes=ELAPSED_MINUTES)

        # ── Run 2 (first=False, seconds=30) ─────────────────────────────────────
        # last_train_time is None -> retrain_age_seconds = configured interval -> should_train=True
        # Expect: shift old keys, merge fresh data, run initial training, save once.
        component._fetch_load_data = AsyncMock(return_value=(fetch_data_2, 7, 3.0, None, None, None, None))

        result = await component.run(seconds=30, first=False)

        assert result is True, "Second run should return True"
        assert component.training_task is not None, "Training should be launched as a background task on the second run"
        await component.training_task
        assert training_call_count[0] == 1, f"Initial training should run on second run, ran {training_call_count[0]} times"
        assert component.initial_training_done is True, "initial_training_done should be True after second run"
        assert save_call_count[0] == 1, f"save_database_history should be called once after second run, called {save_call_count[0]} times"

        # ── Verify time-shift: old keys shifted forward by ELAPSED_MINUTES ──
        assert component.load_data.get(SHIFT) == 0.1, f"Old key 0 -> key {SHIFT} after shift, got {component.load_data.get(SHIFT)}"
        assert component.load_data.get(500 + SHIFT) == 0.1, f"Old key 500 -> key {500 + SHIFT}, got {component.load_data.get(500 + SHIFT)}"
        assert component.load_data.get(2000 + SHIFT) == 0.05, f"Old key 2000 -> key {2000 + SHIFT}, got {component.load_data.get(2000 + SHIFT)}"
        assert component.load_data.get(2000) is None, f"Key 2000 should be gone after shift (moved to {2000 + SHIFT})"

        # ── Verify fresh data from fetch_data_2 is at the expected keys ──
        for minute, expected_value in fetch_data_2.items():
            actual = component.load_data.get(minute)
            assert actual == expected_value, f"At minute {minute}: expected {expected_value} (fetch_data_2) but got {actual}"

        print("    PASS: Run 2: initial training fired, keys shifted, fresh data merged, save called")

        # ── Advance time by another ELAPSED_MINUTES ──────────────────────────────
        mock_base.now_utc = mock_base.now_utc + timedelta(minutes=ELAPSED_MINUTES)

        # ── Run 3 (first=False, seconds=PREDICTION_INTERVAL_SECONDS) ─────────────
        # last_train_time = 30 min ago (set in mock_do_training to component.now_utc of Run 2).
        # retrain_age_seconds = 30*60 = 1800 < default interval (7200) -> should_train=False.
        # seconds % PREDICTION_INTERVAL_SECONDS == 0 -> should_fetch=True.
        # Expect: fetch+predict+save only, no training (the finished run's task is collected).
        component._fetch_load_data = AsyncMock(return_value=(fetch_data_3, 7, 3.0, None, None, None, None))

        result = await component.run(seconds=PREDICTION_INTERVAL_SECONDS, first=False)

        assert result is True, "Third run should return True"
        assert training_call_count[0] == 1, f"Training should NOT run again on third run (model too fresh), ran {training_call_count[0]} times total"
        assert save_call_count[0] == 2, f"save_database_history should be called again on third run, called {save_call_count[0]} times"
        assert component.training_task is None, "The finished training task should be collected by the next run"

        print("    PASS: Run 3: fetch-only cycle (model fresh), save called without retraining")

    run_async(run_test())


def _test_real_data_training():
    """
    Test training on real input_train_data.json data and generate comparison chart
    """
    import json
    import os

    # Try to load the input_train_data.json which has real PV and temperature
    input_train_paths = ["input_train_data.json"]

    load_data = None
    pv_data = None
    temp_data = None
    import_rates_data = None
    export_rates_data = None

    for json_path in input_train_paths:
        if os.path.exists(json_path):
            with open(json_path, "r") as f:
                train_data = json.load(f)

            # Check if new dict format (with timestamps) or old array format
            if isinstance(train_data, dict):
                # New format: dict with named keys
                load_data = {int(k): float(v) for k, v in train_data["load_minutes"].items()}
                pv_data = {int(k): float(v) for k, v in train_data["pv_data"].items()} if train_data.get("pv_data") else {}
                temp_data = {int(k): float(v) for k, v in train_data["temperature_data"].items()} if train_data.get("temperature_data") else {}
                import_rates_data = {int(k): float(v) for k, v in train_data["import_rates"].items()} if train_data.get("import_rates") else {}
                export_rates_data = {int(k): float(v) for k, v in train_data["export_rates"].items()} if train_data.get("export_rates") else {}
            else:
                # Old format: [load_minutes_new, age_days, load_minutes_now, pv_data, temperature_data, import_rates, export_rates]
                if len(train_data) >= 5:
                    # Convert string keys to integers
                    load_data = {int(k): float(v) for k, v in train_data[0].items()}
                    pv_data = {int(k): float(v) for k, v in train_data[3].items()} if train_data[3] else {}
                    temp_data = {int(k): float(v) for k, v in train_data[4].items()} if train_data[4] else {}
                    # Load import/export rates if available (elements 5 and 6)
                    if len(train_data) >= 7:
                        import_rates_data = {int(k): float(v) for k, v in train_data[5].items()} if train_data[5] else {}
                        export_rates_data = {int(k): float(v) for k, v in train_data[6].items()} if train_data[6] else {}

            print(f"  Loaded training data from {json_path}")
            print(f"    Load: {len(load_data)} datapoints")
            print(f"    PV: {len(pv_data)} datapoints")
            print(f"    Temperature: {len(temp_data)} datapoints")
            if import_rates_data is not None:
                print(f"    Import rates: {len(import_rates_data)} datapoints")
            if export_rates_data is not None:
                print(f"    Export rates: {len(export_rates_data)} datapoints")
            break

    if load_data is None:
        print("  WARNING: No training data found, skipping real data test")
        return

    # Initialize predictor with lower learning rate for better convergence
    predictor = LoadPredictor(learning_rate=0.001, max_load_kw=20.0, dropout_rate=0.1)
    now_utc = datetime.now(timezone.utc)
    midnight_utc = now_utc.replace(hour=0, minute=0, second=0, microsecond=0)

    # Calculate how many days of data we have
    max_minute = max(load_data.keys())
    n_days = max_minute / (24 * 60)
    print(f"  Data spans {n_days:.1f} days ({max_minute} minutes)")

    # Generate synthetic data only if real data wasn't loaded
    if pv_data is None or len(pv_data) == 0:
        print(f"  Generating synthetic PV data for {n_days:.1f} days...")
        pv_data = _create_synthetic_pv_data(n_days=int(n_days) + 1, now_utc=now_utc, forecast_hours=48)
        print(f"  Generated {len(pv_data)} PV datapoints")

    if temp_data is None or len(temp_data) == 0:
        print(f"  Generating synthetic temperature data for {n_days:.1f} days...")
        temp_data = _create_synthetic_temp_data(n_days=int(n_days) + 1, now_utc=now_utc, forecast_hours=48)
        print(f"  Generated {len(temp_data)} temperature datapoints")

    # Train on full dataset with more epochs for larger network
    data_source = "real" if (pv_data and len(pv_data) > 100 and temp_data and len(temp_data) > 100) else "synthetic"
    has_rates = import_rates_data and export_rates_data and len(import_rates_data) > 0 and len(export_rates_data) > 0
    rates_info = " + import/export rates" if has_rates else ""
    print(f"  Training on real load + {data_source} PV/temperature{rates_info} with {len(load_data)} points (curriculum)...")
    success = predictor.train_curriculum(
        load_data,
        now_utc,
        pv_minutes=pv_data,
        temp_minutes=temp_data,
        import_rates=import_rates_data,
        export_rates=export_rates_data,
        epochs=100,
        time_decay_days=30,
        validation_holdout_hours=48,
        patience=10,
        curriculum_window_days=7,
        curriculum_step_days=5,
        max_intermediate_passes=8,
    )
    success = predictor.train_curriculum(
        load_data,
        now_utc,
        pv_minutes=pv_data,
        temp_minutes=temp_data,
        import_rates=import_rates_data,
        export_rates=export_rates_data,
        epochs=30,
        time_decay_days=30,
        validation_holdout_hours=48,
        patience=10,
        curriculum_window_days=7,
        curriculum_step_days=1,
        max_intermediate_passes=4,
    )

    assert success, "Training on real data should succeed"
    assert predictor.model_initialized, "Model should be initialized after training"

    # Make predictions
    print(f"  Generating predictions with PV + temperature{rates_info} forecasts...")
    predictions = predictor.predict(load_data, now_utc, midnight_utc, pv_minutes=pv_data, temp_minutes=temp_data, import_rates=import_rates_data, export_rates=export_rates_data)

    assert isinstance(predictions, dict), "Predictions should be a dict"
    assert len(predictions) > 0, "Should have predictions"

    print(f"  Generated {len(predictions)} predictions")

    # Create comparison chart using matplotlib
    try:
        import matplotlib

        matplotlib.use("Agg")  # Non-interactive backend
        import matplotlib.pyplot as plt

        # Chart layout: 7 days of history (negative hours) + 2 days of predictions (positive hours)
        # X-axis: -168 to +48 hours (0 = now)
        history_hours = 7 * 24  # 7 days back
        prediction_hours = 48  # 2 days forward

        # Read historical load_data (already per-5-min energy -- not cumulative)
        # Going backwards in time: minute 0 is now, higher minutes are past
        historical_minutes = []
        historical_energy = []
        max_history_minutes = min(history_hours * 60, max_minute)

        for minute in range(0, max_history_minutes, STEP_MINUTES):
            if minute in load_data:
                historical_minutes.append(minute)
                historical_energy.append(load_data[minute])

        # Extract validation period actual data (most recent 24h = day 7)
        # This is the data the model was validated against
        val_actual_minutes = []
        val_actual_energy = []
        val_period_hours = 24  # Most recent 24h
        for minute in range(0, val_period_hours * 60, STEP_MINUTES):
            if minute in load_data:
                val_actual_minutes.append(minute)
                val_actual_energy.append(load_data[minute])

        # Generate validation predictions: what would the model predict for day 7
        # using only data from day 2-7 (excluding most recent 24h)?
        # Simulate predicting from 24h ago
        val_pred_minutes = []
        val_pred_energy = []

        # Create a modified load_data that excludes the most recent 24h
        # This simulates predicting "yesterday" from "2 days ago"
        val_holdout_minutes = val_period_hours * 60
        shifted_load_data = {}
        for minute, cum_kwh in load_data.items():
            if minute >= val_holdout_minutes:
                # Shift back by 24h so model predicts into "held out" period
                shifted_load_data[minute - val_holdout_minutes] = cum_kwh

        # Make validation prediction (predict next 24h from shifted data)
        if shifted_load_data:
            shifted_now = now_utc - timedelta(hours=val_period_hours)
            shifted_midnight = shifted_now.replace(hour=0, minute=0, second=0, microsecond=0)

            # Create shifted PV data for validation prediction
            shifted_pv_data = {}
            for minute, cum_kwh in pv_data.items():
                if minute >= val_holdout_minutes:
                    # Shift historical data back by 24h
                    shifted_pv_data[minute - val_holdout_minutes] = cum_kwh
                elif minute < 0:
                    # Keep future forecast data (negative minutes) as-is
                    shifted_pv_data[minute] = cum_kwh

            # Create shifted temperature data for validation prediction
            shifted_temp_data = {}
            for minute, temp in temp_data.items():
                if minute >= val_holdout_minutes:
                    # Shift historical data back by 24h
                    shifted_temp_data[minute - val_holdout_minutes] = temp
                elif minute < 0:
                    # Keep future forecast data (negative minutes) as-is
                    shifted_temp_data[minute] = temp

            # Create shifted import/export rate data for validation prediction
            shifted_import_rates = {}
            shifted_export_rates = {}
            if import_rates_data:
                for minute, rate in import_rates_data.items():
                    if minute >= val_holdout_minutes:
                        # Shift historical data back by 24h
                        shifted_import_rates[minute - val_holdout_minutes] = rate
                    elif minute < 0:
                        # Keep future forecast data (negative minutes) as-is
                        shifted_import_rates[minute] = rate
            if export_rates_data:
                for minute, rate in export_rates_data.items():
                    if minute >= val_holdout_minutes:
                        # Shift historical data back by 24h
                        shifted_export_rates[minute - val_holdout_minutes] = rate
                    elif minute < 0:
                        # Keep future forecast data (negative minutes) as-is
                        shifted_export_rates[minute] = rate

            val_predictions = predictor.predict(
                shifted_load_data,
                shifted_now,
                shifted_midnight,
                pv_minutes=shifted_pv_data,
                temp_minutes=shifted_temp_data,
                import_rates=shifted_import_rates if shifted_import_rates else None,
                export_rates=shifted_export_rates if shifted_export_rates else None,
            )

            # Extract first 24h of validation predictions
            # First cumulative value is already the per-step energy
            val_pred_keys = sorted(val_predictions.keys())

            for i, minute in enumerate(val_pred_keys):
                if minute >= val_period_hours * 60:
                    break
                if i == 0:
                    energy_kwh = val_predictions[minute]  # First step energy
                else:
                    # predict() returns cumulative; compute per-step delta for chart
                    prev_minute = val_pred_keys[i - 1]
                    energy_kwh = max(0, val_predictions[minute] - val_predictions[prev_minute])
                val_pred_minutes.append(minute)
                val_pred_energy.append(dp4(energy_kwh))

        # --- Day 7 total comparison ---
        actual_day7_total = sum(val_actual_energy)
        predicted_day7_total = sum(val_pred_energy)
        error_kwh = predicted_day7_total - actual_day7_total
        error_pct = (error_kwh / actual_day7_total * 100) if actual_day7_total > 0 else 0.0
        print(f"  Day 7 actual total   : {actual_day7_total:.3f} kWh")
        print(f"  Day 7 predicted total: {predicted_day7_total:.3f} kWh")
        print(f"  Day 7 error          : {error_kwh:+.3f} kWh ({error_pct:+.1f}%)")

        # Convert predictions (cumulative kWh) to energy per step (kWh) for plotting
        # predict() returns cumulative format; compute deltas for the chart
        pred_minutes = []
        pred_energy = []
        pred_keys = sorted(predictions.keys())

        for i, minute in enumerate(pred_keys):
            if minute >= prediction_hours * 60:
                break
            if i == 0:
                energy_kwh = predictions[minute]  # First step energy
            else:
                prev_minute = pred_keys[i - 1]
                energy_kwh = max(0, predictions[minute] - predictions[prev_minute])
            pred_minutes.append(minute)
            pred_energy.append(energy_kwh)

        # Read PV data (already per-5-min energy -- not cumulative)
        # Historical PV (positive minutes, going back in time)
        pv_historical_minutes = []
        pv_historical_energy = []
        for minute in range(0, max_history_minutes, STEP_MINUTES):
            if minute in pv_data:
                pv_historical_minutes.append(minute)
                pv_historical_energy.append(pv_data[minute])

        # Future PV forecasts (negative minutes in pv_data dict, representing future)
        pv_forecast_minutes = []
        pv_forecast_energy = []
        for minute in range(-prediction_hours * 60, 0, STEP_MINUTES):
            if minute in pv_data:
                pv_forecast_minutes.append(minute)
                pv_forecast_energy.append(pv_data[minute])

        # Extract temperature data (non-cumulative, so we use raw values)
        # Historical temperature (positive minutes in temp_data dict, going back in time)
        temp_historical_minutes = []
        temp_historical_celsius = []
        for minute in range(0, max_history_minutes, STEP_MINUTES):
            if minute in temp_data:
                temp_celsius = temp_data[minute]
                temp_historical_minutes.append(minute)
                temp_historical_celsius.append(temp_celsius)

        # Future temperature forecasts (negative minutes in temp_data dict, representing future)
        temp_forecast_minutes = []
        temp_forecast_celsius = []
        for minute in range(-prediction_hours * 60, 0, STEP_MINUTES):
            if minute in temp_data:
                temp_celsius = temp_data[minute]
                temp_forecast_minutes.append(minute)
                temp_forecast_celsius.append(temp_celsius)

        # Create figure with single plot showing timeline
        fig, ax = plt.subplots(1, 1, figsize=(16, 6))

        # Create secondary y-axis for temperature
        ax2 = ax.twinx()

        # Plot PV data first (in background)
        # Historical PV (negative hours, going back in time)
        if pv_historical_minutes:
            pv_hist_hours = [-m / 60 for m in pv_historical_minutes]  # Negative for past
            ax.plot(pv_hist_hours, pv_historical_energy, "orange", linewidth=0.8, label="Historical PV (7 days)", alpha=0.3, linestyle="--")

        # Future PV forecasts (positive hours, going forward)
        if pv_forecast_minutes:
            # Convert negative minutes to positive hours for future
            pv_forecast_hours = [-m / 60 for m in pv_forecast_minutes]  # Negative minutes become positive hours
            ax.plot(pv_forecast_hours, pv_forecast_energy, "orange", linewidth=1.2, label="PV Forecast (48h)", alpha=0.5, linestyle="--")

        # Plot temperature data on secondary y-axis
        # Historical temperature (negative hours, going back in time)
        if temp_historical_minutes:
            temp_hist_hours = [-m / 60 for m in temp_historical_minutes]  # Negative for past
            ax2.plot(temp_hist_hours, temp_historical_celsius, "purple", linewidth=0.8, label="Historical Temp (7 days)", alpha=0.4, linestyle="-.")

        # Future temperature forecasts (positive hours, going forward)
        if temp_forecast_minutes:
            # Convert negative minutes to positive hours for future
            temp_forecast_hours = [-m / 60 for m in temp_forecast_minutes]  # Negative minutes become positive hours
            ax2.plot(temp_forecast_hours, temp_forecast_celsius, "purple", linewidth=1.2, label="Temp Forecast (48h)", alpha=0.6, linestyle="-.")

        # Plot historical data (negative hours, going back in time)
        # minute 0 = now (hour 0), minute 60 = 1 hour ago (hour -1)
        if historical_minutes:
            hist_hours = [-m / 60 for m in historical_minutes]  # Negative for past
            ax.plot(hist_hours, historical_energy, "b-", linewidth=0.8, label="Historical Load (7 days)", alpha=0.5)

        # Highlight validation period actual data (most recent 24h) with thicker line
        if val_actual_minutes:
            val_actual_hours = [-m / 60 for m in val_actual_minutes]  # Negative for past
            ax.plot(val_actual_hours, val_actual_energy, "b-", linewidth=1.5, label="Actual Day 7 (validation)", alpha=0.9)

        # Plot validation predictions (what model predicted for day 7)
        if val_pred_minutes:
            # These predictions map to the validation period (most recent 24h)
            # val_pred minute 0 -> actual minute 0 -> hour 0, etc.
            val_pred_hours = [-m / 60 for m in val_pred_minutes]  # Same position as actual
            ax.plot(val_pred_hours, val_pred_energy, "g-", linewidth=1.5, label="ML Prediction (day 7)", alpha=0.9)

        # Plot future predictions (positive hours, going forward)
        if pred_minutes:
            pred_hours = [m / 60 for m in pred_minutes]  # Positive for future
            ax.plot(pred_hours, pred_energy, "r-", linewidth=1.5, label="ML Prediction (48h future)", alpha=0.9)

        # Add vertical line at "now"
        ax.axvline(x=0, color="black", linestyle="--", linewidth=2, label="Now", alpha=0.8)

        # Shade the validation region (most recent 24h)
        ax.axvspan(-24, 0, alpha=0.1, color="green", label="Validation Period")

        # Formatting
        ax.set_xlabel("Hours (negative = past, positive = future)", fontsize=12)
        ax.set_ylabel("Load (kWh per 5 min)", fontsize=12)
        ax2.set_ylabel("Temperature (°C)", fontsize=12, color="purple")
        ax2.tick_params(axis="y", labelcolor="purple")
        ax.set_title("ML Load Predictor with PV + Temperature Input: Validation (Day 7) + 48h Forecast", fontsize=14, fontweight="bold")

        # Combine legends from both axes
        lines1, labels1 = ax.get_legend_handles_labels()
        lines2, labels2 = ax2.get_legend_handles_labels()
        ax.legend(lines1 + lines2, labels1 + labels2, loc="upper right", fontsize=10)
        ax.grid(True, alpha=0.3)
        ax.set_xlim(-history_hours, prediction_hours)

        # Add day markers
        for day in range(-7, 3):
            hour = day * 24
            if -history_hours <= hour <= prediction_hours:
                ax.axvline(x=hour, color="gray", linestyle=":", linewidth=0.5, alpha=0.5)

        plt.tight_layout()

        # Save to coverage directory
        chart_paths = ["../coverage/ml_prediction_chart.png", "coverage/ml_prediction_chart.png", "ml_prediction_chart.png"]
        for chart_path in chart_paths:
            try:
                plt.savefig(chart_path, dpi=150, bbox_inches="tight")
                print(f"  Chart saved to {chart_path}")
                break
            except Exception:
                continue

        plt.close()

    except ImportError:
        print("  WARNING: matplotlib not available, skipping chart generation")


def _test_pretrained_model_prediction():
    """
    Test loading a pre-trained model and generating predictions with chart
    """
    import json
    import os

    # Try to find the saved model
    model_paths = ["predbat_ml_model.npz"]

    model_path = None
    for path in model_paths:
        if os.path.exists(path):
            model_path = path
            break

    if model_path is None:
        print("  WARNING: No saved model found, skipping pre-trained model test")
        return

    print(f"  Found saved model at {model_path}")

    # Load the input_train_data.json for data to predict on
    input_train_paths = ["input_train_data.json"]

    load_data = None
    pv_data = None
    temp_data = None
    import_rates_data = None
    export_rates_data = None
    now_utc = None
    midnight_utc = None
    minutes_now = None

    for json_path in input_train_paths:
        if os.path.exists(json_path):
            with open(json_path, "r") as f:
                train_data = json.load(f)

            # Check if new dict format (with timestamps) or old array format
            # New format: dict with named keys including timestamps
            load_data = {int(k): float(v) for k, v in train_data["load_minutes"].items()}
            pv_data = {int(k): float(v) for k, v in train_data["pv_data"].items()} if train_data.get("pv_data") else {}
            temp_data = {int(k): float(v) for k, v in train_data["temperature_data"].items()} if train_data.get("temperature_data") else {}
            import_rates_data = {int(k): float(v) for k, v in train_data["import_rates"].items()} if train_data.get("import_rates") else {}
            export_rates_data = {int(k): float(v) for k, v in train_data["export_rates"].items()} if train_data.get("export_rates") else {}
            # Load timestamps
            if "now_utc" in train_data:
                now_utc = parser.parse(train_data["now_utc"])
                midnight_utc = parser.parse(train_data["midnight_utc"])
                minutes_now = train_data["minutes_now"]
                print(f"  Using captured timestamp: {now_utc.strftime('%Y-%m-%d %H:%M:%S')}")
                print(f"  Minutes since midnight: {minutes_now}")

            print(f"  Loaded data from {json_path}")
            print(f"    Load: {len(load_data)} datapoints")
            print(f"    PV: {len(pv_data)} datapoints")
            print(f"    Temperature: {len(temp_data)} datapoints")
            if import_rates_data is not None:
                print(f"    Import rates: {len(import_rates_data)} datapoints")
            if export_rates_data is not None:
                print(f"    Export rates: {len(export_rates_data)} datapoints")
            break

    if load_data is None:
        print("  WARNING: No data found, skipping pre-trained model test")
        return

    # Initialize predictor and load the model
    predictor = LoadPredictor(learning_rate=0.0005, max_load_kw=20.0)

    print(f"  Loading model from {model_path}...")
    success = predictor.load(model_path)

    if not success:
        print("  WARNING: Failed to load model, skipping pre-trained model test")
        return

    assert predictor.model_initialized, "Model should be initialized after loading"
    print(f"  Model loaded successfully")
    print(f"    Validation MAE: {predictor.validation_mae:.4f} kWh")
    print(f"    Epochs trained: {predictor.epochs_trained}")
    print(f"    Training timestamp: {predictor.training_timestamp}")

    # Use captured timestamps if available, otherwise use current time
    if now_utc is None:
        now_utc = datetime.now(timezone.utc)
        midnight_utc = now_utc.replace(hour=0, minute=0, second=0, microsecond=0)
        minutes_now = int((now_utc - midnight_utc).total_seconds() / 60)
        print(f"  WARNING: No timestamp in data, using current time: {now_utc.strftime('%Y-%m-%d %H:%M:%S')}")

    # Calculate how many days of data we have
    max_minute = max(load_data.keys())
    n_days = max_minute / (24 * 60)
    print(f"  Data spans {n_days:.1f} days ({max_minute} minutes)")

    # Generate synthetic data only if real data wasn't loaded
    if pv_data is None or len(pv_data) == 0:
        print(f"  Generating synthetic PV data for {n_days:.1f} days...")
        pv_data = _create_synthetic_pv_data(n_days=int(n_days) + 1, now_utc=now_utc, forecast_hours=48)
        print(f"  Generated {len(pv_data)} PV datapoints")

    if temp_data is None or len(temp_data) == 0:
        print(f"  Generating synthetic temperature data for {n_days:.1f} days...")
        temp_data = _create_synthetic_temp_data(n_days=int(n_days) + 1, now_utc=now_utc, forecast_hours=48)
        print(f"  Generated {len(temp_data)} temperature datapoints")

    # Make predictions using the loaded model
    has_rates = import_rates_data and export_rates_data and len(import_rates_data) > 0 and len(export_rates_data) > 0
    rates_info = " + import/export rates" if has_rates else ""
    data_source = "real" if (pv_data and len(pv_data) > 100 and temp_data and len(temp_data) > 100) else "synthetic"

    print(f"  Generating predictions using loaded model with {data_source} PV/temperature{rates_info}...")
    predictions = predictor.predict(load_data, now_utc, midnight_utc, pv_minutes=pv_data, temp_minutes=temp_data, import_rates=import_rates_data, export_rates=export_rates_data)

    assert isinstance(predictions, dict), "Predictions should be a dict"
    assert len(predictions) > 0, "Should have predictions"

    print(f"  Generated {len(predictions)} predictions")

    # Create comparison chart using matplotlib (reuse chart code from real_data_training)
    try:
        import matplotlib

        matplotlib.use("Agg")  # Non-interactive backend
        import matplotlib.pyplot as plt

        # Chart layout: 7 days of history (negative hours) + 2 days of predictions (positive hours)
        history_hours = 7 * 24  # 7 days back
        prediction_hours = 48  # 2 days forward

        # Convert historical load_data to energy per 5-min step
        historical_minutes = []
        historical_energy = []
        max_history_minutes = min(history_hours * 60, max_minute)

        for minute in range(0, max_history_minutes, STEP_MINUTES):
            if minute in load_data and (minute + STEP_MINUTES) in load_data:
                historical_minutes.append(minute)
                historical_energy.append(load_data[minute])

        # Convert predictions to energy per step
        pred_minutes = []
        pred_energy = []
        pred_keys = sorted(predictions.keys())
        for i, minute in enumerate(pred_keys):
            if minute >= prediction_hours * 60:
                break
            if i == 0:
                energy_kwh = predictions[minute]
            else:
                prev_minute = pred_keys[i - 1]
                energy_kwh = max(0, predictions[minute] - predictions[prev_minute])
            pred_minutes.append(minute)
            pred_energy.append(energy_kwh)

        # Convert PV data to energy per step
        pv_historical_minutes = []
        pv_historical_energy = []
        for minute in range(0, max_history_minutes, STEP_MINUTES):
            if minute in pv_data and (minute + STEP_MINUTES) in pv_data:
                energy_kwh = pv_data[minute]
                pv_historical_minutes.append(minute)
                pv_historical_energy.append(energy_kwh)

        pv_forecast_minutes = []
        pv_forecast_energy = []
        for minute in range(-prediction_hours * 60, 0, STEP_MINUTES):
            if minute in pv_data and (minute + STEP_MINUTES) in pv_data:
                energy_kwh = pv_data[minute]
                pv_forecast_minutes.append(minute)
                pv_forecast_energy.append(energy_kwh)

        # Extract temperature data
        temp_historical_minutes = []
        temp_historical_celsius = []
        for minute in range(0, max_history_minutes, STEP_MINUTES):
            if minute in temp_data:
                temp_celsius = temp_data[minute]
                temp_historical_minutes.append(minute)
                temp_historical_celsius.append(temp_celsius)

        temp_forecast_minutes = []
        temp_forecast_celsius = []
        for minute in range(-prediction_hours * 60, 0, STEP_MINUTES):
            if minute in temp_data:
                temp_celsius = temp_data[minute]
                temp_forecast_minutes.append(minute)
                temp_forecast_celsius.append(temp_celsius)

        # Create figure
        fig, ax = plt.subplots(1, 1, figsize=(16, 6))
        ax2 = ax.twinx()

        # Plot PV data
        if pv_historical_minutes:
            pv_hist_hours = [-m / 60 for m in pv_historical_minutes]
            ax.plot(pv_hist_hours, pv_historical_energy, "orange", linewidth=0.8, label="Historical PV (7 days)", alpha=0.3, linestyle="--")

        if pv_forecast_minutes:
            pv_forecast_hours = [-m / 60 for m in pv_forecast_minutes]
            ax.plot(pv_forecast_hours, pv_forecast_energy, "orange", linewidth=1.2, label="PV Forecast (48h)", alpha=0.5, linestyle="--")

        # Plot temperature
        if temp_historical_minutes:
            temp_hist_hours = [-m / 60 for m in temp_historical_minutes]
            ax2.plot(temp_hist_hours, temp_historical_celsius, "purple", linewidth=0.8, label="Historical Temp (7 days)", alpha=0.4, linestyle="-.")

        if temp_forecast_minutes:
            temp_forecast_hours = [-m / 60 for m in temp_forecast_minutes]
            ax2.plot(temp_forecast_hours, temp_forecast_celsius, "purple", linewidth=1.2, label="Temp Forecast (48h)", alpha=0.6, linestyle="-.")

        # Plot historical load
        if historical_minutes:
            hist_hours = [-m / 60 for m in historical_minutes]
            ax.plot(hist_hours, historical_energy, "b-", linewidth=0.8, label="Historical Load (7 days)", alpha=0.5)

        # Plot predictions
        if pred_minutes:
            pred_hours = [m / 60 for m in pred_minutes]
            ax.plot(pred_hours, pred_energy, "r-", linewidth=1.5, label="ML Prediction (48h future)", alpha=0.9)

        # Add vertical line at "now"
        ax.axvline(x=0, color="black", linestyle="--", linewidth=2, label="Now", alpha=0.8)

        # Labels and formatting
        ax.set_xlabel("Hours from Now (negative = past, positive = future)", fontsize=12)
        ax.set_ylabel("Energy per 5 min (kWh)", fontsize=12)
        ax2.set_ylabel("Temperature (°C)", fontsize=12)
        ax.set_title("Pre-trained ML Model: Load Prediction (Day 7) + 48h Forecast", fontsize=14, fontweight="bold")

        # Combine legends
        lines1, labels1 = ax.get_legend_handles_labels()
        lines2, labels2 = ax2.get_legend_handles_labels()
        ax.legend(lines1 + lines2, labels1 + labels2, loc="upper right", fontsize=10)
        ax.grid(True, alpha=0.3)
        ax.set_xlim(-history_hours, prediction_hours)

        # Add day markers
        for day in range(-7, 3):
            hour = day * 24
            if -history_hours <= hour <= prediction_hours:
                ax.axvline(x=hour, color="gray", linestyle=":", linewidth=0.5, alpha=0.5)

        plt.tight_layout()

        # Save to coverage directory with different name
        chart_paths = ["../coverage/ml_pretrained_chart.png", "coverage/ml_pretrained_chart.png", "ml_pretrained_chart.png"]
        for chart_path in chart_paths:
            try:
                plt.savefig(chart_path, dpi=150, bbox_inches="tight")
                print(f"  Chart saved to {chart_path}")
                break
            except Exception:
                continue

        plt.close()

    except ImportError:
        print("  WARNING: matplotlib not available, skipping chart generation")


def _test_component_fetch_load_data():
    """Test LoadMLComponent._fetch_load_data method"""
    import asyncio
    from datetime import datetime, timezone
    from load_ml_component import LoadMLComponent
    from unittest.mock import MagicMock

    # Helper to run async tests
    def run_async(coro):
        try:
            loop = asyncio.get_event_loop()
        except RuntimeError:
            loop = asyncio.new_event_loop()
            asyncio.set_event_loop(loop)
        return loop.run_until_complete(coro)

    # Create mock base object with all necessary properties
    class MockBase:
        def car_rate_capped(self, car_n, rate):
            """Pass-through: no car_charging_max_rate cap in these tests."""
            return rate

        def __init__(self):
            self.prefix = "predbat"
            self.config_root = None
            self.now_utc = datetime.now(timezone.utc)
            self.midnight_utc = datetime.now(timezone.utc).replace(hour=0, minute=0, second=0, microsecond=0)
            self.minutes_now = (self.now_utc - self.midnight_utc).seconds // 60
            self.local_tz = timezone.utc
            self.args = {}
            self.log_messages = []

        def log(self, msg):
            self.log_messages.append(msg)

        def get_arg(self, key, default=None, indirect=True, combine=False, attribute=None, index=None, domain=None, can_override=True, required_unit=None):
            return {
                "load_today": ["sensor.load_today"],
                "load_power": None,  # Disable load_power to simplify test
                "car_charging_energy": None,  # Disable car charging to simplify test
                "load_scaling": 1.0,
                "car_charging_energy_scale": 1.0,
            }.get(key, default)

        def get_state_wrapper(self, entity_id, default=None, attribute=None, refresh=False, required_unit=None, raw=False):
            """Mock get_state_wrapper - returns None for temperature by default"""
            return default

        def fetch_pv_forecast(self):
            """Mock fetch_pv_forecast - returns empty p50/p10/p90 forecasts"""
            return {}, {}, {}

        def minute_data_import_export(self, days, now_utc, entity, scale=1.0, increment=False, smoothing=False, required_unit=None):
            """Mock minute_data_import_export - returns empty dict"""
            return {}

    # Create synthetic load data (28 days worth)
    def create_load_minutes(days=28, all_minutes=False):
        """
        Create cumulative load data going backwards from minute 0

        Args:
            days: Number of days of data to create
            all_minutes: If True, create entries for every minute (not just 5-min intervals)
        """
        load_data = {}
        cumulative = 0.0

        if all_minutes:
            # Create entry for every minute (for car charging test)
            for minute in range(days * 24 * 60, -1, -1):
                energy_step = 0.1 / 5  # Scale down since we have 5x more entries
                cumulative += energy_step
                load_data[minute] = cumulative
        else:
            # Create entries at 5-minute intervals (normal case)
            for minute in range(days * 24 * 60, -1, -5):
                energy_step = 0.1  # 0.1 kWh per 5 min
                cumulative += energy_step
                load_data[minute] = cumulative

        return load_data, days

    # Test 1: Successful fetch with minimal config
    async def test_basic_fetch():
        mock_base = MockBase()
        load_data, age = create_load_minutes(28)
        mock_base.minute_data_load = MagicMock(return_value=(load_data, age))
        mock_base.minute_data_import_export = MagicMock(return_value=None)
        # Mock the fill_load_from_power method - it should just return the load_minutes unchanged
        mock_base.fill_load_from_power = MagicMock(side_effect=lambda x, y: x)

        component = LoadMLComponent(mock_base, load_ml_enable=True)
        # Override default values for testing
        component.ml_learning_rate = 0.001
        component.ml_epochs_initial = 10
        component.ml_epochs_update = 2
        component.ml_min_days = 1
        component.ml_validation_threshold = 2.0
        component.ml_time_decay_days = 7
        component.ml_max_load_kw = 23.0
        component.ml_max_model_age_hours = 48

        result_data, result_age, result_now, result_pv, result_temp, result_import_rates, result_export_rates = await component._fetch_load_data()

        assert result_data is not None, "Should return load data"
        assert result_age == 28, f"Expected 28 days, got {result_age}"
        assert len(result_data) > 0, "Load data should not be empty"
        assert result_now >= 0, f"Current load should be non-negative, got {result_now}"
        print("    PASS: Basic fetch successful")

    # Test 2: Missing sensor (should return None)
    async def test_missing_sensor():
        class MockBaseNoSensor:
            def __init__(self):
                self.prefix = "predbat"
                self.config_root = None
                self.now_utc = datetime.now(timezone.utc)
                self.local_tz = timezone.utc
                self.args = {}

            def log(self, msg):
                pass

            def get_arg(self, key, default=None, indirect=True, combine=False, attribute=None, index=None, domain=None, can_override=True, required_unit=None):
                return default

        mock_base_no_sensor = MockBaseNoSensor()

        component = LoadMLComponent(mock_base_no_sensor, load_ml_enable=True)
        # Override default values for testing
        component.ml_learning_rate = 0.001
        component.ml_epochs_initial = 10
        component.ml_epochs_update = 2
        component.ml_min_days = 1
        component.ml_validation_threshold = 2.0
        component.ml_time_decay_days = 7
        component.ml_max_load_kw = 23.0
        component.ml_max_model_age_hours = 48

        result_data, result_age, result_now, result_pv, result_temp, result_import_rates, result_export_rates = await component._fetch_load_data()

        assert result_data is None, "Should return None when sensor missing"
        assert result_age == 0, "Age should be 0 when sensor missing"
        assert result_now == 0, "Current load should be 0 when sensor missing"
        print("    PASS: Missing sensor handled correctly")

    # Test 3: Car charging subtraction
    async def test_car_charging_subtraction():
        """Test that car charging energy is correctly subtracted from load data."""
        mock_base_with_car = MockBase()

        # Create load data at 5-minute intervals following Predbat convention:
        # minute 0 = now (highest cumulative), minute 1440 = 24h ago (lowest)
        # Total load: 1.0 kWh per 5-min step
        # Need to extend slightly beyond 1440 for delta calculation at minute 1440
        original_load_data = {}
        cumulative_load = 289.0  # Start with total + 1 extra interval
        for minute in range(0, 1446, 5):  # Go to 1445 to allow delta calc at 1440
            original_load_data[minute] = cumulative_load
            cumulative_load -= 1.0  # Decrease going backwards in time

        # Car charging data: 0.3 kWh per 5-min step
        car_charging_data = {}
        cumulative_car = 86.7  # Start with total + 1 extra interval (289 * 0.3)
        for minute in range(0, 1446, 5):  # Go to 1445 to allow delta calc at 1440
            car_charging_data[minute] = cumulative_car
            cumulative_car -= 0.3  # Decrease going backwards in time

        age = 1.0

        # Override get_arg to enable car_charging_energy
        def mock_get_arg_with_car(key, default=None, indirect=True, combine=False, attribute=None, index=None, domain=None, can_override=True, required_unit=None):
            return {
                "load_today": ["sensor.load_today"],
                "load_power": None,
                "car_charging_energy": ["sensor.car_charging"],  # Enable car charging
                "load_scaling": 1.0,
                "car_charging_energy_scale": 1.0,
            }.get(key, default)

        mock_base_with_car.get_arg = mock_get_arg_with_car

        # Return a copy of the data so the original isn't modified
        mock_base_with_car.minute_data_load = MagicMock(return_value=(dict(original_load_data), age))
        mock_base_with_car.minute_data_import_export = MagicMock(return_value=car_charging_data)
        mock_base_with_car.fill_load_from_power = MagicMock(side_effect=lambda x, y: x)

        component = LoadMLComponent(mock_base_with_car, load_ml_enable=True)
        # Override default values for testing
        component.ml_learning_rate = 0.001
        component.ml_epochs_initial = 10
        component.ml_epochs_update = 2
        component.ml_min_days = 1
        component.ml_validation_threshold = 2.0
        component.ml_time_decay_days = 7
        component.ml_max_load_kw = 23.0
        component.ml_max_model_age_hours = 48

        result_data, result_age, result_now, result_pv, result_temp, result_import_rates, result_export_rates = await component._fetch_load_data()

        assert result_data is not None, f"Should return load data"
        assert result_age > 0, f"Should have valid age (got {result_age})"
        assert len(result_data) > 0, "Result data should not be empty"
        assert result_now >= 0, f"Current load should be non-negative, got {result_now}"

        # Verify car charging was called
        assert mock_base_with_car.minute_data_import_export.called, "minute_data_import_export should be called"

        # Verify all values are non-negative after subtraction
        for minute, value in result_data.items():
            assert value >= 0, f"Load at minute {minute} should be non-negative, got {value}"

        # CRITICAL: Verify actual subtraction occurred correctly
        # At minute 1440: load delta = 1.0 kWh, car delta = 0.3 kWh
        # Result should be 1.0 - 0.3 = 0.7 kWh (not 1.0 kWh)
        if 1440 in result_data:
            value_1440 = result_data[1440]
            expected = 0.7  # load (1.0) - car (0.3)
            assert abs(value_1440 - expected) < 0.01, f"At minute 1440, expected ~{expected} kWh (1.0 - 0.3), got {value_1440:.4f}"

        # At minute 1435: per-step data, so only the energy for that single 5-min step (not cumulative)
        if 1435 in result_data:
            value_1435 = result_data[1435]
            expected = 0.7  # One step of (1.0 - 0.3) in per-step format
            assert abs(value_1435 - expected) < 0.01, f"At minute 1435, expected ~{expected} kWh, got {value_1435:.4f}"

        print("    PASS: Car charging subtraction works")

    # Test 3b: Car charging threshold-based detection (without sensor)
    async def test_car_charging_threshold_detection(car_max_rate=None, rate_changed_to=None):
        """Test that car charging is detected based on load threshold when no sensor is configured.

        With car_max_rate set, the base caps car 0's rate as Fetch does (car_charging_max_rate), and the
        estimated car load subtracted must use the capped rate, not car_charging_rate.

        With rate_changed_to set, car_charging_rate changes after the component starts, and the estimate
        must use the new rate rather than the one read at startup.
        """
        mock_base_threshold = MockBase()
        car_rate_kw = 7.5 if rate_changed_to is None else rate_changed_to
        if car_max_rate is not None:
            mock_base_threshold.car_rate_capped = lambda car_n, rate: min(rate, car_max_rate) if car_n == 0 else rate
            car_rate_kw = min(car_rate_kw, car_max_rate)
        car_step_kwh = car_rate_kw / 60.0 * 5  # estimated car energy per 5-minute step

        # Create load data at 5-minute intervals with varying consumption following Predbat convention:
        # minute 0 = now (highest cumulative), minute 1440 = 24h ago (lowest)
        # Pattern: high (1.0) at i=0,4,8... and normal (0.2) at other positions
        # Need to calculate total first, then work backwards

        # First calculate total energy
        total_energy = 0.0
        pattern = []
        for i in range(289):  # 289 intervals (0-1440 in steps of 5) + 1 extra for delta calc
            if i % 4 == 0:
                delta = 1.0  # High load (car charging)
            else:
                delta = 0.2  # Normal load
            pattern.append(delta)
            total_energy += delta

        # Now create cumulative data going backwards from total
        original_load_data = {}
        cumulative_load = total_energy
        for i, minute in enumerate(range(0, 1446, 5)):  # Go to 1445 for delta calc
            original_load_data[minute] = cumulative_load
            if i < len(pattern):
                cumulative_load -= pattern[i]

        age = 1.0

        # Override get_arg to DISABLE car_charging_energy sensor but keep car_charging_hold enabled
        threshold_args = {
            "load_today": ["sensor.load_today"],
            "load_power": None,
            "car_charging_energy": None,  # No sensor - will use threshold detection
            "load_scaling": 1.0,
            "car_charging_energy_scale": 1.0,
            "car_charging_hold": True,  # Enable threshold-based detection
            "car_charging_threshold": 6.0,  # 6.0 kW/h threshold (0.5 kWh per 5 min)
            "car_charging_rate": 7.5,  # 7.5 kW/h charging rate (0.625 kWh per 5 min)
        }

        def mock_get_arg_threshold(key, default=None, indirect=True, combine=False, attribute=None, index=None, domain=None, can_override=True, required_unit=None):
            return threshold_args.get(key, default)

        mock_base_threshold.get_arg = mock_get_arg_threshold

        mock_base_threshold.minute_data_load = MagicMock(return_value=(dict(original_load_data), age))
        mock_base_threshold.minute_data_import_export = MagicMock(return_value={})  # No car sensor data
        mock_base_threshold.fill_load_from_power = MagicMock(side_effect=lambda x, y: x)

        component = LoadMLComponent(mock_base_threshold, load_ml_enable=True)
        # Component will use default thresholds from get_arg
        if rate_changed_to is not None:
            threshold_args["car_charging_rate"] = rate_changed_to

        result_data, result_age, result_now, result_pv, result_temp, result_import_rates, result_export_rates = await component._fetch_load_data()

        assert result_data is not None, "Should return load data"
        assert len(result_data) > 0, "Result data should not be empty"

        # Verify threshold-based detection worked
        # car_charging_threshold = 6.0 kW/h / 60 = 0.1 kW/min
        # Threshold per 5-min interval: 0.1 * 5 = 0.5 kWh
        # car_charging_rate = 7.5 kW/h / 60 = 0.125 kW/min
        # Estimated car delta per 5-min: 0.125 * 5 = 0.625 kWh

        assert 1440 in result_data and 1420 in result_data, "Threshold minutes 1440/1420 missing from result, so the car-estimate checks below would not run"
        # At minute 1440: load delta = 1.0 kWh (exceeds 0.5 threshold)
        # Should subtract estimated car delta: 1.0 - 0.625 = 0.375 kWh
        if 1440 in result_data:
            value_1440 = result_data[1440]
            expected = 1.0 - car_step_kwh  # 1.0 - 0.625 uncapped, 1.0 - 0.3 with a 3.6 kW cap (threshold triggered)
            assert abs(value_1440 - expected) < 0.01, f"At minute 1440 (high load), expected ~{expected} kWh (1.0 - car estimate {car_step_kwh}), got {value_1440:.4f}"

        # Per-step format: each key holds the energy for that single 5-min interval only
        # At minute 1435: load = 0.2 kWh (below 0.5 threshold, no car charging detected)
        if 1435 in result_data:
            value_1435 = result_data[1435]
            expected = 0.2  # No car detection, raw load per step
            assert abs(value_1435 - expected) < 0.01, f"At minute 1435 (normal load), expected ~{expected} kWh, got {value_1435:.4f}"

        # At minute 1430: load = 0.2 kWh (below threshold)
        if 1430 in result_data:
            value_1430 = result_data[1430]
            expected = 0.2  # No car detection
            assert abs(value_1430 - expected) < 0.01, f"At minute 1430, expected ~{expected} kWh, got {value_1430:.4f}"

        # At minute 1425: load = 0.2 kWh (below threshold)
        if 1425 in result_data:
            value_1425 = result_data[1425]
            expected = 0.2  # No car detection
            assert abs(value_1425 - expected) < 0.01, f"At minute 1425, expected ~{expected} kWh, got {value_1425:.4f}"

        # At minute 1420: load = 1.0 kWh (exceeds threshold again)
        # Subtract estimated car delta: 1.0 - 0.625 = 0.375
        if 1420 in result_data:
            value_1420 = result_data[1420]
            expected = 1.0 - car_step_kwh  # Car detected, subtract estimate
            assert abs(value_1420 - expected) < 0.01, f"At minute 1420 (high load again), expected ~{expected} kWh, got {value_1420:.4f}"

        print("    PASS: Car charging threshold detection works (car_max_rate {}, rate_changed_to {})".format(car_max_rate, rate_changed_to))

    # Test 4: Load power fill
    async def test_load_power_fill():
        mock_base_with_power = MockBase()

        # Override get_arg to enable load_power
        def mock_get_arg_with_power(key, default=None, indirect=True, combine=False, attribute=None, index=None, domain=None, can_override=True, required_unit=None):
            return {
                "load_today": ["sensor.load_today"],
                "load_power": ["sensor.load_power"],  # Enable load_power
                "car_charging_energy": None,
                "load_scaling": 1.0,
                "car_charging_energy_scale": 1.0,
            }.get(key, default)

        mock_base_with_power.get_arg = mock_get_arg_with_power

        load_data, age = create_load_minutes(7)
        load_power_data, _ = create_load_minutes(7)

        mock_base_with_power.minute_data_load = MagicMock(side_effect=[(load_data, age), (load_power_data, age)])  # First call for load_today  # Second call for load_power
        mock_base_with_power.minute_data_import_export = MagicMock(return_value=None)
        mock_base_with_power.fill_load_from_power = MagicMock(return_value=load_data)

        component = LoadMLComponent(mock_base_with_power, load_ml_enable=True)
        # Override default values for testing
        component.ml_learning_rate = 0.001
        component.ml_epochs_initial = 10
        component.ml_epochs_update = 2
        component.ml_min_days = 1
        component.ml_validation_threshold = 2.0
        component.ml_time_decay_days = 7
        component.ml_max_load_kw = 23.0
        component.ml_max_model_age_hours = 48

        result_data, result_age, result_now, result_pv, result_temp, result_import_rates, result_export_rates = await component._fetch_load_data()

        assert result_data is not None, "Should return load data"
        assert mock_base_with_power.fill_load_from_power.called, "fill_load_from_power should be called"
        assert result_now >= 0, f"Current load should be non-negative, got {result_now}"
        print("    PASS: Load power fill invoked")

    # Test 5: Exception handling
    async def test_exception_handling():
        mock_base = MockBase()
        mock_base.minute_data_load = MagicMock(side_effect=Exception("Test exception"))

        component = LoadMLComponent(mock_base, load_ml_enable=True)
        # Override default values for testing
        component.ml_learning_rate = 0.001
        component.ml_epochs_initial = 10
        component.ml_epochs_update = 2
        component.ml_min_days = 1
        component.ml_validation_threshold = 2.0
        component.ml_time_decay_days = 7
        component.ml_max_load_kw = 23.0
        component.ml_max_model_age_hours = 48

        result_data, result_age, result_now, result_pv, result_temp, result_import_rates, result_export_rates = await component._fetch_load_data()

        assert result_data is None, "Should return None on exception"
        assert result_age == 0, "Age should be 0 on exception"
        assert result_now == 0, "Current load should be 0 on exception"
        print("    PASS: Exception handling works")

    # Test 6: Empty load data
    async def test_empty_load_data():
        mock_base = MockBase()
        mock_base.minute_data_load = MagicMock(return_value=(None, 0))
        mock_base.minute_data_import_export = MagicMock(return_value=None)

        component = LoadMLComponent(mock_base, load_ml_enable=True)
        # Override default values for testing
        component.ml_learning_rate = 0.001
        component.ml_epochs_initial = 10
        component.ml_epochs_update = 2
        component.ml_min_days = 1
        component.ml_validation_threshold = 2.0
        component.ml_time_decay_days = 7
        component.ml_max_load_kw = 23.0
        component.ml_max_model_age_hours = 48

        result_data, result_age, result_now, result_pv, result_temp, result_import_rates, result_export_rates = await component._fetch_load_data()

        assert result_data is None, "Should return None when load data is empty"
        assert result_age == 0, "Age should be 0 when load data is empty"
        assert result_now == 0, "Current load should be 0 when load data is empty"
        print("    PASS: Empty load data handled correctly")

    # Test 7: Temperature data fetch with future predictions only
    async def test_temperature_data_fetch():
        from datetime import timedelta

        mock_base_with_temp = MockBase()

        # Create mock temperature data (dict with timestamp strings as keys)
        # This simulates future temperature predictions from sensor.predbat_temperature attribute "results"
        base_time = mock_base_with_temp.now_utc
        temp_predictions = {}
        for hours_ahead in range(1, 49):  # 48 hours of predictions
            timestamp = base_time + timedelta(hours=hours_ahead)
            timestamp_str = timestamp.strftime("%Y-%m-%dT%H:%M:%S%z")
            temp_predictions[timestamp_str] = 15.0 + (hours_ahead % 12)  # Simulated temperature pattern

        # Override get_state_wrapper using MagicMock to return temperature predictions
        def mock_get_state_wrapper_side_effect(entity_id, default=None, attribute=None, refresh=False, required_unit=None, raw=False):
            if entity_id == "sensor.predbat_temperature" and attribute == "results":
                return temp_predictions
            return default

        mock_base_with_temp.get_state_wrapper = MagicMock(side_effect=mock_get_state_wrapper_side_effect)

        load_data, age = create_load_minutes(7)

        # Mock minute_data_load to return load data
        mock_base_with_temp.minute_data_load = MagicMock(return_value=(load_data, age))
        mock_base_with_temp.minute_data_import_export = MagicMock(return_value={})
        mock_base_with_temp.fill_load_from_power = MagicMock(side_effect=lambda x, y: x)

        component = LoadMLComponent(mock_base_with_temp, load_ml_enable=True)
        component.ml_learning_rate = 0.001
        component.ml_epochs_initial = 10
        component.ml_epochs_update = 2
        component.ml_min_days = 1
        component.ml_validation_threshold = 2.0
        component.ml_time_decay_days = 7
        component.ml_max_load_kw = 23.0
        component.ml_max_model_age_hours = 48

        result_data, result_age, result_now, result_pv, result_temp, result_import_rates, result_export_rates = await component._fetch_load_data()

        assert result_data is not None, "Should return load data"
        assert result_temp is not None, "Should return temperature data"
        assert isinstance(result_temp, dict), "Temperature data should be a dict"
        assert len(result_temp) > 0, "Temperature data should not be empty"

        # Verify we have future temperature data (positive minutes from midnight)
        # Note: minute_data with backwards=False returns positive minute keys
        # These represent minutes from midnight forward (future predictions)
        assert len(result_temp) > 0, "Should have future temperature predictions"

        # Verify get_state_wrapper was called correctly
        assert mock_base_with_temp.get_state_wrapper.called, "get_state_wrapper should be called"

        print("    PASS: Temperature data fetch (future predictions) works")

    # Test 8: Temperature data with no predictions (None return)
    async def test_temperature_no_data():
        mock_base_no_temp = MockBase()

        load_data, age = create_load_minutes(7)
        mock_base_no_temp.minute_data_load = MagicMock(return_value=(load_data, age))
        mock_base_no_temp.minute_data_import_export = MagicMock(return_value={})
        mock_base_no_temp.fill_load_from_power = MagicMock(side_effect=lambda x, y: x)

        # get_state_wrapper returns None (default behavior)

        component = LoadMLComponent(mock_base_no_temp, load_ml_enable=True)
        component.ml_learning_rate = 0.001
        component.ml_epochs_initial = 10
        component.ml_epochs_update = 2
        component.ml_min_days = 1
        component.ml_validation_threshold = 2.0
        component.ml_time_decay_days = 7
        component.ml_max_load_kw = 23.0
        component.ml_max_model_age_hours = 48

        result_data, result_age, result_now, result_pv, result_temp, result_import_rates, result_export_rates = await component._fetch_load_data()

        assert result_data is not None, "Should return load data"
        assert result_temp is not None, "Should return temperature data (empty dict)"
        assert isinstance(result_temp, dict), "Temperature data should be a dict"
        assert len(result_temp) == 0, "Temperature data should be empty when no predictions available"

        print("    PASS: Temperature data with no predictions handled correctly")

    # Test 9: Step-size calculation correctness (bug #3384 regression test)
    async def test_step_size_calculation():
        """
        Regression test for issue #3384: LoadML near-zero predictions due to step-size mismatch.

        This test validates that energy deltas are correctly calculated with STEP (5 minutes)
        instead of 1 minute when data is at 5-minute intervals without car charging.
        """
        mock_base_step_size = MockBase()

        # Create load data with 5-minute intervals following Predbat convention:
        # minute 0 = now (highest cumulative value), minute 1440 = 24h ago (lowest value)
        # Need to extend slightly beyond 1440 for delta calculation at minute 1440
        load_data = {}
        cumulative = 144.5  # Total energy over 24h + 1 interval (289 intervals * 0.5 kWh)
        for minute in range(0, 1446, 5):  # Go to 1445 to allow delta calc at 1440
            load_data[minute] = cumulative
            cumulative -= 0.5  # Decrease going backwards in time (0.5 kWh per 5-min step)

        # No car charging - this is the bug scenario
        mock_base_step_size.minute_data_load = MagicMock(return_value=(load_data, 1.0))
        mock_base_step_size.minute_data_import_export = MagicMock(return_value={})
        mock_base_step_size.fill_load_from_power = MagicMock(side_effect=lambda x, y: x)
        # Override get_arg to disable car_charging_hold (test the non-car-charging branch)
        original_get_arg = mock_base_step_size.get_arg

        def mock_get_arg_no_car_hold(key, default=None, indirect=True, combine=False, attribute=None, index=None, domain=None, can_override=True, required_unit=None):
            if key == "car_charging_hold":
                return False
            return original_get_arg(key, default=default, indirect=indirect, combine=combine, attribute=attribute, index=index, domain=domain, can_override=can_override, required_unit=required_unit)

        mock_base_step_size.get_arg = mock_get_arg_no_car_hold

        component = LoadMLComponent(mock_base_step_size, load_ml_enable=True)
        # Override default values for testing
        component.ml_learning_rate = 0.001
        component.ml_epochs_initial = 10
        component.ml_epochs_update = 2
        component.ml_min_days = 1
        component.ml_validation_threshold = 2.0
        component.ml_time_decay_days = 7
        component.ml_max_load_kw = 23.0
        component.ml_max_model_age_hours = 48

        result_data, result_age, result_now, result_pv, result_temp, result_import_rates, result_export_rates = await component._fetch_load_data()

        assert result_data is not None, "Should return load data"
        assert len(result_data) > 0, "Load data should not be empty"

        # CRITICAL: Verify values are NOT near-zero (the bug would cause this)
        # The bug was using minute-1 instead of minute-STEP for delta calculations.
        # With 5-minute interval data, minute-1 would usually equal minute, giving 0 delta.
        # The fix uses minute-STEP (minute-5) which correctly calculates non-zero deltas.

        # The function processes data and returns per-step energy (not cumulative).
        # Input:  load_data[1445]=0.0, load_data[1440]=0.5, ..., load_data[0]=144.5 (cumulative)
        # Output: result_data[1440]=0.5 (per-step), result_data[1435]=0.5 (per-step), etc.

        # Check minute 1440 (oldest data point, per-step energy for that interval)
        if 1440 in result_data:
            value_1440 = result_data[1440]
            # delta = abs(load_data[1440] - load_data[1445]) = abs(0.5 - 0.0) = 0.5
            expected_value = 0.5
            assert abs(value_1440 - expected_value) < 0.01, f"Energy at minute 1440 should be ~{expected_value:.2f} kWh (got {value_1440:.4f}). Bug #3384 would cause 0.0."
            assert value_1440 > 0.01, f"Energy at minute 1440 should be > 0.01 kWh (got {value_1440:.4f}). Bug #3384 would cause near-zero."

        # Check minute 1435 (per-step energy for that interval -- NOT accumulated)
        if 1435 in result_data:
            value_1435 = result_data[1435]
            # delta = abs(load_data[1435] - load_data[1440]) = abs(1.0 - 0.5) = 0.5
            expected_value = 0.5
            assert abs(value_1435 - expected_value) < 0.01, f"Energy at minute 1435 should be ~{expected_value:.2f} kWh (got {value_1435:.4f})."
            assert value_1435 > 0.4, f"Energy at minute 1435 should be > 0.4 kWh (got {value_1435:.4f})."

        # Check minute 100 (per-step energy for that interval, should be ~0.5 kWh)
        if 100 in result_data:
            value_100 = result_data[100]
            # Each 5-minute step is uniformly 0.5 kWh
            expected_value = 0.5
            assert abs(value_100 - expected_value) < 0.01, f"Energy at minute 100 should be ~{expected_value:.1f} kWh (got {value_100:.2f}). Bug #3384 would cause near-zero."
            assert value_100 > 0.4, f"Energy at minute 100 should be > 0.4 kWh (got {value_100:.2f})."

        # Check minute 0 (most recent step, per-step energy)
        if 0 in result_data:
            value_0 = result_data[0]
            # Each step should be 0.5 kWh
            expected_value = 0.5
            assert abs(value_0 - expected_value) < 0.01, f"Energy at minute 0 should be ~{expected_value:.1f} kWh (got {value_0:.2f}). Bug #3384 would cause near-zero."
            assert value_0 > 0.4, f"Energy at minute 0 should be > 0.4 kWh (got {value_0:.2f})."

        # Verify current load is reasonable (not near-zero)
        assert result_now > 0.05, f"Current load should be > 0.05 kWh (got {result_now:.4f}). Bug #3384 would cause near-zero."

        print("    PASS: Step-size calculation correct (bug #3384 regression test passed)")

    async def test_rate_history_is_optional():
        """The import/export rate history only adds features to the model, so a missing history
        must be fetched as optional - Home Assistant has no history for predbat.rates when its
        recorder isn't storing that entity, and that isn't a Predbat error (issue #4583)."""
        mock_base = MockBase()
        load_data, age = create_load_minutes(28)
        mock_base.minute_data_load = MagicMock(return_value=(load_data, age))
        mock_base.minute_data_import_export = MagicMock(return_value=None)
        mock_base.fill_load_from_power = MagicMock(side_effect=lambda x, y: x)

        component = LoadMLComponent(mock_base, load_ml_enable=True)
        component.ml_max_days_history = 28

        await component._fetch_load_data()

        rate_calls = [call for call in mock_base.minute_data_import_export.call_args_list if str(call.args[2]).endswith((".rates", ".rates_export"))]
        assert len(rate_calls) == 2, f"Expected the import and export rate history to be fetched, got {rate_calls}"
        for call in rate_calls:
            assert call.kwargs.get("required") is False, f"Rate history must be fetched as optional data, got {call}"

        print("    ✓ Rate history is fetched as optional data")

    async def test_rate_results_not_padded(with_history=True):
        """The results attribute of predbat.rates / rates_export only starts at yesterday's midnight. Minutes older than
        that must come from the rate history (or be left out, so the stored database keeps them), not be padded with the
        oldest results value - that padding flattened 21+ days of rate history and overwrote the saved one (GH#6147)."""
        from datetime import timedelta
        from const import PREDICT_STEP

        mock_base = MockBase()
        yesterday = mock_base.midnight_utc - timedelta(days=1)
        import_results = {}
        export_results = {}
        for slot in range(0, 4 * 48):  # yesterday 00:00 to two days ahead, 30 minute slots
            stamp = (yesterday + timedelta(minutes=30 * slot)).strftime("%Y-%m-%dT%H:%M:%S%z")
            import_results[stamp] = 6.6 if slot % 48 < 14 else 35.0
            export_results[stamp] = 12.0 if slot % 48 < 14 else 15.0

        def mock_get_state_wrapper(entity_id, default=None, attribute=None, refresh=False, required_unit=None, raw=False):
            if attribute == "results" and entity_id == "predbat.rates":
                return import_results
            if attribute == "results" and entity_id == "predbat.rates_export":
                return export_results
            return default

        days = 7
        history_minutes = days * 24 * 60

        def mock_import_export(days_to_fetch, now_utc, key, **kwargs):
            """Recorder history of the rates (20p import / 5p export) over the whole window, nothing for other keys"""
            if not with_history:
                return {}
            if key == "predbat.rates":
                return {minute: 20.0 for minute in range(history_minutes)}
            if key == "predbat.rates_export":
                return {minute: 5.0 for minute in range(history_minutes)}
            return {}

        load_data, age = create_load_minutes(days)
        mock_base.get_state_wrapper = mock_get_state_wrapper
        mock_base.minute_data_load = MagicMock(return_value=(load_data, age))
        mock_base.minute_data_import_export = MagicMock(side_effect=mock_import_export)
        mock_base.fill_load_from_power = MagicMock(side_effect=lambda x, y: x)

        component = LoadMLComponent(mock_base, load_ml_enable=True)
        result_data, result_age, _, _, _, import_rates, export_rates = await component._fetch_load_data()
        assert result_data is not None and result_age == days, f"Expected {days} days of load data, got {result_age}"

        oldest_result = int((mock_base.now_utc - yesterday).total_seconds() / 60)
        recent = oldest_result - 30
        assert import_rates[recent] in (6.6, 35.0) and export_rates[recent] in (12.0, 15.0), f"Minute {recent} should come from results, got {import_rates[recent]} / {export_rates[recent]}"
        assert import_rates[-60] in (6.6, 35.0), f"Future rates should come from results, got {import_rates[-60]}"
        for minute in (oldest_result + 60, 3 * 24 * 60, history_minutes - 2 * PREDICT_STEP):
            minute = minute - minute % PREDICT_STEP
            if with_history:
                assert import_rates.get(minute) == 20.0, f"Import rate at minute {minute} should come from the history (20.0), got {import_rates.get(minute)}"
                assert export_rates.get(minute) == 5.0, f"Export rate at minute {minute} should come from the history (5.0), got {export_rates.get(minute)}"
            else:
                assert minute not in import_rates, f"Import rate at minute {minute} is older than the results and should be left out, got {import_rates.get(minute)}"
                assert minute not in export_rates, f"Export rate at minute {minute} is older than the results and should be left out, got {export_rates.get(minute)}"

        if not with_history:
            # Merged into the stored history, the older stored rates survive and the fresh results win where they exist
            component.load_data = {minute: 0.1 for minute in range(0, history_minutes, PREDICT_STEP)}
            component.import_rates_data = {minute: 25.0 for minute in range(0, history_minutes, PREDICT_STEP)}
            component.export_rates_data = {minute: 8.0 for minute in range(0, history_minutes, PREDICT_STEP)}
            component._merge_fetch_data(result_data, result_age, 0, {}, {}, import_rates, export_rates)
            minute = 3 * 24 * 60
            assert component.import_rates_data[minute] == 25.0, f"Stored import rate at minute {minute} was overwritten with {component.import_rates_data[minute]}"
            assert component.export_rates_data[minute] == 8.0, f"Stored export rate at minute {minute} was overwritten with {component.export_rates_data[minute]}"
            assert component.import_rates_data[recent] in (6.6, 35.0), f"Fresh results should win over the stored rate, got {component.import_rates_data[recent]}"

        print("    ✓ Rate results are not padded over older history ({})".format("recorder history" if with_history else "stored history"))

    # Test: iBoost/diverter energy is subtracted from the training load, as the standard forecast does (GH#5825)
    async def test_iboost_energy_subtraction(iboost_energy_subtract=True):
        """With iboost_energy_today configured and iboost_energy_subtract on, each step's load loses that step's
        iBoost energy (floored at zero); with the switch off the load is left alone and the sensor isn't fetched."""
        mock_base = MockBase()

        # Load: 1.0 kWh per 5-min step over 24h (backwards cumulative, minute 0 = now)
        load_data = {}
        cumulative = 289.0
        for minute in range(0, 1446, 5):
            load_data[minute] = cumulative
            cumulative -= 1.0

        # iBoost: 0.4 kWh per step, except 1.5 kWh in the step ending at minute 700 (exceeds load, must floor at 0)
        iboost_data = {}
        cumulative = 200.0
        for minute in range(0, 1446, 5):
            iboost_data[minute] = cumulative
            cumulative -= 1.5 if minute == 700 else 0.4

        def mock_get_arg(key, default=None, indirect=True, combine=False, attribute=None, index=None, domain=None, can_override=True, required_unit=None):
            return {
                "load_today": ["sensor.load_today"],
                "load_power": None,
                "car_charging_energy": None,
                "car_charging_hold": False,
                "iboost_energy_today": ["sensor.eddi_energy_today"],
                "iboost_energy_subtract": iboost_energy_subtract,
            }.get(key, default)

        def mock_import_export(days, now_utc, key, **kwargs):
            """Return iBoost history for the iBoost key and nothing for anything else (rates)"""
            return dict(iboost_data) if key == "iboost_energy_today" else {}

        mock_base.get_arg = mock_get_arg
        mock_base.minute_data_load = MagicMock(return_value=(dict(load_data), 1.0))
        mock_base.minute_data_import_export = MagicMock(side_effect=mock_import_export)
        mock_base.fill_load_from_power = MagicMock(side_effect=lambda x, y: x)

        component = LoadMLComponent(mock_base, load_ml_enable=True)
        result_data, _, result_now, _, _, _, _ = await component._fetch_load_data()

        iboost_calls = [call for call in mock_base.minute_data_import_export.call_args_list if call.args[2] == "iboost_energy_today"]
        if iboost_energy_subtract:
            assert len(iboost_calls) == 1, f"Expected iboost_energy_today to be fetched once, got {iboost_calls}"
            for minute in (5, 100, 1435):
                assert abs(result_data[minute] - 0.6) < 0.001, f"At minute {minute} expected 0.6 kWh (1.0 load - 0.4 iBoost), got {result_data[minute]}"
            assert result_data[700] == 0, f"At minute 700 iBoost (1.5) exceeds load (1.0), expected 0 kWh, got {result_data[700]}"
            print("    ✓ iBoost energy subtracted from ML training load")
        else:
            assert not iboost_calls, f"iboost_energy_today must not be fetched with iboost_energy_subtract off, got {iboost_calls}"
            for minute in (5, 100, 700, 1435):
                assert abs(result_data[minute] - 1.0) < 0.001, f"At minute {minute} expected 1.0 kWh with subtraction off, got {result_data[minute]}"
            print("    ✓ iBoost energy left in ML training load with iboost_energy_subtract off")

    # Test: load_exclude_energy loads come off the ML training load whatever car_charging_hold is set to (#6769)
    async def test_load_exclude_energy_subtraction(configured=True):
        """With load_exclude_energy naming two sensors, both are fetched together and each step's load loses their
        summed energy, with car_charging_hold off; unset, nothing is fetched and the load is left alone."""
        mock_base = MockBase()

        load_data = {}
        exclude_data = {}
        load_cumulative = 289.0
        exclude_cumulative = 100.0
        for minute in range(0, 1446, 5):
            load_data[minute] = load_cumulative
            exclude_data[minute] = exclude_cumulative
            load_cumulative -= 1.0
            exclude_cumulative -= 0.3

        args = {
            "load_today": ["sensor.load_today"],
            "load_power": None,
            "car_charging_energy": None,
            "car_charging_hold": False,
            "load_exclude_energy": {"heat_pump": "sensor.ashp_energy_today", "hot_water": "sensor.mixergy_energy"} if configured else None,
        }

        def mock_get_arg(key, default=None, indirect=True, combine=False, attribute=None, index=None, domain=None, can_override=True, required_unit=None):
            return args.get(key, default)

        def mock_import_export(days, now_utc, key, **kwargs):
            """Return the excluded loads' summed history for the list of their sensors, and nothing for anything else"""
            return dict(exclude_data) if isinstance(key, list) else {}

        mock_base.get_arg = mock_get_arg
        mock_base.minute_data_load = MagicMock(return_value=(dict(load_data), 1.0))
        mock_base.minute_data_import_export = MagicMock(side_effect=mock_import_export)
        mock_base.fill_load_from_power = MagicMock(side_effect=lambda x, y: x)

        component = LoadMLComponent(mock_base, load_ml_enable=True)
        result_data, _, _, _, _, _, _ = await component._fetch_load_data()

        exclude_calls = [call for call in mock_base.minute_data_import_export.call_args_list if isinstance(call.args[2], list)]
        if configured:
            assert len(exclude_calls) == 1, f"Expected the load_exclude_energy sensors to be fetched once, got {exclude_calls}"
            assert exclude_calls[0].args[2] == ["sensor.ashp_energy_today", "sensor.mixergy_energy"], f"Expected both sensors in one fetch, got {exclude_calls[0].args[2]}"
            assert exclude_calls[0].kwargs.get("pad", True), "The summed sensors should be padded, so a shorter history leaves no step"
            for minute in (5, 100, 1435):
                assert abs(result_data[minute] - 0.7) < 0.001, f"At minute {minute} expected 0.7 kWh (1.0 load - 0.3 excluded), got {result_data[minute]}"
            print("    ✓ load_exclude_energy subtracted from ML training load with car_charging_hold off")
        else:
            assert not exclude_calls, f"Nothing should be fetched without load_exclude_energy, got {exclude_calls}"
            for minute in (5, 100, 1435):
                assert abs(result_data[minute] - 1.0) < 0.001, f"At minute {minute} expected 1.0 kWh without load_exclude_energy, got {result_data[minute]}"
            print("    ✓ ML training load left alone without load_exclude_energy")

    # Test: a load_exclude_energy sensor also subtracted as iBoost energy is left to that, so it is removed once
    async def test_load_exclude_energy_overlap():
        """With hot_water in both load_exclude_energy and iboost_energy_today (subtracted), only heat_pump is fetched for the exclusion."""
        mock_base = MockBase()
        args = {
            "load_today": ["sensor.load_today"],
            "load_power": None,
            "car_charging_energy": None,
            "car_charging_hold": False,
            "iboost_energy_today": "sensor.mixergy_energy",
            "iboost_energy_subtract": True,
            "load_exclude_energy": {"heat_pump": "sensor.ashp_energy_today", "hot_water": "sensor.mixergy_energy"},
        }

        def mock_get_arg(key, default=None, indirect=True, combine=False, attribute=None, index=None, domain=None, can_override=True, required_unit=None):
            return args.get(key, default)

        mock_base.get_arg = mock_get_arg
        mock_base.minute_data_load = MagicMock(return_value=({minute: 289.0 - minute / 5 for minute in range(0, 1446, 5)}, 1.0))
        iboost_history = {minute: 10.0 - minute / 1000 for minute in range(0, 1446)}
        mock_base.minute_data_import_export = MagicMock(side_effect=lambda days, now_utc, key, **kwargs: dict(iboost_history) if key == "iboost_energy_today" else {})
        mock_base.fill_load_from_power = MagicMock(side_effect=lambda x, y: x)
        component = LoadMLComponent(mock_base, load_ml_enable=True)
        await component._fetch_load_data()
        exclude_calls = [call for call in mock_base.minute_data_import_export.call_args_list if isinstance(call.args[2], list)]
        assert len(exclude_calls) == 1 and exclude_calls[0].args[2] == ["sensor.ashp_energy_today"], f"Expected only the heat pump fetched for the exclusion, got {exclude_calls}"
        print("    ✓ load_exclude_energy leaves a sensor already subtracted as iBoost to that")

        # iBoost has no history, so subtracts nothing: the shared sensor must stay with load_exclude_energy
        iboost_history = {}
        mock_base.minute_data_import_export.reset_mock()
        await component._fetch_load_data()
        exclude_calls = [call for call in mock_base.minute_data_import_export.call_args_list if isinstance(call.args[2], list)]
        assert len(exclude_calls) == 1 and exclude_calls[0].args[2] == ["sensor.ashp_energy_today", "sensor.mixergy_energy"], f"With no iBoost history both should be fetched for the exclusion, got {exclude_calls}"
        print("    ✓ a shared sensor stays with load_exclude_energy when iBoost has no history")

    # Test: the car threshold heuristic judges diverter-free load, as get_filtered_load_window does
    async def test_iboost_before_car_threshold():
        """With no car sensor (threshold mode), a step whose load only crosses the car threshold because of the
        diverter must not have the car estimate subtracted: iBoost comes off first, then the threshold is tested."""
        mock_base = MockBase()

        # Load 1.0 kWh per step (above the 0.5 kWh/step threshold), iBoost 0.6 kWh per step -> 0.4 kWh clean load
        load_data = {}
        iboost_data = {}
        load_cumulative = 289.0
        iboost_cumulative = 200.0
        for minute in range(0, 1446, 5):
            load_data[minute] = load_cumulative
            iboost_data[minute] = iboost_cumulative
            load_cumulative -= 1.0
            iboost_cumulative -= 0.6

        def mock_get_arg(key, default=None, indirect=True, combine=False, attribute=None, index=None, domain=None, can_override=True, required_unit=None):
            return {
                "load_today": ["sensor.load_today"],
                "load_power": None,
                "car_charging_energy": None,
                "car_charging_hold": True,
                "car_charging_threshold": 6.0,
                "car_charging_rate": 7.5,
                "iboost_energy_today": ["sensor.eddi_energy_today"],
                "iboost_energy_subtract": True,
            }.get(key, default)

        def mock_import_export(days, now_utc, key, **kwargs):
            """Return iBoost history for the iBoost key and nothing for anything else (rates)"""
            return dict(iboost_data) if key == "iboost_energy_today" else {}

        mock_base.get_arg = mock_get_arg
        mock_base.minute_data_load = MagicMock(return_value=(dict(load_data), 1.0))
        mock_base.minute_data_import_export = MagicMock(side_effect=mock_import_export)
        mock_base.fill_load_from_power = MagicMock(side_effect=lambda x, y: x)

        component = LoadMLComponent(mock_base, load_ml_enable=True)
        result_data, _, _, _, _, _, _ = await component._fetch_load_data()

        for minute in (5, 100, 700, 1435):
            assert abs(result_data[minute] - 0.4) < 0.001, f"At minute {minute} expected 0.4 kWh (1.0 load - 0.6 iBoost, below car threshold), got {result_data[minute]}"
        print("    ✓ Car threshold tested on load after iBoost subtraction")

    # Run all sub-tests
    print("  Running LoadMLComponent._fetch_load_data tests:")
    run_async(test_basic_fetch())
    run_async(test_missing_sensor())
    run_async(test_car_charging_subtraction())
    run_async(test_car_charging_threshold_detection())
    run_async(test_car_charging_threshold_detection(car_max_rate=3.6))
    run_async(test_car_charging_threshold_detection(rate_changed_to=3.0))
    run_async(test_load_power_fill())
    run_async(test_exception_handling())
    run_async(test_empty_load_data())
    run_async(test_temperature_data_fetch())
    run_async(test_temperature_no_data())
    run_async(test_step_size_calculation())
    run_async(test_rate_history_is_optional())
    run_async(test_rate_results_not_padded())
    run_async(test_rate_results_not_padded(with_history=False))
    run_async(test_iboost_energy_subtraction())
    run_async(test_iboost_energy_subtraction(iboost_energy_subtract=False))
    run_async(test_load_exclude_energy_subtraction())
    run_async(test_load_exclude_energy_subtraction(configured=False))
    run_async(test_load_exclude_energy_overlap())
    run_async(test_iboost_before_car_threshold())
    print("  All _fetch_load_data tests passed!")


def _test_component_publish_entity():
    """Test LoadMLComponent._publish_entity method"""
    from datetime import datetime, timezone, timedelta
    from load_ml_component import LoadMLComponent
    from unittest.mock import MagicMock
    from const import TIME_FORMAT

    # Create mock base object
    class MockBase:
        def __init__(self):
            self.prefix = "predbat"
            self.config_root = None
            self.now_utc = datetime(2026, 1, 1, 12, 0, 0, tzinfo=timezone.utc)
            self.midnight_utc = datetime(2026, 1, 1, 0, 0, 0, tzinfo=timezone.utc)
            self.minutes_now = 720  # 12:00 = 720 minutes since midnight
            self.local_tz = timezone.utc
            self.args = {}
            self.log_messages = []
            self.dashboard_calls = []

        def log(self, msg):
            self.log_messages.append(msg)

        def get_arg(self, key, default=None, indirect=True, combine=False, attribute=None, index=None, domain=None, can_override=True, required_unit=None):
            return {
                "load_today": ["sensor.load_today"],
                "load_power": None,
                "car_charging_energy": None,
                "load_scaling": 1.0,
                "car_charging_energy_scale": 1.0,
            }.get(key, default)

    # Test 1: Basic entity publishing with predictions
    print("  Testing _publish_entity:")
    mock_base = MockBase()

    component = LoadMLComponent(mock_base, load_ml_enable=True, load_ml_source=False)

    # Mock dashboard_item to capture calls
    def mock_dashboard_item(entity_id, state, attributes, app):
        mock_base.dashboard_calls.append({"entity_id": entity_id, "state": state, "attributes": attributes, "app": app})

    component.dashboard_item = mock_dashboard_item

    # Set up test data
    component.load_minutes_now = 10.5  # Current load today
    component.current_predictions = {
        0: 0.1,  # Now (delta from "before predictions" to now = 0.1)
        5: 0.2,  # 5 minutes from now
        60: 1.3,  # 1 hour from now (load_today_h1)
        480: 9.7,  # 8 hours from now (load_today_h8)
        1440: 28.9,  # 24 hours from now
    }

    # Set up predictor state
    component.predictor.validation_mae = 0.5
    component.predictor.get_model_age_hours = MagicMock(return_value=2.0)  # Mock model age calculation
    component.last_train_time = datetime(2026, 1, 1, 10, 0, 0, tzinfo=timezone.utc)
    component.load_data_age_days = 7.0
    component.model_status = "active"
    component.predictor.epochs_trained = 50

    # Call _publish_entity
    component._publish_entity()

    # Verify dashboard_item was called (now twice - for main entity and accuracy entity)
    assert len(mock_base.dashboard_calls) == 2, "dashboard_item should be called twice"

    call = mock_base.dashboard_calls[0]
    call2 = mock_base.dashboard_calls[1]

    # Verify entity_id
    assert call["entity_id"] == "sensor.predbat_load_ml_forecast", f"Expected sensor.predbat_load_ml_forecast, got {call['entity_id']}"
    assert call2["entity_id"] == "sensor.predbat_load_ml_stats", f"Expected sensor.predbat_load_ml_stats, got {call2['entity_id']}"
    # Verify state (max prediction value)
    assert call2["state"] == 28.9, f"Expected state 28.9, got {call2['state']}"

    # Verify app
    assert call2["app"] == "load_ml", f"Expected app 'load_ml', got {call2['app']}"

    # Verify attributes
    attrs = call["attributes"]
    attrs2 = call2["attributes"]

    # Check results format
    assert "results" in attrs, "results should be in attributes"
    results = attrs["results"]
    assert isinstance(results, dict), "results should be a dict"

    # Verify results are timestamp-formatted and include load_minutes_now offset
    # predictions are relative to now, so minute 60 = 1 hour from now = 13:00
    expected_timestamp_60 = (mock_base.midnight_utc + timedelta(minutes=60 + 720)).strftime(TIME_FORMAT)
    assert expected_timestamp_60 in results, f"Expected timestamp {expected_timestamp_60} in results"
    # Value should be prediction (1.3) + load_minutes_now (10.5) = 11.8
    assert abs(results[expected_timestamp_60] - 11.8) < 0.01, f"Expected value 11.8 at {expected_timestamp_60}, got {results[expected_timestamp_60]}"

    # Check load_today (current load)
    assert "load_today" in attrs2, "load_today should be in attributes"
    assert attrs2["load_today"] == 10.5, f"Expected load_today 10.5, got {attrs2['load_today']}"

    # Check load_today_h1 (1 hour ahead)
    assert "load_today_h1" in attrs2, "load_today_h1 should be in attributes"
    assert abs(attrs2["load_today_h1"] - 11.8) < 0.01, f"Expected load_today_h1 11.8, got {attrs2['load_today_h1']}"

    # Check load_today_h8 (8 hours ahead)
    assert "load_today_h8" in attrs2, "load_today_h8 should be in attributes"
    assert abs(attrs2["load_today_h8"] - 20.2) < 0.01, f"Expected load_today_h8 20.2 (9.7+10.5), got {attrs2['load_today_h8']}"
    # Check MAE
    assert "mae_kwh" in attrs2, "mae_kwh should be in attributes"
    assert attrs2["mae_kwh"] == 0.5, f"Expected mae_kwh 0.5, got {attrs2['mae_kwh']}"

    # Check last_trained
    assert "last_trained" in attrs2, "last_trained should be in attributes"
    assert attrs2["last_trained"] == "2026-01-01T10:00:00+00:00", f"Expected last_trained 2026-01-01T10:00:00+00:00, got {attrs2['last_trained']}"

    # Check model_age_hours (12:00 - 10:00 = 2 hours)
    assert "model_age_hours" in attrs2, "model_age_hours should be in attributes"
    assert attrs2["model_age_hours"] == 2.0, f"Expected model_age_hours 2.0, got {attrs2['model_age_hours']}"

    # Check training_days
    assert "training_days" in attrs2, "training_days should be in attributes"
    assert attrs2["training_days"] == 7.0, f"Expected training_days 7.0, got {attrs2['training_days']}"

    # Check status
    assert "status" in attrs2, "status should be in attributes"
    assert attrs2["status"] == "active", f"Expected status 'active', got {attrs2['status']}"

    # Check load_ml_source
    assert attrs2["load_ml_source"] is False, f"Expected load_ml_source False, got {attrs2['load_ml_source']}"

    # Check model_version
    assert "model_version" in attrs2, "model_version should be in attributes"
    from load_predictor import MODEL_VERSION

    assert attrs2["model_version"] == MODEL_VERSION, f"Expected model_version {MODEL_VERSION}, got {attrs2['model_version']}"

    # Check epochs_trained
    assert "epochs_trained" in attrs2, "epochs_trained should be in attributes"
    assert attrs2["epochs_trained"] == 50, f"Expected epochs_trained 50, got {attrs2['epochs_trained']}"

    # Check power_today values (instantaneous power in kW)
    assert "power_today_now" in attrs2, "power_today_now should be in attributes"
    assert "power_today_h1" in attrs2, "power_today_h1 should be in attributes"
    assert "power_today_h8" in attrs2, "power_today_h8 should be in attributes"

    # power_today_now: delta from start (prev_value=0) to minute 0 (0.1 kWh) / 5 min * 60 = 1.2 kW
    expected_power_now = (0.1 - 0.0) / 5 * 60
    assert abs(attrs2["power_today_now"] - expected_power_now) < 0.01, f"Expected power_today_now {expected_power_now:.2f}, got {attrs2['power_today_now']}"

    # power_today_h1: delta from minute 55 to minute 60
    # We need to interpolate - predictions are sparse, so the actual delta will depend on what's in the dict
    # For minute 60, prev_value in the loop would be the value at minute 55 (or closest)
    # Since we don't have minute 55 in our test data, prev_value when reaching minute 60 will be from minute 5
    # So delta = (1.3 - 0.2) / 5 * 60 = 13.2 kW
    expected_power_h1 = (1.3 - 0.2) / 5 * 60
    assert abs(attrs2["power_today_h1"] - expected_power_h1) < 0.01, f"Expected power_today_h1 {expected_power_h1:.2f}, got {attrs2['power_today_h1']}"

    # power_today_h8: delta from minute 475 to minute 480
    # prev_value would be from minute 60, so delta = (9.7 - 1.3) / 5 * 60 = 100.8 kW
    expected_power_h8 = (9.7 - 1.3) / 5 * 60
    assert abs(attrs2["power_today_h8"] - expected_power_h8) < 0.01, f"Expected power_today_h8 {expected_power_h8:.2f}, got {attrs2['power_today_h8']}"

    # Check friendly_name
    assert attrs["friendly_name"] == "ML Load Forecast", "friendly_name should be 'ML Load Forecast'"
    assert attrs2["friendly_name"] == "ML Load Stats", "friendly_name should be 'ML Load Stats'"
    # Check state_class
    assert attrs2["state_class"] == "measurement", "state_class should be 'measurement'"

    # Check unit_of_measurement
    assert attrs2["unit_of_measurement"] == "kWh", "unit_of_measurement should be 'kWh'"

    # Check icon
    assert attrs["icon"] == "mdi:chart-line", "icon should be 'mdi:chart-line'"
    assert attrs2["icon"] == "mdi:chart-line", "icon should be 'mdi:chart-line'"

    print("    PASS: Entity published with correct attributes")

    # Test 2: Empty predictions
    mock_base.dashboard_calls = []
    component.current_predictions = {}
    component._publish_entity()

    assert len(mock_base.dashboard_calls) == 2, "dashboard_item should be called even with empty predictions"
    call = mock_base.dashboard_calls[0]
    call2 = mock_base.dashboard_calls[1]
    assert call2["state"] == 0, "State should be 0 with empty predictions"
    assert call["attributes"]["results"] == {}, "results should be empty dict"

    print("    PASS: Empty predictions handled correctly")

    # Test 3: the predictor hands back numpy values, and round() keeps them numpy. They must be published as plain
    # floats, as a numpy scalar in an entity attribute reaches the debug yaml as a pickled object.
    # Mutation check: dropping the float() conversions in _publish_entity fails this.
    mock_base.dashboard_calls = []
    component.load_minutes_now = np.float64(10.5)
    component.current_predictions = {0: np.float64(0.1), 5: np.float64(0.2), 60: np.float64(1.3), 480: np.float32(9.7), 1440: np.float64(28.9)}
    component._publish_entity()

    published = list(mock_base.dashboard_calls[0]["attributes"]["results"].values()) + [mock_base.dashboard_calls[1]["state"]]
    stats = mock_base.dashboard_calls[1]["attributes"]
    published += [stats[key] for key in ("load_today", "load_today_h1", "load_today_h8", "load_total", "power_today_now", "power_today_h1", "power_today_h8")]
    leaked = [value for value in published if type(value) is not float]
    assert not leaked, f"Expected every published value to be a plain float, got {[type(value).__name__ for value in leaked]}"
    assert abs(stats["load_today_h1"] - 11.8) < 0.01, f"Expected load_today_h1 11.8 from numpy predictions, got {stats['load_today_h1']}"

    print("    PASS: numpy predictions published as plain floats")

    print("  All _publish_entity tests passed!")


def _test_component_startup_fetch_days():
    """Test that the first fetch after loading the saved history only asks HA for the days since the save.

    The saved history is merged under the fresh fetch, so re-fetching the whole max-days window at
    every start repeats the sensor history request the saved file already holds. A saved history
    shorter than the window must still be topped up with a full fetch.
    """
    import asyncio
    from datetime import datetime, timedelta, timezone
    from load_ml_component import LoadMLComponent, PREDICTION_INTERVAL_SECONDS

    def run_async(coro):
        """Run a coroutine on the current or a fresh event loop."""
        try:
            loop = asyncio.get_event_loop()
        except RuntimeError:
            loop = asyncio.new_event_loop()
            asyncio.set_event_loop(loop)
        return loop.run_until_complete(coro)

    class MockBase:
        """Minimal PredBat stand-in that records the days asked of the load history."""

        def __init__(self):
            """Set up the mock at 2026-01-10 12:00."""
            self.prefix = "predbat"
            self.config_root = None
            self.now_utc = datetime(2026, 1, 10, 12, 0, 0, tzinfo=timezone.utc)
            self.midnight_utc = datetime(2026, 1, 10, 0, 0, 0, tzinfo=timezone.utc)
            self.minutes_now = 720
            self.local_tz = timezone.utc
            self.args = {}
            self.log_messages = []
            self.prediction_started = False
            self.fetch_days = []

        def log(self, msg):
            """Record a log message."""
            self.log_messages.append(msg)

        def get_arg(self, key, default=None, indirect=True, combine=False, attribute=None, index=None, domain=None, can_override=True, required_unit=None):
            """Return canned config values for the keys the component reads."""
            return {
                "load_today": ["sensor.load_today"],
                "load_power": None,
                "car_charging_energy": None,
                "load_scaling": 1.0,
                "car_charging_energy_scale": 1.0,
            }.get(key, default)

        def car_rate_capped(self, car_n, rate):
            """Pass-through: no car_charging_max_rate cap in this test."""
            return rate

        def get_state_wrapper(self, entity_id, default=None, attribute=None, refresh=False, required_unit=None, raw=False):
            """No temperature sensor."""
            return default

        def fetch_pv_forecast(self):
            """No PV forecast."""
            return {}, {}, {}

        def minute_data_import_export(self, days, now_utc, entity, scale=1.0, increment=False, smoothing=False, required_unit=None, pad=True, required=True):
            """No rates or other sensors."""
            return {}

        def minute_data_load(self, now_utc, entity, days, **kwargs):
            """Record the days asked for and return that many days of cumulative load."""
            if entity == "load_today":
                self.fetch_days.append(days)
            return {minute: (days * 24 * 60 - minute) * 0.02 for minute in range(0, int(days * 24 * 60), 5)}, days

    def fetched_days(saved_age_days, saved_hours_ago):
        """Run the first cycle with a saved history and return the days fetched from the load sensor and the component."""
        mock_base = MockBase()
        component = LoadMLComponent(mock_base, load_ml_enable=True, load_ml_max_days_history=28, load_ml_database_days=90)

        async def fake_load_database_history():
            """Stand in for the saved file: history of the given age, saved some hours ago."""
            component.database_history_loaded = True
            component.load_data = {minute: 0.1 for minute in range(0, int(saved_age_days * 24 * 60) + 1, 5)}
            component.load_data_age_days = saved_age_days
            component.last_data_fetch = mock_base.now_utc - timedelta(hours=saved_hours_ago)
            component.data_ready = True

        component.load_database_history = fake_load_database_history
        run_async(component.run(0, True))
        return mock_base.fetch_days, component

    # Saved 6 hours ago with the full window: only today and the overlap day are fetched
    days, component = fetched_days(saved_age_days=28, saved_hours_ago=6)
    assert days == [2], f"Expected a 2 day fetch on top of a full saved history, got {days}"
    assert component.load_data_age_days >= 28, f"The short fetch must keep the saved depth, got {component.load_data_age_days} days"

    # The short fetch is one-shot: the next refresh asks for the full window again
    component.initial_training_done = True
    component.last_train_time = component.base.now_utc
    component.base.now_utc = component.base.now_utc + timedelta(seconds=PREDICTION_INTERVAL_SECONDS)
    run_async(component.run(PREDICTION_INTERVAL_SECONDS, False))
    assert component.base.fetch_days == [2, 28], f"Expected the refresh after the first fetch to cover 28 days, got {component.base.fetch_days}"

    # Saved 3 days ago: the gap plus the overlap day
    days, component = fetched_days(saved_age_days=28, saved_hours_ago=72)
    assert days == [5], f"Expected a 5 day fetch for a history saved 3 days ago, got {days}"
    assert component.load_data_age_days >= 28, f"The short fetch must keep the saved depth, got {component.load_data_age_days} days"

    # Saved ahead of the clock (it went backwards across the restart): treated as just saved, never a negative or short window
    for hours_ahead in (1, 72):
        days, component = fetched_days(saved_age_days=28, saved_hours_ago=-hours_ahead)
        assert days == [2], f"Expected a 2 day fetch for a history saved {hours_ahead} hours in the future, got {days}"
        assert component.load_data_age_days >= 28, f"The short fetch must keep the saved depth, got {component.load_data_age_days} days"

    # Saved a long time ago: capped at the normal window
    days, _ = fetched_days(saved_age_days=28, saved_hours_ago=24 * 60)
    assert days == [28], f"Expected the fetch capped at 28 days, got {days}"

    # Saved history shorter than the window must still be backfilled by a full fetch
    days, _ = fetched_days(saved_age_days=5, saved_hours_ago=6)
    assert days == [28], f"Expected a full 28 day fetch to backfill a short saved history, got {days}"

    # No saved history: full fetch
    mock_base = MockBase()
    component = LoadMLComponent(mock_base, load_ml_enable=True, load_ml_max_days_history=28, load_ml_database_days=90)
    run_async(component.run(0, True))
    assert mock_base.fetch_days == [28], f"Expected a full 28 day fetch with no saved history, got {mock_base.fetch_days}"

    print("    PASS: First fetch after loading saved history covers only the missing days")


def _test_component_stale_midnight_baseline():
    """Test that a load baseline captured on a previous day is not carried into today's forecast.

    Reproduces the case where a long training run starts before local midnight and finishes
    after it: load_minutes_now still holds yesterday's full daily total while minutes_now has
    already reset, which used to add a whole day of load on top of every published value.
    """
    import asyncio
    from datetime import datetime, timezone
    from load_ml_component import LoadMLComponent
    from unittest.mock import MagicMock
    from const import PREDICT_STEP

    def run_async(coro):
        """Run a coroutine on the current or a fresh event loop."""
        try:
            loop = asyncio.get_event_loop()
        except RuntimeError:
            loop = asyncio.new_event_loop()
            asyncio.set_event_loop(loop)
        return loop.run_until_complete(coro)

    class MockBase:
        """Minimal PredBat stand-in positioned at 00:15, just after local midnight."""

        def __init__(self):
            """Set up the mock at 2026-01-02 00:15, 15 minutes into the new day."""
            self.prefix = "predbat"
            self.config_root = None
            self.now_utc = datetime(2026, 1, 2, 0, 15, 0, tzinfo=timezone.utc)
            self.midnight_utc = datetime(2026, 1, 2, 0, 0, 0, tzinfo=timezone.utc)
            self.minutes_now = 15
            self.local_tz = timezone.utc
            self.args = {}
            self.log_messages = []
            self.dashboard_calls = []

        def log(self, msg):
            """Record a log message."""
            self.log_messages.append(msg)

        def get_arg(self, key, default=None, indirect=True, combine=False, attribute=None, index=None, domain=None, can_override=True, required_unit=None):
            """Return canned config values for the keys the component reads."""
            return {
                "load_today": ["sensor.load_today"],
                "load_power": None,
                "car_charging_energy": None,
                "load_scaling": 1.0,
                "car_charging_energy_scale": 1.0,
            }.get(key, default)

    mock_base = MockBase()
    component = LoadMLComponent(mock_base, load_ml_enable=True)

    def mock_dashboard_item(entity_id, state, attributes, app):
        """Capture published entities."""
        mock_base.dashboard_calls.append({"entity_id": entity_id, "state": state, "attributes": attributes, "app": app})

    component.dashboard_item = mock_dashboard_item

    # Baseline snapshot taken at 23:50 the previous day, holding that whole day's total
    component.load_minutes_now = 24.9
    component.load_minutes_now_time = datetime(2026, 1, 1, 23, 50, 0, tzinfo=timezone.utc)
    # Per-step load history for the 15 minutes since midnight (0.05 kWh per 5 min = 0.15 kWh)
    component.load_data = {0: 0.05, 5: 0.05, 10: 0.05, 15: 0.05, 20: 0.05}

    component.current_predictions = {0: 0.05, 60: 0.6, 480: 5.0}
    component.predictor.validation_mae = 0.5
    component.predictor.get_model_age_hours = MagicMock(return_value=0.5)
    component.last_train_time = mock_base.now_utc
    component.load_data_age_days = 7.0
    component.model_status = "active"

    component._publish_entity()

    attrs2 = mock_base.dashboard_calls[1]["attributes"]

    # Baseline must be re-derived from the 15 minutes of load since midnight, not 24.9 kWh
    assert abs(attrs2["load_today"] - 0.15) < 0.01, f"Expected load_today 0.15 re-derived since midnight, got {attrs2['load_today']}"
    assert abs(attrs2["load_today_h1"] - 0.75) < 0.01, f"Expected load_today_h1 0.75 (0.6 + 0.15), got {attrs2['load_today_h1']}"
    assert abs(attrs2["load_today_h8"] - 5.15) < 0.01, f"Expected load_today_h8 5.15 (5.0 + 0.15), got {attrs2['load_today_h8']}"
    assert any("previous day" in msg for msg in mock_base.log_messages), "Stale baseline should be logged as a warning"

    print("    PASS: Stale pre-midnight baseline re-derived from load history")

    # Same-day snapshot must be used verbatim, no re-derivation
    mock_base.dashboard_calls = []
    component.load_minutes_now = 0.4
    component.load_minutes_now_time = datetime(2026, 1, 2, 0, 10, 0, tzinfo=timezone.utc)

    component._publish_entity()

    attrs2 = mock_base.dashboard_calls[1]["attributes"]
    assert abs(attrs2["load_today"] - 0.4) < 0.01, f"Expected load_today 0.4 from the snapshot, got {attrs2['load_today']}"
    assert abs(attrs2["load_today_h1"] - 1.0) < 0.01, f"Expected load_today_h1 1.0 (0.6 + 0.4), got {attrs2['load_today_h1']}"

    print("    PASS: Same-day baseline snapshot used unchanged")

    # A missing snapshot timestamp (e.g. loaded from an older state) keeps the old behaviour
    mock_base.dashboard_calls = []
    component.load_minutes_now_time = None

    component._publish_entity()

    attrs2 = mock_base.dashboard_calls[1]["attributes"]
    assert abs(attrs2["load_today"] - 0.4) < 0.01, f"Expected load_today 0.4 when no snapshot time is known, got {attrs2['load_today']}"

    print("    PASS: Missing snapshot timestamp falls back to the stored baseline")

    # The tick after a long training run must re-fetch, re-anchoring the baseline before predicting
    async def run_stale_refetch():
        """Drive run() through a training run that crosses midnight, then the tick that collects it."""
        fetch_times = []

        async def mock_fetch_load_data():
            """Return canned data and record when the fetch happened."""
            fetch_times.append(mock_base.now_utc)
            load_now = 24.9 if mock_base.now_utc.day == 1 else 0.15
            return {0: 0.05, 5: 0.05}, 7.0, load_now, {}, {}, {}, {}

        async def mock_do_training(is_initial):
            """Simulate a training run that takes 25 minutes and crosses midnight."""
            mock_base.now_utc = datetime(2026, 1, 2, 0, 15, 0, tzinfo=timezone.utc)
            mock_base.midnight_utc = datetime(2026, 1, 2, 0, 0, 0, tzinfo=timezone.utc)
            mock_base.minutes_now = 15
            component.last_train_time = mock_base.now_utc

        component._fetch_load_data = mock_fetch_load_data
        component._do_training = mock_do_training
        component._update_model_status = MagicMock()
        component.base.prediction_started = False
        component.load_ml_database_days = 0
        component.ml_min_days = 0
        component.initial_training_done = True
        component.model_valid = True
        component.data_ready = True
        component.last_train_time = datetime(2026, 1, 1, 21, 50, 0, tzinfo=timezone.utc)
        component.predictor.predict = MagicMock(return_value={0: 0.05, 60: 0.6, 480: 5.0})

        # Start the cycle at 23:50 the previous day, before training moves the clock
        mock_base.now_utc = datetime(2026, 1, 1, 23, 50, 0, tzinfo=timezone.utc)
        mock_base.midnight_utc = datetime(2026, 1, 1, 0, 0, 0, tzinfo=timezone.utc)
        mock_base.minutes_now = 1430
        mock_base.dashboard_calls = []

        await component.run(0, False)
        await component.training_task
        mock_base.dashboard_calls = []
        # Not a 30-minute boundary, so only the finished training run can make this tick fetch
        await component.run(60, False)

        assert len(fetch_times) == 2, f"Expected a second fetch after training, got {len(fetch_times)} fetches"
        assert fetch_times[1].day == 2, f"Second fetch should happen after midnight, got {fetch_times[1]}"
        assert component.load_minutes_now_time == mock_base.now_utc, "Baseline timestamp should be re-anchored to the post-training time"
        assert abs(component.load_minutes_now - 0.15) < 0.01, f"Expected re-fetched baseline 0.15, got {component.load_minutes_now}"

        attrs = mock_base.dashboard_calls[1]["attributes"]
        assert abs(attrs["load_today_h8"] - 5.15) < 0.01, f"Expected load_today_h8 5.15 after re-fetch, got {attrs['load_today_h8']}"

    run_async(run_stale_refetch())

    print("    PASS: Stale data re-fetched after training before predicting")

    assert PREDICT_STEP == 5, "Test assumes a 5 minute prediction step"

    print("  All midnight baseline tests passed!")


def _test_car_subtraction_direct():
    """Test car_subtraction method directly with all improved features.

    Tests:
    - Basic subtraction without gaps
    - Gap interpolation (linear)
    - Median smoothing to reduce noise
    - Adaptive matching (searches ±2 intervals)
    - No negative values in output
    - Edge cases (empty data, no overlap, large gaps)
    """
    from load_ml_component import LoadMLComponent
    from datetime import datetime, timezone
    import numpy as np

    # Create a minimal mock base for component initialization
    class MockBase:
        def __init__(self):
            self.prefix = "predbat"
            self.config_root = None
            self.now_utc = datetime.now(timezone.utc)
            self.midnight_utc = datetime.now(timezone.utc).replace(hour=0, minute=0, second=0, microsecond=0)
            self.minutes_now = (self.now_utc - self.midnight_utc).seconds // 60
            self.local_tz = timezone.utc
            self.args = {}
            self.log_messages = []

        def log(self, msg):
            self.log_messages.append(msg)

        def get_arg(self, key, default=None, indirect=True, combine=False, attribute=None, index=None, domain=None, can_override=True, required_unit=None):
            return {
                "load_today": ["sensor.load_today"],
                "car_charging_energy": ["sensor.car_charging"],
                "car_charging_hold": True,
                "car_charging_threshold": 6.0,
                "car_charging_energy_scale": 1.0,
                "car_charging_rate": 7.5,
            }.get(key, default)

    print("  Testing car_subtraction method directly:")

    mock_base = MockBase()
    component = LoadMLComponent(mock_base, load_ml_enable=True)

    # Test 1: Basic subtraction without gaps (perfect alignment)
    print("    Test 1: Basic subtraction (no gaps)...", end=" ")
    load_cumulative = {
        0: 10.0,  # Now
        5: 9.5,  # 5 min ago
        10: 9.0,  # 10 min ago
        15: 8.5,  # 15 min ago
        20: 8.0,  # 20 min ago
    }
    car_cumulative = {
        0: 2.0,  # Now
        5: 1.7,  # 5 min ago (delta 0.3)
        10: 1.4,  # 10 min ago (delta 0.3)
        15: 1.1,  # 15 min ago (delta 0.3)
        20: 0.8,  # 20 min ago (delta 0.3)
    }

    result = component.car_subtraction(load_cumulative, car_cumulative, step=5)

    # Verify basic properties
    assert result is not None, "Result should not be None"
    assert len(result) > 0, "Result should not be empty"

    # Verify no negative values
    for minute, value in result.items():
        assert value >= 0, f"Result at minute {minute} should be non-negative, got {value}"

    # Verify cumulative values increase going towards minute 0
    # Result is cumulative: minute 20 (oldest) should have lowest value, minute 0 (now) highest
    if 0 in result and 20 in result:
        assert result[0] > result[20], f"Cumulative should increase towards minute 0: result[0]={result[0]}, result[20]={result[20]}"

    # The total accumulated energy should be less than or equal to original load
    # Since we're subtracting car charging
    if 0 in result:
        assert result[0] <= load_cumulative[0], f"Result at minute 0 should not exceed original load: {result[0]} vs {load_cumulative[0]}"

    print("PASS")

    # Test 2: Gap interpolation
    print("    Test 2: Gap interpolation...", end=" ")
    load_cumulative = {
        0: 10.0,
        5: 9.5,
        10: 9.0,
        15: 8.5,
        20: 8.0,
        25: 7.5,
        30: 7.0,
    }
    car_cumulative_with_gaps = {
        0: 3.0,
        5: 2.5,
        # Missing 10, 15 (20-minute gap - should interpolate)
        20: 1.5,
        25: 1.0,
        30: 0.5,
    }

    result = component.car_subtraction(load_cumulative, car_cumulative_with_gaps, step=5, interpolate_gaps=True, max_gap_minutes=60)

    assert result is not None, "Result should not be None with gaps"
    assert len(result) > 0, "Result should not be empty with gaps"

    # Verify no negative values despite gaps
    for minute, value in result.items():
        assert value >= 0, f"Result at minute {minute} should be non-negative with gaps, got {value}"

    # Gap interpolation should smooth the subtraction rather than creating spikes
    # Verify result is reasonable (not NaN or infinity)
    for minute, value in result.items():
        assert not np.isnan(value), f"Result at minute {minute} should not be NaN"
        assert not np.isinf(value), f"Result at minute {minute} should not be infinite"

    print("PASS")

    # Test 3: Large gap (exceeds max_gap_minutes)
    print("    Test 3: Large gap handling...", end=" ")
    car_cumulative_large_gap = {
        0: 3.0,
        5: 2.5,
        # Missing 10-60 (55-minute gap - exceeds default 60 min, should NOT interpolate)
        65: 1.0,
        70: 0.5,
    }

    # max_gap_minutes=60 should NOT interpolate this 55-minute gap at minute boundaries
    # Actually the gap from minute 5 to 65 is 60 minutes which is exactly at the limit
    result = component.car_subtraction(load_cumulative, car_cumulative_large_gap, step=5, interpolate_gaps=True, max_gap_minutes=60)

    assert result is not None, "Result should not be None with large gap"
    # No assertion on specific behavior, just ensure it doesn't crash

    print("PASS")

    # Test 4: Smoothing reduces noise
    print("    Test 4: Smoothing effectiveness...", end=" ")
    load_cumulative = {i: 20.0 - i * 0.1 for i in range(0, 55, 5)}

    # Create noisy car data with spikes
    car_cumulative_noisy = {
        0: 5.0,
        5: 4.2,  # Delta 0.8
        10: 3.9,  # Delta 0.3 (spike down)
        15: 3.5,  # Delta 0.4
        20: 3.1,  # Delta 0.4
        25: 2.3,  # Delta 0.8 (spike up)
        30: 1.9,  # Delta 0.4
        35: 1.5,  # Delta 0.4
        40: 1.1,  # Delta 0.4
        45: 0.7,  # Delta 0.4
        50: 0.3,  # Delta 0.4
    }

    # Smoothing window of 3-5 should reduce impact of spikes
    result = component.car_subtraction(load_cumulative, car_cumulative_noisy, step=5, smoothing_window=3)

    assert result is not None, "Smoothing result should not be None"
    # Verify smoothing produces reasonable output (no extreme values)
    for minute, value in result.items():
        assert value >= 0, f"Smoothed result at minute {minute} should be non-negative"
        assert value < 25.0, f"Smoothed result at minute {minute} should be reasonable, got {value}"

    print("PASS")

    # Test 5: Adaptive matching (timing misalignment)
    print("    Test 5: Adaptive matching...", end=" ")
    load_cumulative = {
        0: 10.0,
        5: 9.0,  # Delta 1.0
        10: 8.0,  # Delta 1.0
        15: 7.0,  # Delta 1.0
        20: 6.0,  # Delta 1.0
    }

    # Car data offset by 2 intervals (10 minutes) - adaptive search should find it
    car_cumulative_offset = {
        10: 3.0,  # Aligns with load at minute 0 (2 intervals ahead)
        15: 2.5,  # Delta 0.5
        20: 2.0,  # Delta 0.5
        25: 1.5,  # Delta 0.5
        30: 1.0,  # Delta 0.5
    }

    # With search_window=2, should find car delta within ±2 intervals (±10 minutes)
    result = component.car_subtraction(load_cumulative, car_cumulative_offset, step=5)

    assert result is not None, "Adaptive matching result should not be None"
    assert len(result) > 0, "Adaptive matching should produce results"

    # Verify results are reasonable despite offset
    for minute, value in result.items():
        assert value >= 0, f"Adaptive result at minute {minute} should be non-negative"

    print("PASS")

    # Test 6: Edge case - empty car data
    print("    Test 6: Empty car data...", end=" ")
    result = component.car_subtraction(load_cumulative, {}, step=5)

    # Should return original load data when car is empty
    assert result == load_cumulative, "Should return original load when car is empty"

    print("PASS")

    # Test 7: Edge case - empty load data
    print("    Test 7: Empty load data...", end=" ")
    result = component.car_subtraction({}, car_cumulative, step=5)

    # Should return empty dict when load is empty
    assert result == {}, "Should return empty dict when load is empty"

    print("PASS")

    # Test 8: Car exceeds load (should not go negative)
    print("    Test 8: Car exceeds load protection...", end=" ")
    load_cumulative_small = {
        0: 2.0,
        5: 1.5,  # Delta 0.5
        10: 1.0,  # Delta 0.5
        15: 0.5,  # Delta 0.5
        20: 0.0,  # Delta 0.5
    }
    car_cumulative_large = {
        0: 5.0,
        5: 4.0,  # Delta 1.0 (exceeds load delta 0.5)
        10: 3.0,  # Delta 1.0
        15: 2.0,  # Delta 1.0
        20: 1.0,  # Delta 1.0
    }

    result = component.car_subtraction(load_cumulative_small, car_cumulative_large, step=5)

    assert result is not None, "Result should not be None when car exceeds load"

    # Critical: verify NO negative values
    for minute, value in result.items():
        assert value >= 0, f"Result at minute {minute} MUST be non-negative even when car exceeds load, got {value}"

    print("PASS")

    # Test 9: Different step sizes
    print("    Test 9: Different step size (30 min)...", end=" ")
    load_cumulative_30min = {
        0: 20.0,
        30: 17.0,
        60: 14.0,
        90: 11.0,
        120: 8.0,
    }
    car_cumulative_30min = {
        0: 6.0,
        30: 5.0,
        60: 4.0,
        90: 3.0,
        120: 2.0,
    }

    result = component.car_subtraction(load_cumulative_30min, car_cumulative_30min, step=30)

    assert result is not None, "Result should work with 30-min step"
    assert len(result) > 0, "Result should not be empty with 30-min step"

    # Verify subtraction works correctly with 30-min steps
    for minute, value in result.items():
        assert value >= 0, f"Result at minute {minute} should be non-negative with 30-min step"

    print("PASS")

    print("  All car_subtraction direct tests passed!")


def _test_component_init_predictor_sets_last_train_time():
    """Test that _init_predictor populates last_train_time from the model's embedded training_timestamp."""
    import tempfile
    from load_ml_component import LoadMLComponent

    class MockBase:
        """Minimal base required by ComponentBase and LoadMLComponent.initialize."""

        def __init__(self, config_root):
            self.prefix = "predbat"
            self.config_root = config_root
            self.now_utc = datetime.now(timezone.utc)
            self.midnight_utc = self.now_utc.replace(hour=0, minute=0, second=0, microsecond=0)
            self.minutes_now = (self.now_utc - self.midnight_utc).seconds // 60
            self.local_tz = timezone.utc
            self.args = {}
            self.log_messages = []

        def log(self, msg):
            self.log_messages.append(msg)

        def get_arg(self, key, default=None, indirect=True, combine=False, attribute=None, index=None, domain=None, can_override=True, required_unit=None):
            return {
                "load_today": ["sensor.load_today"],
                "load_power": None,
                "car_charging_energy": None,
                "load_scaling": 1.0,
                "car_charging_energy_scale": 1.0,
            }.get(key, default)

    with tempfile.TemporaryDirectory() as tmpdir:
        model_path = os.path.join(tmpdir, "predbat_ml_model.npz")
        np.random.seed(42)
        now_utc = datetime.now(timezone.utc)
        load_data = _create_synthetic_load_data(n_days=7, now_utc=now_utc)

        # --- Part 1: model with a known timestamp -> last_train_time set to that timestamp ---
        predictor = LoadPredictor(learning_rate=0.01)
        predictor.train(load_data, now_utc, is_initial=True, epochs=2, time_decay_days=7)
        known_timestamp = predictor.training_timestamp
        assert known_timestamp is not None, "Predictor should have training_timestamp after training"
        predictor.validation_mae = 0.1  # Force a passing validation score
        predictor.save(model_path)

        component = LoadMLComponent(MockBase(config_root=tmpdir), load_ml_enable=True)

        assert component.last_train_time is not None, "last_train_time should be set after loading a cached model"
        assert component.last_train_time == known_timestamp, "last_train_time should equal the model's embedded training_timestamp (not filesystem mtime); " "got {} expected {}".format(component.last_train_time, known_timestamp)
        assert component.model_valid is True, "Model should be marked valid"
        assert component.initial_training_done is True, "initial_training_done should be True"

        # --- Part 2: model with no timestamp -> last_train_time stays None (triggers retrain) ---
        predictor2 = LoadPredictor(learning_rate=0.01)
        predictor2.train(load_data, now_utc, is_initial=True, epochs=2, time_decay_days=7)
        predictor2.training_timestamp = None  # Simulate a pre-timestamp model
        predictor2.validation_mae = 0.1
        predictor2.save(model_path)

        component2 = LoadMLComponent(MockBase(config_root=tmpdir), load_ml_enable=True)

        assert component2.last_train_time is None, "last_train_time should remain None when model has no embedded timestamp (triggers safe retrain)"
        assert component2.model_valid is True, "Model without timestamp should still be considered valid by is_valid()"


def _test_nan_inf_robustness():
    """Test that LoadPredictor handles NaN, Inf, and None across all channels without producing NaN loss."""
    now_utc = datetime.now(timezone.utc)
    load_data = _create_synthetic_load_data(n_days=7, now_utc=now_utc)
    pv_data = _create_synthetic_pv_data(n_days=7, now_utc=now_utc)
    temp_data = _create_synthetic_temp_data(n_days=7, now_utc=now_utc)
    import_rates = {m: 25.0 for m in load_data}
    export_rates = {m: 15.0 for m in load_data}

    # Inject NaN, Inf, and None into a subset of minute keys
    load_with_nan = dict(load_data)
    load_with_nan[30] = float("nan")
    load_with_nan[60] = float("inf")
    load_with_nan[90] = None

    temp_with_nan = dict(temp_data)
    temp_with_nan[30] = float("nan")
    temp_with_nan[60] = float("-inf")

    pv_with_nan = dict(pv_data)
    pv_with_nan[30] = float("nan")

    import_rates_nan = dict(import_rates)
    import_rates_nan[30] = float("nan")

    predictor = LoadPredictor(learning_rate=0.001)
    val_mae = predictor.train(
        load_with_nan,
        now_utc,
        pv_minutes=pv_with_nan,
        temp_minutes=temp_with_nan,
        import_rates=import_rates_nan,
        export_rates=export_rates,
        is_initial=True,
        epochs=3,
    )

    assert val_mae is not None, "Training should produce a valid float val_mae even when NaN/Inf are in inputs"
    assert not np.isnan(val_mae), "val_mae must not be NaN"
    assert not np.isinf(val_mae), "val_mae must not be Inf"
    assert predictor.validation_bias is not None and not np.isnan(predictor.validation_bias), "validation_bias must not be NaN"

    # Test that _adam_update safely clamps +/-Inf weights and biases to finite values
    predictor._initialize_weights()
    predictor.weights[0][0, 0] = float("inf")
    predictor.weights[0][0, 1] = float("-inf")
    predictor.biases[0][0] = float("inf")
    w_grads = [np.zeros_like(w) for w in predictor.weights]
    b_grads = [np.zeros_like(b) for b in predictor.biases]
    predictor._adam_update(w_grads, b_grads)
    assert np.isfinite(predictor.weights[0]).all(), "Weights must be finite after _adam_update with Inf inputs"
    assert np.isfinite(predictor.biases[0]).all(), "Biases must be finite after _adam_update with Inf inputs"


def _test_database_zero_preservation():
    """Test that save_database_history and load_database_history preserve valid 0.0 entries across sparse, fully-populated, and dirty inputs."""
    import asyncio
    import tempfile
    from load_ml_component import LoadMLComponent

    class MockBase:
        """Minimal base for LoadMLComponent."""

        def __init__(self, config_root):
            """Initialize MockBase."""
            self.prefix = "predbat"
            self.config_root = config_root
            self.now_utc = datetime.now(timezone.utc)
            self.midnight_utc = self.now_utc.replace(hour=0, minute=0, second=0, microsecond=0)
            self.minutes_now = (self.now_utc - self.midnight_utc).seconds // 60
            self.local_tz = timezone.utc
            self.args = {}
            self.log_messages = []

        def log(self, msg):
            """Record log message."""
            self.log_messages.append(msg)

        def get_arg(self, key, default=None, indirect=True, combine=False, attribute=None, index=None, domain=None, can_override=True, required_unit=None):
            """Mock get_arg."""
            return {"load_today": ["sensor.load_today"]}.get(key, default)

    async def run_test():
        """Run async save and reload assertions."""
        with tempfile.TemporaryDirectory() as tmpdir:
            base = MockBase(config_root=tmpdir)
            component = LoadMLComponent(base, load_ml_enable=True)
            component.database_filepath = os.path.join(tmpdir, "predbat_ml_history.npz")
            component.load_ml_database_days = 1  # 288 5-min steps

            # Case 1: Fully-populated history (288 steps, no NaNs in saved array, containing explicit 0.0)
            test_load = {m: (0.0 if m % 30 == 0 else 0.25) for m in range(0, 1440, 5)}
            test_temp = {m: 0.0 for m in range(0, 1440, 5)}  # Freezing temperature everywhere (all 0.0)
            test_pv = {m: 0.0 for m in range(0, 1440, 5)}

            component.load_data = test_load
            component.temperature_data = test_temp
            component.pv_data = test_pv
            component.load_data_age_days = 1.0

            await component.save_database_history()

            # Verify saved array has zero NaNs (fully populated)
            with np.load(component.database_filepath, allow_pickle=False) as saved_npz:
                assert not np.isnan(saved_npz["load"]).any(), "Test array should have no NaNs to test nan_sentinel metadata flag"

            # Create a fresh component instance and load history
            component2 = LoadMLComponent(base, load_ml_enable=True)
            component2.database_filepath = os.path.join(tmpdir, "predbat_ml_history.npz")

            await component2.load_database_history()

            assert component2.load_data is not None, "load_data should be loaded"
            assert len(component2.load_data) == 288, f"Expected all 288 steps in load_data, got {len(component2.load_data)}"
            assert 0 in component2.load_data, "Minute 0 (value 0.0) must be preserved in fully populated load_data"
            assert component2.load_data[0] == 0.0, f"Minute 0 load should be 0.0, got {component2.load_data[0]}"
            assert component2.load_data[30] == 0.0, f"Minute 30 load should be 0.0, got {component2.load_data[30]}"
            assert len(component2.temperature_data) == 288, f"Expected all 288 steps in temperature_data, got {len(component2.temperature_data)}"
            assert 0 in component2.temperature_data, "Minute 0 (0.0°C) must be preserved in temperature_data"
            assert component2.temperature_data[0] == 0.0, f"Minute 0 temp should be 0.0, got {component2.temperature_data[0]}"

            # Case 2: Dirty / unparsable history entries (None, "unavailable", NaN, Inf)
            test_load_dirty = {0: 0.0, 5: 0.5, 10: None, 15: "unavailable", 20: float("nan"), 25: float("inf"), 30: 0.0}
            component.load_data = test_load_dirty
            component.temperature_data = {0: 10.0, 5: None, 10: "error"}
            component.pv_data = {0: float("nan"), 5: 1.5}
            component.database_filepath = os.path.join(tmpdir, "predbat_ml_history_dirty.npz")

            # Must complete cleanly without raising TypeError or ValueError
            await component.save_database_history()

            component3 = LoadMLComponent(base, load_ml_enable=True)
            component3.database_filepath = os.path.join(tmpdir, "predbat_ml_history_dirty.npz")
            await component3.load_database_history()

            assert component3.load_data is not None
            assert component3.load_data.get(0) == 0.0, "Valid 0.0 must be preserved"
            assert component3.load_data.get(5) == 0.5, "Valid 0.5 must be preserved"
            assert component3.load_data.get(30) == 0.0, "Valid 0.0 at minute 30 must be preserved"
            assert 10 not in component3.load_data, "None value must not be present in reconstructed dict"
            assert 15 not in component3.load_data, "String value must not be present in reconstructed dict"
            assert 20 not in component3.load_data, "NaN value must not be present in reconstructed dict"
            assert 25 not in component3.load_data, "Inf value must not be present in reconstructed dict"
            assert component3.temperature_data.get(0) == 10.0
            assert 5 not in component3.temperature_data
            assert 10 not in component3.temperature_data
            assert component3.pv_data.get(5) == 1.5
            assert 0 not in component3.pv_data

    asyncio.run(run_test())


def _test_database_iboost_prep_mismatch():
    """Test that a saved database is only reloaded when its iBoost subtraction matches the current config (GH#5825)."""
    import asyncio
    import json
    from load_ml_component import LoadMLComponent

    class MockBase:
        """Minimal base for LoadMLComponent with switchable iBoost subtraction."""

        def __init__(self, config_root, iboost_subtract):
            """Initialize MockBase."""
            self.prefix = "predbat"
            self.config_root = config_root
            self.now_utc = datetime.now(timezone.utc)
            self.midnight_utc = self.now_utc.replace(hour=0, minute=0, second=0, microsecond=0)
            self.minutes_now = (self.now_utc - self.midnight_utc).seconds // 60
            self.local_tz = timezone.utc
            self.args = {}
            self.log_messages = []
            self.iboost_subtract = iboost_subtract

        def log(self, msg):
            """Record log message."""
            self.log_messages.append(msg)

        def get_arg(self, key, default=None, indirect=True, combine=False, attribute=None, index=None, domain=None, can_override=True, required_unit=None):
            """Mock get_arg, with an iBoost sensor configured and the switch as given."""
            return {"load_today": ["sensor.load_today"], "iboost_energy_today": ["sensor.eddi_energy_today"], "iboost_energy_subtract": self.iboost_subtract}.get(key, default)

    async def save_and_reload(tmpdir, save_subtract, load_subtract, drop_flag=False):
        """Save a database with one iBoost setting, optionally strip the flag as a pre-fix file would lack it, and reload it with another."""
        filepath = os.path.join(tmpdir, "predbat_ml_history.npz")
        component = LoadMLComponent(MockBase(tmpdir, save_subtract), load_ml_enable=True)
        component.database_filepath = filepath
        component.load_ml_database_days = 1
        component.load_data = {m: 0.25 for m in range(0, 1440, 5)}
        component.load_data_age_days = 1.0
        await component.save_database_history()

        if drop_flag:
            with np.load(filepath, allow_pickle=False) as saved:
                arrays = {key: saved[key] for key in saved.files}
            metadata = json.loads(str(arrays["metadata_json"]))
            metadata.pop("iboost_subtracted")
            arrays["metadata_json"] = np.array(json.dumps(metadata))
            np.savez_compressed(filepath, **arrays)

        base = MockBase(tmpdir, load_subtract)
        component2 = LoadMLComponent(base, load_ml_enable=True)
        component2.database_filepath = filepath
        await component2.load_database_history()
        return component2, base

    async def run_test():
        """Run the matching, mismatching and pre-fix database cases."""
        with tempfile.TemporaryDirectory() as tmpdir:
            component, base = await save_and_reload(tmpdir, True, True)
            assert component.load_data and len(component.load_data) == 288, f"Matching iBoost prep should reload all 288 steps, got {len(component.load_data or {})}"

            component, base = await save_and_reload(tmpdir, False, False)
            assert component.load_data and len(component.load_data) == 288, f"Matching (off) iBoost prep should reload all 288 steps, got {len(component.load_data or {})}"

            component, base = await save_and_reload(tmpdir, False, True)
            assert not component.load_data, "Database saved without iBoost subtraction must be discarded once subtraction is on"
            assert any("iBoost subtraction mismatch" in msg for msg in base.log_messages), f"Expected a mismatch warning, got {base.log_messages}"

            component, base = await save_and_reload(tmpdir, True, False)
            assert not component.load_data, "Database saved with iBoost subtraction must be discarded once subtraction is off"

            component, base = await save_and_reload(tmpdir, True, True, drop_flag=True)
            assert not component.load_data, "A pre-fix database (no iboost_subtracted flag) must be discarded when subtraction is on"

            component, base = await save_and_reload(tmpdir, True, False, drop_flag=True)
            assert component.load_data and len(component.load_data) == 288, "A pre-fix database must still reload when no iBoost subtraction applies"

    asyncio.run(run_test())


def _test_curriculum_90day_intermediate_passes():
    """Test train_curriculum with 90 days of history and 8 intermediate passes."""
    now_utc = datetime.now(timezone.utc)
    load_data = _create_synthetic_load_data(n_days=90, now_utc=now_utc)
    pv_data = _create_synthetic_pv_data(n_days=28, now_utc=now_utc)  # Only 28 days of PV history
    temp_data = _create_synthetic_temp_data(n_days=28, now_utc=now_utc)

    predictor = LoadPredictor(learning_rate=0.001)
    val_mae = predictor.train_curriculum(
        load_data,
        now_utc,
        pv_minutes=pv_data,
        temp_minutes=temp_data,
        epochs=1,
        time_decay_days=30,
        validation_holdout_hours=48,
        patience=2,
        curriculum_window_days=7,
        curriculum_step_days=5,
        max_intermediate_passes=8,
    )

    assert val_mae is not None, "90-day curriculum training should succeed"
    assert not np.isnan(val_mae), "val_mae must not be NaN"
    assert predictor.model_initialized, "Model must be initialized after curriculum training"


def _test_training_progress_callback():
    """Test that a long training run can report liveness through progress_callback.

    Without this the component only marks itself successful once the whole curriculum returns.
    Real runs measured 63-90 minutes against a 60 minute liveness window in components.is_alive(),
    so a perfectly healthy trainer was reported dead - and the dashboard showed "(unhealthy)" -
    for the tail of every retrain.
    """
    from load_predictor import LoadPredictor

    now_utc = datetime.now(timezone.utc)
    np.random.seed(42)
    load_data = _create_synthetic_load_data(n_days=7, now_utc=now_utc)

    # A plain train() pulses once per epoch
    calls = []
    predictor = LoadPredictor(learning_rate=0.01)
    predictor.train(load_data, now_utc, epochs=3, patience=3, progress_callback=lambda: calls.append(1))
    assert len(calls) == 3, f"expected one callback per epoch (3), got {len(calls)}"

    # Omitting it must stay valid - every existing caller relies on that
    predictor_none = LoadPredictor(learning_rate=0.01)
    predictor_none.train(load_data, now_utc, epochs=2, patience=3)

    # Curriculum threads it through every pass, so the pulse never stops for a whole pass
    load_data_28 = _create_synthetic_load_data(n_days=28, now_utc=now_utc)
    curriculum_calls = []
    predictor_c = LoadPredictor(learning_rate=0.01)
    val_mae = predictor_c.train_curriculum(
        load_data_28,
        now_utc,
        epochs=3,
        patience=3,
        curriculum_window_days=7,
        curriculum_step_days=7,
        progress_callback=lambda: curriculum_calls.append(1),
    )
    assert val_mae is not None, "curriculum training should still succeed with a progress callback"
    # 28 days at window 7 step 7 gives 3 intermediate passes plus the final one, 3 epochs each
    assert len(curriculum_calls) >= 6, f"expected the callback to fire across multiple passes, got {len(curriculum_calls)}"

    # A callback that raises must not abort an hour of training
    raised = []

    def bad_callback():
        raised.append(1)
        raise RuntimeError("callback blew up")

    predictor_bad = LoadPredictor(learning_rate=0.01)
    val_mae_bad = predictor_bad.train(load_data, now_utc, epochs=3, patience=3, progress_callback=bad_callback)
    assert len(raised) == 3, f"a raising callback should still be called every epoch, got {len(raised)}"
    assert val_mae_bad is not None, "training must survive a callback that raises"

    return True


class _SelfCloningFake:
    """Base for fake predictors: clone() hands back the fake itself, so a test sees the calls _do_training makes."""

    def clone(self):
        """Return this fake, standing in for the independent copy a real predictor would return."""
        return self


def _make_training_component(predictor, now_utc):
    """Build a bare LoadMLComponent wired up with just the attributes _do_training reads."""
    import asyncio

    from load_ml_component import LoadMLComponent

    class FakeBase:
        """Minimal stand-in for the PredBat instance the component reads through."""

        def __init__(self):
            """Expose only what _do_training touches."""
            self.now_utc = now_utc
            self.fatal_error = False

        def log(self, msg, **kwargs):
            """Swallow component logging."""
            return None

    component = LoadMLComponent.__new__(LoadMLComponent)
    component.base = FakeBase()
    component.log = component.base.log
    component.api_stop = False
    component.last_success_timestamp = None
    component.predictor = predictor
    component.data_lock = asyncio.Lock()
    component.load_data = {1: 0.1}
    component.load_data_age_days = 10
    component.pv_data = None
    component.temperature_data = None
    component.import_rates_data = None
    component.export_rates_data = None
    component.ml_epochs_initial = 3
    component.ml_epochs_update = 3
    component.ml_retrain_interval_seconds = 2 * 60 * 60
    component.ml_time_decay_days = 30
    component.ml_validation_holdout_hours = 48
    component.ml_patience_initial = 3
    component.ml_patience_update = 3
    component.ml_curriculum_max_passes = 4
    component.ml_curriculum_window_days = 7
    component.ml_curriculum_step_days = 1
    component.ml_validation_threshold = 2.0
    component.model_filepath = None
    component.model_valid = False
    component.model_status = "not_initialized"
    component.last_train_time = None
    component.initial_training_done = False
    component.run_timeout = 2 * 60 * 60
    component.load_ml_calculating = False
    component.training_running = False
    component.training_cancelled = False
    component.training_task = None
    component.training_started_monotonic = None
    component.training_progress_monotonic = None
    component.training_stalled = False
    component.training_slow_warned = False
    component.training_retry_after = None
    return component


def _test_component_records_training_progress():
    """_do_training must hand the trainer the component's own progress recorder.

    _watch_training judges an in-flight run on how recently an epoch completed, so a run whose
    epochs go unreported reads as stalled and is abandoned. Driven through the real _do_training
    rather than by calling train_curriculum directly - a test that passes the callback itself proves
    only that the test passes it, and would keep passing if load_ml_component stopped wiring it up.
    """
    import asyncio

    now_utc = datetime.now(timezone.utc)
    recorded = {}

    class FakePredictor(_SelfCloningFake):
        """Captures the kwargs the component passes, and pulses the callback like a real run."""

        def train_curriculum(self, *args, **kwargs):
            """Record every call's progress callback and fire it once, as an epoch would.

            Every call, not just the last: with is_initial the component runs the initial curriculum
            and then a fine-tune pass, so keeping only the most recent kwargs would let an unwired
            first call hide behind a correctly wired second one.
            """
            callback = kwargs.get("progress_callback")
            recorded.setdefault("calls", []).append(callback)
            if callback:
                callback()
            return 0.05

    component = _make_training_component(FakePredictor(), now_utc)

    # Both paths, because _do_training sizes the initial curriculum and the fine-tune differently,
    # and wiring only one of them up leaves the other able to blow past the liveness window unnoticed
    for is_initial in (False, True):
        recorded.clear()
        component.training_progress_monotonic = None
        asyncio.run(component._do_training(is_initial=is_initial))

        calls = recorded.get("calls", [])
        assert len(calls) == 1, f"is_initial={is_initial}: expected exactly 1 train_curriculum call, got {len(calls)}"
        for n, callback in enumerate(calls):
            assert callback is not None, f"_do_training(is_initial={is_initial}) call {n + 1} must pass a progress_callback to train_curriculum"
            assert callback == component._training_progress, f"is_initial={is_initial} call {n + 1}: the callback must be the component's own _training_progress, not some other hook"
        assert component.training_progress_monotonic is not None, f"is_initial={is_initial}: firing the callback must record progress, or _watch_training flags a working run as stalled"

    return True


def _test_component_training_does_not_block_event_loop():
    """_do_training must leave the component's event loop free while training runs (#5075).

    train_curriculum() is synchronous and minutes long, so calling it straight from the coroutine
    pins the loop for the whole run: api_stop goes unnoticed and the run_timeout watchdog can never
    fire. The handshake here is deterministic rather than timed - the fake trainer blocks until a
    task scheduled on the loop releases it - so a loop that cannot run at all fails on the timeout
    instead of on a stopwatch.
    """
    import asyncio
    import threading

    now_utc = datetime.now(timezone.utc)
    # Two round trips, each gated on the trainer having reached that point. A single one-shot event
    # released unconditionally would pass spuriously: any earlier await in _do_training that happens
    # to yield once sets it before the trainer is entered, after which a regression back to a
    # synchronous loop-pinning call still finds it set. Each of these is only set by a loop task
    # that ran *after* the trainer said it was inside the call.
    trainer_reached = [threading.Event(), threading.Event()]
    loop_released = [threading.Event(), threading.Event()]
    observed = {}

    class BlockingPredictor(_SelfCloningFake):
        """Blocks inside training the way a real curriculum pass does."""

        def train_curriculum(self, *args, **kwargs):
            """Hand control to the loop twice from inside the 'run', then finish it."""
            released = []
            for round_index in range(2):
                trainer_reached[round_index].set()
                released.append(loop_released[round_index].wait(timeout=10.0))
            observed["loop_ran_during_training"] = all(released)
            return 0.05

    component = _make_training_component(BlockingPredictor(), now_utc)

    async def scenario():
        """Queue a loop task, train, and see whether the task ever got a chance to run."""

        async def releaser():
            """Answer each of the trainer's handshakes, giving up rather than spinning forever."""
            for round_index in range(2):
                for _ in range(200000):
                    if trainer_reached[round_index].is_set():
                        break
                    await asyncio.sleep(0)
                else:
                    observed["gave_up_on_round"] = round_index
                    return
                loop_released[round_index].set()
            observed["loop_answered_both_rounds"] = True

        task = asyncio.create_task(releaser())
        await component._do_training(is_initial=False)
        await task

    asyncio.run(scenario())

    assert observed.get("loop_ran_during_training") is True, "the event loop made no progress while training ran - training is still running on the loop, so a shutdown landing mid-training cannot be answered"
    assert observed.get("loop_answered_both_rounds") is True, "a loop task did not run between the trainer's two handshakes, so the loop is not being serviced for the duration of the training call"

    return True


def _test_component_training_abandons_run_on_stop():
    """_do_training must let a stopping component abandon an in-flight training run (#5075).

    Freeing the loop is not enough on its own: the component's thread only exits once run() returns,
    so a curriculum that cannot be interrupted still holds the shutdown for as long as it takes to
    finish. The component has to hand the trainer a stop hook that tracks api_stop, and must read the
    resulting None as an abandoned run rather than a failed one - a partial model must not be saved
    or published, and must not stamp last_train_time and so suppress the next real run.
    """
    import asyncio

    now_utc = datetime.now(timezone.utc)
    observed = {}

    class StoppablePredictor(_SelfCloningFake):
        """Polls the stop hook the way a real pass does, and abandons the run once it trips."""

        def train_curriculum(self, *args, **kwargs):
            """Record the hook's answer either side of the component being asked to stop."""
            stop_callback = kwargs.get("stop_callback")
            observed["hook"] = stop_callback
            if stop_callback is None:
                return 0.05
            observed["before_stop"] = stop_callback()
            component.api_stop = True
            observed["after_stop"] = stop_callback()
            return None if observed["after_stop"] else 0.05

    component = _make_training_component(StoppablePredictor(), now_utc)
    asyncio.run(component._do_training(is_initial=False))

    assert observed.get("hook") is not None, "_do_training must pass a stop_callback to train_curriculum, or an in-flight run cannot be abandoned on shutdown"
    assert observed.get("before_stop") is False, "the stop hook must report False while the component is still running"
    assert observed.get("after_stop") is True, "the stop hook must report True once api_stop is set, so the run abandons itself"
    assert component.model_valid is False, "an abandoned run must not be published as a valid model"
    assert component.initial_training_done is False, "an abandoned run must not count as a completed training"
    assert component.last_train_time is None, "an abandoned run must not stamp last_train_time, or the retrain interval skips the next real run"

    return True


def _test_clone_is_independent():
    """Training a clone must leave the original model exactly as it was.

    The component trains a clone so the live model keeps serving, whole, while a run is in flight
    and survives an abandoned, failed or raising run untouched. That only holds if no array is
    shared: _adam_update changes the weights and moments in place, so a shallow copy would train
    the live model too.
    """
    now_utc = datetime.now(timezone.utc)
    np.random.seed(11)
    load_data = _create_synthetic_load_data(n_days=7, now_utc=now_utc)

    predictor = LoadPredictor(learning_rate=0.01)
    assert predictor.train(load_data, now_utc, epochs=2, patience=3) is not None, "the baseline run must succeed so there is a model to clone"
    before = {field: copy.deepcopy(getattr(predictor, field)) for field in LoadPredictor.TRAINING_STATE_FIELDS}

    trainee = predictor.clone()
    assert trainee is not predictor, "clone() must return a new object"
    assert trainee.log == predictor.log, "the clone must log through the same function"
    assert trainee.adam_buffers is not predictor.adam_buffers, "the clone must not share the optimiser's scratch-buffer dict"
    other_data = {minute: value * 3.0 for minute, value in load_data.items()}
    assert trainee.train(other_data, now_utc, is_initial=False, epochs=2, patience=3) is not None, "the clone must be trainable"
    # train() frees its own scratch buffers when it ends; a shared dict would leave the clone's
    # buffers behind on the live model, which an abandoned or failed run never releases
    assert predictor.adam_buffers == {}, "training the clone left {} optimiser scratch buffers on the original".format(len(predictor.adam_buffers))

    for field, original in before.items():
        current = getattr(predictor, field)
        if isinstance(original, list):
            for n, (now_value, then_value) in enumerate(zip(current, original)):
                assert np.array_equal(now_value, then_value), f"training the clone changed the original's {field}[{n}]"
        elif isinstance(original, np.ndarray):
            assert np.array_equal(current, original), f"training the clone changed the original's {field}"
        else:
            assert current == original, f"training the clone changed the original's {field}: {original} -> {current}"
    assert not all(np.array_equal(a, b) for a, b in zip(trainee.weights, predictor.weights)), "the clone's weights should have moved during its own training"

    # Between trainings the component releases the live model's training state (float16 weights,
    # no moments). A clone of it must reload the full state from the model file to train, and
    # leave the live model released and its prediction weights untouched.
    with tempfile.TemporaryDirectory() as folder:
        assert predictor.save(os.path.join(folder, "model.npz")), "the baseline model must save"
        assert predictor.release_training_state(), "a saved model must release its training state"
        released_weights = [w.copy() for w in predictor.weights]
        trainee = predictor.clone()
        assert trainee.train(other_data, now_utc, is_initial=False, epochs=2, patience=3) is not None, "a clone of a released model must be trainable"
        assert not trainee.training_state_released, "training must have restored the clone's full state"
        assert predictor.training_state_released, "training the clone must leave the live model released"
        assert predictor.m_weights is None, "training the clone must not give the live model back its moments"
        for n, (now_value, then_value) in enumerate(zip(predictor.weights, released_weights)):
            assert now_value.dtype == then_value.dtype and np.array_equal(now_value, then_value), f"training the clone changed the live model's released weights[{n}]"

    return True


def _test_component_training_swaps_in_clone_only_on_success():
    """_do_training must replace the live predictor only with a clone whose run succeeded.

    An abandoned run must leave the live model as it was - same object, same weights - rather than
    part-trained, and so must a run that raises. A successful run must swap the trained clone in.
    """
    import asyncio

    now_utc = datetime.now(timezone.utc)
    np.random.seed(13)
    load_data = _create_synthetic_load_data(n_days=7, now_utc=now_utc)

    live = LoadPredictor(learning_rate=0.01)
    assert live.train(load_data, now_utc, epochs=2, patience=3) is not None, "the baseline run must succeed so there is a live model"
    live_weights = [w.copy() for w in live.weights]

    component = _make_training_component(live, now_utc)
    component.load_data = load_data
    component.load_data_age_days = 7
    component.ml_epochs_update = 3
    logged = []
    component.log = logged.append

    # Abandoned: a stop lands after the first epoch
    def stop_after_first_epoch():
        """Stand in for a shutdown arriving mid-run."""
        component.api_stop = True

    component._training_progress = stop_after_first_epoch
    asyncio.run(component._do_training(is_initial=False))
    assert component.predictor is live, "an abandoned run must not swap its part-trained clone in"
    for n, (now_value, then_value) in enumerate(zip(live.weights, live_weights)):
        assert np.array_equal(now_value, then_value), f"an abandoned run must leave the live model's layer {n} weights untouched"
    assert component.last_train_time is None, "an abandoned run must not stamp last_train_time"

    # Raising: the trainee fails part way, after the live model has been cloned
    class RaisingTrainee:
        """A clone whose training blows up."""

        def train_curriculum(self, *args, **kwargs):
            """Fail the way a NumPy error mid-epoch would."""
            raise FloatingPointError("simulated failure mid-epoch")

    class RaisingPredictor:
        """A live model whose clone fails to train."""

        def clone(self):
            """Hand back a trainee that raises."""
            return RaisingTrainee()

    raising_live = RaisingPredictor()
    component.predictor = raising_live
    component.api_stop = False
    asyncio.run(component._do_training(is_initial=False))
    assert component.predictor is raising_live, "a run that raises must not replace the live model"
    assert any("Training exception" in msg for msg in logged), "a raising run must be logged as an exception"

    # Successful: the trained clone replaces the live model, which itself was never touched
    component.predictor = live
    component._training_progress = lambda: None
    asyncio.run(component._do_training(is_initial=False))
    assert component.predictor is not live, "a successful run must swap its trained clone in"
    assert component.last_train_time is not None, "a successful run must stamp last_train_time"
    for n, (now_value, then_value) in enumerate(zip(live.weights, live_weights)):
        assert np.array_equal(now_value, then_value), f"training must never touch the live model's layer {n} weights, only its clone's"

    return True


def _test_untrained_model_is_not_valid():
    """A model whose weights exist but which has never completed a training must not read as active.

    _initialize_weights() sets model_initialized before the first epoch, so an initial run abandoned
    part-way leaves random He-initialised weights behind. model_trained is the separate signal that
    a training actually landed - kept apart from training_timestamp, which a model saved before
    timestamps were stored legitimately lacks while still being a properly trained model.
    """
    predictor = LoadPredictor(learning_rate=0.01)
    predictor.model_initialized = True
    predictor.weights = [np.zeros((1, 1), dtype=np.float32)]
    predictor.training_timestamp = None
    predictor.validation_mae = None

    assert predictor.is_valid(validation_threshold=2.0, max_age_hours=48) == (False, "not_trained"), "a model that has never completed a training must not be published as valid"

    # A legacy saved model has no timestamp but has been trained, and must keep serving forecasts
    predictor.model_trained = True
    assert predictor.is_valid(validation_threshold=2.0, max_age_hours=48) == (True, None), "a trained model without an embedded timestamp must still be valid"

    return True


def _make_run_component(predictor, now_utc):
    """Build a training component that run() can drive to the point of launching a fine-tune.

    The fetch, model status, prediction and publish steps are stubbed to record that they ran, so a
    test can tell which of them a tick did.
    """
    component = _make_training_component(predictor, now_utc)
    component.base.midnight_utc = now_utc
    component.base.prediction_started = False
    component.ml_enable = True
    component.database_history_loaded = True
    component.load_ml_database_days = 0
    component.data_ready = True
    component.ml_min_days = 1
    component.initial_training_done = True
    component.touched = []
    component.logged = []
    component.log = component.logged.append

    async def fake_fetch(*args, **kwargs):
        """Record a fetch."""
        component.touched.append("fetch")

    component._do_fetch = fake_fetch
    component._update_model_status = lambda *args, **kwargs: component.touched.append("status")
    component._get_predictions = lambda *args, **kwargs: component.touched.append("predict")
    component._publish_entity = lambda *args, **kwargs: component.touched.append("publish")
    return component


async def _wait_for_event(event, timeout=10.0):
    """Yield to the loop until a threading.Event is set or the timeout passes; return whether it was set."""
    import asyncio
    import time

    deadline = time.monotonic() + timeout
    while not event.is_set() and time.monotonic() < deadline:
        await asyncio.sleep(0.01)
    return event.is_set()


def _test_component_training_runs_in_background():
    """run() must launch training as a background task and keep predicting while it runs.

    Awaiting the run would put it under run()'s run_timeout, and the watchdog would cancel - and so
    throw away - any curriculum longer than that, which a first run on slow hardware can
    legitimately be, so that model would never exist. Because the run trains a clone, ticks in the
    meantime keep refreshing the forecast from the live model; they must just not start a second
    run. Once it finishes, the next tick must publish from fresh data.
    """
    import asyncio
    import threading
    from load_ml_component import PREDICTION_INTERVAL_SECONDS

    now_utc = datetime.now(timezone.utc)
    entered = threading.Event()
    release = threading.Event()
    observed = {"calls": 0}

    class BlockingPredictor(_SelfCloningFake):
        """Stays 'in training' until the test releases it."""

        def train_curriculum(self, *args, **kwargs):
            """Block until released, then report a successful run."""
            observed["calls"] += 1
            entered.set()
            observed["released"] = release.wait(timeout=10.0)
            return 0.05

    component = _make_run_component(BlockingPredictor(), now_utc)

    async def scenario():
        """Launch, tick while training, finish, then tick again."""
        observed["launch_result"] = await component.run(PREDICTION_INTERVAL_SECONDS, first=False)
        observed["launch_touched"] = list(component.touched)
        observed["entered"] = await _wait_for_event(entered)
        observed["status_while_training"] = component.training_status()

        component.touched.clear()
        observed["busy_result"] = await component.run(PREDICTION_INTERVAL_SECONDS, first=False)
        observed["busy_touched"] = list(component.touched)

        release.set()
        await component.training_task

        component.touched.clear()
        observed["after_result"] = await component.run(60, first=False)
        observed["after_touched"] = list(component.touched)

    asyncio.run(scenario())

    full_cycle = ["fetch", "status", "predict", "publish"]
    assert observed["launch_result"] is True, "the tick that launches training must succeed"
    assert observed["entered"], "the training run must start in the background after run() returns"
    assert observed["launch_touched"] == full_cycle, f"the launching tick must still predict and publish, got {observed['launch_touched']}"
    assert observed["status_while_training"] == "training", f"training_status must report the run in flight, got {observed['status_while_training']}"
    assert observed["busy_result"] is True, "a tick during training must succeed"
    assert observed["busy_touched"] == full_cycle, f"a 30-minute tick during training must keep refreshing the forecast from the live model, got {observed['busy_touched']}"
    assert observed["calls"] == 1, f"a tick during training must not start a second run, got {observed['calls']} runs"
    assert observed.get("released") is True, "the trainer must have been released by the test, not timed out"
    assert component.last_train_time is not None, "the background run must record its completion"
    assert observed["after_result"] is True, "the tick after training must succeed"
    assert observed["after_touched"] == full_cycle, f"the tick after training must re-fetch and publish the new model even off the 30-minute boundary, got {observed['after_touched']}"
    assert component.training_task is None and component.training_status() == "idle", "the finished task must be collected"

    return True


def _test_component_initial_training_is_published():
    """Ticks during a first training run must keep the stats sensor current, with no model yet.

    There is nothing to predict with until the first run lands, so these ticks skip the prediction
    cycle - but a first run on slow hardware is exactly the long one whose progress, or stall, the
    sensor is there to show, so they must still publish on the usual 30-minute cycle, and the
    component must stay alive.
    """
    import asyncio
    import threading
    from load_ml_component import PREDICTION_INTERVAL_SECONDS

    now_utc = datetime.now(timezone.utc)
    release = threading.Event()

    class BlockingPredictor(_SelfCloningFake):
        """Stays 'in training' until the test releases it."""

        model_initialized = False

        def train_curriculum(self, *args, **kwargs):
            """Block until released."""
            release.wait(timeout=10.0)
            return None

    component = _make_run_component(BlockingPredictor(), now_utc)
    component.initial_training_done = False
    observed = {}

    async def scenario():
        """Launch the first run, then tick on and off the 30-minute boundary."""
        await component.run(PREDICTION_INTERVAL_SECONDS, first=False)
        component.touched.clear()
        component.last_success_timestamp = None
        await component.run(PREDICTION_INTERVAL_SECONDS, first=False)
        observed["boundary"] = list(component.touched)
        observed["alive"] = component.last_success_timestamp is not None
        component.touched.clear()
        await component.run(60, first=False)
        observed["off_boundary"] = list(component.touched)
        release.set()
        await component.training_task

    asyncio.run(scenario())

    assert observed["boundary"] == ["fetch", "status", "publish"], f"a 30-minute tick during the first run must publish its status without predicting, got {observed['boundary']}"
    assert observed["alive"], "a tick during the first run must keep the component alive"
    assert observed["off_boundary"] == [], f"ticks between 30-minute boundaries must not publish, got {observed['off_boundary']}"

    return True


def _test_component_training_stall_and_slow_run():
    """An in-flight run is judged on progress: a slow one is logged once, a stalled one abandoned.

    No run_timeout covers the background run, so this is the only thing that notices one stuck
    inside the trainer. A stall must be logged as an error, ask the thread to abandon, and show on
    the stats sensor until the run actually ends.
    """
    import asyncio
    import time
    from load_ml_component import TRAINING_STALL_SECONDS, TRAINING_SLOW_WARN_SECONDS

    now_utc = datetime.now(timezone.utc)
    component = _make_run_component(_SelfCloningFake(), now_utc)
    component.last_train_time = now_utc  # No fine-tune due, so the ticks below only watch
    component.training_running = True  # The worker thread is inside the trainer
    now_monotonic = time.monotonic()

    # Slow but progressing: past the warning threshold, last epoch a few minutes ago
    component.training_started_monotonic = now_monotonic - TRAINING_SLOW_WARN_SECONDS - 60
    component.training_progress_monotonic = now_monotonic - 5 * 60
    for _ in range(2):
        assert asyncio.run(component.run(60, first=False)) is True, "a tick during a slow run is not an error"
    slow_warnings = [msg for msg in component.logged if "still progressing" in msg]
    assert len(slow_warnings) == 1, f"a slow run must be logged exactly once, got {slow_warnings}"
    assert component.training_stalled is False and component.training_cancelled is False, "a run that is still progressing must be left to finish"

    # Stalled: no epoch for longer than the stall window
    component.training_progress_monotonic = now_monotonic - TRAINING_STALL_SECONDS - 60
    component.touched.clear()
    for _ in range(2):
        assert asyncio.run(component.run(60, first=False)) is True, "a tick during a stalled run is not itself an error"
    stall_errors = [msg for msg in component.logged if msg.startswith("Error:") and "no progress" in msg]
    assert len(stall_errors) == 1, f"a stall must be logged as an error exactly once, got {stall_errors}"
    assert component.training_stalled is True, "a run with no progress for the stall window must be flagged"
    assert component.training_stop_requested() is True, "the trainer's stop hook must answer True once the run is stalled"
    assert component.training_status() == "stalled", "the stats sensor must show the stall"
    assert component.touched.count("publish") == 1, f"the stall must be published straight away, once, even off the 30-minute boundary, got {component.touched}"

    # The stuck thread finally gets out: the tick that collects its task clears the flag
    async def thread_exits():
        """Finish the run's task and tick."""
        component.training_running = False
        component.training_task = asyncio.get_running_loop().create_future()
        component.training_task.set_result(None)
        return await component.run(60, first=False)

    assert asyncio.run(thread_exits()) is True, "the tick that collects a stalled run must succeed"
    assert component.training_stalled is False and component.training_status() == "idle", "once the stalled run has ended the sensor must stop reporting a stall"

    return True


def _test_component_training_retry_backoff():
    """A failed run must be retried after TRAINING_RETRY_SECONDS, not relaunched on the next tick.

    Now that a run's failure returns straight to a free loop, a run that fails every time - or one
    abandoned for stalling - would otherwise be relaunched every minute.
    """
    import asyncio
    from load_ml_component import TRAINING_RETRY_SECONDS

    now_utc = datetime.now(timezone.utc)
    calls = {"count": 0}

    class FailingPredictor(_SelfCloningFake):
        """Fails its first two runs without being asked to stop, then succeeds."""

        def train_curriculum(self, *args, **kwargs):
            """Report every pass failed, until the third run."""
            calls["count"] += 1
            return 0.05 if calls["count"] >= 3 else None

    component = _make_run_component(FailingPredictor(), now_utc)

    async def scenario():
        """Fail once, tick inside the backoff, then tick after it."""
        await component.run(60, first=False)
        await component.training_task
        await component.run(60, first=False)
        calls["inside_backoff"] = calls["count"]
        component.base.now_utc = now_utc + timedelta(seconds=TRAINING_RETRY_SECONDS + 60)
        await component.run(60, first=False)
        calls["retry_after_while_retrying"] = component.training_retry_after
        await component.training_task
        component.base.now_utc = now_utc + timedelta(seconds=2 * TRAINING_RETRY_SECONDS + 120)
        await component.run(60, first=False)
        await component.training_task

    asyncio.run(scenario())

    assert calls["inside_backoff"] == 1, f"a failed run must not be relaunched inside the backoff, got {calls['inside_backoff']} runs"
    assert calls["count"] == 3, f"a failed run must be retried each time its backoff has passed, got {calls['count']} runs"
    assert calls["retry_after_while_retrying"] is None, "launching the retry must clear the retry time, or the sensor shows a retry pending while it runs"
    assert component.training_retry_after is None, "a successful run must leave no retry pending"
    assert any("Will retry training" in msg for msg in component.logged), "the retry time must be logged"

    return True


def _test_component_training_survives_task_cancel():
    """A cancelled training task must stop the training thread, not orphan it (#5075 follow-up).

    Cancelling the task - the component's loop being torn down at shutdown, say - reaches the
    coroutine awaiting to_thread, not the worker thread already inside train_curriculum. api_stop
    need not be set on that path, so without the component's own cancel signal the thread would
    train on unwatched. And until it finishes, run() must not start a second curriculum alongside
    it: the two would compete for the CPU, and the new run would reset the cancel signal and tell
    the orphan to carry on.
    """
    import asyncio
    import threading
    import time
    from load_ml_component import PREDICTION_INTERVAL_SECONDS

    now_utc = datetime.now(timezone.utc)
    entered = threading.Event()
    allow_exit = threading.Event()
    observed = {"calls": 0}

    class CancelWatchPredictor(_SelfCloningFake):
        """Polls the stop hook until it trips, then holds the thread open so the guard can be seen."""

        def train_curriculum(self, *args, **kwargs):
            """Record that the hook tripped, and stay 'in training' until released."""
            stop_callback = kwargs.get("stop_callback")
            observed["calls"] += 1
            entered.set()
            for _ in range(1000):
                if stop_callback():
                    observed["hook_tripped"] = True
                    break
                time.sleep(0.01)
            allow_exit.wait(timeout=10.0)
            return None

    component = _make_run_component(CancelWatchPredictor(), now_utc)

    async def scenario():
        """Cancel the training coroutine mid-run, then tick with a retrain due."""
        task = asyncio.ensure_future(component._do_training(is_initial=False))
        for _ in range(200000):
            if entered.is_set():
                break
            await asyncio.sleep(0)
        assert entered.is_set(), "the trainer was never entered, so there is nothing to cancel"

        task.cancel()
        try:
            await task
        except asyncio.CancelledError:
            observed["cancelled"] = True

        # The worker thread is still inside train_curriculum here, so is_calculating() has to get
        # its answer from it, and a tick with a retrain due (last_train_time is None) must not
        # start a second training
        component.load_ml_calculating = False
        observed["calculating_while_orphaned"] = component.is_calculating()
        observed["orphan_tick"] = await component.run(PREDICTION_INTERVAL_SECONDS, first=False)
        observed["orphan_tick_task"] = component.training_task
        allow_exit.set()

        for _ in range(1000):
            if not component.training_running:
                break
            await asyncio.sleep(0.01)

    asyncio.run(scenario())

    assert observed.get("cancelled") is True, "cancelling the training task must propagate out of _do_training rather than being swallowed"
    assert component.training_cancelled is True, "a cancelled run must raise the component's own cancel signal, or the worker thread never learns to abandon"
    assert observed.get("hook_tripped") is True, "the stop hook must report True after the coroutine is cancelled, so the orphaned training thread abandons its run"
    assert observed["calls"] == 1, f"a second training must not start while the previous worker thread is still running, got {observed['calls']} calls"
    assert observed.get("orphan_tick") is True and observed.get("orphan_tick_task") is None, "a tick during an orphaned run must succeed without launching a new training task"
    assert observed.get("calculating_while_orphaned") is True, "is_calculating() must still report True while an orphaned training thread is doing NumPy work"
    assert component.training_running is False, "the worker thread must clear training_running when it returns, or training never runs again"
    assert component.last_train_time is None, "a cancelled run must not stamp last_train_time"

    return True


def _test_component_training_failure_is_not_reported_as_abandoned():
    """A genuinely failed training must be reported as a failure even if a stop lands afterwards.

    train_curriculum() returns None both for "aborted" and for "every pass failed", so re-reading
    api_stop after the fact files a real data problem as an abandonment - and then never warns about
    it or counts the error. The component has to remember whether its stop hook actually answered
    True during the run.
    """
    import asyncio

    now_utc = datetime.now(timezone.utc)
    logged = []

    class FailingPredictor(_SelfCloningFake):
        """Fails every pass without the stop hook ever tripping, then a stop lands at the end."""

        def train_curriculum(self, *args, **kwargs):
            """Return the all-passes-failed None, with api_stop set just as the run finishes."""
            component.api_stop = True
            return None

    component = _make_training_component(FailingPredictor(), now_utc)
    component.log = lambda msg, **kwargs: logged.append(msg)

    asyncio.run(component._do_training(is_initial=False))

    joined = " | ".join(logged)
    assert "Training failed" in joined, f"an all-passes-failed run must still be reported as a failure, logged: {joined}"
    assert "Training abandoned" not in joined, f"a run whose stop hook never tripped must not be filed as an abandonment, logged: {joined}"
    assert component.last_train_time is None, "a failed run must not stamp last_train_time"

    return True


def _test_training_stops_on_stop_callback():
    """train() and train_curriculum() must abandon a run when the stop hook trips.

    Deliberately a separate hook from progress_callback, which is barred from aborting a run: this
    one is the caller explicitly asking training to give up. A hook that raises still must not.
    """
    now_utc = datetime.now(timezone.utc)
    np.random.seed(42)
    load_data = _create_synthetic_load_data(n_days=7, now_utc=now_utc)

    # train() checks at the top of every epoch, so a hook that trips part-way ends the run there
    epochs_completed = []
    checks = {"count": 0}

    def stop_on_third_check():
        """Run two full epochs, then ask training to stop."""
        checks["count"] += 1
        return checks["count"] >= 3

    predictor = LoadPredictor(learning_rate=0.01)
    val_mae = predictor.train(load_data, now_utc, epochs=10, patience=10, progress_callback=lambda: epochs_completed.append(1), stop_callback=stop_on_third_check)
    assert val_mae is None, "an abandoned run must report None so the caller neither saves nor publishes a partial model"
    assert len(epochs_completed) == 2, f"training should stop at the epoch the hook first trips, so 2 epochs complete, got {len(epochs_completed)}"

    # A hook that raises must not abort the run, same rule the progress hook follows
    def bad_stop():
        """Blow up the way a badly behaved caller's hook might."""
        raise RuntimeError("stop hook blew up")

    predictor_bad = LoadPredictor(learning_rate=0.01)
    val_mae_bad = predictor_bad.train(load_data, now_utc, epochs=3, patience=3, stop_callback=bad_stop)
    assert val_mae_bad is not None, "training must survive a stop hook that raises"

    # Curriculum abandons the whole run rather than carrying on into the next pass
    load_data_28 = _create_synthetic_load_data(n_days=28, now_utc=now_utc)
    passes_started = []
    predictor_c = LoadPredictor(learning_rate=0.01)
    predictor_c.train = lambda *args, **kwargs: passes_started.append(1)
    curriculum_mae = predictor_c.train_curriculum(load_data_28, now_utc, epochs=3, patience=3, curriculum_window_days=7, curriculum_step_days=7, stop_callback=lambda: True)
    assert curriculum_mae is None, "a curriculum abandoned before its first pass must return None"
    assert passes_started == [], "no pass should be started once the stop hook has tripped"

    # Omitting the hook must stay valid - every existing caller relies on that
    predictor_none = LoadPredictor(learning_rate=0.01)
    assert predictor_none.train(load_data, now_utc, epochs=2, patience=3) is not None, "training without a stop hook must be unaffected"

    return True
