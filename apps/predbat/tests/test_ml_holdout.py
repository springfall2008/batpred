# -----------------------------------------------------------------------------
# Predbat Home Battery System
# Copyright Trefor Southwell 2026 - All Rights Reserved
# This application maybe used for personal use only and not for commercial use
# -----------------------------------------------------------------------------
# fmt: off
"""
ML Holdout Tests

LoadML holds the most recent hours out of training and scores itself on them, then an all-data pass
trains on them too so the forecast knows about the newest hours (GH#6929). These tests pin the two
halves staying apart: the scores describe weights that never saw the holdout, and the next training
starts from those weights rather than from the ones the all-data pass produced.
"""

import copy
import os
import re
import tempfile

import numpy as np

from load_predictor import LoadPredictor
from tests.test_ml_lean_inference import _all_same, _trained


def _validated(predictor):
    """The arrays of the validated model, in a fixed order."""
    return predictor.validated_weights + predictor.validated_biases


def test_scores_describe_the_validated_weights(my_predbat=None):
    """The reported val_mae is the validated weights' error on the holdout, not that of the all-data pass's weights"""
    print("\n=== Testing the scores describe weights that never saw the holdout ===")
    failed = 0
    predictor, load_data, now_utc = _trained()
    if predictor.validated_weights is None or _all_same(_validated(predictor), predictor.weights + predictor.biases):
        print("ERROR: the all-data pass did not move the weights on from the validated ones")
        return 1

    _, _, _, X_val, y_val = predictor._create_dataset(load_data, now_utc)
    X_val = predictor._normalize_features(X_val)
    errors = {}
    for name, weights, biases in (("validated", predictor.validated_weights, predictor.validated_biases), ("all-data", predictor.weights, predictor.biases)):
        model = copy.copy(predictor)
        model.weights, model.biases = weights, biases
        errors[name] = float(np.mean(np.abs(y_val - model._denormalize_predictions(model._forward(X_val)[0]))))
    if abs(errors["validated"] - predictor.validation_mae) > 1e-9:
        print("ERROR: val_mae is {}, the validated weights score {}".format(predictor.validation_mae, errors["validated"]))
        failed += 1
    if abs(errors["all-data"] - predictor.validation_mae) < 1e-9:
        print("ERROR: the all-data weights score the same, so this case does not tell the two apart")
        failed += 1
    if not failed:
        print("✓ val_mae {:.4f} is the validated weights' error (the all-data weights score {:.4f})".format(predictor.validation_mae, errors["all-data"]))
    return failed


def test_next_training_starts_from_the_validated_weights(my_predbat=None):
    """A fine-tune gives the same model whatever the all-data pass left in weights, because it starts from the validated ones"""
    print("\n=== Testing the next training starts from the validated weights ===")
    failed = 0
    results = []
    for disturb in (False, True):
        predictor, load_data, now_utc = _trained()
        if disturb:
            predictor.weights = [w * 1.5 for w in predictor.weights]
        np.random.seed(7)
        val_mae = predictor.train(load_data, now_utc, is_initial=False, epochs=2, time_decay_days=7)
        results.append((val_mae, predictor.weights + predictor.biases))
    if results[0][0] != results[1][0] or not _all_same(results[0][1], results[1][1]):
        print("ERROR: the fine-tune depends on the all-data pass's weights: val_mae {} and {}".format(results[0][0], results[1][0]))
        failed += 1
    if not failed:
        print("✓ the fine-tune does not depend on the all-data pass's weights")
    return failed


def test_all_data_pass_runs_for_the_chosen_epochs(my_predbat=None):
    """The all-data pass covers every sample for as many epochs as early stopping kept, with a heartbeat for each"""
    print("\n=== Testing the all-data pass's length and data ===")
    failed = 0
    logs, beats = [], []
    predictor, load_data, now_utc = _trained(logs)
    np.random.seed(7)
    predictor.train(load_data, now_utc, is_initial=True, epochs=6, time_decay_days=7, progress_callback=lambda: beats.append(1))
    text = "\n".join(logs)
    ema = [float(value) for value in re.findall(r"ema_combined=([0-9.]+)", text)]
    train_samples, val_samples = [int(value) for value in re.search(r"Created (\d+) training samples, (\d+) validation samples", text).groups()]
    match = re.search(r"All-data pass over (\d+) samples, validation hours included: (\d+) epochs", text)
    if not match:
        print("ERROR: no all-data pass ran")
        return 1
    samples, epochs = int(match.group(1)), int(match.group(2))
    if samples != train_samples + val_samples:
        print("ERROR: the all-data pass used {} samples, expected {} + {}".format(samples, train_samples, val_samples))
        failed += 1
    if ema[epochs - 1] != min(ema):
        print("ERROR: the all-data pass ran {} epochs, but ema_combined was best at epoch {}: {}".format(epochs, ema.index(min(ema)) + 1, ema))
        failed += 1
    if len(beats) != len(ema) + epochs:
        print("ERROR: {} heartbeats for {} + {} epochs".format(len(beats), len(ema), epochs))
        failed += 1
    if not failed:
        print("✓ {} epochs over all {} samples, each with a heartbeat".format(epochs, samples))
    return failed


def test_no_all_data_pass_without_an_improvement(my_predbat=None):
    """With no epoch better than the starting weights, or all_data_pass=False, the model stays at the validated weights"""
    print("\n=== Testing when the all-data pass is skipped ===")
    failed = 0
    for reason in ("no improvement", "all_data_pass=False"):
        predictor, load_data, now_utc = _trained()
        validated = copy.deepcopy(_validated(predictor))
        if reason == "no improvement":
            predictor.learning_rate = 10.0  # every epoch wrecks the weights
        predictor.train(load_data, now_utc, is_initial=reason != "no improvement", epochs=2, time_decay_days=7, all_data_pass=reason == "no improvement")
        if predictor.validated_weights is not None:
            print("ERROR: {}: an all-data pass ran".format(reason))
            failed += 1
        if reason == "no improvement" and not _all_same(predictor.weights + predictor.biases, validated):
            print("ERROR: {}: the model is not the validated weights it started from".format(reason))
            failed += 1
    if not failed:
        print("✓ the pass is skipped, leaving the validated weights")
    return failed


def test_validated_weights_survive_a_save(my_predbat=None):
    """The validated weights come back from the model file bit for bit, and a file saved without them still loads"""
    print("\n=== Testing the validated weights are saved and loaded ===")
    failed = 0
    predictor, _, _ = _trained()
    with tempfile.TemporaryDirectory() as folder:
        path = os.path.join(folder, "model.npz")
        predictor.save(path)
        reloaded = LoadPredictor(log_func=lambda message: None)
        if not reloaded.load(path) or not _all_same(_validated(reloaded), _validated(predictor)):
            print("ERROR: the validated weights did not survive a save and load")
            failed += 1
        # A model saved before the holdout was held out has no validated weights
        predictor.validated_weights = predictor.validated_biases = None
        predictor.save(path)
        if not reloaded.load(path) or reloaded.validated_weights is not None or reloaded.validated_biases is not None:
            print("ERROR: a model file without validated weights did not load as one")
            failed += 1
    if not failed:
        print("✓ validated weights round-trip bit for bit, and an older file loads without them")
    return failed


def run_ml_holdout_tests(my_predbat=None):
    """Run the ML holdout tests; return the number of failures."""
    failed = 0
    failed += test_scores_describe_the_validated_weights(my_predbat)
    failed += test_next_training_starts_from_the_validated_weights(my_predbat)
    failed += test_all_data_pass_runs_for_the_chosen_epochs(my_predbat)
    failed += test_no_all_data_pass_without_an_improvement(my_predbat)
    failed += test_validated_weights_survive_a_save(my_predbat)
    return failed
