# ML Load Prediction

Predbat includes a neural network-based machine learning component that can predict your household energy consumption for the next 48 hours.
This prediction is based on historical load patterns, time-of-day patterns, day-of-week patterns, and optionally PV generation history and temperature forecasts.

## Table of Contents

- [Overview](#overview)
- [How the Neural Network Works](#how-the-neural-network-works)
- [Configuration](#configuration)
- [History Accumulation and the Database](#history-accumulation-and-the-database)
- [Setup Instructions](#setup-instructions)
- [Understanding the Model](#understanding-the-model)
- [Monitoring and Troubleshooting](#monitoring-and-troubleshooting)
- [Rollout Accuracy](#rollout-accuracy)
- [Model Persistence](#model-persistence)
- [Advanced Training Options](#advanced-training-options)

## Overview

The ML Load Prediction component uses a lightweight multi-layer perceptron (MLP) neural network implemented in pure NumPy. It learns from your historical energy consumption patterns and makes predictions about future load.

**Key Features:**

- Predicts 48 hours of load data in 5-minute intervals
- Learns daily and weekly patterns automatically
- Supports historical PV generation data as an input feature
- Supports temperature forecast data for improved accuracy
- Uses historical and future energy import/export rates as input features
- Deep neural network with 3 hidden layers [512, 256, 64 neurons]
- Optimised with He initialisation and AdamW weight decay for robust training
- Automatically trains on historical data (requires at least 1 day, recommended 7+ days; fetches up to `load_ml_max_days_history` days from HA and accumulates up to `load_ml_database_days` days in the on-disk database)
- Fine-tunes periodically (every 2 hours by default) using full dataset to adapt to changing patterns
- Time-weighted training prioritizes recent data while learning from historical patterns
- Model persists across restarts
- Falls back gracefully if predictions are unreliable

## How the Neural Network Works

### Architecture

The ML Load Predictor uses a deep multi-layer perceptron (MLP) with the following architecture:

- **Input Layer**: 1446 features (288 load + 288 PV + 288 temperature + 288 import rates + 288 export rates + 6 time features)
- **Hidden Layers**: 3 layers with [512, 256, 64] neurons using ReLU activation
- **Output Layer**: 1 neuron (predicts next 5-minute step)
- **Total Parameters**: ~889,000 trainable weights

**Optimisation Techniques:**

- **He Initialisation**: Weights initialised using He/Kaiming method (`std = sqrt(2/fan_in)`), optimised for ReLU activations
- **AdamW Optimiser**: Adam optimisation with weight decay (L2 regularization, default 0.01) to prevent overfitting
- **Cosine LR Decay**: Learning rate decays from `lr_max` (0.001) to `lr_min` (0.0001) following a cosine curve over all epochs, reducing oscillation in late training
- **Huber Loss**: Training uses Huber loss (δ=1.35 in normalised space) instead of MSE, which reduces the influence of individual spike events (e.g. EV charging) on the gradient
- **Inverted Dropout**: Random neurons are dropped during training (default rate 0.1) to reduce overfitting; no scaling is needed at inference time
- **Early Stopping**: Training halts when the EMA-smoothed combined metric `val_mae * 0.5 + |val_bias_median|` stops improving. The EMA (α=0.3) smooths out epoch-to-epoch noise caused by stochastic mini-batch sampling. Median bias (rather than mean) is used so a single outlier step cannot prematurely trigger a checkpoint
- **Weighted Samples**: Recent data weighted more heavily (exponential decay over history period)
- **Curriculum Learning**: Initial training begins with the oldest available data and progressively expands the window, so the model builds up general patterns before seeing the full history

### Input Features

The neural network uses several types of input features to make predictions:

1. **Historical Load Lookback**
   - Past 24 hours of energy consumption at 5-minute intervals
   - Helps the network understand recent usage patterns

2. **Historical PV Generation**
   - Past 24 hours of solar PV generation at 5-minute intervals
   - Helps correlate solar production with consumption patterns
   - Requires `pv_today` sensor to be configured

3. **Historical Temperature**
   - Past 24 hours of temperature data at 5-minute intervals
   - Helps correlate temperature with energy usage (heating/cooling)
   - **Requires the Temperature component to be enabled**

4. **Historical Import/Export Energy Rates** (288 + 288 features)
   - Past 24 hours of electricity import rates at 5-minute intervals
   - Past 24 hours of electricity export rates at 5-minute intervals
   - Helps the model learn consumption patterns based on time-of-use pricing
   - Automatically extracted from your configured Octopus Energy tariffs or other rate sources
   - Particularly useful for homes that shift usage to cheaper rate periods

5. **Cyclical Time Features** (6 features)
   - Sin/Cos encoding of minute-of-day (captures daily patterns with 5-min precision)
   - Sin/Cos encoding of day-of-week (captures weekly patterns)
   - Sin/Cos encoding of day-of-year (captures seasonality — winter heating vs summer load profiles)
   - These features help the network understand that 23:55 is close to 00:05, that Sunday is close to Monday, and that December is close to January

### Prediction Process

The model uses an autoregressive approach:

1. Takes the last 24 hours of historical data
2. Predicts the next 5-minute step
3. Adds that prediction to the history window
4. Shifts the window forward and repeats
5. Continues for 576 steps to cover 48 hours

To prevent drift in long-range predictions, the model blends autoregressive predictions with historical daily patterns. The blending uses **day-of-week-aware patterns**: separate average profiles are maintained for each of the 7 days of the week (Monday–Sunday), so the weekend fallback differs from weekday. If a particular day of the week has insufficient data (fewer than 2 complete observations per slot), the global all-days average is used instead.

The model leads at the start of the rollout and its weight decays linearly to 50% at the 48-hour horizon. Whether that hand-over is fast enough for your data is reported rather than adjusted automatically - see [Rollout Accuracy](#rollout-accuracy).

### Forward Rate and Temperature Data

Rates and temperature make up 3 of the 5 input channels (864 of the 1446 features). Normally both are supplied across the whole rollout: rates are extended by `rate_replicate()` and published out past the forecast horizon, and the temperature forecast comes from the Temperature component. Where a forward value is missing anyway - before the first plan cycle has published the rates entity, or after a failed rate fetch - the last known value is carried forward, keeping those inputs in the range the model was trained on. Filling them with zero would feed 0 p/kWh and 0 °C into the network and badly distort the forecast. PV is the exception and is left at zero past the end of the solar forecast, since there is no generation to assume.

If you see `Forward temperature/rate forecast ran out for N of 576 rollout steps` in the log, that is this fallback engaging. A small N at the tail is unremarkable; a large N means your rate or temperature data is not reaching the model, which is worth investigating in its own right.

### Training Process

**Initial Training:**

- Requires at least 1 day of historical data (7+ days recommended, configurable via `load_ml_max_days_history`)
- Fetches up to `load_ml_max_days_history` days (default: 28) from HA, then merges with accumulated database history (up to `load_ml_database_days`, default: 90 days)
- Uses 100 epochs with early stopping (patience=10)
- Batch size: 128 samples
- AdamW optimiser with learning rate 0.001 and weight decay 0.01
- Sample weighting: exponential time decay (recent data weighted more)
- Validates on the last 48 hours of data
- Saves model to disk: `predbat_ml_model.npz`

**CPU use while training:**

Training uses several CPU cores, whatever the `threads` setting in `apps.yaml` (that setting only controls the plan's threads). NumPy's matrix library uses its own threads for the network's matrix products: by default half the CPUs Predbat may use, at least 1 and at most 4, which leaves room for Home Assistant. The optimiser step runs on up to 3 threads, never more than the CPUs Predbat may use, which in a container with a CPU limit is that limit rather than the host's core count. The optimiser's threads exist only while a training runs.

The matrix library reads its thread count once, when it loads, which is before Predbat has read `apps.yaml`, so there is no `apps.yaml` setting for it. If you run Predbat in your own Docker container you can choose the number with environment variables, which Predbat never overrides:

- `OMP_NUM_THREADS` sets it for whichever matrix library NumPy was built with
- `OPENBLAS_NUM_THREADS` (the usual one on Linux and Windows), `MKL_NUM_THREADS` or `VECLIB_MAXIMUM_THREADS` (macOS) set it for that library alone

For example, `docker run -e OPENBLAS_NUM_THREADS=1 ...` keeps the matrix products on one thread, so training takes longer but uses less of the machine at once.

**Regularisation:**

- **Weight Decay**: L2 penalty (0.01) applied to network weights to prevent overfitting
- **Dropout**: 10% of hidden neurons are randomly dropped during each training forward pass (inverted dropout — no scaling needed at inference). Reduces over-reliance on any single neuron.
- **Huber Loss**: The training loss function transitions from quadratic (for small errors) to linear (for large errors) at a threshold of δ=1.35 in normalised space. This makes gradient updates robust to spike events such as EV charging or tumble-dryer loads without requiring them to be filtered out of training data.
- **Early Stopping**: Training halts when the EMA-smoothed combined metric `val_mae * 0.5 + |val_bias_median|` stops improving for more than `patience` consecutive epochs, selecting the best checkpoint seen so far. The EMA smoothing (α=0.3) prevents a single noisy epoch from triggering an early stop or a premature checkpoint. Median bias is used so that a single outlier sample in the validation set cannot dominate the stopping decision.
- **Time-Weighted Samples**: Recent data has higher importance (30-day exponential decay constant, or the age of your oldest data if that is shorter)
    - Today's data: 100% weight
    - 30 days old: 37% weight (e^-1)

### Curriculum Training

The first training on a new or reset dataset uses **curriculum learning** rather than a single pass over all available data. Later fine-tunes do not: see [Fine-tuning](#fine-tuning) below.

**How it works:**

1. The available history is divided into progressively larger windows starting from the oldest data.
2. The smallest window is the oldest 7 days (`ml_curriculum_window_days`); each pass validates on the most recent 48 h (`ml_validation_holdout_hours`) of *that slice*.
3. Each following window is larger by a fixed step of 5 days (`ml_curriculum_step_days`).
4. Only the largest intermediate windows are used, at most 8 (`ml_curriculum_max_passes`), and the final pass then trains on the complete dataset with the same 48-hour holdout.
   With less than 7 days of history there are no intermediate passes and the model is trained in a single pass.

**Why curriculum training?**

Training directly on months of mixed data can make it hard for the network to spot long-run weekly cycles. By starting small and expanding, the model:

- First learns the simplest daily patterns from old data
- Progressively refines those patterns as newer data is added
- Arrives at the final full-data pass with a much better initialisation than random weights would provide

### Fine-tuning

- Runs once the model age reaches the retrain interval (default 2 hours) rather than on a fixed clock tick, so restarts do not reset the interval unnecessarily
- Makes one training pass over the full dataset, without the curriculum: the model is already trained, and the curriculum's smaller windows would leave out the most recent days
- Fetches from HA and merges with accumulated database history (up to `load_ml_database_days` total)
- Uses 30 epochs with early stopping to quickly adapt to recent changes
- Applies same time-weighted sampling to prioritize recent data
- Preserves learned patterns while adapting to new ones
- Same regularization techniques applied as initial training
- Each fine-tune cycle blends the current data's feature statistics (mean/std) with the stored normalisation parameters via an exponential moving average (alpha=0.1).
This lets the model slowly track long-term shifts in feature distributions (e.g. seasonal load changes, new tariff rates) without sudden jumps that could destabilise existing weights.
- Every normalised input is held within 5 standard deviations of its training mean, in training and in prediction. A price far outside anything the model has seen, such as a saving session or an Axle VPP event on an otherwise flat tariff, therefore reaches the network as an unusually high price rather than a value tens of standard deviations out, which could turn the forecast into a flat line.

**Why does fine-tuning use the full dataset?**

Although fine-tuning uses up to 30 epochs (vs 100 per pass for initial training), it still uses the full dataset with time-weighted sampling. This approach:

- **Prevents catastrophic forgetting**: Using only recent data would cause the model to gradually forget older patterns
- **Balances adaptation**: Time weighting ensures recent changes are prioritized while maintaining long-term pattern knowledge
- **Handles seasonal patterns**: A deep history database (default 90 days) helps capture weekly cycles and seasonal trends
- **Provides stability**: The model learns from a broader context, making predictions more robust

With time-weighted sampling, training samples have these relative weights:

- **This week**: 100% - 79%
- **Last week**: 79% - 63%
- **2 weeks ago**: 63% - 50%
- **3-4 weeks ago**: 50% - 39%
- **2-3 months ago**: 14% - 5% (minimal weight, but still contributing to pattern learning)

This allows the model to adapt quickly to recent changes (via time weighting) without losing the benefit of learning from historical patterns.

**Model Validation:**

- Model is validated after each training session
- If validation error exceeds threshold (default 2.0 kWh MAE), predictions are disabled
- Model is considered stale after 48 hours and requires retraining

## Configuration

### Basic Setup

To configure ML load prediction, add to your `apps.yaml`:

```yaml
predbat:
  module: predbat
  class: PredBat

  # Enable ML load prediction
  load_ml_enable: true
  # Use the output data in Predbat (can be false to explore the use without using the data)
  # load_ml_source: true

  # Optional: Maximum days of historical data to fetch from HA on each poll (default: 28)
  # load_ml_max_days_history: 28

  # Optional: Number of days of history to accumulate in the on-disk database (default: 90)
  # load_ml_database_days: 90

  # Optional: Retrain once a day instead of every 2 hours
  # load_ml_retrain_interval_hours: 24
```

**Configuration Parameter Details:**

- `load_ml_enable`: Enables the ML component (required), defaults to false.
- `load_ml_source`: When `true`, Predbat uses ML predictions for battery planning. Set to `false` (the default) to test predictions without affecting battery control
- `load_ml_retrain_interval_hours`: Hours between training cycles, measured from the model's last training time
    - **Default**: 2 hours
    - **Range**: Whole hours from 1 to 48; out-of-range values are clamped to these limits because models become stale after 48 hours
    - **Example**: On slow hardware, set it between `6` and `24` (daily) so that training uses the CPU less often. Avoid `48`: a model older than 48 hours is stale, so it leaves no margin
    - **Trade-off**: A longer interval only slows how quickly a lasting change in your usage is learned. Every prediction still uses your last 24 hours of load and the latest PV, temperature and rate forecasts
    - **Unchanged behaviour**: Initial training still runs after startup once enough data is available; predictions still update every 30 minutes
    - **Apply changes**: Restart Predbat after editing `apps.yaml`; no additional Home Assistant entity is created
- `load_ml_max_days_history`: Optional maximum days of historical data to fetch from Home Assistant on each poll (every 30 minutes)
    - **Default**: 28 days
    - **Minimum**: 7 days
    - **Recommended**: 28 days
    - **Constraint**: Limited by your HA recorder retention period — you cannot fetch more history than HA has stored
    - **When to increase**: If you have very regular weekly patterns or want seasonal awareness
    - **When to decrease**: If your consumption patterns change frequently, or you have limited historical data storage
    - **Note**: Training time increases slightly with more data, but fine-tuning remains fast due to importance-weighted sampling
- `load_ml_database_days`: Optional number of days of history to accumulate and persist in the on-disk database file (`predbat_ml_history.npz`)
    - **Default**: 90 days
    - **How it works**: See [History Accumulation and the Database](#history-accumulation-and-the-database) below
    - **When to increase**: If you want the model to learn long-term seasonal patterns (e.g. summer vs winter)
    - **When to decrease**: To save disk space, or if you prefer the model to forget older patterns faster
    - **Disk usage**: Each day of history uses approximately 5.6 KB (5 channels × 288 steps/day × 4 bytes, plus minimal metadata/format overhead)

### History Accumulation and the Database

The ML component maintains two distinct layers of historical data:

**Live fetch layer** (`load_ml_max_days_history`):
Every 30 minutes the component fetches the most recent N days of sensor history from Home Assistant. This is limited by your HA recorder retention — if HA only stores 14 days then that is all you will get regardless of what `load_ml_max_days_history` is set to.

**Accumulated database layer** (`load_ml_database_days`):
After each successful fetch, the newly fetched data is *merged* with the existing in-memory dataset and saved to `predbat_ml_history.npz`. This means history accumulates over time, well beyond what a single HA fetch can provide. For example with a 14-day HA retention and the default `load_ml_database_days: 90` set, after 90 days of running the model will have 90 days of load history to train on — far more than HA alone could supply.

**How the merge works:**
Before each fetch the existing in-memory data is time-shifted forward so that all keys remain anchored to "minutes ago from now". Fresh data from HA is then merged on top, with the fresh values taking priority for the most recent period. Older keys that have shifted beyond `load_ml_database_days` are dropped.

This means:

- `load_ml_max_days_history` controls how much fresh data is pulled from HA each cycle (bounded by HA retention)
- `load_ml_database_days` controls the total depth of the training dataset that accumulates on disk
- Setting `load_ml_database_days` to 0 disables the database entirely — training only ever uses what entity history HA currently has
- The age reported in logs and the `training_days` attribute reflects the actual depth of the accumulated dataset, computed from the furthest key present in memory

### Recommended: Enable Temperature Predictions

**For best results, enable the Temperature component to provide temperature forecasts:**

```yaml
predbat:
  # ... other config ...

  # Enable temperature predictions (RECOMMENDED for ML load prediction)
  temperature_enable: true

  # Optional: specify coordinates (defaults to zone.home)
  # temperature_latitude: 51.5074
  # temperature_longitude: -0.1278
```

The temperature data significantly improves prediction accuracy for homes with heating/cooling systems, as energy consumption is often correlated with outside temperature.

### Optional: Add PV Generation Data

Your PV data will be picked from the pv_today setting in Predbat already

```yaml
predbat:
  # ... other config ...

  pv_today:
    - sensor.my_solar_generation_today
```

### Optional: Subtract Car Charging

If you have an EV charger set in Predbat then this will be subtracted from predictions.
If this is not set then the default EV charging threshold is used if **switch.predbat_car_charging_hold** is On.

```yaml
predbat:
  # ... other config ...

  # Optional: subtract car charging from load history
  car_charging_energy:
    - sensor.my_ev_charger_energy
```

Other loads listed in [**load_exclude_energy**](apps-yaml.md#excluding-other-loads), such as a heat pump, are subtracted from the load history the model learns from too.

## Setup Instructions

### Step 1: Verify Prerequisites

Before enabling ML load prediction:

1. Ensure you have a `load_today` sensor that tracks cumulative daily energy consumption
2. Optionally configure `pv_today` if you have solar panels
3. **Recommended**: Enable the Temperature component (Temperature Component in components documentation)
4. Ensure you have at least 1 day of historical data (7+ days recommended); the database will accumulate history over time beyond what HA retains
5. Ensure that the computer (or VM) that is running your Home Assistant has sufficient memory. LoadML is quite resource intensive and it's recommended that your HA computer has at least 3 GB of memory allocated. If Predbat doesn't have sufficient memory then it can crash with few diagnostics.

### Step 2: Enable the Component

Add `load_ml_enable: true` to your `apps.yaml` and restart Predbat.

### Step 3: Wait for Initial Training

On startup the component deliberately **defers initial training to the second run cycle**. This design keeps startup fast and avoids running a CPU-heavy training pass before the event loop is fully settled.

What happens on each cycle:

1. **Startup cycle** — load the history database (if present), fetch fresh data from HA, then return. No training yet.
2. **Second cycle (≈ 5 minutes later)** — training fires for the first time because the model has never been trained (`last_train_time` is unset).

The full initial training sequence is:

1. Load the history database and merge with a fresh HA fetch
2. Run curriculum training (progressive window expansion — see [Curriculum Training](#curriculum-training))
3. Validate the model
4. Begin making predictions if validation passes

Check the Predbat logs for training progress:

```text
ML Component: Starting initial training
ML Predictor: Curriculum training - 6 passes, window 7.0->27.0 days + final full pass (28.0 days)
ML Predictor: Training complete, final val_mae=0.0051 kWh val_bias=+0.0010 kWh (+2.0%)
ML Predictor: AR rollout over holdout: ar_mae=0.0135 kWh ar_bias=-0.0030 kWh (-6.2%) [drift vs teacher-forced: +0.0031 kWh]
ML Component: Training successful, val_mae=0.0051 kWh
```

The **AR rollout** line shows how the model performs when predictions feed back into subsequent steps (autoregressive mode, as used in real predictions), compared to the teacher-forced validation MAE. A small drift (< 3× teacher-forced MAE) indicates the model handles its own outputs well.

### Step 4: Monitor Predictions

Once trained, the component publishes predictions to:

- `sensor.predbat_load_ml_forecast` - Contains 48-hour prediction in `results` attribute

You can visualize these predictions in the [Chart view](web-interface.md#charts-view) of the Predbat web interface, or by creating [Apex charts](creating-charts.md) in Home Assistant.

### Step 5: Use Load ML for your load predictions

It is recommended that you leave Load ML running for a period of time, at least a week, to learn your energy use patterns.

Once you are happy with the predictions Load ML is producing you can set Predbat to use Load ML instead of the [days previous](apps-yaml.md#days_previous) load forecasting mechanism.

Before enabling load_ml_source:

- Make sure you do not have [PredAI](https://github.com/springfall2008/predai) enabled at the same time
- In-day adjustment (**switch.predbat_calculate_inday_adjustment**) is ignored while `load_ml_source: true` is set (with `load_ml_enable: true`) to avoid double-counting in-day load

Then set load_ml_source to true in `apps.yaml` so that the Load ML forecast is used in Predbat's planning:

```yaml
  load_ml_source: true
```

## Understanding the Model

### Model Status

The ML component tracks several status indicators:

- **Model Status** (the `status` attribute of `sensor.predbat_load_ml_stats`):
    - `not_initialized` - no model has been trained yet
    - `insufficient_data` - less than 1 day of load history is available, so training is waiting
    - `active` - the model is trained, valid and producing predictions
    - `fallback_validation` - the last training's validation MAE was above the threshold, so predictions are disabled until it retrains
    - `fallback_not_initialized`, `fallback_no_weights`, `fallback_validation_threshold`, `fallback_stale` - the model is unusable (not set up, no weights, MAE above the threshold, or not retrained for 48 hours), so it is not used until it is retrained
- **Validation MAE**: Mean Absolute Error on validation data (see [Understanding MAE](#understanding-mae-mean-absolute-error) for details)
- **Model Age**: How long since the model was last trained

You can check model status on `sensor.predbat_load_ml_stats` (attributes `status`, `mae_kwh` and `model_age_hours`), in the Predbat logs or via the component status page in the web interface.

### What Makes Good Predictions?

Good predictions require:

1. **Sufficient Historical Data**: At least 7 days recommended for stable patterns; training uses the full accumulated database (up to `load_ml_database_days`, default 90 days) merged with recent HA history (up to `load_ml_max_days_history`, default 28 days)
2. **Consistent Patterns**: Regular daily/weekly routines improve accuracy
3. **Temperature Data**: Especially important for homes with electric heating/cooling (requires Temperature component)
4. **Energy Rate Data**: Automatically included - helps model learn consumption patterns based on time-of-use tariffs
5. **PV Generation Data**: If you have solar panels, include `pv_today` sensor for better correlation
6. **Clean Data**: Avoid gaps or incorrect readings in historical data
7. **Recent Training**: Model retrains every `load_ml_retrain_interval_hours` (default 2 hours) using full dataset with time-weighted sampling to adapt to changing patterns

### Understanding MAE (Mean Absolute Error)

The model's accuracy is measured using **MAE (Mean Absolute Error)**, which is the primary metric used for validation and monitoring.

**What is MAE?**

MAE measures the average absolute difference between predicted and actual energy consumption values. For example:

- If the model predicts 0.05 kWh for a 5-minute period and actual consumption is 0.07 kWh, the error is 0.02 kWh
- MAE is the average of these errors across all predictions

**How to interpret MAE:**

- **MAE is in kWh per 5-minute step** - this is the average prediction error for each 5-minute interval
- **Lower is better** - an MAE of 0.01 kWh means predictions are typically off by ±0.01 kWh per 5-minute period
- **To turn it into an average power error, multiply by 12** - 0.01 kWh per 5-minute step is about ±0.12 kW (120 W)
- **Scale matters** - the same MAE means more for a home that uses little electricity than for one that uses a lot, so compare it with your own typical load

**Practical example:**

If your validation MAE is 0.02 kWh per 5-min step:

- Each 5-minute prediction is off by an average of 0.02 kWh
- This translates to roughly ±0.24 kW average power error
- The model learns patterns, so errors tend to cancel out over longer periods

**Why MAE is used:**

- **Easy to interpret**: Errors are in the same units as predictions (kWh)
- **Robust to outliers**: Unlike squared errors, large mistakes don't dominate the metric
- **Practical measure**: Directly relates to how much your battery plan might be affected

### Expected Accuracy

The validation MAE (`mae_kwh`) is measured one step ahead with real data, so it is usually very small - the example logs above show about 0.005 kWh per 5-minute step - and is not a good guide to the accuracy of a forecast hours ahead.
For that, compare `rollout_mae_kwh` with `pattern_mae_kwh` as described in [Rollout Accuracy](#rollout-accuracy): if the model's rollout error is lower than the simple daily-pattern baseline, it is doing better than a historical average.

If validation MAE exceeds the threshold (2.0 kWh per 5-minute step, an average error of 24 kW), predictions are disabled and the model will attempt to retrain. This only catches a model that has failed badly.

## Monitoring and Troubleshooting

### Charts

The Predbat Web Console has two [Load ML charts](web-interface.md#charts-view):

The LoadML chart shows the correlation between your actual house load (in blue) and the Load ML predictions, charting current Load ML prediction (in red), the 1 hour in the future prediction (orange), and the 8 hours future prediction (purple).  You can thus see how accurately Load ML is predicting your house load. Over time as Load ML learns your energy patterns and improves its prediction accuracy the red, blue, orange and purple lines should converge.

<img width="1602" height="971" alt="Predbat LoadML chart showing actual household load and ML predictions 1 hour and 8 hours ahead" src="https://github.com/user-attachments/assets/731ef153-01e4-4ed1-bc5b-df1305d84f41" />

The LoadMLPower chart is similar to the Load ML chart, but also plots actual PV production, predicted PV production and temperature predictions.

### Check Model Status

View training results in the Predbat logs:

```text
ML Component: Starting fine-tune training (2h interval), model age is 2.01 hours
ML Component: Training successful, val_mae=0.0051 kWh
```

The current status, validation MAE and model age are also published as the `status`, `mae_kwh` and `model_age_hours` attributes of `sensor.predbat_load_ml_stats`.

### Rollout Accuracy

`sensor.predbat_load_ml_stats` publishes three error figures, and they measure different things:

The `load_ml_source` attribute reports whether Load ML is selected as Predbat's load forecast source.

| Attribute | What it measures |
|-----------|------------------|
| `mae_kwh` | Teacher-forced, one step ahead with real data in the lookback. Stays small even when the long-range forecast is useless, so do not read it as overall accuracy. |
| `rollout_mae_kwh` | Full autoregressive rollout across the holdout, feeding each prediction back in. This is the number that reflects what you see on the 8-hour chart trace. |
| `pattern_mae_kwh` | The day-of-week daily-pattern baseline over the same holdout, for comparison. |

If `pattern_mae_kwh` is lower than `rollout_mae_kwh`, the network is not beating a simple historical average at range, and the long-range part of the forecast is worth treating with suspicion. Both figures are reported only; neither changes the forecast. The same comparison is logged after each training run:

```text
ML Predictor: Holdout rollout vs daily-pattern baseline: rollout_mae=0.0050 kWh pattern_mae=0.0715 kWh -> long-range forecast led by model
```

### Tracking Normalisation Drift

Each time the model trains (initial fit) or fine-tunes (EMA update), it logs a normalisation stats line that summarises the mean and standard deviation for each input feature group.
Search the logfile for `Normalization stats` (spelt with a z in the log) for this information.

Large shifts in `mean` or `std` for a group (e.g. `import_rate` after a tariff change, or `load` after a new appliance) will be visible here and confirm the EMA is tracking the drift correctly.

### Common Issues

**Issue**: Model never trains

- **Cause**: Insufficient historical data
- **Solution**: Wait until you have at least 1 day of data, preferably 7+ days

**Issue**: Validation MAE too high (predictions disabled)

- **Cause**: Inconsistent load patterns, poor data quality, or insufficient training data
- **Solution**:
    - Ensure historical data is accurate
    - Add temperature data if not already enabled
    - Wait for more historical data to accumulate
    - Check for gaps or anomalies in historical data

**Issue**: Model becomes stale

- **Cause**: No training for 48+ hours
- **Solution**: Check logs for training failures, ensure Predbat is running continuously

**Issue**: Predictions seem inaccurate

- **Cause**: Changing household patterns, insufficient features, or missing temperature data
- **Solution**:
    - Enable temperature predictions for better accuracy
    - Wait for Load ML's fine-tuning to adapt to new patterns
    - Verify historical data quality, check the load_today sensor
    - If you have an EV, check that **switch.predbat_car_charging_hold** is On, **car_charging_energy** is set correctly in `apps.yaml` and that the sensor it is configured to looks correct
    - If a sensor or setting was wrong in the past, the stored history may still hold the faulty days: see [Repairing or resetting the history and model](#repairing-or-resetting-the-history-and-model)
    - Consider adding PV data if you have solar panels

**Issue**: Load ML predicts much greater load than expected

- **Cause**: This usually comes down to which load source Predbat is using for planning:
    - If `load_ml_enable: true` is set, Load ML can train and publish forecasts, but those forecasts are **not** used for planning unless `load_ml_source` is also configured to use them.
    - If Load ML is enabled but `load_ml_source` is still using the classic load source, Predbat will continue to apply the classic in-day adjustment based on the switch setting. In that case, you may see an ML forecast entity, but it is not the forecast driving the plan.
    - If `load_ml_source` is set to use the ML forecast, Predbat uses the ML forecast directly as the planning load source and the classic in-day adjustment is ignored, because that adjustment only applies to the classic load forecast path.
- **Solution**:
    - If you want to use Load ML for planning, ensure both `load_ml_enable: true` is set and `load_ml_source` is configured to use the ML forecast.
    - If you want to keep using the classic load source, review the in-day adjustment setting instead; changes there can affect the planned load even when ML forecasts are visible for monitoring.

### Viewing Predictions

Access predictions via:

1. **Web Interface**: Navigate to the battery plan view to see ML predictions
2. **Home Assistant**: Check `sensor.predbat_load_ml_forecast` and its `results` attribute
3. **Logs**: Look for "ML Component: Training successful" messages, which show each training run's validation MAE

## Model Persistence

Two files are saved to your Predbat config directory:

### `predbat_ml_model.npz` — the trained neural network

This file contains:

- **Network weights and biases**: All 3 hidden layers plus output layer
- **Optimiser state**: Adam momentum terms for continuing fine-tuning
- **Normalization parameters**: Feature and target mean/standard deviation (updated via EMA each fine-tune cycle to track distribution drift)
- **Training metadata**: Epochs trained, timestamp, model version, architecture details

The model is automatically loaded on Predbat restart, allowing predictions to continue immediately without retraining. The EMA-updated normalisation parameters are saved and restored with the model, so drift tracking is preserved across restarts.

**Note**: If you update Predbat and the model architecture or version changes, the old model will be rejected and a new model will be trained from scratch. If the model becomes unstable, choose **Retrain from scratch** on [select.predbat_load_ml_reset](#repairing-or-resetting-the-history-and-model) to force retraining.
The training history in `predbat_ml_history.npz` is kept, so the new model trains on it straight away, and Predbat plans with its normal historical load forecast until training finishes.
Model version 11 (the first Predbat release after v9.9.0) is one such change: models saved by earlier versions are retrained once after the update, because a model trained on unbounded rate spikes can be left predicting a flat line, and bounding the inputs does not repair it.

### `predbat_ml_history.npz` — the accumulated history database

This file is created when `load_ml_database_days` is set (default: 90). It contains:

- **Five data channels**: load, PV, temperature, import rates, export rates — each stored as a dense float32 array covering `load_ml_database_days` days of 5-minute steps
- **Metadata**: Save timestamp, schema version, step size, and data age — used on reload to correctly time-shift the stored data before merging with fresh HA data

On startup the history database is loaded, time-shifted to align with the current time, then merged with a fresh fetch from HA. This means the training dataset immediately benefits from all accumulated history even before any new data arrives.

The saved load has any loads you take out of the history with `load_exclude_energy` already removed. If you change which loads are taken out, the saved history and the model are discarded and training starts again, because the older days would no longer match the new ones.
The same happens when iBoost energy starts or stops being subtracted (`iboost_energy_today` and **switch.predbat_iboost_energy_subtract**).

A history file saved by a version of Predbat that did not record which loads were taken out is kept, as there is nothing to compare, and the next save records your current settings against it.
If you changed `load_exclude_energy` before updating, the older days may therefore still not match and Predbat will not notice: choose **Reset history and model** on [select.predbat_load_ml_reset](#repairing-or-resetting-the-history-and-model) to start again.

Future PV forecast values (negative keys) are never persisted — they are always re-fetched fresh.

**Resetting the database**: Use **select.predbat_load_ml_reset**, described [below](#repairing-or-resetting-the-history-and-model), which works while Predbat is running.
To do it by hand instead, stop Predbat before you delete `predbat_ml_history.npz`: Predbat keeps the history in memory and saves all of it again after each fetch, so a file deleted while it is running comes back with the same data.
The model file is independent and does not need to be deleted at the same time, but if you are clearing out bad data, or the loads taken out of the history have changed, then delete `predbat_ml_model.npz` too.
Otherwise the model that learnt from the old history is kept and only fine-tuned.

### Repairing or resetting the history and model

The history can hold days that were stored wrongly, for example with car charging left in, or a sensor with the wrong scale.
Once those days are older than Home Assistant's own history they can't be read again and corrected, so they stay for up to `load_ml_database_days`.

**select.predbat_load_ml_reset** repairs or resets the history and model without you having to delete any files. Choose an option in Home Assistant, on the Predbat web interface, or from an automation with the `select.select_option` action.
Predbat acts on it once, within about a minute or when any training already in progress ends, then sets the select back to **Off**. What was done is in the Predbat log.
Listing or removing days also sends a notification to your `notify_devices`. Both say how many days of Home Assistant's history could be read, which decides which days count as older than it.

| Option | What it does |
| --- | --- |
| **Off** | Nothing. Choosing it withdraws an option that Predbat has not acted on yet |
| **Retrain from scratch** | Discards the model and keeps the history |
| **List unusual days** | Lists the days that **Remove unusual days** would remove. Nothing is removed |
| **Remove unusual days** | Removes the stored load of the days that look wrong, then retrains from scratch, as the old model has learnt from them |
| **Remove days older than HA's history** | Keeps only the days that can still be read from Home Assistant, then retrains from scratch |
| **Reset history and model** | Discards everything, the same as deleting both files, then starts again with the days that can still be read from Home Assistant |

If there are no days to remove, the model is kept and not retrained. Removed days can't be brought back, so take a copy of `predbat_ml_history.npz` first if you may want them.
Until the new model is trained, your last ML forecast stays in use. If training fails, for example because there are fewer than about 3 days of history left, Predbat plans with its normal historical load forecast.

**Fix the cause first.** Correct the sensor or setting in `apps.yaml` before you remove any days, or new days will be stored wrongly in the same way.

**What counts as unusual**: Each day is compared with the typical (median) level across all the stored days, and is unusual when either:

- the load in any hour is more than 3 kWh above the typical load for that hour of the day, or
- the day's total is more than 10 kWh above the typical daily total

Where your load normally varies a lot from day to day, the margins are larger: 4 times the usual spread, if that is more than 3 kWh or 10 kWh.
At least 7 days of data are needed to say what is typical.

Some limits to know about:

- Use **List unusual days** first and check that you recognise the days as faulty. A real one-off, such as a day with many guests or very cold weather, can be listed too
- Days that are too low are not looked for, only days that are too high
- If most of your stored days are wrong in the same way, then that looks typical and they are not found. Use **Remove days older than HA's history** or **Reset history and model** instead
- Slow car charging is not found hour by hour. A granny charger (a 3-pin plug, at about 2.3 kW), or anything else under about 3 kW, looks like normal household use such as a cooker.
  It is only found when a long session takes the day's total more than 10 kWh above a typical day
- **List unusual days** shows what **Remove unusual days** would remove. If you know that bad days are stored but they aren't listed, use **Reset history and model** (or **Remove days older than HA's history**) to clear them
- Days still inside Home Assistant's history are not removed, as Predbat reads them again with every fetch. If any of them are unusual the log lists them separately: they will be corrected by themselves once the sensor or setting is right
- Training also skips the 24 hours after a removed day, as it needs a full day of load before each point it learns from
- **Remove days older than HA's history** goes by how far back Home Assistant's history could be read at that moment. If that is more than a day less than Predbat's last normal read, then some of the history was probably missed, for example because Home Assistant had just restarted.
  Nothing is removed, and the log and notification say to try again later. They say the same if you choose it before Predbat's first full read after starting, which can take about half an hour
- `load_ml_max_days_history` limits how far back Predbat reads, so days beyond it count as older than Home Assistant's history even if your recorder keeps them

---

## Advanced Training Options

The following internal parameters are set in `load_ml_component.py` and are not currently exposed as `apps.yaml` keys, but are documented here for reference. They can be changed by editing the component directly if needed.

| Parameter | Default | Description |
| --- | --- | --- |
| `ml_curriculum_window_days` | 7 | Size (days) of the smallest curriculum window in the first training |
| `ml_curriculum_step_days` | 5 | Days added to the training window for each subsequent curriculum pass in the first training |
| `ml_curriculum_max_passes` | 8 | Maximum number of intermediate curriculum passes before the final full-data pass in the first training; `0` means unlimited |
| `ml_dropout_rate` | 0.1 | Fraction of hidden neurons randomly dropped during training to reduce over-fitting |
| `ml_weight_decay` | 0.01 | L2 regularization coefficient for AdamW (larger = more regularization) |
| `ml_learning_rate` | 0.001 | Adam optimiser learning rate |
| `ml_epochs_initial` | 100 | Max epochs for initial (full) training; early stopping usually fires first |
| `ml_epochs_update` | 30 | Max epochs for each fine-tune cycle |
| `ml_patience_initial` | 10 | Early-stopping patience (epochs) for initial training |
| `ml_patience_update` | 10 | Early-stopping patience (epochs) for fine-tuning |
| `ml_validation_threshold` | 2.0 | Maximum allowable validation MAE (kWh) before predictions are disabled |
| `ml_max_model_age_hours` | 48 | Hours after which a model is considered stale and requires retraining |
| `ml_time_decay_days` | 30 | Exponential time-decay constant for sample weighting (older samples get lower weight) |
| `ml_validation_holdout_hours` | 48 | Hours of most-recent data held out for validation (not used in training) |
| `ml_huber_delta` | 1.35 | Huber loss transition point in normalised target units; errors below this are penalised quadratically, above it linearly. Lower values make training more robust to spikes; higher values bring it closer to MSE |
| `ml_ema_smoothing_alpha` | 0.3 | EMA alpha applied to the early-stopping metric across epochs (0 = no smoothing, 1 = no memory). Higher values react faster to per-epoch changes but are noisier |
| `ml_lr_decay` | `"cosine"` | Learning rate schedule: `"cosine"` decays from `ml_learning_rate` to 10% of it over all epochs; `None` keeps it constant |

---

## See Also

- [Components Documentation](components.md) - Overview of all Predbat components
- [Configuration Guide](configuration-guide.md) - General configuration guidance
- [Temperature Component](components-energy.md#temperature-api-temperature) - Setup guide for temperature forecasts
- [Customisation Guide](customisation.md) - Advanced customisation options
