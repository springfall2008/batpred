# -----------------------------------------------------------------------------
# Predbat Home Battery System
# Copyright Trefor Southwell 2026 - All Rights Reserved
# This application maybe used for personal use only and not for commercial use
# -----------------------------------------------------------------------------
# fmt off
# pylint: disable=consider-using-f-string
# pylint: disable=line-too-long
# pylint: disable=attribute-defined-outside-init


"""Plan optimisation engine for charge/discharge scheduling.

Implements the search algorithm that finds optimal charge and discharge windows
by exploring combinations of price thresholds, window sizes, and SoC targets.
The search itself is serial Python: each fan-out queues its scenarios through
launch_run_prediction_* and the first handle read flushes them all through one
call to the C++ prediction kernel, which is where the threading now lives.
"""

from datetime import datetime, timedelta, timezone
from const import (
    CHARGE_SOC_STEPS_MAX,
    CAR_CHARGING_NOW_POWER_W,
    CLOUD_FACTOR_PV10,
    CLOUD_WINDOW_MINUTES,
    DYNAMIC_LOAD_CAR_CONFIRM_MINUTES,
    DYNAMIC_LOAD_CAR_FRESH_GAP_SECONDS,
    DYNAMIC_LOAD_CAR_LOAD_MINUTES,
    DYNAMIC_LOAD_CAR_LOW_FACTOR,
    DYNAMIC_LOAD_CAR_SENSOR_MINUTES,
    DYNAMIC_LOAD_CAR_START_MINUTES,
    PREDICT_STEP,
    PV_SCENARIO_NOMINAL,
    PV_SCENARIO_PV10,
    PV_SCENARIO_PV90,
    TIME_FORMAT,
    MINUTE_WATT,
    FULL_EXPORT_POWER,
    LOW_EXPORT_POWER_LEVELS,
    EXPORT_MODE_TARGET,
    EXPORT_MODE_FREEZE,
    EXPORT_MODE_IDLE,
)

from utils import (
    available_cpu_count,
    calc_percent_limit,
    clone_windows,
    dp0,
    dp1,
    dp2,
    dp3,
    dp4,
    remove_intersecting_windows,
    in_car_slot,
    export_mode_of,
    export_power_of,
    export_target_of,
    export_limit_sort_key,
    pack_export_limit,
    export_limit_exports_no_battery,
    export_limit_is_full_discharge,
    is_entity_id,
    merge_car_slots,
    round_out_to_period,
)
from config import INVERTER_DEF
from prediction import Prediction
from prediction_batch import export_end_soc_from_series, prediction_cache_key
from prediction_kernel import kernel_status_summary, set_window_start
from predbat_metrics import metrics
import time
from math import ceil
from car_cancel import build_car_cancel_table, cancellable_slots, cancelled_mask, cancelled_windows
from clip_exposure import CLIP_SCENARIOS, clip_charge_rate, clip_exposure

# How many windows the post-settle plan pass revisits when calculate_second_pass is off. The near-term
# windows are the ones about to be executed, so a small budget keeps the common path cheap; raising it
# picks up value further out at a proportional cost in planning time.
PLAN_PASS_WINDOW_BUDGET = 8


def resolve_batch_threads(threads, cpu_count_value):
    """Map the threads setting onto how many kernel lanes one batch may use.

    'auto' takes the usable core count - see available_cpu_count(), which is the host's cores except
    inside a container with a CPU limit - and is deliberately not capped beyond that. On a fast
    machine the curve is very flat and peaks slightly below the core count - measured on the 20-scenario benchmark, best of 3:
    serial 26.33s, 4 threads 24.89s, 6 threads 24.71s, 8 threads 24.91s, 16 threads 25.04s - so a cap
    looks attractive. But re-running with each job made eight times dearer, which is how a machine
    where the kernel dominates behaves, the curve stops turning over entirely: 48.92s serial, 32.03s
    at 4, 29.98s at 6, 29.85s at 8, 28.94s at 16.

    That makes the risk asymmetric. Capping at 4 costs 0.7% on the fast machine but 10.7% on the
    kernel-heavy one, while not capping costs 1.3% at worst. The worst case for a low cap is far
    worse than the worst case for none, so 'auto' is left alone and anyone who wants fewer lanes sets
    threads: explicitly.
    """
    if threads == "auto":
        return max(cpu_count_value, 1)
    return max(int(threads), 1)


# Octopus Intelligent (IOG) charge-skew gradient.
# io_adjusted (planned-dispatch) slots are at-risk: Octopus may move or remove them later.
# Instead of a flat penalty we apply a signed per-hour gradient across each contiguous IOG
# run: the earliest slots are discounted (ranked below equally-priced firm slots, so they
# are filled first) while the latest slots are penalised (so distant, more-likely-to-vanish
# IOG slots are not relied upon). Firm slots sit neutrally in the middle at the pivot point.
# The discount only applies to imminent slots (within IO_ADJUST_DISCOUNT_HORIZON_HOURS of
# now); distant future dispatch periods keep only the penalty side until they draw closer,
# which is re-evaluated every optimisation cycle.
IO_ADJUST_SLOPE = 1.0  # Pence per hour into the IOG run
IO_ADJUST_PIVOT_HOURS = 1.5  # Hours into the run where the adjustment crosses zero (firm level)
IO_ADJUST_MAX_DISCOUNT = 3.0  # Maximum pence discount applied to the earliest IOG slots
IO_ADJUST_MAX_PENALTY = 10.0  # Maximum pence penalty applied to the latest IOG slots
IO_ADJUST_DISCOUNT_HORIZON_HOURS = 3.0  # Only discount IOG slots that start within this many hours of now

# Octopus Intelligent "bird in hand" credit (see io_confirmed_credit_update()): score only, pence per kWh
# stored in the current half hour of the dispatch run a car is charging in, divided by 1 + n for the nth half hour after
# it. Kept well below any real price step so it only settles ties.
IO_CONFIRMED_CREDIT = 0.1


def slots_around(target_slots, slot_lengths):
    """
    Return a list of slot lengths around the target slots
    """
    slot_choices = []
    for slot_length in slot_lengths:
        if slot_length <= (target_slots * 2) and slot_length >= (target_slots // 2):
            slot_choices.append(slot_length)
    return slot_choices


def select_window_candidates(entries, threshold, charge_side, allow_freeze, accept=None):
    """
    Ordered, deduplicated list of (window_n, freeze) that a price threshold makes available.

    entries is a [price, window_n, freeze] list for one side of the search, in the order the
    optimiser considers them. A window is taken when its price passes threshold, its freeze flag is
    allowed by allow_freeze, it has not already been taken, and accept (when given) passes it. Only
    taken windows count as seen, so a window that accept rejects is offered again if it appears
    later - which is what the capped scan this replaces did.

    charge_side takes the entries whose price passes threshold >= price (a charge threshold), and
    otherwise threshold < price (an export threshold). The comparison is made inline rather than
    through a predicate: calling one per entry was most of the selection cost, as the levels pass
    scans these lists about 110,000 times a plan.

    The result is deliberately unbounded: capping at max_slots is the caller slicing the first
    max_slots off the front. That equivalence holds because the cap in the original scan was
    monotonic - once reached, nothing further was ever taken - and it is what lets one scan per
    price threshold serve every slot count the search tries. test_window_selection pins it against
    a reference implementation of the original capped loop, and pins the inline comparisons against
    the predicate form this function used to take.
    """
    chosen = []
    seen = set()
    for price, window_n, freeze in entries:
        if charge_side:
            if not threshold >= price:
                continue
        elif not threshold < price:
            continue
        if freeze and not allow_freeze:
            continue
        if window_n in seen:
            continue
        if accept is not None and not accept(window_n):
            continue
        seen.add(window_n)
        chosen.append((window_n, freeze))
    return chosen


def distinct_slot_trials(slot_choices, candidate_counts):
    """
    Slot counts worth trying for one side of the levels search, each with the freeze options it is new for.

    candidate_counts maps each freeze option to the number of windows select_window_candidates made
    available under it. A slot count selects the first min(max_slots, count) of those, so once a slot
    count reaches the candidate count every larger one picks the same windows again. With a handful of
    candidates and a slot length list that runs up to 48, most of the list is that repeat.

    Returns [(max_slots, [freeze, ...]), ...] in slot_choices order, keeping for each freeze option only
    the first slot count that reaches each effective count. A slot count that is a repeat under every
    freeze option is dropped. Order matters as much as membership: the search breaks ties on the first
    trial it sees and records that trial's slot counts to centre the fine pass on, so the survivors are
    exactly the trials the full sweep would have run, in the order it would have run them.
    """
    seen = {freeze: set() for freeze in candidate_counts}
    trials = []
    for max_slots in slot_choices:
        freeze_options = []
        for freeze, count in candidate_counts.items():
            effective = min(max_slots, count)
            if effective not in seen[freeze]:
                seen[freeze].add(effective)
                freeze_options.append(freeze)
        if freeze_options:
            trials.append((max_slots, freeze_options))
    return trials


MASK_64 = (1 << 64) - 1


def scenario_hash_entry(kind, window_n, value):
    """
    Hash contribution of one (window, limit value) pair for incremental scenario deduplication.

    Applies an avalanche mixing function (SplitMix64 finaliser) to the tuple hash: Python's tuple hash is nearly
    linear in the last element for small values, so raw tuple hashes summed across windows
    produce structural collisions (e.g. swapping which of two windows carries a modification).
    The avalanche makes the summed contributions behave like independent random values.
    """
    acc = hash((kind, window_n, value)) & MASK_64
    acc = ((acc ^ (acc >> 30)) * 0xBF58476D1CE4E5B9) & MASK_64
    acc = ((acc ^ (acc >> 27)) * 0x94D049BB133111EB) & MASK_64
    return acc ^ (acc >> 31)


class Plan:
    """Plan optimisation mixin for finding optimal charge/discharge windows.

    Implements the search algorithm that explores price thresholds,
    window combinations, and SoC targets to minimise the overall cost
    metric. Scenarios are evaluated in batches: launch_run_prediction_*
    queues them and reading the first handle runs the whole batch through
    one C++ kernel call, which spreads it across its own threads.
    """

    def dynamic_load(self):
        """
        Adjust load prediction based on current load
        Return True if load status has changed and hence we need to re-plan
        """
        prev_last_load_status = self.load_last_status
        prev_car_charging_now_modelled = {car_n for car_n, slots in enumerate(self.car_charging_now_slots) if slots}
        self.car_charging_now_slots = [[] for car_n in range(self.num_cars)]

        threshold_battery = self.battery_rate_max_discharge * MINUTE_WATT / 1000
        threshold_car = self.car_charging_threshold_kw()

        # Last period load analysis
        self.load_last_status = self.dynamic_load_classify(prev_last_load_status)

        # Update entity for last load
        self.dashboard_item(
            self.prefix + ".load_energy_last_period",
            state=dp3(self.load_last_period),
            attributes={
                "friendly_name": "Last period load",
                "state_class": "measurement",
                "unit_of_measurement": "kW",
                "icon": "mdi:home-lightning-bolt",
                "status": self.load_last_status,
                "excluded": dp3(self.load_last_period_excluded),
            },
        )
        self.log(
            "Dynamic load last period {:.2f}kW{}, status {}, threshold_battery {}kWh, threshold_car {}kWh,".format(
                self.load_last_period,
                " (of which {:.2f}kW is load_exclude_energy)".format(self.load_last_period_excluded) if self.load_last_period_excluded > 0 else "",
                self.load_last_status,
                threshold_battery,
                dp1(threshold_car),
            )
        )

        self.dynamic_load_baseline = {}

        # Dynamic load baselines are stored as kWh per PREDICT_STEP. When the car is inside the
        # inverter CT clamp, remove its measured energy from the most recent load period before
        # carrying a high-load observation into the next plan slot. The car-energy sensor is an
        # incrementing kWh series, so sum its per-minute increments over the same period as
        # load_last_period. If the sensor has no current increment, retain the planned-slot fallback
        # below for a charger whose energy sensor is lagging.
        # The forecast leaves the load_exclude_energy loads out, so the baseline does too
        load_last_period_energy = (self.load_last_period - self.load_last_period_excluded) / 60 * PREDICT_STEP
        # Planned car energy is also an upper-bound estimate for a sensor that has not caught up
        # yet. Calculate it over the same trailing period as load_last_period, including partial
        # slot overlaps, then convert the per-minute kW values to kWh.
        # A car reporting car_charging_now outside any slot is drawing power too, at its charging rate.
        car_load_planned = 0.0
        if self.car_energy_reported_load:
            for minute in range(self.minutes_now - PREDICT_STEP, self.minutes_now):
                car_load = in_car_slot(minute, self.num_cars, self.car_charging_slots)[0]
                for car_n in range(self.num_cars):
                    if not car_load[car_n] and self.car_charging_now_active(car_n) and car_n < len(self.car_charging_rate):
                        car_load[car_n] = self.car_charging_rate[car_n]
                car_load_planned += sum(car_load) / 60

        car_energy_sensor_used = False
        if self.car_energy_reported_load and self.car_charging_hold and self.car_charging_energy:
            car_energy_last_period = sum(self.get_from_incrementing(self.car_charging_energy, minute) for minute in range(PREDICT_STEP))
            if car_energy_last_period > 0:
                car_energy_to_exclude = max(car_energy_last_period, car_load_planned)
                load_last_period_energy = max(load_last_period_energy - car_energy_to_exclude, 0)
                car_energy_sensor_used = True
                self.log("Dynamic load adjust excluded {:.2f}kWh car energy from the last {} minutes".format(car_energy_last_period, PREDICT_STEP))
                if car_load_planned > car_energy_last_period:
                    self.log("Dynamic load adjust used planned car energy {:.2f}kWh because the sensor reported only {:.2f}kWh".format(car_load_planned, car_energy_last_period))

        # If measured car energy was unavailable, use the planned trailing-period energy as a fallback.
        if self.car_energy_reported_load and not car_energy_sensor_used:
            load_last_period_energy = max(load_last_period_energy - car_load_planned, 0)

        minutes_end_slot = int((self.minutes_now + self.plan_interval_minutes) / self.plan_interval_minutes) * self.plan_interval_minutes
        # A car charging now outside its plan is modelled whether or not dynamic load is on: execute_plan() holds the battery for it
        # either way, and an export window the plan picked over it would skip that hold
        self.dynamic_load_car_charging_now(minutes_end_slot)
        if self.metric_dynamic_load_adjust:
            minutes_now = self.minutes_now
            # When dynamic load is enabled, increase the load prediction in the current self.plan_interval_minutes minute period to match the
            # actual load (if the load is higher than expected), extending into the following period too once the load has been high for two
            # consecutive checks in a row. Cancelling the slots of a car that is not charging is done earlier in the cycle, before the rates
            # are built, by dynamic_load_car_check().
            if self.load_last_status == "high":
                have_printed = False
                minutes_end_baseline = minutes_end_slot
                if prev_last_load_status == "high":
                    # Load has been high for two consecutive checks, so also predict it will continue
                    # into the following slot to keep the plan up to date across the slot boundary
                    minutes_end_baseline = minutes_end_slot + self.plan_interval_minutes
                load_baseline = load_last_period_energy
                for minute_absolute in range(minutes_now, minutes_end_baseline, PREDICT_STEP):
                    if load_baseline > 0:
                        if not have_printed:
                            self.log("Dynamic load adjust is setting load minimum {:.2f}kWh at {}".format(load_baseline, self.time_abs_str(minute_absolute)))
                            have_printed = True
                        self.dynamic_load_baseline[minute_absolute] = load_baseline
            if prev_last_load_status != self.load_last_status:
                self.log("Dynamic load status changed from {} to {}".format(prev_last_load_status, self.load_last_status))
                return True

        # Which cars are modelled charging now - not the slots themselves, whose start moves every cycle
        car_charging_now_modelled = {car_n for car_n, slots in enumerate(self.car_charging_now_slots) if slots}
        if car_charging_now_modelled != prev_car_charging_now_modelled:
            self.log("Dynamic load cars modelled charging now changed from {} to {}".format(sorted(prev_car_charging_now_modelled), sorted(car_charging_now_modelled)))
            return True
        return False

    def car_charging_now_active(self, car_n):
        """
        Whether car_n reports charging now (car_charging_now, as read at the start of this cycle).
        """
        return car_n < len(self.car_charging_now) and bool(self.car_charging_now[car_n])

    def dynamic_load_car_charging_now(self, minutes_end_slot):
        """
        Model a car that reports charging now, but that no slot with energy covers, as charging at its rate
        until minutes_end_slot - the end of the current plan interval. Runs every cycle, whether or not
        dynamic load is on, as execute_plan() holds the battery for such a car either way.

        The slot goes into car_charging_now_slots, never car_charging_slots: that is the published car plan,
        which drives binary_sensor.predbat_car_charging_slot and so the charger, and a slot there would keep
        the charge going on its own. The live plan's prediction and export windows read it through
        car_charging_slots_model(), so the battery is held for the car there as execute_plan() holds it.
        """
        for car_n in range(self.num_cars):
            if not self.car_charging_now_active(car_n) or car_n >= len(self.car_charging_rate):
                continue
            covered = any(slot["start"] <= self.minutes_now < slot["end"] and slot.get("kwh", 0) > 0 for slot in (self.car_charging_slots[car_n] if car_n < len(self.car_charging_slots) else []))
            if covered or minutes_end_slot <= self.minutes_now:
                continue
            kwh = dp3(self.car_charging_rate[car_n] * (minutes_end_slot - self.minutes_now) / 60)
            self.car_charging_now_slots[car_n] = [{"start": self.minutes_now, "end": minutes_end_slot, "kwh": kwh, "octopus": False}]
            self.log("Car {} is charging now outside its plan, modelling {}kWh until {}".format(car_n, kwh, self.time_abs_str(minutes_end_slot)))

    def car_charging_slots_model(self):
        """
        The car slots the live plan models: car_charging_slots with any car_charging_now_slots in front, so
        in_car_slot() - which stops at the first slot covering a minute - finds the charging-now slot ahead
        of a covering slot with no energy left. The lists are new, the slot dicts are shared.
        """
        now_slots = self.car_charging_now_slots
        # Always a fresh list per car, so a caller that edits the model can never edit the published plan
        return [(now_slots[car_n] if car_n < len(now_slots) else []) + list(slots) for car_n, slots in enumerate(self.car_charging_slots)]

    def car_charging_threshold_kw(self):
        """
        car_charging_threshold in kW, the unit of load_last_period - it is held in kWh per minute.
        """
        return self.car_charging_threshold * MINUTE_WATT / 1000

    def dynamic_load_classify(self, previous=None):
        """
        Classify load_last_period as "high" (above the battery's discharge rate), "low" (below both the
        battery rate and the car's low-load cut-off, so no car can be charging) or "baseline".

        Shared by dynamic_load(), which runs after the inverter fetch, and dynamic_load_car_check(), which
        runs before it and so uses the previous cycle's battery_rate_max_discharge - it barely moves
        between cycles, and the car grace period spans several of them.

        A high load_last_period is re-checked against the live load_power, as a low one is for the car check.
        load_last_period is the difference of an energy counter over PREDICT_STEP, and a counter that moves in
        whole kWh (Solis) reads as 0 or 12kW over five minutes, so each step looks like a load spike. A live
        reading below the threshold makes it "baseline": no evidence either way. With no live reading the
        counter stands as before, so a load_power sensor that is down does not switch dynamic load off.

        previous is the last status, from dynamic_load(): an unconfirmed reading leaves a "low" or "baseline"
        status as it was, so a counter step is not a status change and does not force a re-plan.

        The "high" test leaves out the load_exclude_energy loads: a high status sets a floor on a forecast that leaves
        them out. The live reading that confirms it is only a check against a counter step, and is an instant, not
        a 5-minute average like the excluded share, so it is compared as measured. The "low" test, which the car
        check reads, keeps the measured load (see Fetch.load_last_period_exclude()).
        """
        threshold_battery = self.battery_rate_max_discharge * MINUTE_WATT / 1000
        load_for_forecast = self.load_last_period - self.load_last_period_excluded
        if load_for_forecast >= threshold_battery:
            _, live_load = self.dynamic_load_car_live_load()
            if live_load is not None and live_load < threshold_battery * 0.9:
                self.log("Dynamic load last period {:.2f}kW{} is high but live load {:.2f}kW does not confirm it".format(load_for_forecast, " (less load_exclude_energy)" if self.load_last_period_excluded > 0 else "", live_load))
                return previous if previous in ("low", "baseline") else "baseline"
            return "high"
        if (self.load_last_period < (threshold_battery * 0.9)) and (self.load_last_period < self.dynamic_load_car_low_kw()):
            return "low"
        return "baseline"

    def dynamic_load_car_confirm_charging(self):
        """
        Whether the load over the last PREDICT_STEP confirms a car is charging (#6769).

        With car_charging_energy set, that is the car energy alone: the house load also holds a cooker, a hot tub or
        a heat pump, none of which is a car charging. As the car's own reading, it needs only the car_charging_now
        power (CAR_CHARGING_NOW_POWER_W), not car_charging_threshold, which is set to tell a car from house load and
        is above what some cars draw. Without it the house load stands in at car_charging_threshold, less the
        load_exclude_energy loads the user has said are not a car.
        """
        if self.car_charging_energy:
            car_kw = sum(self.get_from_incrementing(self.car_charging_energy, minute) for minute in range(PREDICT_STEP)) * 60 / PREDICT_STEP
            return car_kw >= CAR_CHARGING_NOW_POWER_W / 1000
        return self.load_last_period - self.load_last_period_excluded >= self.car_charging_threshold_kw()

    def dynamic_load_car_low_kw(self):
        """
        The load in kW under which no car can be charging: DYNAMIC_LOAD_CAR_LOW_FACTOR of car_charging_threshold.
        """
        return self.car_charging_threshold_kw() * DYNAMIC_LOAD_CAR_LOW_FACTOR

    def dynamic_load_car_live_load(self):
        """
        The live house load from the load_power sensors, as (configured, kW): the total across inverters,
        or None when any of them has no reading ("unknown", "unavailable", missing from HA) - part of the
        load is not the load. configured is False when load_power is not set at all.

        Summed as Inverter.update_status() sums it: load_power plus the inverter type's extra load_power_N
        sensors (Solis reports the bypass load on load_power_1), where one left out of apps.yaml counts as
        nothing, then load_power_invert.

        Read from the sensors rather than the inverters: dynamic_load_car_check() runs before
        fetch_inverter_data(), where their load_power is still the previous cycle's.
        """
        entities = self.args.get("load_power", None)
        if not entities:
            return False, None
        if not isinstance(entities, list):
            entities = [entities]
        total = 0.0
        for inverter_n in range(len(entities)):
            inverter_type = self.get_arg("inverter_type", None, indirect=False, index=inverter_n)
            num_load_entities = INVERTER_DEF.get(inverter_type, {}).get("num_load_entities", 1)
            power = 0.0
            for arg in ["load_power"] + ["load_power_{}".format(extra_n) for extra_n in range(1, num_load_entities)]:
                value = self.args.get(arg, None)
                if isinstance(value, list):
                    value = value[inverter_n] if inverter_n < len(value) else None
                if not value:
                    continue
                try:
                    power += float(self.resolve_arg(arg, value, default=None, quiet=True, required_unit="W"))
                except (ValueError, TypeError):
                    return True, None
            if self.get_arg("load_power_invert", default=False, index=inverter_n):
                power = -power
            total += power
        return True, total / 1000.0

    def dynamic_load_car_evidence(self, car_n, minute, now, dispatch_start, dispatch_end):
        """
        Whether car_n, inside a dispatch running dispatch_start to dispatch_end, is not charging at minute
        (exact) / now, and how long that must hold before its slots are cancelled.

        Returns (not_charging, grace_minutes, timed_at, awaiting): not_charging is True (not charging), False
        (charging) or None (no evidence either way), timed_at is the clock the grace is measured on, and awaiting
        is True when there is no evidence only because the load test is waiting for a newer reading (see
        dynamic_load_car_load_stale()) - a grace period already running is kept rather than restarted.

        car_charging_now is used whenever it names a real entity - a static literal in apps.yaml can never
        report the car stopping. An "unknown"/"unavailable" reading is no evidence, rather than a stop. A
        "not charging" reading only counts from DYNAMIC_LOAD_CAR_START_MINUTES into the dispatch, while the
        car and charger wake up; "charging" counts anywhere. The grace is timed on the exact clock.

        Any car's car_charging_now reading "charging" counts as charging for every car (see
        dynamic_load_any_car_charging_now()), whatever the car's own sensor says.

        Without a sensor the low-load test stands in, but only when the car is inside the CT clamp
        (car_energy_reported_load): otherwise its charging never shows in the load at all. load_last_period
        averages the PREDICT_STEP minutes up to minutes_now, so it only counts when that whole window lies
        inside the dispatch, and the grace is timed on that 5 minute grid. It is skipped just after
        midnight, when the load_today sensor resets, and without load history.

        A low load_last_period alone is not enough where load_power is set: it lags a car that is still
        ramping up, and a cloud inverter's late readings, so a car at full power can read low (GH#5461).
        The live load has to be low too. Live load that is not low, or has no reading, makes a low window
        no evidence either way - it neither cancels the car nor resumes it. So does a low window with no reading
        newer than its start from a cloud inverter polled less often than the plan runs (#6471), but that one
        keeps a grace period running: the next newer reading decides it.
        """
        if self.dynamic_load_any_car_charging_now():
            return False, DYNAMIC_LOAD_CAR_SENSOR_MINUTES, now, False
        if car_n in self.dynamic_load_car_sensors:
            charging = self.car_charging_now_reading(car_n)
            if charging is None:
                return None, DYNAMIC_LOAD_CAR_SENSOR_MINUTES, now, False
            if minute < dispatch_start + DYNAMIC_LOAD_CAR_START_MINUTES:
                return None, DYNAMIC_LOAD_CAR_SENSOR_MINUTES, now, False
            return True, DYNAMIC_LOAD_CAR_SENSOR_MINUTES, now, False
        grid_now = self.midnight_utc + timedelta(minutes=self.minutes_now)
        if self.car_energy_reported_load:
            # No load history (e.g. a load_forecast-only install, where load_last_period is a hard-coded
            # 0) is not low load - it is no reading at all
            if self.minutes_now <= 5 or not self.load_minutes:
                return None, DYNAMIC_LOAD_CAR_LOAD_MINUTES, grid_now, False
            if self.minutes_now - PREDICT_STEP < dispatch_start or self.minutes_now > dispatch_end:
                return None, DYNAMIC_LOAD_CAR_LOAD_MINUTES, grid_now, False
            age = self.dynamic_load_car_load_age()
            low = self.dynamic_load_car_load_low(car_n, age=age)
            if low is None:
                return None, DYNAMIC_LOAD_CAR_LOAD_MINUTES, grid_now, age == "awaiting"
            return low, DYNAMIC_LOAD_CAR_LOAD_MINUTES, grid_now, False
        return None, DYNAMIC_LOAD_CAR_LOAD_MINUTES, grid_now, False

    def dynamic_load_car_load_low(self, car_n, log=True, age=None):
        """
        Whether the house load says car_n, inside the CT clamp, is not charging: True when load_last_period is
        low (see dynamic_load_classify()) and so is the live load, False when load_last_period is not low (the
        car may be charging), None when only the window is low - the live load is not, or has no reading, so it
        is no evidence either way (see dynamic_load_car_evidence()). A low window is also no evidence while the
        load is from a cloud inverter that has not delivered a reading since the window began, or has stopped
        reporting (see dynamic_load_car_load_age(), whose answer the caller can pass as age). The caller checks the
        window is the one it means. With log True the low reading is logged.
        """
        if self.dynamic_load_classify() != "low":
            return False
        if age is None:
            age = self.dynamic_load_car_load_age()
        if age != "fresh":
            if log:
                self.log(
                    "Octopus Intelligent: car {} load last period {:.2f}kW is low, but {} - no evidence".format(
                        car_n, self.load_last_period, "no new load reading has arrived since the window began" if age == "awaiting" else "the cloud load readings have stopped"
                    )
                )
            return None
        live_configured, live_load = self.dynamic_load_car_live_load()
        live_low = not live_configured or (live_load is not None and live_load < self.dynamic_load_car_low_kw())
        if log:
            self.log(
                "Octopus Intelligent: car {} load last period {:.2f}kW is low (under {:.2f}kW), live load {} - {}".format(
                    car_n, self.load_last_period, self.dynamic_load_car_low_kw(), "{:.2f}kW".format(live_load) if live_load is not None else ("unavailable" if live_configured else "not configured"), "not charging" if live_low else "no evidence"
                )
            )
        return True if live_low else None

    def dynamic_load_car_load_age(self):
        """
        How the house load the low-load test judges compares with its window (the PREDICT_STEP minutes up to
        minutes_now): "fresh", "awaiting" or "down".

        A cloud inverter that is polled less often than the plan runs (GE Cloud with ge_cloud_status_poll_minutes above 5, #6471)
        records in load_reading_at, as (read_at, max_age_seconds), when its latest complete load reading was taken.
        Until one taken after the window began arrives ("awaiting"), the load_today counter is flat across the window
        and the live load is the reading from before it, so a car that started charging since would read as not
        charging. A reading older than max_age_seconds means the source has stopped reporting ("down": a 429 hold,
        access denied, the component stopped): still no evidence, but no grace period is carried across it either.
        Sources that do not record a time are always "fresh".
        """
        age = "fresh"
        window_start = self.minutes_now - PREDICT_STEP
        # A copy: the GE Cloud component thread adds and removes its entry while the plan thread reads it
        for read_at, max_age_seconds in list(self.load_reading_at.values()):
            # load_minutes is built back from now_utc, which carries clock_skew, against the real timestamps of the
            # history, so the window is midnight_utc + minutes_now on the real clock: no skew to take off
            if self.dynamic_load_car_minutes_of(read_at) >= window_start:
                continue
            if (self.now_utc_real - read_at).total_seconds() > max_age_seconds:
                return "down"
            age = "awaiting"
        return age

    def dynamic_load_any_car_charging_now(self):
        """
        Whether any car's car_charging_now entity reads charging right now.

        Octopus links a dispatch to one car, but with two chargers Predbat cannot tell which one that car
        is plugged into - myenergi automatic set-up numbers the Zappis by serial - so the car Predbat
        calls 0 can read idle while the dispatch's car charges on the charger it calls 1. Any car charging
        is taken as the dispatch running, so it is never cancelled for being on the other charger.
        """
        return any(self.car_charging_now_reading(car_n) for car_n in self.dynamic_load_car_sensors)

    def car_charging_now_reading(self, car_n):
        """
        Read car_n's car_charging_now entity live: True (charging), False (not charging) or None (no
        entity, or no evidence).

        Reads the entity cached by dynamic_load_car_refresh_sensors() rather than get_arg(index=...): the
        polls call this every 15 seconds, and an indexed read of a single (non-list) sensor shared by
        several cars logs a set-up warning each time. No default: an entity HA does not have (deleted,
        renamed, integration reloading) must read as no evidence, not resolve to a "no" that looks like
        the car has stopped.
        """
        entity_id = self.dynamic_load_car_sensors.get(car_n)
        if not entity_id:
            return None
        # required_unit: a charging power sensor is compared in watts (see car_charging_now_value())
        return self.car_charging_now_value(self.resolve_arg("car_charging_now", entity_id, default=None, required_unit="W"))

    def dynamic_load_car_note_readings(self, now, idle_only=False):
        """
        Read every car's car_charging_now and track when each went from not charging to charging, for
        dynamic_load_car_fresh_start(). The 15 second poll calls this before judging any car, so a car judged
        on another car's sensor sees this tick's start. Times are on the dispatch-check clock
        (dynamic_load_car_minute(), clock skew added) so they compare with the half hour being judged.

        A start counts as fresh when the "not charging" reading before it was taken since its half hour began,
        or at most DYNAMIC_LOAD_CAR_FRESH_GAP_SECONDS earlier. Otherwise - Predbat has just started, or the poll
        has been paused - the first "charging" reading may be a sensor still showing a charge that ended before
        the boundary. "unknown"/"unavailable" changes nothing.

        The 5 minute cycle calls this too, as the poll waits while the cycle on the boundary plans. It passes
        idle_only when it cannot tell when the readings were taken: an idle reading dated early is safe, a start
        dated early could be placed before the boundary.
        """
        minute = self.dynamic_load_car_minute(now)
        at = self.midnight_utc + timedelta(minutes=minute)
        period_start = self.midnight_utc + timedelta(minutes=minute - minute % 30)
        for car_n, entity_id in self.dynamic_load_car_sensors.items():
            reading = self.car_charging_now_reading(car_n)
            state = self.dynamic_load_car_charge_from.get(car_n)
            # Readings of a sensor the car no longer uses say nothing about this one
            if state and state["entity"] != entity_id:
                state = None
            if reading is False:
                self.dynamic_load_car_charge_from[car_n] = {"entity": entity_id, "charging": False, "idle_at": at, "from": None}
            elif reading and not idle_only and (state is None or not state["charging"]):
                idle_at = state["idle_at"] if state else None
                fresh = idle_at is not None and (idle_at >= period_start or (at - idle_at).total_seconds() <= DYNAMIC_LOAD_CAR_FRESH_GAP_SECONDS)
                self.dynamic_load_car_charge_from[car_n] = {"entity": entity_id, "charging": True, "idle_at": None, "from": at if fresh else None}

    def dynamic_load_car_fresh_start(self, minute, dispatch_end):
        """
        Whether a car still reading charging was seen to start since the half hour holding minute began, and
        before dispatch_end (dynamic_load_car_note_readings()) - the cycle judges the dispatch on its own clock,
        read before the fetch, so a start it reads after the dispatch has ended must not count. A sensor can still read charging for a car that stopped just before
        the boundary, which is why readings early in a half hour do not normally confirm it - but such a sensor
        does not read idle and then charging again. Any car will do, as any car charging is taken as the
        dispatch running (dynamic_load_any_car_charging_now()).

        Not proof against a sensor late on both edges: one that reports a charge ending at 13:59:40 from
        14:00:10 to 14:00:50 looks like a fresh start. A car first read charging before the boundary is not a
        fresh start either, so a dispatch over within 2 minutes is not confirmed by it (GH#6354).
        """
        period_start = self.midnight_utc + timedelta(minutes=minute - minute % 30)
        ended_at = self.midnight_utc + timedelta(minutes=dispatch_end)
        for car_n, entity_id in self.dynamic_load_car_sensors.items():
            state = self.dynamic_load_car_charge_from.get(car_n)
            if state and state["entity"] == entity_id and state["charging"] and state["from"] is not None and period_start <= state["from"] < ended_at and self.car_charging_now_reading(car_n):
                return True
        return False

    def dynamic_load_car_minute(self, now):
        """
        now as minutes since midnight_utc on the exact clock (clock skew added, not floored to PREDICT_STEP as
        minutes_now is) - Octopus dispatches start and end at any minute, and a slot judged on the floored
        minute still looked in progress for up to 5 minutes after it ended.
        """
        return (now + timedelta(minutes=self.args.get("clock_skew", 0)) - self.midnight_utc).total_seconds() / 60

    def dynamic_load_car_dispatch(self, car_n, minute):
        """
        The dispatch car_n is in at minute, as (start, end), or None. Slots that touch or overlap are one
        dispatch, so a long dispatch split into half hours has no start band at each join. A slot the check
        has already cancelled still counts - the car is meant to be charging in it.
        """
        slots = car_n < len(self.car_charging_slots) and self.car_charging_slots[car_n] or []
        run = None
        for slot in sorted(slots, key=lambda slot: slot["start"]):
            if run and slot["start"] <= run[1]:
                run[1] = max(run[1], slot["end"])
                continue
            if run and run[0] <= minute < run[1]:
                return (run[0], run[1])
            run = [slot["start"], slot["end"]]
        if run and run[0] <= minute < run[1]:
            return (run[0], run[1])
        return None

    def dynamic_load_car_is_octopus(self, car_n):
        """
        Whether car_n is an Octopus Intelligent car: its slots were built by Octopus Intelligent charging
        (load_octopus_slots() marks them), or it is on Intelligent (car_on_octopus_intelligent()) with no
        dispatch listed this cycle.

        Only those slots are ever cancelled. Predbat-led charging is a different mechanism: Predbat itself
        decides when the car charges and its car_charging_slot sensor drives the charger, so cancelling
        a slot would stop the very charge the check is waiting to see. A car on Intelligent never has
        Predbat-led slots (fetch_sensor_data_car_planning() skips it), so between its dispatches it is
        still an Octopus car - otherwise, with octopus_intelligent_trust_slots Off, a cycle with no slots
        listed would store it as trusted and the next dispatch would start trusted (#6820).
        """
        slots = self.car_charging_slots[car_n] if car_n < len(self.car_charging_slots) else []
        return any(slot.get("octopus", False) for slot in slots) or (not slots and self.car_on_octopus_intelligent(car_n))

    def car_on_octopus_intelligent(self, car_n):
        """
        Whether car_n is on Octopus Intelligent: octopus_intelligent_charging is on and the car has an
        octopus_intelligent_slot entity of its own, as fetch_sensor_data_cars() reads them.
        """
        if not self.octopus_intelligent_charging:
            return False
        iog_entities = self.get_arg("octopus_intelligent_slot", indirect=False)
        if iog_entities and not isinstance(iog_entities, list):
            iog_entities = [iog_entities]
        iog_entities = iog_entities or []
        return car_n < len(iog_entities) and bool(iog_entities[car_n])

    def dynamic_load_car_trusted_by_default(self, car_n):
        """
        Whether car_n's slots are trusted while there is no evidence about them - outside a slot, or
        before the car has been seen either way inside one.

        Trusted unless octopus_intelligent_trust_slots is Off, which reverses that for an Octopus
        Intelligent car: its slots are assumed not to happen until the car is seen charging in one.
        """
        return self.octopus_intelligent_trust_slots or not self.dynamic_load_car_is_octopus(car_n)

    def dynamic_load_car_active(self, car_n):
        """
        Whether slot confirmation applies to car_n: an Octopus Intelligent car, with octopus_intelligent_dynamic
        on (the default). It is independent of metric_dynamic_load_adjust, which is only the load estimate.

        Never under the window billing rule (dispatch_billing_window()): the supplier bills the whole planned
        dispatch off-peak whether the car charges in it or not, so there is nothing to cancel (GH#5521).
        """
        return self.octopus_intelligent_dynamic and self.dynamic_load_car_is_octopus(car_n) and not self.dispatch_billing_window()

    def io_confirmed_credit_update(self, save=True):
        """
        Build io_confirmed_credit, the "bird in hand" credit the prediction gives the battery for charging in
        the dispatch run a car is charging in now: {minute: pence per kWh stored}, empty when there is none.

        A dispatch only makes the house cheap if the car really charges in it, and the car can be unplugged at
        any time, so the half hour it is charging in now is the one certain part of the run. Charging there
        scored the same as waiting for the fixed off-peak window when the battery looked able to wait, so the
        planner waited and a house could run out first.

        The run is boosted while a car is in one of its dispatches and the dispatch check has not cancelled it
        (dynamic_load_car_effective) - the same decision that shows a cancelled slot with a "?". With
        octopus_intelligent_trust_slots Off that means the car has been seen charging in it; where the check
        does not apply (octopus_intelligent_dynamic Off, or the window billing rule) it means the dispatch has
        started.

        The run is the minutes from now that a dispatch made cheap (io_adjusted): a dispatch inside the fixed
        off-peak window risks nothing. The credit is IO_CONFIRMED_CREDIT for the current half hour, divided by
        1 + n for the nth after it, so the charge lands where it is least likely to vanish. It is score only
        (metric_keep): cost is never touched, so a genuinely cheaper slot still wins.

        The map also marks the run as confirmed for the PV10 hedge in Prediction.run_prediction(): a dispatch
        minute in it is not assumed gone, as a dispatch that goes away is seen within a cycle, and the house and
        battery pay RUN_EVERY minutes of each half hour at the worst-case rate instead.

        Returns True when a run has just become boosted, so the fetch asks for a replan: with
        octopus_intelligent_trust_slots On nothing else does, as a trusted dispatch starting changes no rates.
        The incumbent plan was optimised without the credit, which is far smaller than
        metric_min_improvement_plan, so io_confirmed_tiebreak lets should_replace_plan() take a plan that costs
        no more on that one replan. Later replans compare two plans both scored with the credit, so the usual
        hysteresis applies and the plan is not replaced every cycle of the run. With save False (compare.py)
        the credit is built but the state is not advanced.
        """
        minute = self.dynamic_load_car_minute(self.now_utc_real)
        boosted = any(self.dynamic_load_car_is_octopus(car_n) and not self.dynamic_load_car_effective.get(car_n, False) and self.dynamic_load_car_dispatch(car_n, minute) is not None for car_n in range(self.num_cars))

        credit = {}
        if boosted:
            period_start = (self.minutes_now // 30) * 30
            run_minute = self.minutes_now
            while self.io_adjusted.get(run_minute, False) and run_minute < self.minutes_now + self.forecast_minutes:
                credit[run_minute] = IO_CONFIRMED_CREDIT / (1 + (run_minute - period_start) // 30)
                run_minute += 1
        self.io_confirmed_credit = credit

        active = bool(credit)
        if not save:
            return False
        newly = active and not self.io_confirmed_active
        if active != self.io_confirmed_active:
            if active:
                self.log("Octopus Intelligent: car charging in its dispatch, preferring battery charge in the run to {}".format(self.time_abs_str(max(credit) + 1)))
            else:
                self.log("Octopus Intelligent: dispatch run over or cancelled, no longer preferring battery charge in it")
            self.io_confirmed_active = active
        if newly:
            self.io_confirmed_tiebreak = True
        return newly

    def io_dispatch_withdrawn_update(self, save=True):
        """
        Arm the forced replan (plan_replace_forced) when the supplier has withdrawn the dispatch rate from
        minutes the plan in force charges the battery in. Returns True when it has, so the fetch asks for a
        replan.

        Octopus can shorten or drop a planned dispatch at any time: the car nears its target, the ready time
        is changed, smart charging is paused. The minutes it gives up go back to the full rate and no low-rate
        window covers them any more, so the optimiser can no longer build a charge there. The incumbent still
        has one, made while the dispatch stood. Charging in it now costs the full rate, yet metric_keep credits
        it for the fuller battery by more than a new plan saves in cost, so should_replace_plan() kept it on
        every replan and the battery grid-charged at the full rate until that window ran out.
        dynamic_load_car_check() arms the forced replan when Predbat itself cancels a dispatch (#6361); this
        does the same when the supplier does.

        The dispatch minutes (io_adjusted) of the last cycle are compared with this one's, from now onwards and
        outside the fixed off-peak window, where a dispatch never changes the rate. Only a withdrawal the
        incumbent charges in counts, so a dispatch that is merely re-planned elsewhere does not cost the plan
        its hysteresis. The minutes count from midnight, so last cycle's are moved onto this cycle's midnight
        first. With save False (compare.py), or on a cycle whose import rates did not load (so no minute is marked
        at all), nothing is compared and the state is not advanced.
        """
        if not save or not self.rate_import:
            return False
        current = {minute for minute, marked in (self.io_adjusted or {}).items() if marked}
        previous = self.io_dispatch_minutes_prev
        self.io_dispatch_minutes_prev = (self.midnight_utc, current)
        if not previous or not self.plan_valid:
            return False

        offset = int((self.midnight_utc - previous[0]).total_seconds() // 60)
        withdrawn = {minute - offset for minute in previous[1]} - current
        withdrawn = sorted(minute for minute in withdrawn if minute >= self.minutes_now and not self.in_iog_fixed_window(minute))
        if not withdrawn:
            return False

        charged = [minute for minute in withdrawn if any(limit > 0 and window["start"] <= minute < window["end"] for window, limit in zip(self.charge_window_best, self.charge_limit_best))]
        if not charged:
            return False
        self.log("Octopus Intelligent: dispatch rate withdrawn from {} to {}, where the plan charges the battery - the next plan replaces it".format(self.time_abs_str(charged[0]), self.time_abs_str(charged[-1] + 1)))
        self.plan_replace_forced = True
        return True

    def dynamic_load_car_strip_from(self, car_n):
        """
        The first minute (since midnight_utc) from which car_n's dispatches lose their cheap rate, or None
        when the car is not cancelled this cycle and they keep it. The one place that decides it, for
        everything that removes the rate (rate_add_io_slots() and dynamic_load_car_strip_feed_rates()).

        Normally now, but not before the end of the half hour the car was last seen charging in: once a
        dispatch has started, Octopus bills that whole half hour off-peak, so a car that reaches its
        planned kWh and stops part-way through it leaves the rest still cheap for the house (GH#5316).
        The car's own slots are cancelled as usual - it is no longer charging.

        The confirmation is never cleared, only outlived: it is a time, so once that half hour is over this
        is simply now again. It has to outlast the dispatch, which can end (or be cut short by Octopus as
        the car finishes) part-way through the half hour, leaving the car outside any dispatch and, with
        octopus_intelligent_trust_slots Off, not trusted for the rest of it.
        """
        if not self.dynamic_load_car_effective.get(car_n, False):
            return None
        confirmed = self.dynamic_load_car_confirmed.get(car_n)
        if confirmed is None or self.midnight_utc is None:
            return self.minutes_now
        return max(self.minutes_now, int((confirmed - self.midnight_utc).total_seconds() // 60))

    def car_force_held(self, car_n, now):
        """
        Whether a charger component is force-holding car_n off at now (car_force_hold_until).
        """
        hold_until = self.car_force_hold_until.get(car_n)
        return hold_until is not None and hold_until > now

    def car_cancel_enabled(self):
        """Whether a car slot may be cancelled for an export: the switch is on and there are cars."""
        return bool(self.get_arg("car_charging_cancel_for_export", False)) and self.num_cars > 0

    def car_cancel_export_rate(self):
        """
        The car_charging_cancel_export_rate threshold in p/kWh, never below 0. At 0 any export rate may cancel a slot
        and the car's energy is bought back at the margin over peak; above 0 a slot is cancellable only when its export
        rate from now on reaches the threshold, and the car's energy is bought back at the dearest cancellable slot's
        import rate plus the margin, or the cheapest base import rate if higher, never below 0
        (car_cancel.build_car_cancel_table()).
        """
        try:
            threshold = float(self.get_arg("car_charging_cancel_export_rate", 0.0))
        except (TypeError, ValueError):
            threshold = 0.0
        return max(threshold, 0.0)

    def car_cancellable_cars(self):
        """
        The cars whose slots an export may cancel: every car, less any on a charger whose component has guest charging
        on (car_charging_guest), as a guest's car is not ours to plan. A Predbat-led car's charger follows its plan, a
        charger component holds an Octopus-led car off where it can (charger_control_can_force_hold()), and for any other
        charger the user's own automation on binary_sensor.predbat_car_charging_cancelled must.
        """
        if not self.car_cancel_enabled():
            return set()
        return set(range(self.num_cars)) - set(self.car_charging_guest)

    def car_cancel_slots(self, threshold=None):
        """
        The car slots an export may cancel this cycle, see car_cancel.cancellable_slots(). threshold is the export rate
        threshold to gate on, read from car_cancel_export_rate() when None; calculate_plan() reads it once and passes
        the same value to build_car_cancel_table().
        """
        if not self.car_cancel_enabled():
            return []
        held_until = {}
        for car_n, end in self.car_force_hold_until.items():
            minute = ceil((end - self.midnight_utc).total_seconds() / 60)
            if minute > self.minutes_now:
                held_until[car_n] = minute
        now_slots = self.car_charging_now_slots
        now_slot_counts = [len(now_slots[car_n]) if car_n < len(now_slots) else 0 for car_n in range(len(self.car_charging_slots))]
        # A car already at its limit would give nothing up, so cancelling its slot would cost nothing and any export
        # would do it: its slots keep the hard block. A hold under way on it still keeps the slots it covers.
        soc, limit = self.car_charging_soc, self.car_charging_limit
        cancellable_cars = {car_n for car_n in self.car_cancellable_cars() if not (car_n < len(soc) and car_n < len(limit) and soc[car_n] >= limit[car_n])}
        slots = cancellable_slots(self.car_charging_slots_model(), now_slot_counts, cancellable_cars, held_until, self.minutes_now)
        if threshold is None:
            threshold = self.car_cancel_export_rate()
        if threshold > 0:
            # Only slots whose export rate reaches the threshold somewhere from now on may be cancelled (an export over
            # any part cancels the whole slot). A slot under way is judged from now, as not every source trims its
            # start, and an event already over cannot pay for the rest. A forced one is held off already. Filtered
            # after the CAR_CANCEL_MAX_SLOTS cap, which can only matter with more than 64 cancellable slots
            rate_export = self.rate_export
            minutes_now = self.minutes_now
            slots = [slot for slot in slots if slot.forced or max((rate_export.get(minute, 0) for minute in range(max(slot.start, minutes_now), slot.end, PREDICT_STEP)), default=0) >= threshold]
        return slots

    def car_cancelled_for_export_windows(self, after_plan=True):
        """
        The (start, end) of each car's slots the plan as it stands cancels for an export, car_n -> list. Always
        derived fresh from export_window_best and export_limits_best; empty when the switch is off.

        With after_plan False - the publish at fetch, before this cycle's plan - the plan is last cycle's while the
        slots are rebuilt, so only a forced slot or one the last publish cancelled (car_cancelled_for_export) is
        kept: a dispatch Octopus has re-cut or extended under last cycle's export has not been judged yet. A slot
        under way whose start has only walked forward to now, as the car plan and Octopus both trim it, is the
        same slot.
        """
        slots = self.car_cancel_slots()
        if not slots:
            return {}
        mask = cancelled_mask(slots, self.export_window_best, self.export_limits_best)
        if not after_plan:
            for j, slot in enumerate(slots):
                if mask & (1 << j) and not slot.forced and not any(end == slot.end and (start == slot.start or start < slot.start <= self.minutes_now) for start, end in self.car_cancelled_for_export.get(slot.car_n, [])):
                    mask &= ~(1 << j)
        return cancelled_windows(slots, mask)

    def car_in_cancelled_slot(self, car_n, minute):
        """Whether minute falls inside one of car_n's slots the plan has cancelled for an export (car_cancelled_for_export)."""
        return any(start <= minute < end for start, end in self.car_cancelled_for_export.get(car_n, []))

    def dynamic_load_car_target(self, car_n, minute, now, record=True):
        """
        Whether car_n's slots should be cancelled at minute and now (both on the exact clock).

        - Detection not active for the car: never cancelled.
        - Outside any of the car's slots: the default - trusted, unless octopus_intelligent_trust_slots
          is Off for an Octopus car (see dynamic_load_car_trusted_by_default()).
        - Inside a slot, charging: trusted, straight away.
        - Inside a slot, not charging for the grace period (see dynamic_load_car_evidence()): cancelled.
        - Otherwise (still inside the grace period, or no evidence): unchanged, starting from the default.
        - A car a charger is force-holding off (car_force_held()), or inside one of its slots the plan cancelled for an
          export (car_in_cancelled_slot()), is left alone: it is not charging because it was told not to - by a
          charger component, or by the user's own automation on binary_sensor.predbat_car_charging_cancelled - so
          the check is paused and its grace clock cleared.

        With record True the "not charging since" clock is started and cleared; with record False
        (compare.py runs) it is only read.
        """
        active = self.dynamic_load_car_active(car_n)
        default_cancelled = active and not self.dynamic_load_car_trusted_by_default(car_n)
        cancelled = self.dynamic_load_car_cancelled.get(car_n, default_cancelled)
        if self.car_force_held(car_n, now) or self.car_in_cancelled_slot(car_n, minute):
            if record:
                self.dynamic_load_car_since.pop(car_n, None)
            return cancelled
        dispatch = self.dynamic_load_car_dispatch(car_n, minute) if active else None
        if dispatch is None:
            if record:
                self.dynamic_load_car_since.pop(car_n, None)
                self.dynamic_load_car_run.pop(car_n, None)
            return default_cancelled

        # An in-progress dispatch's start can be advanced to now each cycle, so keep the earliest start seen
        # for this dispatch - identified by its end, which does not move - for the start band
        dispatch_start, dispatch_end = dispatch
        run = self.dynamic_load_car_run.get(car_n)
        if run and run["end"] == dispatch_end:
            dispatch_start = min(dispatch_start, run["start"])
        if record:
            self.dynamic_load_car_run[car_n] = {"start": dispatch_start, "end": dispatch_end}

        not_charging, grace_minutes, timed_at, awaiting = self.dynamic_load_car_evidence(car_n, minute, now, dispatch_start, dispatch_end)
        if not_charging is False:
            if record:
                self.dynamic_load_car_since.pop(car_n, None)
                # The dispatch has started, so Octopus bills the whole of this half hour off-peak even if the car
                # finishes early in it (GH#5316) - keep the house's cheap rate to the end of it whatever follows.
                # The half hour is the one the evidence covers: the load test averages the PREDICT_STEP minutes
                # before minutes_now, so a cycle just past a boundary saw the previous one. A sensor reads now, but
                # can still show charging for a car that stopped just before the boundary, so it only confirms
                # from DYNAMIC_LOAD_CAR_CONFIRM_MINUTES into the half hour - the slot is trusted straight away
                # either way. The load test only needs load that is not low to trust the slot, which a cooker or
                # hot tub also gives; keeping the cheap rate needs load at the car's own charging rate.
                # A charge seen to start in this half hour is not one that stopped before it, so that confirms
                # in the first minutes too - otherwise a dispatch over by then could never confirm (GH#6354)
                # Only car load confirms (#6769): with car_charging_energy set, its own energy is all that is looked
                # at; without it, the house load less the loads the user has named as not a car (load_exclude_energy)
                if car_n in self.dynamic_load_car_sensors or self.dynamic_load_any_car_charging_now():
                    seen_minute = minute if minute % 30 >= DYNAMIC_LOAD_CAR_CONFIRM_MINUTES or self.dynamic_load_car_fresh_start(minute, dispatch_end) else None
                elif self.dynamic_load_car_confirm_charging():
                    seen_minute = self.minutes_now - 1
                else:
                    seen_minute = None
                if seen_minute is not None:
                    period_end = self.midnight_utc + timedelta(minutes=round_out_to_period(int(seen_minute), int(seen_minute) + 1)[1])
                    self.dynamic_load_car_confirmed[car_n] = max(self.dynamic_load_car_confirmed.get(car_n, period_end), period_end)
                    # Every confirmed half hour too, not only the latest: a dispatch too short to trust is only cheap
                    # in one (dispatch_too_short()), and must stay so once a later half hour is confirmed as well
                    periods = self.dynamic_load_car_confirmed_periods.setdefault(car_n, set())
                    periods.add(period_end)
                    oldest = self.midnight_utc - timedelta(days=2)
                    periods.difference_update([period for period in periods if period < oldest])
            return False
        if not_charging:
            since = self.dynamic_load_car_since.setdefault(car_n, timed_at) if record else self.dynamic_load_car_since.get(car_n)
            if since is not None and (timed_at - since).total_seconds() >= grace_minutes * 60:
                return True
        elif record and not awaiting:
            # No evidence: the car may have been charging through it, so a "not charging" reading after
            # it starts a fresh grace period rather than counting the unknown stretch towards the old one.
            # Not while only waiting for a cloud inverter's next reading: the stretch is the same reading as
            # the low one before it, and the next reading confirms or ends the grace period. A source that has
            # stopped reporting ("down") does restart it, so a long gap never counts towards the grace period
            self.dynamic_load_car_since.pop(car_n, None)
        return cancelled

    def dynamic_load_car_state(self):
        """
        The dispatch-check state worth keeping across a restart, in a form storage can hold, keyed by car:
        - confirmed: the end of the half hour the car was last seen charging in (dynamic_load_car_strip_from()),
          while that half hour is still to come;
        - run: the dispatch the car is in, with the earliest start seen for it - the start band is timed from it;
        - cancelled: the decision so far, which stands while there is no evidence either way;
        - periods: every half hour the car was confirmed charging in (dynamic_load_car_confirmed_periods), as a
          dispatch too short to trust stays cheap in one after it is over - today's cost is priced from them.

        All times are absolute, as minutes since midnight_utc mean something else after midnight. The "not
        charging since" clock is deliberately not kept: a restart is a stretch with no evidence, after which
        the running check starts the grace period afresh too (see dynamic_load_car_target()) - the car may
        have charged in it - and the clock changes with every flap of an unreliable sensor, which would
        rewrite the store every 15 seconds. Nor is when each car was seen to start charging
        (dynamic_load_car_charge_from): an idle reading from before a restart would let a sensor still showing
        a charge that ended before the boundary pass as a fresh start (GH#6354). The rest (which cars have a
        sensor, what has been warned about, this cycle's decision) is rebuilt every cycle.
        """
        now_minute = self.dynamic_load_car_minute(self.now_utc_real)
        confirmed_cars = {car_n: confirmed for car_n, confirmed in self.dynamic_load_car_confirmed.items() if self.dynamic_load_car_minutes_of(confirmed) > now_minute}
        period_cars = {car_n: periods for car_n, periods in self.dynamic_load_car_confirmed_periods.items() if periods}
        cars = {}
        for car_n in sorted(set(confirmed_cars) | set(self.dynamic_load_car_run) | set(period_cars)):
            confirmed = confirmed_cars.get(car_n)
            run = self.dynamic_load_car_run.get(car_n)
            cars[str(car_n)] = {
                "confirmed": confirmed.isoformat() if confirmed else None,
                "run": {key: (self.midnight_utc + timedelta(minutes=run[key])).isoformat() for key in ("start", "end")} if run else None,
                "cancelled": bool(self.dynamic_load_car_cancelled.get(car_n, False)),
                "periods": [period.isoformat() for period in sorted(period_cars.get(car_n, []))],
            }
        return cars

    def dynamic_load_car_minutes_of(self, when):
        """
        A time saved by the dispatch check as minutes since midnight_utc, the axis of dynamic_load_car_minute():
        the times are built from that axis, so it includes clock_skew and must be compared on it, not with
        now_utc_real.
        """
        return (when - self.midnight_utc).total_seconds() / 60

    def dynamic_load_car_save(self):
        """
        Save the dispatch-check state (see dynamic_load_car_state()) to storage when it has changed since
        the last save, so a restart part-way through a dispatch carries on from it. Called every cycle and
        from the 15 second poll, so it must cost nothing when nothing has changed - and an install with no
        Octopus Intelligent car has no state, so never writes.
        """
        state = self.dynamic_load_car_state()
        if state == self.dynamic_load_car_saved:
            return
        storage = self.components.get_component("storage") if self.components else None
        if not storage:
            return
        from ha import run_async

        # Recorded whether or not the write works: a store that is failing is not retried every 15 seconds
        self.dynamic_load_car_saved = state
        try:
            # Expiry is on the real clock, as storage.load() checks it (see save_plan()). It only tidies up:
            # dynamic_load_car_load() decides what is still current
            expiry = datetime.now(timezone.utc) + timedelta(days=2)
            if not run_async(storage.save("predbat", "dynamic_load_car", {"cars": state}, format="json", expiry=expiry)):
                self.log("Warn: Octopus Intelligent: failed to save the car dispatch state")
        except Exception as e:
            self.log("Warn: Octopus Intelligent: failed to save the car dispatch state: {}".format(e))

    def dynamic_load_car_load(self):
        """
        Restore the dispatch-check state saved by dynamic_load_car_save(), at start up.

        Only what is still current is taken: a confirmed half hour that has not ended yet, and the run and
        decision of a dispatch that has not ended yet. Anything older belongs to a dispatch the car has since
        left, where the running check would have dropped it too. The confirmed half hours of the last two days
        are taken whole, as the running check keeps them that long.
        """
        storage = self.components.get_component("storage") if self.components else None
        if not storage or self.midnight_utc is None:
            return
        from ha import run_async

        try:
            data = run_async(storage.load("predbat", "dynamic_load_car"))
        except Exception as e:
            self.log("Warn: Octopus Intelligent: failed to load the car dispatch state: {}".format(e))
            return
        cars = data.get("cars") if isinstance(data, dict) else None
        if not isinstance(cars, dict):
            return

        now_minute = self.dynamic_load_car_minute(self.now_utc_real)
        restored = []
        for key, car in cars.items():
            try:
                car_n = int(key)
                confirmed = datetime.fromisoformat(car["confirmed"]) if car.get("confirmed") else None
                run = {name: self.dynamic_load_car_minutes_of(datetime.fromisoformat(car["run"][name])) for name in ("start", "end")} if car.get("run") else None
                confirmed_current = confirmed is not None and self.dynamic_load_car_minutes_of(confirmed) > now_minute
                run_current = run is not None and run["end"] > now_minute
                oldest = self.midnight_utc - timedelta(days=2)
                periods = {period for period in (datetime.fromisoformat(value) for value in car.get("periods") or []) if period >= oldest}
            except (ValueError, TypeError, KeyError, AttributeError):
                continue
            if periods:
                self.dynamic_load_car_confirmed_periods.setdefault(car_n, set()).update(periods)
            if confirmed_current:
                self.dynamic_load_car_confirmed[car_n] = confirmed
            if run_current:
                # Whole minutes stay ints, as the slots they are compared with are
                self.dynamic_load_car_run[car_n] = {name: int(value) if value == int(value) else value for name, value in run.items()}
                self.dynamic_load_car_cancelled[car_n] = bool(car.get("cancelled", False))
                if self.dynamic_load_car_cancelled[car_n]:
                    # The restored cancellation is no transition, so dynamic_load_car_check() will not arm the forced
                    # replan, and the restored plan may predate it - made at the withdrawn rate (#6361). Re-arm it: if the
                    # plan was already remade after the cancellation, this only costs one replan on the same rates
                    self.plan_replace_forced = True
            if confirmed_current or run_current or periods:
                restored.append(car_n)
        if restored:
            self.log("Octopus Intelligent: restored the dispatch state of car(s) {} from storage{}".format(restored, ", the next plan replaces the saved one as a dispatch is cancelled" if self.plan_replace_forced else ""))

    def dynamic_load_car_refresh_sensors(self):
        """
        Work out, once per cycle, which cars have car_charging_now set to a real entity, keeping the
        entity id for dynamic_load_car_evidence(). A static literal in apps.yaml can never report the car
        stopping, so it does not count.
        """
        self.dynamic_load_car_sensors = {}
        for car_n in range(self.num_cars):
            entity_id = self.get_arg("car_charging_now", None, indirect=False, index=car_n)
            if is_entity_id(entity_id):
                self.dynamic_load_car_sensors[car_n] = entity_id

    def dynamic_load_car_check_config(self):
        """
        Refresh which cars have a car_charging_now entity, and warn about settings that leave
        octopus_intelligent_trust_slots Off without effect, or unable to confirm a slot - each logged only when it changes:
        - octopus_intelligent_dynamic Off too: nothing confirms a slot, so Off has no effect;
        - octopus_intelligent_charging Off: the dispatch rates are used as before;
        - cars with no car_charging_now entity and not inside the CT clamp, whose slots can never be trusted.

        Returns that list of cars.
        """
        self.dynamic_load_car_refresh_sensors()
        dynamic_off = (not self.octopus_intelligent_trust_slots) and (not self.octopus_intelligent_dynamic)
        if dynamic_off != self.dynamic_load_car_warned_dynamic_off:
            if dynamic_off:
                # Off needs the confirmation that trusts a slot again, which octopus_intelligent_dynamic turns off
                self.log("Warn: octopus_intelligent_trust_slots is Off but octopus_intelligent_dynamic is Off too, so it has no effect - slots are trusted as normal")
            self.dynamic_load_car_warned_dynamic_off = dynamic_off
        iog_off = (not self.octopus_intelligent_trust_slots) and (not self.octopus_intelligent_charging) and ("octopus_intelligent_slot" in self.args)
        if iog_off != self.dynamic_load_car_warned_iog_off:
            if iog_off:
                # Off only governs the slots Octopus Intelligent charging turns into the car plan; with that
                # off the dispatches still feed the rate overlay, which this switch does not touch
                self.log("Warn: octopus_intelligent_trust_slots is Off but octopus_intelligent_charging is Off too, so it has no effect - the Intelligent dispatch rates are still used")
            self.dynamic_load_car_warned_iog_off = iog_off

        cars = []
        if not self.octopus_intelligent_trust_slots and self.octopus_intelligent_dynamic and self.octopus_intelligent_charging and not self.car_energy_reported_load:
            # Only cars on Octopus Intelligent (with a slot sensor of their own, as fetch_sensor_data_cars()
            # reads them) have Intelligent slots to distrust
            cars = [car_n for car_n in range(self.num_cars) if self.car_on_octopus_intelligent(car_n) and car_n not in self.dynamic_load_car_sensors]
        if cars != self.dynamic_load_car_warned:
            if cars:
                self.log("Warn: octopus_intelligent_trust_slots is Off but car(s) {} have no car_charging_now sensor and are outside the CT clamp, so their Intelligent slots will never be trusted".format(cars))
            self.dynamic_load_car_warned = cars
        return cars

    def dynamic_load_car_check(self, save=True, read_at=None):
        """
        Cancel the slots of an Octopus Intelligent car that is inside one of its charging slots but not
        charging - or, with octopus_intelligent_trust_slots Off, until it is seen charging in one. Slots
        Predbat plans itself are never cancelled (see dynamic_load_car_is_octopus()).

        Runs in fetch_sensor_data() after the Octopus slots are built and before the rates, so that a
        cancelled dispatch never gets its cheap rate (rate_add_io_slots() and
        dynamic_load_car_strip_feed_rates() consult dynamic_load_car_cancelled). Every car is decided,
        including one whose slots have gone, so a stale cancellation cannot outlive them.

        A cancelled car has every slot ending after now set to 0 kWh, which releases "Hold for car" and the
        predicted car load; the kWh it had is kept in the slot's kwh_cancelled so the plan can still show
        it. See dynamic_load_car_target() for the decision. It is re-derived every cycle from freshly
        built slots, so nothing needs clearing when a cancellation ends.

        With save False (compare.py re-running the fetch for another tariff) the decision is re-derived
        for the current slot and reading, but the saved state is not advanced.

        read_at is when the car_charging_now readings are taken, the wall clock by default.

        Returns True when a car's cancellation changed, so the plan is recomputed.
        """
        changed = False
        # This run's decision, which the rates read - in a compare.py run (save False) it can differ from
        # the saved state, and the rates must follow the same decision as the slots
        self.dynamic_load_car_effective = {}
        minute = self.dynamic_load_car_minute(self.now_utc_real)
        if save and not self.octopus_intelligent_dynamic:
            # The poll stops reading too, so readings from before dynamic load was switched off must not count once it is on
            self.dynamic_load_car_charge_from = {}
        elif save:
            # The readings are dated when they are taken, not by this cycle's clock, which was read before the fetch:
            # the poll waits while the cycle on the boundary plans, so a start only the cycle sees must count (GH#6354)
            if read_at is None:
                read_at = datetime.now(self.local_tz)
            if self.now_utc_real <= read_at < self.now_utc_real + timedelta(minutes=PREDICT_STEP):
                self.dynamic_load_car_note_readings(read_at)
            else:
                # A clock of the caller's choosing (plan_once, a replay) cannot date them: only an idle reading is
                # kept, dated by the earlier clock, which can only make a later start look less fresh
                self.dynamic_load_car_note_readings(min(self.now_utc_real, read_at), idle_only=True)
        for car_n in range(self.num_cars):
            cancelled = self.dynamic_load_car_target(car_n, minute, self.now_utc_real, record=save)
            self.dynamic_load_car_effective[car_n] = cancelled
            if save:
                was_cancelled = self.dynamic_load_car_cancelled.get(car_n, False)
                if cancelled != was_cancelled:
                    changed = True
                    if cancelled and self.dynamic_load_car_dispatch(car_n, minute) is not None:
                        reason = "is in a dispatch but not charging, cancelling its slots"
                        # The incumbent plan was optimised while this dispatch's cheap rate applied (#6361)
                        self.plan_replace_forced = True
                    elif cancelled:
                        reason = "has not been seen charging in its dispatches yet, not trusting them"
                    else:
                        reason = "slots resumed"
                    strip_from = self.dynamic_load_car_strip_from(car_n)
                    if strip_from is not None and strip_from > self.minutes_now:
                        reason += " - keeping the dispatch rate until {} as it charged in this half hour".format(self.time_abs_str(strip_from))
                    self.log("Octopus Intelligent: car {} {}".format(car_n, reason))
                self.dynamic_load_car_cancelled[car_n] = cancelled

            if cancelled and car_n < len(self.car_charging_slots):
                for slot in self.car_charging_slots[car_n]:
                    if slot["end"] > self.minutes_now:
                        if slot.get("kwh", 0) > 0:
                            slot["kwh_cancelled"] = slot["kwh"]
                        slot["kwh"] = 0
                        # No cost for energy the plan no longer counts, so the published car plan stays
                        # self-consistent
                        if "cost" in slot:
                            slot["cost"] = 0
        if save:
            self.dynamic_load_car_save()
        return changed

    def dynamic_load_car_poll(self, now=None):
        """
        Called from the 15 second loop between plan cycles: ask for a replan as soon as a car's
        cancellation is due to change, rather than waiting up to 5 minutes for the next cycle.

        Only cars with a car_charging_now sensor are polled - the load test needs the fetch. The clock is
        started here too, so a slot that begins between cycles is timed from when the car was first seen
        idle in it. The decision is dynamic_load_car_target(), the same one the replan will make.

        Returns True when it set update_pending.
        """
        if not self.num_cars or self.midnight_utc is None or not self.octopus_intelligent_dynamic:
            return False
        if now is None:
            now = datetime.now(self.local_tz)
        # The exact clock, as dynamic_load_car_check() judges it, so the two agree on when a dispatch ends
        minute = self.dynamic_load_car_minute(now)

        # Every car's reading first, so a car judged on another car's sensor sees this tick's start
        self.dynamic_load_car_note_readings(now)
        if self.octopus_slots_planned is None:
            # The plan failed after advancing the clock but before refreshing the slots.
            return False
        due = False
        for car_n in range(self.num_cars):
            if car_n not in self.dynamic_load_car_sensors:
                continue
            # A poll can cross the half hour before the fetch that sees a withdrawal (#6876).
            # Keep the sensor edge above, but wait for this half hour's plan before confirming it.
            if minute // 30 > self.minutes_now // 30 and self.octopus_slots_planned.get(car_n):
                continue
            if self.dynamic_load_car_target(car_n, minute, now) != self.dynamic_load_car_cancelled.get(car_n, False):
                due = True
        # The poll starts the grace clock and confirms half hours too
        self.dynamic_load_car_save()
        # ...and holds the half hour a dispatch is running in: one too short for any 5 minute cycle to see
        # running, once confirmed, is otherwise at the day rate until Octopus lists it as completed (#5520)
        if self.octopus_held_update(now):
            # A half hour let go for a withdrawn dispatch is at the day rate from now, so the plan must not wait
            # for the next cycle to stop charging in it
            due = True

        if due:
            self.log("Octopus Intelligent: car charging state changed, will re-plan")
            self.update_pending = True
        return due

    def car_charging_now_poll(self):
        """
        Called from the 15 second loop between plan cycles: ask for a replan as soon as a car_charging_now
        entity flips, so "Hold for car" starts and stops with the charge rather than up to 5 minutes later.

        A flip always changes the plan, which models a car charging now outside its plan, as well as the hold.
        A static literal in apps.yaml is never polled and "unknown"/"unavailable" is no evidence (see
        car_charging_now_reading()).

        Returns True when it set update_pending.
        """
        if not self.num_cars:
            return False

        due = False
        for car_n in self.dynamic_load_car_sensors:
            if car_n >= len(self.car_charging_now):
                continue
            charging = self.car_charging_now_reading(car_n)
            if charging is not None and charging != self.car_charging_now[car_n]:
                due = True

        if due:
            self.log("Car charging now changed, will re-plan")
            self.update_pending = True
        return due

    def find_price_levels(
        self,
        price_set,
        price_links,
        window_index,
        charge_limit,
        charge_window,
        export_window,
        export_limits,
    ):
        """
        Find the highest and lowest price levels for charge and export windows
        """
        highest_price_charge = None
        lowest_price_export = None
        highest_price_charge_level = None
        lowest_price_export_level = None
        real_highest_price_charge = None
        real_lowest_price_export = None

        for price in price_set:
            links = price_links[price]
            for key in links:
                window_n = window_index[key]["id"]
                typ = window_index[key]["type"]
                if typ == "c":
                    if (highest_price_charge_level is None) or (price < highest_price_charge_level):
                        highest_price_charge_level = price
                    if real_highest_price_charge is None or price > real_highest_price_charge:
                        real_highest_price_charge = price
                elif typ == "d":
                    if (lowest_price_export_level is None) or (price > lowest_price_export_level):
                        lowest_price_export_level = price
                    if real_lowest_price_export is None or price < real_lowest_price_export:
                        real_lowest_price_export = price

        for price in price_set:
            links = price_links[price]
            for key in links:
                window_n = window_index[key]["id"]
                typ = window_index[key]["type"]
                if typ == "c":
                    if price == real_highest_price_charge:
                        continue
                    if charge_limit[window_n] > self.reserve:
                        if highest_price_charge is None:
                            highest_price_charge = charge_window[window_n]["average"]
                        else:
                            highest_price_charge = max(highest_price_charge, charge_window[window_n]["average"])
                        if highest_price_charge_level is None:
                            highest_price_charge_level = price
                        else:
                            highest_price_charge_level = max(highest_price_charge_level, price)
                elif typ == "d":
                    if price == real_lowest_price_export:
                        continue
                    if export_mode_of(export_limits[window_n]) == EXPORT_MODE_TARGET:
                        if lowest_price_export is None:
                            lowest_price_export = export_window[window_n]["average"]
                        else:
                            lowest_price_export = min(lowest_price_export, export_window[window_n]["average"])
                        if lowest_price_export_level is None:
                            lowest_price_export_level = price
                        else:
                            lowest_price_export_level = min(lowest_price_export_level, price)

        if highest_price_charge is None:
            highest_price_charge = self.rate_min
        if lowest_price_export is None:
            lowest_price_export = self.rate_export_max
        if highest_price_charge_level is None:
            highest_price_charge_level = self.rate_min
        if lowest_price_export_level is None:
            lowest_price_export_level = self.rate_export_max

        return highest_price_charge, lowest_price_export, highest_price_charge_level, lowest_price_export_level

    def optimise_charge_limit_price_threads(
        self,
        price_set,
        price_links,
        window_index,
        record_charge_windows,
        record_export_windows,
        try_charge_limit,
        charge_window,
        export_window,
        export_limits,
        end_record=None,
        region_start=None,
        region_end=None,
        fast=False,
        quiet=False,
        best_metric=9999999,
        best_cost=0,
        best_keep=0,
        best_soc_min=None,
        best_cycle=0,
        best_carbon=0,
        best_import=0,
        best_battery_value=0,
        tried_list=None,
        test_mode=False,
        levels_score=None,
        enable_coarse_fine=True,
        best_max_charge_slots=1,
        best_max_export_slots=1,
        block_replay=True,
        replay_stats=None,
        dedupe_entries=True,
    ):
        """
        Pick an import price threshold which gives the best results

        block_replay=False rebuilds every threshold block instead of replaying a repeated one from
        tried_list - the result is the same, it only exists so tests can compare the two. When
        replay_stats is a dict, its 'replayed_blocks' is set to how many blocks this call replayed
        and its 'deduped_entries' to how many repeated charge or export selections it skipped.

        dedupe_entries=False keeps every charge and export selection of a block even when it selects
        the same windows as an earlier one, again only so tests can compare the two (see below).
        """
        loop_price = price_set[-1]
        best_price = loop_price
        try_export = export_limits.copy()
        best_limits = try_charge_limit.copy()
        best_export_limits = try_export.copy()
        best_all_n = []
        if best_soc_min is None:
            best_soc_min = self.reserve
        step = PREDICT_STEP
        if fast:
            step = self.plan_interval_minutes
        if tried_list is None:
            tried_list = {}

        best_level_score = None
        worst_level_score = None
        level_score_range = None
        if levels_score is None:
            levels_score = {}
        else:
            best_level_score = 9999999
            worst_level_score = -9999999
            # Work out the best levels score so far
            for price in price_set:
                best_level_score = min(best_level_score, levels_score[price])
                worst_level_score = max(worst_level_score, levels_score[price])
            level_score_range = abs(worst_level_score - best_level_score)

        best_metric, best_battery_value, best_cost, best_keep, best_cycle, best_carbon, best_import, best_export = self.run_prediction_metric(best_limits, charge_window, export_window, export_limits, end_record=end_record)

        if region_start:
            region_txt = "Region {} - {}".format(self.time_abs_str(region_start), self.time_abs_str(region_end))
        else:
            region_txt = "All regions"

        # Do we loop on export?
        if self.calculate_best_export and self.calculate_export_first:
            export_enable = True
        else:
            export_enable = False

        # Most expensive first
        all_prices = price_set[::] + [dp1(price_set[-1] - 1)]
        if not quiet:
            self.log("All prices {}".format(all_prices))
            if region_start:
                self.log("Region {} - {}".format(self.time_abs_str(region_start), self.time_abs_str(region_end)))

        price_set_charge = []
        valid_charge_windows = {}
        best_limits_reset = best_limits.copy()
        for price in price_set[::-1]:
            links = price_links[price]
            for key in links:
                window_n = window_index[key]["id"]
                typ = window_index[key]["type"]
                if typ in ["c", "cf"]:
                    if self.set_charge_freeze_only and typ != "cf":
                        # Grid charging is forbidden, so a window's plain charge entry is not a
                        # candidate - only its freeze entry is. Dropping it here rather than letting
                        # the sweep below simulate it and the levelling pass flatten it back to a
                        # freeze keeps the search from spending simulations on, and picking its price
                        # level from, plans that can never run. With set_charge_freeze off there are
                        # no "cf" entries either, so no charge window is selected at all - correct,
                        # as neither charge mode is usable then.
                        pass
                    elif region_start and (charge_window[window_n]["start"] >= region_end or charge_window[window_n]["end"] < region_start):
                        pass
                    elif charge_window[window_n]["start"] in self.manual_all_times:
                        pass
                    else:
                        price_set_charge.append([price, window_n, typ == "cf"])
                        valid_charge_windows[window_n] = True
                        best_limits_reset[window_n] = 0

        price_set_export = []
        valid_export_windows = {}
        best_export_limits_reset = export_limits.copy()
        if export_enable:
            for price in price_set:
                links = price_links[price]
                # For prices above threshold try export
                for key in links:
                    typ = window_index[key]["type"]
                    window_n = window_index[key]["id"]
                    if typ in ["d", "df"]:
                        if region_start and (export_window[window_n]["start"] >= region_end or export_window[window_n]["end"] < region_start):
                            pass
                        elif export_window[window_n]["start"] in self.manual_all_times:
                            pass
                        else:
                            price_set_export.append([price, window_n, typ == "df"])
                            valid_export_windows[window_n] = True
                            best_export_limits_reset[window_n] = pack_export_limit(EXPORT_MODE_IDLE)

        FINE_SLOT_LENGTHS = [48, 32, 24, 16, 14, 12, 10, 8, 6, 5, 4, 3, 2, 1, 0]
        COARSE_SLOT_LENGTHS = [32, 16, 8, 4, 2, 1, 0]
        # The alternative to a freeze is a real export down to the SoC floor - a target instruction,
        # not the bare percentage it used to be expressed as
        min_freeze_limit = pack_export_limit(EXPORT_MODE_TARGET, calc_percent_limit(self.best_soc_min, self.soc_max))

        # Scenario deduplication uses an incremental hash of the absolute limit configuration: one
        # hash contribution per (window, value) pair, summed. A candidate scenario's hash is then the
        # reset hash plus a small delta per modified window. Unmodified windows contribute their
        # baseline values, so the key is a pure function of the absolute configuration - equivalent to
        # hashing the full limit lists (including across calls sharing tried_list, where the baseline
        # changes over time) but without copying and hashing the full lists for every candidate.
        reset_sum = 0
        for window_n, value in enumerate(best_limits_reset):
            reset_sum += scenario_hash_entry(0, window_n, value)
        for window_n, value in enumerate(best_export_limits_reset):
            reset_sum += scenario_hash_entry(1, window_n, value)
        charge_hash_delta = {}
        for window_n in valid_charge_windows:
            reset_contribution = scenario_hash_entry(0, window_n, best_limits_reset[window_n])
            charge_hash_delta[window_n] = {True: scenario_hash_entry(0, window_n, self.reserve) - reset_contribution, False: scenario_hash_entry(0, window_n, self.soc_max) - reset_contribution}
        export_hash_delta = {}
        for window_n in valid_export_windows:
            reset_contribution = scenario_hash_entry(1, window_n, best_export_limits_reset[window_n])
            export_hash_delta[window_n] = {True: scenario_hash_entry(1, window_n, pack_export_limit(EXPORT_MODE_FREEZE)) - reset_contribution, False: scenario_hash_entry(1, window_n, min_freeze_limit) - reset_contribution}

        # Which charge window an export window collides with is a purely geometric question, and this
        # function only ever turns windows on and off - it never moves a window's start or end. So the
        # answer is fixed for the life of the call and is memoised here, keyed by export window. Without
        # it the trial loop below re-scans the whole charge window list for every export window of every
        # candidate: on a benchmark scenario that was 1.74 million linear scans of a ~200 entry list,
        # for 221 distinct answers. Only the collision itself is cached - the limit that follows from it
        # depends on charge_mods/best_limits_reset and changes from trial to trial.
        hit_charge_cache = {}
        block_cache = {}  # trial block signature -> hashes of the trials it built
        replayed_blocks = 0
        deduped_entries = 0
        slot_trials_cache = {}  # (slot ladder, candidate counts) -> distinct_slot_trials result
        # One canonical selection object per distinct selection (the windows taken, in order, with their
        # freeze flags) for the whole call. A selection's windows, limits and hash depend on nothing else,
        # so equal selections from different thresholds, slot counts or freeze options are the same
        # object: a repeat inside a block is then an identity check, and the export-on-charge pruning
        # below - a pure function of the two selections and of state fixed for the call - is memoised
        # across thresholds. Both content caches pin their selections, so no id() is reused mid-call.
        charge_content_cache = {}
        export_content_cache = {}
        prune_cache = {}
        prunable_hit_cache = {}  # window_n -> charge window it may be pruned against, or -1
        hit_car_cache = {}  # (start, end) -> does this window hit a car charging slot
        export_allowed_cache = {}  # window_n -> is this export window usable at all

        def export_window_allowed(window_n):
            """Whether an export window may be exported at all, ignoring charge window collisions.

            Car charging and iboost collisions depend only on the window's own fixed geometry, so
            like hit_charge_cache above the answer holds for the life of the call. The charge window
            collision is deliberately not folded in here - that one depends on charge_mods and so
            changes from trial to trial.
            """
            allowed = export_allowed_cache.get(window_n)
            if allowed is None:
                window = export_window[window_n]
                if not self.car_charging_from_battery and self.hit_car_window(window["start"], window["end"], cache=hit_car_cache):
                    allowed = False
                elif not self.iboost_on_export and self.iboost_enable and self.iboost_plan and (self.hit_charge_window(self.iboost_plan, window["start"], window["end"]) >= 0):
                    allowed = False
                else:
                    allowed = True
                export_allowed_cache[window_n] = allowed
            return allowed

        # Start loop of trials
        for loop_price in all_prices:
            if best_level_score is not None:
                this_level_score = levels_score.get(loop_price, 9999999)
                if abs(this_level_score - best_level_score) > (0.2 * level_score_range):
                    if self.debug_enable:
                        self.log("Skipping price {} as level score {} is not within 20% of best {}".format(loop_price, this_level_score, best_level_score))
                    continue

            # Which windows a price threshold makes available depends only on the threshold and the
            # freeze flag - not on the slot counts swept below, and not on coarse vs fine. So each
            # side is scanned once per (threshold, freeze) here and every slot count is served by
            # slicing that one list, rather than rescanning price_set_* inside the four nested slot
            # loops. That scan was the hottest loop left in planning: ~900 rescans of a few hundred
            # entries per threshold, for at most a couple of dozen distinct answers.
            #
            # Slicing is exactly what capping did - see select_window_candidates - and slot counts at
            # or above the candidate count all select the same windows, so they collapse onto one
            # cache entry rather than one per entry in the slot length list.
            charge_candidates = {}
            export_candidates = {}
            charge_selection_cache = {}
            export_selection_cache = {}

            def charge_candidates_for(allow_freeze, loop_price=loop_price):
                """Every charge window this price threshold makes available, uncapped"""
                candidates = charge_candidates.get(allow_freeze)
                if candidates is None:
                    candidates = select_window_candidates(price_set_charge, loop_price, True, allow_freeze)
                    charge_candidates[allow_freeze] = candidates
                return candidates

            def export_candidates_for(allow_freeze, loop_price=loop_price):
                """Every export window this price threshold makes available, uncapped"""
                candidates = export_candidates.get(allow_freeze)
                if candidates is None:
                    candidates = select_window_candidates(price_set_export, loop_price, False, allow_freeze, accept=export_window_allowed)
                    export_candidates[allow_freeze] = candidates
                return candidates

            def charge_selection_for(max_slots, allow_freeze):
                """Charge windows this price threshold selects, capped at max_slots"""
                candidates = charge_candidates_for(allow_freeze)
                count = min(max_slots, len(candidates))
                entry = charge_selection_cache.get((count, allow_freeze))
                if entry is None:
                    taken = tuple(candidates[:count])
                    entry = charge_content_cache.get(taken)
                    if entry is None:
                        # The third element is this selection's summed hash delta: the scenario hash is a sum
                        # of integers, so it can be accumulated per side once rather than per trial
                        entry = ([window_n for window_n, _ in taken], dict(taken), sum(charge_hash_delta[window_n][freeze] for window_n, freeze in taken))
                        charge_content_cache[taken] = entry
                    charge_selection_cache[(count, allow_freeze)] = entry
                return entry

            def export_selection_for(max_slots, allow_freeze):
                """Export windows this price threshold selects, capped at max_slots"""
                candidates = export_candidates_for(allow_freeze)
                count = min(max_slots, len(candidates))
                entry = export_selection_cache.get((count, allow_freeze))
                if entry is None:
                    taken = tuple(candidates[:count])
                    entry = export_content_cache.get(taken)
                    if entry is None:
                        entry = ([window_n for window_n, _ in taken], dict(taken), sum(export_hash_delta[window_n][freeze] for window_n, freeze in taken))
                        export_content_cache[taken] = entry
                    export_selection_cache[(count, allow_freeze)] = entry
                return entry

            for coarse in [True, False] if enable_coarse_fine else [False]:
                if not enable_coarse_fine:
                    charge_slot_choices = FINE_SLOT_LENGTHS
                    export_slot_choices = FINE_SLOT_LENGTHS
                elif coarse:
                    charge_slot_choices = COARSE_SLOT_LENGTHS
                    export_slot_choices = COARSE_SLOT_LENGTHS
                else:
                    charge_slot_choices = slots_around(best_max_charge_slots, FINE_SLOT_LENGTHS)
                    export_slot_choices = slots_around(best_max_export_slots, FINE_SLOT_LENGTHS)

                pred_table = []
                if self.set_charge_freeze_only:
                    # Only freeze entries survive the price_set_charge filter above, and allow_freeze
                    # False would discard every one of them - so freeze is the option in each pass,
                    # coarse included. "No charge windows" is still covered by charge_slot_choices,
                    # which includes 0.
                    charge_freeze_options = [True]
                else:
                    charge_freeze_options = [True, False] if (self.set_charge_freeze and not coarse) else [False]
                export_freeze_options = [True, False] if (self.set_export_freeze and not coarse) else [False]

                # Sweep only the slot counts that select a set of windows not already selected by an
                # earlier one. The rest would rebuild the same scenario and be turned away by tried_list
                # below, having already paid for the selection, the export-on-charge pruning and the
                # hash: on a typical dump that was several hundred thousand trials for a few hundred
                # distinct plans. Each side is filtered on its own because the sweep is their product.
                # distinct_slot_trials is a pure function of the ladder and the candidate counts, which repeat
                # across thresholds and blocks, so its answer is memoised for the call
                charge_trials_key = (tuple(charge_slot_choices), tuple((freeze, len(charge_candidates_for(freeze))) for freeze in charge_freeze_options))
                charge_trials = slot_trials_cache.get(charge_trials_key)
                if charge_trials is None:
                    charge_trials = distinct_slot_trials(charge_slot_choices, dict(charge_trials_key[1]))
                    slot_trials_cache[charge_trials_key] = charge_trials
                export_trials_key = (tuple(export_slot_choices), tuple((freeze, len(export_candidates_for(freeze))) for freeze in export_freeze_options))
                export_trials = slot_trials_cache.get(export_trials_key)
                if export_trials is None:
                    export_trials = distinct_slot_trials(export_slot_choices, dict(export_trials_key[1]))
                    slot_trials_cache[export_trials_key] = export_trials

                # A threshold whose candidate windows (and slot ladders) match an earlier threshold's in this
                # call builds exactly the same trials, every one of them already in tried_list. All the sweep
                # would do for it is fold those trials' metrics into levels_score for this threshold, so do
                # just that from the hashes recorded for the first occurrence. This is common in the region
                # passes, where windows outside the region still contribute thresholds but no candidates.
                block_hashes = []
                if block_replay:
                    block_key = (
                        coarse,
                        tuple(charge_slot_choices),
                        tuple(export_slot_choices),
                        tuple(tuple(charge_candidates_for(freeze)) for freeze in charge_freeze_options),
                        tuple(tuple(export_candidates_for(freeze)) for freeze in export_freeze_options),
                    )
                    replay_hashes = block_cache.get(block_key)
                    if replay_hashes is not None:
                        replayed_blocks += 1
                        # Every hash was resolved when its block's pred_table was drained, so none should
                        # still be a pending True; skip one anyway, as the rebuild path does
                        replay_metrics = [tried_list[block_hash] for block_hash in replay_hashes if tried_list[block_hash] is not True]
                        if replay_metrics:
                            levels_score[loop_price] = min(levels_score.get(loop_price, 9999999), min(replay_metrics))
                        continue
                    block_cache[block_key] = block_hashes

                # Every selection is looked up once per side up front instead of once per trial, and the
                # export-on-charge pruning, which depends only on the pair of selections, is memoised per pair
                charge_entries = [(max_charge_slots, [(try_charge_freeze, charge_selection_for(max_charge_slots, try_charge_freeze)) for try_charge_freeze in charge_freeze_trials]) for max_charge_slots, charge_freeze_trials in charge_trials]
                export_entries = [(max_export_slots, [export_selection_for(max_export_slots, try_export_freeze) for try_export_freeze in export_freeze_trials]) for max_export_slots, export_freeze_trials in export_trials]
                if dedupe_entries:
                    # A selection equal to an earlier one in this block - typically the freeze and non-freeze
                    # options when no freeze entry is taken first - is the same canonical object, and pairs
                    # with every other side into trials the block has already built earlier in its loop
                    # order. Such a repeat is a tried_list hit that adds nothing: its hash is already in
                    # block_hashes (whose replay only takes a min) and its metric is either pending or
                    # already folded into levels_score[loop_price]. So it is skipped, and the trials that
                    # run, their order and every tie-break are unchanged.
                    seen_charge = set()
                    kept_charge_entries = []
                    for max_charge_slots, charge_side in charge_entries:
                        kept_side = []
                        for item in charge_side:
                            if id(item[1]) in seen_charge:
                                deduped_entries += 1
                                continue
                            seen_charge.add(id(item[1]))
                            kept_side.append(item)
                        kept_charge_entries.append((max_charge_slots, kept_side))
                    charge_entries = kept_charge_entries
                    seen_export = set()
                    kept_export_entries = []
                    for max_export_slots, export_side in export_entries:
                        kept_side = []
                        for entry in export_side:
                            if id(entry) in seen_export:
                                deduped_entries += 1
                                continue
                            seen_export.add(id(entry))
                            kept_side.append(entry)
                        kept_export_entries.append((max_export_slots, kept_side))
                    export_entries = kept_export_entries
                prune_export = not self.calculate_export_oncharge
                for max_charge_slots, charge_side in charge_entries:
                    for max_export_slots, export_side in export_entries:
                        for try_charge_freeze, charge_entry in charge_side:
                            all_n, charge_mods, charge_hash = charge_entry
                            for export_entry in export_side:
                                all_d, export_mods, export_hash = export_entry

                                # Remove export hitting charge windows if this is disabled
                                if prune_export:
                                    # Both entries are canonical selections pinned by the call's content caches, which
                                    # live as long as prune_cache does, so their ids identify the pair for the whole call
                                    pair_key = (id(charge_entry), id(export_entry))
                                    pruned = prune_cache.get(pair_key)
                                    if pruned is None:
                                        pruned_export_mods = None
                                        pruned_hash = export_hash
                                        # Which export windows can be pruned at all, and against which charge window, is
                                        # geometric and so fixed per window; only the hit charge window's limit varies per pair
                                        for window_n in all_d:
                                            hit_charge = prunable_hit_cache.get(window_n)
                                            if hit_charge is None:
                                                hit_charge = hit_charge_cache.get(window_n)
                                                if hit_charge is None:
                                                    hit_charge = self.hit_charge_window(self.charge_window_best, export_window[window_n]["start"], export_window[window_n]["end"])
                                                    hit_charge_cache[window_n] = hit_charge
                                                # Only remove if it doesn't remove the charge window entirely
                                                if hit_charge >= 0 and export_window[window_n]["start"] <= self.charge_window_best[hit_charge]["start"] and export_window[window_n]["end"] >= self.charge_window_best[hit_charge]["end"]:
                                                    hit_charge = -1
                                                prunable_hit_cache[window_n] = hit_charge
                                            if hit_charge >= 0:
                                                if hit_charge in charge_mods:
                                                    hit_charge_limit = self.reserve if charge_mods[hit_charge] else self.soc_max
                                                else:
                                                    hit_charge_limit = best_limits_reset[hit_charge]
                                                if hit_charge_limit > 0.0:
                                                    # Dropping the modification restores the reset value (100.0) for this window
                                                    if pruned_export_mods is None:
                                                        pruned_export_mods = dict(export_mods)
                                                    if window_n in pruned_export_mods:
                                                        pruned_hash -= export_hash_delta[window_n][pruned_export_mods.pop(window_n)]
                                        if pruned_export_mods is None:
                                            pruned = (export_mods, export_hash)
                                        else:
                                            pruned = (pruned_export_mods, pruned_hash)
                                        prune_cache[pair_key] = pruned
                                    export_mods, export_hash = pruned

                                # Skip this one as it's the same as selected already
                                try_hash = reset_sum + charge_hash + export_hash
                                block_hashes.append(try_hash)
                                if try_hash in tried_list:
                                    try_value = tried_list[try_hash]
                                    if try_value is not True:
                                        if loop_price not in levels_score:
                                            levels_score[loop_price] = 9999999
                                        levels_score[loop_price] = min(levels_score[loop_price], tried_list[try_hash])
                                    continue

                                tried_list[try_hash] = True

                                # Materialise the full limit lists only for scenarios that will run predictions
                                try_charge_limit = best_limits_reset.copy()
                                for window_n, freeze in charge_mods.items():
                                    try_charge_limit[window_n] = self.reserve if freeze else self.soc_max
                                try_export = best_export_limits_reset.copy()
                                for window_n, freeze in export_mods.items():
                                    try_export[window_n] = pack_export_limit(EXPORT_MODE_FREEZE) if freeze else min_freeze_limit

                                pred_item = {}
                                pred_item["handle"] = self.launch_run_prediction_single(try_charge_limit, charge_window, export_window, try_export, PV_SCENARIO_NOMINAL, end_record=end_record, step=step)
                                pred_item["handle10"] = self.launch_run_prediction_single(try_charge_limit, charge_window, export_window, try_export, PV_SCENARIO_PV10, end_record=end_record, step=step)
                                pred_item["handle90"] = self.launch_run_prediction_single(try_charge_limit, charge_window, export_window, try_export, PV_SCENARIO_PV90, end_record=end_record, step=step) if self.pv_metric90_weight > 0 else None
                                pred_item["charge_limit"] = try_charge_limit
                                pred_item["export_limit"] = try_export
                                pred_item["loop_price"] = loop_price
                                pred_item["all_n"] = all_n.copy()
                                pred_item["try_hash"] = try_hash
                                pred_item["max_charge_slots"] = max_charge_slots
                                pred_item["max_export_slots"] = max_export_slots
                                pred_table.append(pred_item)

                for pred in pred_table:
                    handle = pred["handle"]
                    handle10 = pred["handle10"]
                    handle90 = pred.get("handle90")
                    try_charge_limit = pred["charge_limit"]
                    try_export = pred["export_limit"]
                    loop_price = pred["loop_price"]
                    all_n = pred["all_n"]
                    try_hash = pred["try_hash"]
                    max_charge_slots = pred["max_charge_slots"]
                    max_export_slots = pred["max_export_slots"]

                    cost, import_kwh_battery, import_kwh_house, export_kwh, soc_min, soc, soc_min_minute, battery_cycle, metric_keep, final_iboost, final_carbon_g = handle.get()
                    cost10, import_kwh_battery10, import_kwh_house10, export_kwh10, soc_min10, soc10, soc_min_minute10, battery_cycle10, metric_keep10, final_iboost10, final_carbon_g10 = handle10.get()
                    soc90 = None
                    cost90 = None
                    final_iboost90 = 0.0
                    if handle90 is not None:
                        cost90, _, _, _, _, soc90, _, _, _, final_iboost90, _ = handle90.get()

                    metric, battery_value = self.compute_metric(
                        end_record, soc, soc10, cost, cost10, final_iboost, final_iboost10, battery_cycle, metric_keep, final_carbon_g, import_kwh_battery, import_kwh_house, export_kwh, soc90=soc90, cost90=cost90, final_iboost90=final_iboost90
                    )

                    tried_list[try_hash] = metric

                    # Optimise
                    if self.debug_enable:
                        selected = metric < best_metric
                        if export_enable:
                            self.log(
                                "Optimise {} all for buy/sell price band <= {} metric {} keep {} soc_min {} import {} export {} soc {} windows {} export on {}".format(
                                    "[SELECTED]" if selected else "",
                                    loop_price,
                                    dp2(metric),
                                    dp2(metric_keep),
                                    dp2(soc_min),
                                    dp2(import_kwh_battery + import_kwh_house),
                                    dp2(export_kwh),
                                    dp1(soc),
                                    try_charge_limit,
                                    try_export,
                                )
                            )
                        else:
                            self.log(
                                "Optimise {} all for buy/sell price band <= {} metric {} keep {} soc_min {} import {} export {}  soc {} windows {} export off".format(
                                    "[SELECTED]" if selected else "",
                                    loop_price,
                                    dp2(metric),
                                    dp2(metric_keep),
                                    dp2(soc_min),
                                    dp2(import_kwh_battery + import_kwh_house),
                                    dp2(export_kwh),
                                    dp1(soc),
                                    try_charge_limit,
                                )
                            )

                    if loop_price not in levels_score:
                        levels_score[loop_price] = 9999999
                    levels_score[loop_price] = min(levels_score[loop_price], metric)

                    # For the first pass just pick the most cost effective threshold, consider soc keep later
                    if metric < best_metric:
                        best_metric = metric
                        best_keep = metric_keep
                        best_price = loop_price
                        best_limits = try_charge_limit
                        best_export_limits = try_export
                        best_cycle = battery_cycle
                        best_carbon = final_carbon_g
                        best_soc_min = soc_min
                        best_cost = cost
                        best_import = import_kwh_battery + import_kwh_house
                        best_battery_value = battery_value
                        best_all_n = all_n.copy()
                        best_max_charge_slots = max_charge_slots
                        best_max_export_slots = max_export_slots

        if self.debug_enable:
            self.log(
                "Optimise all charge {} price band {} total simulations {} at cost {} metric {} keep {} cycle {} carbon {} import {} battery_value {} soc_min {} limits {} export {}".format(
                    region_txt,
                    dp2(best_price),
                    len(tried_list),
                    dp2(best_cost),
                    dp2(best_metric),
                    dp2(best_keep),
                    dp2(best_cycle),
                    dp0(best_carbon),
                    dp2(best_import),
                    dp2(best_battery_value),
                    dp1(best_soc_min),
                    best_limits,
                    best_export_limits,
                )
            )

        if replay_stats is not None:
            replay_stats["replayed_blocks"] = replayed_blocks
            replay_stats["deduped_entries"] = deduped_entries

        # Perform charge limit levelling on best_all_n
        if best_all_n:
            best_all_n.sort()
            metric, battery_value, cost, keep, cycle, carbon, import_this, export_this = self.run_prediction_metric(best_limits, charge_window, export_window, best_export_limits, end_record=end_record)
            best_soc, best_metric, best_cost, soc_min, soc_min_minute, best_keep, best_cycle, best_carbon, best_import, best_metric_plan = self.optimise_charge_limit(
                0, record_charge_windows, best_limits, charge_window, export_window, best_export_limits, all_n=best_all_n, end_record=end_record
            )
            if self.debug_enable:
                self.log("Best all_n {} best_limits {} => {} metric {}".format(best_all_n, [best_limits[window_n] for window_n in best_all_n], best_soc, metric))
            for window_n in best_all_n:
                best_limits[window_n] = best_soc
                try_charge_limit[window_n] = best_soc

            metric, battery_value, cost, keep, cycle, carbon, import_this, export_this = self.run_prediction_metric(best_limits, charge_window, export_window, best_export_limits, end_record=end_record)

        return (
            best_limits,
            best_export_limits,
            best_metric,
            best_cost,
            best_keep,
            best_soc_min,
            best_cycle,
            best_carbon,
            best_import,
            best_battery_value,
            tried_list,
            levels_score,
            best_max_charge_slots,
            best_max_export_slots,
        )

    def launch_run_prediction_single(self, charge_limit, charge_window, export_window, export_limits, pv_scenario, end_record, step=PREDICT_STEP):
        """Queue a prediction and return a handle to its result.

        Nothing runs here: the inputs are read when the batch is flushed, so no list or window dict
        passed in may be mutated until the returned handle's get() has been called.
        """
        return self.prediction.queue_run_prediction_single(charge_limit, charge_window, export_window, export_limits, pv_scenario, end_record, step)

    def launch_run_prediction_charge(self, loop_soc, window_n, charge_limit, charge_window, export_window, export_limits, pv_scenario, all_n, end_record):
        """Queue a prediction and return a handle to its result.

        Nothing runs here: the inputs are read when the batch is flushed, so no list or window dict
        passed in may be mutated until the returned handle's get() has been called.
        """
        return self.prediction.queue_run_prediction_charge(loop_soc, window_n, charge_limit, charge_window, export_window, export_limits, pv_scenario, all_n, end_record)

    def launch_run_prediction_charge_min_max(self, loop_soc, window_n, charge_limit, charge_window, export_window, export_limits, pv_scenario, all_n, end_record):
        """Queue a prediction and return a handle to its result.

        Nothing runs here: the inputs are read when the batch is flushed, so no list or window dict
        passed in may be mutated until the returned handle's get() has been called.
        """
        return self.prediction.queue_run_prediction_charge_min_max(loop_soc, window_n, charge_limit, charge_window, export_window, export_limits, pv_scenario, all_n, end_record)

    def launch_run_prediction_export(self, this_export_limit, start, window_n, try_charge_limit, charge_window, try_export_window, try_export, pv_scenario, all_n, end_record):
        """Queue a prediction and return a handle to its result.

        Nothing runs here: the inputs are read when the batch is flushed, so no list or window dict
        passed in may be mutated until the returned handle's get() has been called.
        """
        return self.prediction.queue_run_prediction_export(this_export_limit, start, window_n, try_charge_limit, charge_window, try_export_window, try_export, pv_scenario, all_n, end_record)

    def scenario_summary_title(self, record_time):
        txt = ""
        minute_start = self.minutes_now - self.minutes_now % self.plan_interval_minutes
        for minute_absolute in range(minute_start, self.forecast_minutes + minute_start, self.plan_interval_minutes):
            this_minute_absolute = max(minute_absolute, self.minutes_now)
            minute_timestamp = self.midnight_utc + timedelta(seconds=60 * this_minute_absolute)
            dstamp = minute_timestamp.strftime(TIME_FORMAT)
            stamp = minute_timestamp.strftime("%H:%M")
            if txt:
                txt += ", "
            txt += "%8s" % str(stamp)
            if record_time[dstamp] > 0:
                break
        return txt

    def scenario_summary(self, record_time, datap):
        txt = ""
        minute_start = self.minutes_now - self.minutes_now % self.plan_interval_minutes
        for minute_absolute in range(minute_start, self.forecast_minutes + minute_start, self.plan_interval_minutes):
            this_minute_absolute = max(minute_absolute, self.minutes_now)
            minute_timestamp = self.midnight_utc + timedelta(seconds=60 * this_minute_absolute)
            stamp = minute_timestamp.strftime(TIME_FORMAT)
            value = datap[stamp]
            if not isinstance(value, str):
                value = dp2(value)
                if value > 10000:
                    value = dp0(value)
            if txt:
                txt += ", "
            txt += "%8s" % str(value)
            if record_time[stamp] > 0:
                break
        return txt

    def scenario_summary_state(self, record_time):
        txt = ""
        minute_start = self.minutes_now - self.minutes_now % self.plan_interval_minutes
        for minute_absolute in range(minute_start, self.forecast_minutes + minute_start, self.plan_interval_minutes):
            minute_relative_start = max(minute_absolute - self.minutes_now, 0)
            minute_relative_end = minute_relative_start + self.plan_interval_minutes
            this_minute_absolute = max(minute_absolute, self.minutes_now)
            minute_timestamp = self.midnight_utc + timedelta(seconds=60 * this_minute_absolute)
            stamp = minute_timestamp.strftime(TIME_FORMAT)
            value = ""

            charge_window_n = -1
            for try_minute in range(this_minute_absolute, minute_absolute + self.plan_interval_minutes, 5):
                charge_window_n = self.in_charge_window(self.charge_window_best, try_minute)
                if charge_window_n >= 0 and self.charge_limit_best[charge_window_n] == 0:
                    charge_window_n = -1
                if charge_window_n >= 0:
                    break

            export_window_n = -1
            for try_minute in range(this_minute_absolute, minute_absolute + self.plan_interval_minutes, 5):
                export_window_n = self.in_charge_window(self.export_window_best, try_minute)
                if export_window_n >= 0 and export_mode_of(self.export_limits_best[export_window_n]) == EXPORT_MODE_IDLE:
                    export_window_n = -1
                if export_window_n >= 0:
                    break

            soc_percent = calc_percent_limit(self.predict_soc_best.get(minute_relative_start, 0.0), self.soc_max)
            soc_percent_end = calc_percent_limit(self.predict_soc_best.get(minute_relative_end, 0.0), self.soc_max)
            soc_percent_max = max(soc_percent, soc_percent_end)

            if charge_window_n >= 0 and export_window_n >= 0:
                value = "Chrg/Exp"
            elif charge_window_n >= 0:
                charge_target = self.charge_limit_best[charge_window_n]
                if self.is_freeze_charge(charge_target):
                    value = "FrzChrg"
                else:
                    value = "Chrg"
            elif export_window_n >= 0:
                export_target = self.export_limits_best[export_window_n]
                if export_limit_sort_key(export_target) >= soc_percent_max:
                    if export_mode_of(export_target) == EXPORT_MODE_FREEZE:
                        value = "FrzExp"
                    else:
                        value = "HldExp"
                else:
                    value = "Exp"

            if record_time[stamp] > 0:
                break
            if txt:
                txt += ", "
            txt += "%8s" % str(value)
        return txt

    def record_length(self, charge_window, charge_limit, best_price):
        """
        Work out how far ahead the plan is scored (end_record), in minutes from now

        The record runs forecast_plan_hours from the start of the next cheap charge - a window with a limit set priced at
        or below best_price, including one already running - and is pulled back to the start of the first window it does
        not wholly cover. That window is the repeat of the cycle: it stays outside the record at its limit and is not
        scored, while each window inside the record is scored together with the load it has to cover. A record shorter
        than forecast_plan_hours from now moves on to the start of the next cheap window at or after that point. The
        record is capped at the end of the forecast.

        A running window is anchored on its start, not its end, so the record is the same while the window runs as after
        it ends. Anchoring on the end stopped the record just after the next window, scoring that window's charge but none
        of the load it covers, so the next window showed as a freeze until the running window ended (#6877).
        """
        forecast_end = self.forecast_minutes + self.minutes_now
        next_charge_start = forecast_end

        def is_cheap(window_n):
            """A window the plan really charges in at the cheapest price level"""
            return charge_limit[window_n] > 0 and charge_window[window_n]["average"] <= best_price

        # Anchor on the start of the next cheap window, including one already running
        if charge_window:
            for window_n in range(len(charge_window)):
                if is_cheap(window_n):
                    next_charge_start = charge_window[window_n]["start"]
                    break

        end_record_min = self.minutes_now + self.forecast_plan_hours * 60
        end_record = min(self.forecast_plan_hours * 60 + next_charge_start, forecast_end)

        # Align to next window
        max_windows = self.max_charge_windows(end_record, charge_window)
        if len(charge_window) > max_windows:
            end_record = min(end_record, charge_window[max_windows]["start"])
            # If we are within this window then push to the end of it
            if end_record < self.minutes_now:
                end_record = min(charge_window[max_windows]["end"], forecast_end)

        # Too short: move to the start of the next cheap window at or after the minimum
        if end_record < end_record_min:
            moved = False
            for window_n in range(len(charge_window)):
                if is_cheap(window_n) and charge_window[window_n]["start"] >= end_record_min:
                    end_record = min(charge_window[window_n]["start"], forecast_end)
                    moved = True
                    break
            if not moved:
                max_windows += 1
                if len(charge_window) > max_windows:
                    end_record = min(max(end_record, charge_window[max_windows]["start"]), forecast_end)
                end_record = max(end_record, end_record_min)

        self.log("Calculated end_record as {} based on best_price {}{}, next_charge_start {}, max_windows {}".format(self.time_abs_str(end_record), best_price, self.currency_symbols[1], self.time_abs_str(next_charge_start), max_windows))
        return end_record - self.minutes_now

    def max_charge_windows(self, end_record_abs, charge_window):
        """
        Work out how many charge windows the time period covers
        """
        charge_windows = 0
        window_n = 0
        for window in charge_window:
            if end_record_abs >= window["end"]:
                charge_windows = window_n + 1
            window_n += 1
        return charge_windows

    def hit_charge_window(self, charge_window, start, end):
        """
        Determines if the given start and end time falls within any of the charge windows.

        Parameters:
        charge_window (list): A list of dictionaries representing charge windows, each containing "start" and "end" keys.
        start (int): The start time of the interval to check.
        end (int): The end time of the interval to check.

        Returns:
        int: The index of the charge window that the interval falls within, or -1 if it doesn't fall within any charge window.
        """
        window_n = 0
        for window in charge_window:
            if end > window["start"] and start < window["end"]:
                return window_n
            window_n += 1
        return -1

    def run_prediction_metric(self, charge_limit_best, charge_window_best, export_window_best, export_limits_best, end_record=None, save=None, nominal_only=False):
        """
        Run a single datapoint for PV and PV10 (and PV90, when enabled) and return the metric

        Every optimiser comparison (optimise_charge_limit_price_threads, optimise_charge_limit,
        optimise_export) that this baseline is measured against now blends in a pv90 term whenever
        pv_metric90_weight > 0, so this baseline must too - otherwise the two sides of every
        `n_best_metric < best_metric` comparison sit on different scales.

        With nominal_only=True only the nominal (50%) scenario is simulated - one simulation instead
        of two or three. The nominal results are mirrored into the pv10 slots so compute_metric's
        pv10 adjustment cancels to zero and pv90 is skipped, giving a pure central-forecast metric.
        Used by prune_dead_plan_slots, where each trial only asks whether the nominal outcome moved.
        """

        if end_record is None:
            end_record = self.forecast_minutes

        # The nominal scenario runs first: pv10 floors each target export at where this plan's nominal
        # run ends (Prediction.run_prediction / floor_export_limits), so the nominal window-end SoCs are
        # recorded for it here rather than simulated a second time. Plan.run_prediction overwrites
        # self.predict_soc, car_charging_soc_next, iboost_next and iboost_running* on every call, and
        # every consumer reads the nominal run's, so those are put back after the other scenarios.
        # That makes the pv10 and pv90 SoC series write-only, so those two runs ask for none
        # (series=False): producing it is the larger part of what a single kernel run costs.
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
        ) = self.run_prediction(
            charge_limit_best,
            charge_window_best,
            export_window_best,
            export_limits_best,
            False,
            end_record=end_record,
            save=save,
        )
        soc90 = None
        cost90 = None
        final_iboost90 = 0.0
        if not nominal_only:
            nominal_state = (self.predict_soc, self.car_charging_soc_next, self.iboost_next, self.iboost_running, self.iboost_running_solar, self.iboost_running_full)
            if export_window_best:
                key = prediction_cache_key(charge_limit_best, charge_window_best, export_limits_best, export_window_best, PV_SCENARIO_NOMINAL, end_record, PREDICT_STEP)
                self.prediction.prediction_cache_export_end[key] = export_end_soc_from_series(self.predict_soc, export_window_best, self.minutes_now, export_limits_best)
            if self.pv_metric90_weight > 0:
                cost90, _, _, _, _, soc90, _, _, _, final_iboost90, _ = self.run_prediction(
                    charge_limit_best,
                    charge_window_best,
                    export_window_best,
                    export_limits_best,
                    PV_SCENARIO_PV90,
                    end_record=end_record,
                    series=False,
                )
            (
                cost10,
                import_kwh_battery10,
                import_kwh_house10,
                export_kwh10,
                soc_min10,
                soc10,
                soc_min_minute10,
                battery_cycle10,
                metric_keep10,
                final_iboost10,
                final_carbon_g10,
            ) = self.run_prediction(
                charge_limit_best,
                charge_window_best,
                export_window_best,
                export_limits_best,
                True,
                end_record=end_record,
                series=False,
            )
            self.predict_soc, self.car_charging_soc_next, self.iboost_next, self.iboost_running, self.iboost_running_solar, self.iboost_running_full = nominal_state
        if nominal_only:
            # Mirror the nominal outputs into the pv10 slots so the pv10 adjustment cancels to zero
            cost10 = cost
            soc10 = soc
            final_iboost10 = final_iboost
        metric, battery_value = self.compute_metric(
            self.end_record, soc, soc10, cost, cost10, final_iboost, final_iboost10, battery_cycle, metric_keep, final_carbon_g, import_kwh_battery, import_kwh_house, export_kwh, soc90=soc90, cost90=cost90, final_iboost90=final_iboost90
        )
        return metric, battery_value, cost, metric_keep, battery_cycle, final_carbon_g, import_kwh_battery + import_kwh_house, export_kwh

    def launch_run_prediction_metric(self, charge_limit, charge_window, export_window, export_limits, end_record):
        """
        Queue the scenarios one plan metric needs and return their handles for get_run_prediction_metric

        The batched counterpart of run_prediction_metric, for a pass that prices many independent
        trials: queue them all, then read the metrics back. The whole queue then runs as one kernel
        batch across the configured threads, or on the Python engine when the kernel is not in use,
        and no trial pays for the per-step SoC series that run_prediction_metric produces and a
        metric never reads. It returns the same metric, to the last digit.

        Nothing runs here. The usual batch rule applies: nothing passed in may be mutated until the
        handles have been read, so give each trial its own limit lists.
        """
        handle = self.launch_run_prediction_single(charge_limit, charge_window, export_window, export_limits, PV_SCENARIO_NOMINAL, end_record=end_record)
        handle10 = self.launch_run_prediction_single(charge_limit, charge_window, export_window, export_limits, PV_SCENARIO_PV10, end_record=end_record)
        handle90 = self.launch_run_prediction_single(charge_limit, charge_window, export_window, export_limits, PV_SCENARIO_PV90, end_record=end_record) if self.pv_metric90_weight > 0 else None
        return handle, handle10, handle90

    def get_run_prediction_metric(self, handles):
        """
        Return what run_prediction_metric returns, for a trial queued with launch_run_prediction_metric

        The first call after a round of queueing runs every queued trial.
        """
        handle, handle10, handle90 = handles
        cost, import_kwh_battery, import_kwh_house, export_kwh, _, soc, _, battery_cycle, metric_keep, final_iboost, final_carbon_g = handle.get()
        cost10, _, _, _, _, soc10, _, _, _, final_iboost10, _ = handle10.get()
        soc90 = None
        cost90 = None
        final_iboost90 = 0.0
        if handle90 is not None:
            cost90, _, _, _, _, soc90, _, _, _, final_iboost90, _ = handle90.get()
        metric, battery_value = self.compute_metric(
            self.end_record, soc, soc10, cost, cost10, final_iboost, final_iboost10, battery_cycle, metric_keep, final_carbon_g, import_kwh_battery, import_kwh_house, export_kwh, soc90=soc90, cost90=cost90, final_iboost90=final_iboost90
        )
        return metric, battery_value, cost, metric_keep, battery_cycle, final_carbon_g, import_kwh_battery + import_kwh_house, export_kwh

    def in_charge_window(self, charge_window, minute_abs):
        """
        Work out if this minute is within the a charge window

        Parameters:
        charge_window (list): A sorted list of dictionaries representing charge windows.
                                Each dictionary should have "start" and "end" keys
                                representing the start and end minutes of the window.

        minute_abs (int): The absolute minute value to check.

        Returns:
        int: The index of the charge window if the minute is within a window,
                otherwise -1.
        """
        window_n = 0
        for window in charge_window:
            if minute_abs >= window["start"] and minute_abs < window["end"]:
                return window_n
            elif window["start"] > minute_abs:
                # As windows are sorted, we can stop searching once we've passed the minute
                break
            window_n += 1
        return -1

    def plan_fragmentation(self, charge_window, charge_limit, export_window, export_limits):
        """Count the contiguous active (charge/export) segments in a plan.

        A slot is active if it discharges the battery (export limit < 99, i.e. not freeze/off) or charges it
        (charge target above the reserve floor). Time-adjacent active slots of the same mode form one segment; a
        time gap or a change of mode (charge<->export) starts a new segment. A cleaner plan has fewer segments,
        so this is used as a tie-break to prefer a single export block over a fragmented staircase when the cost
        is otherwise equal.
        """
        intervals = []
        for window, limit in zip(export_window, export_limits):
            if export_mode_of(limit) == EXPORT_MODE_TARGET:
                intervals.append((window["start"], window["end"], "export"))
        for window, limit in zip(charge_window, charge_limit):
            if limit > self.reserve:
                intervals.append((window["start"], window["end"], "charge"))

        intervals.sort(key=lambda item: item[0])

        segments = 0
        prev_end = None
        prev_mode = None
        for start, end, mode in intervals:
            if prev_end is None or start > prev_end or mode != prev_mode:
                segments += 1
            prev_end = end if prev_end is None else max(prev_end, end)
            prev_mode = mode
        return segments

    def should_replace_plan(self, metric_prev, metric_new, fragmentation_prev, fragmentation_new, cost_prev=None, cost_new=None):
        """Decide whether to adopt the freshly optimised plan over the incumbent.

        The new plan is adopted when it is better by at least metric_min_improvement_plan (the existing
        anti-jitter behaviour). On a near-tie within that band it is also adopted when it is no worse on cost
        and strictly less fragmented, so a cleaner single export block can replace a locked-in split schedule
        without churning the plan for tiny cost changes. Lower metric is better, so improvement is prev - new.

        On the first replan after a dispatch run becomes boosted (io_confirmed_tiebreak, see
        io_confirmed_credit_update()) a near-tie is also won by a plan that scores better and costs no more
        (cost_prev/cost_new, to a hundredth of a penny): the incumbent was optimised before the score-only
        credit existed, and the credit is far smaller than the band, so it would otherwise never take effect.
        Only that once - later in the run both plans carry the credit, and the band keeps the plan steady.

        When dynamic_load_car_check() has just cancelled a dispatch, or the supplier has withdrawn one the
        incumbent charges in (io_dispatch_withdrawn_update()) - plan_replace_forced either way - the incumbent was
        optimised at the dispatch's cheap rate, which has now been withdrawn, so its metric is not comparable:
        metric_keep credits it for the early charge by more than the new plan saves in cost, and it would win
        every cycle for the rest of the run while the battery grid-charges at the full rate (#6361). The new
        plan, built on the rates as they now stand, is taken unconditionally - once, as with the tie-break.
        """
        if self.plan_replace_forced:
            return True
        improvement = metric_prev - metric_new
        if improvement >= self.metric_min_improvement_plan:
            return True
        if improvement >= 0 and fragmentation_new < fragmentation_prev:
            return True
        if self.io_confirmed_tiebreak and improvement > 0 and cost_prev is not None and cost_new is not None and dp2(cost_new) <= dp2(cost_prev):
            return True
        return False

    def plan_window_snapshot(self, typ, window_n):
        """Copy the single window an optimisation pass can modify, so the change can be undone."""
        if typ == "c":
            return self.charge_limit_best[window_n]
        return self.export_limits_best[window_n], self.export_window_best[window_n].copy()

    def plan_window_restore(self, typ, window_n, snapshot):
        """Put a window back as it was when plan_window_snapshot() captured it."""
        if typ == "c":
            self.charge_limit_best[window_n] = snapshot
        else:
            self.export_limits_best[window_n], self.export_window_best[window_n] = snapshot

    def plan_metric_now(self, end_record):
        """Measure the plan currently held as (metric, cost, keep, cycle, carbon, import)."""
        metric, battery_value, cost, metric_keep, battery_cycle, final_carbon_g, import_kwh, export_kwh = self.run_prediction_metric(self.charge_limit_best, self.charge_window_best, self.export_window_best, self.export_limits_best, end_record=end_record)
        return metric, cost, metric_keep, battery_cycle, final_carbon_g, import_kwh

    def keep_window_change_if_improved(self, baseline, candidate, typ, window_n, snapshot, baseline_penalty=0.0, candidate_penalty=0.0, baseline_fails_gate=None):
        """Undo a pending single-window plan change unless it improved the whole-plan metric.

        optimise_charge_limit/optimise_export rank their candidates against the window being turned off rather
        than the setting the plan already holds, and on a score carrying adjustments the plan metric does not,
        so a pass that writes their result back unconditionally can replace a better setting chosen by an
        earlier pass. Reverting on a regression keeps such a pass monotonic - notably it stops an in-progress
        forced export being cancelled part way through a price peak.

        candidate is the metric of the plan as just written back, taken from the optimiser rather than
        re-simulated: the optimiser scores each option by simulating the whole plan with this one window
        changed, so the unadjusted metric of the option it selected already describes the plan we now hold.

        A change that ties is kept, matching optimise_swap_export: only a genuine regression is reverted.
        Reverting ties instead leaves a differently shaped plan of equal value, and the passes that run after
        this one amplify that into a real difference.

        The comparison carries no commitment bonus, so an in-progress export that is worse on the plan metric
        than the setting already held is reverted even when optimise_export preferred it. Lower metric is
        better.

        For an export window, baseline_penalty and candidate_penalty are each setting's share of the export
        threshold (export_threshold_penalty), the same charge optimise_export ranked on. Comparing on metric plus
        share keeps a shorter export that gives up less than the share it saves, which the raw metric alone would
        always revert.

        baseline_fails_gate, for an export window, is called before reverting: when it returns True the held export
        no longer earns its keep in the central forecast (export_setting_fails_gate), so optimise_export would never
        choose it, and the change away from it is kept even though it scores worse on the blended metric (#5969).

        Returns the metric tuple to carry forward: the candidate when the change is kept, the baseline when not.
        """
        if candidate[0] + candidate_penalty <= baseline[0] + baseline_penalty:
            return candidate
        if baseline_fails_gate is not None and baseline_fails_gate():
            if self.debug_enable:
                self.log(
                    "Kept change to {} window {} as the held setting fails the export gate, though metric {} (threshold share {}) is worse than {} (threshold share {})".format(
                        typ, window_n, dp2(candidate[0]), dp2(candidate_penalty), dp2(baseline[0]), dp2(baseline_penalty)
                    )
                )
            return candidate
        if self.debug_enable:
            self.log("Reverted change to {} window {} as metric {} (threshold share {}) did not improve on {} (threshold share {})".format(typ, window_n, dp2(candidate[0]), dp2(candidate_penalty), dp2(baseline[0]), dp2(baseline_penalty)))
        self.plan_window_restore(typ, window_n, snapshot)
        return baseline

    def plan_scoring_pair(self, plan_new, plan_prev, preclip_new, preclip_prev):
        """Return the (new, previous) plans that selection should be scored on.

        Plans are (charge_limit, charge_window, export_window, export_limits) tuples.

        Clipping sets the charge/export percentage actually shown on the plan and sent to the inverter, so it
        has to stay. It is a no-op in the expected case - the mid-case cost is unchanged - but it moves the
        metric through the PV10 branch by an amount that depends on plan shape. Scoring the clipped plans
        therefore decides between them partly on a difference clipping invented rather than one the plans
        really have, and by then the slot is usually hours away and will be re-planned many times before it
        executes.

        Both sides fall back together when either snapshot is missing (the first recompute after a restart):
        scoring an un-taxed new plan against a taxed incumbent would favour the new plan on the tax alone.
        """
        if preclip_new is not None and preclip_prev is not None:
            return preclip_new, preclip_prev
        return plan_new, plan_prev

    def retain_best_plan(self, plan_prev, preclip_prev, preclip_new, debug_mode):
        """Keep the incumbent plan unless the current best plan passes the replacement policy."""
        if plan_prev is None or debug_mode:
            return preclip_new

        plan_new = (self.charge_limit_best, self.charge_window_best, self.export_window_best, self.export_limits_best)
        score_new, score_prev = self.plan_scoring_pair(plan_new, plan_prev, preclip_new, preclip_prev)
        metric_new, battery_value_new, cost_new, metric_keep_new, battery_cycle_new, final_carbon_g_new, import_kwh_new, export_kwh_new = self.run_prediction_metric(score_new[0], score_new[1], score_new[2], score_new[3], end_record=self.end_record)
        metric_prev, battery_value_prev, cost_prev, metric_keep_prev, battery_cycle_prev, final_carbon_g_prev, import_kwh_prev, export_kwh_prev = self.run_prediction_metric(
            score_prev[0], score_prev[1], score_prev[2], score_prev[3], end_record=self.end_record
        )

        self.log("Previous plan best metric is {} (cost {}) and new plan best metric is {} (cost {})".format(dp2(metric_prev), dp2(cost_prev), dp2(metric_new), dp2(cost_new)))
        fragmentation_prev = self.plan_fragmentation(score_prev[1], score_prev[0], score_prev[2], score_prev[3])
        fragmentation_new = self.plan_fragmentation(score_new[1], score_new[0], score_new[2], score_new[3])
        if not self.should_replace_plan(metric_prev, metric_new, fragmentation_prev, fragmentation_new, cost_prev=cost_prev, cost_new=cost_new):
            self.log("New plan metric is not significantly better (metric_min_improvement_plan {}) than previous plan, using previous plan".format(self.metric_min_improvement_plan))
            self.charge_limit_best = plan_prev[0].copy()
            self.charge_window_best = clone_windows(plan_prev[1])
            self.export_window_best = clone_windows(plan_prev[2])
            self.export_limits_best = plan_prev[3].copy()
            return preclip_prev
        if self.plan_replace_forced:
            self.log("Octopus Intelligent dispatch was cancelled or withdrawn, so the previous plan was made at a rate that no longer applies - using new plan")
        elif (metric_prev - metric_new) >= self.metric_min_improvement_plan:
            self.log("New plan metric is significantly better from previous plan, using new plan")
        elif fragmentation_new >= fragmentation_prev:
            self.log("New plan costs no more and prefers the Intelligent dispatch run now in hand, using new plan")
        else:
            self.log("New plan is a cost-neutral improvement but less fragmented ({} vs {} segments), using new plan".format(fragmentation_new, fragmentation_prev))
        return preclip_new

    @staticmethod
    def pv_series_signature(series):
        """Return a cheap content and coverage signature for a per-minute PV series.

        The tuple is (minute count, total kWh, first minute, last minute) - enough to notice that a
        series has been swapped or rewritten between plan runs, and to tell how much of the plan
        horizon it spans. It is never used as a value in its own right, so a content collision costs
        nothing more than a redundant (or skipped) refresh of the fallback p90 copy.
        """
        if not series:
            return (0, 0.0, None, None)
        return (len(series), round(sum(series.values()), 6), min(series), max(series))

    def refresh_pv_forecast_minute90(self):
        """Keep the pv90 (upside) PV forecast series in step with the p50 series it sits beside.

        ``fetch.py`` always refreshes ``pv_forecast_minute90`` alongside ``pv_forecast_minute``, falling
        back to a copy of the p50 when no forecast90 data is published, so in production the pair is
        always consistent. But callers that assign ``pv_forecast_minute`` directly - ``annual.py``'s
        year-long sweep, which reuses ONE PredBat instance across every sampled day, replayed debug
        dumps with no forecast90 sensor, and unit tests sharing a fixture - can leave the p90 empty or,
        far worse, holding a series belonging to a completely different p50.

        A stale p90 is not a harmless approximation: it silently turns pv90, which exists to be the
        UPSIDE case, into a severe downside one. January's p50 held against July's makes the "upside"
        scenario carry a quarter of nominal PV - exactly the inversion already ruled out for
        ``load_scaling90``, arriving by another route. Emptiness is therefore not a sufficient trigger.

        Two independent tests must both pass for the p90 in hand to be used:

        1. Coverage. The p90 must span the part of the plan horizon that the p50 spans. Missing minutes
           read back as zero from ``step_data_history``, so a p90 that stops short of the horizon makes
           pv90 a zero-PV downside case over the rest of it. In production this always holds - fetch.py
           builds all three series over one shared minute range - so this only ever fires on a p90 that
           came from somewhere else.
        2. Not left behind. If the p50 changed since the previous call while the p90 did not, the p90
           cannot belong to the p50 in hand. A p90 that moved with its p50 - the normal case for a real
           fetched forecast90 - is kept untouched however far it diverges, because that divergence is
           the entire point of having a real p90.

        Failing either test re-derives the p90 from the p50. That costs only the accuracy of the upside
        case (pv90 collapses to nominal PV, an inert scenario), whereas using a mismatched one silently
        inverts what the feature means.
        """
        p50_signature = self.pv_series_signature(self.pv_forecast_minute)
        p90_signature = self.pv_series_signature(self.pv_forecast_minute90)
        previous = self.pv_forecast_minute90_signatures

        if not self.pv_forecast_minute:
            # Nothing to plan against - the only consistent p90 is an equally empty one
            covers_horizon = not self.pv_forecast_minute90
        else:
            first_needed = max(p50_signature[2], self.minutes_now)
            last_needed = min(p50_signature[3], self.minutes_now + self.forecast_minutes)
            covers_horizon = bool(self.pv_forecast_minute90) and p90_signature[2] <= first_needed and p90_signature[3] >= last_needed
        left_behind = previous is not None and previous[0] != p50_signature and previous[1] == p90_signature

        if not covers_horizon or left_behind:
            self.pv_forecast_minute90 = dict(self.pv_forecast_minute)
            p90_signature = p50_signature
        self.pv_forecast_minute90_signatures = (p50_signature, p90_signature)

    def publish_clip_exposure(self, log=True):
        """Publish, and with log write to the log, how much solar each PV scenario could lose to clipping before midnight.

        See clip_exposure.py. Uses the stepped series the plan is made against, so the cloud model's 5-minute peaks are
        included, and the central house load (not planned car charging). The state is the PV50 potential clipping in kWh.
        """
        steps = max(24 * 60 - self.minutes_now, 0) // PREDICT_STEP
        series = {"pv10": self.pv_forecast_minute10_step, "pv50": self.pv_forecast_minute_step, "pv90": self.pv_forecast_minute90_step}
        curr = self.currency_symbols[1]

        attributes = {"friendly_name": "Clipping exposure (PV50) to midnight", "state_class": "measurement", "unit_of_measurement": "kWh", "icon": "mdi:solar-power-variant"}
        state = 0.0
        for key, name in CLIP_SCENARIOS:
            # The PV10 case charges more slowly, as the plan's own PV10 prediction does
            scaling = self.battery_rate_max_scaling * (self.charge_scaling10 if key == "pv10" else 1.0)
            charge_rate = clip_charge_rate(self.inverter_hybrid, self.battery_rate_max_charge, self.battery_rate_max_charge_dc, scaling, self.inverter_limit)
            exposure = clip_exposure(series[key], self.load_minutes_step, steps, self.minutes_now, self.inverter_limit, self.export_limit, charge_rate, self.inverter_hybrid, self.rate_export, self.pv_ac_limit, self.inverter_loss)
            window = None
            if exposure["window_start"] is not None:
                window = "{}-{}".format(self.time_abs_str(exposure["window_start"])[-8:-3], self.time_abs_str(exposure["window_end"])[-8:-3])
            attributes[key + "_window"] = window
            attributes[key + "_potential_kwh"] = dp2(exposure["potential_kwh"])
            attributes[key + "_potential_cost"] = dp2(exposure["potential_cost"])
            attributes[key + "_unavoidable_kwh"] = dp2(exposure["unavoidable_kwh"])
            attributes[key + "_refill_kwh"] = dp2(exposure["refill_kwh"])
            attributes[key + "_refill_cost"] = dp2(exposure["refill_cost"])
            attributes[key + "_refill_hours"] = dp2(exposure["refill_hours"])
            attributes[key + "_export_rate_max_after"] = dp2(exposure["export_rate_max_after"])
            if window and log:
                self.log(
                    "Clip exposure {} to midnight: window {}, potential clipping {} kWh ({}{}), unavoidable {} kWh, refill after {} kWh ({}{}) over {} h, best export rate after {}{}".format(
                        name,
                        window,
                        dp2(exposure["potential_kwh"]),
                        dp1(exposure["potential_cost"]),
                        curr,
                        dp2(exposure["unavoidable_kwh"]),
                        dp2(exposure["refill_kwh"]),
                        dp1(exposure["refill_cost"]),
                        curr,
                        dp1(exposure["refill_hours"]),
                        dp2(exposure["export_rate_max_after"]),
                        curr,
                    )
                )
            if key == "pv50":
                state = dp2(exposure["potential_kwh"])
        self.dashboard_item(self.prefix + ".clip_exposure", state=state, attributes=attributes)

    def optimise_best_windows_once(self, metric, metric_keep, debug_mode):
        """
        Run one best-window optimisation pass and return its pre-clip snapshot.
        """
        self.optimise_all_windows(metric, metric_keep, debug_mode)
        self.update_target_values()
        self.charge_limit_best, self.charge_window_best = remove_intersecting_windows(
            self.charge_limit_best,
            self.charge_window_best,
            self.export_limits_best,
            self.export_window_best,
            self.export_charge_slot_minutes(),
        )

        preclip_plan = (self.charge_limit_best.copy(), clone_windows(self.charge_window_best), clone_windows(self.export_window_best), self.export_limits_best.copy())

        # Drop slots that do nothing in the central forecast after preserving the scoring snapshot.
        self.prune_dead_plan_slots()

        if self.calculate_best_export and self.export_window_best:
            self.export_limits_best, self.export_window_best = self.discard_unused_export_slots(self.export_limits_best, self.export_window_best)
            if self.export_window_best:
                self.run_prediction(self.charge_limit_best, self.charge_window_best, self.export_window_best, self.export_limits_best, False, end_record=self.end_record)
                record_export_windows = max(self.max_charge_windows(self.end_record + self.minutes_now, self.export_window_best), 1)
                self.export_window_best, self.export_limits_best = self.clip_export_slots(self.minutes_now, self.predict_soc, self.export_window_best, self.export_limits_best, record_export_windows, PREDICT_STEP)
                self.export_limits_best, self.export_window_best = self.discard_unused_export_slots(self.export_limits_best, self.export_window_best)
                # Keep upstream's export-step merging in both optimisation passes.
                self.merge_export_staircase()
            self.log("Export windows filtered {}".format(self.window_as_text(self.export_window_best, self.export_limits_best)))

        if self.calculate_best_charge and self.charge_window_best:
            self.run_prediction(self.charge_limit_best, self.charge_window_best, self.export_window_best, self.export_limits_best, False, end_record=self.end_record)
            self.log("Raw charge windows {} reserve {}".format(self.window_as_text(self.charge_window_best, calc_percent_limit(self.charge_limit_best, self.soc_max)), self.reserve))
            if self.set_charge_window:
                self.charge_limit_best, self.charge_window_best = self.discard_unused_charge_slots(self.charge_limit_best, self.charge_window_best, self.reserve)
            record_charge_windows = max(self.max_charge_windows(self.end_record + self.minutes_now, self.charge_window_best), 1)
            self.log("Unclipped charge windows {} reserve {}".format(self.window_as_text(self.charge_window_best, calc_percent_limit(self.charge_limit_best, self.soc_max)), self.reserve))
            self.charge_window_best, self.charge_limit_best = self.clip_charge_slots(self.minutes_now, self.predict_soc, self.charge_window_best, self.charge_limit_best, record_charge_windows, PREDICT_STEP)
            if self.set_charge_window:
                self.log("Unfiltered charge windows {} reserve {}".format(self.window_as_text(self.charge_window_best, calc_percent_limit(self.charge_limit_best, self.soc_max)), self.reserve))
                self.charge_limit_best, self.charge_window_best = self.discard_unused_charge_slots(self.charge_limit_best, self.charge_window_best, self.reserve)
                self.log("Filtered charge windows {} reserve {}".format(self.window_as_text(self.charge_window_best, calc_percent_limit(self.charge_limit_best, self.soc_max)), self.reserve))
            else:
                self.log("Unfiltered charge windows {} reserve {}".format(self.window_as_text(self.charge_window_best, calc_percent_limit(self.charge_limit_best, self.soc_max)), self.reserve))

        return preclip_plan

    def initialise_best_plan_windows(self):
        """Seed a full optimisation from the original candidate windows, before any pruning or merging."""
        if self.low_rates and self.calculate_best_charge and self.set_charge_window:
            self.charge_window_best = clone_windows(self.low_rates)
        else:
            self.charge_window_best = clone_windows(self.charge_window)
        if self.calculate_best_export and self.set_export_window:
            self.export_window_best = clone_windows(self.high_export_rates)
        else:
            self.export_window_best = clone_windows(self.export_window)
        self.prefill_charge_limit_best()
        self.export_limits_best = [pack_export_limit(EXPORT_MODE_IDLE) for _ in self.export_window_best]
        self.end_record = self.forecast_minutes

    def calculate_plan(self, recompute=True, debug_mode=False, publish=True):
        """
        Calculate the new plan (best)

        sets:
           self.charge_window_best
           self.charge_limit_best
           self.export_window_best
           self.export_limits_best
        """
        curr = self.currency_symbols[1]

        plan_start_time = time.time()

        # The target % of the charge running now (the executor's isCharging, which includes a charge the inverter runs
        # in its own window in Control SOC only mode). It does not change while the plan is worked out, so
        # optimise_charge_limit() reads it from here rather than every call working it out
        self.charge_keep_target = calc_percent_limit(self.isCharging_Target, self.soc_max) if self.isCharging else None

        # Re-compute plan due to time wrap
        if self.plan_last_updated_minutes > self.minutes_now:
            self.log("Force recompute due to start of day")
            recompute = True
            self.plan_valid = False

        # Shift onto next charge window if required
        while self.charge_window_best:
            window = self.charge_window_best[0]
            if window["end"] <= self.minutes_now:
                del self.charge_window_best[0]
                del self.charge_limit_best[0]
                self.log("Current charge window has expired, removing it")
            else:
                break

        # Shift onto next export window if required
        while self.export_window_best:
            window = self.export_window_best[0]
            if window["end"] <= self.minutes_now:
                del self.export_window_best[0]
                del self.export_limits_best[0]
                self.log("Current export window has expired, removing it")
            else:
                break

        # Recompute?
        if recompute:
            # Obtain previous plan data for comparison
            if self.plan_valid:
                charge_limit_best_prev = self.charge_limit_best.copy()
                charge_window_best_prev = clone_windows(self.charge_window_best)
                export_window_best_prev = clone_windows(self.export_window_best)
                export_limits_best_prev = self.export_limits_best.copy()
                preclip_prev = self.plan_preclip
                self.log("Recompute is saving previous plan...")
            else:
                charge_limit_best_prev = None
                charge_window_best_prev = None
                export_window_best_prev = None
                export_limits_best_prev = None
                preclip_prev = None
                self.log("Recompute, previous plan is invalid...")

            self.plan_valid = False  # In case of crash, plan is now invalid
            if publish:
                metrics().plan_valid.set(0)

            self.initialise_best_plan_windows()
        # Show best windows
        self.log("Best charge window {}".format(self.window_as_text(self.charge_window_best, calc_percent_limit(self.charge_limit_best, self.soc_max))))
        self.log("Best export window {}".format(self.window_as_text(self.export_window_best, self.export_limits_best)))

        # Created optimised step data
        self.metric_cloud_coverage = self.get_cloud_factor(self.minutes_now, self.pv_forecast_minute, self.pv_forecast_minute10)
        self.metric_load_divergence = self.get_load_divergence(self.minutes_now, self.load_minutes)
        if publish:
            # Exactly as the plan uses it (None when divergence is off): the human-readable line rounds the percentage,
            # which can round the other way. Not for a tariff comparison run (publish=False).
            self.log("Replay input: load divergence {!r}".format(self.metric_load_divergence))
            self.log_replay_baseline()

        # Clamp the three load scalings so load_scaling90 <= load_scaling <= load_scaling10 always
        # holds: the PV90 case can never end up with more load than the central case, and the PV10
        # case can never end up with less. Without this, any load_scaling below load_scaling90 turns
        # PV90 into a second, harsher downside case rather than the upside one it exists to model.
        # This lives here rather than in fetch_config_options because it is an invariant of the
        # scenarios, not of config reading - callers that set the scalings directly (the annual
        # report, the random scenario harness, compare) never read config and would otherwise plan
        # with the scenarios inverted. Sequential evaluation is deliberate: the clamped load_scaling90
        # can never be the maximum of the three, so the second line reduces to max of the other two.
        # These are locals so the configured values stay visible in Home Assistant and the logs.
        load_scaling90 = min(self.load_scaling90, self.load_scaling10, self.load_scaling)
        load_scaling10 = max(load_scaling90, self.load_scaling, self.load_scaling10)
        if load_scaling90 != self.load_scaling90:
            self.log(
                "Warn: load_scaling90 {} exceeds load_scaling ({}) or load_scaling10 ({}) so the PV90 scenario would have more load than the central case - using {} for this plan".format(
                    self.load_scaling90, self.load_scaling, self.load_scaling10, load_scaling90
                )
            )
        if load_scaling10 != self.load_scaling10:
            self.log("Warn: load_scaling10 {} is below load_scaling ({}) so the PV10 scenario would have less load than the central case - using {} for this plan".format(self.load_scaling10, self.load_scaling, load_scaling10))

        load_adjust = self.manual_load_adjust.copy()
        load_minutes_step = self.step_data_history(
            self.load_minutes,
            self.minutes_now,
            forward=False,
            scale_today=self.load_inday_adjustment,
            scale_today_carry=self.load_inday_carry,
            scale_fixed=self.load_scaling,
            type_load=True,
            load_forecast=self.load_forecast,
            load_scaling_dynamic=self.load_scaling_dynamic,
            cloud_factor=self.metric_load_divergence,
            load_adjust=load_adjust,
            load_baseline=self.dynamic_load_baseline,
        )
        load_minutes_step10 = self.step_data_history(
            self.load_minutes,
            self.minutes_now,
            forward=False,
            scale_today=self.load_inday_adjustment,
            scale_today_carry=self.load_inday_carry,
            scale_fixed=load_scaling10,
            type_load=True,
            load_forecast=self.load_forecast,
            load_scaling_dynamic=self.load_scaling_dynamic,
            cloud_factor=min(self.metric_load_divergence + 0.5, 1.0) if self.metric_load_divergence else None,
            load_adjust=load_adjust,
            load_baseline=self.dynamic_load_baseline,
        )
        # load_scaling90 is an ABSOLUTE multiplier of the historical load, exactly like load_scaling10
        # above - it does not compose with load_scaling. fetch_config_options() (CHANGE 4) clamps
        # load_scaling90 <= load_scaling <= load_scaling10 immediately after reading all three from
        # config, so by the time calculate_plan() runs load_scaling90 can never exceed load_scaling
        # here - the pv90-load-inverts-into-a-second-downside-case failure mode CHANGE 3 used to warn
        # about from this call site is now structurally unreachable, and the warning has been removed
        # (see fetch_config_options' clamp-changed-a-value log instead, which fires there once per
        # config read rather than here once per plan).
        load_minutes_step90 = self.step_data_history(
            self.load_minutes,
            self.minutes_now,
            forward=False,
            scale_today=self.load_inday_adjustment,
            scale_today_carry=self.load_inday_carry,
            scale_fixed=load_scaling90,
            type_load=True,
            load_forecast=self.load_forecast,
            load_scaling_dynamic=self.load_scaling_dynamic,
            cloud_factor=self.metric_load_divergence,
            load_adjust=load_adjust,
            load_baseline=self.dynamic_load_baseline,
        )
        load_minutes_step = self.add_additional_load_to_step_data(load_minutes_step, self.house_load_additional_forecast_adjust)
        load_minutes_step10 = self.add_additional_load_to_step_data(load_minutes_step10, self.house_load_additional_forecast_adjust)
        load_minutes_step90 = self.add_additional_load_to_step_data(load_minutes_step90, self.house_load_additional_forecast_adjust)
        # The p90 refresh has to happen before the p50 series is stepped, not after it: the envelope
        # model modulates p50 toward p90, so a stale or missing p90 would silently pick the
        # amplitude for the central scenario.
        self.refresh_pv_forecast_minute90()

        # Each scenario reaches for the next percentile up - p10 toward p50, p50 toward p90 - and
        # p90 toward an extrapolation of its own band, capped at what the array can produce. The
        # duty cycle comes from the band's asymmetry so peaks and troughs reach both edges at once;
        # p10 takes the complementary duty with flip, so it lowers exactly where p50 raises.
        cloud_duty = self.get_cloud_duty(self.minutes_now, self.pv_forecast_minute, self.pv_forecast_minute10, self.pv_forecast_minute90) if self.metric_cloud_coverage else None
        if cloud_duty:
            n_up, n_down = cloud_duty
            self.log("PV cloud model: envelope, {} of every {} steps raised per {} minute window".format(n_up, n_up + n_down, CLOUD_WINDOW_MINUTES))
            pv_forecast_minute_step = self.step_data_history(self.pv_forecast_minute, self.minutes_now, forward=True, cloud_ceiling=self.pv_forecast_minute90, cloud_duty=cloud_duty)
            pv_forecast_minute10_step = self.step_data_history(self.pv_forecast_minute10, self.minutes_now, forward=True, cloud_ceiling=self.pv_forecast_minute, cloud_duty=(n_down, n_up), flip=True)
            pv_forecast_minute90_step = self.step_data_history(
                self.pv_forecast_minute90, self.minutes_now, forward=True, cloud_ceiling=self.get_pv90_cloud_ceiling(self.minutes_now, self.pv_forecast_minute, self.pv_forecast_minute90), cloud_duty=cloud_duty
            )
        else:
            # No usable p90 band (a forecast source that publishes none falls back to a copy of the
            # p50), so keep the legacy proportional model rather than losing the cloud model.
            if self.metric_cloud_coverage:
                self.log("PV cloud model: proportional fallback, no PV90 data to modulate toward - check your solar forecast source publishes a PV90 estimate (pv_estimate90)")
            pv_forecast_minute_step = self.step_data_history(self.pv_forecast_minute, self.minutes_now, forward=True, cloud_factor=self.metric_cloud_coverage)
            pv_forecast_minute10_step = self.step_data_history(self.pv_forecast_minute10, self.minutes_now, forward=True, cloud_factor=min(self.metric_cloud_coverage + CLOUD_FACTOR_PV10, 1.0) if self.metric_cloud_coverage else None, flip=True)
            pv_forecast_minute90_step = self.step_data_history(self.pv_forecast_minute90, self.minutes_now, forward=True, cloud_factor=self.metric_cloud_coverage)

        # With a site import limit, re-plan the cars against this final house load forecast so cars plus house
        # stay under the limit in every slot - they were first planned against an earlier forecast (#5490)
        self.recap_car_slots_for_site_import(load_minutes_step)

        # Save step data for debug
        self.load_minutes_step = load_minutes_step
        self.load_minutes_step10 = load_minutes_step10
        self.load_minutes_step90 = load_minutes_step90
        self.pv_forecast_minute_step = pv_forecast_minute_step
        self.pv_forecast_minute10_step = pv_forecast_minute10_step
        self.pv_forecast_minute90_step = pv_forecast_minute90_step

        if publish:
            self.publish_clip_exposure(log=recompute)

        # Yesterday data
        if recompute and self.calculate_savings and publish:
            self.calculate_yesterday()
            self.calculate_history_days()

        # The car slots an export may cancel this cycle, which the detailed passes' export gate lets through
        # The export rate threshold is read once, so the slots and the buy-back price come from the same setting
        cancel_threshold = self.car_cancel_export_rate()
        cancel_slots = self.car_cancel_slots(threshold=cancel_threshold)
        self.car_cancel_keys = frozenset((slot.car_n, slot.index) for slot in cancel_slots)

        # Creation prediction object, with the table that lets its target exports cancel those slots (None with the switch off)
        car_slots_model = self.car_charging_slots_model()
        car_cancel = build_car_cancel_table(self, car_slots_model, cancel_slots, threshold=cancel_threshold)
        self.prediction = Prediction(self, pv_forecast_minute_step, pv_forecast_minute10_step, load_minutes_step, load_minutes_step10, pv_forecast_minute90_step, load_minutes_step90, car_charging_slots=car_slots_model, car_cancel=car_cancel)
        # The kernel spreads one batched fan-out across threads with the GIL released for the whole
        # call, so these are real cores - unlike a Python ThreadPool, which peaked at 1.15x on two
        # threads and then degraded below serial (perf/threadpool-prototype).
        self.prediction.batch_threads = resolve_batch_threads(self.get_arg("threads", "auto"), available_cpu_count())
        self.log("Prediction batch using {} kernel thread(s)".format(self.prediction.batch_threads))
        kernel_message, kernel_is_warning = kernel_status_summary(self.prediction)
        self.log("{}Prediction kernel: {}".format("Warn: " if kernel_is_warning else "", kernel_message))

        # Check if LoadML is active - it used to force the process pool off, which no longer exists;
        # the kernel's threads are C++ threads with no fork and no NumPy involvement
        load_ml_comp = self.components.get_component("load_ml") if self.components else None
        if load_ml_comp:
            self.log("LoadML is_calculating {}".format(load_ml_comp.is_calculating()))

        # Simulate current settings to get initial data
        metric, import_kwh_battery, import_kwh_house, export_kwh, soc_min, soc, soc_min_minute, battery_cycle, metric_keep, final_iboost, final_carbon_g = self.run_prediction(
            self.charge_limit, self.charge_window, self.export_window, self.export_limits, False, end_record=self.end_record
        )

        # Try different battery SoC's to get the best result
        if recompute:
            self.rate_best_cost_threshold_charge = None
            self.rate_best_cost_threshold_export = None

        if self.calculate_best and recompute:
            # Recomputing the plan
            self.log_option_best()

            preclip_new = self.optimise_best_windows_once(metric, metric_keep, debug_mode)

            # Plan comparison
            if charge_window_best_prev is not None and not debug_mode and self.plan_made_by_version != self.running_version:
                # An incumbent made by another version (typically restored after an upgrade) carries that code's
                # clip and prune decisions, while its pre-clip snapshot can tie with the new plan's - so comparing
                # would keep the old decisions in force. Always replace it.
                self.log("Previous plan was made by Predbat {}, now running {} - using new plan".format(self.plan_made_by_version or "(unknown version)", self.running_version))
            elif charge_window_best_prev is not None and not debug_mode and self.exports_in_blocked_slot(export_window_best_prev, export_limits_best_prev):
                # The new plan was built without these slots, so keeping the old one would export where it is now blocked (#3325)
                self.log("Previous plan exports where import is cheaper than export after losses - using new plan")
            else:
                plan_prev = None
                if charge_window_best_prev is not None:
                    plan_prev = (charge_limit_best_prev, charge_window_best_prev, export_window_best_prev, export_limits_best_prev)
                preclip_new = self.retain_best_plan(plan_prev, preclip_prev, preclip_new, debug_mode)

            # Carry the pre-clip snapshot of whichever plan we kept into the next cycle
            self.plan_preclip = preclip_new
            # Either way the plan in force was made, or kept, by the version running now
            self.plan_made_by_version = self.running_version
            # The plan now in force has been weighed with the bird-in-hand credit, so its one-off tie-break is spent
            self.io_confirmed_tiebreak = False
            # ...and a cancelled dispatch has had its one replan
            self.plan_replace_forced = False

        if self.calculate_best and recompute:
            selection_committed = True
            flexible_changed, load_minutes_step, load_minutes_step10, selected_load_adjust, selected_flexible = self.select_flexible_additional_loads(load_minutes_step, load_minutes_step10, pv_forecast_minute_step, pv_forecast_minute10_step)
            if flexible_changed:
                load_minutes_step90 = self.add_additional_load_to_step_data(load_minutes_step90, selected_load_adjust, allow_negative=True)
                self.recap_car_slots_for_site_import(load_minutes_step)
                cancel_threshold = self.car_cancel_export_rate()
                cancel_slots = self.car_cancel_slots(threshold=cancel_threshold)
                self.car_cancel_keys = frozenset((slot.car_n, slot.index) for slot in cancel_slots)
                car_slots_model = self.car_charging_slots_model()
                car_cancel = build_car_cancel_table(self, car_slots_model, cancel_slots, threshold=cancel_threshold)
                self.load_minutes_step = load_minutes_step
                self.load_minutes_step10 = load_minutes_step10
                self.load_minutes_step90 = load_minutes_step90
                self.prediction = Prediction(self, pv_forecast_minute_step, pv_forecast_minute10_step, load_minutes_step, load_minutes_step10, pv_forecast_minute90_step, load_minutes_step90, car_charging_slots=car_slots_model, car_cancel=car_cancel)
                self.prediction.batch_threads = resolve_batch_threads(self.get_arg("threads", "auto"), available_cpu_count())
            if flexible_changed:
                self.log("Re-optimising plan after flexible additional load selection")
                plan_prev = (self.charge_limit_best.copy(), clone_windows(self.charge_window_best), clone_windows(self.export_window_best), self.export_limits_best.copy())
                preclip_prev = self.plan_preclip
                self.initialise_best_plan_windows()
                metric, import_kwh_battery, import_kwh_house, export_kwh, soc_min, soc, soc_min_minute, battery_cycle, metric_keep, final_iboost, final_carbon_g = self.run_prediction(
                    self.charge_limit,
                    self.charge_window,
                    self.export_window,
                    self.export_limits,
                    False,
                    end_record=self.end_record,
                )
                preclip_new = self.optimise_best_windows_once(metric, metric_keep, debug_mode)
                self.plan_preclip = self.retain_best_plan(plan_prev, preclip_prev, preclip_new, debug_mode)
            if publish and selected_flexible:
                selection_committed = not self.update_pending and self.apply_flexible_additional_loads(selected_flexible)

            # The plan is valid only after the load-aware pass and selection commit have completed.
            self.log("Plan valid is now true after recompute was {}".format(self.plan_valid))
            if not self.update_pending and selection_committed:
                self.plan_valid = True
                if publish:
                    metrics().plan_valid.set(1)
            else:
                self.log("Plan is not valid as an update or flexible selection is pending, will re-compute on next run...")
                self.plan_valid = False
                if publish:
                    metrics().plan_valid.set(0)
            self.plan_last_updated = self.now_utc
            self.plan_last_updated_minutes = self.minutes_now

        # The runs from here on publish the plan, so they use the rates with saving sessions valued at their real reward (#2090)
        if publish:
            self.saving_display_begin()

        try:
            # Final simulation of base
            metric, import_kwh_battery, import_kwh_house, export_kwh, soc_min, soc, soc_min_minute, battery_cycle, metric_keep, final_iboost, final_carbon_g = self.run_prediction(
                self.charge_limit, self.charge_window, self.export_window, self.export_limits, False, save="base" if publish else None, end_record=self.end_record
            )
            # And base 10
            (
                metricb10,
                import_kwh_batteryb10,
                import_kwh_houseb10,
                export_kwhb10,
                soc_minb10,
                socb10,
                soc_min_minuteb10,
                battery_cycle10,
                metric_keep10,
                final_iboost10,
                final_carbon_g10,
            ) = self.run_prediction(
                self.charge_limit,
                self.charge_window,
                self.export_window,
                self.export_limits,
                True,
                save="base10" if publish else None,
                end_record=self.end_record,
            )

            if self.calculate_best:
                # Final simulation of best, do 10% and normal scenario
                (
                    best_metric10,
                    import_kwh_battery10,
                    import_kwh_house10,
                    export_kwh10,
                    soc_min10,
                    soc10,
                    soc_min_minute10,
                    battery_cycle10,
                    metric_keep10,
                    final_iboost10,
                    final_carbon_g10,
                ) = self.run_prediction(
                    self.charge_limit_best,
                    self.charge_window_best,
                    self.export_window_best,
                    self.export_limits_best,
                    True,
                    save="best10" if publish else None,
                    end_record=self.end_record,
                )
                # PV90 on the final plan too, so the plan table can show all three scenarios (#5871). Run before
                # the nominal run, which must stay last as it leaves the expected-case state behind
                if publish and self.pv_metric90_weight > 0:
                    self.run_prediction(
                        self.charge_limit_best,
                        self.charge_window_best,
                        self.export_window_best,
                        self.export_limits_best,
                        PV_SCENARIO_PV90,
                        save="best90",
                        end_record=self.end_record,
                    )
                elif publish:
                    self.predict_soc_best90 = {}
                    self.predict_metric_best90 = {}
                (
                    best_metric,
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
                ) = self.run_prediction(
                    self.charge_limit_best,
                    self.charge_window_best,
                    self.export_window_best,
                    self.export_limits_best,
                    False,
                    save="best" if publish else None,
                    end_record=self.end_record,
                )
                # round charge_limit_best (kWh) to 3 decimal places
                self.charge_limit_best = [dp3(elem) for elem in self.charge_limit_best]

                self.log(
                    "Best charging limit SoC's {}kWh, export {}kWh gives import battery {}kWh, house {}kWh, export {}kWh, metric {}{}, metric10 {}{}".format(
                        self.charge_limit_best, self.export_limits_best, dp2(import_kwh_battery), dp2(import_kwh_house), dp2(export_kwh), dp2(best_metric), curr, dp2(best_metric10), curr
                    )
                )

                # Publish charge and export window best
                if publish:
                    self.publish_charge_limit(self.charge_limit_best, self.charge_window_best, best=True, soc=self.predict_soc_best)
                    self.publish_export_limit(self.export_window_best, self.export_limits_best, best=True)
                    # Only when cancelling for export is on: the slots it cancels have just changed, and the fetch-time publish covers the rest
                    if self.car_cancel_enabled():
                        self.publish_car_plan(after_plan=True)

                    # Compute marginal energy cost matrix (what-if extra load scenarios)
                    self.calculate_marginal_costs()

                    # HTML data
                    text = self.short_textual_plan(soc_min, soc_min_minute, pv_forecast_minute_step, pv_forecast_minute10_step, load_minutes_step, load_minutes_step10, self.end_record)
                    text_lines = text.split("\n")
                    for line in text_lines:
                        self.log(line)
                    self.publish_html_plan(pv_forecast_minute_step, pv_forecast_minute10_step, load_minutes_step, load_minutes_step10, self.end_record, show_scenarios=True)

        finally:
            # And the planner's own rates are back in force for everything after publishing, even if publishing failed
            self.saving_display_end()

        # Record planning duration for SLO metrics
        self.plan_last_duration_seconds = time.time() - plan_start_time
        metrics().planning_duration_seconds.observe(self.plan_last_duration_seconds)
        self.log("Plan calculation took {:.2f} seconds".format(self.plan_last_duration_seconds))

        # The search and its publishing are over, so the memoised simulations are dead weight until the next plan builds a
        # new Prediction. Released here rather than by a caller so that every route into a plan - the cycle's own, the
        # recompute of an aged plan, compare and the annual run - gives the memory back
        self.prediction.release_caches()

        # Return if we recomputed or not
        return recompute

    def battery_value_rate(self, minute):
        """
        Forward value of one kWh left in the battery at the given absolute minute, in p/kWh

        The value is what it would cost to replace that energy: the cheapest import rate available
        from `minute` to the end of the forecast, grossed up by the charging losses. It is capped at
        the highest import rate (reduced by losses) so a flat tariff cannot value stored energy above
        what the grid would ever charge for it, and floored at the export arbitrage margin and at
        1p/kWh.

        The cap, the export recovery ratio and the export floor all read the base tariff (rate_max_base,
        rate_export_max_forward, rate_export_min_base), captured before saving sessions and overrides are
        layered on, and the replacement cost reads rate_min_forward, built before the sessions too. A
        session is a one-off event, not evidence about what the tariff charges for a kWh or pays for a
        surplus one, and letting one set any of these terms values stored energy wrongly - above what
        discharging it can realise, which the planner spends as profit by freeze charging every window up to
        end_record, or below it when a free session makes refilling look free. The base terms fall back to
        their whole-horizon equivalents when the base data is absent, so replaying an older debug file
        behaves as it did before.

        Note `rate_export_min` here is not the export rate - it is the export earnings less the
        replacement cost, so it only raises the value when exporting beats re-importing. It can
        never lower it, which is why a zero export rate does not reduce the credit.

        This is the single definition used by the planner's metric, the dashboard's value_per_kwh
        attributes and the savings report, so all three agree on what a stored kWh is worth.
        """
        rate_min_raw = self.rate_min_forward.get(minute, self.rate_min)
        rate_max = self.rate_max_base or self.rate_max
        rate_min = rate_min_raw / self.inverter_loss / self.battery_loss + self.metric_battery_cycle
        rate_min = max(min(rate_min, rate_max * self.inverter_loss * self.battery_loss - self.metric_battery_cycle), 0)

        # Replacement cost assumes the energy can always be redeployed. That holds while surplus can
        # be sold, but if export pays less than it cost to import then anything the house cannot use
        # is a partial loss, so the stored energy is worth less than replacement. Scale the value by
        # how much of the cheapest import price export would actually recover: full value when export
        # matches or beats it, down to metric_battery_value_export_scaling when export is worthless.
        # Setting that to 1.0 disables this entirely.
        if rate_min_raw > 0 and self.metric_battery_value_export_scaling < 1.0:
            # Forward-looking like rate_min_raw, so an export price that has already passed stops
            # counting once it has - a saving session ending in ten minutes says nothing about what
            # the energy still in the battery can be sold for over the rest of the plan.
            export_max = self.rate_export_max_forward.get(minute, 0.0) if self.rate_export_max_forward else self.rate_export_max
            recovery = min(max(export_max / rate_min_raw, 0.0), 1.0)
            rate_min *= self.metric_battery_value_export_scaling + (1.0 - self.metric_battery_value_export_scaling) * recovery

        # The export tariff's own minimum, before any saving/Axle session - rate_export_min is scanned with them in
        export_min = self.rate_export_min if self.rate_export_min_base is None else self.rate_export_min_base
        rate_export_min = export_min * self.inverter_loss * self.battery_loss_discharge - self.metric_battery_cycle - rate_min
        return max(rate_min, 1.0, rate_export_min)

    def compute_metric(self, end_record, soc, soc10, cost, cost10, final_iboost, final_iboost10, battery_cycle, metric_keep, final_carbon_g, import_kwh_battery, import_kwh_house, export_kwh, soc90=None, cost90=None, final_iboost90=0.0):
        """
        Compute the metric by blending the nominal, PV10 and PV90 scenarios

        cost90 is the switch for the PV90 term - when it is None the scenario was not simulated and
        its weight collapses into the nominal weight.
        """
        # Store simulated mid value
        metric = cost
        metric10 = cost10
        metric90 = cost90

        # Balancing payment to account for battery left over
        # ie. how much extra battery is worth to us in future, assume it's the same as low rate
        value_rate = self.battery_value_rate(self.minutes_now + end_record)
        battery_value = (soc * self.metric_battery_value_scaling + final_iboost * self.iboost_value_scaling) * value_rate
        battery_value10 = (soc10 * self.metric_battery_value_scaling + final_iboost10 * self.iboost_value_scaling) * value_rate
        metric -= battery_value
        metric10 -= battery_value10
        if metric90 is not None:
            battery_value90 = ((soc90 or 0) * self.metric_battery_value_scaling + final_iboost90 * self.iboost_value_scaling) * value_rate
            metric90 -= battery_value90

        # Signed weighted average across the simulated scenarios. Unlike the previous downside-only
        # clamp this lets a better-than-nominal scenario pull the metric down, which is what gives
        # PV90 a gradient at all - PV90 is nearly always cheaper than nominal.
        weight_nominal, weight10, weight90 = self.pv_scenario_weights(metric90 is not None)
        metric = weight_nominal * metric + weight10 * metric10 + weight90 * (metric90 if metric90 is not None else 0.0)

        # Carbon metric
        if self.carbon_enable:
            metric += (final_carbon_g / 1000) * self.carbon_metric

        # Self sufficiency metric
        metric += (import_kwh_house + import_kwh_battery) * self.metric_self_sufficiency

        # Adjustment for battery cycles metric
        metric += battery_cycle * self.metric_battery_cycle + metric_keep

        return dp4(metric), dp4(battery_value)

    def pv_scenario_weights(self, with_pv90):
        """
        The weights compute_metric() blends the nominal, PV10 and PV90 scenarios with, as (nominal, pv10, pv90)

        with_pv90 is whether the PV90 scenario was simulated: without it its weight collapses into the nominal
        weight. PV10 and PV90 are scaled down together if they add up to more than 1.
        """
        weight10 = self.pv_metric10_weight
        weight90 = self.pv_metric90_weight if with_pv90 else 0.0
        weight_total = weight10 + weight90
        if weight_total > 1.0:
            weight10 = weight10 / weight_total
            weight90 = weight90 / weight_total
        return 1.0 - weight10 - weight90, weight10, weight90

    def charge_soc_step(self):
        """
        Return the SoC step in kWh the charge optimiser moves by between candidate levels.

        This is best_soc_step, raised once soc_max / best_soc_step would exceed CHARGE_SOC_STEPS_MAX so a very large soc_max
        (a battery size estimate 1000x too large, #6454) cannot make every window try tens of thousands of levels. Any
        battery up to best_soc_step * CHARGE_SOC_STEPS_MAX (25 kWh at the default 0.25) is unchanged.
        """
        return max(self.best_soc_step, self.soc_max / CHARGE_SOC_STEPS_MAX)

    def optimise_charge_limit(self, window_n, record_charge_windows, charge_limit, charge_window, export_window, export_limits, all_n=None, end_record=None, freeze_only=False, allow_freeze=True):
        """
        Optimise a single charging window for best SoC
        """
        loop_soc = self.soc_max
        best_soc = self.soc_max
        best_soc_min = 0
        best_soc_min_minute = 0
        best_metric = 9999999
        best_metric_first = best_metric
        best_metric_plan = 9999999
        best_cost = 0
        best_import = 0
        best_soc_step = self.charge_soc_step()
        best_keep = 0
        best_cycle = 0
        best_carbon = 0
        all_max_soc = self.soc_max
        all_min_soc = 0
        try_charge_limit = list(charge_limit)
        resultmid = {}
        result10 = {}
        result90 = {}
        run_pv90 = self.pv_metric90_weight > 0

        if not self.set_charge_freeze:
            allow_freeze = False

        # set_charge_freeze_only forbids charging the battery from the grid, so the only candidates
        # left are off and - when freeze is enabled - a freeze at the reserve. This is the charge
        # side equivalent of optimise_export restricting loop_options under set_export_freeze_only.
        charge_freeze_only = self.set_charge_freeze_only

        if all_n:
            window_n = all_n[0]

        # The running charge's target is fixed for the whole planner run (calculate_plan); only whether this window is it varies
        keep_charge_target = None
        if not all_n and self.charge_keep_target is not None and charge_window[window_n]["start"] <= self.minutes_now < charge_window[window_n]["end"]:
            keep_charge_target = self.charge_keep_target

        min_improvement_scaled = self.metric_min_improvement
        if not all_n:
            start = charge_window[window_n]["start"]
            end = charge_window[window_n]["end"]
            window_size = end - start
            if window_size <= self.plan_interval_minutes:
                best_soc_step = best_soc_step * 2
            min_improvement_scaled = self.metric_min_improvement * window_size / float(self.plan_interval_minutes)

        # Start the loop at the max soc setting
        if self.best_soc_max > 0:
            loop_soc = min(loop_soc, self.best_soc_max)

        # Create min/max SoC to avoid simulating SoC that are not going have any impact
        # Can't do this for anything but a single window as the winder SoC impact isn't known
        if not all_n and not freeze_only and not charge_freeze_only:
            hans = []
            all_max_soc = 0
            all_min_soc = self.soc_max
            hans.append(self.launch_run_prediction_charge_min_max(loop_soc, window_n, charge_limit, charge_window, export_window, export_limits, PV_SCENARIO_NOMINAL, all_n, end_record))
            hans.append(self.launch_run_prediction_charge_min_max(loop_soc, window_n, charge_limit, charge_window, export_window, export_limits, PV_SCENARIO_PV10, all_n, end_record))
            hans.append(self.launch_run_prediction_charge_min_max(best_soc_min, window_n, charge_limit, charge_window, export_window, export_limits, PV_SCENARIO_NOMINAL, all_n, end_record))
            hans.append(self.launch_run_prediction_charge_min_max(best_soc_min, window_n, charge_limit, charge_window, export_window, export_limits, PV_SCENARIO_PV10, all_n, end_record))
            # These two candidates (full-charge loop_soc and best_soc_min) are pre-simulated here and
            # never re-launched by the results/results10/results90 block below (they are excluded there
            # by the `if try_soc not in resultmid` gate), so they must get a pv90 result of their own
            # here too - otherwise they are scored with cost90=None while every other candidate in the
            # same ranking loop gets the three-scenario blend, systematically advantaging these two
            # extreme candidates (see task-7 fix round 1, Finding 2).
            #
            # These two extra launches also feed the same `hans` loop that computes all_min_soc/
            # all_max_soc below, so at run_pv90 the SoC-pruning envelope is built from three scenarios
            # instead of two. This only ever widens the envelope (min/max over a superset can only move
            # outward or stay put, never inward), so it can only relax the pruning below, never discard
            # a candidate that would otherwise have been tried - it cannot silently drop a viable SoC.
            if run_pv90:
                hans.append(self.launch_run_prediction_charge_min_max(loop_soc, window_n, charge_limit, charge_window, export_window, export_limits, PV_SCENARIO_PV90, all_n, end_record))
                hans.append(self.launch_run_prediction_charge_min_max(best_soc_min, window_n, charge_limit, charge_window, export_window, export_limits, PV_SCENARIO_PV90, all_n, end_record))
            id = 0
            for han in hans:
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
                    min_soc,
                    max_soc,
                ) = han.get()
                all_min_soc = min(all_min_soc, min_soc)
                all_max_soc = max(all_max_soc, max_soc)
                if id == 0:
                    resultmid[loop_soc] = [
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
                    ]
                elif id == 1:
                    result10[loop_soc] = [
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
                    ]
                elif id == 2:
                    resultmid[best_soc_min] = [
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
                    ]
                elif id == 3:
                    result10[best_soc_min] = [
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
                    ]
                elif id == 4:
                    result90[loop_soc] = [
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
                    ]
                elif id == 5:
                    result90[best_soc_min] = [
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
                    ]
                id += 1

        # Assemble list of SoC's to try - starting from a full charge, unless grid charging is
        # forbidden in which case best_soc_min_setting below becomes the first (baseline) candidate
        try_socs = [] if charge_freeze_only else [loop_soc]
        loop_step = max(best_soc_step, 0.1)
        best_soc_min_setting = self.best_soc_min
        if best_soc_min_setting > 0:
            best_soc_min_setting = max(self.reserve, best_soc_min_setting)

        while loop_soc > self.reserve and not freeze_only and not charge_freeze_only:
            skip = False
            try_soc = max(best_soc_min, loop_soc)
            try_soc = dp2(min(try_soc, self.soc_max))
            if try_soc > (all_max_soc + loop_step):
                skip = True
            if (try_soc > self.reserve) and (try_soc > self.best_soc_min) and (try_soc < (all_min_soc - loop_step)):
                skip = True
            # Keep those we already simulated
            if try_soc in resultmid:
                skip = False
            # Keep the current setting if different from the selected ones
            if not all_n and try_soc == charge_limit[window_n]:
                skip = False
            # All to the list
            if not skip and (try_soc not in try_socs) and (try_soc != self.reserve):
                try_socs.append(dp2(try_soc))
            loop_soc -= loop_step

        if freeze_only:
            try_socs = [charge_limit[window_n]]
            if allow_freeze and self.reserve not in try_socs:
                try_socs.append(self.reserve)
        else:
            # Give priority to off to avoid spurious charge freezes
            if best_soc_min_setting not in try_socs:
                try_socs.append(best_soc_min_setting)
            if allow_freeze and (self.reserve not in try_socs):
                try_socs.append(self.reserve)
            if not allow_freeze and (self.reserve in try_socs):
                try_socs.remove(self.reserve)

        if charge_freeze_only:
            # Grid charging is forbidden, so the window has exactly two permitted outcomes: off, and
            # a freeze at the reserve. Build them rather than filter the candidates assembled above,
            # because those can be forbidden in two different ways - best_soc_min_setting is
            # max(reserve, best_soc_min) and so is a real charge target whenever best_soc_min is
            # above the reserve, and the freeze_only branch seeds the list with the window's existing
            # limit, which a plan built before the switch was turned on can leave as a grid charge.
            # Filtering those out alone would leave the freeze as the only candidate whenever
            # best_soc_min is set, making the search a foregone conclusion. Off goes first to keep
            # the priority the branches above give it.
            try_socs = [0.0]
            if allow_freeze and self.reserve not in try_socs:
                try_socs.append(self.reserve)

        # Run the simulations in parallel
        results = []
        results10 = []
        results90 = []
        for try_soc in try_socs:
            if try_soc not in resultmid:
                hanres = self.launch_run_prediction_charge(try_soc, window_n, charge_limit, charge_window, export_window, export_limits, PV_SCENARIO_NOMINAL, all_n, end_record)
                results.append(hanres)
                hanres10 = self.launch_run_prediction_charge(try_soc, window_n, charge_limit, charge_window, export_window, export_limits, PV_SCENARIO_PV10, all_n, end_record)
                results10.append(hanres10)
                if run_pv90:
                    results90.append(self.launch_run_prediction_charge(try_soc, window_n, charge_limit, charge_window, export_window, export_limits, PV_SCENARIO_PV90, all_n, end_record))

        # Get results from sims if we simulated them
        for try_soc in try_socs:
            if try_soc not in resultmid:
                hanres = results.pop(0)
                hanres10 = results10.pop(0)
                resultmid[try_soc] = hanres.get()
                result10[try_soc] = hanres10.get()
                if run_pv90:
                    result90[try_soc] = results90.pop(0).get()

        window_results = {}
        # Now we have all the results, we can pick the best SoC
        # Note the first result is full charge, so metric min improvement will work against that
        first = True
        for try_soc in try_socs:
            window = charge_window[window_n]

            # Store try value into the window, either all or just this one
            if all_n:
                for window_id in all_n:
                    try_charge_limit[window_id] = try_soc
            else:
                try_charge_limit[window_n] = try_soc

            # Simulate with medium PV
            cost, import_kwh_battery, import_kwh_house, export_kwh, soc_min, soc, soc_min_minute, battery_cycle, metric_keep, final_iboost, final_carbon_g = resultmid[try_soc]
            cost10, import_kwh_battery10, import_kwh_house10, export_kwh10, soc_min10, soc10, soc_min_minute10, battery_cycle10, metric_keep10, final_iboost10, final_carbon_g10 = result10[try_soc]
            soc90 = None
            cost90 = None
            final_iboost90 = 0.0
            if try_soc in result90:
                cost90, _, _, _, _, soc90, _, _, _, final_iboost90, _ = result90[try_soc]

            # Compute the metric from simulation results
            metric, battery_value = self.compute_metric(
                end_record, soc, soc10, cost, cost10, final_iboost, final_iboost10, battery_cycle, metric_keep, final_carbon_g, import_kwh_battery, import_kwh_house, export_kwh, soc90=soc90, cost90=cost90, final_iboost90=final_iboost90
            )

            # Keep the unadjusted metric: the adjustments below are ranking hints for this function only, so a
            # caller checking whether the plan actually improved has to compare on this instead
            metric_plan = metric

            # Metric adjustment based on current charge limit when inside the window
            # to try to avoid constant small changes to SoC target by forcing to keep the current % during a charge period
            # if changing it has little impact - the same weighting a running export gets
            if keep_charge_target is not None and keep_charge_target == calc_percent_limit(try_soc, self.soc_max):
                metric -= max(0.5, self.metric_min_improvement)

            if try_soc == best_soc_min_setting:
                # Minor weighting to 0%
                metric -= 0.003
            elif try_soc == self.soc_max:
                # Minor weighting to 100%
                metric -= 0.002
            elif self.set_charge_freeze and try_soc == self.reserve:
                # Minor weighting to freeze
                metric -= 0.001

            # Round metric to 4 DP
            metric = dp4(metric)

            if self.debug_enable:
                self.log(
                    "Sim: SoC {} soc_min {} @ {} window {} metric {} cost {} cost10 {} soc {} soc10 {} final_iboost {} final_iboost10 {} final_carbon_g {} metric_keep {} cycle {} carbon {} import {} export {} battery_value {}".format(
                        try_soc,
                        dp1(soc_min),
                        self.time_abs_str(soc_min_minute),
                        window_n,
                        dp2(metric),
                        dp2(cost),
                        dp2(cost10),
                        dp1(soc),
                        dp1(soc10),
                        dp2(final_iboost),
                        dp2(final_iboost10),
                        dp0(final_carbon_g),
                        dp2(metric_keep),
                        dp2(battery_cycle),
                        dp0(final_carbon_g),
                        dp2(import_kwh_battery + import_kwh_house),
                        dp2(export_kwh),
                        dp2(battery_value),
                    )
                )

            window_results[try_soc] = metric

            # Only select the lower SoC if it makes a notable improvement has defined by min_improvement (divided in M windows)
            # and it doesn't fall below the soc_keep threshold
            if (metric + min_improvement_scaled) <= best_metric_first and metric <= best_metric:
                best_metric = metric
                best_metric_plan = metric_plan
                best_soc = try_soc
                best_cost = cost
                best_soc_min = soc_min
                best_soc_min_minute = soc_min_minute
                best_keep = metric_keep
                best_cycle = battery_cycle
                best_carbon = final_carbon_g
                best_import = import_kwh_battery + import_kwh_house

            if first:
                best_metric_first = metric
                first = False

        # Add margin last
        best_soc = min(best_soc, self.soc_max)

        if self.debug_enable:
            if not all_n:
                self.log(
                    "Try optimising charge window(s)    {}: {} - {} price {} cost {} metric {} keep {} cycle {} carbon {} import {} export {} selected {} was {} results {}".format(
                        window_n,
                        self.time_abs_str(window["start"]),
                        self.time_abs_str(window["end"]),
                        charge_window[window_n]["average"],
                        dp4(best_cost),
                        dp4(best_metric),
                        dp4(best_keep),
                        dp4(best_cycle),
                        dp0(best_carbon),
                        dp4(import_kwh_battery + import_kwh_house),
                        dp4(export_kwh),
                        best_soc,
                        charge_limit[window_n],
                        window_results,
                    )
                )
            else:
                self.log(
                    "Try optimising charge window(s)    {}: price {} cost {} metric {} keep {} cycle {} carbon {} import {} selected {} was {} results {}".format(
                        all_n,
                        charge_window[window_n]["average"],
                        dp2(best_cost),
                        dp2(best_metric),
                        dp2(best_keep),
                        dp2(best_cycle),
                        dp0(best_carbon),
                        dp0(best_import),
                        best_soc,
                        charge_limit[window_n],
                        window_results,
                    )
                )
        return best_soc, best_metric, best_cost, best_soc_min, best_soc_min_minute, best_keep, best_cycle, best_carbon, best_import, best_metric_plan

    def export_gate_metric(self, end_record, cost, soc, final_iboost, battery_cycle, final_carbon_g, import_kwh_battery, import_kwh_house, export_kwh):
        """The metric an export has to improve in the central forecast to be selected, from one nominal simulation.

        This is the plan metric in the nominal scenario alone - cost, less the value of what is left in the battery,
        plus carbon, battery cycles and self sufficiency - without metric_keep. A low-power or freeze export can lower
        the best_soc_keep penalty just by holding the battery up while the house imports earlier, which saves nothing
        (#2984), so keep is left out.
        """
        metric, _ = self.compute_metric(end_record, soc, soc, cost, cost, final_iboost, final_iboost, battery_cycle, 0.0, final_carbon_g, import_kwh_battery, import_kwh_house, export_kwh)
        return metric

    def export_gate_share(self, export_limit, start, end, all_n=None):
        """The improvement on the nominal metric (export_gate_metric) an export option must make over not exporting.

        metric_min_improvement_export per plan interval of the option's window, scaled by its export power, or
        per window when windows are optimised together (all_n); the flat freeze threshold for a freeze.
        """
        if export_mode_of(export_limit) == EXPORT_MODE_FREEZE:
            return self.metric_min_improvement_export_freeze
        if all_n:
            return self.metric_min_improvement_export * export_power_of(export_limit) * len(all_n)
        return self.metric_min_improvement_export * (end - start) * export_power_of(export_limit) / float(self.plan_interval_minutes)

    def export_setting_fails_gate(self, window_n, export_limit, start, end_record):
        """True when a held export setting in window_n no longer earns its gate share over turning the window off.

        optimise_export never selects such a setting, but the detailed and plan passes keep what the plan already
        holds unless the new choice scores better on the blended metric. An export the levels pass seeded, which pays
        only in the PV10 or PV90 scenario, would then be put back every time optimise_export turned it off (#5969).
        The passes ask this before reverting, so that an export failing the gate is let go.

        An export the inverter is running is never failed here: stopping it part way is the flapping the
        in-progress commitment in optimise_export prevents (#4402). Simulates the nominal scenario twice, with the
        setting and with the window off, on copies of the plan.
        """
        mode = export_mode_of(export_limit)
        if mode == EXPORT_MODE_IDLE:
            return False
        end = self.export_window_best[window_n]["end"]
        if mode == EXPORT_MODE_TARGET and self.isExporting and start <= self.minutes_now < end:
            return False
        export_window = clone_windows(self.export_window_best)
        set_window_start(export_window[window_n], start)
        held_limits = self.export_limits_best.copy()
        held_limits[window_n] = export_limit
        off_limits = self.export_limits_best.copy()
        off_limits[window_n] = pack_export_limit(EXPORT_MODE_IDLE)
        handle_held = self.launch_run_prediction_single(self.charge_limit_best, self.charge_window_best, export_window, held_limits, PV_SCENARIO_NOMINAL, end_record)
        handle_off = self.launch_run_prediction_single(self.charge_limit_best, self.charge_window_best, export_window, off_limits, PV_SCENARIO_NOMINAL, end_record)
        gates = []
        for handle in (handle_held, handle_off):
            cost, import_kwh_battery, import_kwh_house, export_kwh, _, soc, _, battery_cycle, _, final_iboost, final_carbon_g = handle.get()
            gates.append(self.export_gate_metric(end_record, cost, soc, final_iboost, battery_cycle, final_carbon_g, import_kwh_battery, import_kwh_house, export_kwh))
        return gates[0] + self.export_gate_share(export_limit, start, end) > gates[1]

    def export_threshold_penalty(self, export_limit, start, end, all_n=None):
        """The share of the export threshold an export window has to earn, in pence.

        A forced export is charged metric_min_improvement_export per plan interval of export still to come (from
        now - minutes already exported are spent), scaled by its export power, so every 5 minutes of it has to earn
        its share. A freeze carries the flat freeze threshold and idle carries nothing. Windows optimised together
        (all_n) are charged per window, as optimise_export's threshold always has been.

        An export the inverter is running carries nothing either, so the second pass cannot cancel it part way on
        the threshold alone - only a real metric gain stops it, as the in-progress commitment (#4402) requires.
        """
        mode = export_mode_of(export_limit)
        if mode == EXPORT_MODE_IDLE:
            return 0.0
        if mode == EXPORT_MODE_TARGET and self.isExporting and start <= self.minutes_now < end:
            return 0.0
        if mode == EXPORT_MODE_FREEZE:
            return self.metric_min_improvement_export_freeze
        if all_n:
            return self.metric_min_improvement_export * export_power_of(export_limit) * len(all_n)
        minutes = max(end - max(start, self.minutes_now), 0)
        return self.metric_min_improvement_export * minutes * export_power_of(export_limit) / float(self.plan_interval_minutes)

    def export_running_in(self, window):
        """Whether the inverter is exporting now inside this window - an export in progress, which a minimum length never cuts."""
        return bool(self.isExporting) and window["start"] <= self.minutes_now < window["end"]

    def drop_short_exports(self):
        """Turn off any target export with less than min_export_minutes ahead of it, except one already running (GH#6434).

        optimise_export never tries one, but the levels pass enables whole windows and the swap pass moves and
        shortens exports after it, so the final plan is checked once here. Only acts on a fleet whose minimum is
        above the 5 minute step, so every other inverter's plan is unchanged. Returns how many windows were turned off.
        """
        if self.min_export_minutes <= 5:
            return 0
        dropped = 0
        for window_n, window in enumerate(self.export_window_best):
            limit = self.export_limits_best[window_n]
            if export_mode_of(limit) != EXPORT_MODE_TARGET:
                continue
            remaining = window["end"] - max(window["start"], self.minutes_now)
            if 0 < remaining < self.min_export_minutes and not self.export_running_in(window):
                self.export_limits_best[window_n] = pack_export_limit(EXPORT_MODE_IDLE)
                dropped += 1
                self.log("Info: Export window {} - {} has {} minutes left, under the {} minute minimum - turned off".format(self.time_abs_str(window["start"]), self.time_abs_str(window["end"]), remaining, self.min_export_minutes))
        return dropped

    def optimise_export(self, window_n, record_charge_windows, try_charge_limit, charge_window, export_window, export_limit, all_n=None, end_record=None, freeze_only=False, allow_freeze=True):
        """
        Optimise a single export window for best export %
        """
        # No option beating the baseline means "do not export in this window", which is an idle
        # instruction - not False. It used to be returned as a bare False and compared numerically,
        # where it read as 0: a full discharge, the opposite of the intent.
        best_export = pack_export_limit(EXPORT_MODE_IDLE)
        best_metric = 9999999
        best_score = 9999999
        best_metric_plan = 9999999
        off_metric = 9999999
        off_gate = 9999999
        best_cost = 0
        best_soc_min = 0
        best_soc_min_minute = 0
        best_keep = 0
        best_cycle = 0
        best_import = 0
        best_carbon = 0
        this_export_limit = pack_export_limit(EXPORT_MODE_IDLE)
        window = export_window[window_n]
        # A shallow copy is enough: nothing here writes to a window dict, and the one write that does
        # happen downstream - the trial start - is applied copy-on-write by _prepare_export, which
        # takes its own list and replaces that single window with dict(window, start=start). The list
        # is still copied so a caller cannot reorder it underneath a batch that has not flushed yet.
        # Deep-copying every window dict on entry was the largest block of copying in a plan.
        try_export_window = list(export_window)
        try_export = list(export_limit)
        best_start = window["start"]
        best_size = window["end"] - best_start
        export_step = 5
        export_step_large = 15

        if not self.set_export_freeze:
            allow_freeze = False

        # The rungs this window is tried at, as (mode, power) rather than a list of floats mixing
        # the two: EXPORT_MODE_IDLE and EXPORT_MODE_FREEZE are complete instructions carrying no
        # power level, while a target rung is only half of one - its SoC comes from the clamp
        # below. Written as bare floats these read as one ladder of six comparable options, which
        # is what made "is this a low power export?" get asked as "does it have a fraction?".
        if allow_freeze and (freeze_only or self.set_export_freeze_only):
            loop_options = [(EXPORT_MODE_IDLE, FULL_EXPORT_POWER), (EXPORT_MODE_FREEZE, FULL_EXPORT_POWER)]
        elif allow_freeze and not self.set_export_freeze_only:
            # If we support freeze, try a freeze option which will hold at any SoC level below this
            loop_options = [(EXPORT_MODE_IDLE, FULL_EXPORT_POWER), (EXPORT_MODE_FREEZE, FULL_EXPORT_POWER), (EXPORT_MODE_TARGET, FULL_EXPORT_POWER)]
            if self.set_export_low_power:
                loop_options.extend([(EXPORT_MODE_TARGET, power) for power in LOW_EXPORT_POWER_LEVELS])
        else:
            loop_options = [(EXPORT_MODE_IDLE, FULL_EXPORT_POWER), (EXPORT_MODE_TARGET, FULL_EXPORT_POWER)]
            if self.set_export_low_power:
                loop_options.extend([(EXPORT_MODE_TARGET, power) for power in LOW_EXPORT_POWER_LEVELS])

        # Collect all options
        results = []
        results10 = []
        results90 = []
        run_pv90 = self.pv_metric90_weight > 0
        try_options = []
        for loop_mode, loop_power in loop_options:
            # Loop on window size
            # Minimum export window size: 5 minutes, or longer when the fleet cannot act on one that short (a Powerwall
            # needs 10, GH#6434). Idle and freeze keep 5 so a window under the minimum is still tried off.
            min_export_length = self.min_export_minutes if loop_mode == EXPORT_MODE_TARGET else 5
            loop_start = window["end"] - min_export_length
            while loop_start >= window["start"]:
                start = loop_start

                # Move the loop start back to full size
                current_len = window["end"] - start
                if current_len >= 120 and (current_len % export_step_large) == 0:
                    # Large window, step back by 15 minutes
                    loop_start -= export_step_large
                else:
                    loop_start -= export_step

                # Can't optimise all window start slot
                if all_n and (start != window["start"]):
                    continue

                # A new export also needs the minimum still ahead of it: one decided in a window's last minutes
                # would run for only what is left. An export already running keeps its window (GH#6434).
                if loop_mode == EXPORT_MODE_TARGET and min_export_length > 5 and (window["end"] - max(start, self.minutes_now)) < min_export_length and not self.export_running_in(window):
                    continue

                # Don't allow slow export for small windows
                if loop_power < FULL_EXPORT_POWER and (try_export_window[window_n]["end"] - start) < 15:
                    continue

                # Don't optimise start of disabled windows or freeze only windows, just for export ones
                if loop_mode != EXPORT_MODE_TARGET and (start != window["start"]):
                    continue

                # Never go below the minimum level. Only a target rung carries a SoC to clamp - the
                # modes are whole instructions and pack_export_limit ignores the target for them.
                this_export_limit = pack_export_limit(loop_mode, calc_percent_limit(self.best_soc_min, self.soc_max), loop_power)
                try_options.append([start, this_export_limit])

                results.append(self.launch_run_prediction_export(this_export_limit, start, window_n, try_charge_limit, charge_window, try_export_window, try_export, PV_SCENARIO_NOMINAL, all_n, end_record))
                results10.append(self.launch_run_prediction_export(this_export_limit, start, window_n, try_charge_limit, charge_window, try_export_window, try_export, PV_SCENARIO_PV10, all_n, end_record))
                if run_pv90:
                    results90.append(self.launch_run_prediction_export(this_export_limit, start, window_n, try_charge_limit, charge_window, try_export_window, try_export, PV_SCENARIO_PV90, all_n, end_record))

        # Get results from sims
        try_results = []
        for try_option in try_options:
            hanres = results.pop(0)
            hanres10 = results10.pop(0)
            result = hanres.get()
            result10 = hanres10.get()
            result90 = results90.pop(0).get() if run_pv90 else None
            try_results.append(try_option + [result, result10, result90])

        window_results = {}
        for try_option in try_results:
            start, this_export_limit, hanres, hanres10, hanres90 = try_option

            # Simulate with medium PV
            cost, import_kwh_battery, import_kwh_house, export_kwh, soc_min, soc, soc_min_minute, battery_cycle, metric_keep, final_iboost, final_carbon_g = hanres
            (
                cost10,
                import_kwh_battery10,
                import_kwh_house10,
                export_kwh10,
                soc_min10,
                soc10,
                soc_min_minute10,
                battery_cycle10,
                metric_keep10,
                final_iboost10,
                final_carbon_g10,
            ) = hanres10
            soc90 = None
            cost90 = None
            final_iboost90 = 0.0
            if hanres90 is not None:
                cost90, _, _, _, _, soc90, _, _, _, final_iboost90, _ = hanres90

            # Compute the metric from simulation results
            metric, battery_value = self.compute_metric(
                end_record, soc, soc10, cost, cost10, final_iboost, final_iboost10, battery_cycle, metric_keep, final_carbon_g, import_kwh_battery, import_kwh_house, export_kwh, soc90=soc90, cost90=cost90, final_iboost90=final_iboost90
            )

            # Keep the unadjusted metric: the adjustments below are ranking hints for this function only, so a
            # caller checking whether the plan actually improved has to compare on this instead
            metric_plan = metric

            if export_mode_of(this_export_limit) == EXPORT_MODE_IDLE:
                # Minor weighting to off
                metric -= 0.002
            elif export_limit_is_full_discharge(this_export_limit):
                # Minor weighting to 0%
                metric -= 0.001

            # Adjust to try to keep existing windows
            keep_export = False
            if window_n < 2 and export_mode_of(this_export_limit) == EXPORT_MODE_TARGET and self.export_window and self.isExporting:
                pwindow = export_window[window_n]
                dwindow = self.export_window[0]
                if self.minutes_now >= pwindow["start"] and self.minutes_now < pwindow["end"] and ((self.minutes_now >= dwindow["start"] and self.minutes_now < dwindow["end"]) or (dwindow["end"] == pwindow["start"])):
                    # Only reward an option that actually covers the current minute. The option start is varied
                    # during optimisation, so a future-starting option is not the in-progress export and must
                    # receive neither the metric bonus nor the cost-gate commitment - giving both options the
                    # same bonus cancels it out and lets "stop now, restart later in this window" win, which is
                    # the export flapping this commitment exists to prevent.
                    if start <= self.minutes_now:
                        metric -= max(0.5, self.metric_min_improvement_export)
                        keep_export = True

            # Round metric to 4 DP
            metric = dp4(metric)

            if self.debug_enable:
                self.log(
                    "Sim: Export {} window {} start {} end {}, import {} export {} min_soc {} @ {} soc {} soc10 {} cost {} cost10 {} metric {} cycle {} iboost {} iboost10 {} carbon {} keep {} battery_value {} end_record {}".format(
                        this_export_limit,
                        window_n,
                        self.time_abs_str(start),
                        self.time_abs_str(try_export_window[window_n]["end"]),
                        dp2(import_kwh_battery + import_kwh_house),
                        dp2(export_kwh),
                        dp1(soc_min),
                        self.time_abs_str(soc_min_minute),
                        dp1(soc),
                        dp1(soc10),
                        dp2(cost),
                        dp2(cost10),
                        dp2(metric),
                        dp2(battery_cycle * self.metric_battery_cycle),
                        dp2(final_iboost),
                        dp2(final_iboost10),
                        dp0(final_carbon_g),
                        dp2(metric_keep),
                        dp2(battery_value),
                        end_record,
                    )
                )

            window_size = try_export_window[window_n]["end"] - start
            window_key = str(this_export_limit) + "_" + str(window_size)
            window_results[window_key] = [metric, cost]

            # The improvement the export must make on the nominal metric to be selected
            min_improvement_scaled = self.export_gate_share(this_export_limit, start, try_export_window[window_n]["end"], all_n)
            gate = self.export_gate_metric(end_record, cost, soc, final_iboost, battery_cycle, final_carbon_g, import_kwh_battery, import_kwh_house, export_kwh)

            # When already exporting within this window keep the export going across planning cycles by
            # relaxing the gate (not just the metric above). This only sustains an in-progress forced
            # export (it never opens a new one) so it cannot reintroduce the metric_keep gaming of issue #2984.
            # It prevents export oscillation on near-flat multi-slot price peaks where exporting now versus
            # holding and exporting the adjacent equal-priced slot is otherwise a cost coin-toss each cycle.
            if keep_export:
                min_improvement_scaled = min(min_improvement_scaled, -max(0.5, self.metric_min_improvement_export))

            # Rank on the metric plus the option's share of the threshold, so every 5 minutes of export has to earn
            # its share: a step that earns less is only kept when the steps beyond it more than repay it. An export
            # already under way carries no share, as stopping it part way is the flapping the commitment prevents.
            score = metric + (0.0 if keep_export else self.export_threshold_penalty(this_export_limit, start, try_export_window[window_n]["end"], all_n))

            # Rank on the blended metric, but only select an export that also earns its share in the central forecast:
            # an export that pays only in the PV10 or PV90 scenario is a bet the central forecast says loses (#5969),
            # and one that only lowers metric_keep saves nothing (#2984)
            if (score <= off_metric) and (score <= best_score) and ((gate + min_improvement_scaled) <= off_gate):
                best_score = score
                best_metric = metric
                best_metric_plan = metric_plan
                best_export = this_export_limit
                best_cost = cost
                best_soc_min = soc_min
                best_soc_min_minute = soc_min_minute
                best_start = start
                best_size = window_size
                best_keep = metric_keep
                best_cycle = battery_cycle
                best_carbon = final_carbon_g
                best_import = import_kwh_battery + import_kwh_house

            # Store the metric and gate metric for export off
            if off_metric == 9999999:
                off_metric = metric
                off_gate = gate

        if self.debug_enable:
            if not all_n:
                self.log(
                    "Try optimising export window(s) {}: {} - {} price {} cost {} metric {} carbon {} import {} keep {} selected {}% size {} was {}% results {}".format(
                        window_n,
                        self.time_abs_str(window["start"]),
                        self.time_abs_str(window["end"]),
                        window["average"],
                        dp2(best_cost),
                        dp2(best_metric),
                        dp2(best_carbon),
                        dp2(best_import),
                        dp2(best_keep),
                        best_export,
                        best_size,
                        export_limit[window_n],
                        window_results,
                    )
                )
            else:
                self.log(
                    "Try optimising export window(s) {} price {} selected {}% size {} cost {} metric {} carbon {} import {} keep {} results {}".format(
                        all_n,
                        window["average"],
                        best_export,
                        best_size,
                        dp2(best_cost),
                        dp2(best_metric),
                        dp2(best_carbon),
                        dp2(best_import),
                        dp2(best_keep),
                        window_results,
                    )
                )

        return best_export, best_start, best_metric, best_cost, best_soc_min, best_soc_min_minute, best_keep, best_cycle, best_carbon, best_import, best_metric_plan

    def window_sort_func_start(self, window):
        """
        Helper sort index function
        """
        return float(window["start"])

    def sort_window_by_time(self, windows):
        """
        Sort windows in start time order, return a new list of windows
        """
        window_sorted = clone_windows(windows)
        window_sorted.sort(key=self.window_sort_func_start)
        return window_sorted

    def _io_run_starts(self, windows):
        """
        Map each io_adjusted (Octopus Intelligent) window start to the start minute of its
        contiguous IOG run.

        A run is a maximal sequence of io_adjusted windows that are contiguous in time
        (each window's start equal to the previous window's end). A firm window or a time
        gap breaks the run. Firm windows are not included in the result. Input windows may
        arrive in any order.
        """
        io_windows = sorted((w for w in windows if self.io_adjusted.get(w["start"], False)), key=lambda w: w["start"])
        run_starts = {}
        run_start = None
        prev_end = None
        for window in io_windows:
            start = window["start"]
            if run_start is None or start != prev_end:
                run_start = start
            run_starts[start] = run_start
            prev_end = window["end"]
        return run_starts

    def _io_rate_adjustment(self, window_start, run_start):
        """
        Return the signed rate adjustment (pence) for an io_adjusted window.

        Earliest slots in the run are discounted (negative) so they rank below equally-priced
        firm slots and are filled first; latest slots are penalised (positive) so distant IOG
        slots are not relied upon. The discount is only applied to imminent slots (starting
        within IO_ADJUST_DISCOUNT_HORIZON_HOURS of now); the penalty side always applies.
        """
        hours_in = (window_start - run_start) / 60.0
        hours_ahead = max(window_start - self.minutes_now, 0) / 60.0
        gradient = (hours_in - IO_ADJUST_PIVOT_HOURS) * IO_ADJUST_SLOPE
        gradient = max(-IO_ADJUST_MAX_DISCOUNT, min(IO_ADJUST_MAX_PENALTY, gradient))
        if hours_ahead > IO_ADJUST_DISCOUNT_HORIZON_HOURS:
            # Distant period: suppress the discount but keep any penalty
            gradient = max(gradient, 0.0)
        return gradient

    def sort_window_by_price_combined(self, charge_windows, export_windows, calculate_import_low_export=False, calculate_export_high_import=False):
        """
        Sort windows into price sets
        """
        window_sort = []
        window_links = {}
        price_set = []
        price_links = {}

        pv_forecast_minute_step = self.prediction.pv_forecast_minute_step

        # Add charge windows
        charge_io_run_starts = self._io_run_starts(charge_windows)
        if self.calculate_best_charge:
            id = 0
            for window in charge_windows:
                # Account for losses in average rate as it makes import higher
                average = window["average"] / self.inverter_loss / self.battery_loss + self.metric_battery_cycle
                if self.carbon_enable:
                    carbon_intensity = self.carbon_intensity.get(max(window["start"] - self.minutes_now, 0), 0)
                    average += dp1(carbon_intensity * self.carbon_metric / 1000.0)
                if window["start"] in charge_io_run_starts:
                    # IOG (planned-dispatch) slot: apply the earlier-charge skew gradient
                    average += self._io_rate_adjustment(window["start"], charge_io_run_starts[window["start"]])
                average += self.metric_self_sufficiency
                average = dp2(average)  # Round to nearest 0.01 penny to avoid too many bands
                if calculate_import_low_export:
                    average_export = dp2((self.rate_export.get(window["start"], 0) + self.rate_export.get(window["end"] - PREDICT_STEP, 0)) / 2)
                else:
                    average_export = 0
                window_start = window["start"]
                sort_key = (False, -average, -dp2(average_export), -window_start, "c%02d" % id)
                window_sort.append(sort_key)
                window_links[sort_key] = {}
                window_links[sort_key]["type"] = "c"
                window_links[sort_key]["id"] = id
                window_links[sort_key]["average"] = dp1(average / 2) * 2  # Round to nearest 0.2 penny to avoid too many bands
                window_links[sort_key]["average_secondary"] = dp1(average_export)  # Round to nearest 0.1 penny to avoid too many bands

                if self.set_charge_freeze:
                    average = window["average"]
                    if self.carbon_enable:
                        carbon_intensity = self.carbon_intensity.get(window["start"] - self.minutes_now, 0)
                        average += dp1(carbon_intensity * self.carbon_metric / 1000.0)
                    average += self.metric_self_sufficiency
                    average = dp2(average)  # Round to nearest 0.01 penny to avoid too many bands
                    sort_key = (False, -average, -dp2(average_export), -window_start, "cf%02d" % id)
                    window_sort.append(sort_key)
                    window_links[sort_key] = {}
                    window_links[sort_key]["type"] = "cf"
                    window_links[sort_key]["id"] = id
                    window_links[sort_key]["average"] = dp1(average / 2) * 2  # Round to nearest 0.2 penny to avoid too many bands
                    window_links[sort_key]["average_secondary"] = dp1(average_export)  # Round to nearest 0.1 penny to avoid too many bands

                id += 1

        # Add export windows
        export_io_run_starts = self._io_run_starts(export_windows)
        if self.calculate_best_export:
            id = 0
            for window in export_windows:
                # Account for losses in average rate as it makes export value lower
                average = window["average"] * self.inverter_loss * self.battery_loss_discharge - self.metric_battery_cycle
                if self.carbon_enable:
                    carbon_intensity = self.carbon_intensity.get(max(window["start"] - self.minutes_now, 0), 0)
                    average += dp1(carbon_intensity * self.carbon_metric / 1000.0)
                average = dp1(average)  # Round to nearest 0.01 penny to avoid too many bands
                if calculate_export_high_import:
                    average_import = dp2((self.rate_import.get(window["start"], 0) + self.rate_import.get(window["end"] - PREDICT_STEP, 0)) / 2)
                    if window["start"] in export_io_run_starts:
                        # IOG (planned-dispatch) slot on the import side: apply the earlier-charge skew gradient
                        average_import += self._io_rate_adjustment(window["start"], export_io_run_starts[window["start"]])
                else:
                    average_import = 0
                window_start = window["start"]
                sort_key = (not self.calculate_export_first, -average, -dp2(average_import), -window_start, "d%02d" % id)
                window_sort.append(sort_key)
                window_links[sort_key] = {}
                window_links[sort_key]["type"] = "d"
                window_links[sort_key]["id"] = id
                window_links[sort_key]["average"] = dp1(average / 2) * 2  # Round to nearest 0.2 penny to avoid too many bands
                window_links[sort_key]["average_secondary"] = dp1(average_import)  # Round to nearest 0.1 penny to avoid too many bands

                if self.set_export_freeze:
                    pv_period = 0
                    for minute in range(window_start - self.minutes_now, window["end"] - self.minutes_now, PREDICT_STEP):
                        pv_period += pv_forecast_minute_step.get(minute, 0)

                    if pv_period >= 0.1:
                        average = window["average"]
                        if self.carbon_enable:
                            carbon_intensity = self.carbon_intensity.get(window["start"] - self.minutes_now, 0)
                            average += dp1(carbon_intensity * self.carbon_metric / 1000.0)
                        average = dp2(average)  # Round to nearest 0.01 penny to avoid too many bands
                        sort_key = (not self.calculate_export_first, -average, -dp2(average_import), -window_start, "df%02d" % id)
                        window_sort.append(sort_key)
                        window_links[sort_key] = {}
                        window_links[sort_key]["type"] = "df"
                        window_links[sort_key]["id"] = id
                        window_links[sort_key]["average"] = dp1(average / 2) * 2  # Round to nearest 0.2 penny to avoid too many bands
                        window_links[sort_key]["average_secondary"] = dp1(average_import)  # Round to nearest 0.1 penny to avoid too many bands

                id += 1

        if window_sort:
            window_sort.sort()

        # Create price ordered links by set
        for key in window_sort:
            average = window_links[key]["average"]
            if average not in price_set:
                price_set.append(average)
                price_links[average] = []
            price_links[average].append(key)

        return window_sort, window_links, price_set, price_links

    def sort_window_by_time_combined(self, charge_windows, export_windows):
        window_sort = []
        window_links = {}

        # Add charge windows
        if self.calculate_best_charge:
            id = 0
            for window in charge_windows:
                sort_key = "%04d_%03d_c" % (window["start"], id)
                window_sort.append(sort_key)
                window_links[sort_key] = {}
                window_links[sort_key]["type"] = "c"
                window_links[sort_key]["id"] = id
                id += 1

        # Add export windows
        if self.calculate_best_export:
            id = 0
            for window in export_windows:
                sort_key = "%04d_%03d_d" % (window["start"], id)
                window_sort.append(sort_key)
                window_links[sort_key] = {}
                window_links[sort_key]["type"] = "d"
                window_links[sort_key]["id"] = id
                id += 1

        if window_sort:
            window_sort.sort()

        return window_sort, window_links

    def sort_window_by_price(self, windows, reverse_time=False):
        """
        Sort the charge windows by highest price first, return a list of window IDs
        """
        return sorted(range(len(windows)), key=lambda index: (-dp2(windows[index]["average"]), -index if reverse_time else index))

    def discard_unused_charge_slots(self, charge_limit_best, charge_window_best, reserve):
        """
        Filter out unused charge slots (those set at 0)
        """
        new_limit_best = []
        new_window_best = []

        max_slots = len(charge_limit_best)

        for window_n in range(max_slots):
            # Only keep slots > than reserve, or keep the last one so we don't have zero slots
            # Also keep a slot if we are already inside it and charging is enabled
            window = charge_window_best[window_n].copy()
            start = window["start"]
            end = window["end"]
            limit = charge_limit_best[window_n]

            predict_minute_start = max(int((start - self.minutes_now) / 5) * 5, 0)
            predict_minute_end = int((end - self.minutes_now) / 5) * 5
            start_soc = self.predict_soc.get(predict_minute_start, limit)
            end_soc = self.predict_soc.get(predict_minute_end, limit)
            if limit <= start_soc and limit <= end_soc:
                window["target"] = limit
            else:
                window["target"] = end_soc

            if (
                new_window_best
                and (start == new_window_best[-1]["end"])
                and (limit == new_limit_best[-1])
                and (start not in self.manual_all_times)
                and (start not in self.all_active_keep)
                and (new_window_best[-1]["start"] not in self.manual_all_times)
                and (new_window_best[-1]["start"] not in self.all_active_keep)
                and (new_window_best[-1]["average"] >= window["average"] or not self.set_charge_low_power or limit == self.reserve)
            ):
                # Combine two windows of the same charge target provided the rates are the same or low power mode is off (low power mode can skew the charge into the more expensive slot)
                new_window_best[-1]["end"] = end
                new_window_best[-1]["target"] = window.get("target", limit)
                new_window_best[-1]["average"] = dp2((new_window_best[-1]["average"] + window["average"]) / 2)
                if self.debug_enable:
                    self.log("Combine charge slot {} with previous (same target) - target soc {} kWh slot {} start {} end {} limit {}".format(window_n, new_limit_best[-1], new_window_best[-1], start, end, limit))
            elif (
                new_window_best
                and (start == new_window_best[-1]["end"])
                and (limit >= new_limit_best[-1])
                and not (limit != self.reserve and new_limit_best[-1] == self.reserve)
                and (start not in self.manual_all_times)
                and (start not in self.all_active_keep)
                and (new_window_best[-1]["start"] not in self.manual_all_times)
                and (new_window_best[-1]["start"] not in self.all_active_keep)
                and new_window_best[-1]["average"] == window["average"]
                and (new_window_best[-1]["target"] < new_limit_best[-1])
            ):
                # Combine two windows of the same price, provided the second charge limit is greater than the first
                # and the old charge never reaches it defined limit
                new_window_best[-1]["end"] = end
                new_window_best[-1]["target"] = window.get("target", limit)
                new_limit_best[-1] = limit
                if self.debug_enable:
                    self.log("Combine charge slot {} with previous (same price) - target soc {} kWh slot {} start {} end {} limit {}".format(window_n, new_limit_best[-1], new_window_best[-1], start, end, limit))
            elif limit > 0:
                new_limit_best.append(limit)
                new_window_best.append(window)
                if self.debug_enable:
                    self.log("Keep charge slot {} - target soc {} kWh slot {} start {} end {} limit {}".format(window_n, limit, window, start, end, limit))
            else:
                if self.debug_enable:
                    self.log("Clip off charge slot window {} limit {}".format(window_n, limit))
        return new_limit_best, new_window_best

    def find_spare_energy(self, predict_soc, predict_export, step, first_charge):
        """
        Find spare energy and set triggers
        """
        triggers = self.args.get("export_triggers", [])
        if not isinstance(triggers, list):
            return

        # Only run if we have export data
        if not predict_export:
            return

        # Check each trigger
        for trigger in triggers:
            total_energy = 0
            name = trigger.get("name", "trigger")
            minutes = trigger.get("minutes", 60.0)
            minutes = min(max(minutes, 0), first_charge)
            energy = trigger.get("energy", 1.0)
            try:
                energy = float(energy)
            except (ValueError, TypeError):
                energy = 0.0
                self.log("Warn: Bad energy value {} provided via trigger {}".format(energy, name))
                self.record_status("Error: Bad energy value {} provided via trigger {}".format(energy, name), had_errors=True)

            for minute in range(0, minutes, step):
                total_energy += predict_export[minute]
            sensor_name = "binary_sensor." + self.prefix + "_export_trigger_" + name
            if total_energy >= energy:
                state = "on"
            else:
                state = "off"
            self.log("Evaluate trigger {} results {} total_energy {}".format(trigger, state, dp2(total_energy)))
            self.dashboard_item(
                sensor_name,
                state=state,
                attributes={
                    "friendly_name": "Predbat export trigger " + name,
                    "required": energy,
                    "available": dp2(total_energy),
                    "minutes": minutes,
                    "icon": "mdi:clock-start",
                },
            )

    def charge_hedges_in_window(self, window_n, limit, off_value, start_minute, end_minute):
        """
        True when charge slot window_n, set to limit, really charges the battery in the pv10 or pv90 scenario.

        The SoC must rise across the window (start_minute to end_minute from now) and end higher than it does
        with the slot at off_value. A slot that only holds the battery, or slows its discharge, does not count.
        Leaves the slot at off_value.
        """
        charge_eps = 0.01
        scenarios = [PV_SCENARIO_PV10] + ([PV_SCENARIO_PV90] if self.pv_metric90_weight > 0 else [])
        for scenario in scenarios:
            soc = []
            for value in (limit, off_value):
                self.charge_limit_best[window_n] = value
                self.run_prediction(self.charge_limit_best, self.charge_window_best, self.export_window_best, self.export_limits_best, scenario, end_record=self.end_record)
                soc.append((self.predict_soc.get(start_minute, 0), self.predict_soc.get(end_minute, 0)))
            (soc_start, soc_with), (_, soc_without) = soc
            if min(soc_with - soc_start, soc_with - soc_without) > charge_eps:
                return True
        return False

    def prune_dead_plan_slots(self):
        """Model-based clipping: remove plan slots that do nothing in the central forecast.

        Each active charge/export slot inside the record window is trialled in turn: the slot is
        removed (export -> 100, charge -> 0) and the whole plan re-simulated in the nominal (50%)
        scenario only - one simulation per trial via run_prediction_metric(nominal_only=True). The
        removal is kept when the nominal metric does not get worse.

        A removal that leaves the nominal metric unchanged (within eps), from a slot that does not do
        its own job in its own window (see below), means the slot is dead in the central forecast -
        phantom exports, dead freezes, charges that never charge, a charge to 50% while nominal sits at
        55%, a hold that only limits discharge - and it is dropped on that alone (except a charge in the
        current slot that charges in pv10/pv90, see below), whatever the pv10/pv90
        branches say (the #4453 phantoms only looked valuable through a pv10 modelling quirk). If the
        battery really is lower than nominal when such a slot comes round, the replan then puts it back.

        A removal that makes the nominal metric better is a trade-off, not a dead slot: the slot moves
        real energy, and its value lies in the pv10/pv90 branches - a charge that buffers against a
        load overrun, or an export that makes room for pv90 solar. Such a slot is only dropped when
        the full blended metric does not get worse either. The window it uses can close before the
        risk it covers would arrive (a cheap overnight rate ends hours before the evening shortfall),
        so a later replan cannot be relied on to put it back.

        A slot that does its own job in its own window is a trade-off too, even when the nominal metric
        does not move: in nominal, a charge raises the SoC across its window and an export lowers it,
        each by more than soc_eps and by more than the SoC would move there without the slot. That is
        a charge that charges, but whose energy a later limit cuts off the end of the same night. A
        replan when the slot comes round sees the same battery as now, so it would not put the slot
        back either.

        So is a charge in the current slot that really charges the battery in pv10 or pv90. Solar that already fills the battery makes it look dead, and on
        a dull day no later replan puts it back, as each sees the same sunny forecast - so the slot being
        executed is the last chance to hedge. One that only holds the battery there is still dead. Future ones are still dropped, which keeps the plan free of
        charges that do nothing; each gets its own chance when it comes round.

        Runs after the pre-clip scoring snapshot (see calculate_plan), so plan selection still
        compares plans as optimised (#4403). Manual windows are preserved. Later removals are
        compared against the running baseline, so an earlier accepted removal cannot make a later
        one look free.

        A window covering the current minute is still trialled - it is the slot being
        executed right now, so a dead one left in place is precisely the spurious command that
        reaches the inverter. This does not reopen #4402: that regression came from writing back a
        window change scored on optimise_export's adjusted metric (commitment bonus and tie-break
        weightings), and the fix was to gate on the unadjusted whole-plan metric, which is what this
        trial uses. An in-progress export worth anything at all fails the gate and is kept.
        """
        eps = 0.02
        soc_eps = 0.1
        record_limit = self.end_record + self.minutes_now
        baseline = None
        baseline_soc = {}
        blended_baseline = None
        start_metric = None
        pruned = 0
        trials = 0
        for typ, windows, limits, off_value in (("export", self.export_window_best, self.export_limits_best, pack_export_limit(EXPORT_MODE_IDLE)), ("charge", self.charge_window_best, self.charge_limit_best, 0)):
            for window_n, window in enumerate(windows):
                limit = limits[window_n]
                active = (export_mode_of(limit) != EXPORT_MODE_IDLE) if typ == "export" else (limit > 0)
                if not active:
                    continue
                if window["end"] <= self.minutes_now or window["start"] >= record_limit:
                    continue
                if window["start"] in self.manual_all_times:
                    continue
                if baseline is None:
                    baseline = self.run_prediction_metric(self.charge_limit_best, self.charge_window_best, self.export_window_best, self.export_limits_best, end_record=self.end_record, nominal_only=True)[0]
                    baseline_soc = dict(self.predict_soc)
                    start_metric = baseline
                limits[window_n] = off_value
                trial = self.run_prediction_metric(self.charge_limit_best, self.charge_window_best, self.export_window_best, self.export_limits_best, end_record=self.end_record, nominal_only=True)[0]
                trial_soc = dict(self.predict_soc)
                trials += 1
                if trial > baseline + eps:
                    limits[window_n] = limit
                    continue

                # Does the slot do its own job in its own window in nominal - a charge that raises the
                # SoC across it, or an export that lowers it, by more than it would move without the
                # slot? A hold that only limits discharge does neither.
                window_start_minute = int((max(window["start"], self.minutes_now) - self.minutes_now) / 5) * 5
                window_end_minute = int((min(window["end"], record_limit) - self.minutes_now) / 5) * 5
                # predict_soc stops one step short of the forecast, so a window reaching the end of it
                # (end_record is the whole forecast when the plan has no charge windows) reads the last step
                window_end_minute = min(window_end_minute, self.forecast_minutes - PREDICT_STEP)
                soc_start = baseline_soc.get(window_start_minute)
                soc_with = baseline_soc.get(window_end_minute)
                soc_without = trial_soc.get(window_end_minute)
                moves_soc = False
                if soc_start is not None and soc_with is not None and soc_without is not None:
                    if typ == "charge":
                        moves_soc = (soc_with - soc_start) > soc_eps and (soc_with - soc_without) > soc_eps
                    else:
                        moves_soc = (soc_start - soc_with) > soc_eps and (soc_without - soc_with) > soc_eps

                trade_off = trial < baseline - eps or moves_soc
                if not trade_off and typ == "charge" and window["start"] <= self.minutes_now:
                    trade_off = self.charge_hedges_in_window(window_n, limit, off_value, window_start_minute, window_end_minute)
                if trade_off:
                    # The slot changes the nominal outcome, or is the last chance to hedge, so it is a
                    # trade-off rather than dead - only drop it if the blended plan does not pay for it
                    blended_trial = self.run_prediction_metric(self.charge_limit_best, self.charge_window_best, self.export_window_best, self.export_limits_best, end_record=self.end_record)[0]
                    if blended_baseline is None:
                        limits[window_n] = limit
                        blended_baseline = self.run_prediction_metric(self.charge_limit_best, self.charge_window_best, self.export_window_best, self.export_limits_best, end_record=self.end_record)[0]
                        limits[window_n] = off_value
                    if blended_trial > blended_baseline + eps:
                        if self.debug_enable:
                            self.log(
                                "Prune kept hedge {} slot {} {}-{} limit {} - nominal metric {} vs baseline {} but blended metric {} vs baseline {}".format(
                                    typ, window_n, self.time_abs_str(window["start"]), self.time_abs_str(window["end"]), limit, dp2(trial), dp2(baseline), dp2(blended_trial), dp2(blended_baseline)
                                )
                            )
                        limits[window_n] = limit
                        continue
                    if self.debug_enable:
                        self.log(
                            "Prune trade-off {} slot {} {}-{} limit {} - nominal metric {} vs baseline {}, blended metric {} vs baseline {}".format(
                                typ, window_n, self.time_abs_str(window["start"]), self.time_abs_str(window["end"]), limit, dp2(trial), dp2(baseline), dp2(blended_trial), dp2(blended_baseline)
                            )
                        )
                    blended_baseline = blended_trial
                else:
                    # Dead slot - the blended metric may still move, so measure it afresh if needed
                    blended_baseline = None
                    if self.debug_enable:
                        self.log("Prune dead {} slot {} {}-{} limit {} - nominal metric {} vs baseline {}".format(typ, window_n, self.time_abs_str(window["start"]), self.time_abs_str(window["end"]), limit, dp2(trial), dp2(baseline)))

                baseline = trial
                baseline_soc = trial_soc
                pruned += 1
        if pruned:
            # The trials run on the nominal scenario only, so report the full metric and cost of the
            # pruned plan rather than the nominal figure the trials compared on
            metric, battery_value, cost, metric_keep, battery_cycle, final_carbon_g, import_kwh, export_kwh = self.run_prediction_metric(
                self.charge_limit_best, self.charge_window_best, self.export_window_best, self.export_limits_best, end_record=self.end_record
            )
            curr = self.currency_symbols[1]
            self.log(
                "Pruned {} dead plan slot(s) in {} trial(s), nominal metric {}{} -> {}{}, plan now metric {}{}, cost {}{}, cycle {}kWh, import {}kWh".format(
                    pruned, trials, dp2(start_metric), curr, dp2(baseline), curr, dp2(metric), curr, dp2(cost), curr, dp2(battery_cycle), dp2(import_kwh)
                )
            )
        return pruned

    def clip_charge_slots(self, minutes_now, predict_soc, charge_window_best, charge_limit_best, record_charge_windows, step):
        """
        Clip charge slots that are useless as they don't charge at all
        set the 'target' field in the charge window for HTML reporting

        Both clip-up branches raise the limit to the full battery so that adjacent windows share a limit and can
        be merged, which is only sound when the limit had no influence on the simulated charge. The achieved SoC
        can land just under the limit even when the limit never clamped it (e.g. charge loss/rounding), and can dip
        a hair below its own peak for the same reason, so both tests need a margin of one charge step to tell a real effect from rounding.
        """
        charge_step = self.battery_rate_max_charge * self.battery_rate_max_scaling * step
        for window_n in range(min(record_charge_windows, len(charge_window_best))):
            window = charge_window_best[window_n]
            limit = charge_limit_best[window_n]
            window_start = max(window["start"], minutes_now)
            window_end = max(window["end"], minutes_now)
            window_length = window_end - window_start
            window["target"] = limit

            if limit <= 0.0:
                # Ignore disabled windows
                pass
            elif window_length > 0:
                predict_minute_start = max(int((window_start - minutes_now) / 5) * 5, 0)
                predict_minute_end = int((window_end - minutes_now) / 5) * 5
                predict_minute_end_m1 = max(predict_minute_end - 5, predict_minute_start)

                if (predict_minute_start in predict_soc) and (predict_minute_end in predict_soc):
                    # Work out min/max soc
                    soc_min = self.soc_max
                    soc_max = 0
                    for minute in range(predict_minute_start, predict_minute_end + 5, 5):
                        if minute in predict_soc:
                            soc_min = min(soc_min, predict_soc[minute])
                            soc_max = max(soc_max, predict_soc[minute])

                    soc_m1 = predict_soc[predict_minute_end_m1]

                    if self.debug_enable:
                        self.log("Examine charge window {} from {} - {} (minute {}) limit {} - min soc {} max soc {} soc_m1 {}".format(window_n, window_start, window_end, predict_minute_start, limit, soc_min, soc_max, soc_m1))

                    # Removing a charge window that never charges is prune_dead_plan_slots' job - it asks the
                    # model whether the nominal plan changes without the slot, which subsumes the old
                    # never-reaches-limit and freeze-at-100% removal branches. What is left here narrows the
                    # limit to what the window can actually achieve, so adjacent windows share a limit and merge.
                    if self.set_charge_freeze_only:
                        # Each branch below raises the limit to a full charge, which is exactly what
                        # set_charge_freeze_only forbids - including turning a freeze into a charge
                        # at 100% SoC, which imports nothing but still publishes a grid charge that
                        # execute_plan's safeguard would immediately clamp back to a freeze.
                        pass
                    elif soc_max < (limit - charge_step):
                        # Work out what can be achieved in the window and set the target to match that
                        window["target"] = soc_max
                        charge_limit_best[window_n] = self.soc_max
                        if self.debug_enable:
                            self.log("Clip up charge window {} from {} - {} from limit {} to new limit {} target set to {}".format(window_n, window_start, window_end, limit, charge_limit_best[window_n], window["target"]))
                    elif (soc_max > (soc_m1 + charge_step)) and soc_max == limit:
                        window["target"] = soc_max
                        charge_limit_best[window_n] = self.soc_max
                        if self.debug_enable:
                            self.log("Clip up charge window {} from {} - {} from limit {} to new limit {} target set to {}".format(window_n, window_start, window_end, limit, charge_limit_best[window_n], window["target"]))
                    elif limit == self.reserve and (dp1(soc_min) == dp1(self.soc_max)) and (dp1(soc_max) == dp1(self.soc_max)):
                        # Reserve slot, so set to 100% if we are already at 100%
                        window["target"] = soc_max
                        charge_limit_best[window_n] = self.soc_max
                        if self.debug_enable:
                            self.log(
                                "Change freeze charge into charge, already at 100% - window {} from {} - {} from limit {} to new limit {} target set to {}".format(window_n, window_start, window_end, limit, charge_limit_best[window_n], window["target"])
                            )

            else:
                self.log("Warn: Clip charge window {} as it's already passed".format(window_n))
                charge_limit_best[window_n] = 0
                window["target"] = 0
        return charge_window_best, charge_limit_best

    def clip_export_slots(self, minutes_now, predict_soc, export_window_best, export_limits_best, record_export_windows, step):
        """
        Clip export slots to the right length
        """
        for window_n in range(min(record_export_windows, len(export_window_best))):
            window = export_window_best[window_n]
            limit = export_limits_best[window_n]
            # The SoC this window aims at. Only a target carries one - and it must come from the
            # target field, not from float(limit): the packed value also carries the export power in
            # its fraction, so a 50% target at 70% power reads as 50.3 and inflates the SoC by 0.3%
            # of the battery. That made a slower export stop slightly early, for no reason connected
            # to where the user asked it to stop. A mode has no target, and every use of limit_soc
            # below is already inside the "not a freeze" branch, so None is safe here.
            limit_target = export_target_of(limit)
            limit_soc = self.soc_max * limit_target / 100.0 if limit_target is not None else 0.0
            window_start = max(window["start"], minutes_now)
            window_end = max(window["end"], minutes_now)
            window_length = window_end - window_start
            # The window's target is the SoC percentage the plan displays and the clip pass compares
            # against, not the packed legacy sort key's power-bearing fraction.
            window["target"] = float(limit_target) if limit_target is not None else float(export_limit_sort_key(limit))

            if export_mode_of(limit) == EXPORT_MODE_IDLE:
                # Ignore disabled windows
                pass
            elif window_length > 0:
                predict_minute_start = max(int((window_start - minutes_now) / 5) * 5, 0)
                predict_minute_end = int((window_end - minutes_now) / 5) * 5
                if (predict_minute_start in predict_soc) and (predict_minute_end in predict_soc):
                    soc_min = self.soc_max
                    soc_max = 0
                    for minute in range(predict_minute_start, predict_minute_end + 5, 5):
                        if minute in predict_soc:
                            soc_min = min(soc_min, predict_soc[minute])
                            soc_max = max(soc_max, predict_soc[minute])

                    if self.debug_enable:
                        self.log("Examine export window {} from {} - {} (minute {}) limit {} - starting soc {} ending soc {}".format(window_n, window_start, window_end, predict_minute_start, limit, soc_min, soc_max))

                    # Export level adjustment: narrow the requested limit towards what the simulation says is
                    # actually achievable, so the target sent to the inverter matches the simulated plan.
                    #
                    # Removing a window that achieves nothing is prune_dead_plan_slots' job - it asks the model
                    # directly (does the nominal plan change without this slot?) instead of inferring it from the
                    # SoC trace, and subsumes the removal branches that used to live here: freeze-at-100%,
                    # no-SoC-above-reserve (#4171/#4434), phantom export (#4453/#4487) and target-unreachable.
                    # That includes the window covering the current minute, so a dead slot is never left
                    # commanding the inverter.
                    if export_mode_of(limit) != EXPORT_MODE_FREEZE and soc_min > limit_soc:
                        # Give it 10 minute margin
                        target_soc = max(limit_soc, soc_min)
                        limit_soc = max(limit_soc, soc_min - 10 * self.battery_rate_max_discharge * self.battery_rate_max_scaling_discharge)
                        window["target"] = calc_percent_limit(target_soc, self.soc_max)
                        # Rebuild the instruction with the clipped-up target, keeping the export power the pass never touches
                        export_limits_best[window_n] = pack_export_limit(EXPORT_MODE_TARGET, calc_percent_limit(limit_soc, self.soc_max), export_power_of(limit))
                        if limit != export_limits_best[window_n] and self.debug_enable:
                            self.log("Clip up export window {} from {} - {} from limit {} to new limit {} target set to {}".format(window_n, window_start, window_end, limit, export_limits_best[window_n], window["target"]))
            else:
                self.log("Warn: Clip export window {} as it's already passed".format(window_n))
                export_limits_best[window_n] = pack_export_limit(EXPORT_MODE_IDLE)
        return export_window_best, export_limits_best

    def discard_unused_export_slots(self, export_limits_best, export_window_best):
        """
        Filter out the windows we disabled
        """
        new_best = []
        new_enable = []
        for window_n in range(len(export_limits_best)):
            if export_mode_of(export_limits_best[window_n]) != EXPORT_MODE_IDLE:
                # Also merge contiguous enabled windows
                if (
                    new_best
                    and (export_window_best[window_n]["start"] == new_best[-1]["end"])
                    and (export_limits_best[window_n] == new_enable[-1])
                    and (export_window_best[window_n]["start"] not in self.manual_all_times)
                    and (new_best[-1]["start"] not in self.manual_all_times)
                    and (export_window_best[window_n]["start"] not in self.all_active_keep_max)
                    and (new_best[-1]["start"] not in self.all_active_keep_max)
                ):
                    new_best[-1]["end"] = export_window_best[window_n]["end"]
                    new_best[-1]["target"] = export_window_best[window_n].get("target", export_limits_best[window_n])
                    if self.debug_enable:
                        self.log("Combine export slot {} with previous - percent {} slot {}".format(window_n, new_enable[-1], new_best[-1]))
                else:
                    new_best.append(export_window_best[window_n].copy())
                    new_enable.append(export_limits_best[window_n])

        return new_enable, new_best

    def merge_export_staircase(self):
        """Merge runs of contiguous target exports that step down into one export at the last step's target.

        The pv10 export floor pins each half-hour export at the SoC nominal reaches by its end, so a long
        export becomes a staircase of targets. Executing it as one export to the end target behaves the
        same, because a replan every few minutes shortens the export if the battery is lower than planned,
        and it keeps the plan reading as one export.

        A step can also be a hold the plan stops at on purpose - exporting to 50% now and the rest in a
        later, better-paid slot. Merging that would move export earlier, so each merge is kept only if the
        nominal metric does not move (within eps), the same nominal-only check prune_dead_plan_slots uses.
        Manual and keep-max windows are never merged, as in discard_unused_export_slots.

        Returns the number of merges made.
        """
        eps = 0.02
        windows = list(self.export_window_best)
        limits = list(self.export_limits_best)
        baseline = None
        merged = 0
        window_n = 0
        while window_n + 1 < len(windows):
            this_window, next_window = windows[window_n], windows[window_n + 1]
            this_limit, next_limit = limits[window_n], limits[window_n + 1]
            mergeable = (
                export_mode_of(this_limit) == EXPORT_MODE_TARGET
                and export_mode_of(next_limit) == EXPORT_MODE_TARGET
                and this_window["end"] == next_window["start"]
                and export_power_of(this_limit) == export_power_of(next_limit)
                and (export_target_of(next_limit) or 0) <= (export_target_of(this_limit) or 0)
                and this_window["start"] not in self.manual_all_times
                and next_window["start"] not in self.manual_all_times
                and this_window["start"] not in self.all_active_keep_max
                and next_window["start"] not in self.all_active_keep_max
            )
            if not mergeable:
                window_n += 1
                continue

            if baseline is None:
                baseline = self.run_prediction_metric(self.charge_limit_best, self.charge_window_best, windows, limits, end_record=self.end_record, nominal_only=True)[0]
            combined = dict(this_window, end=next_window["end"], target=next_window.get("target", export_target_of(next_limit)))
            trial_windows = windows[:window_n] + [combined] + windows[window_n + 2 :]
            trial_limits = limits[:window_n] + [next_limit] + limits[window_n + 2 :]
            trial = self.run_prediction_metric(self.charge_limit_best, self.charge_window_best, trial_windows, trial_limits, end_record=self.end_record, nominal_only=True)[0]
            if abs(trial - baseline) <= eps:
                if self.debug_enable:
                    self.log(
                        "Merge export step {} - {} limit {} into {} - {} limit {}".format(
                            self.time_abs_str(this_window["start"]), self.time_abs_str(this_window["end"]), this_limit, self.time_abs_str(next_window["start"]), self.time_abs_str(next_window["end"]), next_limit
                        )
                    )
                windows, limits, baseline = trial_windows, trial_limits, trial
                merged += 1
            else:
                window_n += 1

        self.export_window_best = windows
        self.export_limits_best = limits
        return merged

    def update_target_values(self):
        """
        Update target values for HTML plan
        """
        for window_n in range(len(self.export_limits_best)):
            self.export_window_best[window_n]["target"] = self.export_limits_best[window_n]
        for window_n in range(len(self.charge_limit_best)):
            self.charge_window_best[window_n]["target"] = self.charge_limit_best[window_n]

    def optimise_plan_pass(self, end_record, budget=0, debug_mode=False):
        """Re-optimise each charge and export window of the settled plan, in time order.

        This is the pass that runs after the levels and detailed passes have chosen the plan's shape.
        Each window is re-optimised against the whole plan and the change is kept only when it improves
        on the plan we were handed. A charge window is judged on the plan metric; an export window on the
        metric plus each setting's share of the export threshold (export_threshold_penalty), so the pass is
        monotonic in that score rather than in the raw metric - a shorter export can be kept while worse on
        the raw metric, by no more than the share it saves.

        budget caps how many windows are visited; 0 visits every window in the record. The cheap default
        exists because the near-term windows are the ones about to be executed, but the cap is what makes
        the fast path miss value further out - see calculate_second_pass, which runs unbudgeted.

        The metric is measured from the plan in hand rather than accepted from the caller, so it cannot
        be handed a stale one - passes ahead of this can mutate the plan without their return value being
        threaded through, and the swap passes that follow re-baseline for the same reason.

        Each export window's start is reset to start_orig before it is re-optimised. Without that reset a
        window trimmed by an earlier pass can only ever be trimmed further, so the pass cannot recover a
        window it narrowed on a plan that has since changed underneath it.
        """
        record_charge_windows = max(self.max_charge_windows(end_record + self.minutes_now, self.charge_window_best), 1)
        record_export_windows = max(self.max_charge_windows(end_record + self.minutes_now, self.export_window_best), 1)
        selected = self.plan_metric_now(end_record)
        curr = self.currency_symbols[1]
        self.log("Plan pass optimisation started metric {}{}, cost {}{}, budget {}".format(dp2(selected[0]), curr, dp2(selected[1]), curr, budget if budget else "unlimited"))
        count = 0
        window_sorted, window_index = self.sort_window_by_time_combined(self.charge_window_best[:record_charge_windows], self.export_window_best[:record_export_windows])
        for key in window_sorted:
            typ = window_index[key]["type"]
            window_n = window_index[key]["id"]
            if typ == "c":
                # Don't optimise a charge window that hits an export window if this is disallowed
                if not self.allow_this_charge_window(window_n):
                    continue

                snapshot = self.plan_window_snapshot(typ, window_n)
                best_soc, best_metric, best_cost, soc_min, soc_min_minute, best_keep, best_cycle, best_carbon, best_import, best_metric_plan = self.optimise_charge_limit(
                    window_n,
                    record_charge_windows,
                    self.charge_limit_best,
                    self.charge_window_best,
                    self.export_window_best,
                    self.export_limits_best,
                    end_record=end_record,
                )
                self.charge_limit_best[window_n] = best_soc
                candidate = (best_metric_plan, best_cost, best_keep, best_cycle, best_carbon, best_import)
                selected = self.keep_window_change_if_improved(selected, candidate, typ, window_n, snapshot)
            elif typ == "d":
                if not self.allow_this_export_window(window_n):
                    continue

                window = self.export_window_best[window_n]
                no_freeze = self.export_freeze_over_car(window.get("start_orig", window["start"]), window["end"])
                if no_freeze and self.set_export_freeze_only:
                    continue

                snapshot = self.plan_window_snapshot(typ, window_n)
                baseline_penalty = self.export_threshold_penalty(self.export_limits_best[window_n], window["start"], window["end"])
                set_window_start(self.export_window_best[window_n], self.export_window_best[window_n].get("start_orig", self.export_window_best[window_n]["start"]))
                best_soc, best_start, best_metric, best_cost, soc_min, soc_min_minute, best_keep, best_cycle, best_carbon, best_import, best_metric_plan = self.optimise_export(
                    window_n,
                    record_export_windows,
                    self.charge_limit_best,
                    self.charge_window_best,
                    self.export_window_best,
                    self.export_limits_best,
                    end_record=end_record,
                    allow_freeze=not no_freeze,
                )
                self.export_limits_best[window_n] = best_soc
                self.export_window_best[window_n]["start_orig"] = self.export_window_best[window_n].get("start_orig", self.export_window_best[window_n]["start"])
                set_window_start(self.export_window_best[window_n], best_start)
                candidate = (best_metric_plan, best_cost, best_keep, best_cycle, best_carbon, best_import)
                candidate_penalty = self.export_threshold_penalty(best_soc, best_start, self.export_window_best[window_n]["end"])
                held_limit, held_start = snapshot[0], snapshot[1]["start"]

                def baseline_fails_gate(window_n=window_n, held_limit=held_limit, held_start=held_start):
                    """Whether the export the plan held fails the gate, simulated with the held setting put back."""
                    return self.export_setting_fails_gate(window_n, held_limit, held_start, end_record)

                selected = self.keep_window_change_if_improved(selected, candidate, typ, window_n, snapshot, baseline_penalty, candidate_penalty, baseline_fails_gate)
            if (count % 16) == 0 and self.debug_enable:
                log_metric, log_cost, log_keep, log_cycle, log_carbon, log_import = selected
                self.log("Plan pass type {} window {} metric {} metric_keep {} carbon {} import {} cost {}".format(typ, window_n, log_metric, dp2(log_keep), dp0(log_carbon), dp2(log_import), dp2(log_cost)))
            count += 1
            if budget and count >= budget:
                break

        best_metric, best_cost, best_keep, best_cycle, best_carbon, best_import = selected
        self.log(
            "Plan pass optimisation finished metric {}{}, cost {}{}, metric_keep {}kWh, cycle {}kWh, carbon {}kg, import {}kWh, visited {} window(s)".format(
                dp2(best_metric), curr, dp2(best_cost), curr, dp2(best_keep), dp2(best_cycle), dp0(best_carbon), dp2(best_import), count
            )
        )
        self.plan_write_debug(debug_mode, "plan_pass.html", self.pv_forecast_minute_step, self.pv_forecast_minute10_step, self.load_minutes_step, self.load_minutes_step10, end_record)
        return best_metric, best_cost, best_keep, best_cycle, best_carbon, best_import

    def plan_write_debug(self, debug_mode, name, pv_forecast_minute_step, pv_forecast_minute10_step, load_minutes_step, load_minutes_step10, end_record, test=False, prediction=None):
        """
        Write debug plan to file
        """
        if debug_mode:
            orig_charge_limit_best = self.charge_limit_best.copy()
            orig_charge_window_best = clone_windows(self.charge_window_best)
            self.charge_limit_best, self.charge_window_best = remove_intersecting_windows(self.charge_limit_best, self.charge_window_best, self.export_limits_best, self.export_window_best, self.export_charge_slot_minutes())

            (
                cost10,
                import_kwh_battery10,
                import_kwh_house10,
                export_kwh10,
                soc_min10,
                soc10,
                soc_min_minute10,
                battery_cycle10,
                metric_keep10,
                final_iboost10,
                final_carbon_g10,
            ) = self.run_prediction(
                self.charge_limit_best,
                self.charge_window_best,
                self.export_window_best,
                self.export_limits_best,
                True,
                end_record=end_record,
                save="best10" if name else "yesterday10",
            )
            self.update_target_values()

            if name:
                html_data, json_data = self.publish_html_plan(pv_forecast_minute_step, pv_forecast_minute10_step, load_minutes_step, load_minutes_step10, end_record, publish=False, prediction=prediction)
                open(name + "_10.html", "w").write(html_data)

            best_metric, best_battery_value, best_cost, best_keep, best_cycle, best_carbon, best_import, best_export = self.run_prediction_metric(
                self.charge_limit_best, self.charge_window_best, self.export_window_best, self.export_limits_best, end_record=end_record, save="best" if name else "yesterday"
            )

            self.update_target_values()
            html_data, json_data = self.publish_html_plan(pv_forecast_minute_step, pv_forecast_minute10_step, load_minutes_step, load_minutes_step10, end_record, publish=False, prediction=prediction)

            if name:
                open(name, "w").write(html_data)
                print("Wrote plan to {} - metric {} cost {} battery_value {} keep {} import {} (self {})".format(name, best_metric, best_cost, best_battery_value, best_keep, best_import, best_import * self.metric_self_sufficiency))

            if test:
                best_metric, best_battery_value, best_cost, best_keep, best_cycle, best_carbon, best_import, best_export = self.run_prediction_metric(
                    self.charge_limit_best, self.charge_window_best, self.export_window_best, self.export_limits_best, end_record=end_record, save="test"
                )

            self.charge_window_best = orig_charge_window_best
            self.charge_limit_best = orig_charge_limit_best
            return html_data, json_data

    def optimise_solar(self, best_metric, best_cost, best_keep, best_cycle, best_carbon, best_import, record_export_windows, debug_mode=False):
        """
        Export more solar optimisation.

        Enables freeze export (export limit 99) on every currently idle export window that has
        predicted PV generation, then simulates the resulting plan. The new plan is only kept if it
        does not increase the overall metric by more than export_more_solar_threshold, otherwise the
        original export limits are restored. This is an optimiser only pass - execution is unchanged
        as the resulting freeze export slots are handled by the normal freeze export logic.

        Returns the (possibly updated) metric tuple so the caller stays consistent with the plan.
        """
        curr = self.currency_symbols[1]

        # Freeze export slots only have an effect when export freeze is enabled
        if not self.calculate_best_export or not self.set_export_freeze or not self.export_window_best:
            return best_metric, best_cost, best_keep, best_cycle, best_carbon, best_import

        pv_forecast_minute_step = self.prediction.pv_forecast_minute_step

        # Work out which calendar days are covered by the record export windows. Each day is
        # considered independently as exporting more solar may be worthwhile on one day but not another.
        days = []
        for window_n in range(record_export_windows):
            window_start = self.export_window_best[window_n]["start"]
            if window_start >= (self.minutes_now + self.end_record):
                continue
            day = window_start // (24 * 60)
            if day not in days:
                days.append(day)
        days.sort()

        for day in days:
            # Snapshot the current plan so we can revert this day if it costs too much. The window
            # list is snapshotted too as re-optimising force exports can move window start times.
            orig_export_limits_best = self.export_limits_best.copy()
            orig_export_window_best = clone_windows(self.export_window_best)

            day_start = day * (24 * 60)
            day_end = day_start + (24 * 60)

            # Find the first minute of solar generation on this day (cannot act in the past)
            first_solar_minute = None
            for minute_absolute in range(max(day_start, self.minutes_now), day_end, PREDICT_STEP):
                if pv_forecast_minute_step.get(minute_absolute - self.minutes_now, 0) > 0:
                    first_solar_minute = minute_absolute
                    break

            # No solar on this day means there is nothing extra to export
            if first_solar_minute is None:
                continue

            added = 0
            for window_n in range(record_export_windows):
                window_start = self.export_window_best[window_n]["start"]
                window_end = self.export_window_best[window_n]["end"]

                # Only consider idle windows on this calendar day within the record period
                if window_start // (24 * 60) != day:
                    continue
                if window_start >= (self.minutes_now + self.end_record):
                    continue
                if window_start in self.manual_all_times:
                    continue

                # An existing freeze export slot may have been trimmed earlier (start moved later) -
                # restore it to its original full size so it covers the whole solar period
                if export_mode_of(self.export_limits_best[window_n]) == EXPORT_MODE_FREEZE:
                    start_orig = self.export_window_best[window_n].get("start_orig", window_start)
                    if start_orig < window_start:
                        set_window_start(self.export_window_best[window_n], start_orig)
                    continue

                # Only enable currently idle (disabled) export windows
                if export_mode_of(self.export_limits_best[window_n]) != EXPORT_MODE_IDLE:
                    continue

                # Don't freeze export where a charge is already planned - we can't charge the battery
                # and freeze export (which disables charging) at the same time
                hit_charge = self.hit_charge_window(self.charge_window_best, window_start, window_end)
                if hit_charge >= 0 and self.charge_limit_best[hit_charge] != 0:
                    continue

                # Don't freeze export over a car charging slot - freeze export disables charging so the
                # battery can't be topped up for the car, unless the car is allowed to charge from the battery
                if not self.car_charging_from_battery and self.hit_car_window(window_start, window_end):
                    continue

                # Only enable windows where we expect to generate any solar to export
                pv_period = 0
                for minute in range(window_start - self.minutes_now, window_end - self.minutes_now, PREDICT_STEP):
                    pv_period += pv_forecast_minute_step.get(minute, 0)
                if pv_period < 0.01:
                    continue

                self.export_limits_best[window_n] = pack_export_limit(EXPORT_MODE_FREEZE)
                added += 1

            if not added:
                continue

            # Now we are exporting more solar, re-optimise any force export slots later in the day as
            # they may need their export level reducing given the battery now holds less stored solar.
            re_optimised = 0
            for window_n in range(record_export_windows):
                window_start = self.export_window_best[window_n]["start"]

                # Only force export slots (limit below the freeze sentinel) on this day, after first solar
                if window_start // (24 * 60) != day:
                    continue
                if window_start >= (self.minutes_now + self.end_record):
                    continue
                if window_start in self.manual_all_times:
                    continue
                if export_mode_of(self.export_limits_best[window_n]) != EXPORT_MODE_TARGET:
                    continue
                if window_start <= first_solar_minute:
                    continue
                if not self.allow_this_export_window(window_n):
                    continue
                no_freeze = self.export_freeze_over_car(window_start, self.export_window_best[window_n]["end"])
                if no_freeze and self.set_export_freeze_only:
                    continue

                new_soc, new_start, new_metric, new_cost, new_soc_min, new_soc_min_minute, new_keep, new_cycle, new_carbon, new_import, new_metric_plan = self.optimise_export(
                    window_n, record_export_windows, self.charge_limit_best, self.charge_window_best, self.export_window_best, self.export_limits_best, end_record=self.end_record, allow_freeze=not no_freeze
                )
                self.export_limits_best[window_n] = new_soc
                self.export_window_best[window_n]["start_orig"] = self.export_window_best[window_n].get("start_orig", self.export_window_best[window_n]["start"])
                set_window_start(self.export_window_best[window_n], new_start)
                re_optimised += 1

            # Simulate the final plan for this day on top of any days already kept and decide on the
            # final metric after the force exports have been re-optimised.
            new_metric, new_battery_value, new_cost, new_keep, new_cycle, new_carbon, new_import, new_export = self.run_prediction_metric(
                self.charge_limit_best, self.charge_window_best, self.export_window_best, self.export_limits_best, end_record=self.end_record
            )
            self.plan_write_debug(debug_mode, "plan_more_solar_{}.html".format(day), self.pv_forecast_minute_step, self.pv_forecast_minute10_step, self.load_minutes_step, self.load_minutes_step10, self.end_record)

            if (new_metric - best_metric) <= self.export_more_solar_threshold:
                self.log(
                    "Export more solar day {} enabled freeze export on {} idle solar window(s), re-optimised {} force export(s), metric {}{} (was {}{}, threshold {}{}) - keeping".format(
                        day, added, re_optimised, dp2(new_metric), curr, dp2(best_metric), curr, self.export_more_solar_threshold, curr
                    )
                )
                best_metric, best_cost, best_keep, best_cycle, best_carbon, best_import = new_metric, new_cost, new_keep, new_cycle, new_carbon, new_import
            else:
                self.log("Export more solar day {} rejected - metric {}{} exceeds {}{} by more than threshold {}{}, reverting".format(day, dp2(new_metric), curr, dp2(best_metric), curr, self.export_more_solar_threshold, curr))
                self.export_limits_best = orig_export_limits_best
                self.export_window_best = orig_export_window_best

        return best_metric, best_cost, best_keep, best_cycle, best_carbon, best_import

    def optimise_swap_export(self, record_charge_windows, record_export_windows, drop=False, debug_mode=False):
        """
        Swap optimisation tries to move export windows later
        """
        swapped_target = {}
        curr = self.currency_symbols[1]
        first = True

        if self.calculate_best_export and record_export_windows >= 2:
            swapped = True
            while swapped:
                selected_metric, selected_battery_value, selected_cost, selected_keep, selected_cycle, selected_carbon, selected_import, select_export = self.run_prediction_metric(
                    self.charge_limit_best, self.charge_window_best, self.export_window_best, self.export_limits_best, end_record=self.end_record
                )
                if first:
                    self.log(
                        "Swap export optimisation started metric {}{}, cost {}{}, battery_value {}kWh, min_improvement_swap {}{}".format(
                            dp2(selected_metric), curr, dp2(selected_cost), curr, dp2(selected_battery_value), self.metric_min_improvement_swap, curr
                        )
                    )
                first = False
                swapped = False

                for window_n_target in range(record_export_windows - 1, 0, -1):
                    previous_end_target = 0
                    if window_n_target > 0:
                        previous_end_target = self.export_window_best[window_n_target - 1]["end"]
                    window_start_target = self.export_window_best[window_n_target]["start"]
                    orig_start_target = self.export_window_best[window_n_target].get("start_orig", window_start_target)
                    window_length_target = self.export_window_best[window_n_target]["end"] - window_start_target
                    orig_length_target = self.export_window_best[window_n_target]["end"] - orig_start_target
                    export_limit_target = self.export_limits_best[window_n_target]
                    target_day = self.export_window_best[window_n_target]["start"] // 1440

                    if window_start_target in self.manual_all_times:
                        continue
                    if swapped_target.get(window_n_target, False):
                        # Skip if we already swapped this window
                        continue

                    # Can not swap into car charging slot
                    if not self.car_charging_from_battery and self.hit_uncancellable_car_window(window_start_target, self.export_window_best[window_n_target]["end"]):
                        continue

                    # Try to drop the target
                    if drop and export_mode_of(export_limit_target) != EXPORT_MODE_IDLE:
                        self.export_limits_best[window_n_target] = pack_export_limit(EXPORT_MODE_IDLE)
                        best_metric_drop, best_battery_value_drop, best_cost_drop, best_keep_drop, best_cycle_drop, best_carbon_drop, best_import_drop, best_export_drop = self.run_prediction_metric(
                            self.charge_limit_best, self.charge_window_best, self.export_window_best, self.export_limits_best, end_record=self.end_record
                        )
                        if best_metric_drop <= selected_metric:
                            if self.debug_enable:
                                self.log(
                                    "Drop export window {}, limit {} {}-{}, metric {}{}, cost {}{}, keep {}kWh, cycle {}kWh, carbon {}kg, import {}kWh".format(
                                        window_n_target,
                                        export_limit_target,
                                        self.time_abs_str(self.export_window_best[window_n_target]["start"]),
                                        self.time_abs_str(self.export_window_best[window_n_target]["end"]),
                                        best_metric_drop,
                                        curr,
                                        dp2(best_cost_drop),
                                        curr,
                                        dp2(best_keep_drop),
                                        dp2(best_cycle_drop),
                                        dp0(best_carbon_drop),
                                        dp2(best_import_drop),
                                    )
                                )
                            selected_metric = best_metric_drop
                            selected_battery_value = best_battery_value_drop
                            selected_cost = best_cost_drop
                            selected_keep = best_keep_drop
                            selected_cycle = best_cycle_drop
                            selected_carbon = best_carbon_drop
                            selected_import = best_import_drop
                            swapped = True
                            export_limit_target = pack_export_limit(EXPORT_MODE_IDLE)
                        else:
                            self.export_limits_best[window_n_target] = export_limit_target

                    if self.debug_enable:
                        self.log(
                            "Try target window {} {}-{} limit {} length {} orig_length {}".format(
                                window_n_target,
                                self.time_abs_str(self.export_window_best[window_n_target]["start"]),
                                self.time_abs_str(self.export_window_best[window_n_target]["end"]),
                                export_limit_target,
                                window_length_target,
                                orig_length_target,
                            )
                        )
                    # Try to swap into the target slot. A swap that is not kept is undone, so every
                    # partner is tried against the same plan: build each on its own copy of the limits
                    # and of the two windows it moves, queue them all as one batch, then read the results
                    # in partner order and keep the first that passes - the swap a one-at-a-time search
                    # would have stopped at.
                    trials = []
                    for window_n in range(max(window_n_target - 32, 0), max(window_n_target, 0), 1):
                        previous_end = 0
                        if window_n > 0:
                            previous_end = self.export_window_best[window_n - 1]["end"]
                        window_start = self.export_window_best[window_n]["start"]
                        window_start_orig = self.export_window_best[window_n].get("start_orig", window_start)
                        window_start_from_now = max(window_start, self.minutes_now)
                        window_length = self.export_window_best[window_n]["end"] - window_start_from_now
                        export_limit = self.export_limits_best[window_n]
                        window_day = self.export_window_best[window_n]["start"] // 1440

                        if window_start in self.manual_all_times:
                            continue

                        if target_day != window_day:
                            # Don't swap windows on different days
                            continue

                        if export_limit == export_limit_target and window_length == window_length_target:
                            # Don't swap if the windows are the same
                            continue

                        if export_mode_of(export_limit) == EXPORT_MODE_TARGET and window_length <= orig_length_target:
                            # Don't optimise a charge window that hits an export window if this is disallowed
                            if not self.allow_this_export_window(window_n_target):
                                continue

                            window_end = self.export_window_best[window_n]["end"]
                            window_end_target = self.export_window_best[window_n_target]["end"]
                            is_combined = False
                            if export_mode_of(export_limit_target) == EXPORT_MODE_TARGET and (window_length_target + window_length) <= orig_length_target:
                                # Full combine - the merged window does the work of both, so it needs the
                                # deeper target. A shallower one stops it short of what they exported (#6633)
                                limit_new = pack_export_limit(EXPORT_MODE_IDLE)
                                start_new = window_start_orig
                                limit_target_new = min(export_limit, export_limit_target, key=export_limit_sort_key)
                                start_target_new = window_end_target - (window_length + window_length_target)
                                is_combined = True
                            elif export_mode_of(export_limit_target) == EXPORT_MODE_TARGET and window_length_target < orig_length_target:
                                # Partial combine - move export time from this window into the target, so
                                # this window shrinks by what the target gains. Growing it instead pushed
                                # its start back into the slot before, through any manual override there (#5423)
                                amount_to_move = min(orig_length_target - window_length_target, window_length)
                                window_length_target_new = amount_to_move + window_length_target
                                window_length_new = window_length - amount_to_move
                                limit_new = min(export_limit, export_limit_target, key=export_limit_sort_key)
                                start_new = window_end - window_length_new
                                start_target_new = window_end_target - window_length_target_new
                                limit_target_new = limit_new
                                is_combined = True
                            else:
                                # Swap
                                if export_mode_of(export_limit_target) != EXPORT_MODE_IDLE and window_length < window_length_target:
                                    # Don't swap if we move a smaller window later
                                    continue

                                # Set the current window to off and optimise the swap window
                                limit_new = export_limit_target
                                start_new = max(window_end - window_length_target, previous_end)
                                limit_target_new = export_limit
                                start_target_new = max(window_end_target - window_length, previous_end_target)

                            try_export_limits = self.export_limits_best.copy()
                            try_export_limits[window_n] = limit_new
                            try_export_limits[window_n_target] = limit_target_new
                            try_export_window = self.export_window_best.copy()
                            try_export_window[window_n] = dict(self.export_window_best[window_n], start=start_new)
                            try_export_window[window_n_target] = dict(self.export_window_best[window_n_target], start=start_target_new)
                            handles = self.launch_run_prediction_metric(self.charge_limit_best, self.charge_window_best, try_export_window, try_export_limits, self.end_record)
                            trials.append((window_n, previous_end, window_length, export_limit, is_combined, limit_new, start_new, limit_target_new, start_target_new, handles))

                    for window_n, previous_end, window_length, export_limit, is_combined, limit_new, start_new, limit_target_new, start_target_new, handles in trials:
                        best_metric, best_battery_value, best_cost, best_keep, best_cycle, best_carbon, best_import, best_export = self.get_run_prediction_metric(handles)

                        if self.debug_enable:
                            self.log(
                                "Try to swap export combine {} window {} {}-{} previous end {} window_length {} limit {} with {} => {}-{} previous_end_target {} length_target {} limit_target {} metric {} (current best {}) cost {} keep {} cycle {} carbon {} import {}".format(
                                    is_combined,
                                    window_n,
                                    self.time_abs_str(start_new),
                                    self.time_abs_str(self.export_window_best[window_n]["end"]),
                                    self.time_abs_str(previous_end),
                                    window_length,
                                    export_limit,
                                    window_n_target,
                                    self.time_abs_str(start_target_new),
                                    self.time_abs_str(self.export_window_best[window_n_target]["end"]),
                                    self.time_abs_str(previous_end_target),
                                    window_length_target,
                                    export_limit_target,
                                    best_metric,
                                    dp2(selected_metric),
                                    dp2(best_cost),
                                    dp2(best_keep),
                                    dp2(best_cycle),
                                    dp0(best_carbon),
                                    dp2(best_import),
                                )
                            )

                        if ((selected_metric - best_metric) >= self.metric_min_improvement_swap) and (best_metric <= selected_metric or ((export_mode_of(export_limit_target) == EXPORT_MODE_IDLE or is_combined))):
                            if self.debug_enable:
                                self.log(
                                    "Swap export window {} {}-{} limit {} with {} => {}-{} metric {}{}, selected_metric {}{}, min_improvement_swap {}, cost {}{}, keep {}kWh, cycle {}kWh, carbon {}kg, import {}kWh".format(
                                        window_n,
                                        self.time_abs_str(start_new),
                                        self.time_abs_str(self.export_window_best[window_n]["end"]),
                                        export_limit,
                                        window_n_target,
                                        self.time_abs_str(start_target_new),
                                        self.time_abs_str(self.export_window_best[window_n_target]["end"]),
                                        best_metric,
                                        curr,
                                        selected_metric,
                                        curr,
                                        self.metric_min_improvement_swap,
                                        dp2(best_cost),
                                        curr,
                                        dp2(best_keep),
                                        dp2(best_cycle),
                                        dp0(best_carbon),
                                        dp2(best_import),
                                    )
                                )

                            # Apply the kept swap to the plan
                            self.export_limits_best[window_n] = limit_new
                            set_window_start(self.export_window_best[window_n], start_new)
                            self.export_limits_best[window_n_target] = limit_target_new
                            set_window_start(self.export_window_best[window_n_target], start_target_new)

                            # Update best
                            selected_metric = best_metric
                            selected_battery_value = best_battery_value
                            selected_cost = best_cost
                            selected_keep = best_keep
                            selected_cycle = best_cycle
                            selected_carbon = best_carbon
                            selected_import = best_import
                            swapped = True
                            swapped_target[window_n_target] = True
                            break

            self.log(
                "Swap export optimisation finished metric {}{}, cost {}{}, metric_keep {}kWh, cycle {}kWh, carbon {}kg, import {}kWh".format(
                    dp2(selected_metric), curr, dp2(selected_cost), curr, dp2(selected_keep), dp2(selected_cycle), dp0(selected_carbon), dp2(selected_import)
                )
            )

    def optimise_swap_charge(self, record_charge_windows, debug_mode=False):
        """
        Swap optimisation for charge windows.

        Single-window coordinate descent (optimise_charge_limit) cannot perform a move that
        turns one charge window off and another on when neither change improves the metric on
        its own - it only ever sees one window changing against a fixed background. This pass
        evaluates such pairwise moves directly: it exchanges the charge limits of two charge
        windows on the same day and keeps the swap only if it strictly lowers the overall
        metric. This lets the plan escape a local optimum where the same charge is better
        placed in a different (equal or similar priced) window - for example charging later,
        closer to when the energy is needed, or in a slot that interacts better with solar and
        export windows.

        Only strictly improving swaps are kept so the pass converges monotonically and can
        never make the plan worse.

        A target's partners are priced as one batch rather than one at a time. A swap that is not
        kept is undone, so every partner of a target is tried against the same plan and none
        depends on another; the results are then read in partner order and the first that passes is
        kept, which is the swap a one-at-a-time search would have stopped at.
        """
        curr = self.currency_symbols[1]

        if not (self.calculate_best_charge and record_charge_windows >= 2):
            return

        # Require a real improvement to keep a swap. The export swap's metric_min_improvement_swap
        # defaults negative (it deliberately breaks ties towards later windows) which for a
        # symmetric charge swap would let the metric increase and cause churn, so use a small
        # positive gate here: a swap is only kept if it lowers the metric by at least this amount.
        min_improvement_swap = 0.1

        swapped_target = {}
        swapped = True
        first = True
        while swapped:
            selected_metric, _, selected_cost, _, _, _, _, _ = self.get_run_prediction_metric(self.launch_run_prediction_metric(self.charge_limit_best, self.charge_window_best, self.export_window_best, self.export_limits_best, self.end_record))
            if first:
                self.log("Swap charge optimisation started metric {}{}, cost {}{}, min_improvement_swap {}{}".format(dp2(selected_metric), curr, dp2(selected_cost), curr, min_improvement_swap, curr))
            swapped = False
            first = False

            for window_n_target in range(record_charge_windows - 1, 0, -1):
                window_start_target = self.charge_window_best[window_n_target]["start"]
                charge_limit_target = self.charge_limit_best[window_n_target]
                target_day = window_start_target // 1440

                if window_start_target in self.manual_all_times:
                    continue
                if swapped_target.get(window_n_target, False):
                    # Only swap each target once per pass to avoid churn
                    continue
                if not self.allow_this_charge_window(window_n_target):
                    continue

                # Try swapping the charge limit with an earlier window on the same day. Every partner
                # is queued first, each on its own copy of the limits, so they run as one batch.
                trials = []
                for window_n in range(max(window_n_target - 32, 0), window_n_target, 1):
                    window_start = self.charge_window_best[window_n]["start"]
                    charge_limit = self.charge_limit_best[window_n]
                    window_day = window_start // 1440

                    if window_start in self.manual_all_times:
                        continue
                    if target_day != window_day:
                        # Don't swap windows on different days
                        continue
                    if charge_limit == charge_limit_target:
                        # Nothing to move between these two windows
                        continue
                    if not self.allow_this_charge_window(window_n):
                        continue

                    try_charge_limit = self.charge_limit_best.copy()
                    try_charge_limit[window_n] = charge_limit_target
                    try_charge_limit[window_n_target] = charge_limit
                    trials.append((window_n, charge_limit, self.launch_run_prediction_metric(try_charge_limit, self.charge_window_best, self.export_window_best, self.export_limits_best, self.end_record)))

                # Read the results in partner order and keep the first swap that passes
                for window_n, charge_limit, handles in trials:
                    best_metric, _, best_cost, _, _, _, _, _ = self.get_run_prediction_metric(handles)

                    if self.debug_enable:
                        self.log(
                            "Try to swap charge window {} limit {} with window {} limit {} => metric {} (current best {}) cost {}".format(window_n, charge_limit, window_n_target, charge_limit_target, dp2(best_metric), dp2(selected_metric), dp2(best_cost))
                        )

                    if best_metric < (selected_metric - min_improvement_swap):
                        if self.debug_enable:
                            self.log(
                                "Swap charge window {} limit {} with window {} limit {} metric {}{} (was {}{}), cost {}{}".format(
                                    window_n, charge_limit, window_n_target, charge_limit_target, dp2(best_metric), curr, dp2(selected_metric), curr, dp2(best_cost), curr
                                )
                            )
                        self.charge_limit_best[window_n] = charge_limit_target
                        self.charge_limit_best[window_n_target] = charge_limit
                        selected_metric = best_metric
                        selected_cost = best_cost
                        swapped = True
                        swapped_target[window_n_target] = True
                        break

            self.log("Swap charge optimisation finished metric {}{}, cost {}{}".format(dp2(selected_metric), curr, dp2(selected_cost), curr))

    def export_charge_slot_minutes(self):
        """
        The plan slot length that active exports clip charge windows out to, or 0 for no widening.

        With calculate_export_oncharge off a plan slot never both charges and exports (#6553), so each active
        export clips charges back to whole slots - see remove_intersecting_windows and the kernel's
        build_export_active. With it on, a slot may hold both and exports clip only what they cover.
        """
        # int: plan_interval_minutes comes from apps.yaml as written, and the kernel context holds an int32
        return 0 if self.calculate_export_oncharge else int(self.plan_interval_minutes)

    def allow_this_charge_window(self, charge_window_n):
        """
        Allowed to optimise this charge window?
        """
        window_start = self.charge_window_best[charge_window_n]["start"]
        if self.calculate_best_charge and (window_start not in self.manual_all_times):
            if not self.calculate_export_oncharge:
                hit_export = self.hit_charge_window(self.export_window_best, self.charge_window_best[charge_window_n]["start"], self.charge_window_best[charge_window_n]["end"])
                if hit_export >= 0 and export_mode_of(self.export_limits_best[hit_export]) != EXPORT_MODE_IDLE:
                    return False
            return True
        return False

    def allow_this_export_window(self, export_window_n):
        """
        Allowed to optimise this export window?
        """
        window_start = self.export_window_best[export_window_n]["start"]
        if self.calculate_best_export and (window_start not in self.manual_all_times):
            if not self.calculate_export_oncharge:
                hit_charge = self.hit_charge_window(self.charge_window_best, self.export_window_best[export_window_n]["start"], self.export_window_best[export_window_n]["end"])
                if hit_charge >= 0 and self.charge_limit_best[hit_charge] > 0.0:
                    # Check exact alignment of start and end times, as we allow export to replace entire charge window
                    if not ((self.export_window_best[export_window_n]["start"] <= self.charge_window_best[hit_charge]["start"]) and (self.export_window_best[export_window_n]["end"] >= self.charge_window_best[hit_charge]["end"])):
                        return False
            if not self.car_charging_from_battery and self.hit_uncancellable_car_window(self.export_window_best[export_window_n]["start"], self.export_window_best[export_window_n]["end"]):
                return False
            if not self.iboost_on_export and self.iboost_enable and self.iboost_plan and (self.hit_charge_window(self.iboost_plan, self.export_window_best[export_window_n]["start"], self.export_window_best[export_window_n]["end"]) >= 0):
                return False
            return True
        return False

    def optimise_detailed_pass(
        self,
        best_price_charge,
        best_price_export,
        best_price_charge_level,
        best_price_export_level,
        best_metric,
        best_cost,
        best_keep,
        best_soc_min,
        best_cycle,
        best_carbon,
        best_import,
        best_battery_value,
        record_charge_windows,
        record_export_windows,
        debug_mode=False,
    ):
        """
        Detailed optimisation of the charge and export windows
        """
        window_sorted, window_index, price_set, price_links = self.sort_window_by_price_combined(
            self.charge_window_best[:record_charge_windows], self.export_window_best[:record_export_windows], calculate_import_low_export=self.calculate_import_low_export, calculate_export_high_import=self.calculate_export_high_import
        )

        # Work out the lowest rate we charge at from the first pass
        lowest_price_charge = best_price_charge
        for price_key in price_set:
            links = price_links[price_key]
            for key in links:
                typ = window_index[key]["type"]
                window_n = window_index[key]["id"]
                if typ == "c" and (self.charge_limit_best[window_n] > self.reserve):
                    lowest_price_charge = min(self.charge_window_best[window_n]["average"], lowest_price_charge)

        # Optimise individual windows in the price band for charge/export
        # First optimise those at or below threshold highest to lowest (to turn down values)
        # then optimise those above the threshold lowest to highest (to turn up values)
        # Do the opposite for export.
        best_metric, best_battery_value, best_cost, best_keep, best_cycle, best_carbon, best_import, best_export = self.run_prediction_metric(
            self.charge_limit_best, self.charge_window_best, self.export_window_best, self.export_limits_best, end_record=self.end_record
        )
        curr = self.currency_symbols[1]
        self.log(
            "Starting detailed optimisation end_record {}, best_price_charge {}{}, best_price_export {}{}. lowest_price_charge {}{} with charge limits {}kWh and export limits {}kWh".format(
                self.time_abs_str(self.end_record + self.minutes_now), best_price_charge, curr, best_price_export, curr, lowest_price_charge, curr, self.charge_limit_best, self.export_limits_best
            )
        )

        # Run the fixed schedule once, then repeat just the trim/normal refinement pair until it
        # makes no change, capped at a few iterations. The one-shot "freeze" and "low" sub-passes are
        # structural and do not need repeating, but a normal/trim change can open up a further
        # improvement in an earlier window that a single sweep never revisits - repeating the pair
        # lets those cascade. Acceptance only ever keeps a better score - the plan metric for a charge
        # window, the metric plus the export threshold share for an export window - so the score stays
        # monotonic non-increasing and the extra iterations cannot make the plan worse on it. The raw metric
        # can rise when a shorter export is adopted, by no more than the threshold share that saves.
        base_sequence = ["trim_export", "trim_import", "freeze", "normal", "trim_export", "trim_import", "low"]
        refine_sequence = ["trim_export", "trim_import", "normal"]
        max_refine_iterations = 3
        base_len = len(base_sequence)
        refine_len = len(refine_sequence)
        changed_this_iteration = False

        for idx, pass_type in enumerate(base_sequence + refine_sequence * max_refine_iterations):
            # Stop early once a refinement pair changes nothing. Each pass derives its own iteration order
            # from price_set (see ordered_price_set below) rather than mutating it, so no restore is needed.
            if idx >= base_len and ((idx - base_len) % refine_len) == 0:
                if idx > base_len and not changed_this_iteration:
                    break
                changed_this_iteration = False

            start_at_low = False
            if pass_type in ["low", "trim_export"]:
                # Export trim sheds the least valuable (cheapest) export first, so walk price bands low to
                # high - the high-priced peak is only reduced if the cheaper slots cannot absorb the excess.
                ordered_price_set = list(reversed(price_set))
                start_at_low = True
            else:
                ordered_price_set = list(price_set)

            for price_key in ordered_price_set:
                links = price_links[price_key].copy()

                # Freeze/Trim pass should be done in time order (newest first)
                if pass_type in ["freeze", "trim_export", "trim_import"]:
                    links.reverse()

                printed_set = False

                for key in links:
                    typ = window_index[key]["type"]
                    window_n = window_index[key]["id"]

                    if typ in ["c", "cf"]:
                        # Store price set with window
                        self.charge_window_best[window_n]["set"] = price_key
                        window_start = self.charge_window_best[window_n]["start"]
                        price = self.charge_window_best[window_n]["average"]

                        # Freeze pass is just export freeze; the export trim pass does not touch charge
                        if pass_type in ["freeze", "trim_export"]:
                            continue

                        # Don't trim a window that is already off
                        if pass_type in ["trim_import"] and (self.charge_limit_best[window_n] == 0):
                            continue

                        # In normal don't do trimming of charge
                        if pass_type in ["normal"] and (self.charge_limit_best[window_n] == 100):
                            continue

                        # Don't allow charging if the price is above the threshold and not already selected during levelling
                        if (price_key > best_price_charge_level) and (self.charge_limit_best[window_n] == 0) and pass_type == "normal":
                            if self.debug_enable:
                                self.log("Skip high window {}, best limit {}, price_set {}, price {}{}, level {}{}".format(window_n, self.charge_limit_best[window_n], price_key, price, curr, best_price_charge_level, curr))
                            continue

                        if self.calculate_best_charge and (window_start not in self.manual_all_times):
                            if not printed_set and self.debug_enable:
                                self.log(
                                    "Optimise price set {}{}, pass {}, price {}{}, start_at_low {}, best_price_charge {}{}, best_metric {}{}, best_cost {}{}, best_cycle {}kWh, best_carbon {}kg, best_import {}kWh".format(
                                        price_key,
                                        curr,
                                        pass_type,
                                        price,
                                        curr,
                                        start_at_low,
                                        best_price_charge,
                                        curr,
                                        dp2(best_metric),
                                        curr,
                                        dp2(best_cost),
                                        curr,
                                        dp2(best_cycle),
                                        dp0(best_carbon),
                                        dp2(best_import),
                                    )
                                )
                                printed_set = True
                            average = self.charge_window_best[window_n]["average"]

                            # Don't optimise a charge window that hits an export window if this is disallowed
                            if not self.allow_this_charge_window(window_n):
                                continue

                            if (price_key > best_price_charge_level) and (self.charge_limit_best[window_n] == 0) and not pass_type == "low":
                                continue

                            n_best_soc, n_best_metric, n_best_cost, n_soc_min, n_soc_min_minute, n_best_keep, n_best_cycle, n_best_carbon, n_best_import, n_best_metric_plan = self.optimise_charge_limit(
                                window_n,
                                record_charge_windows,
                                self.charge_limit_best,
                                self.charge_window_best,
                                self.export_window_best,
                                self.export_limits_best,
                                end_record=self.end_record,
                                freeze_only=(typ == "cf"),
                                allow_freeze=True,
                            )
                            # The import trim pass may only reduce charge (charge to a lower SoC), never add it
                            trim_import_ok = pass_type != "trim_import" or n_best_soc < self.charge_limit_best[window_n]
                            if n_best_metric < best_metric and n_best_soc != self.charge_limit_best[window_n] and trim_import_ok:
                                # Only a strict improvement drives another full iteration. Equal-metric
                                # limit flips are still applied once (as before) but must not keep the
                                # iteration alive - re-running to chase them over-optimises the
                                # end_record proxy and can diverge from the post-clipping final metric.
                                changed_this_iteration = True
                                best_metric = n_best_metric
                                best_cost = n_best_cost
                                best_soc = n_best_soc
                                best_keep = n_best_keep
                                best_cycle = n_best_cycle
                                best_carbon = n_best_carbon
                                best_import = n_best_import
                                best_soc_min = n_soc_min
                                best_soc_min_minute = n_soc_min_minute
                                self.charge_limit_best[window_n] = best_soc
                                self.plan_write_debug(debug_mode, "plan_{}_charge_{}.html".format(pass_type, window_n), self.pv_forecast_minute_step, self.pv_forecast_minute10_step, self.load_minutes_step, self.load_minutes_step10, self.end_record)

                                if self.debug_enable:
                                    self.log(
                                        "Best charge limit pass {}, window {}, time {} - {}, cost {}{}, charge_limit {}kWh, (adjusted) min {} @ {} (min {} max {}) with metric {}{}, cost {}{}, cycle {}kWh, carbon {}kg, import {}kWh, windows {}".format(
                                            pass_type,
                                            window_n,
                                            self.time_abs_str(self.charge_window_best[window_n]["start"]),
                                            self.time_abs_str(self.charge_window_best[window_n]["end"]),
                                            average,
                                            curr,
                                            dp2(best_soc),
                                            dp2(best_soc_min),
                                            self.time_abs_str(best_soc_min_minute),
                                            self.best_soc_min,
                                            self.best_soc_max,
                                            dp2(best_metric),
                                            curr,
                                            dp2(best_cost),
                                            curr,
                                            dp2(best_cycle),
                                            dp0(best_carbon),
                                            dp2(best_import),
                                            calc_percent_limit(self.charge_limit_best, self.soc_max),
                                        )
                                    )
                    if typ in ["d", "df"]:
                        # Store price set with window
                        self.export_window_best[window_n]["set"] = price_key
                        window_start = self.export_window_best[window_n]["start"]
                        price = self.export_window_best[window_n]["average"]

                        # The import trim pass does not touch export windows
                        if pass_type in ["trim_import"]:
                            continue

                        # Ignore freeze pass if export freeze disabled
                        if not self.set_export_freeze and pass_type == "freeze":
                            continue

                        # Don't remove exports during freeze pass
                        if pass_type == "freeze" and export_limit_is_full_discharge(self.export_limits_best[window_n]):
                            continue

                        # Don't trim a window that is already off
                        if pass_type in ["trim_export"] and (export_mode_of(self.export_limits_best[window_n]) == EXPORT_MODE_IDLE):
                            continue

                        # In normal don't do trimming of export
                        if pass_type in ["normal"] and export_limit_is_full_discharge(self.export_limits_best[window_n]):
                            continue

                        # Do highest price first
                        # Second pass to tune down any excess exports only
                        if pass_type == "low" and (export_mode_of(self.export_limits_best[window_n]) == EXPORT_MODE_IDLE):
                            continue

                        # Don't trim freeze, that can be done in the freeze pass
                        if pass_type == "trim_export" and export_mode_of(self.export_limits_best[window_n]) == EXPORT_MODE_FREEZE:
                            continue

                        # Ignore prices below the threshold if not already selected during levelling
                        if (price_key < best_price_export_level) and (export_mode_of(self.export_limits_best[window_n]) == EXPORT_MODE_IDLE):
                            if self.debug_enable:
                                self.log("Skip low window {} best limit {} price_set {} price {} level {}".format(window_n, self.export_limits_best[window_n], price_key, price, best_price_export_level))
                            continue

                        # Freeze cancels nothing, so over a car slot only a full export may be tried - and a freeze-only trial is skipped
                        window = self.export_window_best[window_n]
                        no_freeze = self.export_freeze_over_car(window.get("start_orig", window["start"]), window["end"])
                        freeze_only = (typ == "df") or pass_type == "freeze"
                        if no_freeze and (freeze_only or self.set_export_freeze_only):
                            continue

                        if self.allow_this_export_window(window_n):
                            if not printed_set and self.debug_enable:
                                self.log(
                                    "Optimise price set {}{}, pass {}, price {}{}, start_at_low {}, best_price_export {}{}, level {}{}, best_metric {}{}, best_cost {}{}, best_cycle {}kWh, best_carbon {}kg, best_import {}kWh".format(
                                        price_key,
                                        curr,
                                        pass_type,
                                        price,
                                        curr,
                                        start_at_low,
                                        best_price_export,
                                        curr,
                                        best_price_export_level,
                                        curr,
                                        dp2(best_metric),
                                        curr,
                                        dp2(best_cost),
                                        curr,
                                        dp2(best_cycle),
                                        dp0(best_carbon),
                                        dp2(best_import),
                                    )
                                )
                                printed_set = True

                            if self.debug_enable:
                                self.log(
                                    "Optimise export window {} end_record {} best_price_charge {} best_price_export {} lowest_price_charge {} with charge limits {} export limits {}".format(
                                        window_n, self.time_abs_str(self.end_record + self.minutes_now), best_price_charge, best_price_export, lowest_price_charge, self.charge_limit_best, self.export_limits_best
                                    )
                                )
                            # Try to optimise the export window
                            keep_start = self.export_window_best[window_n]["start"]
                            set_window_start(self.export_window_best[window_n], self.export_window_best[window_n].get("start_orig", self.export_window_best[window_n]["start"]))
                            n_best_soc, n_best_start, n_best_metric, n_best_cost, n_soc_min, n_soc_min_minute, n_best_keep, n_best_cycle, n_best_carbon, n_best_import, n_best_metric_plan = self.optimise_export(
                                window_n,
                                record_export_windows,
                                self.charge_limit_best,
                                self.charge_window_best,
                                self.export_window_best,
                                self.export_limits_best,
                                end_record=self.end_record,
                                freeze_only=freeze_only,
                                allow_freeze=not no_freeze,
                            )
                            set_window_start(self.export_window_best[window_n], keep_start)
                            # The export trim pass may only reduce export, never add it, so the cheapest slots
                            # shed any levels over-export before the high-priced peak is touched. A reduction is
                            # a shallower discharge (higher SoC limit) and/or a smaller window (later start) -
                            # never a deeper discharge nor an earlier start (a bigger window exports more, even
                            # when the SoC limit rises). Off/freeze export no battery and force the start back to
                            # the full window, so they are exempt from the earlier-start check.
                            trim_export_ok = pass_type != "trim_export" or (export_limit_sort_key(n_best_soc) >= export_limit_sort_key(self.export_limits_best[window_n]) and (export_limit_exports_no_battery(n_best_soc) or n_best_start >= keep_start))
                            # Compare on metric plus each setting's share of the export threshold, as optimise_export
                            # ranked them, so a shorter export that saves more share than it gives up is adopted
                            window_end = self.export_window_best[window_n]["end"]
                            held_score = best_metric + self.export_threshold_penalty(self.export_limits_best[window_n], keep_start, window_end)
                            new_score = n_best_metric + self.export_threshold_penalty(n_best_soc, n_best_start, window_end)
                            changed = n_best_soc != self.export_limits_best[window_n] or n_best_start != self.export_window_best[window_n]["start"]
                            # A held export that no longer earns its keep in the central forecast is let go even when
                            # the new choice scores worse on the blended metric - optimise_export would never pick it (#5969)
                            if changed and trim_export_ok and (new_score < held_score or self.export_setting_fails_gate(window_n, self.export_limits_best[window_n], keep_start, self.end_record)):
                                # Only a strict improvement drives another refinement iteration (see
                                # the charge block above for why equal-metric flips must not).
                                changed_this_iteration = True
                                best_metric = n_best_metric
                                best_cost = n_best_cost
                                best_soc = n_best_soc
                                best_start = n_best_start
                                best_keep = n_best_keep
                                best_cycle = n_best_cycle
                                best_carbon = n_best_carbon
                                best_import = n_best_import
                                best_soc_min = n_soc_min
                                best_soc_min_minute = n_soc_min_minute
                                self.export_limits_best[window_n] = best_soc
                                self.export_window_best[window_n]["start_orig"] = self.export_window_best[window_n].get("start_orig", self.export_window_best[window_n]["start"])
                                set_window_start(self.export_window_best[window_n], best_start)

                                self.plan_write_debug(debug_mode, "plan_{}_export_{}.html".format(pass_type, window_n), self.pv_forecast_minute_step, self.pv_forecast_minute10_step, self.load_minutes_step, self.load_minutes_step10, self.end_record)

                                if self.debug_enable:
                                    self.log(
                                        "Best export limit window {}, time {} - {}, cost {}{}. export_limit {}kWh, (adjusted) min {}kWh @ {} (min {}kWh) with metric {}{}, cost {}{}, cycle {}kWh, carbon {}kg, import {}kWh".format(
                                            window_n,
                                            self.time_abs_str(self.export_window_best[window_n]["start"]),
                                            self.time_abs_str(self.export_window_best[window_n]["end"]),
                                            price,
                                            curr,
                                            best_soc,
                                            dp2(best_soc_min),
                                            self.time_abs_str(best_soc_min_minute),
                                            self.best_soc_min,
                                            dp2(best_metric),
                                            curr,
                                            dp2(best_cost),
                                            curr,
                                            dp2(best_cycle),
                                            dp0(best_carbon),
                                            dp2(best_import),
                                        )
                                    )
            # Log set of charge and export windows - the full window list is long and repeats after
            # every pass, so it is debug only
            if self.calculate_best_charge and self.debug_enable:
                self.log(
                    "Best charge windows best_metric {}{}, best_cost {}{}, best_carbon {}kg, best_import {}kWh, metric_keep {}kWh, end_record {}, windows {}".format(
                        dp2(best_metric),
                        curr,
                        dp2(best_cost),
                        curr,
                        dp0(best_carbon),
                        dp2(best_import),
                        dp2(best_keep),
                        self.time_abs_str(self.end_record + self.minutes_now),
                        self.window_as_text(self.charge_window_best, calc_percent_limit(self.charge_limit_best, self.soc_max), ignore_min=True),
                    )
                )

            if self.calculate_best_export and self.debug_enable:
                self.log(
                    "Best export windows best_metric {}{}, best_cost {}{}, best_carbon {}kg, best_import {}kWh, metric_keep {}kWh, end_record {}, windows {}".format(
                        dp2(best_metric),
                        curr,
                        dp2(best_cost),
                        curr,
                        dp0(best_carbon),
                        dp2(best_import),
                        dp2(best_keep),
                        self.time_abs_str(self.end_record + self.minutes_now),
                        self.window_as_text(self.export_window_best, self.export_limits_best, ignore_max=True),
                    )
                )

        # Update price levels for final plan
        best_price_charge, best_price_export, best_price_charge_level, best_price_export_level = self.find_price_levels(price_set, price_links, window_index, self.charge_limit_best, self.charge_window_best, self.export_window_best, self.export_limits_best)
        self.rate_best_cost_threshold_charge = best_price_charge
        self.rate_best_cost_threshold_export = best_price_export

        self.plan_write_debug(debug_mode, "plan_main_first.html", self.pv_forecast_minute_step, self.pv_forecast_minute10_step, self.load_minutes_step, self.load_minutes_step10, self.end_record)
        return best_metric, best_cost, best_keep, best_soc_min, best_cycle, best_carbon, best_import, best_battery_value

    def charge_window_before(self, start, record_charge_windows):
        """The charge window in the record with the latest end at or before start, or -1 when there is none."""
        found = -1
        for window_n in range(min(record_charge_windows, len(self.charge_window_best))):
            window_end = self.charge_window_best[window_n]["end"]
            if window_end <= start and (found < 0 or window_end >= self.charge_window_best[found]["end"]):
                found = window_n
        return found

    def central_gate_metric(self, charge_limit, export_window, export_limits):
        """The plan's export_gate_metric: its central-forecast metric without metric_keep, from one nominal simulation.

        The gate reads only the run's totals, so no SoC series is built. run_prediction overwrites predict_soc (left
        empty without a series), car_charging_soc_next and the iBoost state, so they are put back as they were, as
        run_prediction_metric does for its other scenarios.
        """
        saved_state = (self.predict_soc, self.car_charging_soc_next, self.iboost_next, self.iboost_running, self.iboost_running_solar, self.iboost_running_full)
        try:
            cost, import_kwh_battery, import_kwh_house, export_kwh, _, soc, _, battery_cycle, _, final_iboost, final_carbon_g = self.run_prediction(
                charge_limit, self.charge_window_best, export_window, export_limits, False, end_record=self.end_record, series=False
            )
        finally:
            self.predict_soc, self.car_charging_soc_next, self.iboost_next, self.iboost_running, self.iboost_running_solar, self.iboost_running_full = saved_state
        return self.export_gate_metric(self.end_record, cost, soc, final_iboost, battery_cycle, final_carbon_g, import_kwh_battery, import_kwh_house, export_kwh)

    def optimise_export_with_charge(self, record_charge_windows, record_export_windows, best_metric, best_cost, best_keep, best_cycle, best_carbon, best_import, debug_mode=False):
        """
        Raise a charge and re-fit the export it feeds together (GH#6650).

        With combine_export_slots a flat export rate leaves one export window per import rate block, as long as 17
        hours. Its export is a full discharge from a start time optimise_export picks, so how much the charge before
        it is worth depends on when that export starts, and the other way round. Every other pass moves one window at
        a time: a higher charge with the export left late cannot be sold, and an earlier export without the charge
        runs the battery flat before the evening peak, so each move alone scores worse and the plan stays short of a
        profitable cycle. This tries the pair together: for each target export, a few higher limits on the charge
        window before it, with the export re-optimised for each. A trial is kept when its score (the metric plus the
        export's share of the threshold, as the detailed pass ranks exports) beats the held plan's by the threshold
        optimise_charge_limit sets for that charge window, and the central forecast gains too, judged as optimise_export
        gates an export: export_gate_metric, which leaves out metric_keep (#2984), plus the export's gate share (#5969).
        The best such trial is taken.

        Split export windows are short enough for the single-window passes to walk there step by step, and searching
        pairs across all of them would cost far more, so this runs only with combine_export_slots.

        Returns the plan's metric, cost, keep, cycle, carbon and import, scored afresh whenever the pass got as far as
        scoring the plan (the swap passes before it leave the values passed in out of date).
        """
        if not (self.combine_export_slots and self.calculate_best_charge and self.calculate_best_export) or self.set_charge_freeze_only:
            return best_metric, best_cost, best_keep, best_cycle, best_carbon, best_import

        top = self.soc_max
        if self.best_soc_max > 0:
            top = min(top, self.best_soc_max)

        held = None  # The plan as it stands, scored on the first export the move applies to
        held_gate = None  # Its central-forecast gate metric, until a move changes it

        for export_n in range(min(record_export_windows, len(self.export_window_best))):
            if export_mode_of(self.export_limits_best[export_n]) != EXPORT_MODE_TARGET or not self.allow_this_export_window(export_n):
                continue
            window = self.export_window_best[export_n]
            start_orig = window.get("start_orig", window["start"])
            keep_start = window["start"]
            # An export that already runs from its window's start cannot move earlier, so raising the charge alone,
            # which the charge passes try, covers it
            if keep_start <= start_orig:
                continue
            # Freeze cancels nothing, so over a car slot only a full export may be tried, which freeze-only forbids
            # (as the detailed pass skips it)
            no_freeze = self.export_freeze_over_car(start_orig, window["end"])
            if no_freeze and self.set_export_freeze_only:
                continue
            charge_n = self.charge_window_before(start_orig, record_charge_windows)
            if charge_n < 0 or not self.allow_this_charge_window(charge_n):
                continue
            charge_window = self.charge_window_best[charge_n]
            # Another forced export between the charge and this one would sell the extra energy first (a freeze holds it)
            if any(
                other_n != export_n and export_mode_of(self.export_limits_best[other_n]) == EXPORT_MODE_TARGET and self.export_window_best[other_n]["end"] > charge_window["end"] and self.export_window_best[other_n]["start"] < start_orig
                for other_n in range(min(record_export_windows, len(self.export_window_best)))
            ):
                continue
            held_limit = self.charge_limit_best[charge_n]
            # optimise_charge_limit's grid and threshold for this window: its step doubles for a window of one plan
            # interval or less, and the improvement it asks scales with the window's length
            window_size = charge_window["end"] - charge_window["start"]
            soc_step = self.charge_soc_step() * 2 if window_size <= self.plan_interval_minutes else self.charge_soc_step()
            min_improvement = self.metric_min_improvement * window_size / float(self.plan_interval_minutes)
            # Only raise a charge the plan already makes; opening a new one is the levels pass's call
            if held_limit <= self.reserve or (top - held_limit) < soc_step:
                continue
            # The running charge's target is fixed for this planner run (see optimise_charge_limit)
            if self.charge_keep_target is not None and charge_window["start"] <= self.minutes_now < charge_window["end"]:
                continue

            if held is None:
                held = self.run_prediction_metric(self.charge_limit_best, self.charge_window_best, self.export_window_best, self.export_limits_best, end_record=self.end_record)
            held_share = self.export_threshold_penalty(self.export_limits_best[export_n], keep_start, window["end"])
            held_score = held[0] + held_share
            # A quarter, half, three quarters and all of the way up, on the grid counted down from the top
            try_limits = []
            for step in range(1, 5):
                try_limit = dp2(top - round((top - held_limit) * (4 - step) / 4.0 / soc_step) * soc_step)
                if try_limit > held_limit and try_limit not in try_limits:
                    try_limits.append(try_limit)
            trials = []
            for try_limit in try_limits:
                try_charge_limit = list(self.charge_limit_best)
                try_charge_limit[charge_n] = try_limit
                set_window_start(window, start_orig)
                result = self.optimise_export(export_n, record_export_windows, try_charge_limit, self.charge_window_best, self.export_window_best, self.export_limits_best, end_record=self.end_record, allow_freeze=not no_freeze)
                set_window_start(window, keep_start)
                # The plan's own metric, not the one optimise_export ranks with: that carries small nudges to off and 0%
                n_export, n_start, _, _, _, _, _, _, _, _, n_metric = result
                share = self.export_threshold_penalty(n_export, n_start, window["end"])
                score = n_metric + share
                if self.debug_enable:
                    self.log("Joint charge/export: charge window {} at {}kWh with export window {} {} from {} scores {} (held {})".format(charge_n, dp2(try_limit), export_n, n_export, self.time_abs_str(n_start), dp2(score), dp2(held_score)))
                if score < held_score - min_improvement:
                    trials.append((score, try_limit, n_export, n_start))

            # Best first; take the first the central forecast also pays for. One that wins only in the PV10 or PV90
            # scenario is the bet the export gate refuses (#5969)
            held_gate_share = self.export_gate_share(self.export_limits_best[export_n], keep_start, window["end"])
            chosen = None
            for score, try_limit, n_export, n_start in sorted(trials, key=lambda trial: trial[0]):
                if held_gate is None:
                    held_gate = self.central_gate_metric(self.charge_limit_best, self.export_window_best, self.export_limits_best)
                try_charge_limit = list(self.charge_limit_best)
                try_charge_limit[charge_n] = try_limit
                try_export_window = list(self.export_window_best)
                try_export_window[export_n] = dict(window, start=n_start, start_orig=start_orig)
                try_export_limits = list(self.export_limits_best)
                try_export_limits[export_n] = n_export
                try_gate = self.central_gate_metric(try_charge_limit, try_export_window, try_export_limits) + self.export_gate_share(n_export, n_start, window["end"])
                if try_gate < held_gate + held_gate_share - min_improvement:
                    chosen = (score, try_limit, n_export, n_start)
                    break
                if self.debug_enable:
                    self.log("Joint charge/export: charge window {} at {}kWh with export window {} refused, central forecast {} against {}".format(charge_n, dp2(try_limit), export_n, dp2(try_gate), dp2(held_gate + held_gate_share)))
            if not chosen:
                continue

            score, try_limit, n_export, n_start = chosen
            self.log(
                "Joint charge/export: charge window {} {} - {} raised from {}kWh to {}kWh with export window {} {} - {} as {}, score {} was {}".format(
                    charge_n,
                    self.time_abs_str(charge_window["start"]),
                    self.time_abs_str(charge_window["end"]),
                    dp2(held_limit),
                    dp2(try_limit),
                    export_n,
                    self.time_abs_str(n_start),
                    self.time_abs_str(window["end"]),
                    n_export,
                    dp2(score),
                    dp2(held_score),
                )
            )
            self.charge_limit_best[charge_n] = try_limit
            self.export_limits_best[export_n] = n_export
            window["start_orig"] = start_orig
            set_window_start(window, n_start)
            # The next export is judged against the plan with this move in it
            held = self.run_prediction_metric(self.charge_limit_best, self.charge_window_best, self.export_window_best, self.export_limits_best, end_record=self.end_record)
            held_gate = None
            self.plan_write_debug(debug_mode, "plan_joint_{}_{}.html".format(charge_n, export_n), self.pv_forecast_minute_step, self.pv_forecast_minute10_step, self.load_minutes_step, self.load_minutes_step10, self.end_record)

        if held is None:
            return best_metric, best_cost, best_keep, best_cycle, best_carbon, best_import
        # held scores the plan as it now stands, and its run left predict_soc and the other nominal-run results
        # describing it: the trials run as batches, which do not touch them, and central_gate_metric puts them back
        best_metric, _, best_cost, best_keep, best_cycle, best_carbon, best_import, _ = held
        return best_metric, best_cost, best_keep, best_cycle, best_carbon, best_import

    def optimise_levels_pass(self, best_metric, metric_keep, debug_mode=False):
        """
        Select the charge and export price levels and create the high level plan
        """
        curr = self.currency_symbols[1]
        record_charge_windows = max(self.max_charge_windows(self.end_record + self.minutes_now, self.charge_window_best), 1)
        record_export_windows = max(self.max_charge_windows(self.end_record + self.minutes_now, self.export_window_best), 1)

        window_sorted, window_index, price_set, price_links = self.sort_window_by_price_combined(
            self.charge_window_best[:record_charge_windows], self.export_window_best[:record_export_windows], calculate_import_low_export=self.calculate_import_low_export, calculate_export_high_import=self.calculate_export_high_import
        )

        best_cost = best_metric
        best_keep = metric_keep
        best_cycle = 0
        best_carbon = 0
        best_import = 0
        best_soc_min = 0
        best_battery_value = 0
        fast_mode = self.get_arg("enable_fast_mode_levels", True)
        enable_coarse_fine = self.get_arg("enable_coarse_fine_levels", True)
        tried_list = {}  # Track tried combinations

        start_time = time.time()
        self.log("Optimise levels pass started at {}".format(time.strftime("%Y-%m-%d %H:%M:%S", time.localtime(start_time))))

        # Optimise all windows by picking a price threshold default
        if price_set and self.calculate_best_charge and self.charge_window_best:
            self.log("Optimise all windows, total charge {} export {}".format(record_charge_windows, record_export_windows))
            self.optimise_charge_windows_reset(reset_all=True)
            self.optimise_charge_windows_manual()
            (
                self.charge_limit_best,
                self.export_limits_best,
                best_metric,
                best_cost,
                best_keep,
                best_soc_min,
                best_cycle,
                best_carbon,
                best_import,
                best_battery_value,
                tried_list,
                levels_score,
                best_max_charge_slots,
                best_max_export_slots,
            ) = self.optimise_charge_limit_price_threads(
                price_set,
                price_links,
                window_index,
                record_charge_windows,
                record_export_windows,
                self.charge_limit_best,
                self.charge_window_best,
                self.export_window_best,
                self.export_limits_best,
                end_record=self.end_record,
                fast=fast_mode,
                quiet=False if debug_mode else True,
                enable_coarse_fine=enable_coarse_fine,
            )

            self.plan_write_debug(debug_mode, "plan_pre_levels.html", self.pv_forecast_minute_step, self.pv_forecast_minute10_step, self.load_minutes_step, self.load_minutes_step10, self.end_record)

            if self.calculate_regions:
                region_size = int(16 * 60)
                min_region_size = int(120)
                while region_size >= min_region_size:
                    # step_size = int(max(region_size / 2, min_region_size))
                    step_size = region_size
                    fast_mode = not (region_size == min_region_size)
                    for region in range(0, self.end_record + self.minutes_now, step_size):
                        region_start = max(self.end_record + self.minutes_now - region - region_size, 0)
                        region_end = min(region_start + region_size, self.end_record + self.minutes_now)

                        if region_end < self.minutes_now:
                            continue

                        (
                            self.charge_limit_best,
                            self.export_limits_best,
                            best_metric,
                            best_cost,
                            best_keep,
                            best_soc_min,
                            best_cycle,
                            best_carbon,
                            best_import,
                            best_battery_value,
                            tried_list,
                            levels_score,
                            best_max_charge_slots,
                            best_max_export_slots,
                        ) = self.optimise_charge_limit_price_threads(
                            price_set,
                            price_links,
                            window_index,
                            record_charge_windows,
                            record_export_windows,
                            self.charge_limit_best,
                            self.charge_window_best,
                            self.export_window_best,
                            self.export_limits_best,
                            end_record=self.end_record,
                            region_start=region_start,
                            region_end=region_end,
                            fast=fast_mode,
                            quiet=True,
                            best_metric=best_metric,
                            best_cost=best_cost,
                            best_keep=best_keep,
                            best_soc_min=best_soc_min,
                            best_cycle=best_cycle,
                            best_import=best_import,
                            best_carbon=best_carbon,
                            best_battery_value=best_battery_value,
                            tried_list=tried_list,
                            levels_score=levels_score,
                            enable_coarse_fine=enable_coarse_fine,
                            best_max_charge_slots=best_max_charge_slots,
                            best_max_export_slots=best_max_export_slots,
                        )
                        # Reached the end of the window
                        if self.end_record + self.minutes_now - region - region_size < 0:
                            break

                    self.log(">> Region optimisation pass width {} gives best_metric {}{}, best_cost {}{}, best_cycle {}kWh, best_import {}kWh".format(region_size, dp2(best_metric), curr, dp2(best_cost), curr, dp2(best_cycle), dp2(best_import)))
                    self.plan_write_debug(debug_mode, "plan_levels_{}.html".format(region_size), self.pv_forecast_minute_step, self.pv_forecast_minute10_step, self.load_minutes_step, self.load_minutes_step10, self.end_record)
                    region_size = int(region_size / 2)

        best_price_charge, best_price_export, best_price_charge_level, best_price_export_level = self.find_price_levels(price_set, price_links, window_index, self.charge_limit_best, self.charge_window_best, self.export_window_best, self.export_limits_best)
        self.rate_best_cost_threshold_charge = best_price_charge
        self.rate_best_cost_threshold_export = best_price_export

        # Set the new end record and blackout period based on the levelling
        self.end_record = self.record_length(self.charge_window_best, self.charge_limit_best, best_price_charge)

        self.log("Optimise levels pass ended at {}, duration {:.1f} seconds tried {} combinations".format(time.strftime("%Y-%m-%d %H:%M:%S", time.localtime(time.time())), time.time() - start_time, len(tried_list)))

        self.log(
            "Set best_price_charge_level {}{}, best_price_export_level {}{}, best_price_charge {}{}, best_cost_export {}{}, best_metric {}{}, best_keep {}kWh, best_cycle {}kWh, best_carbon {}kg, best_import {}kWh".format(
                dp2(best_price_charge_level), curr, dp2(best_price_export_level), curr, dp2(best_price_charge), curr, dp2(best_price_export), curr, dp2(best_metric), curr, dp2(best_keep), dp2(best_cycle), dp0(best_carbon), dp2(best_import)
            )
        )
        self.plan_write_debug(debug_mode, "plan_levels.html", self.pv_forecast_minute_step, self.pv_forecast_minute10_step, self.load_minutes_step, self.load_minutes_step10, self.end_record)
        return best_price_charge, best_price_export, best_price_charge_level, best_price_export_level, best_metric, best_cost, best_keep, best_soc_min, best_cycle, best_carbon, best_import, best_battery_value

    def optimise_all_windows(self, best_metric, metric_keep, debug_mode=False):
        """
        Optimise all windows, both charge and export in rate order
        """

        # Create levels
        best_price_charge, best_price_export, best_price_charge_level, best_price_export_level, best_metric, best_cost, best_keep, best_soc_min, best_cycle, best_carbon, best_import, best_battery_value = self.optimise_levels_pass(
            best_metric, metric_keep, debug_mode
        )

        # Clear out windows not inside record and apply manual overrides
        self.optimise_charge_windows_reset(reset_all=False)
        self.optimise_charge_windows_manual()
        record_charge_windows = max(self.max_charge_windows(self.end_record + self.minutes_now, self.charge_window_best), 1)
        record_export_windows = max(self.max_charge_windows(self.end_record + self.minutes_now, self.export_window_best), 1)

        # Swaps
        # self.optimise_swap_export(record_charge_windows, record_export_windows, debug_mode=debug_mode, drop=False)
        # self.plan_write_debug(debug_mode, "plan_swap_levels.html", self.pv_forecast_minute_step, self.pv_forecast_minute10_step, self.load_minutes_step, self.load_minutes_step10, self.end_record)

        # Perform detailed optimisation
        best_metric, best_cost, best_keep, best_soc_min, best_cycle, best_carbon, best_import, best_battery_value = self.optimise_detailed_pass(
            best_price_charge,
            best_price_export,
            best_price_charge_level,
            best_price_export_level,
            best_metric,
            best_cost,
            best_keep,
            best_soc_min,
            best_cycle,
            best_carbon,
            best_import,
            best_battery_value,
            record_charge_windows,
            record_export_windows,
            debug_mode=debug_mode,
        )
        # Re-optimise each window of the settled plan. calculate_second_pass lifts the window budget so
        # every window in the record is revisited rather than just the near-term ones (slower).
        best_metric, best_cost, best_keep, best_cycle, best_carbon, best_import = self.optimise_plan_pass(self.end_record, budget=0 if self.calculate_second_pass else PLAN_PASS_WINDOW_BUDGET, debug_mode=debug_mode)

        # Export more solar - enable freeze export on idle solar windows if it doesn't cost too much
        if self.export_more_solar:
            best_metric, best_cost, best_keep, best_cycle, best_carbon, best_import = self.optimise_solar(best_metric, best_cost, best_keep, best_cycle, best_carbon, best_import, record_export_windows, debug_mode=debug_mode)

        # Swaps run once all other passes have settled. The export swap can only defer an export that
        # already exists when it runs, and the plan pass and solar pass both turn exports on - on the
        # budgeted plan pass the windows it reaches are the near-term ones, so the exports it adds are at
        # the front, exactly the ones the swap exists to push back. Running the swap before them left
        # those pinned in place (#4478). The charge swap follows for the mirror-image reason: a
        # strictly-improving pairwise charge move must not be subsequently undone by a non-monotonic pass.
        self.optimise_swap_export(record_charge_windows, record_export_windows, debug_mode=debug_mode)
        self.plan_write_debug(debug_mode, "plan_swap_final.html", self.pv_forecast_minute_step, self.pv_forecast_minute10_step, self.load_minutes_step, self.load_minutes_step10, self.end_record)
        self.optimise_swap_charge(record_charge_windows, debug_mode=debug_mode)

        # A long combined export and the charge before it can need to move together (GH#6650). This runs after the swaps,
        # which can move an export out of the charge window that would otherwise keep the charge from being optimised
        best_metric, best_cost, best_keep, best_cycle, best_carbon, best_import = self.optimise_export_with_charge(record_charge_windows, record_export_windows, best_metric, best_cost, best_keep, best_cycle, best_carbon, best_import, debug_mode=debug_mode)

        # The last word on export length: the levels and swap passes can leave an export under the minimum (GH#6434)
        if self.drop_short_exports():
            best_metric, _, best_cost, best_keep, best_cycle, best_carbon, best_import, _ = self.run_prediction_metric(self.charge_limit_best, self.charge_window_best, self.export_window_best, self.export_limits_best, end_record=self.end_record)

        self.plan_write_debug(debug_mode, "plan_raw.html", self.pv_forecast_minute_step, self.pv_forecast_minute10_step, self.load_minutes_step, self.load_minutes_step10, self.end_record)

        # Return
        return best_metric, best_cost, best_keep, best_cycle, best_carbon, best_import

    def optimise_charge_windows_manual(self):
        """
        Apply manual window overrides to the plan
        """
        if self.charge_window_best and self.calculate_best_charge:
            for window_n in range(len(self.charge_window_best)):
                if self.charge_window_best[window_n]["start"] in self.manual_demand_times:
                    self.charge_limit_best[window_n] = 0
                elif self.charge_window_best[window_n]["start"] in self.manual_export_times:
                    self.charge_limit_best[window_n] = 0
                elif self.charge_window_best[window_n]["start"] in self.manual_freeze_export_times:
                    self.charge_limit_best[window_n] = 0
                elif self.charge_window_best[window_n]["start"] in self.manual_charge_times:
                    if self.set_charge_freeze_only:
                        # A manual "charge now" request can't be honoured as a grid charge when the
                        # user has said Predbat may only ever freeze charge - optimise_charge_limit's
                        # own search already respects this, so a manual override doing otherwise
                        # would be the one path where the plan assumes an import that execution
                        # refuses to perform. Clamp to freeze charge, the closest available
                        # approximation of "charge/hold what you can right now", rather than dropping
                        # the override entirely (mirrors the manual export clamp for #4690).
                        self.log("Warn: Manual charge time {} clamped to freeze charge as set_charge_freeze_only is enabled".format(self.time_abs_str(self.charge_window_best[window_n]["start"])))
                        self.charge_limit_best[window_n] = self.reserve
                    else:
                        self.charge_limit_best[window_n] = self.soc_max
                elif self.charge_window_best[window_n]["start"] in self.manual_freeze_charge_times:
                    self.charge_limit_best[window_n] = self.reserve

        if self.export_window_best and self.calculate_best_export:
            for window_n in range(len(self.export_window_best)):
                if self.export_window_best[window_n]["start"] in self.manual_demand_times:
                    self.export_limits_best[window_n] = pack_export_limit(EXPORT_MODE_IDLE)
                elif self.export_window_best[window_n]["start"] in self.manual_export_times:
                    if self.set_export_freeze_only:
                        # A manual "export now" request can't be honoured as an active export when
                        # the user has said Predbat may only ever freeze export, never force it - the
                        # optimiser's own search already respects this (optimise_export's loop_options
                        # excludes every active target when set_export_freeze_only is set), so a
                        # manual override doing the same silently was the one path where the plan
                        # ended up assuming charging was disabled (Freeze Export) while execution left
                        # it enabled (Hold Export) - see #4690. Clamp to freeze instead of dropping the
                        # override entirely, since freeze is the closest available approximation of
                        # "export what you can right now".
                        self.log("Warn: Manual export time {} clamped to freeze export as set_export_freeze_only is enabled".format(self.time_abs_str(self.export_window_best[window_n]["start"])))
                        self.export_limits_best[window_n] = pack_export_limit(EXPORT_MODE_FREEZE)
                    else:
                        # A manual export is a full discharge at full power - target 0%
                        self.export_limits_best[window_n] = pack_export_limit(EXPORT_MODE_TARGET, 0)
                elif self.export_window_best[window_n]["start"] in self.manual_freeze_export_times:
                    if not self.set_export_freeze:
                        # set_export_freeze is False either because execute.py forced it off for an
                        # inverter whose INVERTER_DEF says support_discharge_freeze is False, or because
                        # the user turned off the non-expert "Set Export Freeze" switch - but this
                        # override wrote a freeze anyway, so the plan assumed a hold that will not
                        # happen. Drop to demand rather than a forced export: the user asked to hold
                        # the battery, and exporting it is the opposite of that request (GH#4892).
                        self.log("Warn: Manual freeze export time {} dropped to demand as set_export_freeze is disabled (inverter capability or user setting)".format(self.time_abs_str(self.export_window_best[window_n]["start"])))
                        self.export_limits_best[window_n] = pack_export_limit(EXPORT_MODE_IDLE)
                    else:
                        self.export_limits_best[window_n] = pack_export_limit(EXPORT_MODE_FREEZE)

    def prefill_charge_limit_best(self):
        """
        Pre-fill the best charge limits from the inverter's current charge limit, one per charge
        window. This is what the plan uses for any window Predbat is not optimising itself, so with
        set_charge_freeze_only on the limit is clamped to a freeze here too - otherwise the plan and
        the prediction would assume a grid charge that execute_plan's safeguard then refuses to
        perform, and the plan would be scored against an import that never happens.
        """
        charge_limit = self.current_charge_limit * self.soc_max / 100.0
        if self.set_charge_freeze_only:
            charge_limit = min(charge_limit, self.reserve)
        self.charge_limit_best = [charge_limit for i in range(len(self.charge_window_best))]

    def optimise_charge_windows_reset(self, reset_all):
        """
        Reset the charge windows to min

        Parameters:
        - reset_all (bool): If True, reset all charge windows. If False, reset only the charge windows that are in the record window.

        Returns:
        None
        """
        if self.charge_window_best and self.calculate_best_charge:
            # Set all to max
            for window_n in range(len(self.charge_window_best)):
                if self.charge_window_best[window_n]["start"] < (self.minutes_now + self.end_record):
                    if reset_all:
                        self.charge_limit_best[window_n] = 0.0
                else:
                    # Windows beyond the record window are parked at a full charge on the assumption
                    # that Predbat can always charge later - which it can't when grid charging is
                    # forbidden, so park them at a freeze instead
                    self.charge_limit_best[window_n] = self.reserve if self.set_charge_freeze_only else self.soc_max

        if self.export_window_best and self.calculate_best_export:
            # Set all to max
            for window_n in range(len(self.export_window_best)):
                if self.export_window_best[window_n]["start"] < (self.minutes_now + self.end_record):
                    if reset_all:
                        self.export_limits_best[window_n] = pack_export_limit(EXPORT_MODE_IDLE)
                else:
                    self.export_limits_best[window_n] = pack_export_limit(EXPORT_MODE_IDLE)

    def run_prediction(self, charge_limit, charge_window, export_window, export_limits, pv_scenario, end_record, save=None, step=PREDICT_STEP, series=True):
        """
        Run a prediction scenario given a charge limit, options to save the results or not to HA entity

        With series=False the per-step SoC series is not produced and self.predict_soc is left as an
        empty dict, so only pass it when the caller restores or never reads self.predict_soc.
        """

        # Call the prediction model
        pred = self.prediction
        (
            final_metric,
            import_kwh_battery,
            import_kwh_house,
            export_kwh,
            soc_min,
            final_soc,
            soc_min_minute,
            final_battery_cycle,
            final_metric_keep,
            final_iboost_kwh,
            final_carbon_g,
            predict_soc,
            car_charging_soc_next,
            iboost_next,
            iboost_running,
            iboost_running_solar,
            iboost_running_full,
        ) = pred.run_prediction(charge_limit, charge_window, export_window, export_limits, pv_scenario, end_record, save, step, series=series)
        self.predict_soc = predict_soc
        self.car_charging_soc_next = car_charging_soc_next
        self.iboost_next = iboost_next
        self.iboost_running = iboost_running
        self.iboost_running_solar = iboost_running_solar
        self.iboost_running_full = iboost_running_full
        if save or pred.debug_enable:
            predict_soc_time = pred.predict_soc_time
            first_charge = pred.first_charge
            first_charge_soc = pred.first_charge_soc
            predict_car_soc_time = pred.predict_car_soc_time
            predict_battery_power = pred.predict_battery_power
            predict_state = pred.predict_state
            predict_battery_cycle = pred.predict_battery_cycle
            predict_pv_power = pred.predict_pv_power
            predict_pv_power_after_clipping = pred.predict_pv_power_after_clipping
            predict_grid_power = pred.predict_grid_power
            predict_load_power = pred.predict_load_power
            final_export_kwh = pred.final_export_kwh
            export_kwh_h0 = pred.export_kwh_h0
            final_load_kwh = pred.final_load_kwh
            load_kwh_h0 = pred.load_kwh_h0
            metric_time = pred.metric_time
            record_time = pred.record_time
            predict_iboost = pred.predict_iboost
            predict_carbon_g = pred.predict_carbon_g
            load_kwh_time = pred.load_kwh_time
            pv_kwh_time = pred.pv_kwh_time
            import_kwh_time = pred.import_kwh_time
            export_kwh_time = pred.export_kwh_time
            final_pv_kwh = pred.final_pv_kwh
            export_to_first_charge = pred.export_to_first_charge
            pv_kwh_h0 = pred.pv_kwh_h0
            final_import_kwh = pred.final_import_kwh
            final_import_kwh_house = pred.final_import_kwh_house
            final_import_kwh_battery = pred.final_import_kwh_battery
            hours_left = pred.hours_left
            final_car_soc = pred.final_car_soc
            import_kwh_h0 = pred.import_kwh_h0
            predict_export = pred.predict_export

            if save == "best":
                # The chosen plan's import/export running totals, to value saving sessions against their baseline (#2090)
                self.import_kwh_time_best = import_kwh_time
                self.export_kwh_time_best = export_kwh_time
            elif save == "saving":
                # A plan's running totals, to cost it against the saving session baselines (choose_saving_session_plan())
                self.import_kwh_time_saving = import_kwh_time
                self.export_kwh_time_saving = export_kwh_time
            if save == "best" or save == "compare" or save == "yesterday":
                self.predict_soc_best = pred.predict_soc_best
                self.predict_iboost_best = pred.predict_iboost_best
                self.predict_metric_best = pred.predict_metric_best
                self.predict_carbon_best = pred.predict_carbon_best
                self.predict_clipped_best = pred.predict_clipped_best
                self.predict_export_best = pred.predict_export_best
                self.predict_battery_power_best = predict_battery_power
                self.predict_grid_power_best = predict_grid_power
                self.predict_car_hold_best = pred.predict_car_hold_best
            elif save == "best10":
                self.predict_soc_best10 = pred.predict_soc_best
                self.predict_metric_best10 = pred.predict_metric_best
            elif save == "best90":
                self.predict_soc_best90 = pred.predict_soc_best
                self.predict_metric_best90 = pred.predict_metric_best

            if save:
                self.log(
                    "predict {} end_record {}, final soc {}kWh, metric {}{}, metric_keep {}kWh, min_soc {}kWh @ {}, load {}kWh, PV {}kWh".format(
                        save,
                        self.time_abs_str(end_record + self.minutes_now),
                        round(final_soc, 2),
                        round(final_metric, 2),
                        self.currency_symbols[1],
                        round(final_metric_keep, 2),
                        round(soc_min, 2),
                        self.time_abs_str(soc_min_minute),
                        round(final_load_kwh, 2),
                        round(final_pv_kwh, 2),
                    )
                )
                if self.debug_enable:
                    self.log("   Slot: [{}]".format(self.scenario_summary_title(record_time)))
                    self.log("    SoC: [{}] kWh".format(self.scenario_summary(record_time, predict_soc_time)))
                    self.log("    BAT: [{}] kWh".format(self.scenario_summary(record_time, predict_state)))
                    self.log("   LOAD: [{}] kWh".format(self.scenario_summary(record_time, load_kwh_time)))
                    self.log("     PV: [{}] kWh".format(self.scenario_summary(record_time, pv_kwh_time)))
                    self.log(" IMPORT: [{}] kWh".format(self.scenario_summary(record_time, import_kwh_time)))
                    self.log(" EXPORT: [{}] kWh".format(self.scenario_summary(record_time, export_kwh_time)))
                    if self.iboost_enable:
                        self.log(" IBOOST: [{}] kWh".format(self.scenario_summary(record_time, predict_iboost)))
                    if self.carbon_enable:
                        self.log(" CARBON: [{}] kg".format(self.scenario_summary(record_time, predict_carbon_g)))
                    for car_n in range(self.num_cars):
                        self.log("   CAR{}: [{}] kWh".format(car_n, self.scenario_summary(record_time, predict_car_soc_time[car_n])))
                    self.log(" METRIC: [{}] {}".format(self.scenario_summary(record_time, metric_time), self.currency_symbols[1]))
                    if save == "best":
                        self.log(" STATE:  [{}]".format(self.scenario_summary_state(record_time)))

            # Save data to HA state
            if save and save == "base":
                self.dashboard_item(
                    self.prefix + ".battery_hours_left",
                    state=dp2(hours_left),
                    attributes={"friendly_name": "Predicted Battery Hours left", "state_class": "measurement", "unit_of_measurement": "hours", "icon": "mdi:timelapse"},
                )
                postfix = ""
                for car_n in range(self.num_cars):
                    if car_n > 0:
                        postfix = "_" + str(car_n)
                    self.dashboard_item(
                        self.prefix + ".car_soc" + postfix,
                        state=dp2(final_car_soc[car_n] / self.car_charging_battery_size[car_n] * 100.0),
                        attributes={
                            "results": self.filtered_times(predict_car_soc_time[car_n]),
                            "today": self.filtered_today(predict_car_soc_time[car_n]),
                            "friendly_name": "Car " + str(car_n) + " Battery SoC",
                            "state_class": "measurement",
                            "unit_of_measurement": "%",
                            "icon": "mdi:battery",
                        },
                    )
                self.dashboard_item(
                    self.prefix + ".soc_kw_h0",
                    state=dp3(self.predict_soc[0]),
                    attributes={"friendly_name": "Current SoC kWh", "state_class": "measurement", "unit_of_measurement": "kWh", "icon": "mdi:battery"},
                )
                self.dashboard_item(
                    self.prefix + ".soc_kw",
                    state=dp3(final_soc),
                    attributes={
                        "results": self.filtered_times(predict_soc_time),
                        "today": self.filtered_today(predict_soc_time),
                        "friendly_name": "Predicted SoC kWh",
                        "state_class": "measurement",
                        "unit_of_measurement": "kWh",
                        "first_charge_kwh": first_charge_soc,
                        "icon": "mdi:battery",
                        "soc_now": dp3(self.soc_kw),
                        "soc_max": dp3(self.soc_max),
                        "soc_now_percent": dp2(calc_percent_limit(self.soc_kw, self.soc_max)),
                    },
                )
                self.dashboard_item(
                    self.prefix + ".battery_cycle",
                    state=dp3(final_battery_cycle),
                    attributes={
                        "results": self.filtered_times(predict_battery_cycle),
                        "today": self.filtered_today(predict_battery_cycle),
                        "friendly_name": "Predicted Battery Cycle",
                        "state_class": "measurement",
                        "unit_of_measurement": "kWh",
                        "icon": "mdi:battery",
                    },
                )
                self.dashboard_item(
                    self.prefix + ".soc_min_kwh",
                    state=dp3(soc_min),
                    attributes={
                        "time": self.time_abs_str(soc_min_minute),
                        "friendly_name": "Predicted minimum SoC",
                        "state_class": "measurement",
                        "unit_of_measurement": "kWh",
                        "icon": "mdi:battery-arrow-down-outline",
                    },
                )
                self.dashboard_item(
                    self.prefix + ".export_energy",
                    state=dp3(final_export_kwh),
                    attributes={
                        "results": self.filtered_times(export_kwh_time),
                        "today": self.filtered_today(export_kwh_time),
                        "export_until_charge_kwh": dp2(export_to_first_charge),
                        "friendly_name": "Predicted exports",
                        "state_class": "measurement",
                        "unit_of_measurement": "kWh",
                        "icon": "mdi:transmission-tower-export",
                    },
                )
                self.dashboard_item(
                    self.prefix + ".export_energy_h0",
                    state=dp3(export_kwh_h0),
                    attributes={"friendly_name": "Current export", "state_class": "measurement", "unit_of_measurement": "kWh", "icon": "mdi:transmission-tower-export"},
                )
                self.dashboard_item(
                    self.prefix + ".load_energy",
                    state=dp3(final_load_kwh),
                    attributes={
                        "results": self.filtered_times(load_kwh_time),
                        "today": self.filtered_today(load_kwh_time),
                        "friendly_name": "Predicted load",
                        "state_class": "measurement",
                        "unit_of_measurement": "kWh",
                        "icon": "mdi:home-lightning-bolt",
                    },
                )
                self.dashboard_item(
                    self.prefix + ".load_energy_h0",
                    state=dp3(load_kwh_h0),
                    attributes={"friendly_name": "Current load", "state_class": "measurement", "unit_of_measurement": "kWh", "icon": "mdi:home-lightning-bolt", "source": self.load_minutes_source},
                )
                self.dashboard_item(
                    self.prefix + ".pv_energy",
                    state=dp3(final_pv_kwh),
                    attributes={"results": pv_kwh_time, "friendly_name": "Predicted PV", "state_class": "measurement", "unit_of_measurement": "kWh", "icon": "mdi:solar-power"},
                )
                self.dashboard_item(
                    self.prefix + ".pv_energy_h0",
                    state=dp3(pv_kwh_h0),
                    attributes={"friendly_name": "Current PV", "state_class": "measurement", "unit_of_measurement": "kWh", "icon": "mdi:solar-power"},
                )
                self.dashboard_item(
                    self.prefix + ".import_energy",
                    state=dp3(final_import_kwh),
                    attributes={
                        "results": self.filtered_times(import_kwh_time),
                        "today": self.filtered_today(import_kwh_time),
                        "friendly_name": "Predicted imports",
                        "state_class": "measurement",
                        "unit_of_measurement": "kWh",
                        "icon": "mdi:transmission-tower-import",
                    },
                )
                self.dashboard_item(
                    self.prefix + ".import_energy_h0",
                    state=dp3(import_kwh_h0),
                    attributes={"friendly_name": "Current import kWh", "state_class": "measurement", "unit_of_measurement": "kWh", "icon": "mdi:transmission-tower-import"},
                )
                self.dashboard_item(
                    self.prefix + ".import_energy_battery",
                    state=dp3(final_import_kwh_battery),
                    attributes={
                        "friendly_name": "Predicted import to battery",
                        "state_class": "measurement",
                        "unit_of_measurement": "kWh",
                        "icon": "mdi:transmission-tower-import",
                    },
                )
                self.dashboard_item(
                    self.prefix + ".import_energy_house",
                    state=dp3(final_import_kwh_house),
                    attributes={"friendly_name": "Predicted import to house", "state_class": "measurement", "unit_of_measurement": "kWh", "icon": "mdi:transmission-tower-import"},
                )
                self.log("Battery has {} hours left - now at {}kWh".format(dp2(hours_left), dp2(self.soc_kw)))
                self.dashboard_item(
                    self.prefix + ".metric",
                    state=dp2(final_metric),
                    attributes={
                        "results": self.filtered_times(metric_time),
                        "today": self.filtered_today(metric_time),
                        "friendly_name": "Predicted metric (cost)",
                        "state_class": "measurement",
                        "unit_of_measurement": self.currency_symbols[1],
                        "icon": "mdi:currency-usd",
                    },
                )
                self.dashboard_item(
                    self.prefix + ".duration",
                    state=dp2(end_record / 60),
                    attributes={"friendly_name": "Prediction duration", "state_class": "measurement", "unit_of_measurement": "hours", "icon": "mdi:arrow-split-vertical"},
                )
                if self.carbon_enable:
                    self.dashboard_item(
                        self.prefix + ".carbon",
                        state=dp2(final_carbon_g),
                        attributes={
                            "results": self.filtered_times(predict_carbon_g),
                            "today": self.filtered_today(predict_carbon_g),
                            "friendly_name": "Predicted Carbon energy",
                            "state_class": "measurement",
                            "unit_of_measurement": "g",
                            "icon": "mdi:molecule-co2",
                        },
                    )
                    self.dashboard_item(
                        self.prefix + ".carbon_now",
                        state=dp2(self.carbon_intensity.get(0, 0)),
                        attributes={
                            "friendly_name": "Grid carbon intensity now",
                            "state_class": "measurement",
                            "unit_of_measurement": "g/kWh",
                            "icon": "mdi:molecule-co2",
                        },
                    )

            if save and save == "best":
                self.log("Saving plan best values to HA entities")
                self.dashboard_item(
                    self.prefix + ".best_battery_hours_left",
                    state=dp2(hours_left),
                    attributes={"friendly_name": "Predicted Battery Hours left best", "state_class": "measurement", "unit_of_measurement": "hours", "icon": "mdi:timelapse"},
                )
                postfix = ""
                for car_n in range(self.num_cars):
                    if car_n > 0:
                        postfix = "_" + str(car_n)
                    self.dashboard_item(
                        self.prefix + ".car_soc_best" + postfix,
                        state=dp2(final_car_soc[car_n] / self.car_charging_battery_size[car_n] * 100.0),
                        attributes={
                            "results": self.filtered_times(predict_car_soc_time[car_n]),
                            "today": self.filtered_today(predict_car_soc_time[car_n]),
                            "friendly_name": "Car " + str(car_n) + " Battery SoC best",
                            "state_class": "measurement",
                            "unit_of_measurement": "%",
                            "icon": "mdi:battery",
                        },
                    )

                # Compute battery value now and at end of plan
                value_kwh_now = self.metric_battery_value_scaling * self.battery_value_rate(self.minutes_now)
                value_kwh_end = self.metric_battery_value_scaling * self.battery_value_rate(self.minutes_now + end_record)

                self.dashboard_item(
                    self.prefix + ".soc_kw_best",
                    state=dp3(final_soc),
                    attributes={
                        "results": self.filtered_times(predict_soc_time),
                        "today": self.filtered_today(predict_soc_time),
                        "friendly_name": "Battery SoC kWh best",
                        "state_class": "measurement",
                        "unit_of_measurement": "kWh",
                        "first_charge_kwh": first_charge_soc,
                        "value_per_kwh_now": dp2(value_kwh_now),
                        "value_per_kwh_end": dp2(value_kwh_end),
                        "value_now": dp2(self.soc_kw * value_kwh_now),
                        "value_end": dp2(final_soc * value_kwh_end),
                        "icon": "mdi:battery",
                        "soc_now": dp3(self.soc_kw),
                        "soc_max": dp3(self.soc_max),
                        "soc_now_percent": dp2(calc_percent_limit(self.soc_kw, self.soc_max)),
                        # What this plan expects the battery to hold one and eight hours out. Recorded as
                        # plain attributes so Home Assistant keeps them in history: results/today are
                        # rewritten every cycle, so the forecast made for a given moment is gone by the
                        # time that moment arrives and there is nothing left to score the plan against.
                        # Read back with a matching time offset these sit alongside the measured SoC and
                        # show whether the model tracks the hardware.
                        "soc_h1": dp3(self.predict_soc_best.get(60, final_soc)),
                        "soc_h8": dp3(self.predict_soc_best.get(60 * 8, final_soc)),
                    },
                )
                self.dashboard_item(
                    self.prefix + ".battery_power_best",
                    state=dp3(self.battery_power / 1000.0),
                    attributes={
                        "results": self.filtered_times(predict_battery_power),
                        "today": self.filtered_today(predict_battery_power),
                        "friendly_name": "Predicted Battery Power Best",
                        "state_class": "measurement",
                        "unit_of_measurement": "kW",
                        "device_class": "power",
                        "icon": "mdi:battery",
                    },
                )
                self.dashboard_item(
                    self.prefix + ".battery_cycle_best",
                    state=dp3(final_battery_cycle),
                    attributes={
                        "results": self.filtered_times(predict_battery_cycle),
                        "today": self.filtered_today(predict_battery_cycle),
                        "friendly_name": "Predicted Battery Cycle Best",
                        "state_class": "measurement",
                        "unit_of_measurement": "kWh",
                        "icon": "mdi:battery",
                    },
                )
                self.dashboard_item(
                    self.prefix + ".pv_power_best",
                    state=dp3(self.pv_power / 1000.0),
                    attributes={
                        "results": self.filtered_times(predict_pv_power),
                        "today": self.filtered_today(predict_pv_power),
                        "friendly_name": "Predicted PV Power Best",
                        "state_class": "measurement",
                        "unit_of_measurement": "kW",
                        "device_class": "power",
                        "icon": "mdi:battery",
                    },
                )
                self.dashboard_item(
                    self.prefix + ".pv_power_after_clipping_best",
                    state=dp3(self.pv_power / 1000.0),
                    attributes={
                        "results": self.filtered_times(predict_pv_power_after_clipping),
                        "today": self.filtered_today(predict_pv_power_after_clipping),
                        "friendly_name": "Predicted PV Power After Clipping Best",
                        "state_class": "measurement",
                        "unit_of_measurement": "kW",
                        "device_class": "power",
                        "icon": "mdi:solar-power",
                    },
                )
                self.dashboard_item(
                    self.prefix + ".grid_power_best",
                    state=dp3(self.grid_power / 1000.0),
                    attributes={
                        "results": self.filtered_times(predict_grid_power),
                        "today": self.filtered_today(predict_grid_power),
                        "friendly_name": "Predicted Grid Power Best",
                        "state_class": "measurement",
                        "unit_of_measurement": "kW",
                        "device_class": "power",
                        "icon": "mdi:battery",
                    },
                )
                self.dashboard_item(
                    self.prefix + ".load_power_best",
                    state=dp3(self.load_power / 1000.0),
                    attributes={
                        "results": self.filtered_times(predict_load_power),
                        "today": self.filtered_today(predict_load_power),
                        "friendly_name": "Predicted Load Power Best",
                        "state_class": "measurement",
                        "unit_of_measurement": "kW",
                        "device_class": "power",
                        "icon": "mdi:battery",
                    },
                )
                self.dashboard_item(
                    self.prefix + ".soc_kw_best_h1",
                    state=dp3(self.predict_soc[60]),
                    attributes={"friendly_name": "Predicted SoC kWh best + 1h", "state_class": "measurement", "unit_of_measurement": "kWh", "icon": "mdi:battery"},
                )
                self.dashboard_item(
                    self.prefix + ".soc_kw_best_h8",
                    state=dp3(self.predict_soc[60 * 8]),
                    attributes={"friendly_name": "Predicted SoC kWh best + 8h", "state_class": "measurement", "unit_of_measurement": "kWh", "icon": "mdi:battery"},
                )
                self.dashboard_item(
                    self.prefix + ".soc_kw_best_h12",
                    state=dp3(self.predict_soc[60 * 12]),
                    attributes={"friendly_name": "Predicted SoC kWh best + 12h", "state_class": "measurement", "unit_of_measurement": "kWh", "icon": "mdi:battery"},
                )
                self.dashboard_item(
                    self.prefix + ".best_soc_min_kwh",
                    state=dp3(soc_min),
                    attributes={
                        "time": self.time_abs_str(soc_min_minute),
                        "friendly_name": "Predicted minimum SoC best",
                        "state_class": "measurement",
                        "unit_of_measurement": "kWh",
                        "icon": "mdi:battery-arrow-down-outline",
                    },
                )
                self.dashboard_item(
                    self.prefix + ".best_export_energy",
                    state=dp3(final_export_kwh),
                    attributes={
                        "results": self.filtered_times(export_kwh_time),
                        "today": self.filtered_today(export_kwh_time),
                        "export_until_charge_kwh": dp2(export_to_first_charge),
                        "friendly_name": "Predicted exports best",
                        "state_class": "measurement",
                        "unit_of_measurement": "kWh",
                        "icon": "mdi:transmission-tower-export",
                    },
                )
                self.dashboard_item(
                    self.prefix + ".best_load_energy",
                    state=dp3(final_load_kwh),
                    attributes={
                        "results": self.filtered_times(load_kwh_time),
                        "today": self.filtered_today(load_kwh_time),
                        "friendly_name": "Predicted load best",
                        "state_class": "measurement",
                        "unit_of_measurement": "kWh",
                        "icon": "mdi:home-lightning-bolt",
                    },
                )
                self.dashboard_item(
                    self.prefix + ".best_pv_energy",
                    state=dp3(final_pv_kwh),
                    attributes={
                        "results": self.filtered_times(pv_kwh_time),
                        "today": self.filtered_today(pv_kwh_time),
                        "friendly_name": "Predicted PV best",
                        "state_class": "measurement",
                        "unit_of_measurement": "kWh",
                        "icon": "mdi:solar-power",
                    },
                )
                self.dashboard_item(
                    self.prefix + ".best_import_energy",
                    state=dp3(final_import_kwh),
                    attributes={
                        "results": self.filtered_times(import_kwh_time),
                        "today": self.filtered_today(import_kwh_time),
                        "friendly_name": "Predicted imports best",
                        "state_class": "measurement",
                        "unit_of_measurement": "kWh",
                        "icon": "mdi:transmission-tower-import",
                    },
                )
                self.dashboard_item(
                    self.prefix + ".best_import_energy_battery",
                    state=dp3(final_import_kwh_battery),
                    attributes={
                        "friendly_name": "Predicted import to battery best",
                        "state_class": "measurement",
                        "unit_of_measurement": "kWh",
                        "icon": "mdi:transmission-tower-import",
                    },
                )
                self.dashboard_item(
                    self.prefix + ".best_import_energy_house",
                    state=dp3(final_import_kwh_house),
                    attributes={
                        "friendly_name": "Predicted import to house best",
                        "state_class": "measurement",
                        "unit_of_measurement": "kWh",
                        "icon": "mdi:transmission-tower-import",
                    },
                )
                self.dashboard_item(
                    self.prefix + ".best_metric",
                    state=dp2(final_metric),
                    attributes={
                        "results": self.filtered_times(metric_time),
                        "today": self.filtered_today(metric_time),
                        "friendly_name": "Predicted best metric (cost)",
                        "state_class": "measurement",
                        "unit_of_measurement": self.currency_symbols[1],
                        "icon": "mdi:currency-usd",
                    },
                )
                self.dashboard_item(self.prefix + ".record", state=0.0, attributes={"results": self.filtered_times(record_time), "friendly_name": "Prediction window", "state_class": "measurement"})
                self.dashboard_item(
                    self.prefix + ".iboost_best",
                    state=dp4(final_iboost_kwh),
                    attributes={
                        "results": self.filtered_times(predict_iboost),
                        "today": self.filtered_today(predict_iboost, resetmidnight=True),
                        "friendly_name": "Predicted iBoost energy best",
                        "state_class": "measurement",
                        "unit_of_measurement": "kWh",
                        "icon": "mdi:water-boiler",
                    },
                )
                self.dashboard_item(
                    "binary_sensor." + self.prefix + "_iboost_active",
                    state=self.iboost_running,
                    attributes={"friendly_name": "iBoost active", "icon": "mdi:water-boiler", "solar": self.iboost_running_solar, "full": self.iboost_running_full},
                )
                self.find_spare_energy(self.predict_soc, predict_export, step, first_charge)
                if self.carbon_enable:
                    self.dashboard_item(
                        self.prefix + ".carbon_best",
                        state=dp2(final_carbon_g),
                        attributes={
                            "results": self.filtered_times(predict_carbon_g),
                            "today": self.filtered_today(predict_carbon_g),
                            "friendly_name": "Predicted Carbon energy best",
                            "state_class": "measurement",
                            "unit_of_measurement": "g",
                            "icon": "mdi:molecule-co2",
                        },
                    )

            if save and save == "debug":
                self.dashboard_item(
                    self.prefix + ".pv_power_debug",
                    state=dp3(self.filtered_today(predict_pv_power, stamp=self.now_utc) or 0),
                    attributes={
                        "results": self.filtered_times(predict_pv_power),
                        "today": self.filtered_today(predict_pv_power),
                        "friendly_name": "Predicted PV Power Debug",
                        "state_class": "measurement",
                        "unit_of_measurement": "kW",
                        "icon": "mdi:battery",
                    },
                )
                self.dashboard_item(
                    self.prefix + ".grid_power_debug",
                    state=dp3(self.filtered_today(predict_grid_power, stamp=self.now_utc) or 0),
                    attributes={
                        "results": self.filtered_times(predict_grid_power),
                        "today": self.filtered_today(predict_grid_power),
                        "friendly_name": "Predicted Grid Power Debug",
                        "state_class": "measurement",
                        "unit_of_measurement": "kW",
                        "icon": "mdi:battery",
                    },
                )
                self.dashboard_item(
                    self.prefix + ".load_power_debug",
                    state=dp3(self.filtered_today(predict_load_power, stamp=self.now_utc) or 0),
                    attributes={
                        "results": self.filtered_times(predict_load_power),
                        "today": self.filtered_today(predict_load_power),
                        "friendly_name": "Predicted Load Power Debug",
                        "state_class": "measurement",
                        "unit_of_measurement": "kW",
                        "icon": "mdi:battery",
                    },
                )
                self.dashboard_item(
                    self.prefix + ".battery_power_debug",
                    state=dp3(self.filtered_today(predict_battery_power, stamp=self.now_utc) or 0),
                    attributes={
                        "results": self.filtered_times(predict_battery_power),
                        "today": self.filtered_today(predict_battery_power),
                        "friendly_name": "Predicted Battery Power Debug",
                        "state_class": "measurement",
                        "unit_of_measurement": "kW",
                        "icon": "mdi:battery",
                    },
                )

            if save and save == "best10":
                self.dashboard_item(
                    self.prefix + ".soc_kw_best10",
                    state=dp3(final_soc),
                    attributes={
                        "results": self.filtered_times(predict_soc_time),
                        "today": self.filtered_today(predict_soc_time),
                        "friendly_name": "Battery SoC kWh best 10%",
                        "state_class": "measurement",
                        "unit_of_measurement": "kWh",
                        "first_charge_kwh": first_charge_soc,
                        "icon": "mdi:battery",
                    },
                )
                self.dashboard_item(
                    self.prefix + ".best10_pv_energy",
                    state=dp3(final_pv_kwh),
                    attributes={
                        "results": self.filtered_times(pv_kwh_time),
                        "today": self.filtered_today(pv_kwh_time),
                        "friendly_name": "Predicted PV best 10%",
                        "state_class": "measurement",
                        "unit_of_measurement": "kWh",
                        "icon": "mdi:solar-power",
                    },
                )
                self.dashboard_item(
                    self.prefix + ".best10_metric",
                    state=dp2(final_metric),
                    attributes={
                        "results": self.filtered_times(metric_time),
                        "today": self.filtered_today(metric_time),
                        "friendly_name": "Predicted best 10% metric (cost)",
                        "state_class": "measurement",
                        "unit_of_measurement": self.currency_symbols[1],
                        "icon": "mdi:currency-usd",
                    },
                )
                self.dashboard_item(
                    self.prefix + ".best10_export_energy",
                    state=dp3(final_export_kwh),
                    attributes={
                        "results": self.filtered_times(export_kwh_time),
                        "today": self.filtered_today(export_kwh_time),
                        "export_until_charge_kwh": dp2(export_to_first_charge),
                        "friendly_name": "Predicted exports best 10%",
                        "state_class": "measurement",
                        "unit_of_measurement": "kWh",
                        "icon": "mdi:transmission-tower-export",
                    },
                )
                self.dashboard_item(
                    self.prefix + ".best10_load_energy",
                    state=dp3(final_load_kwh),
                    attributes={"friendly_name": "Predicted load best 10%", "state_class": "measurement", "unit_of_measurement": "kWh", "icon": "mdi:home-lightning-bolt"},
                )
                self.dashboard_item(
                    self.prefix + ".best10_import_energy",
                    state=dp3(final_import_kwh),
                    attributes={
                        "results": self.filtered_times(import_kwh_time),
                        "today": self.filtered_today(import_kwh_time),
                        "friendly_name": "Predicted imports best 10%",
                        "state_class": "measurement",
                        "unit_of_measurement": "kWh",
                        "icon": "mdi:transmission-tower-import",
                    },
                )

            if save and save == "base10":
                self.dashboard_item(
                    self.prefix + ".soc_kw_base10",
                    state=dp3(final_soc),
                    attributes={
                        "results": self.filtered_times(predict_soc_time),
                        "today": self.filtered_today(predict_soc_time),
                        "friendly_name": "Battery SoC kWh base 10%",
                        "state_class": "measurement",
                        "unit_of_measurement": "kWh",
                        "icon": "mdi:battery",
                    },
                )
                self.dashboard_item(
                    self.prefix + ".base10_pv_energy",
                    state=dp3(final_pv_kwh),
                    attributes={
                        "results": self.filtered_times(pv_kwh_time),
                        "today": self.filtered_today(pv_kwh_time),
                        "friendly_name": "Predicted PV base 10%",
                        "state_class": "measurement",
                        "unit_of_measurement": "kWh",
                        "icon": "mdi:solar-power",
                    },
                )
                self.dashboard_item(
                    self.prefix + ".base10_metric",
                    state=dp2(final_metric),
                    attributes={
                        "results": self.filtered_times(metric_time),
                        "today": self.filtered_today(metric_time),
                        "friendly_name": "Predicted base 10% metric (cost)",
                        "state_class": "measurement",
                        "unit_of_measurement": self.currency_symbols[1],
                        "icon": "mdi:currency-usd",
                    },
                )
                self.dashboard_item(
                    self.prefix + ".base10_export_energy",
                    state=dp3(final_export_kwh),
                    attributes={
                        "results": self.filtered_times(export_kwh_time),
                        "today": self.filtered_today(export_kwh_time),
                        "export_until_charge_kwh": dp2(export_to_first_charge),
                        "friendly_name": "Predicted exports base 10%",
                        "state_class": "measurement",
                        "unit_of_measurement": "kWh",
                        "icon": "mdi:transmission-tower-export",
                    },
                )
                self.dashboard_item(
                    self.prefix + ".base10_load_energy",
                    state=dp3(final_load_kwh),
                    attributes={"friendly_name": "Predicted load base 10%", "state_class": "measurement", "unit_of_measurement": "kWh", "icon": "mdi:home-lightning-bolt"},
                )
                self.dashboard_item(
                    self.prefix + ".base10_import_energy",
                    state=dp3(final_import_kwh),
                    attributes={
                        "results": self.filtered_times(import_kwh_time),
                        "today": self.filtered_today(import_kwh_time),
                        "friendly_name": "Predicted imports base 10%",
                        "state_class": "measurement",
                        "unit_of_measurement": "kWh",
                        "icon": "mdi:transmission-tower-import",
                    },
                )

        return (
            final_metric,
            import_kwh_battery,
            import_kwh_house,
            export_kwh,
            soc_min,
            final_soc,
            soc_min_minute,
            final_battery_cycle,
            final_metric_keep,
            final_iboost_kwh,
            final_carbon_g,
        )

    def iboost_rate_okay(self, import_rate, export_rate, minute, import_threshold=None):
        """
        Shared iBoost rate-eligibility rules: the import rate against the given threshold
        (iboost_rate_threshold when none is given), the export rate against
        iboost_rate_threshold_export, and both gas-rate comparisons. Used by the legacy smart
        planner, the forecast planner and the forecast fill pass so a rule change applies to
        all of them.
        """
        if import_threshold is None:
            import_threshold = self.iboost_rate_threshold
        if import_rate > import_threshold:
            return False
        if export_rate > self.iboost_rate_threshold_export:
            return False
        if self.iboost_gas and self.rate_gas:
            if import_rate > self.rate_gas.get(minute, 99) * self.iboost_gas_scale:
                return False
        if self.iboost_gas_export and self.rate_gas:
            if export_rate > self.rate_gas.get(minute, 99) * self.iboost_gas_scale:
                return False
        return True

    def iboost_plan_total_days(self):
        """
        Number of calendar days covered by the planning horizon, shared by the iBoost planners
        for their per-day iboost_max_energy cap ledgers
        """
        return int((self.forecast_minutes + self.minutes_now + 24 * 60 - 1) / (24 * 60))

    def quantise_slot_minutes(self, minutes, max_minutes):
        """
        Round a slot length up to the 5-minute control grid, capped at max_minutes; the shared
        quantisation used by the iBoost and car charging slot planners
        """
        return int(min(round((minutes / 5) + 0.5, 0) * 5, max_minutes))

    def plan_iboost_smart(self):
        """
        Smart iboost planning
        """
        if self.iboost_forecast:
            return self.plan_iboost_forecast()

        plan = []
        iboost_today = self.iboost_today
        iboost_max = self.iboost_max_energy
        iboost_power = self.iboost_max_power * 60
        iboost_min_length = max(int((self.iboost_smart_min_length + self.plan_interval_minutes - 1) / self.plan_interval_minutes) * self.plan_interval_minutes, self.plan_interval_minutes)

        self.log("Create iBoost smart plan, max {} kWh, power {} kW, min length {} minutes".format(iboost_max, iboost_power, iboost_min_length))

        low_rates = []
        start_minute = int(self.minutes_now / self.plan_interval_minutes) * self.plan_interval_minutes
        for minute in range(start_minute, start_minute + self.forecast_minutes, self.plan_interval_minutes):
            import_rate = 0
            export_rate = 0
            slot_length = 0
            slot_count = 0
            for slot_start in range(minute, minute + iboost_min_length, self.plan_interval_minutes):
                import_rate += self.rate_import.get(slot_start, self.rate_min)
                export_rate += self.rate_export.get(slot_start, 0)
                slot_length += self.plan_interval_minutes
                slot_count += 1
            if slot_count:
                low_rates.append({"start": minute, "end": minute + slot_length, "average": import_rate / slot_count, "export": export_rate / slot_count})

        # Get prices
        if self.iboost_smart:
            price_sorted = self.sort_window_by_price(low_rates, reverse_time=True)
            price_sorted.reverse()
        else:
            price_sorted = [n for n in range(len(low_rates))]

        total_days = self.iboost_plan_total_days()
        iboost_soc = [0 for n in range(total_days)]
        iboost_soc[0] = iboost_today

        used_slots = {}
        for window_n in price_sorted:
            window = low_rates[window_n]
            price = window["average"]
            export_price = window["export"]

            # Cells a cheaper overlapping window already booked are skipped below, so a partly
            # booked window is judged and priced on the cells it can still book
            free_cells = [cell for cell in range(window["start"], window["end"], self.plan_interval_minutes) if cell not in used_slots]
            if not free_cells:
                continue
            if len(free_cells) * self.plan_interval_minutes < window["end"] - window["start"]:
                price = sum(self.rate_import.get(cell, self.rate_min) for cell in free_cells) / len(free_cells)
                export_price = sum(self.rate_export.get(cell, 0) for cell in free_cells) / len(free_cells)

            length = 0
            kwh = 0

            for day in range(0, total_days):
                day_start_minutes = day * 24 * 60
                day_end_minutes = day_start_minutes + 24 * 60

                slot_start = max(window["start"], self.minutes_now, day_start_minutes)
                slot_end = min(window["end"], day_end_minutes)

                if slot_start < slot_end:
                    rate_okay = True

                    # Book on the plan-interval grid: when minutes_now is off-grid the first
                    # sub-slot is clipped to it, but keying and stepping stay on the grid so
                    # overlapping windows can never emit overlapping slots
                    grid_start = int(slot_start / self.plan_interval_minutes) * self.plan_interval_minutes
                    for start_grid in range(grid_start, slot_end, self.plan_interval_minutes):
                        start = max(start_grid, slot_start)
                        end = min(start_grid + self.plan_interval_minutes, slot_end)
                        if start >= end:
                            continue

                        # Avoid duplicate slots, skipping only the cell already booked by a
                        # cheaper overlapping window so the rest of this window can still book
                        if start_grid in used_slots:
                            continue

                        # Boost on import/export rate thresholds and the gas comparisons
                        if not self.iboost_rate_okay(price, export_price, start):
                            rate_okay = False

                        if not rate_okay:
                            continue

                        # Work out charging amounts
                        length = end - start
                        hours = length / 60
                        kwh = iboost_power * hours
                        iboost_left = max(iboost_max - iboost_soc[day], 0)
                        # Scale down the number of minutes if the value exceeds the max
                        if kwh > iboost_left:
                            percent = iboost_left / kwh
                            length = self.quantise_slot_minutes(length * percent, end - start)
                            end = start + length
                            hours = length / 60
                            kwh = min(iboost_power * hours, iboost_left)
                        if kwh > 0:
                            iboost_soc[day] = dp3(iboost_soc[day] + kwh)
                            new_slot = {}
                            new_slot["start"] = start
                            new_slot["end"] = start + length
                            new_slot["kwh"] = dp3(kwh)
                            new_slot["average"] = price
                            new_slot["cost"] = dp2(new_slot["average"] * kwh)
                            plan.append(new_slot)
                            used_slots[start_grid] = True

        # Return sorted back in time order
        plan = self.sort_window_by_time(plan)
        return plan

    def iboost_tank_trajectory(self, stored_start, capacity, demand, boost):
        """
        Model the hot water tank level across the plan intervals.

        The tank is a charge-only store: each interval first applies any planned boost
        (clamped to the capacity) and then serves its demand (clamped so the level cannot go
        negative), so heating within an interval can serve that same interval's draw - the
        element runs while the water is drawn. Returns (levels_boosted, levels_after) where
        levels_boosted[i] is the stored energy after the boost of interval i but before its
        draw, and levels_after[i] is the level once the draw has been taken.
        """
        levels_boosted = []
        levels_after = []
        level = stored_start
        for index in range(len(demand)):
            level = min(level + boost[index], capacity)
            levels_boosted.append(level)
            level = max(level - demand[index], 0.0)
            levels_after.append(level)
        return levels_boosted, levels_after

    def plan_iboost_forecast(self):
        """
        Plan iBoost slots from the hot water demand forecast and the tank state of charge.

        The tank is modelled as a charge-only store of iboost_tank_capacity kWh holding
        iboost_tank_soc percent of that now (assumed empty when no SoC sensor is configured).
        The plan walks the intervals in time order and, whenever a draw would take the tank
        below iboost_tank_reserve, books the cheapest eligible interval at or before the draw
        (heating within an interval serves that interval's own draw) until the draw is
        covered, respecting the boost element power, the per-day iboost_max_energy cap, the
        rate and gas thresholds and the tank capacity. Uncovered demand is logged as a warning
        and planning continues. Slots are emitted in the same structure as the legacy smart
        plan (start, end, kwh, average, cost), priced at each slot's own import rate.
        """
        interval = self.plan_interval_minutes
        iboost_max = self.iboost_max_energy
        interval_energy = self.iboost_max_power * interval
        capacity = max(self.iboost_tank_capacity, 0.0)
        reserve = min(max(self.iboost_tank_reserve, 0.0), capacity)

        if interval_energy <= 0:
            self.log("Warn: iBoost forecast plan cannot boost as iboost_max_power is zero")
            return []

        # Current stored energy: from the tank SoC sensor when available, otherwise assume the
        # tank is empty so the whole forecast is provisioned
        if self.iboost_tank_soc_percent is not None:
            stored_start = min(max(self.iboost_tank_soc_percent / 100.0 * capacity, 0.0), capacity)
        else:
            stored_start = 0.0

        start_minute = int(self.minutes_now / interval) * interval
        interval_starts = list(range(start_minute, start_minute + self.forecast_minutes, interval))
        num_intervals = len(interval_starts)
        demand = [self.iboost_forecast.get(minute, 0.0) for minute in interval_starts]
        boost = [0.0 for _ in range(num_intervals)]

        # The first interval is usually partially elapsed (the plan is rebuilt every few minutes):
        # only its remainder can be boosted, mirroring the legacy planner's clamp to minutes_now
        interval_max_energy = [interval_energy for _ in range(num_intervals)]
        if num_intervals:
            interval_max_energy[0] = self.iboost_max_power * max(interval_starts[0] + interval - self.minutes_now, 0)

        # Per-interval import/export rates and boost eligibility, sharing the legacy smart
        # plan's rate rules. The current interval is read at minutes_now rather than at its
        # start so a rate step earlier in the interval cannot mis-gate or mis-price the
        # remainder that is actually bookable.
        import_rates = []
        export_rates = []
        eligible = []
        for minute in interval_starts:
            rate_minute = max(minute, self.minutes_now)
            import_rate = self.rate_import.get(rate_minute, self.rate_min)
            export_rate = self.rate_export.get(rate_minute, 0)
            import_rates.append(import_rate)
            export_rates.append(export_rate)
            eligible.append(self.iboost_rate_okay(import_rate, export_rate, rate_minute))

        total_days = self.iboost_plan_total_days()

        if (sum(demand) <= 0) and any(value > 0 for value in self.iboost_forecast.values()):
            horizon_end = start_minute + self.forecast_minutes
            if all((minute < start_minute) or (minute >= horizon_end) for minute, value in self.iboost_forecast.items() if value > 0):
                self.log("iBoost demand forecast has no demand within the planning horizon, nothing to plan")
            else:
                self.log("Warn: iBoost demand forecast does not align with the current plan grid ({} kWh forecast but none lands on it), no demand will be planned".format(dp2(sum(self.iboost_forecast.values()))))

        self.log("Create iBoost forecast plan, demand {} kWh, stored {} kWh, capacity {} kWh, reserve {} kWh, max {} kWh/day, power {} kW".format(dp2(sum(demand)), dp2(stored_start), capacity, reserve, iboost_max, dp2(self.iboost_max_power * 60)))

        # Earliest-deadline, cheapest-first booking: cover each draw from the cheapest eligible
        # interval at or before it, preferring intervals adjacent to already-booked ones on
        # price ties so boosts consolidate into longer runs. The day-cap ledger is maintained
        # incrementally and each dose does one fused pass building the trajectory to the target
        # and the running maximum needed for the capacity headroom checks.
        uncovered_kwh = 0.0
        day_usage = self.iboost_forecast_day_usage(interval_starts, boost, total_days)
        for target in range(num_intervals):
            if demand[target] <= 0:
                continue
            while True:
                level = stored_start
                levels_boosted = []
                level_max_to_target = [0.0 for _ in range(target + 1)]
                for slot_n in range(target + 1):
                    level = min(level + boost[slot_n], capacity)
                    levels_boosted.append(level)
                    level = max(level - demand[slot_n], 0.0)
                deficit = reserve + demand[target] - levels_boosted[target]
                if deficit <= 0.001:
                    break
                running_max = 0.0
                for slot_n in range(target, -1, -1):
                    running_max = max(running_max, levels_boosted[slot_n])
                    level_max_to_target[slot_n] = running_max

                best = None
                best_key = None
                best_room = 0.0
                for slot_n in range(target + 1):
                    if not eligible[slot_n]:
                        continue
                    power_room = interval_max_energy[slot_n] - boost[slot_n]
                    if power_room <= 0.001:
                        continue
                    day_room = iboost_max - day_usage[interval_starts[slot_n] // (24 * 60)]
                    if day_room <= 0.001:
                        continue
                    capacity_room = capacity - level_max_to_target[slot_n]
                    if capacity_room <= 0.001:
                        continue
                    adjacent = (slot_n > 0 and boost[slot_n - 1] > 0) or ((slot_n + 1 < num_intervals) and boost[slot_n + 1] > 0)
                    key = (import_rates[slot_n], 0 if adjacent else 1, interval_starts[slot_n])
                    if (best_key is None) or (key < best_key):
                        best = slot_n
                        best_key = key
                        best_room = min(power_room, day_room, capacity_room)

                if best is None:
                    self.log("Warn: iBoost forecast plan cannot cover {} kWh of hot water demand at minute {}, no eligible slot".format(dp2(deficit), interval_starts[target]))
                    uncovered_kwh += deficit
                    break

                amount = min(deficit, best_room)
                boost[best] += amount
                day = interval_starts[best] // (24 * 60)
                day_usage[day] = dp3(day_usage[day] + amount)

        # Optional fill pass: top the tank up to its capacity in any interval whose import rate
        # is at or below the fill threshold (default -99 disables this). The fill has its own
        # import-rate rule so a tighter iboost_rate_threshold cannot block it, but the export
        # and gas guards still apply. Fills stay within the fetched forecast horizon so a
        # longer planning horizon (tariff compare raises forecast_minutes after the fetch)
        # cannot book fills the live plan would never see. After each fill the trajectory is
        # re-verified and later planned boosts the fill energy has made redundant are trimmed
        # straight away, so the level stays at or below the capacity everywhere and the day cap
        # seen by later fill slots only counts energy that survives.
        # Only the default -99 means off: currency_scale widens the range below -99 but leaves
        # the default alone, so lower values are real thresholds
        fill_threshold = self.iboost_fill_rate_threshold
        if fill_threshold != -99.0:
            forecast_extent = self.iboost_forecast_extent if self.iboost_forecast_extent is not None else max(self.iboost_forecast.keys()) + interval
            levels_boosted, levels_after = self.iboost_tank_trajectory(stored_start, capacity, demand, boost)
            day_usage = self.iboost_forecast_day_usage(interval_starts, boost, total_days)
            for slot_n in range(num_intervals):
                if interval_starts[slot_n] >= forecast_extent:
                    break
                rate_minute = max(interval_starts[slot_n], self.minutes_now)
                if not self.iboost_rate_okay(import_rates[slot_n], export_rates[slot_n], rate_minute, import_threshold=fill_threshold):
                    continue
                day_room = iboost_max - day_usage[interval_starts[slot_n] // (24 * 60)]
                amount = min(interval_max_energy[slot_n] - boost[slot_n], day_room, capacity - levels_boosted[slot_n])
                if amount <= 0.001:
                    continue
                boost[slot_n] += amount
                self.iboost_forecast_trim(demand, boost, stored_start, capacity)
                levels_boosted, levels_after = self.iboost_tank_trajectory(stored_start, capacity, demand, boost)
                day_usage = self.iboost_forecast_day_usage(interval_starts, boost, total_days)

        return self.plan_iboost_forecast_slots(interval_starts, boost, import_rates, stored_start, capacity, demand, uncovered_kwh)

    def iboost_forecast_day_usage(self, interval_starts, boost, total_days):
        """
        Sum the planned boost energy per calendar day, with today's already-consumed iBoost
        energy (iboost_today) included in day 0, for checking the per-day iboost_max_energy cap
        """
        day_usage = [0.0 for _ in range(total_days)]
        day_usage[0] = self.iboost_today
        for slot_n, start in enumerate(interval_starts):
            if boost[slot_n]:
                day = start // (24 * 60)
                day_usage[day] = dp3(day_usage[day] + boost[slot_n])
        return day_usage

    def iboost_forecast_trim(self, demand, boost, stored_start, capacity):
        """
        Trim planned boosts (in place) that would take the modelled tank level above the
        capacity, walking the intervals in time order with the boost-before-draw ordering the
        trajectory model uses. Earlier energy carries forward and replaces what is trimmed, so
        the level trajectory is unchanged by the trim.
        """
        level = stored_start
        for slot_n in range(len(boost)):
            if level + boost[slot_n] > capacity:
                boost[slot_n] = max(capacity - level, 0.0)
            level = min(level + boost[slot_n], capacity)
            level = max(level - demand[slot_n], 0.0)

    def plan_iboost_forecast_slots(self, interval_starts, boost, import_rates, stored_start, capacity, demand, uncovered_kwh):
        """
        Convert the per-interval boost energies from the forecast planner into iBoost plan slots.

        Slots use the same structure as the legacy smart plan (start, end, kwh, average, cost)
        with each slot priced at its own import rate and its length trimmed to the boost energy
        at full element power (in 5-minute steps), so the power implied by kwh over the slot
        length never exceeds the element power. The current interval's slot starts at
        minutes_now, never in the past. Residuals below one 5-minute step of element energy
        are dropped rather than floored up to a 5-minute slot, so the diverter (which runs at
        full power for the slot) never delivers far more than the plan published. Also logs
        the plan summary and, when debug is enabled, the modelled tank level trajectory.
        """
        plan = []
        five_minute_energy = self.iboost_max_power * 5
        for index, start in enumerate(interval_starts):
            kwh = boost[index]
            if kwh < max(five_minute_energy - 0.001, 0.001):
                continue
            interval = self.plan_interval_minutes
            slot_start = max(start, self.minutes_now)
            available = start + interval - slot_start
            length = min(max(self.quantise_slot_minutes(kwh / self.iboost_max_power, available), 5), available)
            new_slot = {}
            new_slot["start"] = slot_start
            new_slot["end"] = slot_start + length
            new_slot["kwh"] = dp3(kwh)
            new_slot["average"] = import_rates[index]
            new_slot["cost"] = dp2(import_rates[index] * kwh)
            plan.append(new_slot)

        plan = self.sort_window_by_time(plan)

        levels_boosted, levels_after = self.iboost_tank_trajectory(stored_start, capacity, demand, boost)
        if self.debug_enable:
            trajectory = [[interval_starts[index], dp3(levels_boosted[index]), dp3(levels_after[index])] for index in range(len(interval_starts))]
            self.log("Debug: iBoost forecast tank level trajectory (minute, post-boost, post-draw): {}".format(trajectory))
        self.log(
            "iBoost forecast plan booked {} kWh costing {} over {} slots, uncovered demand {} kWh, final tank level {} kWh".format(
                dp2(sum(boost)), dp2(sum(slot["cost"] for slot in plan)), len(plan), dp2(uncovered_kwh), dp2(levels_after[-1]) if levels_after else 0
            )
        )
        return plan

    def plan_car_charging(self, car_n, low_rates, load_step=None):
        """
        Plan when the car will charge, taking into account ready time and pricing.

        With a site import limit, load_step is the house load forecast to plan the car around (kWh per
        PREDICT_STEP keyed by minutes from now); without one the base forecast is built here (#5490).
        """
        plan = []
        car_soc = self.car_charging_soc[car_n]
        max_price = self.car_charging_plan_max_price[car_n]
        # Grid import left for this car under the site import limit, None when no limit is set (#5490)
        headroom = self.car_site_import_headroom(car_n, load_step=load_step)

        if self.car_charging_plan_smart[car_n]:
            price_sorted = self.sort_window_by_price(low_rates, reverse_time=True)
            price_sorted.reverse()
        else:
            price_sorted = [n for n in range(len(low_rates))]

        try:
            ready_time = datetime.strptime(self.car_charging_plan_time[car_n], "%H:%M:%S")
        except (ValueError, TypeError):
            ready_time = datetime.strptime("07:00:00", "%H:%M:%S")
            self.log("Warn: Car charging plan time for car {} is invalid".format(car_n))

        ready_minutes = ready_time.hour * 60 + ready_time.minute

        # Ready minutes wrap?
        if ready_minutes < self.minutes_now:
            ready_minutes += 24 * 60

        # car_charging_now never adds a slot here: this plan drives binary_sensor.predbat_car_charging_slot,
        # which starts the charger, so a slot for "charging now" kept a charge going on its own. The hold
        # for a car charging outside the plan is execute_plan()'s, and dynamic load models its load.
        for window_n in price_sorted:
            window = low_rates[window_n]

            start = max(window["start"], self.minutes_now)
            end = min(window["end"], ready_minutes)
            price = window["average"]

            # Stop once we have enough charge, allow small margin for rounding
            if (car_soc + 0.1) >= self.car_charging_limit[car_n]:
                break

            # Skip past windows
            if end <= start:
                continue

            # Skip over prices when they are too high
            if (max_price != 0) and price > max_price:
                continue

            # Without a site import limit the car charges at its full rate across the whole window. With one
            # the window is split into plan slots, each holding only what fits under the limit (#5490)
            if headroom is None:
                pieces = [(start, end, self.car_charging_rate[car_n] * (end - start) / 60)]
            else:
                pieces = self.car_site_import_pieces(car_n, start, end, headroom)

            for piece_start, piece_end, kwh in pieces:
                kwh_add = kwh * self.car_charging_loss
                kwh_left = max(self.car_charging_limit[car_n] - car_soc, 0)
                if kwh_left <= 0:
                    break

                # Clamp length to required amount (shorten the window)
                if kwh_add > kwh_left:
                    length = piece_end - piece_start
                    percent = kwh_left / kwh_add
                    new_length = self.quantise_slot_minutes(length * percent, length)
                    kwh = kwh * new_length / length
                    piece_end = piece_start + new_length
                    kwh_add = min(kwh * self.car_charging_loss, kwh_left)
                    kwh = kwh_add / self.car_charging_loss

                # Work out charging amounts
                if kwh > 0 and piece_end > piece_start:
                    car_soc = dp3(car_soc + kwh_add)
                    new_slot = {}
                    new_slot["start"] = piece_start
                    new_slot["end"] = piece_end
                    # start is clamped to minutes_now above so the kWh maths only counts time the car
                    # can still charge for, but that makes an in-progress window's start walk forward
                    # by plan_interval_minutes every cycle. Keep the window's real start for display
                    # and for anything driving a charger off the published plan (issue #269).
                    new_slot["start_orig"] = window["start"] if piece_start == start else piece_start
                    new_slot["kwh"] = dp3(kwh)
                    new_slot["average"] = window["average"]
                    new_slot["cost"] = dp2(new_slot["average"] * kwh)
                    new_slot["octopus"] = False
                    plan.append(new_slot)

        # Return sorted back in time order
        plan = self.sort_window_by_time(plan)
        if headroom is not None:
            plan = merge_car_slots(plan)
        return plan

    def car_site_import_headroom(self, car_n, load_step=None):
        """
        Grid import left for car car_n under site_import_limit, as kWh per PREDICT_STEP keyed by absolute minute,
        or None when no site import limit is set (#5490).

        The site import limit less the forecast house load, less what lower-numbered cars already plan to
        draw - cars share the headroom in car-number order, and the battery gets whatever is left in the
        prediction. load_step is the house load forecast to use: calculate_plan() passes the plan's own final
        forecast when it re-caps the cars (recap_car_slots_for_site_import()). Without it - when cars are first
        planned during the data fetch, before that forecast exists - the base forecast is built here (load
        history, load_scaling, any load_forecast sensor and manual load adjustments).
        """
        if not self.site_import_limit or self.site_import_limit <= 0:
            return None
        if load_step is None:
            load_step = self.step_data_history(
                self.load_minutes,
                self.minutes_now,
                forward=False,
                scale_fixed=self.load_scaling,
                type_load=True,
                load_forecast=self.load_forecast,
                load_adjust=self.manual_load_adjust,
            )
        limit_step = self.site_import_limit * PREDICT_STEP
        headroom = {}
        for minute in range(0, self.forecast_minutes, PREDICT_STEP):
            headroom[self.minutes_now + minute] = limit_step - load_step.get(minute, 0)

        # Take off what the cars before this one will draw, slot by slot and without rounding. A car charging now
        # outside its plan is modelled with a charging-now slot in front of its planned slots
        # (car_charging_slots_model()), and in_car_slot() takes the first slot covering a minute, so over the
        # minutes a charging-now slot covers it replaces any planned slot
        now_slots = self.car_charging_now_slots
        for other_car in range(min(car_n, len(self.car_charging_slots))):
            cancelled = self.car_cancelled_for_export.get(other_car, [])
            car_now = [(slot["start"], slot["end"], slot["kwh"]) for slot in (now_slots[other_car] if other_car < len(now_slots) else []) if slot["end"] > slot["start"]]
            car_planned = [(slot["start"], slot["end"], slot["kwh"]) for slot in self.car_charging_slots[other_car] if slot["end"] > slot["start"] and (slot["start"], slot["end"]) not in cancelled]
            for is_now, (start, end, kwh) in [(True, slot) for slot in car_now] + [(False, slot) for slot in car_planned]:
                kwh_per_minute = kwh / (end - start)
                for minute_absolute in headroom:
                    from_minute = max(start, minute_absolute)
                    to_minute = min(end, minute_absolute + PREDICT_STEP)
                    overlap = to_minute - from_minute
                    if overlap <= 0:
                        continue
                    if not is_now:
                        for now_start, now_end, _ in car_now:
                            overlap -= max(min(to_minute, now_end) - max(from_minute, now_start), 0)
                    if overlap > 0:
                        headroom[minute_absolute] -= kwh_per_minute * overlap

        return {minute_absolute: max(available, 0) for minute_absolute, available in headroom.items()}

    def recap_car_slots_for_site_import(self, load_minutes_step):
        """
        Re-plan the cars Predbat planned itself against the plan's final house load forecast, so cars plus house
        stay within site_import_limit in every slot (#5490).

        Cars are first planned during the data fetch, before the in-day adjustment, load divergence and dynamic
        baseline shape the final forecast, so their slots were capped against a different house load - higher
        or lower - than the plan then uses. Re-planning here, in car-number order, makes the two agree; the
        prediction's battery clamp already uses this forecast. Cars Predbat did not plan (Octopus Intelligent,
        car_charging_plan_enable off, not plugged in) keep their slots and still take their headroom first if
        lower-numbered. Nothing happens without a limit.
        """
        if not self.site_import_limit or self.site_import_limit <= 0:
            return
        planned = self.car_planned_by_predbat
        for car_n in range(min(self.num_cars, len(self.car_charging_slots))):
            if car_n not in planned:
                continue
            slots = self.plan_car_charging(car_n, self.low_rates_tariff, load_step=load_minutes_step)
            if slots != self.car_charging_slots[car_n]:
                self.log("Car {} charging plan re-capped to site_import_limit with the final house load forecast: {}".format(car_n, slots))
            self.car_charging_slots[car_n] = slots

    def car_site_import_pieces(self, car_n, start, end, headroom):
        """
        Split a car charging window into plan_interval_minutes slots, each with the grid kWh the car can
        draw in it under the site import limit: its full car_charging_rate where there is room, less where
        the house and earlier cars leave less, nothing where they leave none. Returns (start, end, kWh) tuples.

        A slot's energy is spread evenly across it, so each slot runs at the lowest headroom of any 5-minute
        step in it - the house load can vary within a slot, and an average would put some steps over the limit.
        """
        pieces = []
        rate_step = self.car_charging_rate[car_n] * PREDICT_STEP / 60.0
        interval = max(self.plan_interval_minutes, PREDICT_STEP)
        piece_start = start
        while piece_start < end:
            piece_end = min(end, (piece_start // interval + 1) * interval)
            step_kwh = rate_step
            for minute_absolute in range(piece_start, piece_end, PREDICT_STEP):
                key = self.minutes_now + ((minute_absolute - self.minutes_now) // PREDICT_STEP) * PREDICT_STEP
                step_kwh = min(step_kwh, headroom.get(key, 0))
            # A window can start or end part way through a 5-minute step: that step's headroom still applies
            last_key = self.minutes_now + ((piece_end - 1 - self.minutes_now) // PREDICT_STEP) * PREDICT_STEP
            step_kwh = min(step_kwh, headroom.get(last_key, 0))
            kwh = step_kwh * (piece_end - piece_start) / PREDICT_STEP
            if kwh > 0.0001:
                pieces.append((piece_start, piece_end, kwh))
            piece_start = piece_end
        return pieces

    def car_charge_slot_kwh(self, minute_start, minute_end, car_n=None):
        """
        Work out car charging amount in KWh for given self.plan_interval_minutes-minute slot, for all cars or just car_n
        (slots cancelled for an export are left out, see car_charge_slot_kwh_cancelled())
        """
        car_charging_kwh = 0.0
        if self.num_cars > 0:
            for car_n in range(self.num_cars) if car_n is None else [car_n]:
                cancelled = self.car_cancelled_for_export.get(car_n, [])
                for window in self.car_charging_slots[car_n]:
                    start = window["start"]
                    end = window["end"]
                    if (start, end) in cancelled:
                        continue
                    if start < minute_end and end > minute_start:
                        kwh = 0
                        if end != start:
                            kwh = dp2(window["kwh"]) / (end - start)
                        for minute_offset in range(minute_start, minute_end, PREDICT_STEP):
                            if minute_offset >= start and minute_offset < end:
                                car_charging_kwh += kwh * PREDICT_STEP
            car_charging_kwh = dp2(car_charging_kwh)
        return car_charging_kwh

    def car_charge_slot_kwh_cancelled(self, minute_start, minute_end):
        """
        Car charging in kWh that dynamic load has cancelled for the given self.plan_interval_minutes-minute
        slot - the car was not charging, so the plan does not count on it, but it is still shown with a "?".
        A slot cancelled for an export is shown the same way, with all of its kWh.
        """
        car_charging_kwh = 0.0
        for car_n in range(self.num_cars):
            cancelled = self.car_cancelled_for_export.get(car_n, [])
            for window in self.car_charging_slots[car_n] if car_n < len(self.car_charging_slots) else []:
                start = window["start"]
                end = window["end"]
                kwh_cancelled = window.get("kwh_cancelled", 0)
                if (start, end) in cancelled:
                    kwh_cancelled += window.get("kwh", 0)
                if kwh_cancelled and start < minute_end and end > minute_start and end != start:
                    kwh = dp2(kwh_cancelled) / (end - start)
                    for minute_offset in range(minute_start, minute_end, PREDICT_STEP):
                        if start <= minute_offset < end:
                            car_charging_kwh += kwh * PREDICT_STEP
        return dp2(car_charging_kwh)

    def car_charge_slot_rate(self, minute_start, minute_end):
        """
        Work out the car's own effective import rate (p/kWh) for the given
        self.plan_interval_minutes-minute slot - the kWh-weighted average across any
        car_charging_slots windows active in it. This can differ from the general household
        import rate once a car's IOG dispatch cap is exhausted for the day (batpred#4646).
        Returns None if no car charging in this slot.
        """
        total_kwh = 0.0
        total_cost = 0.0
        if self.num_cars > 0:
            for car_n in range(self.num_cars):
                for window in self.car_charging_slots[car_n]:
                    if "average" not in window:
                        # Non-Octopus historical reconstruction (Yesterday view) appends slots from
                        # the car's own energy sensor with no rate at all - treating that as 0p/kWh
                        # would drag the weighted average down and falsely flag ordinary charging as
                        # diverging from the house rate. Skip rather than guess.
                        continue
                    start = window["start"]
                    end = window["end"]
                    if start < minute_end and end > minute_start and end != start:
                        overlap_start = max(start, minute_start)
                        overlap_end = min(end, minute_end)
                        kwh = dp2(window["kwh"]) * (overlap_end - overlap_start) / (end - start)
                        total_kwh += kwh
                        total_cost += kwh * window["average"]
        if total_kwh > 0.0001:
            return dp2(total_cost / total_kwh)
        return None

    def exports_in_blocked_slot(self, export_windows, export_limits):
        """
        Whether a previous plan must be replaced because an export it plans, from now on, falls in a minute
        set_export_block_cheap_import blocked (export_blocked_minutes, from export_rates_without_cheap_import()).
        An idle window plans nothing. Only when Predbat plans the export windows itself: otherwise the plan
        starts from the inverter's own export windows, which the switch does not filter, so a new plan would
        hold the same export and replacing the old one on every cycle would only defeat metric_min_improvement_plan.
        """
        if not self.export_blocked_minutes or not (self.calculate_best_export and self.set_export_window):
            return False
        for window, limit in zip(export_windows, export_limits):
            if export_mode_of(limit) == EXPORT_MODE_IDLE:
                continue
            for minute in range(max(window["start"], self.minutes_now), window["end"]):
                if minute in self.export_blocked_minutes:
                    return True
        return False

    def export_freeze_over_car(self, window_start, window_end):
        """
        Whether freeze export must not be tried in this export window: cancelling for export is on and the window
        is over a car slot. The export gate admits such a window only because a full export over it cancels the
        slot; freeze cancels nothing, so it keeps the hard block hit_car_window() gives it elsewhere.

        With the switch off car_cancel_keys is empty and this is one test: the gate already turns such windows away.
        """
        return bool(self.car_cancel_keys) and not self.car_charging_from_battery and self.hit_car_window(window_start, window_end)

    def hit_uncancellable_car_window(self, window_start, window_end):
        """Does this window intersect a car charging window that an export may not cancel?

        The same scan as hit_car_window() without the cache, skipping the slots in car_cancel_keys. The
        keys index the car_charging_slots_model() lists, which are the lists scanned here.
        """
        if self.num_cars <= 0:
            return False

        car_slots = self.car_charging_slots_model()
        for car_n in range(self.num_cars):
            for index, window in enumerate(car_slots[car_n]):
                if window["end"] > window_start and window["start"] < window_end and dp2(window["kwh"]) > 0 and (car_n, index) not in self.car_cancel_keys:
                    return True
        return False

    def hit_car_window(self, window_start, window_end, cache=None):
        """Does this window intersect a car charging window?

        cache, when given, is a caller-owned dict of (start, end) -> hit. The optimiser asks the same
        question about the same handful of windows millions of times per plan, so the caller keeps a dict
        for as long as car_charging_slots cannot change underneath it and the scan collapses to a lookup.
        Deliberately not held on self: the lifetime then belongs to whoever knows when the slots change.

        The slot scan tests the intersection before dp2(): rounding every slot's kwh up front made this the
        most expensive function in planning for anyone with an EV, since the rounding was being done for
        nearly every slot the overlap test then discarded (6.45us -> 1.08us per call at 48 slots). dp2 is
        pure, so testing it last cannot change the answer.
        """
        if self.num_cars <= 0:
            # No car, no cache work - this is the common case and it has to stay a single test
            return False

        key = (window_start, window_end)
        if cache is not None:
            hit = cache.get(key)
            if hit is not None:
                return hit

        hit = False
        car_slots = self.car_charging_slots_model()
        for car_n in range(self.num_cars):
            for window in car_slots[car_n]:
                if window["end"] > window_start and window["start"] < window_end and dp2(window["kwh"]) > 0:
                    hit = True
                    break
            if hit:
                break

        if cache is not None:
            cache[key] = hit
        return hit
