# -----------------------------------------------------------------------------
# Predbat Home Battery System
# Copyright Trefor Southwell 2026 - All Rights Reserved
# This application maybe used for personal use only and not for commercial use
# -----------------------------------------------------------------------------
# fmt off
# pylint: disable=consider-using-f-string
# pylint: disable=line-too-long
# pylint: disable=attribute-defined-outside-init


"""Minute-by-minute battery simulation engine.

Implements the core prediction model that simulates energy flows (PV generation,
load consumption, battery charge/discharge, grid import/export) for each minute
of the forecast period. Used by the optimiser to evaluate different charge/discharge
plans and select the one with the lowest cost metric.
"""

import time
from datetime import timedelta
from const import (
    CURTAIL_MODE_OFF,
    CURTAIL_MODE_SOLAR_OFF,
    CURTAIL_MODE_EXCESS_NEGATIVE_BUY,
    KEEP_TARGET_MIN_RATE,
    PREDICT_STEP,
    PV_SCENARIO_NOMINAL,
    PV_SCENARIO_PV10,
    PV_SCENARIO_PV90,
    RUN_EVERY,
    TIME_FORMAT,
    EXPORT_LIMIT_FREEZE,
    EXPORT_LIMIT_IDLE,
    EXPORT_MODE_TARGET,
    EXPORT_MODE_FREEZE,
    EXPORT_MODE_IDLE,
)

from utils import (
    fleet_curves_cached,
    fleet_charge_windows_ahead,
    fleet_charge_opens_in,
    FLEET_CHARGE_SOON_INTERVALS,
    fleet_limited_rate_curve,
    remove_intersecting_windows,
    rate_curve_function,
    find_charge_rate,
    calc_percent_limit,
    in_iboost_slot,
    in_car_slot,
    export_mode_of,
    export_power_of,
    export_target_of,
    pack_export_limit,
)
from car_cancel import cancelled_mask, step_reverted
from prediction_batch import EXPORT_FLOOR_SCENARIOS, PredictionBatch, export_end_soc_from_series, floor_export_limits, prediction_cache_key
from battery_rate_grid import rate_grid_curve
from prediction_kernel import create_kernel_context, kernel_supported, release_export_limit_buffers, run_prediction_kernel

# The limit an inactive export window reads as. Built once at import rather than per minute:
# run_prediction consults it on every step of the horizon for every simulation.
IDLE_EXPORT_LIMIT = pack_export_limit(EXPORT_MODE_IDLE)

# A hold above BAND_HOLD_MIN_PERCENT and below BAND_HOLD_ROUND_UP_PERCENT is one a Powerwall cannot keep flat: it runs
# it as a sawtooth of battery discharge and grid top-ups (teslemetry._settable_reserve, #6423). The same values as
# teslemetry's SIGNAL_MAX_SETTABLE_RESERVE and SIGNAL_HOLD_ROUND_UP_PERCENT, which a test holds them to.
BAND_HOLD_MIN_PERCENT = 80
BAND_HOLD_ROUND_UP_PERCENT = 97


def get_diff(battery_draw, pv_dc, pv_ac, load_yesterday, inverter_loss, inverter_loss_recp):
    """
    Get AC output difference
    """
    battery_balance = battery_draw + pv_dc
    battery_balance = battery_balance * inverter_loss if battery_balance > 0 else battery_balance * inverter_loss_recp
    diff = load_yesterday - battery_balance - pv_ac
    return diff


def site_import_charge_max(pv_now, site_load, site_import_limit, inverter_loss, inverter_loss_ac, inverter_hybrid, inverter_limit):
    """
    The most the battery can charge this step while the site's grid import stays within site_import_limit (#5490).

    site_load is everything else on the site's grid connection this step (house load and any car, including a car
    outside the CT clamp). House and car are never reduced, so the battery gets the import they leave.
    AC coupled: PV reaches the house on the AC side whatever the battery does, so the grid headroom plus that PV can charge it.
    Hybrid: the battery can take all the PV on the DC side plus the grid headroom. If the house and car alone are over
    the limit, the battery gives PV up to the house until the import fits, but no more than the inverter can pass to
    the AC side: PV it cannot pass stays in the battery, as giving that up would only clip it.
    """
    headroom = site_import_limit - site_load
    if not inverter_hybrid:
        return max((headroom + pv_now * inverter_loss_ac) * inverter_loss, 0)
    if headroom >= 0:
        return pv_now + headroom * inverter_loss
    return max(pv_now + headroom / inverter_loss_ac, pv_now - inverter_limit * inverter_loss / inverter_loss_ac, 0)


def get_total_inverted(battery_draw, pv_dc, pv_ac, inverter_loss, inverter_hybrid):
    """
    Get total inverter power
    """
    battery_balance = battery_draw + pv_dc

    if battery_balance > 0:
        total_inverted = battery_balance
    else:
        total_inverted = abs(battery_balance) / inverter_loss

    if inverter_hybrid:
        total_inverted = total_inverted + pv_ac / inverter_loss

    return total_inverted


def pv_power_after_clipping(pv_power, clipped_steps, step):
    """
    Return the pv_power series (kW by timestamp) less the solar clipped in each step (kWh, in the same order).

    pv_power averages each step with the one after it, so the clipping is averaged the same way: subtracting one
    step's clipping alone would not line up when the cloud model alternates high and low steps.
    """
    result = {}
    for index, (stamp, power) in enumerate(pv_power.items()):
        clipped = sum(clipped_steps[index : index + 2]) * (60 / (2 * step))
        result[stamp] = max(round(power - clipped, 3), 0)
    return result


class Prediction(PredictionBatch):
    """
    Class to hold prediction input and output data and the run function
    """

    def __init__(
        self,
        base=None,
        pv_forecast_minute_step=None,
        pv_forecast_minute10_step=None,
        load_minutes_step=None,
        load_minutes_step10=None,
        pv_forecast_minute90_step=None,
        load_minutes_step90=None,
        soc_kw=None,
        soc_max=None,
        kernel_static_cache=None,
        car_charging_slots=None,
        car_cancel=None,
        fleet_curves=True,
    ):
        """Build a Prediction, optionally copying simulation state from a base PredBat instance.

        pv_forecast_minute90_step and load_minutes_step90 fall back to the nominal step arrays when None, so
        every existing call site that never requests the pv90 scenario keeps working unchanged.

        kernel_static_cache is passed straight through to create_kernel_context, for a caller building
        several Predictions that differ only in their load forecast; see that function for the contract.

        car_charging_slots, when given, replaces base.car_charging_slots - the live plan passes
        car_charging_slots_model() so a car charging now outside its plan is modelled too.

        car_cancel, when given, is the car_cancel.CarCancelTable for those slots: a target export over a slot in
        it cancels that slot in the prediction. Only the live plan passes one; None leaves the engine unchanged.

        fleet_curves=False leaves the fleet power curves out even when fleet_power_curves_enable is on. They are derived from the live
        inverters' state and today's charge windows, so a simulation of another day or of other hardware (yesterday's replay, the annual
        simulation) passes False and keeps the single aggregate battery.
        """
        # Set before the kernel context is built below, which copies the table into it
        self.car_cancel = car_cancel
        if base:
            self.minutes_now = base.minutes_now
            self.log = base.log
            self.time_abs_str = base.time_abs_str
            self.forecast_minutes = base.forecast_minutes
            self.midnight_utc = base.midnight_utc
            self.soc_kw = soc_kw if soc_kw is not None else base.soc_kw
            self.soc_max = soc_max if soc_max is not None else base.soc_max
            self.export_today_now = base.export_today_now
            self.import_today_now = base.import_today_now
            self.load_minutes_now = base.load_minutes_now
            self.pv_today_now = base.pv_today_now
            self.iboost_today = base.iboost_today
            self.charge_rate_now = base.charge_rate_now
            self.discharge_rate_now = base.discharge_rate_now
            self.cost_today_sofar = base.cost_today_sofar
            self.carbon_today_sofar = base.carbon_today_sofar
            self.debug_enable = base.debug_enable
            self.num_cars = base.num_cars
            self.car_charging_soc = base.car_charging_soc
            self.car_charging_soc_next = base.car_charging_soc_next
            self.car_charging_loss = base.car_charging_loss
            self.car_energy_reported_load = base.car_energy_reported_load
            self.reserve = base.reserve
            self.metric_standing_charge = base.metric_standing_charge
            self.set_charge_freeze = base.set_charge_freeze
            self.set_reserve_enable = base.set_reserve_enable
            self.set_export_freeze = base.set_export_freeze
            self.set_export_freeze_only = base.set_export_freeze_only
            self.set_discharge_during_charge = base.set_discharge_during_charge
            self.set_read_only = base.set_read_only
            self.set_charge_low_power = base.set_charge_low_power
            self.set_export_low_power = base.set_export_low_power
            self.set_charge_window = base.set_charge_window
            self.set_export_window = base.set_export_window
            self.charge_low_power_margin = base.charge_low_power_margin
            self.low_power_pv_threshold_w = base.low_power_pv_threshold_w
            self.set_charge_low_power_solar_full_rate = base.set_charge_low_power_solar_full_rate
            # The live plan passes car_charging_slots_model(), which adds a car charging now outside its plan;
            # anything else - a replay of yesterday, the annual model - takes the car plan as it stands
            self.car_charging_slots = car_charging_slots if car_charging_slots is not None else base.car_charging_slots
            # Model-facing car charge limit (#4967): fetch raises this above the real limit for cars
            # following an Octopus Intelligent dispatch plan with consider_full off, making the fill
            # clamp in predict() (and in the C++ kernel, whose context is built from this attribute)
            # inert for them without predict() knowing anything about the tariff. None - including a
            # replayed debug dump from before this attribute existed - means use the real limits.
            self.car_charging_limit = base.car_charging_limit_model if base.car_charging_limit_model is not None else base.car_charging_limit
            self.car_charging_from_battery = base.car_charging_from_battery
            self.iboost_enable = base.iboost_enable
            self.iboost_on_export = base.iboost_on_export
            self.iboost_prevent_discharge = base.iboost_prevent_discharge
            self.carbon_enable = base.carbon_enable
            self.iboost_next = base.iboost_next
            self.iboost_max_energy = base.iboost_max_energy
            self.iboost_max_power = base.iboost_max_power
            self.iboost_min_power = base.iboost_min_power
            self.iboost_min_soc = base.iboost_min_soc
            self.iboost_solar = base.iboost_solar
            self.iboost_solar_excess = base.iboost_solar_excess
            self.iboost_charging = base.iboost_charging
            self.iboost_plan = base.iboost_plan
            self.iboost_gas = base.iboost_gas
            self.iboost_gas_export = base.iboost_gas_export
            self.iboost_gas_scale = base.iboost_gas_scale
            self.iboost_rate_threshold = base.iboost_rate_threshold
            self.iboost_rate_threshold_export = base.iboost_rate_threshold_export
            self.rate_gas = base.rate_gas
            self.inverter_loss = base.inverter_loss
            self.inverter_freeze_export_discharge_rate = base.inverter_freeze_export_discharge_rate
            self.inverter_hybrid = base.inverter_hybrid
            self.inverter_limit = base.inverter_limit
            self.export_limit = base.export_limit
            self.curtail_mode = base.curtail_mode
            self.pv_ac_limit = base.pv_ac_limit
            self.site_import_limit = base.site_import_limit
            self.battery_rate_min = base.battery_rate_min
            self.battery_rate_max_charge = base.battery_rate_max_charge
            self.battery_rate_max_charge_dc = base.battery_rate_max_charge_dc
            self.battery_rate_max_discharge = base.battery_rate_max_discharge
            self.battery_rate_max_export = base.battery_rate_max_export
            self.battery_charge_rate_grid, self.battery_discharge_rate_grid = base.rate_grids()
            # Several inverters: what the fleet can deliver at each aggregate SoC from where its inverters are now (#830)
            self.fleet_charge_fractions, self.fleet_discharge_fractions = (None, None)
            self.fleet_soon_minutes = 0
            self.fleet_stage_info = []
            self.fleet_stage_ends = []
            self.fleet_charge_stages = []
            self.fleet_discharge_stages = []
            self.fleet_cache_stats = [0, 0]
            self.fleet_build_seconds = 0.0
            self.fleet_demand_load_dependent = False
            if base.fleet_power_curves_enable and fleet_curves:
                fleet_start = time.perf_counter()
                inverters = base.inverters
                stages = fleet_charge_windows_ahead(base.charge_window_best, base.minutes_now)
                charge_windows = base.charge_window_best
                self.fleet_soon_minutes = FLEET_CHARGE_SOON_INTERVALS * base.plan_interval_minutes
                demand_sequence = list(base.fleet_demand_sequence)
                self.fleet_demand_load_dependent = bool(demand_sequence)
                export_windows = base.export_window_best

                def fleet_drain(offset):
                    """
                    kWh the house takes from the fleet between this offset and the next export window opening, if that is a while off
                    """
                    wait = fleet_charge_opens_in(export_windows, base.minutes_now + offset)
                    if not demand_sequence or wait is None or wait <= self.fleet_soon_minutes:
                        return 0.0
                    return sum(max(load_minutes_step.get(m, 0) - pv_forecast_minute_step.get(m, 0), 0) for m in range(offset, offset + wait, 5))

                soon_now = self.fleet_charge_soon(charge_windows, base.minutes_now)
                drain_now = fleet_drain(0)
                self.fleet_charge_fractions, self.fleet_discharge_fractions = fleet_curves_cached(self.fleet_curve_cache(base), inverters, self.soc_kw, stats=self.fleet_cache_stats, charge_soon=soon_now, drain=drain_now, demand_sequence=demand_sequence)
                self.fleet_stage_info.append((0, 0, soon_now, drain_now, self.fleet_charge_fractions, self.fleet_discharge_fractions))
                if self.fleet_discharge_fractions is not None:
                    # Today's imbalance holds until the first charge window long enough to level the fleet; after each window the
                    # inverters are where all the charge so far leaves them (the most the windows allow, as the curves are made before the plans)
                    self.fleet_stage_ends = [end for end, _ in stages]
                    staged = []
                    for end, minutes in stages:
                        soon = self.fleet_charge_soon(charge_windows, base.minutes_now + end)
                        drain = fleet_drain(end)
                        curve = fleet_curves_cached(self.fleet_curve_cache(base), inverters, self.soc_kw, stats=self.fleet_cache_stats, charge_minutes=minutes, charge_soon=soon, drain=drain, demand_sequence=demand_sequence)
                        staged.append(curve)
                        self.fleet_stage_info.append((end, minutes, soon, drain, curve[0], curve[1]))
                    self.fleet_charge_stages = [curve[0] for curve in staged]
                    self.fleet_discharge_stages = [curve[1] for curve in staged]
                self.fleet_build_seconds = time.perf_counter() - fleet_start
            self.battery_temperature = base.battery_temperature
            self.battery_temperature_prediction = base.battery_temperature_prediction
            self.battery_rate_max_scaling = base.battery_rate_max_scaling
            self.battery_rate_max_scaling_discharge = base.battery_rate_max_scaling_discharge
            self.battery_loss = base.battery_loss
            self.battery_loss_discharge = base.battery_loss_discharge
            self.best_soc_keep = base.best_soc_keep
            self.best_soc_keep_weight = base.best_soc_keep_weight
            self.best_soc_min = base.best_soc_min
            self.car_charging_battery_size = base.car_charging_battery_size
            self.rate_import = base.rate_import
            self.rate_export = base.rate_export
            # Curtailment goes by the planner's rates, also while the plan is published on the saving session display rates
            self.curtail_rate_import, self.curtail_rate_export = base.planner_rates()
            self.io_adjusted = base.io_adjusted
            self.io_confirmed_credit = base.io_confirmed_credit
            # The tariff's own highest import rate, without event rewards - the floor for a dispatch that goes away
            self.rate_max = base.rate_import_tariff_max
            self.pv_forecast_minute_step = pv_forecast_minute_step
            self.pv_forecast_minute10_step = pv_forecast_minute10_step
            self.load_minutes_step = load_minutes_step
            self.load_minutes_step10 = load_minutes_step10
            self.pv_forecast_minute90_step = pv_forecast_minute90_step if pv_forecast_minute90_step is not None else pv_forecast_minute_step
            self.load_minutes_step90 = load_minutes_step90 if load_minutes_step90 is not None else load_minutes_step
            self.carbon_intensity = base.carbon_intensity
            self.all_active_keep = base.all_active_keep
            self.all_active_keep_max = base.all_active_keep_max
            self.iboost_running = False
            self.iboost_running_solar = False
            self.iboost_running_full = False
            self.inverter_can_charge_during_export = base.inverter_can_charge_during_export
            self.inverter_support_feedin_first = base.inverter_support_feedin_first
            self.inverter_reserve_full_only_above_80 = base.inverter_reserve_full_only_above_80
            self.prediction_cache_enable = base.prediction_cache_enable
            self.prediction_cache = {}
            self.plan_interval_minutes = base.plan_interval_minutes
            self.export_charge_slot_minutes = base.export_charge_slot_minutes()
            self.charge_scaling10 = base.charge_scaling10

            # C++ prediction kernel context (0 = kernel unavailable, Python engine is used)
            self.prediction_kernel_enable = getattr(base, "prediction_kernel_enable", False)
            self.kernel_handle = 0
            if self.prediction_kernel_enable:
                # The fleet's discharge curves allow for the house load running the fleet down before a far-off export, so with a demand
                # sequence set they differ between contexts that differ in their load, which is what a shared static cache must not do
                shared_cache = None if self.fleet_demand_load_dependent else kernel_static_cache
                self.kernel_handle = create_kernel_context(self, static_cache=shared_cache)

        # Outside the `if base:` block on purpose: a Prediction built without a base is still a valid
        # object and its first enqueue_prediction would otherwise raise AttributeError
        self.pending_batch = []
        # Trials prepared for the pending batch, shared by the scenarios of each trial - see PredictionBatch.shared_trial
        self.trial_memo = {}
        self.batch_threads = 1
        # Window-end SoCs for cached results that were asked for them, keyed on the same hash as
        # prediction_cache (whose entries drop the SoC series)
        self.prediction_cache_export_end = {}

    def release_caches(self):
        """Drop the memoised results of the plan search once it is over.

        The caches only serve the search that built them: calculate_plan builds a new Prediction every cycle, so
        nothing reads them in a later cycle, and a run after this simply simulates again (the same engine gives the
        same result). Dropping them now, rather than when the next cycle replaces this object, lets the rest of
        the cycle reuse their memory - about 8 MB of small tuples and SoC lists on a typical plan.
        """
        self.prediction_cache = {}
        self.prediction_cache_export_end = {}
        self.trial_memo = {}
        release_export_limit_buffers()

    def _prepare_single(self, charge_limit, export_limits):
        """Copy the caller's limit lists for a single-scenario trial - shared by thread_run_prediction_single and the batch path.

        The copy used to live in Plan.launch_run_prediction_single. It is kept here because the batch
        path does not read these lists until the batch is flushed, so a trial has to own the copy it
        will eventually be simulated from rather than share the caller's list.
        """
        return list(charge_limit), list(export_limits)

    def _prepare_single_queued(self, charge_limit, export_limits):
        """_prepare_single for a queued trial: copied once per batch and shared by the trial's scenarios (see shared_trial)"""
        key = ("single", id(charge_limit), id(export_limits))
        return self.shared_trial(key, (charge_limit, export_limits), lambda: self._prepare_single(charge_limit, export_limits))

    def _prepare_charge(self, try_soc, window_n, charge_limit, all_n):
        """Build the trial charge limits - shared by thread_run_prediction_charge/_charge_min_max and the batch path"""
        try_charge_limit = charge_limit.copy()
        if all_n:
            for set_n in all_n:
                try_charge_limit[set_n] = try_soc
        else:
            try_charge_limit[window_n] = try_soc
        return try_charge_limit

    def _prepare_charge_queued(self, try_soc, window_n, charge_limit, all_n):
        """_prepare_charge for a queued trial: prepared once per batch and shared by the trial's scenarios (see shared_trial)"""
        key = ("charge", id(charge_limit), try_soc, window_n, tuple(all_n) if all_n else None)
        return self.shared_trial(key, (charge_limit,), lambda: self._prepare_charge(try_soc, window_n, charge_limit, all_n))

    def _prepare_export_queued(self, this_export_limit, start, window_n, export_window, export_limits, all_n):
        """_prepare_export for a queued trial: prepared once per batch and shared by the trial's scenarios (see shared_trial)"""
        key = ("export", id(export_window), id(export_limits), this_export_limit, start, window_n, tuple(all_n) if all_n else None)
        return self.shared_trial(key, (export_window, export_limits), lambda: self._prepare_export(this_export_limit, start, window_n, export_window, export_limits, all_n))

    def thread_run_prediction_single(self, charge_limit, charge_window, export_window, export_limits, pv_scenario, end_record, step):
        """Run one single-scenario prediction now and return its result.

        Nothing runs in a Python thread any more: this is the direct synchronous path, kept as the
        reference the batch is checked against and as what a queued job falls back to when the kernel
        will not take it.
        """
        charge_limit, export_limits = self._prepare_single(charge_limit, export_limits)

        (
            cost,
            import_kwh_battery,
            import_kwh_house,
            export_kwh,
            soc_min,
            soc,
            soc_min_minute,
            battery_cycle,
            metric_keep,
            final_iboost,
            final_carbon_g,
            predict_soc,
            car_charging_soc_next,
            iboost_next,
            iboost_running,
            iboost_running_solar,
            iboost_running_full,
        ) = self.run_prediction(charge_limit, charge_window, export_window, export_limits, pv_scenario, end_record=end_record, step=step, cache=self.prediction_cache_enable)
        return (cost, import_kwh_battery, import_kwh_house, export_kwh, soc_min, soc, soc_min_minute, battery_cycle, metric_keep, final_iboost, final_carbon_g)

    def queue_run_prediction_single(self, charge_limit, charge_window, export_window, export_limits, pv_scenario, end_record, step):
        """Queue a single-scenario prediction, returning a handle - the batch runs on the first get().

        The window lists and dicts are read at flush time, not now, so the caller must not mutate
        anything it passed in before calling get() on the returned handle.
        """
        charge_limit, export_limits = self._prepare_single_queued(charge_limit, export_limits)
        return self.enqueue_prediction(charge_limit, charge_window, export_window, export_limits, pv_scenario, end_record, step, self.prediction_cache_enable)

    def thread_run_prediction_charge(self, try_soc, window_n, charge_limit, charge_window, export_window, export_limits, pv_scenario, all_n, end_record):
        """Run one charge-window trial prediction now and return its result.

        Nothing runs in a Python thread any more: this is the direct synchronous path, kept as the
        reference the batch is checked against and as what a queued job falls back to when the kernel
        will not take it.
        """

        try_charge_limit = self._prepare_charge(try_soc, window_n, charge_limit, all_n)

        (
            cost,
            import_kwh_battery,
            import_kwh_house,
            export_kwh,
            soc_min,
            soc,
            soc_min_minute,
            battery_cycle,
            metric_keep,
            final_iboost,
            final_carbon_g,
            predict_soc,
            car_charging_soc_next,
            iboost_next,
            iboost_running,
            iboost_running_solar,
            iboost_running_full,
        ) = self.run_prediction(try_charge_limit, charge_window, export_window, export_limits, pv_scenario, end_record=end_record, cache=self.prediction_cache_enable)
        return (
            cost,
            import_kwh_battery,
            import_kwh_house,
            export_kwh,
            soc_min,
            soc,
            soc_min_minute,
            battery_cycle,
            metric_keep,
            final_iboost,
            final_carbon_g,
        )

    def queue_run_prediction_charge(self, try_soc, window_n, charge_limit, charge_window, export_window, export_limits, pv_scenario, all_n, end_record):
        """Queue a charge-window trial prediction, returning a handle.

        The window lists and dicts are read at flush time, not now, so the caller must not mutate
        anything it passed in before calling get() on the returned handle.
        """
        try_charge_limit = self._prepare_charge_queued(try_soc, window_n, charge_limit, all_n)
        return self.enqueue_prediction(try_charge_limit, charge_window, export_window, export_limits, pv_scenario, end_record, PREDICT_STEP, self.prediction_cache_enable)

    def scan_soc_range(self, predict_soc, window):
        """Return the (min, max) SoC across a charge window - shared by the direct and batch min/max paths.

        The kernel computes the same range inline (see PkBatchJob.soc_range_start_step), so this is
        only reached when a job falls back to the Python engine; the two must agree exactly, including
        the clamping that collapses an empty range to a single value rather than leaving min above max.
        """
        min_soc = self.soc_max
        max_soc = 0
        predict_minute_start = max(int((window["start"] - self.minutes_now) / 5) * 5, 0)
        predict_minute_end = int((window["end"] - self.minutes_now) / 5) * 5
        for minute in range(predict_minute_start, predict_minute_end + 5, 5):
            if minute in predict_soc:
                min_soc = min(predict_soc[minute], min_soc)
                max_soc = max(predict_soc[minute], max_soc)
        max_soc = max(max_soc, min_soc)
        min_soc = min(min_soc, max_soc)
        return min_soc, max_soc

    def thread_run_prediction_charge_min_max(self, try_soc, window_n, charge_limit, charge_window, export_window, export_limits, pv_scenario, all_n, end_record):
        """Run one charge-window trial prediction now and return its result plus the SoC range.

        Nothing runs in a Python thread any more: this is the direct synchronous path, kept as the
        reference the batch is checked against and as what a queued job falls back to when the kernel
        will not take it.
        """

        try_charge_limit = self._prepare_charge(try_soc, window_n, charge_limit, all_n)

        (
            cost,
            import_kwh_battery,
            import_kwh_house,
            export_kwh,
            soc_min,
            soc,
            soc_min_minute,
            battery_cycle,
            metric_keep,
            final_iboost,
            final_carbon_g,
            predict_soc,
            car_charging_soc_next,
            iboost_next,
            iboost_running,
            iboost_running_solar,
            iboost_running_full,
        ) = self.run_prediction(try_charge_limit, charge_window, export_window, export_limits, pv_scenario, end_record=end_record, cache=False)
        min_soc = self.soc_max
        max_soc = 0
        if not all_n:
            min_soc, max_soc = self.scan_soc_range(predict_soc, charge_window[window_n])

        return (
            cost,
            import_kwh_battery,
            import_kwh_house,
            export_kwh,
            soc_min,
            soc,
            soc_min_minute,
            battery_cycle,
            metric_keep,
            final_iboost,
            final_carbon_g,
            min_soc,
            max_soc,
        )

    def queue_run_prediction_charge_min_max(self, try_soc, window_n, charge_limit, charge_window, export_window, export_limits, pv_scenario, all_n, end_record):
        """Queue a charge-window trial prediction that also reports the SoC range across that window.

        Uncached, exactly as the direct path is: the SoC range is not part of the cached result, so a
        hit would answer with the wrong shape.

        The window lists and dicts are read at flush time, not now, so the caller must not mutate
        anything it passed in before calling get() on the returned handle.
        """
        try_charge_limit = self._prepare_charge_queued(try_soc, window_n, charge_limit, all_n)
        range_window = None if all_n else charge_window[window_n]
        return self.enqueue_prediction(try_charge_limit, charge_window, export_window, export_limits, pv_scenario, end_record, PREDICT_STEP, False, want_range=True, range_window=range_window)

    def _prepare_export(self, this_export_limit, start, window_n, export_window, export_limits, all_n):
        """Build the trial export limits and window list - shared by thread_run_prediction_export and the batch path.

        The trial start is applied to a private copy of the window rather than written into the
        caller's list: with a process pool each worker mutated its own unpickled copy, but a batched
        fan-out shares one list across every job in the batch, so an in-place write would corrupt the
        other trials of the same window. Only ["end"] is ever read back by the caller
        (optimise_export), so nothing depends on the write being visible.
        """
        export_limits = export_limits.copy()

        if all_n:
            for window_id in all_n:
                export_limits[window_id] = this_export_limit
        else:
            export_limits[window_n] = this_export_limit
            # Adjust start
            window = export_window[window_n]
            start = min(start, window["end"] - 5)
            export_window = list(export_window)
            export_window[window_n] = dict(window, start=start)

        return export_window, export_limits

    def thread_run_prediction_export(self, this_export_limit, start, window_n, charge_limit, charge_window, export_window, export_limits, pv_scenario, all_n, end_record):
        """Run one export-window trial prediction now and return its result.

        Nothing runs in a Python thread any more: this is the direct synchronous path, kept as the
        reference the batch is checked against and as what a queued job falls back to when the kernel
        will not take it.
        """
        export_window, export_limits = self._prepare_export(this_export_limit, start, window_n, export_window, export_limits, all_n)

        (
            metricmid,
            import_kwh_battery,
            import_kwh_house,
            export_kwh,
            soc_min,
            soc,
            soc_min_minute,
            battery_cycle,
            metric_keep,
            final_iboost,
            final_carbon_g,
            predict_soc,
            car_charging_soc_next,
            iboost_next,
            iboost_running,
            iboost_running_solar,
            iboost_running_full,
        ) = self.run_prediction(charge_limit, charge_window, export_window, export_limits, pv_scenario, end_record=end_record, cache=self.prediction_cache_enable)
        return metricmid, import_kwh_battery, import_kwh_house, export_kwh, soc_min, soc, soc_min_minute, battery_cycle, metric_keep, final_iboost, final_carbon_g

    def queue_run_prediction_export(self, this_export_limit, start, window_n, charge_limit, charge_window, export_window, export_limits, pv_scenario, all_n, end_record, want_export_end_soc=False):
        """Queue an export-window trial prediction, returning a handle.

        The window lists and dicts are read at flush time, not now, so the caller must not mutate
        anything it passed in before calling get() on the returned handle.
        """
        export_window, export_limits = self._prepare_export_queued(this_export_limit, start, window_n, export_window, export_limits, all_n)
        return self.enqueue_prediction(charge_limit, charge_window, export_window, export_limits, pv_scenario, end_record, PREDICT_STEP, self.prediction_cache_enable, want_export_end_soc=want_export_end_soc)

    def find_charge_window_optimised(self, charge_windows, charge_limit, is_export=False):
        """
        Takes in an array of charge windows
        Returns a dictionary defining for each minute that is in the charge window will contain the window number
        """
        charge_window_optimised = {}
        for window_n in range(len(charge_windows)):
            # Hoisted out of the per-minute loop below: whether a window is active cannot change
            # within it, and this runs for every minute of every window on the hot path.
            if is_export:
                active = export_mode_of(charge_limit[window_n]) != EXPORT_MODE_IDLE
            else:
                active = charge_limit[window_n] > 0.0
            if not active:
                continue
            for minute in range(charge_windows[window_n]["start"], charge_windows[window_n]["end"], PREDICT_STEP):
                charge_window_optimised[minute] = window_n
        return charge_window_optimised

    def nominal_export_end_socs(self, charge_limit, charge_window, export_window, export_limits, end_record, step):
        """The SoC at the end of each export window in this plan's nominal run, from the memo or by running it"""
        key = prediction_cache_key(charge_limit, charge_window, export_limits, export_window, PV_SCENARIO_NOMINAL, end_record, step)
        end_socs = self.prediction_cache_export_end.get(key)
        if end_socs is None:
            predict_soc = self.run_prediction(charge_limit, charge_window, export_window, export_limits, PV_SCENARIO_NOMINAL, end_record, step=step)[11]
            end_socs = export_end_soc_from_series(predict_soc, export_window, self.minutes_now, export_limits)
            self.prediction_cache_export_end[key] = end_socs
        return end_socs

    def fleet_curve_cache(self, base):
        """
        The dictionary of derived fleet curves kept on the base object, so each plan's many Prediction objects share them
        """
        if not hasattr(base, "fleet_curves_memory"):
            base.fleet_curves_memory = {}
        return base.fleet_curves_memory

    def fleet_charge_soon(self, charge_windows, minute):
        """
        True if a charge window is open at this minute or opens soon (or there is none to wait for), so the fleet will still be
        near the state it has at this minute when it charges. If not, it will have run down by then.
        """
        wait = fleet_charge_opens_in(charge_windows, minute)
        return wait is None or wait <= self.fleet_soon_minutes

    def fleet_stage(self, minute):
        """
        How many of the fleet's long charge windows have ended by this minute (from now), 0 if none or no fleet curves
        """
        return sum(1 for end in self.fleet_stage_ends if minute >= end)

    def rate_curves(self, temperature, minute=0):
        """
        (charge, discharge) battery ceiling curves for one battery temperature: 101 entries by SoC percent in kW per
        minute, read from the rate grids (rated x grid value). Memoised per temperature, as a forecast holds one value
        for hours at a time. A multi-inverter fleet's discharge differs after each sizeable charge window (minute is
        the minutes from now).
        """
        memo = self.__dict__.setdefault("rate_curve_memo", {})
        stage = self.fleet_stage(minute)
        key = (temperature, stage)
        curves = memo.get(key)
        if curves is None:
            curves = (
                rate_grid_curve(self.battery_charge_rate_grid, temperature, rated=self.battery_rate_max_charge),
                rate_grid_curve(self.battery_discharge_rate_grid, temperature, rated=self.battery_rate_max_discharge),
            )
            if self.fleet_charge_fractions is not None:
                discharge_fractions = self.fleet_discharge_stages[stage - 1] if stage else self.fleet_discharge_fractions
                charge_fractions = self.fleet_charge_stages[stage - 1] if stage else self.fleet_charge_fractions
                curves = (fleet_limited_rate_curve(curves[0], charge_fractions), fleet_limited_rate_curve(curves[1], discharge_fractions))
            memo[key] = curves
        return curves

    def run_prediction(self, charge_limit, charge_window, export_window, export_limits, pv_scenario, end_record, save=None, step=PREDICT_STEP, cache=False, export_floor=True, series=True):
        """
        Run a prediction scenario given a charge limit, return the results

        Pass series=False when the per-step SoC series (field 11 of the result) will not be read. It
        then comes back as an empty dict, from either engine, and the kernel skips producing it,
        which is the larger part of what a single kernel run costs.

        PARITY RULE: The hot loop below is mirrored by the C++ kernel in prediction_kernel.cpp
        for the scenarios it supports. Any behavioural change here MUST be mirrored there,
        KERNEL_PARITY_REVISION (prediction_kernel.py) and PK_PARITY_REVISION (prediction_kernel.cpp)
        must both be bumped, and the kernel_parity test must pass (cd coverage && ./run_all --test kernel_parity).
        """
        # A saving run publishes predict_soc_best and friends, and it is the only run that does. If a
        # batch were left pending, the next handle read would flush it and reset_kernel_run_state
        # would blank exactly those attributes, emptying the published plan and the debug HTML; a job
        # flushed after its inputs were mutated would also be cached under a key hashed from the old
        # ones, poisoning the shared cache. Draining first makes both impossible. Every fan-out site
        # already drains its handles before saving, so this is the class defending its own invariant
        # rather than a live fix - and it costs the ~250k non-save calls a single test of a local.
        if save and self.pending_batch:
            self.flush_batch()

        # pv10 simulates each target export stopping where this plan's nominal run ends - the target
        # clipping sends the inverter - rather than at the trialled target. The kernel applies the floor
        # itself from the window-end SoCs; the Python engine floors the limits (floor_export_limits).
        export_floor_soc = None
        if pv_scenario in EXPORT_FLOOR_SCENARIOS and export_floor and export_window:
            export_floor_soc = self.nominal_export_end_socs(charge_limit, charge_window, export_window, export_limits, end_record, step)

        # The cache key is only wanted when the cache is actually in play - a saving run always
        # simulates - so it is not computed otherwise. Building it as one tuple hash keeps the
        # per-window hashing in C rather than looping in Python, which matters because this runs on
        # every simulation with a few hundred windows.
        sim_hash = None
        if cache and not save:
            sim_hash = prediction_cache_key(charge_limit, charge_window, export_limits, export_window, pv_scenario, end_record, step)
            cached_result = self.prediction_cache.get(sim_hash)
            if cached_result is not None:
                # Return cached result
                return cached_result

        # Try the C++ prediction kernel first; unsupported scenarios fall through to the Python engine.
        # The kernel understands all three pv_scenario values (see PkScenario.pv_scenario, ABI 3).
        if kernel_supported(self, save, step):
            kernel_result = run_prediction_kernel(self, charge_limit, charge_window, export_window, export_limits, pv_scenario, end_record, step, cache, export_floor_soc=export_floor_soc, series=series)
            if kernel_result is not None:
                if sim_hash is not None:
                    # Store in cache without the SoC/car data to save memory, mirroring the Python engine
                    self.prediction_cache[sim_hash] = kernel_result[:11] + ([], []) + kernel_result[13:]
                return kernel_result

        # The car slots this plan's target exports cancel, read from the limits as passed in: flooring never
        # changes a window's mode. With no table or nothing cancelled the engine runs exactly as without one.
        car_cancel = self.car_cancel
        cancel_mask = 0
        if car_cancel is not None:
            cancel_mask = cancelled_mask(car_cancel.slots, export_window, export_limits)
            if not cancel_mask:
                car_cancel = None
        cancel_n_steps = car_cancel.n_steps if car_cancel is not None else 0
        cancel_slot_flat = car_cancel.slot_flat if car_cancel is not None else None
        cancel_penalty_rate = car_cancel.penalty_rate if car_cancel is not None else 0
        cancel_floor_kw = car_cancel.floor_kw if car_cancel is not None else None
        # The energy each car would have bought in its cancelled slots so far, which the room left in it caps
        car_cancelled_kwh = [0.0] * self.num_cars if car_cancel is not None else None

        if export_floor_soc is not None:
            export_limits = floor_export_limits(export_limits, export_floor_soc, self.soc_max)

        # Fetch data from globals, optimised away from class to avoid passing it between threads
        if pv_scenario == PV_SCENARIO_PV10:
            pv_forecast_minute_step = self.pv_forecast_minute10_step
            load_minutes_step = self.load_minutes_step10
        elif pv_scenario == PV_SCENARIO_PV90:
            pv_forecast_minute_step = self.pv_forecast_minute90_step
            load_minutes_step = self.load_minutes_step90
        else:
            pv_forecast_minute_step = self.pv_forecast_minute_step
            load_minutes_step = self.load_minutes_step

        rate_import = self.rate_import
        rate_export = self.rate_export
        curtail_rate_import = self.curtail_rate_import
        curtail_rate_export = self.curtail_rate_export
        io_adjusted = self.io_adjusted
        io_confirmed_credit = self.io_confirmed_credit

        # Data structures creating during the prediction
        predict_soc = {}
        self.predict_soc_best = {}
        self.predict_metric_best = {}
        self.predict_iboost_best = {}
        self.predict_carbon_best = {}
        self.predict_clipped_best = {}
        # Cumulative grid export kWh at each relative minute, for the plan rows' per-slot export_kwh
        self.predict_export_best = {}
        # Relative minutes whose step held the battery for a charging car - the plan table's "Hold for car"
        self.predict_car_hold_best = {}
        self.iboost_running = False
        self.iboost_running_solar = False
        self.iboost_running_full = False

        predict_export = {}
        predict_battery_power = {}
        predict_battery_cycle = {}
        predict_soc_time = {}
        predict_car_soc_time = [{} for car_n in range(self.num_cars)]
        predict_pv_power = {}
        # kWh of solar lost to clipping in each step, in step order (only recorded when saving)
        clipped_steps = []
        predict_state = {}
        predict_grid_power = {}
        predict_load_power = {}
        predict_iboost = {}
        predict_carbon_g = {}
        minute_left = self.forecast_minutes
        soc = self.soc_kw
        soc_min = self.soc_max
        soc_min_minute = self.minutes_now
        export_kwh = self.export_today_now
        export_kwh_h0 = export_kwh
        import_kwh = self.import_today_now
        import_kwh_h0 = import_kwh
        load_kwh = self.load_minutes_now
        load_kwh_h0 = load_kwh
        pv_kwh = self.pv_today_now
        pv_kwh_h0 = pv_kwh
        iboost_today_kwh = self.iboost_today
        import_kwh_house = 0
        import_kwh_battery = 0
        carbon_g = self.carbon_today_sofar
        battery_cycle = 0
        metric_keep = 0
        four_hour_rule = True
        final_export_kwh = export_kwh
        final_import_kwh = import_kwh
        final_load_kwh = load_kwh
        final_pv_kwh = pv_kwh
        final_iboost_kwh = iboost_today_kwh
        final_import_kwh_house = import_kwh_house
        final_import_kwh_battery = import_kwh_battery
        final_battery_cycle = battery_cycle
        final_metric_keep = metric_keep
        final_carbon_g = carbon_g
        metric = self.cost_today_sofar
        final_soc = soc
        first_charge_soc = soc
        prev_soc = soc
        final_metric = metric
        metric_time = {}
        load_kwh_time = {}
        pv_kwh_time = {}
        export_kwh_time = {}
        import_kwh_time = {}
        record_time = {}
        car_soc = self.car_charging_soc[:]
        final_car_soc = car_soc[:]
        charge_rate_now = self.charge_rate_now
        discharge_rate_now = self.discharge_rate_now
        battery_state = "-"
        grid_state = "-"
        first_charge = end_record
        export_to_first_charge = 0
        clipped_today = 0
        predict_soc = {}
        car_charging_soc_next = self.car_charging_soc_next[:]
        iboost_next = self.iboost_next
        iboost_running = self.iboost_running
        iboost_running_solar = self.iboost_running_solar
        iboost_running_full = self.iboost_running_full
        car_load_energy_bypass = 0

        # Remove intersecting windows and optimise the data format of the charge/discharge window
        charge_limit, charge_window = remove_intersecting_windows(charge_limit, charge_window, export_limits, export_window, self.export_charge_slot_minutes)
        charge_window_optimised = self.find_charge_window_optimised(charge_window, charge_limit)
        export_window_optimised = self.find_charge_window_optimised(export_window, export_limits, is_export=True)

        # For the SoC calculation we need to stop 24 hours after the first charging window starts
        # to avoid wrapping into the next day
        record = True

        # Battery behaviour
        if self.inverter_hybrid:
            inverter_loss_ac = self.inverter_loss
        else:
            inverter_loss_ac = 1.0
        inverter_loss = self.inverter_loss
        inverter_hybrid = self.inverter_hybrid
        inverter_loss_recp = 1 / inverter_loss

        enable_standing_charge = save and (save in ["best", "base", "base10", "best10", "best90", "test", "yesterday", "yesterday10"])
        enable_save_stats = save and (save in ["best", "test", "compare", "yesterday"])
        # The final plan's PV10 and PV90 runs keep only their per-minute SoC and metric, for the plan table's
        # scenario tooltips (#5871) - car holds and the other per-minute stats stay the expected run's alone
        enable_save_scenario = save and (save in ["best10", "best90"])
        car_enable = self.num_cars > 0
        car_energy_reported_load = self.car_energy_reported_load
        inverter_limit = self.inverter_limit * step
        export_limit = self.export_limit * step
        curtail_mode = self.curtail_mode
        pv_ac_limit = self.pv_ac_limit * step
        site_import_limit = self.site_import_limit * step
        set_charge_low_power = self.set_charge_window and self.set_charge_low_power and (save in ["best", "best10", "best90", "test"])
        carbon_enable = self.carbon_enable
        reserve = self.reserve
        soc_max = self.soc_max
        reserve_percent = calc_percent_limit(reserve, soc_max)
        battery_loss = self.battery_loss
        battery_loss_discharge = self.battery_loss_discharge
        battery_temperature_prediction = self.battery_temperature_prediction
        all_active_keep = self.all_active_keep
        all_active_keep_max = self.all_active_keep_max
        best_soc_keep_weight = self.best_soc_keep_weight
        best_soc_keep_orig = self.best_soc_keep
        debug_enable = self.debug_enable
        set_reserve_enable = self.set_reserve_enable
        # A Powerwall runs a hold in the 81-96% band as a sawtooth: the battery covers the house, then the grid tops it
        # back up (#6423). The model keeps the hold flat with the house on the grid, so the round-trip loss of serving
        # the house from the battery and re-importing it is missed: per kWh the hold keeps off the battery, the
        # device imports 1 / round trip, against the 1 kWh modelled. That extra is charged to metric_keep only.
        band_hold_enable = self.inverter_reserve_full_only_above_80
        band_hold_round_trip = inverter_loss * inverter_loss * battery_loss * battery_loss_discharge
        band_hold_loss_factor = (1.0 / band_hold_round_trip - 1.0) if band_hold_round_trip > 0 else 0.0
        set_export_freeze = self.set_export_freeze
        set_export_freeze_only = self.set_export_freeze_only
        set_charge_window = self.set_charge_window
        set_export_window = self.set_export_window
        battery_rate_max_charge = self.battery_rate_max_charge
        battery_rate_max_charge_dc = self.battery_rate_max_charge_dc
        battery_rate_max_discharge = self.battery_rate_max_discharge
        battery_rate_max_export = self.battery_rate_max_export
        battery_rate_min = self.battery_rate_min
        inverter_freeze_export_discharge_rate = self.inverter_freeze_export_discharge_rate
        carbon_intensity = self.carbon_intensity
        set_discharge_during_charge = self.set_discharge_during_charge
        rate_curves = self.rate_curves
        curve_temperature = None
        curve_stage = 0
        fleet_stage = self.fleet_stage
        fleet_stage_ends = self.fleet_stage_ends
        charge_rate_curve = discharge_rate_curve = charge_rate_lookup = discharge_rate_lookup = None

        # For the PV10 case we apply some de-rating to the battery charge rate to be more pessimistic.
        # PV90 is the upside case and gets no de-rate.
        if pv_scenario == PV_SCENARIO_PV10:
            battery_rate_max_scaling = self.battery_rate_max_scaling * self.charge_scaling10
        else:
            battery_rate_max_scaling = self.battery_rate_max_scaling

        # Get PV step for the current step itself
        pv_forecast_minute_step_flat = {}
        load_minutes_step_flat = {}

        if step != PREDICT_STEP:
            for minute in range(0, self.forecast_minutes, step):
                pv_now = 0
                load_yesterday = 0
                for offset in range(0, step, PREDICT_STEP):
                    pv_now += pv_forecast_minute_step[minute + offset]
                    load_yesterday += load_minutes_step[minute + offset]
                pv_forecast_minute_step_flat[minute] = pv_now
                load_minutes_step_flat[minute] = load_yesterday
        else:
            pv_forecast_minute_step_flat = pv_forecast_minute_step
            load_minutes_step_flat = load_minutes_step

        # PV forecast remaining from each step to the end of the forecast, used to work out how much PV a charge
        # window still overlaps with as low power charging must be abandoned when the sun is contributing
        pv_remaining_kwh = {}
        if set_charge_low_power:
            pv_remaining = 0.0
            for minute_step in range(((self.forecast_minutes - 1) // step) * step, -1, -step):
                pv_remaining += pv_forecast_minute_step_flat.get(minute_step, 0.0)
                pv_remaining_kwh[minute_step] = pv_remaining

        # Simulate each forward minute
        minute = 0
        while minute < self.forecast_minutes:
            # Minute yesterday can wrap if days_previous is only 1
            minute_absolute = minute + self.minutes_now
            prev_soc = soc
            reserve_expected = reserve
            band_hold = False
            force_charging = False
            import_rate = rate_import.get(minute_absolute, 0)
            curtail_import_rate = curtail_rate_import.get(minute_absolute, 0)
            dispatch_rate = import_rate
            dispatch_gone = io_adjusted.get(minute_absolute, 0) and pv_scenario == PV_SCENARIO_PV10 and minute > 30
            dispatch_risk = 0
            if car_cancel is not None and step_reverted(car_cancel, minute // PREDICT_STEP, cancel_mask):
                # Every dispatch here is cancelled, so the half hour is billed at peak, and it is no longer a dispatch that can go away
                import_rate = car_cancel.revert_rate[minute // PREDICT_STEP]
                curtail_import_rate = import_rate
                dispatch_rate = import_rate
                dispatch_gone = False
            if dispatch_gone and io_confirmed_credit.get(minute_absolute, 0):
                # The car is charging in this run (io_confirmed_credit_update()), so a dispatch that goes away is seen
                # within a Predbat cycle: the dispatch is kept, and the house and battery pay RUN_EVERY minutes of each
                # half hour at the worst-case rate (dispatch_risk, added to their import below)
                dispatch_gone = False
                dispatch_risk = (max(self.rate_max, import_rate) - import_rate) * RUN_EVERY / 30
            if dispatch_gone:
                # Worst case the slot goes away: the tariff's highest rate, or the slot's own if an event makes it dearer
                import_rate = max(self.rate_max, import_rate)
                curtail_import_rate = max(self.rate_max, curtail_import_rate)
            export_rate = rate_export.get(minute_absolute, 0)

            # Model curtailment of export when the export price is negative (issue #3986). In curtail_excess
            # mode the export is modelled as curtailed to net-zero while PV still charges the battery and serves
            # the house; in solar_production_off mode the PV is modelled as fully off (see where pv_now is read).
            # The curtailed limit applies everywhere the export limit does, including Freeze Export.
            # Predbat does not drive the curtailment, it only models it. The price is the planner's (planner_rates()):
            # the saving session display rates the plan is published on can be negative when it is not.
            export_curtailed = curtail_mode != CURTAIL_MODE_OFF and curtail_rate_export.get(minute_absolute, 0) < 0
            effective_export_limit = 0 if export_curtailed else export_limit

            # Alert?
            alert_keep = all_active_keep.get(minute_absolute, 0)
            alert_keep_max = all_active_keep_max.get(minute_absolute, -1)

            # Project battery temperature
            battery_temperature = battery_temperature_prediction.get(minute, self.battery_temperature)
            stage = fleet_stage(minute) if fleet_stage_ends else 0
            if battery_temperature != curve_temperature or stage != curve_stage:
                # A forecast holds one temperature for hours, so the curves are only looked up when it changes (or the fleet's discharge does)
                charge_rate_curve, discharge_rate_curve = rate_curves(battery_temperature, minute)
                curve_stage = stage
                charge_rate_lookup = rate_curve_function(charge_rate_curve)
                discharge_rate_lookup = rate_curve_function(discharge_rate_curve)
                curve_temperature = battery_temperature

            # Once a force discharge is set the four hour rule is disabled
            if four_hour_rule:
                keep_minute_scaling = min((minute / 240), 1.0) * best_soc_keep_weight
            else:
                keep_minute_scaling = best_soc_keep_weight

            # Get soc keep value
            best_soc_keep = best_soc_keep_orig

            # Alert keep - force scaling to 1 and set new keep value
            if alert_keep > 0:
                keep_minute_scaling = max(keep_minute_scaling, 10.0)
                best_soc_keep = max(best_soc_keep, min(alert_keep / 100.0 * soc_max, soc_max))

            # Soc max keep is a ceiling rather than a floor (e.g. manual_soc_max). A ceiling of 0% is a
            # legitimate request (empty the battery for a BMS calibration), so absence is a negative
            # sentinel rather than 0 - see all_active_keep_max in fetch.py.
            best_soc_max = -1
            if alert_keep_max >= 0:
                keep_minute_scaling = max(keep_minute_scaling, 10.0)
                best_soc_max = min(alert_keep_max / 100.0 * soc_max, soc_max)

            # Find charge & discharge windows
            charge_window_n = charge_window_optimised.get(minute_absolute, -1)
            export_window_n = export_window_optimised.get(minute_absolute, -1)
            charge_window_active = charge_window_n >= 0
            export_window_active = export_window_n >= 0
            export_limit_now = export_limits[export_window_n] if export_window_active else IDLE_EXPORT_LIMIT
            export_mode_now = export_mode_of(export_limit_now)
            # The SoC floor this window exports down to. A target exports to its target field - not
            # to the packed value, which also carries 1 - power in its fraction and so raised the
            # floor by up to 0.7% of the battery for a slow export, stopping it slightly early for
            # no reason connected to where the user asked it to stop. The two modes carry no target
            # of their own and keep the floor their packed sentinels produced: 99% for a freeze
            # (hold SoC) and 100% for an idle window, where the floor never binds.
            if export_mode_now == EXPORT_MODE_TARGET:
                export_limit_percent = export_target_of(export_limit_now)
            else:
                export_limit_percent = EXPORT_LIMIT_FREEZE if export_mode_now == EXPORT_MODE_FREEZE else EXPORT_LIMIT_IDLE

            # Find charge limit
            charge_limit_n = 0
            if charge_window_active:
                charge_limit_n = charge_limit[charge_window_n]
                if self.set_charge_freeze and (calc_percent_limit(charge_limit_n, soc_max) == reserve_percent):
                    # Charge freeze via reserve
                    charge_limit_n = max(soc, reserve)

                # When set reserve enable is on pretend the reserve is the charge limit minus the
                # minimum battery rate modelled as it can leak a little
                if set_reserve_enable and (soc >= charge_limit_n):
                    reserve_expected = max(charge_limit_n, reserve)
                    if band_hold_enable:
                        hold_percent = calc_percent_limit(reserve_expected, soc_max)
                        band_hold = BAND_HOLD_MIN_PERCENT < hold_percent < BAND_HOLD_ROUND_UP_PERCENT

            # Outside the recording window?
            if record and minute >= end_record:
                record = False

            # Save Soc prediction data as minutes for later use
            if not cache or debug_enable or save:
                predict_soc[minute] = round(soc, 3)

            # Store data before the next simulation step to align timestamps
            if debug_enable or save:
                minute_timestamp = self.midnight_utc + timedelta(seconds=60 * minute_absolute)
                stamp = minute_timestamp.strftime(TIME_FORMAT)
                predict_soc_time[stamp] = round(soc, 3)
                metric_time[stamp] = round(metric, 3)
                load_kwh_time[stamp] = round(load_kwh, 3)
                pv_kwh_time[stamp] = round(pv_kwh, 2)
                import_kwh_time[stamp] = round(import_kwh, 2)
                export_kwh_time[stamp] = round(export_kwh, 2)
                for car_n in range(self.num_cars):
                    predict_car_soc_time[car_n][stamp] = round(car_soc[car_n] / self.car_charging_battery_size[car_n] * 100.0, 2)
                predict_iboost[stamp] = iboost_today_kwh
                record_time[stamp] = 0 if record else soc_max
                clipped_before = clipped_today
                if enable_save_stats or enable_save_scenario:
                    self.predict_soc_best[minute] = round(soc, 3)
                    self.predict_metric_best[minute] = round(metric, 3)
                if enable_save_stats:
                    self.predict_iboost_best[minute] = round(iboost_today_kwh, 2)
                    self.predict_carbon_best[minute] = round(carbon_g, 0)
                    self.predict_clipped_best[minute] = round(clipped_today, 2)
                    self.predict_export_best[minute] = round(export_kwh, 3)
            else:
                stamp = ""

            # Add in standing charge, only for the final plan when we save the results
            if enable_standing_charge and (minute_absolute % (24 * 60)) < step:
                metric += self.metric_standing_charge

            # Get load and pv forecast, total up for all values in the step
            pv_now = pv_forecast_minute_step_flat[minute]
            pv_dc_headroom = False
            # Model PV as fully off during curtailed slots for inverters that can only disable generation (issue #3986)
            if export_curtailed and curtail_mode == CURTAIL_MODE_SOLAR_OFF:
                pv_now = 0
            # On a negative import rate during a charge window (charging from the grid, or holding/freezing the battery
            # once it reaches its limit), PV off means the house and battery import more at a rate that pays.
            # Outside a charge window the PV stays on and keeps filling the battery.
            elif curtail_mode == CURTAIL_MODE_EXCESS_NEGATIVE_BUY and curtail_import_rate < 0 and charge_window_active:
                # Charging a hybrid whose battery takes more on its DC side than the grid can supply through the AC side:
                # PV can fill that DC headroom, so the battery charges at its DC limit with the grid at the AC limit. That
                # only pays when the grid alone cannot reach the charge limit before the window ends - otherwise each kWh of
                # PV just replaces a kWh the grid would have been paid to deliver, so the PV stays off.
                charge_window_minutes_left = max(charge_window[charge_window_n]["end"] - minute_absolute, 0)
                grid_fills = (charge_limit_n - soc) <= battery_rate_max_charge * battery_rate_max_scaling * battery_loss * charge_window_minutes_left
                if inverter_hybrid and soc < charge_limit_n and battery_rate_max_charge_dc > battery_rate_max_charge and not grid_fills:
                    pv_now = min(pv_now, (battery_rate_max_charge_dc - battery_rate_max_charge) * step)
                    pv_dc_headroom = True
                else:
                    pv_now = 0
            load_yesterday = load_minutes_step_flat[minute]

            # Count PV kWh
            pv_kwh += pv_now

            # Clip PV for AC-coupled inverters with a PV AC limit (e.g. microinverters).
            # For non-hybrid systems pv_dc=0 and inverter_loss_ac=1.0, so pv_ac == pv_now; clipping pv_now here is mathematically equivalent to clipping pv_ac in each branch.
            if not inverter_hybrid and pv_ac_limit > 0 and pv_now > pv_ac_limit:
                clipped_today += pv_now - pv_ac_limit
                pv_now = pv_ac_limit

            # Modelling reset of charge/discharge rate
            if set_charge_window or set_export_window:
                charge_rate_now = battery_rate_max_charge
                discharge_rate_now = battery_rate_max_discharge

            car_rate_premium = 0  # Extra cost above import_rate for beyond-cap IOG slots
            car_amount_premium = 0  # Amount of energy in IOG slots that is above import_rate
            car_load_energy_bypass = 0  # Amount of car energy bypassing the CT clamp
            car_gone_kwh = 0  # Car energy in a dispatch that has gone away, kept off the battery (see below)
            car_gone_cost = 0  # ...and what it costs at the rate the nominal case pays for it

            # Simulate car charging
            if car_enable:
                car_load, car_rate_slot = in_car_slot(minute_absolute, self.num_cars, self.car_charging_slots)

                # Car charging?
                for car_n in range(self.num_cars):
                    if car_load[car_n] > 0.0:
                        car_load_scale = car_load[car_n] * step / 60.0
                        car_load_scale = car_load_scale * self.car_charging_loss
                        if car_cancel is not None:
                            cancel_j = cancel_slot_flat[car_n * cancel_n_steps + minute // PREDICT_STEP]
                            if cancel_j >= 0 and (cancel_mask >> cancel_j) & 1:
                                # Cancelled for an export: the car buys nothing here and keeps its room for later, but the
                                # energy it would have bought - at least its full charge rate, capped by the room left - must be bought back at peak (score only).
                                # A later uncancelled slot may refill that room, so the penalty can double-count: a deliberate conservative bias
                                car_load_scale = max(car_load_scale, cancel_floor_kw[cancel_j] * step / 60.0 * self.car_charging_loss)
                                car_load_scale = max(min(car_load_scale, self.car_charging_limit[car_n] - car_soc[car_n] - car_cancelled_kwh[car_n]), 0)
                                car_cancelled_kwh[car_n] += car_load_scale
                                metric_keep += car_load_scale / self.car_charging_loss * cancel_penalty_rate
                                continue
                        car_load_scale = max(min(car_load_scale, self.car_charging_limit[car_n] - car_soc[car_n]), 0)
                        car_soc[car_n] = car_soc[car_n] + car_load_scale

                        if dispatch_gone:
                            # Worst case the dispatch has gone away. The car is still charged, at the rate the
                            # nominal case pays, so the two scenarios stay comparable, but it no longer holds
                            # the battery and the battery cannot serve it: its energy joins the grid balance
                            # after the battery has acted, and the rest of the house pays the worst-case rate.
                            if self.car_energy_reported_load:
                                car_gone_kwh += car_load_scale / self.car_charging_loss
                                car_gone_cost += car_load_scale / self.car_charging_loss * max(dispatch_rate, car_rate_slot[car_n])
                            else:
                                car_load_energy_bypass += car_load_scale / self.car_charging_loss
                            continue

                        # Work out the premium rate for car charging
                        car_rate_premium = max(car_rate_premium, max(0, car_rate_slot[car_n] - import_rate))

                        if self.car_energy_reported_load:
                            # Only add load if the car is reporting it as load, otherwise its outside the CT Clamp
                            # Each car adds its own energy; car_amount_premium is the running total across cars
                            car_amount_premium += car_load_scale / self.car_charging_loss
                            load_yesterday += car_load_scale / self.car_charging_loss
                        else:
                            car_load_energy_bypass += car_load_scale / self.car_charging_loss

                        # Model not allowing the car to charge from the battery - applies regardless of
                        # car_energy_reported_load, which only controls CT-clamp house-load inclusion
                        if (car_load_scale > 0) and (not self.car_charging_from_battery) and set_charge_window:
                            discharge_rate_now = battery_rate_min  # 0
                            if enable_save_stats:
                                self.predict_car_hold_best[minute] = True

            # Iboost
            iboost_rate_okay = True
            iboost_amount = 0

            # IBoost energy rate control
            if self.iboost_enable:
                # Boost on energy rates
                if import_rate > self.iboost_rate_threshold:
                    iboost_rate_okay = False
                if export_rate > self.iboost_rate_threshold_export:
                    iboost_rate_okay = False

                # Boost on gas vs import rate
                if self.iboost_gas and self.rate_gas:
                    gas_rate = self.rate_gas.get(minute_absolute, 99) * self.iboost_gas_scale
                    if import_rate > gas_rate:
                        iboost_rate_okay = False

                # Boost on gas vs export rate
                if self.iboost_gas_export and self.rate_gas:
                    gas_rate = self.rate_gas.get(minute_absolute, 99) * self.iboost_gas_scale
                    if export_rate > gas_rate:
                        iboost_rate_okay = False

                # IBoost solar diverter on load, don't do on discharge
                # IBoost based on plan for given rates
                if self.iboost_plan and (self.iboost_on_export or (export_window_n < 0)):
                    iboost_load = in_iboost_slot(minute_absolute, self.iboost_plan) * step / 60.0
                    iboost_amount = min(iboost_load, self.iboost_max_power * step, max(self.iboost_max_energy - iboost_today_kwh, 0))

                # IBoost based on Predbat charging
                if self.iboost_charging and iboost_rate_okay and iboost_today_kwh < self.iboost_max_energy:
                    if charge_window_active:
                        iboost_amount = min(self.iboost_max_power * step, max(self.iboost_max_energy - iboost_today_kwh, 0))

                # Freeze discharge on iboost
                if iboost_amount > 0 and self.iboost_prevent_discharge and set_charge_window:
                    discharge_rate_now = battery_rate_min  # 0

                # Iboost running
                if iboost_amount > 0 and minute == 0:
                    iboost_running_full = True

                # Iboost load added
                load_yesterday += iboost_amount

                # iBoost Solar diversion model
                if self.iboost_solar and not self.iboost_solar_excess:
                    if iboost_rate_okay and iboost_today_kwh < self.iboost_max_energy and (pv_now > (self.iboost_min_power * step) and ((soc * 100.0 / soc_max) >= self.iboost_min_soc)) and (self.iboost_on_export or (export_window_n < 0)):
                        iboost_pv_amount = min(pv_now, max(self.iboost_max_power * step - iboost_amount, 0), max(self.iboost_max_energy - iboost_today_kwh - iboost_amount, 0))
                        pv_now -= iboost_pv_amount
                        iboost_amount += iboost_pv_amount
                        if iboost_pv_amount > 0 and minute == 0:
                            iboost_running_solar = True

            # Count load
            load_kwh += load_yesterday + car_gone_kwh

            # Set discharge during charge?
            if charge_window_active:
                if not set_discharge_during_charge:
                    discharge_rate_now = battery_rate_min
                elif set_charge_window and soc >= charge_limit_n and (abs(calc_percent_limit(soc, soc_max) - calc_percent_limit(charge_limit_n, soc_max)) <= 1.0):
                    discharge_rate_now = battery_rate_min

            # Current real charge rate
            charge_rate_now_curve = charge_rate_lookup(round(soc, 1), charge_rate_now, soc_max, battery_rate_max_charge, battery_rate_min) * battery_rate_max_scaling
            charge_rate_now_curve_step = charge_rate_now_curve * step
            discharge_rate_now_curve = discharge_rate_lookup(round(soc, 1), discharge_rate_now, soc_max, battery_rate_max_discharge, battery_rate_min) * self.battery_rate_max_scaling_discharge
            discharge_rate_now_curve_step = discharge_rate_now_curve * step

            battery_to_min = max(soc - reserve_expected, 0) * battery_loss_discharge
            battery_to_max = max(soc_max - soc, 0) * battery_loss

            discharge_min = reserve
            if export_window_active:
                discharge_min = max(soc_max * export_limit_percent / 100.0, reserve, self.best_soc_min)

            if not set_export_freeze_only and export_window_active and export_mode_now == EXPORT_MODE_TARGET and (soc > discharge_min):
                # Discharge enable, capped at export limit
                if self.set_export_low_power:
                    export_rate_adjust = export_power_of(export_limit_now)
                else:
                    export_rate_adjust = 1.0
                discharge_rate_now = battery_rate_max_export * export_rate_adjust
                discharge_rate_now_curve = discharge_rate_lookup(round(soc, 1), discharge_rate_now, soc_max, battery_rate_max_export, battery_rate_min) * self.battery_rate_max_scaling_discharge
                discharge_rate_now_curve_step = discharge_rate_now_curve * step

                battery_draw = min(discharge_rate_now_curve_step, battery_to_min)

                pv_ac = pv_now * inverter_loss_ac
                pv_dc = 0

                # Exceed export limit?
                diff = get_diff(battery_draw, pv_dc, pv_ac, load_yesterday, inverter_loss, inverter_loss_recp)
                if diff < 0 and abs(diff) > effective_export_limit:
                    over_limit = abs(diff) - effective_export_limit
                    reduce_by = over_limit

                    # Compare the AC over-export against the battery's AC export contribution (battery_draw is DC,
                    # so that is battery_draw * inverter_loss). If the surplus is larger then even stopping the
                    # battery leaves PV over the limit, so we must charge to absorb it rather than clip the solar.
                    if reduce_by > battery_draw * inverter_loss:
                        if self.inverter_can_charge_during_export:
                            # Stopping the battery only removes its AC export contribution (battery_draw is DC, so
                            # that is battery_draw * inverter_loss). Whatever AC export is still over the limit has
                            # to be absorbed by charging the battery.
                            reduce_by = reduce_by - battery_draw * inverter_loss

                            if inverter_hybrid:
                                charge_rate_now_curve_dc = charge_rate_lookup(soc, battery_rate_max_charge_dc, soc_max, battery_rate_max_charge_dc, battery_rate_min) * battery_rate_max_scaling
                                charge_rate_now_curve_dc_step = charge_rate_now_curve_dc * step
                                # Hybrid charges from PV on the DC side (see pv_dc below), so the AC surplus maps
                                # back to DC through the loss reciprocal. Clamp by battery_to_max (remaining charge
                                # headroom), not battery_to_min, otherwise a near-full battery is asked to absorb
                                # more than it can hold and the surplus is mis-accounted instead of clipped.
                                battery_draw = max(-reduce_by * inverter_loss_recp, -battery_to_max, -charge_rate_now_curve_dc_step)
                            else:
                                # Non-hybrid charges from the grid (AC), so the DC charge is the AC surplus * loss.
                                battery_draw = max(-reduce_by * inverter_loss, -battery_to_max, -charge_rate_now_curve_step)
                        else:
                            battery_draw = 0
                    else:
                        # reduce_by is an AC over-export figure but battery_draw is DC and exports through
                        # the inverter, so scale by the loss reciprocal to remove the right amount of grid
                        # export. Subtracting the raw AC figure under-reduces the battery and leaves a small
                        # residual that gets clipped off the solar later. Clamp at zero so we never flip to
                        # charging here (that case is handled by the inverter_can_charge_during_export branch).
                        battery_draw = max(battery_draw - reduce_by * inverter_loss_recp, 0)

                    if inverter_hybrid and battery_draw < 0:
                        pv_dc = min(abs(battery_draw), pv_now)
                        pv_ac = (pv_now - pv_dc) * inverter_loss_ac

                # Exceeds inverter limit, scale back discharge?
                total_inverted = get_total_inverted(battery_draw, pv_dc, pv_ac, inverter_loss, inverter_hybrid)
                if inverter_hybrid:
                    over_limit = total_inverted - inverter_limit
                    if total_inverted > inverter_limit:
                        reduce_by = over_limit
                        if reduce_by > battery_draw:
                            reduce_by = reduce_by - battery_draw
                            battery_draw = 0
                            if self.inverter_can_charge_during_export:
                                charge_rate_now_curve_dc = charge_rate_lookup(soc, battery_rate_max_charge_dc, soc_max, battery_rate_max_charge_dc, battery_rate_min) * battery_rate_max_scaling
                                charge_rate_now_curve_dc_step = charge_rate_now_curve_dc * step
                                # reduce_by here is in the same DC-equivalent throughput units as total_inverted
                                # (get_total_inverted counts the battery and the PV diverted to DC 1:1), so the
                                # battery must charge by reduce_by directly to bring total_inverted onto the
                                # inverter limit - no inverter_loss factor. Multiplying by inverter_loss under-
                                # charges and leaves PV to be clipped that the battery could have absorbed. Clamp
                                # by battery_to_max (remaining charge headroom) so a near-full battery is not
                                # asked to absorb more than it can hold.
                                battery_draw = max(-reduce_by, -battery_to_max, -charge_rate_now_curve_dc_step)
                        else:
                            battery_draw = battery_draw - reduce_by

                        if battery_draw < 0:
                            pv_dc = min(abs(battery_draw), pv_now)
                        pv_ac = (pv_now - pv_dc) * inverter_loss_ac
                else:
                    if total_inverted > inverter_limit:
                        over_limit = total_inverted - inverter_limit
                        battery_draw = max(battery_draw - over_limit * inverter_loss, 0)

                # A forced export while PV is generating is scored like any other export. The calculate_export_on_pv
                # switch used to add pv_ac * export_rate * 5 here, which grew with the export price, froze the battery
                # through paid export events and blocked exports that make room ahead of clipping or negative prices,
                # so the switch and its penalty were removed (GH#6841).
                if battery_draw < 0:
                    battery_state = "f/"
                else:
                    battery_state = "f-"

                # Once force discharge starts the four hour rule is disabled
                four_hour_rule = False
            elif charge_window_active and soc < charge_limit_n:
                # Charge enable
                # Only tune charge rate on final plan not every simulation
                if pv_dc_headroom:
                    # Negative-buy curtailment kept only the PV the DC headroom takes (above): the grid supplies the AC limit and the PV adds to it
                    battery_rate_max_charge_combined = battery_rate_max_charge + min(battery_rate_max_charge_dc - battery_rate_max_charge, pv_now / step)
                elif inverter_hybrid and (battery_rate_max_charge_dc > battery_rate_max_charge):
                    # For a hybrid inverter if the DC rate is higher than the max charge rate then we can use some of the extra for PV charging.
                    pv_above = max((pv_now / step) - battery_rate_max_charge, 0)
                    battery_rate_max_charge_combined = battery_rate_max_charge + min(battery_rate_max_charge_dc - battery_rate_max_charge, pv_above)
                else:
                    battery_rate_max_charge_combined = battery_rate_max_charge

                # How much PV is still to come before this charge window closes?
                pv_window_kwh = 0.0
                if set_charge_low_power:
                    window_end_step = min(max(((charge_window[charge_window_n]["end"] - self.minutes_now) // step) * step, minute), self.forecast_minutes)
                    pv_window_kwh = pv_remaining_kwh.get(minute, 0.0) - pv_remaining_kwh.get(window_end_step, 0.0)

                charge_rate_now, charge_rate_now_curve = find_charge_rate(
                    minute_absolute,
                    soc,
                    charge_window[charge_window_n],
                    charge_limit_n,
                    battery_rate_max_charge_combined,
                    soc_max,
                    charge_rate_curve,
                    set_charge_low_power,
                    self.charge_low_power_margin,
                    battery_rate_min,
                    battery_rate_max_scaling,
                    battery_loss,
                    None,
                    pv_window_kwh=pv_window_kwh,
                    low_power_pv_threshold_w=self.low_power_pv_threshold_w,
                    solar_full_rate=self.set_charge_low_power_solar_full_rate,
                )
                charge_rate_now_curve_step = charge_rate_now_curve * step
                if site_import_limit > 0:
                    # Site import limit: the battery charges with whatever import is left after the house and car (#5490)
                    charge_rate_now_curve_step = min(charge_rate_now_curve_step, site_import_charge_max(pv_now, load_yesterday + car_load_energy_bypass + car_gone_kwh, site_import_limit, inverter_loss, inverter_loss_ac, inverter_hybrid, inverter_limit))
                    charge_rate_now_curve = charge_rate_now_curve_step / step

                battery_draw = -max(min(charge_rate_now_curve_step, max(charge_limit_n - soc, pv_now)), 0, -battery_to_max)
                battery_state = "f+"
                force_charging = True
                first_charge = min(first_charge, minute)

                if inverter_hybrid:
                    pv_dc = min(abs(battery_draw), pv_now)
                else:
                    pv_dc = 0
                pv_ac = (pv_now - pv_dc) * inverter_loss_ac

                if (charge_limit_n - soc) < (charge_rate_now_curve_step):
                    # The battery will hit the charge limit in this period, so if the charge was spread over the period
                    # it could be done from solar, but in reality it will be full rate and then stop meaning the solar
                    # won't cover it and it will likely create an import.
                    pv_compare = pv_dc + pv_ac
                    if pv_dc >= (charge_limit_n - soc) and (pv_compare < (charge_rate_now_curve_step)):
                        charge_time_remains = (charge_limit_n - soc) / charge_rate_now_curve  # Time in minute periods left
                        pv_in_period = pv_compare / step * charge_time_remains
                        potential_import = min((charge_rate_now_curve * charge_time_remains) - pv_in_period, (charge_limit_n - soc))
                        metric_keep += max(potential_import * import_rate, 0)
            else:
                # ECO Mode.
                #
                # Freeze Export is the same inverter mode with charging disabled: execute.py sets
                # the charge rate to 0 (or pauses charging via the timed pause) and otherwise
                # leaves the inverter in Demand/ECO mode, never touching the discharge rate. So it
                # shares this flow with the charge rate zeroed, rather than being modelled by a
                # parallel branch that has to re-derive the same AC balance. The old duplicate
                # branch had drifted and pinned battery_draw at 0, wrongly modelling Freeze Export
                # as Freeze Charge whenever load exceeded PV - see #4676.
                freeze_export = set_export_freeze and export_window_active and export_mode_now != EXPORT_MODE_IDLE and (export_mode_now == EXPORT_MODE_FREEZE or set_export_freeze_only)

                pv_ac = pv_now * inverter_loss_ac
                pv_dc = 0

                potential_to_charge = pv_ac
                required_for_load = load_yesterday
                # Only apply inverter losses on the amount we might draw from the battery and not on the PV amount (which is already inverted)
                if required_for_load > potential_to_charge:
                    required_for_load += (required_for_load - potential_to_charge) * inverter_loss_recp - (required_for_load - potential_to_charge)

                diff = required_for_load - potential_to_charge

                if diff > 0:
                    battery_draw = min(diff, discharge_rate_now_curve_step, inverter_limit, battery_to_min)
                    if band_hold:
                        # What the hold kept the battery from supplying, as the AC energy the house then took from the grid.
                        # The hold blocks it both through the reserve and by dropping the discharge rate during the charge
                        # window, so the free battery is taken to run at its full rate.
                        held_back = min(diff, battery_rate_max_discharge * step, inverter_limit) - battery_draw
                        if held_back > 0:
                            metric_keep += held_back * inverter_loss * band_hold_loss_factor * import_rate
                    battery_state = "e-"
                else:
                    # Battery draw is only subject to inverter limit for the AC part.
                    # Freeze Export disables charging, so the battery holds rather than absorbing
                    # the surplus - the #4207 recapture below is the only way it charges, and only
                    # for the part of the surplus the export limit cannot take.
                    charge_rate_scale = 0 if freeze_export else 1

                    if inverter_hybrid:
                        charge_rate_now_dc = battery_rate_max_charge_dc

                        charge_rate_now_curve_dc = charge_rate_lookup(soc, charge_rate_now_dc, soc_max, battery_rate_max_charge_dc, battery_rate_min) * battery_rate_max_scaling
                        charge_rate_now_curve_dc_step = charge_rate_now_curve_dc * step * charge_rate_scale

                        virtual_inverter_limit = inverter_limit + pv_now
                        battery_draw = max(diff, -charge_rate_now_curve_dc_step, -virtual_inverter_limit, -battery_to_max)
                    else:
                        battery_draw = max(diff, -charge_rate_now_curve_step * charge_rate_scale, -inverter_limit, -battery_to_max)

                    if battery_draw < 0:
                        battery_state = "e+"
                    else:
                        battery_state = "e~"

                    if inverter_hybrid:
                        pv_dc = min(abs(battery_draw), pv_now)
                    else:
                        pv_dc = 0
                    pv_ac = (pv_now - pv_dc) * inverter_loss_ac

                if freeze_export:
                    # Genuine PV surplus beyond what load+export_limit can absorb still charges the
                    # battery on inverters that implement a real "Feed-in First" mode (#4207) - e.g.
                    # FoxESS prioritises load, then export, then the battery. Gated on
                    # inverter_support_feedin_first: most inverters merely disable charging for
                    # Freeze Export, so their surplus really is clipped and recapturing it here would
                    # invent energy that never reaches the battery. Only the genuine overflow is
                    # charged (not the full charge rate), so freeze still holds SoC flat whenever the
                    # export limit alone can absorb all the surplus - matching the equivalent
                    # recapture logic in the force export branch above.
                    if diff < 0 and abs(diff) > effective_export_limit and self.inverter_can_charge_during_export and self.inverter_support_feedin_first:
                        over_limit = abs(diff) - effective_export_limit
                        if inverter_hybrid:
                            charge_rate_now_curve_dc = charge_rate_lookup(soc, battery_rate_max_charge_dc, soc_max, battery_rate_max_charge_dc, battery_rate_min) * battery_rate_max_scaling
                            charge_rate_now_curve_dc_step = charge_rate_now_curve_dc * step
                            battery_draw = max(-over_limit * inverter_loss_recp, -battery_to_max, -charge_rate_now_curve_dc_step)
                        else:
                            battery_draw = max(-over_limit * inverter_loss, -battery_to_max, -charge_rate_now_curve_step)

                        if battery_draw < 0:
                            pv_dc = min(abs(battery_draw), pv_now)
                            pv_ac = (pv_now - pv_dc) * inverter_loss_ac

                    # Some inverters (observed on AlphaESS) continue a small residual battery
                    # discharge during Freeze Export instead of covering house load. Treat the
                    # configured value as battery-side power and feed it into the normal AC balance:
                    # house load consumes it first and any surplus may reach the grid. Configuring
                    # this rate says the inverter leaks only this much rather than covering load, so
                    # it replaces the shortfall discharge computed above.
                    if inverter_freeze_export_discharge_rate > 0 and battery_draw >= 0:
                        freeze_draw = min(inverter_freeze_export_discharge_rate * step * battery_loss_discharge, battery_to_min)
                        freeze_diff = get_diff(freeze_draw, pv_dc, pv_ac, load_yesterday, inverter_loss, inverter_loss_recp)
                        if freeze_diff < 0 and abs(freeze_diff) > effective_export_limit:
                            freeze_draw = max(freeze_draw - (abs(freeze_diff) - effective_export_limit) * inverter_loss_recp, 0)
                        battery_draw = freeze_draw

                    if battery_draw < 0:
                        battery_state = "fz+"
                    elif battery_draw > 0:
                        battery_state = "fz-"
                    else:
                        battery_state = "fz~"

            # Clamp at inverter limit
            if inverter_hybrid:
                battery_inverted = get_total_inverted(battery_draw, pv_dc, 0, inverter_loss, inverter_hybrid)
                if battery_inverted > inverter_limit:
                    over_limit = battery_inverted - inverter_limit

                    if battery_draw + pv_dc > 0:
                        battery_draw = max(battery_draw - over_limit, 0)
                    else:
                        battery_draw = min(battery_draw + over_limit * inverter_loss, 0)

                    # Adjustment to charging from solar case
                    if battery_draw < 0:
                        pv_dc = min(abs(battery_draw), pv_now)
                        pv_ac = (pv_now - pv_dc) * inverter_loss_ac

                # Clip battery discharge back
                total_inverted = get_total_inverted(battery_draw, pv_dc, pv_ac, inverter_loss, inverter_hybrid)
                if total_inverted > inverter_limit and (battery_draw + pv_dc) > 0:
                    over_limit = total_inverted - inverter_limit
                    if battery_draw + pv_dc > 0:
                        battery_draw = max(battery_draw - over_limit, 0)

                    if battery_draw == 0:
                        total_inverted = get_total_inverted(battery_draw, pv_dc, pv_ac, inverter_loss, inverter_hybrid)
                        over_limit = 0
                        if total_inverted > inverter_limit:
                            over_limit = total_inverted - inverter_limit
                        battery_draw = max(-over_limit * inverter_loss, -charge_rate_now_curve_step, -battery_to_max, -pv_ac)

                    if battery_draw < 0:
                        pv_dc = min(abs(battery_draw), pv_now)
                        pv_ac = (pv_now - pv_dc) * inverter_loss_ac

                # Clip solar
                total_inverted = get_total_inverted(battery_draw, pv_dc, pv_ac, inverter_loss, inverter_hybrid)
                if total_inverted > inverter_limit:
                    over_limit = total_inverted - inverter_limit
                    pv_ac_before = pv_ac
                    pv_ac = max(pv_ac - over_limit * inverter_loss, 0)
                    pv_ac_no_loss = max(pv_ac_before - over_limit, 0)
                    clipped_today += pv_ac_before - pv_ac_no_loss
                    total_inverted = get_total_inverted(battery_draw, pv_dc, pv_ac, inverter_loss, inverter_hybrid)
            else:
                total_inverted = get_total_inverted(battery_draw, pv_dc, pv_ac, inverter_loss, inverter_hybrid)
                if total_inverted > inverter_limit:
                    over_limit = total_inverted - inverter_limit
                    if battery_draw > 0:
                        battery_draw = max(battery_draw - over_limit, 0)
                    else:
                        battery_draw = min(battery_draw + over_limit * inverter_loss, 0)

            # Export limit, clip PV output
            diff = get_diff(battery_draw, pv_dc, pv_ac, load_yesterday, inverter_loss, inverter_loss_recp)
            if diff < 0 and abs(diff) > effective_export_limit:
                over_limit = abs(diff) - effective_export_limit
                # Only solar PV is truly "clipped" (lost energy); excess battery discharge just gets limited
                pv_ac_before = pv_ac
                pv_ac = max(pv_ac - over_limit, 0)
                clipped_today += pv_ac_before - pv_ac

            # Adjust battery soc
            if battery_draw > 0:
                soc = max(soc - battery_draw / battery_loss_discharge, reserve_expected)
            else:
                if force_charging and io_confirmed_credit:
                    # Bird in hand: score only credit for what a charge window stores in a confirmed dispatch run
                    credit = io_confirmed_credit.get(minute_absolute, 0)
                    if credit and car_cancel is not None and step_reverted(car_cancel, minute // PREDICT_STEP, cancel_mask):
                        # The dispatch is cancelled, so there is no confirmed run to bank
                        credit = 0
                    if credit:
                        metric_keep -= min(-battery_draw * battery_loss, soc_max - soc) * credit
                soc = min(soc - battery_draw * battery_loss, soc_max)

            # Iboost finally count
            if self.iboost_enable:
                # iBoost Solar diversion model
                if self.iboost_solar and self.iboost_solar_excess:
                    excess = 0
                    if diff < 0:
                        excess = -diff
                    if iboost_rate_okay and iboost_today_kwh < self.iboost_max_energy and (excess > (self.iboost_min_power * step) and ((soc * 100.0 / soc_max) >= self.iboost_min_soc)) and (self.iboost_on_export or (export_window_n < 0)):
                        iboost_pv_amount = min(excess, max(self.iboost_max_power * step - iboost_amount, 0), max(self.iboost_max_energy - iboost_today_kwh - iboost_amount, 0))
                        load_yesterday += iboost_pv_amount
                        iboost_amount += iboost_pv_amount
                        if iboost_pv_amount > 0 and minute == 0:
                            iboost_running_solar = True

                # Cumulative iBoost energy
                iboost_today_kwh += iboost_amount

                # Model iboost reset
                if (minute_absolute % (24 * 60)) == ((24 * 60) - step):
                    iboost_today_kwh = 0

                # Save iBoost next prediction
                if minute == 0:
                    scaled_boost = (iboost_amount / step) * RUN_EVERY
                    iboost_next = round((self.iboost_today + scaled_boost), 6)
                    if iboost_next > self.iboost_today:
                        iboost_running = True

            # Count battery cycles
            battery_cycle = battery_cycle + abs(battery_draw)

            # Work out left over energy after battery adjustment
            diff = get_diff(battery_draw, pv_dc, pv_ac, load_yesterday, inverter_loss, inverter_loss_recp)
            if car_gone_kwh:
                # The car in a dispatch that has gone away is met by the grid (or PV surplus), never the battery
                diff += car_gone_kwh

            # Metric keep - pretend the battery is empty and you have to import instead of using the battery
            if best_soc_keep > 0 and soc <= best_soc_keep:
                # A manual or alert floor still costs something to miss at a free or negative rate (#5162)
                keep_rate = max(import_rate, KEEP_TARGET_MIN_RATE) if alert_keep > 0 else import_rate
                metric_keep += (best_soc_keep - soc) * keep_rate * keep_minute_scaling * step / 60.0

            # Metric keep max - pretend the excess above the ceiling should have been exported instead of held
            if best_soc_max >= 0 and soc >= best_soc_max:
                # Likewise a ceiling still costs something to break at a free or negative export rate (#5162)
                metric_keep += (soc - best_soc_max) * max(export_rate, KEEP_TARGET_MIN_RATE) * keep_minute_scaling * step / 60.0

            if diff > 0:
                # Import
                # All imports must go to home (no inverter loss) or to the battery (inverter loss accounted before above)
                import_kwh += diff

                if carbon_enable:
                    carbon_g += diff * carbon_intensity.get(minute, 0)

                if charge_window_active:
                    # If the battery is on charge anyhow then imports are at battery charging rate
                    import_kwh_battery += diff
                else:
                    # self.log("importing to minute %s amount %s kW total %s kWh total draw %s" % (minute, energy, import_kwh_house, diff))
                    import_kwh_house += diff

                # Account for premium for car charging in import metric
                # but it can't be more than we actually imported from the grid.
                car_amount_premium = min(diff, car_amount_premium)
                metric += import_rate * diff + car_rate_premium * car_amount_premium
                if dispatch_risk:
                    # Not on the car's share: the car stops with its dispatch
                    metric += dispatch_risk * (diff - car_amount_premium)
                if car_gone_kwh:
                    # The car's share of the import is paid at its own rate, not the worst-case rate
                    metric -= min(diff, car_gone_kwh) * (import_rate - car_gone_cost / car_gone_kwh)
                grid_state = "<"
            else:
                # Export
                energy = -diff
                export_kwh += energy
                if carbon_enable:
                    carbon_g -= energy * carbon_intensity.get(minute, 0)

                if not car_energy_reported_load:
                    # If the car is not reporting load, but we export then this export can
                    # end up in the car meaning we don't get the export profit.
                    # We can't really value the car charging amount so we just assume its 0 value
                    metric -= export_rate * max(0, energy - car_load_energy_bypass)
                else:
                    metric -= export_rate * energy

                # Show the symbol
                if diff != 0:
                    grid_state = ">"
                else:
                    grid_state = "~"

            # Record final soc & metric
            if record:
                # Store the number of minutes until the battery runs out
                if soc <= reserve:
                    minute_left = min(minute, minute_left)
                final_soc = soc

                if car_enable:
                    for car_n in range(self.num_cars):
                        final_car_soc[car_n] = round(car_soc[car_n], 3)
                        if minute == 0:
                            # Next car SoC
                            car_charging_soc_next[car_n] = round(car_soc[car_n], 3)

                final_metric = metric
                final_import_kwh = import_kwh
                final_import_kwh_battery = import_kwh_battery
                final_import_kwh_house = import_kwh_house
                final_export_kwh = export_kwh
                final_iboost_kwh += iboost_amount
                final_battery_cycle = battery_cycle
                final_metric_keep = metric_keep
                final_carbon_g = carbon_g
                final_load_kwh = load_kwh
                final_pv_kwh = pv_kwh

                # Store export data
                if diff < 0:
                    predict_export[minute] = energy
                    if minute <= first_charge:
                        export_to_first_charge += energy
                else:
                    predict_export[minute] = 0

                # Soc at next charge start
                if minute <= first_charge:
                    first_charge_soc = prev_soc

                # Record soc min
                if soc < soc_min:
                    soc_min_minute = minute_absolute
                soc_min = min(soc_min, soc)

            # Record state
            if debug_enable or save:
                predict_state[stamp] = "g" + grid_state + "b" + battery_state
                predict_battery_power[stamp] = round(battery_draw * (60 / step), 3)
                predict_battery_cycle[stamp] = round(battery_cycle, 3)
                # Two consecutive `step`-sized energy chunks cover 2*step minutes; convert to an
                # instantaneous kW reading with 60/(2*step) - a constant derived from `step` (the
                # simulation's fixed PREDICT_STEP), not plan_interval_minutes, which is unrelated
                # to how many raw steps are being summed here.
                predict_pv_power[stamp] = round((pv_forecast_minute_step[minute] + pv_forecast_minute_step.get(minute + step, 0)) * (60 / (2 * step)), 3)
                clipped_steps.append(clipped_today - clipped_before)
                predict_grid_power[stamp] = round(diff * (60 / step), 3)
                predict_load_power[stamp] = round((load_yesterday + car_gone_kwh) * (60 / step), 3)
                if carbon_enable:
                    predict_carbon_g[stamp] = round(carbon_g, 3)

            minute += step

        hours_left = minute_left / 60.0
        if self.debug_enable or save:
            self.hours_left = hours_left
            self.final_car_soc = final_car_soc
            self.predict_car_soc_time = predict_car_soc_time
            self.final_soc = round(final_soc, 4)
            self.final_metric = round(final_metric, 4)
            self.final_metric_keep = round(final_metric_keep, 4)
            self.final_import_kwh = round(final_import_kwh, 4)
            self.final_import_kwh_battery = round(final_import_kwh_battery, 4)
            self.final_import_kwh_house = round(final_import_kwh_house, 4)
            self.final_export_kwh = round(final_export_kwh, 4)
            self.final_load_kwh = round(final_load_kwh, 4)
            self.final_pv_kwh = round(final_pv_kwh, 4)
            self.final_iboost_kwh = round(final_iboost_kwh, 4)
            self.final_battery_cycle = round(final_battery_cycle, 4)
            self.final_soc_min = round(soc_min, 4)
            self.final_soc_min_minute = soc_min_minute
            self.export_to_first_charge = export_to_first_charge
            self.predict_soc_time = predict_soc_time
            self.first_charge = first_charge
            self.first_charge_soc = round(first_charge_soc, 4)
            self.predict_state = predict_state
            self.predict_battery_power = predict_battery_power
            self.predict_pv_power = predict_pv_power
            self.predict_pv_power_after_clipping = pv_power_after_clipping(predict_pv_power, clipped_steps, step)
            self.predict_grid_power = predict_grid_power
            self.predict_load_power = predict_load_power
            self.predict_iboost = predict_iboost
            self.predict_carbon_g = predict_carbon_g
            self.predict_export = predict_export
            self.metric_time = metric_time
            self.record_time = record_time
            self.predict_battery_cycle = predict_battery_cycle
            self.predict_soc = predict_soc
            self.pv_kwh_h0 = round(pv_kwh_h0, 4)
            self.import_kwh_h0 = round(import_kwh_h0, 4)
            self.export_kwh_h0 = round(export_kwh_h0, 4)
            self.load_kwh_h0 = round(load_kwh_h0, 4)
            self.load_kwh_time = load_kwh_time
            self.pv_kwh_time = pv_kwh_time
            self.import_kwh_time = import_kwh_time
            self.export_kwh_time = export_kwh_time

        if sim_hash is not None:
            self.prediction_cache[sim_hash] = (
                round(final_metric, 4),
                round(final_import_kwh_battery, 4),
                round(final_import_kwh_house, 4),
                round(final_export_kwh, 4),
                round(soc_min, 4),
                round(final_soc, 4),
                soc_min_minute,
                round(final_battery_cycle, 4),
                round(final_metric_keep, 4),
                round(final_iboost_kwh, 4),
                round(final_carbon_g, 4),
                [],
                [],
                iboost_next,
                iboost_running,
                iboost_running_solar,
                iboost_running_full,
            )

        return (
            round(final_metric, 4),
            round(final_import_kwh_battery, 4),
            round(final_import_kwh_house, 4),
            round(final_export_kwh, 4),
            round(soc_min, 4),
            round(final_soc, 4),
            soc_min_minute,
            round(final_battery_cycle, 4),
            round(final_metric_keep, 4),
            round(final_iboost_kwh, 4),
            round(final_carbon_g, 4),
            predict_soc if series else {},
            car_charging_soc_next,
            iboost_next,
            iboost_running,
            iboost_running_solar,
            iboost_running_full,
        )
