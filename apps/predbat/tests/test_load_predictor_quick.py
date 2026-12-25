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

"""Fast, quick-suite tests for the LoadPredictor paths only the slow test_load_ml reaches.

The slow test trains real models; these pin the guard and conversion paths that need no
training at all: the cumulative-to-energy conversion, chunk alignment edges, dataset
creation guards, normalisation guards, predict/save/load/is_valid guards, the training
guards with a stubbed _create_dataset, and train_curriculum with a stubbed train().
Everything is deterministic and runs in well under a second.
"""

import json
import os
import tempfile
from datetime import datetime, timezone, timedelta

import numpy as np

from load_predictor import (
    LoadPredictor,
    MODEL_VERSION,
    FEATURE_Z_LIMIT,
    LOOKBACK_STEPS,
    OUTPUT_STEPS,
    HIDDEN_SIZES,
    TOTAL_FEATURES,
    STEP_MINUTES,
    CHUNK_MINUTES,
    BATCH_SIZE,
)


def _make_predictor():
    """Return a LoadPredictor whose log collects into a list instead of printing."""
    logs = []
    predictor = LoadPredictor(log_func=logs.append)
    predictor.test_logs = logs
    return predictor


def _energy_dict(max_minute, step=STEP_MINUTES, skip=()):
    """Return {minute: 0.1 kWh} for every step minute up to max_minute, minus any in skip."""
    return {minute: 0.1 for minute in range(0, max_minute + 1, step) if minute not in skip}


def test_load_predictor_quick(my_predbat=None):
    """Run every fast LoadPredictor sub-test and fail the suite if any of them fails."""
    sub_tests = [
        ("load_to_energy_per_step", _test_load_to_energy_per_step, "cumulative load to per-step energy, historical, future and mixed"),
        ("chunk_energy_edges", _test_chunk_energy_edges, "_chunk_energy_to_aligned empty and invalid-value chunks"),
        ("chunk_instantaneous_edges", _test_chunk_instantaneous_edges, "_chunk_instantaneous_to_aligned no-history and non-finite filtering"),
        ("daily_pattern_skips_future", _test_daily_pattern_skips_future, "_compute_daily_pattern ignores negative (future) minutes"),
        ("create_dataset_guards", _test_create_dataset_guards, "_create_dataset empty, too few chunks, gapped and validation-less data"),
        ("ar_rollout_guards", _test_ar_rollout_guards, "_ar_rollout_diagnostic uninitialised, empty and context-less data"),
        ("normalization_guards", _test_normalization_guards, "EMA normalisation, unfit normalisation paths and prediction clipping"),
        ("predict_save_isvalid_guards", _test_predict_save_isvalid_guards, "predict/save/is_valid guard returns"),
        ("load_guards", _test_load_guards, "load() missing, mismatched and corrupt model files, plus std upgrade"),
        ("train_guards", _test_train_guards, "_train dataset-creation, sample-count and validation guards with a stubbed dataset"),
        ("slice_and_curriculum", _test_slice_and_curriculum, "_slice_data_dict and train_curriculum no-history, fallback and stubbed passes"),
        ("restore_training_state_exception", _test_restore_training_state_exception, "_restore_training_state corrupt state file falls back to float16 weights"),
    ]

    failed_tests = []
    passed_count = 0
    for name, test_func, description in sub_tests:
        print("  Running {}: {}...".format(name, description), end=" ")
        try:
            test_func()
            print("PASS")
            passed_count += 1
        except Exception as e:
            import traceback

            print("FAIL: {}".format(e))
            traceback.print_exc()
            failed_tests.append((name, str(e)))

    print("LoadPredictor quick tests: {}/{} passed".format(passed_count, len(sub_tests)))
    if failed_tests:
        print("Failed tests:")
        for name, error in failed_tests:
            print("  - {}: {}".format(name, error))
        assert False, "load_predictor_quick: {} tests failed".format(len(failed_tests))


def _test_load_to_energy_per_step():
    """_load_to_energy_per_step converts cumulative readings to non-negative per-step energy."""
    predictor = _make_predictor()

    assert predictor._load_to_energy_per_step({}) == {}
    # A single reading spans no step, so there is no interval to difference.
    assert predictor._load_to_energy_per_step({0: 5.0}) == {}

    # Historical: energy for a step is the drop in the cumulative reading going backwards.
    historical = {0: 10.0, 5: 9.5, 10: 9.5, 15: 8.0}
    result = predictor._load_to_energy_per_step(historical)
    assert result[0] == 0.5 and result[5] == 0.0 and result[10] == 1.5

    # A cumulative reading that rises going backwards would imply negative energy: clamped to 0.
    assert predictor._load_to_energy_per_step({0: 1.0, 5: 2.0})[0] == 0.0

    # Future (negative) minutes: same differencing, stepping forwards towards 0.
    future = {-15: 3.0, -10: 2.5, -5: 2.5, 0: 2.0}
    result = predictor._load_to_energy_per_step(future)
    assert result[-15] == 0.5 and result[-10] == 0.0 and result[-5] == 0.5

    # Mixed historical and future data covers both loops in one call.
    mixed = predictor._load_to_energy_per_step({-5: 2.5, 0: 2.0, 5: 1.5})
    assert mixed[-5] == 0.5 and mixed[0] == 0.5

    # A non-default step widens the differencing interval.
    assert predictor._load_to_energy_per_step({0: 3.0, 30: 1.0}, step=30) == {0: 2.0}


def _test_chunk_energy_edges():
    """_chunk_energy_to_aligned returns an empty mapping for no history and drops invalid chunks."""
    predictor = _make_predictor()
    now = datetime(2026, 1, 1, 12, 0, tzinfo=timezone.utc)

    chunked, offset = predictor._chunk_energy_to_aligned({}, now)
    assert chunked == {} and offset == 0

    # Only future (negative) minutes: no historical keys, same empty result.
    chunked, offset = predictor._chunk_energy_to_aligned({-5: 1.0, -10: 2.0}, now)
    assert chunked == {} and offset == 0

    # A NaN or Inf reading invalidates its chunk instead of poisoning the total.
    chunked, _ = predictor._chunk_energy_to_aligned({0: 0.1, 5: float("nan"), 10: 0.2}, now)
    assert 1 not in chunked and 0 in chunked and 2 in chunked
    chunked, _ = predictor._chunk_energy_to_aligned({0: float("inf"), 5: 0.1}, now)
    assert 0 not in chunked and 1 in chunked

    # CHUNK_MINUTES == STEP_MINUTES, so there is never a partial chunk to drop.
    chunked, offset = predictor._chunk_energy_to_aligned(_energy_dict(20), datetime(2026, 1, 1, 12, 7, tzinfo=timezone.utc))
    assert offset == 0 and 0 in chunked and 4 in chunked


def _test_chunk_instantaneous_edges():
    """_chunk_instantaneous_to_aligned returns {} with no history and averages finite values only."""
    predictor = _make_predictor()

    assert predictor._chunk_instantaneous_to_aligned({}, 0) == {}
    assert predictor._chunk_instantaneous_to_aligned({-5: 10.0}, 0) == {}

    # One 5-minute value per chunk: NaN/Inf chunks are dropped, finite ones pass through.
    result = predictor._chunk_instantaneous_to_aligned({0: 10.0, 5: 20.0, 10: float("nan"), 15: float("inf"), 20: 30.0}, 0)
    assert result == {0: 10.0, 1: 20.0, 4: 30.0}

    # A chunk with no finite values is omitted entirely.
    assert predictor._chunk_instantaneous_to_aligned({0: float("nan")}, 0) == {}


def _test_daily_pattern_skips_future():
    """_compute_daily_pattern ignores future minutes and still builds the global fallback."""
    predictor = _make_predictor()
    now = datetime(2026, 1, 5, 12, 0, tzinfo=timezone.utc)  # a Monday
    energy = _energy_dict(60)
    energy[-5] = 99.0
    energy[-60] = 99.0

    pattern = predictor._compute_daily_pattern(energy, now)
    assert None in pattern and 0 in pattern
    assert all(value < 1.0 for value in pattern[None].values())


def _test_create_dataset_guards():
    """_create_dataset returns None for empty, future-only, too-short and gapped inputs."""
    predictor = _make_predictor()
    now = datetime(2026, 1, 1, 12, 0, tzinfo=timezone.utc)

    assert predictor._create_dataset({}, now) == (None, None, None, None, None)
    assert predictor._create_dataset({-5: 0.1, -10: 0.1}, now) == (None, None, None, None, None)
    # A few chunks only: below the lookback + validation + target minimum.
    assert predictor._create_dataset(_energy_dict(500), now) == (None, None, None, None, None)

    # Two complete chunks with a gap everywhere between: no window of LOOKBACK_STEPS is full.
    # Chunk 900 clears the minimum-chunk gate, so the failure lands on the empty train targets.
    sparse = {0: 0.1, 5 * 900: 0.1}
    assert predictor._create_dataset(sparse, now) == (None, None, None, None, None)

    # A single missing chunk at 288 sits in every window of a 24 h validation (targets 0..287
    # look back 288 chunks) while windows starting after it still train.
    gapped = _energy_dict(5 * 600, skip={5 * 288})
    result = predictor._create_dataset(gapped, now, validation_holdout_hours=24)
    assert result[0] is not None and result[1] is not None
    assert result[3] is None and result[4] is None


def _test_ar_rollout_guards():
    """_ar_rollout_diagnostic returns (None, None, None) without a trained model or usable context."""
    now = datetime(2026, 1, 1, 12, 0, tzinfo=timezone.utc)
    predictor = _make_predictor()
    assert predictor._ar_rollout_diagnostic(_energy_dict(5 * 400), now) == (None, None, None)
    assert predictor._ar_rollout_diagnostic({}, now) == (None, None, None)

    predictor._initialize_weights()
    assert predictor._ar_rollout_diagnostic({}, now) == (None, None, None)
    assert predictor._ar_rollout_diagnostic({-5: 0.1}, now) == (None, None, None)
    # Too few chunks for the validation window plus a full lookback context.
    assert predictor._ar_rollout_diagnostic(_energy_dict(5 * 50), now) == (None, None, None)


def _test_normalization_guards():
    """EMA blending moves the stored statistics; unfit normalisation returns the input unchanged."""
    predictor = _make_predictor()
    rng = np.random.default_rng(7)
    first = rng.normal(0.0, 1.0, size=(20, 4)).astype(np.float32)
    second = rng.normal(5.0, 2.0, size=(20, 4)).astype(np.float32)

    fitted = predictor._normalize_features(first, fit=True)
    assert np.all(np.isfinite(fitted))
    mean_before = predictor.feature_mean.copy()

    blended = predictor._normalize_features(second, ema_alpha=0.5)
    assert np.all(np.isfinite(blended))
    assert not np.array_equal(predictor.feature_mean, mean_before)
    assert np.allclose(predictor.feature_mean, 0.5 * np.mean(second, axis=0) + 0.5 * mean_before)

    unfit = _make_predictor()
    assert unfit._normalize_features(first) is first
    assert unfit._normalize_targets(np.array([1.0, 2.0])) is not None
    assert unfit._denormalize_predictions(np.array([1.0, 2.0])).tolist() == [1.0, 2.0]

    # Clipping honours the lookback floor: a recent mean of 1.0 kWh lifts the floor to 0.1.
    predictor.max_load_kw = 10.0
    clipped = predictor._clip_predictions(np.array([-1.0, 0.05, 0.5, 99.0]), lookback_buffer=[1.0, 1.0])
    assert clipped[0] == 0.1 and clipped[1] == 0.1 and clipped[2] == 0.5 and clipped[3] == 10.0 * CHUNK_MINUTES / 60.0


def _test_predict_save_isvalid_guards():
    """predict/save return their empty/False guards and is_valid reports each rejection reason."""
    predictor = _make_predictor()
    now = datetime(2026, 1, 1, 12, 0, tzinfo=timezone.utc)
    midnight = datetime(2026, 1, 1, tzinfo=timezone.utc)

    assert predictor.predict(_energy_dict(60), now, midnight) == {}
    assert predictor.save(os.path.join(tempfile.gettempdir(), "no_model_quick.npz")) is False
    assert predictor.is_valid() == (False, "not_initialized")

    predictor._initialize_weights()
    assert predictor.predict({}, now, midnight) == {}
    assert predictor.is_valid() == (True, None)

    predictor.weights = None
    assert predictor.is_valid() == (False, "no_weights")
    predictor._initialize_weights()

    predictor.validation_mae = 99.0
    assert predictor.is_valid() == (False, "validation_threshold")
    predictor.validation_mae = 0.1

    predictor.training_timestamp = datetime.now(timezone.utc) - timedelta(hours=100)
    assert predictor.is_valid() == (False, "stale")
    predictor.training_timestamp = datetime.now(timezone.utc)

    # Saving into a directory that does not exist fails cleanly instead of raising.
    assert predictor.save(os.path.join(tempfile.gettempdir(), "no_such_dir_quick", "model.npz")) is False


def _test_load_guards():
    """load() rejects missing, mismatched and corrupt files and upgrades tiny feature stds."""
    predictor = _make_predictor()
    directory = tempfile.mkdtemp(prefix="predbat_load_predictor_quick_")

    assert predictor.load(os.path.join(directory, "absent.npz")) is False

    def write_model(name, metadata, extra=None):
        """Write a minimal npz model file with the given metadata and return its path."""
        payload = {"metadata_json": np.array(json.dumps(metadata))}
        for i in range(len(HIDDEN_SIZES) + 1):
            payload[f"weight_{i}"] = np.zeros((2, 2), dtype=np.float32)
            payload[f"bias_{i}"] = np.zeros(2, dtype=np.float32)
            payload[f"m_weight_{i}"] = np.zeros((2, 2), dtype=np.float32)
            payload[f"v_weight_{i}"] = np.zeros((2, 2), dtype=np.float32)
            payload[f"m_bias_{i}"] = np.zeros(2, dtype=np.float32)
            payload[f"v_bias_{i}"] = np.zeros(2, dtype=np.float32)
        payload["adam_t"] = np.array([0])
        if extra:
            payload.update(extra)
        path = os.path.join(directory, name)
        np.savez(path, **payload)
        return path

    base_metadata = {"model_version": MODEL_VERSION, "feature_z_limit": FEATURE_Z_LIMIT, "lookback_steps": LOOKBACK_STEPS, "output_steps": OUTPUT_STEPS, "hidden_sizes": HIDDEN_SIZES}
    assert predictor.load(write_model("old_version.npz", {**base_metadata, "model_version": 1})) is False
    assert predictor.load(write_model("old_limit.npz", {**base_metadata, "feature_z_limit": 1.0})) is False
    assert predictor.load(write_model("old_architecture.npz", {**base_metadata, "hidden_sizes": [8]})) is False

    corrupt = os.path.join(directory, "corrupt.npz")
    with open(corrupt, "wb") as handle:
        handle.write(b"this is not an npz archive")
    assert predictor.load(corrupt) is False

    # A valid file whose first feature std sits below its minimum is upgraded on load.
    tiny_std = np.ones(TOTAL_FEATURES, dtype=np.float32)
    tiny_std[0] = 1e-9
    good = write_model(
        "good.npz",
        {**base_metadata, "feature_mean": np.zeros(TOTAL_FEATURES).tolist(), "feature_std": tiny_std.tolist(), "target_mean": 0.0, "target_std": 1.0, "pv_mean": 0.0, "pv_std": 1.0},
    )
    assert predictor.load(good) is True
    assert predictor.model_initialized is True
    assert predictor.feature_std[0] >= 0.01


def _test_train_guards():
    """_train returns None when the dataset is missing, too small or has no validation split."""
    predictor = _make_predictor()
    now = datetime(2026, 1, 1, 12, 0, tzinfo=timezone.utc)
    original = predictor._create_dataset

    try:
        predictor._create_dataset = lambda *args, **kwargs: (None, None, None, None, None)
        assert predictor._train({0: 0.1}, now, epochs=1) is None

        predictor._create_dataset = lambda *args, **kwargs: ([0] * 10, [0.1], [1.0], [0], [0.1])
        assert predictor._train({0: 0.1}, now, epochs=1) is None

        predictor._create_dataset = lambda *args, **kwargs: ([0] * (BATCH_SIZE + 8), [0.1], [1.0], None, None)
        assert predictor._train({0: 0.1}, now, epochs=1) is None
    finally:
        predictor._create_dataset = original


def _test_slice_and_curriculum():
    """_slice_data_dict filters by range; train_curriculum guards and stubbed passes behave."""
    predictor = _make_predictor()
    now = datetime(2026, 1, 1, 12, 0, tzinfo=timezone.utc)

    assert predictor._slice_data_dict({}, 0, 100) == {}
    assert predictor._slice_data_dict({-5: 1.0, 0: 2.0, 50: 3.0, 200: 4.0}, 10, 100) == {40: 3.0}

    # No positive (historical) keys: nothing to train on.
    assert predictor.train_curriculum({}, now) is None
    assert predictor.train_curriculum({-5: 0.1}, now) is None

    # Less than one curriculum window: falls back to a single train() call.
    calls = []

    def fake_train(*args, **kwargs):
        """Record the call and report a fixed validation MAE."""
        calls.append((args, kwargs))
        return 0.42

    predictor.train = fake_train
    result = predictor.train_curriculum({minute: 0.1 for minute in range(5, 1001, 5)}, now)
    assert result == 0.42 and len(calls) == 1

    # Two windows of history with intermediate passes capped to the last one.
    result = predictor.train_curriculum({minute: 0.1 for minute in range(5, 15 * 1440, 5)}, now, curriculum_window_days=1, curriculum_step_days=1, max_intermediate_passes=1)
    assert result == 0.42 and len(calls) == 3
    # Only the last pass trains on its own holdout: an intermediate one would spoil the next pass's validation hours.
    assert calls[1][1]["all_data_pass"] is False
    assert calls[2][1].get("all_data_pass", True) is True


def _test_restore_training_state_exception():
    """A state file that matches the stamp but cannot be loaded falls back to float16 weights."""
    predictor = _make_predictor()
    predictor._initialize_weights()
    predictor.weights = [weight.astype(np.float16) for weight in predictor.weights]
    predictor.biases = [bias.astype(np.float16) for bias in predictor.biases]
    predictor.released_dtypes = [np.float64] * len(predictor.weights) + [np.float64] * len(predictor.biases)
    predictor.training_state_released = True

    directory = tempfile.mkdtemp(prefix="predbat_load_predictor_state_")
    state_path = os.path.join(directory, "state.npz")
    with open(state_path, "wb") as handle:
        handle.write(b"not an npz archive")
    predictor.state_filepath = state_path
    predictor._state_file_matches = lambda: True

    predictor._restore_training_state()
    assert predictor.training_state_released is False
    assert predictor.weights[0].dtype == np.float64
    assert predictor.adam_t == 0
    assert all(np.all(moment == 0) for moment in predictor.m_weights)
