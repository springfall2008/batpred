# -----------------------------------------------------------------------------
# Predbat Home Battery System
# Copyright Trefor Southwell 2026 - All Rights Reserved
# This application maybe used for personal use only and not for commercial use
# -----------------------------------------------------------------------------
# Lightweight ML Load Predictor - NumPy-only MLP implementation
# -----------------------------------------------------------------------------
# fmt off
# pylint: disable=consider-using-f-string
# pylint: disable=line-too-long
# pylint: disable=attribute-defined-outside-init


"""NumPy-only MLP neural network for household load forecasting.

Implements a 3-hidden-layer feed-forward network ([512, 256, 64]) trained via
AdamW optimiser with cosine LR decay and Huber loss. Uses autoregressive
prediction for 48-hour load forecasts at CHUNK_MINUTES (5-min) resolution.
Inputs: historical load, PV generation, temperature, import/export rates,
and cyclical time features (minute-of-day, day-of-week, day-of-year).
"""

import copy
import numpy as np
import json
import os
from concurrent.futures import ThreadPoolExecutor, wait

from utils import available_cpu_count
from datetime import datetime, timezone, timedelta

# Architecture constants (not user-configurable)
# V10 added day-of-year seasonality features and network layer changes. V11 bounds the normalised features
# (FEATURE_Z_LIMIT): a model saved before it was often trained into dead ReLU units by unbounded rate spikes, which
# bounding the inputs doesn't revive, so it is discarded and retrained from the saved history (#6147)
MODEL_VERSION = 11
STEP_MINUTES = 5  # Base data resolution in minutes (raw sensor granularity)
CHUNK_MINUTES = 5  # Prediction resolution: must be a multiple of STEP_MINUTES
CHUNK_STEPS = CHUNK_MINUTES // STEP_MINUTES  # 5-min steps aggregated per chunk (3)
LOOKBACK_STEPS = 24 * (60 // CHUNK_MINUTES)  # 24 hours at CHUNK_MINUTES resolution
OUTPUT_STEPS = 1  # Single step output (autoregressive)
PREDICT_HORIZON = 48 * (60 // CHUNK_MINUTES)  # 48 hours of predictions (96 * 30 min)
HIDDEN_SIZES = [512, 256, 64]  # Deeper network with more capacity
BATCH_SIZE = 128  # Batch size
INFERENCE_DTYPE = np.float16  # Weights kept for prediction between trainings: a 48 h forecast moves about 0.01% from float64, for a quarter of the memory
ADAM_CHUNK = 131072  # Elements per chunk of the optimiser step (1 MB of float64): few enough calls to cost little, small enough to keep its buffers small
ADAM_SPLIT_MIN = 32768  # Parameters with fewer elements stay on one thread, where the hand-off would cost more than it saves
_ADAM_POOL = None  # Worker threads for the optimiser step, made on a training's first step and shut down when it ends
MAX_BATCHES_PER_EPOCH = 200  # Cap on SGD batches per epoch - with importance sampling this keeps training
# cost constant regardless of how many days of history are loaded

# Feature constants
NUM_TIME_FEATURES = 6  # sin/cos minute-of-day, sin/cos day-of-week, sin/cos day-of-year (for TARGET time)
NUM_LOAD_FEATURES = LOOKBACK_STEPS  # Historical load values
NUM_PV_FEATURES = LOOKBACK_STEPS  # Historical PV generation values
NUM_TEMP_FEATURES = LOOKBACK_STEPS  # Historical temperature values
NUM_IMPORT_RATE_FEATURES = LOOKBACK_STEPS  # Historical import rates
NUM_EXPORT_RATE_FEATURES = LOOKBACK_STEPS  # Historical export rates
TOTAL_FEATURES = NUM_LOAD_FEATURES + NUM_PV_FEATURES + NUM_TEMP_FEATURES + NUM_IMPORT_RATE_FEATURES + NUM_EXPORT_RATE_FEATURES + NUM_TIME_FEATURES

# Normalised features are held within this many standard deviations of their training mean, in training and prediction
# alike. A rate far outside anything training saw (a saving session or an Axle event against a near-flat tariff reached
# 21-100 sigma) otherwise drove the ReLU layers to a state where the network returns a constant (#6147, #6208, #6259).
# Replayed on those cases' saved histories, a +100p rate spike moved single forecast steps by up to 16x without the limit
# and by under 4x with it. Two training runs per case could not tell the accuracy apart either way: runs of the same setup
# differed by up to 3.6x. Raising the rate blocks' minimum std (1p) as well was tried and rejected: it added little on top
# of this and made one case's forecast far too flat. The limit is part of the input transform a model is trained under, so
# save() records it and load() discards a model saved under a different one
FEATURE_Z_LIMIT = 5.0


def adam_thread_count():
    """
    Return how many threads the optimiser step should split a large parameter across.

    The step is element-wise, and NumPy runs element-wise operations on one core (only BLAS calls
    such as np.dot are threaded), so a large parameter's step is split into slices run in parallel:
    NumPy releases the GIL in its inner loops. Natively 3 threads ran the step 2.0x faster, 2 gave
    1.6x and 4 gave 1.8x, being bound by memory bandwidth, so at most 3 - and never more than the
    CPUs this process may use, which in a container is its quota rather than the host's cores.
    """
    return max(1, min(3, available_cpu_count()))


ADAM_THREADS = adam_thread_count()


def _adam_pool():
    """Return the optimiser step's worker pool (ADAM_THREADS - 1 workers; the caller runs the first slice), made on first use."""
    global _ADAM_POOL
    if _ADAM_POOL is None:
        _ADAM_POOL = ThreadPoolExecutor(max_workers=max(1, ADAM_THREADS - 1), thread_name_prefix="load_ml_adam")
    return _ADAM_POOL


def release_adam_pool():
    """Shut down the optimiser step's worker pool, if there is one, so no idle threads outlive a training run."""
    global _ADAM_POOL
    if _ADAM_POOL is not None:
        _ADAM_POOL.shutdown(wait=True)
        _ADAM_POOL = None


def zero_non_finite(array):
    """Set NaN and +/-inf in a float array to 0 in place, returning it: np.nan_to_num(copy=False, nan=0, posinf=0, neginf=0).

    nan_to_num makes several masked passes even when there is nothing to replace. A finite sum means every element is
    finite (any NaN or inf, or inf - inf, makes the sum non-finite), so one sum() pass decides whether those are needed;
    an all-finite array whose sum overflows just runs a nan_to_num that changes nothing.
    """
    if not np.isfinite(array.sum()):
        np.nan_to_num(array, copy=False, nan=0.0, posinf=0.0, neginf=0.0)
    return array


def bound_normalised(features):
    """Clip normalised features in place to +/- FEATURE_Z_LIMIT, returning them."""
    if FEATURE_Z_LIMIT:
        np.clip(features, -FEATURE_Z_LIMIT, FEATURE_Z_LIMIT, out=features)
    return features


class WindowedFeatures:
    """Training features assembled on demand from sliding windows over the source channels.

    A feature row is five LOOKBACK_STEPS windows - load, PV, temperature, import and export -
    followed by the target chunk's time features. Consecutive rows differ by one step, so a
    materialised matrix stores every reading about LOOKBACK_STEPS times over: on 90 days of
    history that is 66MB holding 0.5MB of distinct values.

    Here each channel stays a dense 1-D array and numpy's sliding_window_view supplies the
    windows as strides over it, costing nothing. Only the rows a batch actually needs are
    assembled, into a buffer reused across batches. Rows are produced in ascending target
    order and normalisation is applied as they are gathered, so a batch is identical to the
    one the materialised path produced.
    """

    __slots__ = ["channels", "windows", "time_features", "targets", "mean", "std", "_scratch"]

    def __init__(self, channels, time_features, targets):
        """
        Build the window views over dense channels.

        :param channels: Dense per-chunk float32 arrays, in feature-block order.
        :param time_features: Per-chunk time features, shape (chunks, NUM_TIME_FEATURES).
        :param targets: Chunk indices that can produce a sample, ascending.
        """
        self.channels = channels
        self.windows = [np.lib.stride_tricks.sliding_window_view(channel, LOOKBACK_STEPS) for channel in channels]
        self.time_features = time_features
        self.targets = targets
        self.mean = None
        self.std = None
        self._scratch = None

    def __len__(self):
        """Number of samples available."""
        return len(self.targets)

    @property
    def shape(self):
        """Shape of the feature set, as if it had been materialised."""
        return (len(self.targets), TOTAL_FEATURES)

    @property
    def dtype(self):
        """Element type of the assembled rows."""
        return np.dtype(np.float32)

    def __array__(self, dtype=None, copy=None):
        """Materialise every row, for diagnostics and tests.

        Training never calls this - the point of the class is that the full matrix is never
        built - but making the conversion explicit keeps the object usable where a real
        array is genuinely wanted.
        """
        out = np.empty((len(self.targets), TOTAL_FEATURES), dtype=np.float32)
        self._normalise_and_clean(self._assemble(self.targets, out))
        return out.astype(dtype) if dtype is not None and dtype != np.float32 else out

    def _normalise_and_clean(self, rows):
        """Normalise assembled rows in place by mean and std when set, zero any non-finite value and bound them; return rows.

        The one transform both training batches and the materialised matrix go through, so the two cannot drift apart.
        """
        if self.mean is not None and self.std is not None:
            rows -= self.mean
            rows /= self.std
            zero_non_finite(rows)
            bound_normalised(rows)
        else:
            zero_non_finite(rows)
        return rows

    def _assemble(self, target_chunks, out):
        """Write the feature rows for the given target chunks into out."""
        rows = len(target_chunks)
        lookback_start = target_chunks + 1
        offset = 0
        for window in self.windows:
            out[:rows, offset : offset + LOOKBACK_STEPS] = window[lookback_start]
            offset += LOOKBACK_STEPS
        out[:rows, offset:] = self.time_features[target_chunks]
        return out[:rows]

    def blocks(self, block=512):
        """Yield un-normalised row blocks covering every sample, for fitting statistics."""
        buffer = np.empty((min(block, len(self.targets)), TOTAL_FEATURES), dtype=np.float32)
        for start in range(0, len(self.targets), block):
            yield self._assemble(self.targets[start : start + block], buffer)

    def __getitem__(self, indices):
        """Return the normalised feature rows for the given sample indices.

        Accepts anything that indexes the target array. A scalar gives one row back as a
        1-D array, matching what indexing the matrix this replaces would have returned.
        """
        target_chunks = np.atleast_1d(self.targets[indices])
        scalar = np.ndim(self.targets[indices]) == 0

        rows = len(target_chunks)
        if self._scratch is None or len(self._scratch) < rows:
            self._scratch = np.empty((rows, TOTAL_FEATURES), dtype=np.float32)
        batch = self._normalise_and_clean(self._assemble(target_chunks, self._scratch))
        return batch[0] if scalar else batch


def relu(x):
    """ReLU activation function"""
    return np.maximum(0, x)


def huber_loss(y_true, y_pred, delta=1.0):
    """Huber loss - robust to outliers"""
    error = y_true - y_pred
    abs_error = np.abs(error)
    quadratic = np.minimum(abs_error, delta)
    linear = abs_error - quadratic
    return np.mean(0.5 * quadratic**2 + delta * linear)


def huber_loss_derivative(y_true, y_pred, delta=1.0):
    """Derivative of Huber loss"""
    error = y_pred - y_true
    abs_error = np.abs(error)
    return np.where(abs_error <= delta, error, delta * np.sign(error)) / y_true.shape[0]


class LoadPredictor:
    """
    Lightweight MLP-based load predictor using NumPy only.

    Predicts household electrical load for the next 48 hours using:
    - Historical load data (lookback window)
    - Cyclical time encodings (hour-of-day, day-of-week)
    - Placeholder for future exogenous features (temperature, solar)
    """

    def __init__(self, log_func=None, learning_rate=0.001, max_load_kw=23.0, weight_decay=0.01, dropout_rate=0.1):
        """
        Initialise the load predictor.

        Args:
            log_func: Logging function (defaults to print)
            learning_rate: Learning rate for Adam optimiser
            max_load_kw: Maximum load in kW for clipping predictions
            weight_decay: L2 regularization coefficient for AdamW (0.0 disables)
            dropout_rate: Fraction of hidden-layer neurons to drop during training (0.0 disables);
                          inverted dropout is used so inference requires no scaling
        """
        self.log = log_func if log_func else print
        self.learning_rate = learning_rate
        self.max_load_kw = max_load_kw
        self.weight_decay = weight_decay
        self.dropout_rate = dropout_rate

        # Model weights (initialized on first train)
        self.weights = None
        self.biases = None

        # Adam optimiser state
        self.m_weights = None
        self.v_weights = None
        self.m_biases = None
        self.v_biases = None
        self.adam_t = 0
        # Scratch arrays for _adam_update, reused across a training run's steps and freed when it ends
        self.adam_buffers = {}

        # Normalization parameters
        self.feature_mean = None
        self.feature_std = None
        self.target_mean = None
        self.target_std = None
        self.pv_mean = None
        self.pv_std = None

        # Training metadata
        self.stop_callback_failures = 0  # Consecutive raises from a caller's stop hook, see _should_stop
        # True once a train() has run to completion, or once a saved model has been loaded (save()
        # only ever follows a completed training). Distinct from model_initialized, which is already
        # True while the weights are still the random initialisation - see is_valid().
        self.model_trained = False
        self.training_timestamp = None
        self.validation_mae = None
        self.validation_bias = None  # Signed metric: mean(predicted - actual); + = over-predicting, - = under-predicting
        # Holdout scores for the multi-step rollout and the daily-pattern baseline it is
        # blended with, reported for diagnosis only. validation_mae above is teacher-forced
        # and stays small even when the multi-step rollout has degenerated.
        self.rollout_mae = None
        self.pattern_mae = None
        self.epochs_trained = 0
        self.model_initialized = False
        # Between trainings only float16 prediction copies of the weights are kept (release_training_state);
        # the full state is reloaded from the model file it was last saved to or loaded from
        self.training_state_released = False
        self.released_dtypes = None
        self.state_filepath = None
        self.state_file_stamp = None

    def _initialize_weights(self):
        """Initialise network weights using He initialisation (optimal for ReLU)"""
        np.random.seed(42)  # For reproducibility

        layer_sizes = [TOTAL_FEATURES] + HIDDEN_SIZES + [OUTPUT_STEPS]

        self.weights = []
        self.biases = []
        self.m_weights = []
        self.v_weights = []
        self.m_biases = []
        self.v_biases = []

        for i in range(len(layer_sizes) - 1):
            fan_in = layer_sizes[i]
            fan_out = layer_sizes[i + 1]

            # He initialisation (optimal for ReLU activations)
            std = np.sqrt(2.0 / fan_in)
            w = np.random.randn(fan_in, fan_out).astype(np.float32) * std
            b = np.zeros(fan_out, dtype=np.float32)

            self.weights.append(w)
            self.biases.append(b)

            # Adam optimiser momentum terms
            self.m_weights.append(np.zeros_like(w))
            self.v_weights.append(np.zeros_like(w))
            self.m_biases.append(np.zeros_like(b))
            self.v_biases.append(np.zeros_like(b))

        self.adam_t = 0
        self.model_initialized = True
        self.training_state_released = False
        self._forget_state_file()  # fresh weights: a file saved or loaded earlier holds another model

    def _file_stamp(self, filepath):
        """Size and modification time of a file, or None if it cannot be read: enough to tell it has been rewritten."""
        try:
            stat = os.stat(filepath)
            return (stat.st_size, stat.st_mtime_ns)
        except OSError:
            return None

    def _remember_state_file(self, filepath):
        """Record that filepath now holds this model's full training state, as saved or loaded."""
        self.state_filepath = filepath
        self.state_file_stamp = self._file_stamp(filepath)

    def _forget_state_file(self):
        """Record that no model file holds the current state any more: it has changed (or is about to) since the last save or load."""
        self.state_filepath = None
        self.state_file_stamp = None

    def _state_file_matches(self):
        """Whether the model file last saved or loaded is still there and unchanged since."""
        return self.state_filepath is not None and self.state_file_stamp is not None and self._file_stamp(self.state_filepath) == self.state_file_stamp

    def release_training_state(self):
        """
        Free the training state between trainings, keeping only what prediction needs.

        Prediction needs neither the float64 weights nor the Adam moments: every fine-tune resets
        the moments before its first step, and a float16 copy of the weights moves a 48 h forecast
        by about 0.01%. So once the model file holds the full state (after a successful save() or
        load()), keep float16 copies of the weights and biases and drop the rest. The next train()
        or save() reloads the full state from that file, so training is bit-identical to never
        having released it.

        Returns:
            True if the state was released; False if there is no model, it is already released,
            or no unchanged model file holds the full state
        """
        if not self.model_initialized or self.training_state_released or not self._state_file_matches():
            return False
        moments = (self.m_weights or []) + (self.v_weights or []) + (self.m_biases or []) + (self.v_biases or [])
        before = sum(array.nbytes for array in self.weights + self.biases + moments) + sum(array.nbytes for array in self.adam_buffers.values())
        self.released_dtypes = [array.dtype for array in self.weights + self.biases]
        self.weights = [w.astype(INFERENCE_DTYPE) for w in self.weights]
        self.biases = [b.astype(INFERENCE_DTYPE) for b in self.biases]
        self.m_weights = self.v_weights = self.m_biases = self.v_biases = None
        self.adam_buffers = {}
        self.training_state_released = True
        after = sum(array.nbytes for array in self.weights + self.biases)
        self.log("ML Predictor: Released training state until the next training, predicting from {} weights ({:.1f} MB freed)".format(np.dtype(INFERENCE_DTYPE), (before - after) / 1048576.0))
        return True

    def _restore_training_state(self):
        """
        Bring back the full training state freed by release_training_state(), before training or saving.

        Reloads the weights, biases, Adam moments and step count from the model file they were
        saved to or loaded from, exactly as they were. If that file has gone, changed or cannot be
        read, training carries on from the float16 weights cast back to their training dtypes,
        with the moments starting from zero, and a warning is logged.
        """
        if not self.training_state_released:
            return
        layer_count = len(self.weights)
        try:
            if self._state_file_matches():
                with np.load(self.state_filepath, allow_pickle=True) as data:
                    state = {name: [np.array(data["{}_{}".format(name, i)]) for i in range(layer_count)] for name in ("weight", "bias", "m_weight", "v_weight", "m_bias", "v_bias")}
                    adam_t = int(data["adam_t"][0])
                if [w.shape for w in state["weight"]] == [w.shape for w in self.weights] and [b.shape for b in state["bias"]] == [b.shape for b in self.biases]:
                    self.weights, self.biases = state["weight"], state["bias"]
                    self.m_weights, self.v_weights, self.m_biases, self.v_biases = state["m_weight"], state["v_weight"], state["m_bias"], state["v_bias"]
                    self.adam_t = adam_t
                    self.training_state_released = False
                    return
        except Exception as e:
            self.log("Warn: ML Predictor: Could not reload the training state from {}: {}".format(self.state_filepath, e))
        self.log("Warn: ML Predictor: Model file {} has changed or gone since it was saved, continuing training from the float16 prediction weights".format(self.state_filepath))
        dtypes = self.released_dtypes
        self.weights = [w.astype(dtype) for w, dtype in zip(self.weights, dtypes[:layer_count])]
        self.biases = [b.astype(dtype) for b, dtype in zip(self.biases, dtypes[layer_count:])]
        self.m_weights = [np.zeros_like(w) for w in self.weights]
        self.v_weights = [np.zeros_like(w) for w in self.weights]
        self.m_biases = [np.zeros_like(b) for b in self.biases]
        self.v_biases = [np.zeros_like(b) for b in self.biases]
        self.adam_t = 0
        self.training_state_released = False

    def _reset_adam_optimizer(self):
        """
        Reset Adam optimiser momentum to zero.

        Used when starting fine-tuning to prevent accumulated momentum
        from previous training sessions causing overfitting on small
        fine-tuning datasets.
        """
        if not self.model_initialized:
            return

        for i in range(len(self.weights)):
            self.m_weights[i] = np.zeros_like(self.weights[i])
            self.v_weights[i] = np.zeros_like(self.weights[i])
            self.m_biases[i] = np.zeros_like(self.biases[i])
            self.v_biases[i] = np.zeros_like(self.biases[i])

        self.adam_t = 0
        self.log("ML Predictor: Reset Adam optimiser state for fine-tuning")

    # Everything a training run changes. Weights, optimiser state, normalisation and the published
    # stamps are one model, so clone() copies all of them rather than sharing any with the original.
    TRAINING_STATE_FIELDS = (
        "weights",
        "biases",
        "m_weights",
        "v_weights",
        "m_biases",
        "v_biases",
        "adam_t",
        "feature_mean",
        "feature_std",
        "target_mean",
        "target_std",
        "model_initialized",
        "model_trained",
        "training_timestamp",
        "validation_mae",
        "validation_bias",
        "rollout_mae",
        "pattern_mae",
        "epochs_trained",
    )

    def clone(self):
        """Return an independent copy of this model to train while the original keeps serving.

        Training mutates the model in place for minutes or hours, and an aborted, failed or raising
        run leaves it part-trained. Training a clone and swapping it in only on success keeps the
        live model whole and usable throughout, with nothing to roll back. The training state is
        deep-copied because _adam_update changes the arrays in place; everything else - the
        hyperparameters and log_func - is shared, as copy.deepcopy would also copy whatever object
        log_func is bound to. The clone gets its own empty adam_buffers: the dict is filled in place
        by _adam_buffer, so sharing it would leave the clone's scratch arrays on the live model.
        """
        twin = copy.copy(self)
        for field in self.TRAINING_STATE_FIELDS:
            setattr(twin, field, copy.deepcopy(getattr(self, field)))
        twin.adam_buffers = {}
        return twin

    def _forward(self, X, training=False):
        """
        Forward pass through the network.

        Args:
            X: Input features (batch_size, TOTAL_FEATURES)
            training: If True, apply inverted dropout to hidden layers

        Returns:
            Tuple of (output, activations, pre_activations, dropout_masks).
            dropout_masks is a list with one entry per hidden layer (None when
            dropout is disabled or training=False).
        """
        activations = [X]
        pre_activations = []
        dropout_masks = []

        current = X
        for i, (w, b) in enumerate(zip(self.weights, self.biases)):
            # In place on the fresh product (bit-identical to np.dot(current, w) + b, without a second array),
            # unless adding b would promote the product's dtype, which only the expression form does
            z = np.dot(current, w)
            if np.result_type(z, b) == z.dtype:
                z += b
            else:
                z = z + b
            pre_activations.append(z)

            # Apply ReLU for hidden layers, linear for output
            if i < len(self.weights) - 1:
                current = relu(z)
                # Inverted dropout: scale kept neurons by 1/(1-p) so inference
                # runs without any scaling adjustment
                if training and self.dropout_rate > 0.0:
                    mask = (np.random.rand(*current.shape) > self.dropout_rate).astype(np.float32)
                    mask /= 1.0 - self.dropout_rate
                    current *= mask
                    dropout_masks.append(mask)
                else:
                    dropout_masks.append(None)
            else:
                current = z  # Linear output

            activations.append(current)

        return current, activations, pre_activations, dropout_masks

    def _backward(self, y_true, activations, pre_activations, sample_weights=None, dropout_masks=None, huber_delta=1.35):
        """
        Backward pass using backpropagation.

        Args:
            y_true: True target values
            activations: Layer activations from forward pass
            pre_activations: Pre-activation values from forward pass
            sample_weights: Optional per-sample weights for weighted loss
            dropout_masks: Optional list of dropout masks from _forward (one per hidden layer);
                           None entries mean no dropout was applied to that layer
            huber_delta: Huber loss transition point in normalised target units (default 1.35;
                         errors below this are quadratic, above are linear)

        Returns:
            Gradients for weights and biases
        """
        # Output layer gradient (Huber loss derivative - robust to outlier spikes)
        delta = huber_loss_derivative(y_true, activations[-1], delta=huber_delta)

        # Apply sample weights to gradient if provided
        if sample_weights is not None:
            delta = delta * sample_weights.reshape(-1, 1)

        weight_grads = []
        bias_grads = []

        # Backpropagate through layers
        for i in range(len(self.weights) - 1, -1, -1):
            # Gradient for weights and biases
            weight_grads.insert(0, np.dot(activations[i].T, delta))
            bias_grads.insert(0, np.sum(delta, axis=0))

            if i > 0:
                # Propagate gradient to previous layer, masked by the ReLU's derivative (1 where the
                # pre-activation is positive, else 0): multiplying by the boolean mask is exact
                delta = np.dot(delta, self.weights[i].T)
                delta *= pre_activations[i - 1] > 0
                # Apply dropout mask: zero out gradients for dropped neurons
                # (mask already carries the inverted scaling factor 1/(1-p))
                if dropout_masks is not None and (i - 1) < len(dropout_masks) and dropout_masks[i - 1] is not None:
                    delta *= dropout_masks[i - 1]

        # Clip gradients to prevent exploding gradients and NaN weight updates. In place: every
        # gradient is a fresh array of this pass's own, so no caller's array is changed
        for g in weight_grads + bias_grads:
            np.clip(g, -10.0, 10.0, out=g)

        return weight_grads, bias_grads

    def _adam_update(self, weight_grads, bias_grads, beta1=0.9, beta2=0.999, epsilon=1e-8, lr=None):
        """
        Update weights using Adam optimiser with optional weight decay (AdamW).

        Args:
            weight_grads: Gradients for weights
            bias_grads: Gradients for biases
            beta1: Exponential decay rate for first moment
            beta2: Exponential decay rate for second moment
            epsilon: Small constant for numerical stability
            lr: Learning rate override (if None, uses self.learning_rate)
        """
        self.adam_t += 1
        effective_lr = lr if lr is not None else self.learning_rate
        correction1 = 1 - beta1**self.adam_t
        correction2 = 1 - beta2**self.adam_t

        # AdamW-style weight decay (L2 regularisation) on the weights; none on the biases
        decay = 1 - effective_lr * self.weight_decay if self.weight_decay > 0 else None
        for i in range(len(self.weights)):
            self.m_weights[i], self.v_weights[i] = self._adam_step(self.weights[i], self.m_weights[i], self.v_weights[i], weight_grads[i], beta1, beta2, epsilon, correction1, correction2, effective_lr, decay)
            self.m_biases[i], self.v_biases[i] = self._adam_step(self.biases[i], self.m_biases[i], self.v_biases[i], bias_grads[i], beta1, beta2, epsilon, correction1, correction2, effective_lr, None)

    def _adam_step(self, param, m, v, grad, beta1, beta2, epsilon, correction1, correction2, lr, decay):
        """
        Apply one Adam step to param in place, and return its new moments (m, v).

        Computes exactly what the expression form did, operation by operation and in the same
        dtypes, so every bit of the result is unchanged:

            m = beta1 * m + (1 - beta1) * grad
            v = beta2 * v + (1 - beta2) * grad**2
            param -= lr * (m / correction1) / (sqrt(v / correction2) + epsilon)
            param *= decay                      (weights only)
            param = nan_to_num(param)           (non-finite values to 0)

        Every operation is element-wise, so it runs over ADAM_CHUNK elements at a time through
        small reused buffers: about ten fresh arrays the size of param per step become none,
        and each element's sixteen operations run while its chunk is in cache. nan_to_num's
        several masked passes are only paid for a chunk whose sum is not finite (a finite sum
        means every element is finite). The step's dtype is whatever NumPy gives lr * m:
        float64 when lr is a NumPy float64 (as train()'s cosine schedule passes), float32 for a
        Python float.

        The in-place form needs m, v and grad to share one dtype and shape, and every array to be
        contiguous, which is how training runs once under way (float64 throughout, from the He
        initialisation). Otherwise, as on a float32 bias's first step, when the expression form
        promotes its moments to float64, the expression form itself runs, so the promotion and
        its rounding are kept.

        Args:
            param: Weight or bias array, updated in place
            m: First moment, updated in place
            v: Second moment, updated in place
            grad: Gradient for param
            beta1: First-moment decay
            beta2: Second-moment decay
            epsilon: Numerical-stability constant
            correction1: 1 - beta1**t
            correction2: 1 - beta2**t
            lr: Learning rate for this step
            decay: Weight-decay factor to multiply param by after the step, or None

        Returns:
            The new (m, v): the arrays passed in, updated in place, or new ones from the expression form
        """
        if not (m.dtype == v.dtype == grad.dtype and m.shape == grad.shape == param.shape and all(a.flags.c_contiguous for a in (param, m, v, grad))):
            m = beta1 * m + (1 - beta1) * grad
            v = beta2 * v + (1 - beta2) * (grad**2)
            param -= lr * (m / correction1) / (np.sqrt(v / correction2) + epsilon)
            if decay is not None:
                param *= decay
            zero_non_finite(param)
            return m, v

        step_dtype = np.result_type(m, lr)
        flat = (param.reshape(-1), m.reshape(-1), v.reshape(-1), grad.reshape(-1))
        size = flat[1].size
        parts = ADAM_THREADS if size >= ADAM_SPLIT_MIN else 1
        bounds = [size * part // parts for part in range(parts + 1)]
        # Each slice gets its own buffers, made here on the calling thread so the workers only read the dict
        buffers = []
        for part in range(parts):
            scratch_full = self._adam_buffer("scratch", m.dtype, part)
            step_full = self._adam_buffer("step", step_dtype, part)
            buffers.append((scratch_full, step_full, step_full if step_dtype == m.dtype else self._adam_buffer("m_hat", m.dtype, part)))
        constants = (beta1, beta2, epsilon, correction1, correction2, lr, decay)
        if parts == 1:
            self._adam_step_slice(*flat, 0, size, buffers[0], *constants)
            return m, v
        futures = [_adam_pool().submit(self._adam_step_slice, *flat, bounds[part], bounds[part + 1], buffers[part], *constants) for part in range(1, parts)]
        try:
            self._adam_step_slice(*flat, bounds[0], bounds[1], buffers[0], *constants)
        finally:
            wait(futures)  # never leave a worker writing into the arrays after this returns or raises
        for future in futures:
            future.result()
        return m, v

    def _adam_step_slice(self, flat_param, flat_m, flat_v, flat_grad, begin, end, buffers, beta1, beta2, epsilon, correction1, correction2, lr, decay):
        """
        Run _adam_step's in-place step over elements begin:end of the flattened arrays, ADAM_CHUNK at a time.

        Every operation is element-wise, so slices and chunks can fall anywhere and run in any
        order, or at once on several threads, without changing a bit of the result.

        Args:
            flat_param, flat_m, flat_v, flat_grad: The flattened parameter, moments and gradient
            begin, end: The element range to update
            buffers: (scratch, step, m_hat) ADAM_CHUNK-element buffers for this slice alone
            beta1, beta2, epsilon, correction1, correction2, lr, decay: As for _adam_step
        """
        scratch_full, step_full, m_hat_full = buffers
        for start in range(begin, end, ADAM_CHUNK):
            stop = min(start + ADAM_CHUNK, end)
            p, mc, vc, g = flat_param[start:stop], flat_m[start:stop], flat_v[start:stop], flat_grad[start:stop]
            scratch, step, m_hat = scratch_full[: stop - start], step_full[: stop - start], m_hat_full[: stop - start]
            np.multiply(mc, beta1, out=mc)
            np.multiply(g, 1 - beta1, out=scratch)
            mc += scratch
            np.square(g, out=scratch)
            np.multiply(scratch, 1 - beta2, out=scratch)
            np.multiply(vc, beta2, out=vc)
            vc += scratch
            # Denominator: sqrt(v_hat) + epsilon
            denominator = scratch
            np.divide(vc, correction2, out=denominator)
            np.sqrt(denominator, out=denominator)
            denominator += epsilon
            # Step: (lr * m_hat) / denominator, in the dtype NumPy promotes lr * m_hat to; m_hat itself is
            # rounded to m's dtype first, as the expression form computed it before promoting
            np.divide(mc, correction1, out=m_hat)
            np.multiply(m_hat, lr, out=step)
            np.divide(step, denominator, out=step)
            np.subtract(p, step, out=p)
            if decay is not None:
                p *= decay
            zero_non_finite(p)

    def _adam_buffer(self, name, dtype, part=0):
        """Return a reusable ADAM_CHUNK-element scratch array of dtype for slice part of the optimiser step, made on first use."""
        key = (name, np.dtype(dtype), part)
        buffer = self.adam_buffers.get(key)
        if buffer is None:
            buffer = np.empty(ADAM_CHUNK, dtype=dtype)
            self.adam_buffers[key] = buffer
        return buffer

    def _create_time_features(self, minute_of_day, day_of_week, day_of_year=1):
        """
        Create cyclical time features.

        Args:
            minute_of_day: Minutes since midnight (0-1439)
            day_of_week: Day of week (0-6, Monday=0)
            day_of_year: Day of year (1-365/366)

        Returns:
            Array of 6 time features: sin/cos minute, sin/cos day-of-week, sin/cos day-of-year
        """
        # Cyclical encoding for minute of day
        minute_sin = np.sin(2 * np.pi * minute_of_day / 1440)
        minute_cos = np.cos(2 * np.pi * minute_of_day / 1440)

        # Cyclical encoding for day of week
        day_sin = np.sin(2 * np.pi * day_of_week / 7)
        day_cos = np.cos(2 * np.pi * day_of_week / 7)

        # Cyclical encoding for day of year (seasonality)
        season_sin = np.sin(2 * np.pi * (day_of_year - 1) / 365)
        season_cos = np.cos(2 * np.pi * (day_of_year - 1) / 365)

        return np.array([minute_sin, minute_cos, day_sin, day_cos, season_sin, season_cos], dtype=np.float32)

    def _add_exog_features(self, X, exog_dict=None):
        """
        Placeholder for adding exogenous features (temperature, solar).

        Args:
            X: Current feature array
            exog_dict: Dictionary with optional "temperature" and "solar" data

        Returns:
            Extended feature array (currently just returns X unchanged)
        """
        # Future expansion: add temperature/solar features here
        if exog_dict:
            pass  # Placeholder for future implementation
        return X

    def _load_to_energy_per_step(self, load_minutes, step=STEP_MINUTES):
        """
        Convert cumulative load_minutes dict to energy per step (kWh per 5 min).

        The load_minutes dict contains cumulative kWh values:
        - Positive minutes: going backwards in time (historical data)
        - Negative minutes: going forward in time (future forecasts)
        Energy consumption for a period is the difference between start and end.

        Args:
            load_minutes: Dict of {minute: cumulative_kwh}
            step: Step size in minutes

        Returns:
            Dict of {minute: energy_kwh_per_step}
        """
        energy_per_step = {}

        if not load_minutes:
            return energy_per_step

        # Get both positive (historical) and negative (future) minute ranges
        all_minutes = list(load_minutes.keys())
        if not all_minutes:
            return energy_per_step

        max_minute = max(all_minutes)
        min_minute = min(all_minutes)

        # Process historical data (positive minutes, going backwards)
        for minute in range(0, max_minute, step):
            # Energy = cumulative_now - cumulative_later (going backwards)
            val_now = load_minutes.get(minute, 0)
            val_next = load_minutes.get(minute + step, 0)
            energy = max(val_now - val_next, 0)  # Ensure non-negative
            energy_per_step[minute] = energy

        # Process future data (negative minutes, going forwards)
        if min_minute < 0:
            # Need to go from min_minute (-XXX) towards 0 in positive steps
            # So we go from min to 0-step in steps of +step
            for minute in range(min_minute, -step + 1, step):
                # For future: energy = cumulative_now - cumulative_later (cumulative decreases going forward)
                val_now = load_minutes.get(minute, 0)
                val_next = load_minutes.get(minute + step, 0)
                energy = max(val_now - val_next, 0)  # Ensure non-negative
                energy_per_step[minute] = energy

        return energy_per_step

    def _chunk_energy_to_aligned(self, energy_per_step, now_utc):
        """
        Aggregate 5-min historical energy into aligned CHUNK_MINUTES chunks.

        Drops the leading partial chunk so that chunk boundaries align to
        CHUNK_MINUTES clock intervals (e.g. :00 and :30 for 30-min chunks).

        Args:
            energy_per_step: Dict of {minute: energy_kwh} at STEP_MINUTES resolution
                             (positive keys = historical data going backwards in time)
            now_utc: Current UTC time used to compute alignment offset

        Returns:
            Tuple of (chunked_dict, alignment_offset_minutes)
            chunked_dict: {chunk_idx: total_energy_kwh} where chunk_idx=0 is the
                          most recent complete aligned chunk
            alignment_offset_minutes: STEP_MINUTES-multiple dropped from front to align
        """
        # How many 5-min steps into the current CHUNK_MINUTES window are we?
        partial_steps = (now_utc.minute % CHUNK_MINUTES) // STEP_MINUTES
        alignment_offset = partial_steps * STEP_MINUTES

        historical_keys = [k for k in energy_per_step if k >= 0]
        if not historical_keys:
            return {}, alignment_offset

        max_minute = max(historical_keys)
        chunked = {}
        chunk_idx = 0
        minute = alignment_offset
        while minute + CHUNK_MINUTES <= max_minute + STEP_MINUTES:
            total = 0.0
            valid = True
            for j in range(CHUNK_STEPS):
                m = minute + j * STEP_MINUTES
                if m in energy_per_step:
                    val = energy_per_step[m]
                    if val is None or np.isnan(val) or np.isinf(val):
                        valid = False
                        break
                    total += float(val)
                else:
                    valid = False
                    break
            if valid and np.isfinite(total):
                chunked[chunk_idx] = float(total)
            chunk_idx += 1
            minute += CHUNK_MINUTES

        return chunked, alignment_offset

    def _chunk_instantaneous_to_aligned(self, values_per_step, alignment_offset):
        """
        Aggregate instantaneous 5-min values into aligned CHUNK_MINUTES chunks by averaging.

        Used for non-cumulative features such as temperature and energy rates.

        Args:
            values_per_step: Dict of {minute: value} at STEP_MINUTES resolution
                             (positive keys = historical data)
            alignment_offset: Minutes to skip from minute-0 to align chunks
                              (obtained from _chunk_energy_to_aligned)

        Returns:
            Dict of {chunk_idx: avg_value}
        """
        historical_keys = [k for k in values_per_step if k >= 0]
        if not historical_keys:
            return {}

        max_minute = max(historical_keys)
        chunked = {}
        chunk_idx = 0
        minute = alignment_offset
        while minute + CHUNK_MINUTES <= max_minute + STEP_MINUTES:
            vals = []
            for j in range(CHUNK_STEPS):
                m = minute + j * STEP_MINUTES
                if m in values_per_step:
                    val = values_per_step[m]
                    if val is not None and not np.isnan(val) and not np.isinf(val):
                        vals.append(float(val))
            if vals:
                mean_val = float(np.mean(vals))
                if np.isfinite(mean_val):
                    chunked[chunk_idx] = mean_val
            chunk_idx += 1
            minute += CHUNK_MINUTES

        return chunked

    def _compute_daily_pattern(self, energy_per_step, now_utc, smoothing_window=3, min_obs_per_slot=2):
        """
        Compute per-day-of-week daily patterns from historical data at CHUNK_MINUTES resolution.

        Maintains 7 separate patterns (Monday=0 … Sunday=6) so weekday vs weekend
        load profiles are captured independently. Falls back to the global (all-days)
        pattern for any DOW that has fewer than min_obs_per_slot observations per slot,
        which avoids noisy estimates from sparse data.

        Args:
            energy_per_step: Dict of {minute: energy_kwh} at STEP_MINUTES resolution
                             (positive keys = minutes back from now_utc)
            now_utc: Current UTC timestamp, used to map minute offsets to real datetimes
            smoothing_window: Number of adjacent slots to smooth over
            min_obs_per_slot: Minimum observations per slot for a DOW pattern to be
                              used; DOWs below this threshold fall back to the global pattern

        Returns:
            Dict of {day_of_week: {minute_of_day_slot: avg_energy_per_chunk}}
            where day_of_week 0=Monday … 6=Sunday.
            The global fallback pattern is stored under key None.
        """
        default_energy = 0.01 * CHUNK_STEPS  # ~120W baseline per chunk
        slots_in_day = 24 * 60 // CHUNK_MINUTES

        # Accumulate per-DOW slot observations
        # by_dow_slot[dow][slot] = [energy, ...]
        by_dow_slot = {dow: {} for dow in range(7)}
        by_slot_global = {}  # Global fallback (all DOWs combined)

        for minute, energy in energy_per_step.items():
            if minute < 0:
                continue  # Skip future data
            actual_time = now_utc - timedelta(minutes=minute)
            dow = actual_time.weekday()
            minute_of_day = actual_time.hour * 60 + actual_time.minute
            slot = (minute_of_day // CHUNK_MINUTES) * CHUNK_MINUTES

            by_dow_slot[dow].setdefault(slot, []).append(energy)
            by_slot_global.setdefault(slot, []).append(energy)

        def _build_smoothed_pattern(by_slot):
            """Average, scale, and smooth a {slot: [values]} accumulator."""
            raw = {}
            for slot_idx in range(slots_in_day):
                slot = slot_idx * CHUNK_MINUTES
                vals = by_slot.get(slot, [])
                raw[slot] = float(np.mean(vals)) * CHUNK_STEPS if vals else default_energy
            slots = sorted(raw.keys())
            smoothed = {}
            for i, slot in enumerate(slots):
                window_vals = [raw[slots[(i + off) % len(slots)]] for off in range(-smoothing_window // 2, smoothing_window // 2 + 1)]
                smoothed[slot] = float(np.mean(window_vals))
            return smoothed

        global_pattern = _build_smoothed_pattern(by_slot_global)

        patterns = {None: global_pattern}  # Fallback always available
        for dow in range(7):
            slot_data = by_dow_slot[dow]
            # Use DOW-specific pattern only if every slot has enough observations
            obs_counts = [len(slot_data.get(slot_idx * CHUNK_MINUTES, [])) for slot_idx in range(slots_in_day)]
            if obs_counts and min(obs_counts) >= min_obs_per_slot:
                patterns[dow] = _build_smoothed_pattern(slot_data)
            else:
                patterns[dow] = global_pattern  # Fall back to global

        return patterns

    def _create_dataset(self, load_minutes, now_utc, pv_minutes=None, temp_minutes=None, import_rates=None, export_rates=None, is_finetune=False, time_decay_days=7, validation_holdout_hours=24):
        """
        Create training dataset from load_minutes dict at CHUNK_MINUTES resolution.

        Raw 5-min data is first aggregated into CHUNK_MINUTES aligned chunks.
        Each sample uses LOOKBACK_STEPS chunks (24 h) of history to predict
        the next single chunk. Time features represent the TARGET chunk time.

        Training uses all available data; validation uses the most recent
        validation_holdout_hours as a subset to check model fit.

        Args:
            load_minutes: Dict of {minute: kwh_per_5min} going backwards in time (pre-converted by load_ml_component)
            now_utc: Current UTC timestamp (used for chunk alignment)
            pv_minutes: Dict of {minute: kwh_per_5min} PV generation (positive=historical, negative=future)
            temp_minutes: Dict of {minute: temperature_celsius}
            import_rates: Dict of {minute: rate_per_kwh}
            export_rates: Dict of {minute: rate_per_kwh}
            is_finetune: If True, only use last 24 hours; else use full data with time-decay
            time_decay_days: Time constant for exponential decay weighting
            validation_holdout_hours: Hours of most recent data to hold out for validation

        Returns:
            X_train, y_train, train_weights, X_val, y_val
        """
        # Data is already in per-5-min energy format (pre-converted in load_ml_component)
        energy_per_step = load_minutes
        pv_energy_per_step = pv_minutes if pv_minutes else {}
        temp_values = temp_minutes if temp_minutes else {}
        import_rate_values = import_rates if import_rates else {}
        export_rate_values = export_rates if export_rates else {}

        if not energy_per_step:
            return None, None, None, None, None

        # Aggregate to CHUNK_MINUTES aligned chunks
        chunked_energy, alignment_offset = self._chunk_energy_to_aligned(energy_per_step, now_utc)
        chunked_pv = self._chunk_energy_to_aligned(pv_energy_per_step, now_utc)[0] if pv_energy_per_step else {}
        chunked_temp = self._chunk_instantaneous_to_aligned(temp_values, alignment_offset)
        chunked_import = self._chunk_instantaneous_to_aligned(import_rate_values, alignment_offset)
        chunked_export = self._chunk_instantaneous_to_aligned(export_rate_values, alignment_offset)

        if not chunked_energy:
            return None, None, None, None, None

        max_chunk_idx = max(chunked_energy.keys())

        # Minimum chunks required: lookback + validation window + 1 target
        min_required_chunks = LOOKBACK_STEPS + (validation_holdout_hours * 60 // CHUNK_MINUTES) + 1

        if max_chunk_idx < min_required_chunks:
            self.log("Warn: Insufficient data for ML training, need {} chunks ({} min), have {} chunks ({} min)".format(min_required_chunks, min_required_chunks * CHUNK_MINUTES, max_chunk_idx, max_chunk_idx * CHUNK_MINUTES))
            return None, None, None, None, None

        self.log("ML Predictor: Creating dataset with {} hours of training data, {} hours validation".format(max_chunk_idx * CHUNK_MINUTES // 60, validation_holdout_hours))

        # Validation window: most recent chunks (chunk_idx 0 … validation_end_chunk-1)
        validation_end_chunk = validation_holdout_hours * 60 // CHUNK_MINUTES

        # Build dense per-chunk channels and let sliding windows supply the feature rows.
        # Materialising the matrix stores every reading about LOOKBACK_STEPS times over; the
        # windows are strides over the channels and cost nothing, so only the rows a batch
        # needs are ever assembled. Validation is a single small block and stays materialised.
        n_chunks = max_chunk_idx + 1
        channel_sources = (chunked_energy, chunked_pv, chunked_temp, chunked_import, chunked_export)
        channels = []
        for source_dict in channel_sources:
            channel = np.zeros(n_chunks, dtype=np.float32)
            for chunk_idx, value in source_dict.items():
                if 0 <= chunk_idx < n_chunks:
                    channel[chunk_idx] = value
            channels.append(channel)

        # Time features for every chunk that could be a target
        time_features = np.zeros((n_chunks, NUM_TIME_FEATURES), dtype=np.float32)
        for chunk_idx in range(n_chunks):
            target_time = now_utc - timedelta(minutes=alignment_offset + chunk_idx * CHUNK_MINUTES)
            time_features[chunk_idx] = self._create_time_features(target_time.hour * 60 + target_time.minute, target_time.weekday(), target_time.timetuple().tm_yday)

        # A sample needs its target chunk and the whole lookback window above it present.
        # A rolling count over the presence mask finds those without probing each window.
        present = np.zeros(n_chunks, dtype=bool)
        for chunk_idx in chunked_energy:
            if 0 <= chunk_idx < n_chunks:
                present[chunk_idx] = True
        counts = np.zeros(n_chunks + 1, dtype=np.int32)
        np.cumsum(present, out=counts[1:])

        candidates = np.arange(0, max(max_chunk_idx - LOOKBACK_STEPS, 0), dtype=np.int64)
        if len(candidates):
            window_full = (counts[candidates + LOOKBACK_STEPS + 1] - counts[candidates + 1]) == LOOKBACK_STEPS
            train_targets = candidates[window_full & present[candidates]]
        else:
            train_targets = candidates

        if not len(train_targets):
            return None, None, None, None, None

        energy = channels[0]
        y_train = energy[train_targets].reshape(-1, 1).copy()

        # Time-decay weighting (older samples get lower weight)
        age_days = (alignment_offset + train_targets * CHUNK_MINUTES) / (24.0 * 60.0)
        train_weights = np.exp(-age_days / time_decay_days).astype(np.float32)
        train_weights = train_weights * len(train_weights) / np.sum(train_weights)

        X_train = WindowedFeatures(channels, time_features, train_targets)

        # Validation: the most recent chunks, small enough to materialise
        val_candidates = np.arange(0, validation_end_chunk, dtype=np.int64)
        val_candidates = val_candidates[val_candidates < len(candidates)] if len(candidates) else val_candidates[:0]
        if len(val_candidates):
            val_full = (counts[val_candidates + LOOKBACK_STEPS + 1] - counts[val_candidates + 1]) == LOOKBACK_STEPS
            val_targets = val_candidates[val_full & present[val_candidates]]
        else:
            val_targets = val_candidates

        if len(val_targets):
            X_val = np.empty((len(val_targets), TOTAL_FEATURES), dtype=np.float32)
            X_train._assemble(val_targets, X_val)
            y_val = energy[val_targets].reshape(-1, 1).copy()
        else:
            X_val = None
            y_val = None

        return X_train, y_train, train_weights, X_val, y_val

    def _ar_rollout_diagnostic(self, load_minutes, now_utc, pv_minutes=None, temp_minutes=None, import_rates=None, export_rates=None, validation_holdout_hours=24):
        """
        Run an autoregressive rollout over the validation holdout period.

        Unlike teacher-forced validation (which evaluates each step with real context),
        this feeds each predicted chunk back as the next step's context, exposing
        how compounding errors accumulate over the holdout window.

        The same holdout is also scored against the day-of-week daily-pattern baseline
        that predict() blends in. A one-step-ahead model can post an excellent
        teacher-forced MAE and still collapse to a flat line once it is fed its own
        output, at which point the trivial pattern is the better long-range forecast.
        Reporting both makes that visible; neither figure changes the forecast.

        Args:
            load_minutes: Dict of {minute: kwh_per_step} historical load data
            now_utc: Current UTC timestamp used during training
            pv_minutes: Dict of {minute: kwh_per_step} PV data
            temp_minutes: Dict of {minute: celsius} temperature data
            import_rates: Dict of {minute: rate} import tariff data
            export_rates: Dict of {minute: rate} export tariff data
            validation_holdout_hours: Size of the holdout window (must match training)

        Returns:
            (ar_mae, ar_bias, pattern_mae) in kWh per chunk, or (None, None, None) on failure.
        """
        if not self.model_initialized or self.weights is None:
            return None, None, None

        energy_per_step = load_minutes
        pv_energy_per_step = pv_minutes if pv_minutes else {}
        temp_values = temp_minutes if temp_minutes else {}
        import_rate_values = import_rates if import_rates else {}
        export_rate_values = export_rates if export_rates else {}

        if not energy_per_step:
            return None, None, None

        # Chunk data identically to _create_dataset
        chunked_energy, alignment_offset = self._chunk_energy_to_aligned(energy_per_step, now_utc)
        chunked_pv = self._chunk_energy_to_aligned(pv_energy_per_step, now_utc)[0] if pv_energy_per_step else {}
        chunked_temp = self._chunk_instantaneous_to_aligned(temp_values, alignment_offset)
        chunked_import = self._chunk_instantaneous_to_aligned(import_rate_values, alignment_offset)
        chunked_export = self._chunk_instantaneous_to_aligned(export_rate_values, alignment_offset)

        if not chunked_energy:
            return None, None, None

        # Holdout window: chunks 0 .. validation_end_chunk-1 (most-recent = 0)
        validation_end_chunk = validation_holdout_hours * 60 // CHUNK_MINUTES

        # We need LOOKBACK_STEPS real chunks immediately before the holdout as context
        context_start = validation_end_chunk  # chunk just before the holdout starts
        if (context_start + LOOKBACK_STEPS - 1) not in chunked_energy:
            return None, None, None

        # Initialise lookback buffers from real data (index 0 = most-recent context)
        ar_load = [chunked_energy.get(context_start + lb, 0.0) for lb in range(LOOKBACK_STEPS)]
        ar_pv = [chunked_pv.get(context_start + lb, 0.0) for lb in range(LOOKBACK_STEPS)]
        ar_temp = [chunked_temp.get(context_start + lb, 0.0) for lb in range(LOOKBACK_STEPS)]
        ar_imp = [chunked_import.get(context_start + lb, 0.0) for lb in range(LOOKBACK_STEPS)]
        ar_exp = [chunked_export.get(context_start + lb, 0.0) for lb in range(LOOKBACK_STEPS)]

        errors = []
        biases = []
        pattern_errors = []

        # Daily-pattern baseline, built only from data outside the holdout so the
        # comparison is on the same footing as the model rollout
        holdout_minutes = validation_holdout_hours * 60
        baseline_patterns = self._compute_daily_pattern({minute: value for minute, value in energy_per_step.items() if minute >= holdout_minutes}, now_utc)

        # Step from oldest holdout chunk down to newest (autoregressive order)
        for step in range(validation_end_chunk):
            target_chunk_idx = validation_end_chunk - 1 - step
            if target_chunk_idx not in chunked_energy:
                continue

            true_value = chunked_energy[target_chunk_idx]

            target_time = now_utc - timedelta(minutes=alignment_offset + target_chunk_idx * CHUNK_MINUTES)
            minute_of_day = target_time.hour * 60 + target_time.minute
            day_of_week = target_time.weekday()
            day_of_year = target_time.timetuple().tm_yday
            time_features = self._create_time_features(minute_of_day, day_of_week, day_of_year)

            features = np.concatenate(
                [
                    np.array(ar_load, dtype=np.float32),
                    np.array(ar_pv, dtype=np.float32),
                    np.array(ar_temp, dtype=np.float32),
                    np.array(ar_imp, dtype=np.float32),
                    np.array(ar_exp, dtype=np.float32),
                    time_features,
                ]
            )

            features_norm = self._normalize_features(features.reshape(1, -1), fit=False)
            pred_norm, _, _, _ = self._forward(features_norm, training=False)
            pred_value = float(self._clip_predictions(self._denormalize_predictions(pred_norm[0]))[0])

            errors.append(abs(pred_value - true_value))
            biases.append(pred_value - true_value)

            slot = (minute_of_day // CHUNK_MINUTES) * CHUNK_MINUTES
            pattern_value = baseline_patterns[day_of_week].get(slot, baseline_patterns[None].get(slot, 0.0))
            pattern_errors.append(abs(pattern_value - true_value))

            # Feed predicted load back; use real exogenous values (they are known history)
            ar_load.insert(0, pred_value)
            ar_load.pop()
            ar_pv.insert(0, chunked_pv.get(target_chunk_idx, 0.0))
            ar_pv.pop()
            ar_temp.insert(0, chunked_temp.get(target_chunk_idx, 0.0))
            ar_temp.pop()
            ar_imp.insert(0, chunked_import.get(target_chunk_idx, 0.0))
            ar_imp.pop()
            ar_exp.insert(0, chunked_export.get(target_chunk_idx, 0.0))
            ar_exp.pop()

        if not errors:
            return None, None, None

        return float(np.mean(errors)), float(np.mean(biases)), float(np.mean(pattern_errors))

    @staticmethod
    def _feature_mean_std(X, block=512):
        """
        Compute per-feature mean and std over row blocks, accumulating in float64.

        np.mean/np.std on a float32 array accumulate in float32, which loses low bits on the
        feature groups that sit far from zero, and np.std materialises the deviations array
        internally - another full copy of a 66MB training matrix to produce 1,446 numbers.
        Two passes over row blocks avoids both: no temporary larger than one block, and
        float64 accumulators that match a float64 reference.

        Args:
            X: Feature array, shape (samples, features)
            block: Rows accumulated per pass. The float64 deviation buffer is
                   block * features * 8 bytes, so this bounds the working set: 512 rows of
                   1,446 features is 5.9MB against 47.4MB at 4096.

        Returns:
            Tuple of (mean, std) as float32 arrays
        """
        rows = len(X)
        total = np.zeros(X.shape[1], dtype=np.float64)
        for start in range(0, rows, block):
            total += X[start : start + block].sum(axis=0, dtype=np.float64)
        mean = np.nan_to_num(total / rows, nan=0.0, posinf=0.0, neginf=0.0)

        squares = np.zeros(X.shape[1], dtype=np.float64)
        for start in range(0, rows, block):
            deviation = X[start : start + block].astype(np.float64)
            deviation -= mean
            # Square into the deviation buffer rather than allocating a second one of the
            # same size; the values are identical either way
            squares += np.square(deviation, out=deviation).sum(axis=0)
        std = np.nan_to_num(np.sqrt(squares / rows), nan=1.0, posinf=1.0, neginf=1.0)

        return mean.astype(np.float32), std.astype(np.float32)

    def _fit_windowed_normalisation(self, dataset, ema_alpha=0.0):
        """
        Fit per-feature normalisation statistics from a WindowedFeatures dataset.

        Walks assembled row blocks rather than a materialised matrix, so the statistics are
        the ones a full matrix would have produced without ever building one.

        :param dataset: WindowedFeatures supplying the rows.
        :param ema_alpha: If > 0 and statistics already exist, blend towards the new ones.
        """
        rows = len(dataset)
        total = np.zeros(TOTAL_FEATURES, dtype=np.float64)
        for block in dataset.blocks():
            total += block.sum(axis=0, dtype=np.float64)
        mean = np.nan_to_num(total / rows, nan=0.0, posinf=0.0, neginf=0.0)

        squares = np.zeros(TOTAL_FEATURES, dtype=np.float64)
        for block in dataset.blocks():
            deviation = block.astype(np.float64)
            deviation -= mean
            squares += np.square(deviation, out=deviation).sum(axis=0)
        std = np.nan_to_num(np.sqrt(squares / rows), nan=1.0, posinf=1.0, neginf=1.0)

        new_mean = mean.astype(np.float32)
        new_std = np.maximum(std.astype(np.float32), self._get_min_std_array(TOTAL_FEATURES))

        if ema_alpha > 0 and self.feature_mean is not None and self.feature_std is not None:
            self.feature_mean = (ema_alpha * new_mean + (1 - ema_alpha) * self.feature_mean).astype(np.float32)
            self.feature_std = (ema_alpha * new_std + (1 - ema_alpha) * self.feature_std).astype(np.float32)
            self._log_normalization_stats(label="ema-update alpha={}".format(ema_alpha))
        else:
            self.feature_mean = new_mean
            self.feature_std = new_std
            self._log_normalization_stats(label="fit")

    def _get_min_std_array(self, n_features):
        """
        Return the per-feature minimum std array used to prevent extreme normalization.

        Args:
            n_features: Total number of features

        Returns:
            numpy array of minimum std values, shape (n_features,)
        """
        # float32 to match the dataset and weights: a float64 minimum promotes the whole
        # normalised feature matrix to float64 via np.maximum, doubling its size and running
        # training in double precision against float32 weights
        min_std = np.ones(n_features, dtype=np.float32) * 1e-8  # Default fallback
        if n_features == TOTAL_FEATURES:
            min_std[0:LOOKBACK_STEPS] = 0.01  # Load energy (kWh)
            min_std[LOOKBACK_STEPS : 2 * LOOKBACK_STEPS] = 0.01  # PV energy (kWh)
            min_std[2 * LOOKBACK_STEPS : 3 * LOOKBACK_STEPS] = 0.5  # Temperature (°C)
            min_std[3 * LOOKBACK_STEPS : 4 * LOOKBACK_STEPS] = 1.0  # Import rates (p/kWh)
            min_std[4 * LOOKBACK_STEPS : 5 * LOOKBACK_STEPS] = 1.0  # Export rates (p/kWh)
            min_std[5 * LOOKBACK_STEPS :] = 0.01  # Time features (cyclical)
        return min_std

    def _log_normalization_stats(self, label=""):
        """
        Log per-feature-group normalization statistics for drift tracking.

        Logs mean-of-means and mean-of-stds for each feature group so the
        log file can be grepped for 'Normalization stats' to compare over time.

        Args:
            label: Context label (e.g. 'fit' or 'ema-update')
        """
        if self.feature_mean is None or self.feature_std is None or len(self.feature_mean) != TOTAL_FEATURES:
            return

        groups = [
            ("load", 0, LOOKBACK_STEPS),
            ("pv", LOOKBACK_STEPS, 2 * LOOKBACK_STEPS),
            ("temp", 2 * LOOKBACK_STEPS, 3 * LOOKBACK_STEPS),
            ("import_rate", 3 * LOOKBACK_STEPS, 4 * LOOKBACK_STEPS),
            ("export_rate", 4 * LOOKBACK_STEPS, 5 * LOOKBACK_STEPS),
            ("time", 5 * LOOKBACK_STEPS, TOTAL_FEATURES),
        ]

        parts = []
        for name, start, end in groups:
            grp_mean = float(np.mean(self.feature_mean[start:end]))
            grp_std = float(np.mean(self.feature_std[start:end]))
            parts.append("{}(mean={:.4f} std={:.4f})".format(name, grp_mean, grp_std))

        self.log("ML Predictor: Normalization stats [{}] target(mean={:.4f} std={:.4f}) {}".format(label, self.target_mean if self.target_mean is not None else 0, self.target_std if self.target_std is not None else 0, " ".join(parts)))

    def _normalize_features(self, X, fit=False, ema_alpha=0.0, in_place=False):
        """
        Normalize features using z-score normalization with feature-specific minimum stds.

        Args:
            X: Feature array
            fit: If True, compute and store normalization parameters
            ema_alpha: If > 0 and existing params exist, blend new stats with old via EMA
                       (new = alpha * new_stats + (1-alpha) * old_stats). Used during
                       fine-tuning to track feature distribution drift without sudden jumps.
            in_place: If True, write the normalised values back into X instead of building a
                      new array. A training feature matrix is around 66MB, and the caller
                      keeps no use for the un-normalised values, so copying doubles the
                      resident cost of a training pass for nothing. Only pass this when the
                      caller is finished with the array it hands in.

        Returns:
            Normalized feature array
        """
        if fit:
            self.feature_mean, self.feature_std = self._feature_mean_std(X)

            # Clamp std to per-feature minimums to prevent extreme normalization
            self.feature_std = np.maximum(self.feature_std, self._get_min_std_array(len(self.feature_std)))
            self._log_normalization_stats(label="fit")

        elif ema_alpha > 0 and self.feature_mean is not None and self.feature_std is not None:
            # EMA update: blend new statistics with existing to track distribution drift
            new_mean, new_std = self._feature_mean_std(X)

            # Apply same min-std clamping to new stats before blending
            new_std = np.maximum(new_std, self._get_min_std_array(len(new_std)))

            # Blend: small alpha = slow drift tracking, large alpha = fast adaptation
            self.feature_mean = ema_alpha * new_mean + (1 - ema_alpha) * self.feature_mean
            self.feature_std = ema_alpha * new_std + (1 - ema_alpha) * self.feature_std
            self._log_normalization_stats(label="ema-update alpha={}".format(ema_alpha))

        if self.feature_mean is None or self.feature_std is None:
            return X

        if in_place:
            X -= self.feature_mean
            X /= self.feature_std
            np.nan_to_num(X, copy=False, nan=0.0, posinf=0.0, neginf=0.0)
            return bound_normalised(X)

        out = (X - self.feature_mean) / self.feature_std
        return bound_normalised(np.nan_to_num(out, copy=False, nan=0.0, posinf=0.0, neginf=0.0))

    def _normalize_targets(self, y, fit=False):
        """
        Normalize targets using z-score normalization.

        Args:
            y: Target array
            fit: If True, compute and store normalization parameters

        Returns:
            Normalized target array
        """
        if fit:
            m = np.nanmean(y)
            s = np.nanstd(y)
            self.target_mean = float(m) if np.isfinite(m) else 0.0
            self.target_std = float(s) if np.isfinite(s) else 1.0
            self.target_std = max(self.target_std, 1e-8)

        if self.target_mean is None or self.target_std is None:
            return y

        out = (y - self.target_mean) / self.target_std
        return np.nan_to_num(out, copy=False, nan=0.0, posinf=0.0, neginf=0.0)

    def _denormalize_predictions(self, y_pred):
        """
        Denormalize predictions back to original scale.

        Args:
            y_pred: Normalized predictions

        Returns:
            Denormalized predictions in kWh
        """
        if self.target_mean is None or self.target_std is None:
            return y_pred

        return y_pred * self.target_std + self.target_mean

    def _clip_predictions(self, predictions, lookback_buffer=None):
        """
        Apply physical constraints to predictions.

        Args:
            predictions: Raw predictions in kWh per CHUNK_MINUTES
            lookback_buffer: Optional recent values to compute minimum floor

        Returns:
            Clipped predictions
        """
        # Convert max kW to kWh per CHUNK_MINUTES
        max_kwh_per_step = self.max_load_kw * CHUNK_MINUTES / 60.0

        # Minimum floor: 0.01 kWh per 5-min step * CHUNK_STEPS (scales with chunk size)
        # This corresponds to ~120W average load as a baseline
        baseline_floor = 0.01 * CHUNK_STEPS

        # Compute minimum floor based on recent data (prevent collapse to zero)
        if lookback_buffer is not None and len(lookback_buffer) > 0:
            recent_min = min(lookback_buffer)
            recent_mean = sum(lookback_buffer) / len(lookback_buffer)
            # Floor is the smaller of: 20% of recent mean, or recent minimum
            min_floor = max(baseline_floor, min(recent_min, recent_mean * 0.1))
        else:
            min_floor = baseline_floor

        # Clip to valid range with minimum floor
        predictions = np.clip(predictions, min_floor, max_kwh_per_step)

        return predictions

    def _should_stop(self, stop_callback):
        """Return True when the caller has asked training to abort, treating a raising hook as no.

        A raising hook is not allowed to kill a run - same rule as progress_callback - but unlike
        that one, a permanently broken hook here silently costs the caller its whole abort mechanism
        and turns a shutdown back into a full-length curriculum. The hook is polled once per epoch,
        so the failure is counted and reported once at Error level rather than warned about hundreds
        of times, which would bury it.
        """
        if not stop_callback:
            return False
        try:
            result = bool(stop_callback())
            self.stop_callback_failures = 0
            return result
        except Exception as e:
            self.stop_callback_failures += 1
            if self.stop_callback_failures == 1:
                self.log("Error: ML Predictor: stop callback raised {}, continuing training - this run can no longer be aborted".format(e))
            return False

    def train(self, *args, **kwargs):
        """
        Train or fine-tune the model: the arguments and the return value are _train()'s.

        The optimiser's buffers and worker threads are released however training ends, including
        when it raises after its first step, so neither outlives the run.
        """
        try:
            return self._train(*args, **kwargs)
        finally:
            self.adam_buffers = {}
            release_adam_pool()

    def _train(
        self,
        load_minutes,
        now_utc,
        pv_minutes=None,
        temp_minutes=None,
        import_rates=None,
        export_rates=None,
        is_initial=True,
        epochs=100,
        time_decay_days=7,
        patience=5,
        validation_holdout_hours=24,
        norm_ema_alpha=0.1,
        lr_decay="cosine",
        ema_smoothing_alpha=0.3,
        huber_delta=1.35,
        progress_callback=None,
        stop_callback=None,
    ):
        """
        Train or fine-tune the model.

        Training uses all available data (most recent to as far back as data goes).
        Validation uses the most recent 24 hours (subset of training data) to check model fit.

        Args:
            load_minutes: Dict of {minute: cumulative_kwh}
            now_utc: Current UTC timestamp
            pv_minutes: Dict of {minute: cumulative_kwh} PV generation (backwards for history, negative for future)
            temp_minutes: Dict of {minute: temperature_celsius} Temperature (backwards for history, negative for future)
            import_rates: Dict of {minute: rate_per_kwh} Import rates (backwards for history, negative for future)
            export_rates: Dict of {minute: rate_per_kwh} Export rates (backwards for history, negative for future)
            is_initial: If True, full training; else fine-tuning on last 24h
            epochs: Number of training epochs
            time_decay_days: Time constant for sample weighting
            patience: Early stopping patience
            validation_holdout_hours: Hours of most recent data to hold out for validation
            norm_ema_alpha: EMA alpha for normalization drift tracking during fine-tuning (0=frozen, 0.1=slow drift)
            lr_decay: Learning rate schedule - "cosine" decays from lr to 0.1*lr over all epochs, None keeps lr constant
            huber_delta: Huber loss transition point in normalised target units (default 1.35; errors within
                         this threshold are penalised quadratically, beyond it linearly)
            ema_smoothing_alpha: EMA alpha for smoothing the early-stopping metric across epochs (0=no smoothing, 0.3=moderate)
            progress_callback: Called with no arguments once per epoch, so a caller can tell a long
                               run that is progressing from one that is stuck. Exceptions are logged
                               and swallowed
            stop_callback: Called with no arguments at the top of every epoch; returning True abandons
                           the run. Distinct from progress_callback precisely because that hook must
                           never be able to abort a run - this one is the caller explicitly asking to.
                           Exceptions are logged and treated as "do not stop"

        Returns:
            Validation MAE, or None if training failed or was aborted via stop_callback
        """
        self.log("ML Predictor: Starting {} training with {} epochs".format("initial" if is_initial else "fine-tune", epochs))
        self._restore_training_state()
        # From here the weights move on from the model file, even if training then fails or raises, so it no longer
        # holds the state: only the next successful save() makes releasing safe again
        self._forget_state_file()

        # Create dataset with train/validation split
        result = self._create_dataset(
            load_minutes, now_utc, pv_minutes=pv_minutes, temp_minutes=temp_minutes, import_rates=import_rates, export_rates=export_rates, is_finetune=not is_initial, time_decay_days=time_decay_days, validation_holdout_hours=validation_holdout_hours
        )

        if result[0] is None:
            self.log("Warn: ML Predictor: Failed to create dataset")
            return None

        X_train, y_train, train_weights, X_val, y_val = result

        if len(X_train) < BATCH_SIZE:
            self.log("Warn: ML Predictor: Insufficient training data ({} samples)".format(len(X_train)))
            return None

        self.log("ML Predictor: Created {} training samples, {} validation samples".format(len(X_train), len(X_val) if X_val is not None else 0))

        # Check we have validation data
        if X_val is None or len(X_val) == 0:
            self.log("Warn: ML Predictor: No validation data available")
            return None

        # Normalize features and targets
        # On initial train: fit normalization from scratch
        # On fine-tune: apply EMA update to track distribution drift gradually
        # Statistics are fitted from assembled blocks and then applied as batches are
        # gathered, which yields the same per-feature mean and std as normalising a
        # materialised matrix would have done
        if is_initial or not self.model_initialized:
            self._fit_windowed_normalisation(X_train)
            y_train_norm = self._normalize_targets(y_train, fit=True)
        else:
            self._fit_windowed_normalisation(X_train, ema_alpha=norm_ema_alpha)
            y_train_norm = self._normalize_targets(y_train, fit=False)
        X_train.mean = self.feature_mean
        X_train.std = self.feature_std
        X_train_norm = X_train

        X_val_norm = self._normalize_features(X_val, fit=False, in_place=True)

        # Initialise weights if needed
        if not self.model_initialized or (is_initial and self.weights is None):
            self._initialize_weights()

        # Reset Adam optimiser state for fine-tuning to prevent accumulated
        # momentum from causing overfitting on small fine-tuning datasets
        if not is_initial and self.model_initialized:
            self._reset_adam_optimizer()

        # Compute baseline validation before training (shows loaded model performance)
        baseline_mae = None
        baseline_bias = 0.0
        if not is_initial:
            baseline_pred, _, _, _ = self._forward(X_val_norm)
            baseline_pred_denorm = self._denormalize_predictions(baseline_pred)
            baseline_mae = np.mean(np.abs(y_val - baseline_pred_denorm))
            baseline_bias = float(np.mean(baseline_pred_denorm - y_val))
            self.log("ML Predictor: Baseline (pre-finetune) val_mae={:.4f} kWh val_bias={:+.4f} kWh".format(baseline_mae, baseline_bias))

        # Training loop - combined metric (val_mae + 0.5 * |val_bias|) used for early stopping
        # to penalise both absolute error and systematic over/under-prediction
        best_val_loss = baseline_mae if baseline_mae is not None else float("inf")
        best_val_bias = baseline_bias  # Track actual baseline bias, not 0.0
        best_combined = (0.5 * baseline_mae + abs(baseline_bias)) if baseline_mae is not None else float("inf")
        patience_counter = 0
        # Checkpoint current weights as the starting best so that if no epoch improves
        # on the baseline, we correctly restore these weights (not the final epoch's weights)
        best_weights = [w.copy() for w in self.weights]
        best_biases = [b.copy() for b in self.biases]

        # Pre-compute normalised sampling probabilities from time-decay weights.
        # Importance sampling: p(i) ∝ weight(i) so the expected gradient is already
        # correctly weighted - we do NOT additionally scale inside _backward.
        sampling_probs = train_weights / train_weights.sum()

        # Number of samples to draw per epoch is capped at MAX_BATCHES_PER_EPOCH * BATCH_SIZE.
        # This keeps per-epoch cost constant regardless of how large the history is.
        n_epoch_samples = min(MAX_BATCHES_PER_EPOCH * BATCH_SIZE, len(X_train_norm))
        if len(X_train_norm) > MAX_BATCHES_PER_EPOCH * BATCH_SIZE:
            self.log("ML Predictor: Large dataset ({} samples) - using importance sampling ({} samples/epoch, {} batches)".format(len(X_train_norm), n_epoch_samples, n_epoch_samples // BATCH_SIZE))

        # Cosine LR schedule bounds
        lr_max = self.learning_rate
        lr_min = 0.1 * self.learning_rate

        # EMA accumulator for early-stopping metric (seeds on first epoch)
        ema_combined = None

        aborted = False
        for epoch in range(epochs):
            # Abort point. A single pass is minutes of uninterruptible CPU work, so without a check
            # here a shutdown has to wait the whole run out (#5075). Checked before the epoch's work
            # rather than after so the caller stops paying for an epoch it has already given up on.
            if self._should_stop(stop_callback):
                self.log("ML Predictor: Training aborted at epoch {}/{} - stop requested".format(epoch + 1, epochs))
                aborted = True
                break

            # Cosine LR decay: lr_t decays from lr_max at epoch 0 to lr_min at the final epoch
            if lr_decay == "cosine":
                lr_t = lr_min + 0.5 * (lr_max - lr_min) * (1.0 + np.cos(np.pi * epoch / max(epochs - 1, 1)))
            else:
                lr_t = lr_max

            # Draw samples with probability proportional to time-decay weights (with replacement).
            # Recent data is sampled more often; old data still contributes but rarely.
            sampled_indices = np.random.choice(len(X_train_norm), size=n_epoch_samples, replace=True, p=sampling_probs)
            # Gather each batch as it is needed rather than materialising the whole epoch.
            # When n_epoch_samples is close to (or equals) len(X_train_norm), an epoch-wide gather
            # duplicates most/all of the feature matrix, and at the epoch boundary the previous
            # gathered array can still be bound while the next is built, so two large copies may
            # be live at once. Slicing sampled_indices per batch keeps the working set to a batch
            # while selecting the same rows in the same order, so training is unchanged.
            y_epoch = y_train_norm[sampled_indices]

            # Mini-batch training
            epoch_loss = 0
            num_batches = 0

            for batch_start in range(0, n_epoch_samples, BATCH_SIZE):
                batch_end = min(batch_start + BATCH_SIZE, n_epoch_samples)
                X_batch = X_train_norm[sampled_indices[batch_start:batch_end]]
                y_batch = y_epoch[batch_start:batch_end]

                # Forward pass (training=True enables dropout)
                y_pred, activations, pre_activations, dropout_masks = self._forward(X_batch, training=True)

                # Compute Huber loss for monitoring (in normalised space)
                batch_loss = huber_loss(y_batch, y_pred, delta=huber_delta)
                epoch_loss += batch_loss
                num_batches += 1

                # Backward pass - no additional sample_weights needed because importance
                # is already encoded in the sampling distribution
                weight_grads, bias_grads = self._backward(y_batch, activations, pre_activations, dropout_masks=dropout_masks, huber_delta=huber_delta)

                # Adam update with current cosine LR
                self._adam_update(weight_grads, bias_grads, lr=lr_t)

            epoch_loss /= num_batches

            # Validation (training=False: no dropout for deterministic evaluation)
            val_pred, _, _, _ = self._forward(X_val_norm)
            val_pred_denorm = self._denormalize_predictions(val_pred)
            val_mae = np.mean(np.abs(y_val - val_pred_denorm))
            # Median bias for early stopping: more robust than mean when validation set
            # contains a few outlier samples (e.g. a single EV charging spike).
            val_bias_median = float(np.median(val_pred_denorm - y_val))
            # Mean bias for human-readable logging
            val_bias_mean = float(np.mean(val_pred_denorm - y_val))
            val_mean_actual = np.mean(y_val) if np.mean(y_val) > 1e-8 else 1e-8
            val_bias_pct = 100.0 * val_bias_mean / float(val_mean_actual)
            # Combined metric uses median bias so a single outlier epoch does not gate checkpointing
            val_combined = val_mae * 0.5 + abs(val_bias_median)

            # EMA-smooth the combined metric to reduce noise from stochastic sampling
            if ema_combined is None:
                ema_combined = val_combined  # Seed on first epoch
            else:
                ema_combined = ema_smoothing_alpha * val_combined + (1.0 - ema_smoothing_alpha) * ema_combined

            self.log(
                "ML Predictor: Epoch {}/{}: lr={:.5f} huber_loss={:.4f} val_mae={:.4f} kWh val_bias={:+.4f} kWh ({:+.1f}%) combined={:.4f} kWh ema_combined={:.4f} kWh".format(
                    epoch + 1, epochs, lr_t, epoch_loss, val_mae, val_bias_mean, val_bias_pct, val_combined, ema_combined
                )
            )

            # Heartbeat. A curriculum run is many passes of many epochs and routinely takes over an
            # hour, but the caller only gets to mark itself healthy once the whole thing returns - so
            # a component that is training perfectly well trips the liveness timeout and is reported
            # dead. One call per epoch is a fine enough pulse and costs nothing. Guarded because a
            # progress hook must never be able to abort an hour of training.
            if progress_callback:
                try:
                    progress_callback()
                except Exception as e:
                    self.log("Warn: ML Predictor: progress callback raised {}, continuing training".format(e))

            # Early stopping uses EMA-smoothed combined metric so a single noisy epoch
            # cannot prematurely checkpoint a suboptimal set of weights.
            # Weight checkpointing uses the raw epoch weights (not a smoothed version).
            if ema_combined < best_combined:
                best_combined = ema_combined
                best_val_loss = val_mae
                best_val_bias = val_bias_mean
                patience_counter = 0
                # Checkpoint best weights, into the checkpoint's own arrays: a fresh copy each time would
                # hold two full checkpoints at once while the old one is released. casting="no" makes a
                # dtype mismatch raise rather than silently narrow the checkpoint, as copy() never would
                for best, current in zip(best_weights + best_biases, self.weights + self.biases):
                    np.copyto(best, current, casting="no")
            else:
                patience_counter += 1

            if patience_counter >= patience:
                self.log("ML Predictor: Early stopping at epoch {}".format(epoch + 1))
                break

        if aborted:
            # Report failure so the caller neither publishes nor saves a partial model, and skip the
            # AR rollout diagnostic, which is itself minutes of the work we just abandoned. The model
            # is left part-trained - weights, optimiser state and normalisation are not rolled back -
            # so a caller that needs its live model intact trains a clone() and discards it.
            return None

        # Restore best weights after early stopping
        if best_weights is not None and best_biases is not None:
            self.weights = best_weights
            self.biases = best_biases
            self.log(
                "ML Predictor: Restored best weights from epoch with val_mae={:.4f} kWh val_bias={:+.4f} kWh ({:+.1f}%)".format(
                    best_val_loss, float(best_val_bias), 100.0 * float(best_val_bias) / (float(np.mean(y_val)) if float(np.mean(y_val)) > 1e-8 else 1e-8)
                )
            )

        self.model_trained = True
        self.training_timestamp = datetime.now(timezone.utc)
        self.validation_mae = best_val_loss
        self.validation_bias = float(best_val_bias)
        self.epochs_trained += epochs
        mean_y = float(np.mean(y_val)) if float(np.mean(y_val)) > 1e-8 else 1e-8
        pct_bias = 100.0 * float(best_val_bias) / mean_y
        self.log("ML Predictor: Training complete, final val_mae={:.4f} kWh val_bias={:+.4f} kWh ({:+.1f}%)".format(best_val_loss, float(best_val_bias), pct_bias))

        # Autoregressive diagnostic: run a full AR rollout over the holdout period
        # to expose compounding error (teacher-forced val_mae won't show this)
        if self._should_stop(stop_callback):
            # A stop that lands after the last epoch check still has to get past the rollout, which
            # is itself minutes of work and purely diagnostic. The training itself did complete, so
            # the result is returned and the caller may publish and save it - only the diagnostic is
            # given up, leaving rollout_mae/pattern_mae as whatever the last completed run set.
            self.log("ML Predictor: Skipping AR rollout diagnostic - stop requested")
            return best_val_loss

        ar_mae, ar_bias, pattern_mae = self._ar_rollout_diagnostic(
            load_minutes,
            now_utc,
            pv_minutes=pv_minutes,
            temp_minutes=temp_minutes,
            import_rates=import_rates,
            export_rates=export_rates,
            validation_holdout_hours=validation_holdout_hours,
        )
        self.rollout_mae = ar_mae
        self.pattern_mae = pattern_mae
        if ar_mae is not None:
            mean_y_val = float(np.mean(y_val)) if float(np.mean(y_val)) > 1e-8 else 1e-8
            ar_drift = ar_mae - best_val_loss
            self.log("ML Predictor: AR rollout over holdout: ar_mae={:.4f} kWh ar_bias={:+.4f} kWh ({:+.1f}%) [drift vs teacher-forced: {:+.4f} kWh]".format(ar_mae, ar_bias, 100.0 * ar_bias / mean_y_val, ar_drift))
        if ar_mae is not None and pattern_mae is not None:
            self.log("ML Predictor: Holdout rollout vs daily-pattern baseline: rollout_mae={:.4f} kWh pattern_mae={:.4f} kWh -> long-range forecast led by {}".format(ar_mae, pattern_mae, "daily pattern" if pattern_mae < ar_mae else "model"))

        return best_val_loss

    @staticmethod
    def _slice_data_dict(data_dict, start_minute, end_minute):
        """
        Slice a {minute: value} data dict to the range [start_minute, end_minute]
        and re-index so that start_minute becomes key 0.

        This shifts the view window so that the "most recent" edge of the slice
        lands at key 0, which is what _create_dataset() expects when computing the
        validation holdout (it uses the lowest-key chunks as validation).

        IMPORTANT: Because the keys are re-indexed, the caller MUST pass an adjusted
        `now_utc` to train() / _create_dataset() to keep time features correct.
        Specifically, pass `now_utc - timedelta(minutes=start_minute)` so that
        chunk key 0 maps to the real wall-clock time of the slice's newest edge.

        Args:
            data_dict: Dict of {minute: value} with positive keys = minutes back from now
            start_minute: Inclusive lower bound (more-recent edge of the slice)
            end_minute: Inclusive upper bound (older edge of the slice)

        Returns:
            New dict with keys shifted so start_minute → 0
        """
        if not data_dict:
            return {}
        return {k - start_minute: v for k, v in data_dict.items() if start_minute <= k <= end_minute}

    def train_curriculum(
        self,
        load_minutes,
        now_utc,
        pv_minutes=None,
        temp_minutes=None,
        import_rates=None,
        export_rates=None,
        epochs=100,
        time_decay_days=30,
        patience=5,
        validation_holdout_hours=24,
        norm_ema_alpha=0.1,
        curriculum_window_days=7,
        curriculum_step_days=7,
        max_intermediate_passes=0,
        huber_delta=1.35,
        progress_callback=None,
        stop_callback=None,
    ):
        """
                Train using curriculum learning: progressively expand the training window
                from the oldest available data forward, using the following 24 hours as the
                holdout at each intermediate pass.

                Pass structure (example: 4 weeks of data, window=1, step=1):
                  Pass 1/4: slice = oldest 1 week, holdout = most-recent 24 h of that slice
                  Pass 2/4: slice = oldest 2 weeks, holdout = most-recent 24 h of that slice
                  Pass 3/4: slice = oldest 3 weeks, holdout = most-recent 24 h of that slice
                  Final 4/4: full data, holdout = most-recent validation_holdout_hours

                If there is insufficient data for even one intermediate pass (less than
        curriculum_window_days days of history), falls back to a single train() call.

                All curriculum sizing parameters are explicit keyword arguments so they can
                be driven from component config without touching this method.

                Args:
                    load_minutes: Dict of {minute: energy_kwh} (positive keys = minutes back from now)
                    now_utc: Current UTC timestamp
                    pv_minutes: Dict of {minute: energy_kwh} PV generation
                    temp_minutes: Dict of {minute: temperature_celsius}
                    import_rates: Dict of {minute: rate_per_kwh}
                    export_rates: Dict of {minute: rate_per_kwh}
                    epochs: Epochs per pass
                    time_decay_days: Time-decay constant for sample weighting
                    patience: Early-stopping patience per pass
                    validation_holdout_hours: Holdout window for the final pass
                    norm_ema_alpha: Normalisation EMA alpha for passes after the first
                    progress_callback: Called with no arguments once per epoch across every pass, so a
                                       caller can tell a long run that is progressing from one that
                                       is stuck
                    stop_callback: Called with no arguments before each pass and, via train(), before each
                                   epoch; returning True abandons the whole curriculum and returns None
                    curriculum_window_days: Initial training window size in days (default 7)
                    curriculum_step_days: Days added per subsequent pass (default 7)
                    max_intermediate_passes: Maximum number of intermediate passes to run;
                                             0 (default) means no limit. When > 0, only the
                                             last N windows (largest/most-recent slices) are
                                             used, skipping the very earliest small windows.
                    huber_delta: Huber loss transition point passed through to each train() call

                Returns:
                    Validation MAE from the final pass, or None if all passes failed or the run was
                    aborted via stop_callback. An aborted curriculum leaves the model part-trained,
                    with the completed passes' weights and stamps in place - train a clone() to keep
                    a live model intact.
        """
        if self._should_stop(stop_callback):
            self.log("ML Predictor: Curriculum training not started - stop requested")
            return None

        def abandon_curriculum(message):
            """Log an abandoned curriculum and report no result."""
            self.log(message)
            return None

        # Build list of positive minute keys to find total history span
        hist_minutes = [k for k in load_minutes if isinstance(k, int) and k > 0]
        if not hist_minutes:
            self.log("Warn: ML Predictor: Curriculum training - no historical data")
            return None

        max_minute = max(hist_minutes)
        day_minutes = 24 * 60  # 1 440 minutes per day

        # Normalise optional dicts so we can always pass them to _slice_data_dict
        pv_minutes = pv_minutes or {}
        temp_minutes = temp_minutes or {}
        import_rates = import_rates or {}
        export_rates = export_rates or {}

        # Intermediate window sizes (minutes): initial window, initial+step, ... up to but
        # not including the full dataset (the final unrestricted pass covers that).
        initial_window = curriculum_window_days * day_minutes
        step_window = curriculum_step_days * day_minutes
        window_sizes = list(range(initial_window, max_minute, step_window))

        # If a pass cap is set, keep only the last N entries (largest windows, closest to full data)
        if max_intermediate_passes > 0 and len(window_sizes) > max_intermediate_passes:
            window_sizes = window_sizes[-max_intermediate_passes:]
            self.log("ML Predictor: Curriculum training - capped to last {} intermediate passes (starting at window={:.1f} days)".format(max_intermediate_passes, window_sizes[0] / day_minutes))

        if not window_sizes:
            # Less data than the initial window — skip curriculum, single pass
            self.log("ML Predictor: Curriculum training - insufficient data ({:.1f} days) for multiple passes, using single-pass training".format(max_minute / day_minutes))
            return self.train(
                load_minutes,
                now_utc,
                pv_minutes=pv_minutes,
                temp_minutes=temp_minutes,
                import_rates=import_rates,
                export_rates=export_rates,
                is_initial=True,
                epochs=epochs,
                time_decay_days=time_decay_days,
                patience=patience,
                validation_holdout_hours=validation_holdout_hours,
                norm_ema_alpha=norm_ema_alpha,
                huber_delta=huber_delta,
                progress_callback=progress_callback,
                stop_callback=stop_callback,
            )

        total_passes = len(window_sizes) + 1  # intermediate passes + final full pass
        self.log("ML Predictor: Curriculum training - {} passes, window {:.1f}->{:.1f} days + final full pass ({:.1f} days)".format(total_passes, window_sizes[0] / day_minutes, window_sizes[-1] / day_minutes, max_minute / day_minutes))

        val_mae = None
        for pass_idx, window in enumerate(window_sizes):
            if self._should_stop(stop_callback):
                return abandon_curriculum("ML Predictor: Curriculum training aborted before pass {}/{} - stop requested".format(pass_idx + 1, total_passes))

            # Slice data to the oldest 'window' minutes.
            # start_minute is the more-recent edge; after re-indexing it becomes key 0.
            # We pass slice_now = now_utc - start_minute to train() so that the
            # re-indexed key 0 maps to the correct wall-clock time, keeping
            # time-of-day and day-of-week features accurate for this slice.
            start_minute = max_minute - window
            slice_now = now_utc - timedelta(minutes=start_minute)
            load_slice = self._slice_data_dict(load_minutes, start_minute, max_minute)
            pv_slice = self._slice_data_dict(pv_minutes, start_minute, max_minute)
            temp_slice = self._slice_data_dict(temp_minutes, start_minute, max_minute)
            import_slice = self._slice_data_dict(import_rates, start_minute, max_minute)
            export_slice = self._slice_data_dict(export_rates, start_minute, max_minute)

            self.log("ML Predictor: Curriculum pass {}/{}: window={:.1f} days ({} hours of data)".format(pass_idx + 1, total_passes, window / day_minutes, window // 60))

            pass_mae = self.train(
                load_slice,
                slice_now,
                pv_minutes=pv_slice,
                temp_minutes=temp_slice,
                import_rates=import_slice,
                export_rates=export_slice,
                is_initial=(pass_idx == 0 and not self.model_initialized),
                epochs=epochs,
                time_decay_days=time_decay_days,
                patience=patience,
                validation_holdout_hours=validation_holdout_hours,
                norm_ema_alpha=norm_ema_alpha,
                huber_delta=huber_delta,
                progress_callback=progress_callback,
                stop_callback=stop_callback,
            )

            if pass_mae is None and self._should_stop(stop_callback):
                return abandon_curriculum("ML Predictor: Curriculum training aborted during pass {}/{} - stop requested".format(pass_idx + 1, total_passes))

            if pass_mae is None:
                self.log("Warn: ML Predictor: Curriculum pass {}/{} failed (insufficient data or training error) - skipping".format(pass_idx + 1, total_passes))
            else:
                val_mae = pass_mae
                self.log("ML Predictor: Curriculum pass {}/{} complete, val_mae={:.4f} kWh".format(pass_idx + 1, total_passes, val_mae))

        # Final pass: full dataset, standard holdout window
        if self._should_stop(stop_callback):
            return abandon_curriculum("ML Predictor: Curriculum training aborted before final pass {}/{} - stop requested".format(total_passes, total_passes))

        self.log("ML Predictor: Curriculum final pass {}/{}: full dataset ({:.1f} days)".format(total_passes, total_passes, max_minute / day_minutes))
        final_mae = self.train(
            load_minutes,
            now_utc,
            pv_minutes=pv_minutes,
            temp_minutes=temp_minutes,
            import_rates=import_rates,
            export_rates=export_rates,
            is_initial=(not self.model_initialized),
            epochs=epochs,
            time_decay_days=time_decay_days,
            patience=patience,
            validation_holdout_hours=validation_holdout_hours,
            norm_ema_alpha=norm_ema_alpha,
            huber_delta=huber_delta,
            progress_callback=progress_callback,
            stop_callback=stop_callback,
        )

        if final_mae is None and self._should_stop(stop_callback):
            return abandon_curriculum("ML Predictor: Curriculum training aborted during final pass {}/{} - stop requested".format(total_passes, total_passes))

        if final_mae is not None:
            val_mae = final_mae

        self.log("ML Predictor: Curriculum training complete, final val_mae={}".format("{:.4f} kWh".format(val_mae) if val_mae is not None else "None (all passes failed)"))
        return val_mae

    def predict(self, load_minutes, now_utc, midnight_utc, pv_minutes=None, temp_minutes=None, import_rates=None, export_rates=None, exog_features=None):
        """
        Generate predictions for the next 48 hours using autoregressive approach.

        Raw 5-min data is aggregated into CHUNK_MINUTES aligned chunks. Each
        prediction step predicts one CHUNK_MINUTES chunk, then feeds that back
        into the lookback window. This reduces noise compared to 5-min resolution.

        Predictions are blended with historical daily patterns to prevent
        autoregressive drift.

        Args:
            load_minutes: Dict of {minute: kwh_per_5min} (positive=historical, pre-converted by load_ml_component)
            now_utc: Current UTC timestamp
            midnight_utc: Today's midnight UTC timestamp
            pv_minutes: Dict of {minute: kwh_per_5min} PV generation (positive=historical, negative=future per-step)
            temp_minutes: Dict of {minute: temperature_celsius}
            import_rates: Dict of {minute: rate_per_kwh}
            export_rates: Dict of {minute: rate_per_kwh}
            exog_features: Optional dict with future exogenous data

        Returns:
            Dict of {minute: cumulative_kwh} keyed at STEP_MINUTES (5-min) intervals.
            Each CHUNK_MINUTES prediction is linearly interpolated into CHUNK_STEPS
            equal 5-min sub-steps so the output matches the standard load_forecast format.
            Returns empty dict on failure.
        """
        if not self.model_initialized or self.weights is None:
            self.log("Warn: ML Predictor: Model not trained, cannot predict")
            return {}

        # Data is already in per-5-min energy format (pre-converted in load_ml_component)
        energy_per_step = load_minutes
        pv_energy_per_step = pv_minutes if pv_minutes else {}
        temp_values = temp_minutes if temp_minutes else {}
        import_rate_values = import_rates if import_rates else {}
        export_rate_values = export_rates if export_rates else {}

        if not energy_per_step:
            self.log("Warn: ML Predictor: No load data available for prediction")
            return {}

        # Compute historical daily patterns at CHUNK_MINUTES resolution for blending
        # Returns 7 DOW-specific patterns (falling back to global when data is sparse)
        daily_patterns = self._compute_daily_pattern(energy_per_step, now_utc)

        # Alignment offset: drop the leading partial chunk so buffers start on a
        # CHUNK_MINUTES clock boundary
        partial_steps = (now_utc.minute % CHUNK_MINUTES) // STEP_MINUTES
        alignment_offset = partial_steps * STEP_MINUTES

        # Build initial lookback buffers at CHUNK_MINUTES resolution (LOOKBACK_STEPS chunks)
        lookback_buffer = []
        pv_lookback_buffer = []
        temp_lookback_buffer = []
        import_rate_buffer = []
        export_rate_buffer = []

        for lb_offset in range(LOOKBACK_STEPS):
            lb_start = alignment_offset + lb_offset * CHUNK_MINUTES
            # Load: sum of CHUNK_STEPS 5-min energy values
            chunk_energy = sum(energy_per_step.get(lb_start + j * STEP_MINUTES, 0) for j in range(CHUNK_STEPS))
            lookback_buffer.append(chunk_energy)
            # PV: sum of 5-min energies over the chunk
            pv_chunk = sum(pv_energy_per_step.get(lb_start + j * STEP_MINUTES, 0) for j in range(CHUNK_STEPS))
            pv_lookback_buffer.append(pv_chunk)
            # Temperature: average over the chunk
            temp_vals = [temp_values.get(lb_start + j * STEP_MINUTES, 0) for j in range(CHUNK_STEPS)]
            temp_lookback_buffer.append(float(np.mean(temp_vals)))
            # Import rate: average over the chunk
            imp_vals = [import_rate_values.get(lb_start + j * STEP_MINUTES, 0) for j in range(CHUNK_STEPS)]
            import_rate_buffer.append(float(np.mean(imp_vals)))
            # Export rate: average over the chunk
            exp_vals = [export_rate_values.get(lb_start + j * STEP_MINUTES, 0) for j in range(CHUNK_STEPS)]
            export_rate_buffer.append(float(np.mean(exp_vals)))

        # Autoregressive prediction loop: predict one CHUNK_MINUTES chunk at a time
        predictions_energy = []
        max_kwh_per_chunk = self.max_load_kw * CHUNK_MINUTES / 60.0
        baseline_floor = 0.01 * CHUNK_STEPS

        # Precompute max historical energy per day-of-week for capping
        max_energy_by_dow = {}
        for dow in range(7):
            pattern = daily_patterns.get(dow, {})
            max_energy_by_dow[dow] = max(pattern.values()) if pattern else max_kwh_per_chunk

        # Blending: model weight decreases linearly from 1.0 to blend_floor
        blend_floor = 0.5

        # Seed previous value from the most recent historical chunk for the step-to-step cap
        prev_energy_value = lookback_buffer[0] if lookback_buffer else baseline_floor

        # Last known exogenous values, carried forward when a forward forecast is missing.
        # Normally it is not: rate_replicate() extends rates past the forecast horizon and
        # publish_rates() emits them to minutes_now + forecast_minutes + 24h, so a healthy
        # system supplies the whole rollout. This guards the case where the source entity
        # is unavailable - before the first plan cycle publishes it, or after a failed rate
        # fetch. Rates and temperature are 3 of the 5 input channels (864 of 1446 features),
        # so filling the gap with 0.0 puts 0 p/kWh and 0 degrees into the network, far
        # outside anything training saw: measured on a real model, the 48-hour rollout then
        # peaks at 1.9 kW against a 10.5 kW true peak. Carrying the last value forward
        # restores it to 9.9 kW, and changes nothing when the forecast is present.
        # PV is left at 0.0: past the solar forecast there is no generation to assume, and
        # holding a daytime value overnight would be worse than zero.
        last_temp_value = temp_lookback_buffer[0] if temp_lookback_buffer else 0.0
        last_import_rate = import_rate_buffer[0] if import_rate_buffer else 0.0
        last_export_rate = export_rate_buffer[0] if export_rate_buffer else 0.0
        exog_carried_steps = 0

        self.log("ML Predictor: Starting autoregressive prediction loop for {} steps ({} hours), prev_energy value {} max_dow {}".format(PREDICT_HORIZON, PREDICT_HORIZON * CHUNK_MINUTES / 60, prev_energy_value, max_energy_by_dow))

        for step_idx in range(PREDICT_HORIZON):
            # Target time: start of the step_idx-th future chunk (newer/recent edge).
            # Uses step_idx (not step_idx+1) to match training, where time features
            # represent the chunk's newer boundary (now_utc - alignment_offset -
            # target_chunk_idx * CHUNK_MINUTES), keeping training and inference aligned.
            target_time = now_utc + timedelta(minutes=step_idx * CHUNK_MINUTES)
            minute_of_day = target_time.hour * 60 + target_time.minute
            day_of_week = target_time.weekday()
            day_of_year = target_time.timetuple().tm_yday
            time_features = self._create_time_features(minute_of_day, day_of_week, day_of_year)

            # Future PV energy: sum of the CHUNK_STEPS 5-min future values for this chunk
            # Future 5-min keys are negative (e.g. -5, -10, ...) going forward in time
            next_pv_value = sum(pv_energy_per_step.get(-(step_idx * CHUNK_MINUTES + (j + 1) * STEP_MINUTES), 0.0) for j in range(CHUNK_STEPS))
            # Future temperature and rates: average over the chunk, holding the last known
            # value wherever the forward forecast has run out rather than dropping to zero
            temp_future, imp_future, exp_future = [], [], []
            for j in range(CHUNK_STEPS):
                future_key = -(step_idx * CHUNK_MINUTES + (j + 1) * STEP_MINUTES)
                if future_key not in import_rate_values and future_key not in temp_values and future_key not in export_rate_values:
                    exog_carried_steps += 1
                last_temp_value = temp_values.get(future_key, last_temp_value)
                last_import_rate = import_rate_values.get(future_key, last_import_rate)
                last_export_rate = export_rate_values.get(future_key, last_export_rate)
                temp_future.append(last_temp_value)
                imp_future.append(last_import_rate)
                exp_future.append(last_export_rate)
            next_temp_value = float(np.mean(temp_future))
            next_import_rate = float(np.mean(imp_future))
            next_export_rate = float(np.mean(exp_future))

            # Combine features: [load_lookback..., pv_lookback..., temp_lookback..., import_rates..., export_rates..., time_features...]
            features = np.concatenate(
                [
                    np.array(lookback_buffer, dtype=np.float32),
                    np.array(pv_lookback_buffer, dtype=np.float32),
                    np.array(temp_lookback_buffer, dtype=np.float32),
                    np.array(import_rate_buffer, dtype=np.float32),
                    np.array(export_rate_buffer, dtype=np.float32),
                    time_features,
                ]
            )
            features = self._add_exog_features(features, exog_features)

            # Normalize and forward pass (inference: no dropout)
            features_norm = self._normalize_features(features.reshape(1, -1), fit=False)
            pred_norm, _, _, _ = self._forward(features_norm)
            pred_energy = self._denormalize_predictions(pred_norm[0])

            # Apply physical constraints
            pred_energy = self._clip_predictions(pred_energy)
            model_pred = float(pred_energy[0])

            # Blend with historical daily pattern for this day-of-week (CHUNK_MINUTES slot)
            slot = (minute_of_day // CHUNK_MINUTES) * CHUNK_MINUTES
            hist_value = daily_patterns[day_of_week].get(slot, model_pred)

            # Linear blend: 100% model at step 0, blend_floor% model at horizon
            progress = step_idx / PREDICT_HORIZON
            model_weight = 1.0 - progress * (1.0 - blend_floor)
            energy_value = model_weight * model_pred + (1.0 - model_weight) * hist_value

            # Cap final value to 5x the maximum historical energy seen for this day-of-week
            energy_value = min(energy_value, 5 * max_energy_by_dow[day_of_week])

            # Cap to 5x the previous step's value to prevent sudden autoregressive jumps
            energy_value = min(energy_value, 5 * prev_energy_value)

            # Re-apply hard constraints after blending
            energy_value = max(baseline_floor, min(energy_value, max_kwh_per_chunk))

            prev_energy_value = energy_value
            predictions_energy.append(energy_value)

            # Shift lookback buffers: insert new prediction at front, drop oldest
            lookback_buffer.insert(0, energy_value)
            lookback_buffer.pop()
            pv_lookback_buffer.insert(0, next_pv_value)
            pv_lookback_buffer.pop()
            temp_lookback_buffer.insert(0, next_temp_value)
            temp_lookback_buffer.pop()
            import_rate_buffer.insert(0, next_import_rate)
            import_rate_buffer.pop()
            export_rate_buffer.insert(0, next_export_rate)
            export_rate_buffer.pop()

        # Only worth reporting when there was exogenous data to carry; a setup with no
        # temperature or rate sensors legitimately runs the whole rollout without any
        if exog_carried_steps and (temp_values or import_rate_values or export_rate_values):
            self.log("ML Predictor: Forward temperature/rate forecast ran out for {} of {} rollout steps, last known values carried forward".format(exog_carried_steps, PREDICT_HORIZON * CHUNK_STEPS))

        # Convert to cumulative kWh format at STEP_MINUTES resolution.
        # Each CHUNK_MINUTES prediction is split into CHUNK_STEPS equal 5-min sub-steps
        # so that the output matches the format expected by fetch_extra_load_forecast
        # (incrementing kWh, one entry per STEP_MINUTES).
        result = {}
        cumulative = 0

        for step_idx in range(PREDICT_HORIZON):
            energy = predictions_energy[step_idx]
            energy_per_substep = energy / CHUNK_STEPS
            for j in range(CHUNK_STEPS):
                minute = step_idx * CHUNK_MINUTES + j * STEP_MINUTES
                cumulative += energy_per_substep
                result[minute] = round(cumulative, 4)

        return result

    def save(self, filepath):
        """
        Save model to file.

        Args:
            filepath: Path to save model (without extension)
        """
        if not self.model_initialized:
            self.log("Warn: ML Predictor: No model to save")
            return False

        try:
            self._restore_training_state()
            # Prepare metadata
            metadata = {
                "model_version": MODEL_VERSION,
                "feature_z_limit": FEATURE_Z_LIMIT,
                "lookback_steps": LOOKBACK_STEPS,
                "output_steps": OUTPUT_STEPS,
                "predict_horizon": PREDICT_HORIZON,
                "hidden_sizes": HIDDEN_SIZES,
                "training_timestamp": self.training_timestamp.isoformat() if self.training_timestamp else None,
                "validation_mae": float(self.validation_mae) if self.validation_mae else None,
                "validation_bias": float(self.validation_bias) if self.validation_bias is not None else None,
                "rollout_mae": float(self.rollout_mae) if self.rollout_mae is not None else None,
                "pattern_mae": float(self.pattern_mae) if self.pattern_mae is not None else None,
                "epochs_trained": self.epochs_trained,
                "learning_rate": self.learning_rate,
                "max_load_kw": self.max_load_kw,
                "dropout_rate": self.dropout_rate,
                "feature_mean": self.feature_mean.tolist() if self.feature_mean is not None else None,
                "feature_std": self.feature_std.tolist() if self.feature_std is not None else None,
                "target_mean": float(self.target_mean) if self.target_mean is not None else None,
                "target_std": float(self.target_std) if self.target_std is not None else None,
                "pv_mean": float(self.pv_mean) if self.pv_mean is not None else None,
                "pv_std": float(self.pv_std) if self.pv_std is not None else None,
            }

            # Save weights and metadata
            save_dict = {
                "metadata_json": json.dumps(metadata),
            }

            for i, (w, b) in enumerate(zip(self.weights, self.biases)):
                save_dict[f"weight_{i}"] = w
                save_dict[f"bias_{i}"] = b

            # Save Adam optimizer state
            for i in range(len(self.weights)):
                save_dict[f"m_weight_{i}"] = self.m_weights[i]
                save_dict[f"v_weight_{i}"] = self.v_weights[i]
                save_dict[f"m_bias_{i}"] = self.m_biases[i]
                save_dict[f"v_bias_{i}"] = self.v_biases[i]

            save_dict["adam_t"] = np.array([self.adam_t])

            np.savez(filepath, **save_dict)
            self._remember_state_file(filepath)
            self.log("ML Predictor: Model saved to {}".format(filepath))
            return True

        except Exception as e:
            self.log("Error: ML Predictor: Failed to save model: {}".format(e))
            return False

    def load(self, filepath):
        """
        Load model from file.

        Args:
            filepath: Path to model file

        Returns:
            True if successful, False otherwise
        """
        try:
            if not os.path.exists(filepath):
                self.log("ML Predictor: No saved model found at {}".format(filepath))
                return False

            data = np.load(filepath, allow_pickle=True)

            # Load metadata
            metadata = json.loads(str(data["metadata_json"]))

            # Check version compatibility
            saved_version = metadata.get("model_version", 0)
            if saved_version != MODEL_VERSION:
                self.log("Warn: ML Predictor: Model version mismatch (saved={}, current={}), retraining from scratch".format(saved_version, MODEL_VERSION))
                return False

            # The weights were trained against inputs bounded at the saved limit; predicting under another would feed them a
            # transform they never saw, so a changed FEATURE_Z_LIMIT retrains too, whether or not MODEL_VERSION was bumped with it
            saved_limit = metadata.get("feature_z_limit")
            if saved_limit != FEATURE_Z_LIMIT:
                self.log("Warn: ML Predictor: Model input limit mismatch (saved={}, current={}), retraining from scratch".format(saved_limit, FEATURE_Z_LIMIT))
                return False

            # Check architecture compatibility
            if metadata.get("lookback_steps") != LOOKBACK_STEPS or metadata.get("output_steps") != OUTPUT_STEPS or metadata.get("hidden_sizes") != HIDDEN_SIZES:
                self.log("Warn: ML Predictor: Architecture mismatch, retraining from scratch")
                return False

            # Load weights
            self.weights = []
            self.biases = []
            self.m_weights = []
            self.v_weights = []
            self.m_biases = []
            self.v_biases = []

            layer_count = len(HIDDEN_SIZES) + 1
            for i in range(layer_count):
                self.weights.append(data[f"weight_{i}"])
                self.biases.append(data[f"bias_{i}"])
                self.m_weights.append(data[f"m_weight_{i}"])
                self.v_weights.append(data[f"v_weight_{i}"])
                self.m_biases.append(data[f"m_bias_{i}"])
                self.v_biases.append(data[f"v_bias_{i}"])

            self.adam_t = int(data["adam_t"][0])
            self.training_state_released = False
            self.adam_buffers = {}

            # Load normalization parameters
            if metadata.get("feature_mean"):
                self.feature_mean = np.array(metadata["feature_mean"], dtype=np.float32)
            if metadata.get("feature_std"):
                self.feature_std = np.array(metadata["feature_std"], dtype=np.float32)
            if metadata.get("target_mean") is not None:
                self.target_mean = metadata["target_mean"]
            if metadata.get("target_std") is not None:
                self.target_std = metadata["target_std"]
            if metadata.get("pv_mean") is not None:
                self.pv_mean = metadata["pv_mean"]
            if metadata.get("pv_std") is not None:
                self.pv_std = metadata["pv_std"]

            # Upgrade old models: ensure minimum std thresholds to prevent extreme normalization
            if self.feature_std is not None:
                n_features = len(self.feature_std)
                old_std = self.feature_std.copy()
                self.feature_std = np.maximum(self.feature_std, self._get_min_std_array(n_features))

                if not np.array_equal(old_std, self.feature_std):
                    upgraded_count = np.sum(old_std != self.feature_std)
                    self.log("ML Predictor: Upgraded {} feature std values to prevent extreme normalization".format(upgraded_count))

            # Load training metadata
            if metadata.get("training_timestamp"):
                self.training_timestamp = datetime.fromisoformat(metadata["training_timestamp"])
            self.validation_mae = metadata.get("validation_mae")
            self.validation_bias = metadata.get("validation_bias", None)
            self.rollout_mae = metadata.get("rollout_mae", None)
            self.pattern_mae = metadata.get("pattern_mae", None)
            self.epochs_trained = metadata.get("epochs_trained", 0)
            # Restore dropout rate; fall back to 0.1 for models saved before this feature
            self.dropout_rate = metadata.get("dropout_rate", 0.1)

            self.model_initialized = True
            # A model only ever reaches disk after a completed training, so a loaded one counts as
            # trained even when it predates training_timestamp being saved
            self.model_trained = True
            self._remember_state_file(filepath)

            self.log(
                "ML Predictor: Model loaded from {} (trained {}, val_mae={:.4f}, val_bias={:+.4f})".format(
                    filepath, self.training_timestamp.strftime("%Y-%m-%d %H:%M") if self.training_timestamp else "unknown", self.validation_mae if self.validation_mae else 0, self.validation_bias if self.validation_bias is not None else 0
                )
            )
            return True

        except Exception as e:
            self.log("Error: ML Predictor: Failed to load model: {}".format(e))
            return False

    def get_model_age_hours(self):
        """Get the age of the model in hours since last training."""
        if self.training_timestamp is None:
            return None

        age = datetime.now(timezone.utc) - self.training_timestamp
        return age.total_seconds() / 3600

    def is_valid(self, validation_threshold=2.0, max_age_hours=48):
        """
        Check if model is valid for predictions.

        Args:
            validation_threshold: Maximum acceptable validation MAE in kWh
            max_age_hours: Maximum model age in hours

        Returns:
            Tuple of (is_valid, reason_if_invalid)
        """
        if not self.model_initialized:
            return False, "not_initialized"

        if self.weights is None:
            return False, "no_weights"

        if not self.model_trained:
            # model_initialized only means _initialize_weights() has run, which it does before the
            # first epoch, so weights alone can still be the random He initialisation. Without this
            # an initial run abandoned or failing before any pass completes would report "active"
            # on a model that has never been trained. Tested separately from
            # training_timestamp, which a model saved before timestamps existed legitimately lacks.
            return False, "not_trained"

        if self.validation_mae is not None and self.validation_mae > validation_threshold:
            return False, "validation_threshold"

        age_hours = self.get_model_age_hours()
        if age_hours is not None and age_hours > max_age_hours:
            return False, "stale"

        return True, None
