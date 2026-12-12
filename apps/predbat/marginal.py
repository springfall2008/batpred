# -----------------------------------------------------------------------------
# Predbat Home Battery System
# Copyright Trefor Southwell 2026 - All Rights Reserved
# This application maybe used for personal use only and not for commercial use
# -----------------------------------------------------------------------------
# fmt off
# pylint: disable=consider-using-f-string
# pylint: disable=line-too-long
# pylint: disable=attribute-defined-outside-init


"""Marginal energy cost calculation.

Computes a matrix of marginal energy costs by running what-if predictions
with extra load injected into different upcoming time windows.
The matrix covers extra-kWh levels across multiple time windows.
"""

from datetime import timedelta
from const import PREDICT_STEP
from prediction import Prediction
from utils import dp2

MARGINAL_EXTRA_KWH_LEVELS = [1, 2, 4, 8]
MARGINAL_EXTRA_KWH_LEVEL_NAMES = ["low", "med", "high", "ev"]  # Example labels for the extra load levels
MARGINAL_TIME_STEP = 2 * 60  # Minutes between the start of one what-if window and the next
MARGINAL_WINDOW_MINUTES = 60  # Length of each what-if window the extra load is injected into
MARGINAL_FORECAST_HOURS_DEFAULT = 12
# A window 24 hours ahead would share its HH:MM matrix key with the "now" window and overwrite it, so the horizon stops at 23 hours
MARGINAL_FORECAST_HOURS_MAX = 23


def marginal_time_offsets(forecast_hours):
    """Return the what-if window offsets in minutes from now: every MARGINAL_TIME_STEP up to and including forecast_hours."""
    return list(range(0, forecast_hours * 60 + 1, MARGINAL_TIME_STEP))


MARGINAL_TIME_OFFSETS = marginal_time_offsets(MARGINAL_FORECAST_HOURS_DEFAULT)
MARGINAL_CHEAP_RANGE_FRACTION = 0.05  # With a 0p or negative minimum, "cheap" is within this fraction of the rate range above it (#5826)


def marginal_thresholds(rate_min, rate_max):
    """
    The (cheap, moderate) marginal cost thresholds for base import rates running from rate_min to rate_max.

    With a positive minimum, cheap is rate_min x 1.2, within 20% of the cheapest rate. Multiplying doesn't widen a 0p
    or negative minimum, though: at a 0p minimum it put the threshold at 0, so only a marginal cost of 0p or less read
    cheap, and at a -5p minimum it put it at -6p, below the cheapest rate, so not even a cost at the minimum did (#5826). There, cheap is instead 5% of the
    range above the minimum, and never below 0p, so a marginal cost of 0p or less always reads cheap.
    """
    if rate_min > 0:
        cheap_threshold = rate_min * 1.2
    else:
        cheap_threshold = max(rate_min + (rate_max - rate_min) * MARGINAL_CHEAP_RANGE_FRACTION, 0.0)
    # "Moderate" if above cheap but below half of max
    moderate_threshold = max(rate_max * 0.5, rate_min * 1.5)
    return cheap_threshold, moderate_threshold


class Marginal:
    """Marginal energy cost calculation mixin.

    Runs what-if scenarios to compute the marginal cost (p/kWh) of consuming
    extra electricity across different upcoming time windows, using the current
    best charge/discharge plan. Results are stored in a matrix and published
    to a Home Assistant sensor.
    """

    def get_marginal_forecast_hours(self):
        """Return marginal_forecast_hours from apps.yaml, clamped to 0..MARGINAL_FORECAST_HOURS_MAX."""
        hours = self.get_arg("marginal_forecast_hours", MARGINAL_FORECAST_HOURS_DEFAULT)
        clamped = min(max(hours, 0), MARGINAL_FORECAST_HOURS_MAX)
        if clamped != hours:
            self.log("Warn: marginal_forecast_hours {} is outside 0-{} - using {}".format(hours, MARGINAL_FORECAST_HOURS_MAX, clamped))
        return clamped

    def marginal_offsets_in_plan(self, offsets):
        """Return the window offsets whose hour of extra load ends inside the recorded plan (end_record).

        run_prediction stops adding up cost at end_record, so load injected after it costs nothing and a
        window straddling it is only part counted - either would publish a falsely cheap cell. The "now"
        window is always kept, as the binary sensors read it.
        """
        kept = [offset for offset in offsets if offset == 0 or offset + MARGINAL_WINDOW_MINUTES <= self.end_record]
        if len(kept) < len(offsets):
            self.log("Marginal costs: plan covers {} minutes (forecast_plan_hours), so only windows up to +{} hours are calculated, not +{} hours".format(self.end_record, kept[-1] // 60, offsets[-1] // 60))
        return kept

    def calculate_marginal_costs(self):
        """Calculate the marginal energy cost matrix.

        Runs an internal baseline prediction (save=None, so standing charges are
        excluded) against the current best plan, then runs N what-if simulations
        with the same save=None conditions. Each side's cost is net of the value of
        the energy left in the battery at the end of the plan, as in compute_metric.
        Taking the delta against the internal baseline ensures both sides are
        computed consistently without the standing-charge offset that is only
        added when save='best'/'base'.

        Results are stored in:
          self.marginal_costs_matrix  - nested dict {kWh_label: {time_label: cost}}
          self.marginal_costs_min     - minimum value across all cells
          self.marginal_costs_max     - maximum value across all cells
          self.marginal_baseline_metric - baseline metric used for delta calculations
        """
        # Run a baseline prediction with the original (unmodified) load and save=None
        # so standing charges are NOT included — matching the what-if simulations exactly.
        # Energy left in the battery at the end of the plan is valued as the planner values it
        # (compute_metric's battery_value term). Without it, extra load the battery covers from
        # energy it would otherwise still hold at end_record costs nothing, and reads as cheap (#5107).
        value_rate = self.battery_value_rate(self.minutes_now + self.end_record)
        baseline_metric = self.marginal_plan_cost(
            self.prediction.run_prediction(
                self.charge_limit_best,
                self.charge_window_best,
                self.export_window_best,
                self.export_limits_best,
                False,
                self.end_record,
            ),
            value_rate,
        )
        self.marginal_baseline_metric = baseline_metric
        self.log("Marginal costs baseline metric (no standing charge): {}".format(baseline_metric))
        # Window offsets from marginal_forecast_hours, cut to the recorded plan, and the actual wall-clock HH:MM label for each
        time_offsets = self.marginal_offsets_in_plan(marginal_time_offsets(self.get_marginal_forecast_hours()))
        time_labels = [(self.now_utc + timedelta(minutes=offset)).strftime("%H:%M") for offset in time_offsets]
        self.marginal_time_offsets = time_offsets
        self.marginal_time_labels = time_labels
        matrix = {}
        all_costs = []

        # Every cell below builds a Prediction that differs from the others only in its load, so the
        # kernel context's load-independent arrays - rates, PV, temperature caps, carbon, car slots
        # over the whole horizon - are built once here and reused instead of once per cell.
        kernel_static_cache = {}

        for extra_kwh in MARGINAL_EXTRA_KWH_LEVELS:
            matrix[extra_kwh] = {}
            # Convert kWh/hour extra load to kWh per 5-minute step
            extra_per_step = extra_kwh * PREDICT_STEP / 60.0

            for idx, offset in enumerate(time_offsets):
                time_label = time_labels[idx]

                # Copy the load forecast to avoid mutating shared data - it is a flat minute -> kWh
                # dict, so a shallow copy is a full copy and deepcopy only walked it more slowly
                modified_load = dict(self.load_minutes_step)

                # Inject extra load into the 1-hour window starting at `offset` minutes from now
                for minute in range(offset, offset + MARGINAL_WINDOW_MINUTES, PREDICT_STEP):
                    if minute in modified_load:
                        modified_load[minute] += extra_per_step

                # Create a fresh Prediction with the modified load.
                # No need to include 10% extra load as we only run normal simulations.
                # With the baseline's car slot cancel table, so a slot the plan cancels for an export stays cancelled in
                # both and the difference is the extra load alone (None, so nothing, with the switch off)
                pred = Prediction(
                    self,
                    self.pv_forecast_minute_step,
                    self.pv_forecast_minute_step,
                    modified_load,
                    modified_load,
                    kernel_static_cache=kernel_static_cache,
                    car_charging_slots=self.car_charging_slots_model(),
                    car_cancel=self.prediction.car_cancel,
                )

                # Run prediction against the current best charge/discharge plan, no save to HA
                new_metric = self.marginal_plan_cost(
                    pred.run_prediction(
                        self.charge_limit_best,
                        self.charge_window_best,
                        self.export_window_best,
                        self.export_limits_best,
                        False,
                        self.end_record,
                    ),
                    value_rate,
                )

                # Marginal cost in currency units per kWh = delta metric / extra kWh
                marginal_cost = dp2((new_metric - baseline_metric) / extra_kwh)
                matrix[extra_kwh][time_label] = marginal_cost
                all_costs.append(marginal_cost)

        self.marginal_costs_matrix = matrix
        self.marginal_costs_min = min(all_costs) if all_costs else 0.0
        self.marginal_costs_max = max(all_costs) if all_costs else 0.0
        self.log("Marginal energy costs matrix computed: min={} max={}".format(self.marginal_costs_min, self.marginal_costs_max))

        # Record actual grid import/export rate at each time window
        grid_import = {}
        grid_export = {}
        for idx, offset in enumerate(time_offsets):
            minute = self.minutes_now + offset
            grid_import[time_labels[idx]] = dp2(self.rate_import.get(minute, 0))
            grid_export[time_labels[idx]] = dp2(self.rate_export.get(minute, 0))
        self.marginal_grid_import = grid_import
        self.marginal_grid_export = grid_export
        self.publish_marginal_costs()

    def marginal_plan_cost(self, result, value_rate):
        """Return a run_prediction result's cost less the value of what the plan leaves stored.

        Mirrors the battery_value term of compute_metric (plan.py) - keep the two in step: the
        battery's end SoC and any iBoost energy, each scaled as the planner scales them, valued at
        value_rate. Only that term is applied; metric_keep, battery cycle and carbon are planner
        steering penalties rather than money, so a marginal cost leaves them out.
        """
        cost, soc, final_iboost = result[0], result[5], result[9]
        return cost - (soc * self.metric_battery_value_scaling + final_iboost * self.iboost_value_scaling) * value_rate

    def publish_marginal_costs(self):
        """Publish the marginal energy cost matrix as a Home Assistant sensor.

        The sensor state is the 1kWh/now cell (most immediate scenario).
        The full matrix is stored in the 'matrix' attribute.
        """
        if not getattr(self, "marginal_costs_matrix", None):
            return

        # State = most immediate cell: 1 extra kWh at the first (current) time window
        first_time_label = getattr(self, "marginal_time_labels", [""])[0]
        state_value = self.marginal_costs_matrix.get(1, {}).get(first_time_label, 0)

        attributes = {
            "friendly_name": "Marginal Energy Costs",
            "icon": "mdi:cash-plus",
            "state_class": "measurement",
            "unit_of_measurement": self.currency_symbols[1],
            "matrix": self.marginal_costs_matrix,
            "baseline_metric": dp2(getattr(self, "marginal_baseline_metric", 0)),
            "grid_import": getattr(self, "marginal_grid_import", {}),
            "grid_export": getattr(self, "marginal_grid_export", {}),
            "grid_import_now": dp2(self.rate_import.get(self.minutes_now, 0)),
            "grid_export_now": dp2(self.rate_export.get(self.minutes_now, 0)),
            "rate_min": dp2(self.rate_min_base),
            "rate_max": dp2(self.rate_max_base),
            "import_rate_base": (dp2(self.rate_import_base[self.minutes_now]) if self.minutes_now in self.rate_import_base else None),
            "export_rate_base": (dp2(self.rate_export_base[self.minutes_now]) if self.minutes_now in self.rate_export_base else None),
            "timestamp": self.now_utc.isoformat(),
        }

        # Base tariff, not rate_min/rate_max: a free session zeroes rate_min, so nothing could ever read as cheap (#5382)
        min_import_cost = self.rate_min_base
        max_import_cost = self.rate_max_base

        cheap_threshold, moderate_threshold = marginal_thresholds(min_import_cost, max_import_cost)

        for state_name in MARGINAL_EXTRA_KWH_LEVEL_NAMES:
            state_value = self.marginal_costs_matrix.get(MARGINAL_EXTRA_KWH_LEVELS[MARGINAL_EXTRA_KWH_LEVEL_NAMES.index(state_name)], {}).get(first_time_label, 0)
            is_cheap = state_value <= cheap_threshold
            is_moderate = not is_cheap and state_value <= moderate_threshold
            attributes["rate_now_{}_consumption".format(state_name)] = state_value

            self.dashboard_item(
                "binary_sensor.{}_marginal_rate_now_{}_is_cheap".format(self.prefix, state_name),
                state="on" if is_cheap else "off",
                attributes={"cost": state_value, "icon": "mdi:cash-check", "friendly_name": "{} consumption now is cheap".format(state_name.capitalize())},
            )
            self.dashboard_item(
                "binary_sensor.{}_marginal_rate_now_{}_is_moderate".format(self.prefix, state_name),
                state="on" if is_moderate else "off",
                attributes={"cost": state_value, "icon": "mdi:cash-alert", "friendly_name": "{} consumption now is moderate".format(state_name.capitalize())},
            )

        state_value = self.marginal_costs_matrix.get(1, {}).get(first_time_label, 0)
        self.dashboard_item(
            "sensor." + self.prefix + "_marginal_energy_costs",
            state=dp2(state_value),
            attributes=attributes,
        )
