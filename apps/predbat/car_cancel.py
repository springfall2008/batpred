# -----------------------------------------------------------------------------
# Predbat Home Battery System
# Copyright Trefor Southwell 2026 - All Rights Reserved
# This application maybe used for personal use only and not for commercial use
# -----------------------------------------------------------------------------
# fmt: off
# pylint: disable=consider-using-f-string
# pylint: disable=line-too-long
"""
Shared rules for cancelling a car charging slot so the battery can export over it.

Which car slots an export may cancel, and which of those a given set of export windows does cancel.
Both the plan search and the prediction engines use these, so they cannot disagree.

The cancel table works out, once per plan, everything a prediction needs per step to cancel a slot,
so the engines' hot loops only look things up.
"""

from math import isfinite
from typing import NamedTuple

from const import EXPORT_MODE_TARGET, PREDICT_STEP
from utils import dp2, export_mode_of, round_out_to_period

# The most slots the planner tracks as cancellable: the cancelled set is a bit mask. Must equal PK_CANCEL_MAX_SLOTS in
# prediction_kernel.cpp (it sizes PkContext's cancel arrays), so a change to either needs a KERNEL_ABI_VERSION bump
CAR_CANCEL_MAX_SLOTS = 64

# The buy-back penalty on each cancelled kWh is rate_max_base times this. Without a margin a slot already at the peak
# rate costs nothing to cancel, and the plan cancels it through an export of next to nothing just to stop the battery
# holding for the car, ignoring that the car's later charge holds it again. The penalty is also charged on at least the
# car's full charge rate over the slot (floor_kw), as the battery it frees grows with the slot's length, not its energy.
# With car_charging_cancel_export_rate above 0 the penalty is the dearest cancellable slot's import rate times this margin,
# or the cheapest base import rate if higher, instead (see build_car_cancel_table())
CAR_CANCEL_PENALTY_MARGIN = 1.1

# The kernel uses the same non-finite sentinel, leaving every finite price available for cancellation.
NO_DISPATCH_REVERT_RATE = float("-inf")


class CancelSlot(NamedTuple):
    """A car charging slot that an export may cancel."""

    car_n: int
    index: int  # Position in that car's car_charging_slots_model() list
    start: int
    end: int
    forced: bool  # A charger component is force-holding the car off, so the slot is cancelled whatever the plan does


def cancellable_slots(car_slots_model, now_slot_counts, cancellable_cars, held_until, minutes_now):
    """
    The car slots an export may cancel, sorted by (start, car_n) and capped at CAR_CANCEL_MAX_SLOTS.

    A slot qualifies when its car is cancellable, or force-held and the slot forced, it is not a car_charging_now_slots
    entry (those come first in the model list, now_slot_counts of them), it has energy and it ends
    after now. held_until maps car_n to an absolute minute; a slot ending by then is forced. One that runs on
    past the hold's end is not: it is published whole when cancelled, and the charger's hold extends into any
    cancelled slot under way at its end, so forcing it would let the hold carry itself on for as long as
    Octopus keeps extending the dispatch. An export over it may still cancel it, and so extend the hold.
    """
    slots = []
    for car_n, car_slots in enumerate(car_slots_model):
        if car_n not in cancellable_cars and car_n not in held_until:
            continue
        first = now_slot_counts[car_n] if car_n < len(now_slot_counts) else 0
        hold_end = held_until.get(car_n)
        for index, slot in enumerate(car_slots):
            if index < first or dp2(slot.get("kwh", 0)) <= 0 or slot["end"] <= minutes_now:
                continue
            forced = hold_end is not None and slot["end"] <= hold_end
            if not forced and car_n not in cancellable_cars:
                continue
            slots.append(CancelSlot(car_n, index, slot["start"], slot["end"], forced))
    slots.sort(key=lambda slot: (slot.start, slot.car_n))
    return slots[:CAR_CANCEL_MAX_SLOTS]


def cancelled_mask(slots, export_window, export_limits):
    """
    Bit j set for every slot j that is forced, or that a target-mode export window overlaps.

    Freeze and idle windows export nothing, so they cancel nothing.
    """
    mask = 0
    for j, slot in enumerate(slots):
        if slot.forced:
            mask |= 1 << j
            continue
        for window, limit in zip(export_window, export_limits):
            if export_mode_of(limit) == EXPORT_MODE_TARGET and window["start"] < slot.end and window["end"] > slot.start:
                mask |= 1 << j
                break
    return mask


def cancelled_windows(slots, mask):
    """car_n -> the (start, end) of every slot in the mask, time-ordered."""
    result = {}
    for j, slot in enumerate(slots):
        if mask & (1 << j):
            result.setdefault(slot.car_n, []).append((slot.start, slot.end))
    for windows in result.values():
        windows.sort()
    return result


class CarCancelTable:
    """
    The per-step lookups a prediction needs to cancel car slots, built once per plan by build_car_cancel_table().

    Step k covers absolute minute minutes_now + k * PREDICT_STEP.

    - slots: the cancellable slots; bit j of a mask is slots[j].
    - forced_mask: the bits of the slots a charger is force-holding off, cancelled whatever the plan does.
    - slot_flat: car_n * n_steps + k -> the j of the slot in_car_slot() picks for that car at that step, or -1
      when the slot it picks is not cancellable (or there is none).
    - need_mask: per step, the bits of the cancellable dispatches covering it (rounded out to half hours).
    - trusted: per step, 1 when a dispatch that cannot be cancelled covers it, so its rate stays cheap.
    - revert_rate: per step, the rate after cancelling a dispatch, or NO_DISPATCH_REVERT_RATE.
    - penalty_rate: what each cancelled kWh costs to buy back, rate_max_base times CAR_CANCEL_PENALTY_MARGIN, or, when
      car_charging_cancel_export_rate is above 0, the highest of the cheapest base import rate, the dearest non-forced
      cancellable slot's import rate (slot_import_rate()) times CAR_CANCEL_PENALTY_MARGIN, and 0.
    - floor_kw: per slot, the car's charge rate; a cancelled step is charged the penalty on at least this.
    """

    __slots__ = ("slots", "forced_mask", "n_steps", "slot_flat", "need_mask", "trusted", "revert_rate", "penalty_rate", "floor_kw")

    def __init__(self, slots, forced_mask, n_steps, slot_flat, need_mask, trusted, revert_rate, penalty_rate, floor_kw):
        self.slots = slots
        self.forced_mask = forced_mask
        self.n_steps = n_steps
        self.slot_flat = slot_flat
        self.need_mask = need_mask
        self.trusted = trusted
        self.revert_rate = revert_rate
        self.penalty_rate = penalty_rate
        self.floor_kw = floor_kw


def step_range(minutes_now, n_steps, start, end):
    """The steps whose first minute falls in [start, end), clipped to the horizon."""
    first = max(-(-(start - minutes_now) // PREDICT_STEP), 0)
    last = min(-(-(end - minutes_now) // PREDICT_STEP), n_steps)
    return range(first, last)


def slot_import_rate(base, car_slot):
    """
    The dearest rate a car slot buys its energy at from now on: the step's import rate, or for an Octopus dispatch
    its average if higher, as a dispatch above the cap is billed at that (the prediction's car_rate_premium).
    """
    rate_import = base.rate_import
    rate = max((rate_import.get(minute, 0) for minute in range(max(car_slot["start"], base.minutes_now), car_slot["end"], PREDICT_STEP)), default=0)
    if car_slot.get("octopus", False):
        rate = max(rate, car_slot.get("average", 0))
    return float(rate)


def build_car_cancel_table(base, car_slots_model, slots, threshold=None):
    """
    The cancel table for this plan, or None when no slot can be cancelled.

    threshold is the car_charging_cancel_export_rate the slots were gated on, read from the base when None.

    car_slots_model is the list the prediction models (car_charging_slots_model()), which slots index into.
    A dispatch is a slot marked octopus. Reversion prices apply only to dispatch discounts that vanish
    on cancellation and have no independent saving session. Native EDF uses the supplied tariff price
    for that minute. Other sources retain the peak fallback outside the fixed IOG window.
    A step reverts only if every dispatch covering it is cancelled (see step_reverted()).
    """
    if not slots:
        return None
    minutes_now = base.minutes_now
    n_steps = base.forecast_minutes // PREDICT_STEP
    num_cars = base.num_cars
    slot_j = {(slot.car_n, slot.index): j for j, slot in enumerate(slots)}
    forced_mask = 0
    for j, slot in enumerate(slots):
        if slot.forced:
            forced_mask |= 1 << j

    slot_flat = [-1] * (num_cars * n_steps)
    need_mask = [0] * n_steps
    trusted = [0] * n_steps
    for car_n in range(num_cars):
        car_slots = car_slots_model[car_n] if car_n < len(car_slots_model) else []
        offset = car_n * n_steps
        # Painted last slot first, so where slots overlap the first in model order wins, as in in_car_slot()
        for index in range(len(car_slots) - 1, -1, -1):
            slot = car_slots[index]
            j = slot_j.get((car_n, index), -1)
            for k in step_range(minutes_now, n_steps, slot["start"], slot["end"]):
                slot_flat[offset + k] = j
        for index, slot in enumerate(car_slots):
            if not slot.get("octopus", False):
                continue
            start, end = round_out_to_period(slot["start"], slot["end"])
            j = slot_j.get((car_n, index), -1)
            if j >= 0:
                bit = 1 << j
                for k in step_range(minutes_now, n_steps, start, end):
                    need_mask[k] |= bit
            elif dp2(slot.get("kwh", 0)) > 0:
                for k in step_range(minutes_now, n_steps, start, end):
                    trusted[k] = 1

    peak_rate = float(base.rate_max_base)
    # With an export rate threshold above 0, car_cancel_slots() has already dropped the slots exporting below it, and the
    # car is assumed to charge again later at the tariff's cheapest rate. The prediction never replans that later charge,
    # so the energy is added back: dropping the slot's import with nothing added back would be a phantom saving the plan
    # would chase with token exports. Added back at no less than the dearest slot's own rate plus the margin, so no slot
    # is cheaper to cancel than to keep: without the margin a cancel nets to nothing but still frees the battery from
    # holding for the car, which a token export would buy. A cheaper slot costs a little more to cancel, the cautious
    # side. Never below 0. A forced slot is cancelled in every plan, so its rate cannot change a decision and does not count
    if threshold is None:
        threshold = base.car_cancel_export_rate()
    if threshold > 0:
        dearest_slot = max((slot_import_rate(base, car_slots_model[slot.car_n][slot.index]) for slot in slots if not slot.forced), default=0.0)
        penalty_rate = max(float(base.rate_min_base), dearest_slot * CAR_CANCEL_PENALTY_MARGIN, 0.0)
    else:
        penalty_rate = peak_rate * CAR_CANCEL_PENALTY_MARGIN
    revert_rate = [NO_DISPATCH_REVERT_RATE] * n_steps
    if not base.dispatch_billing_window():
        io_adjusted = base.io_adjusted
        saving_minutes = base.rate_import_saving_minutes
        edf_rates = getattr(base, "edf_dispatch_base_rates", None)
        for k in range(n_steps):
            minute = minutes_now + k * PREDICT_STEP
            if not io_adjusted.get(minute, False) or minute in saving_minutes:
                continue
            if edf_rates is None:
                if peak_rate >= 0 and not base.in_iog_fixed_window(minute):
                    revert_rate[k] = peak_rate
                continue
            if base.rate_import_replicated.get(minute) in ("manual", "user"):
                continue
            tariff_rate = edf_rates.get(minute)
            if type(tariff_rate) in (int, float) and isfinite(tariff_rate) and tariff_rate > base.rate_import.get(minute, tariff_rate):
                revert_rate[k] = tariff_rate
    car_rate = base.car_charging_rate
    floor_kw = [float(car_rate[slot.car_n]) if slot.car_n < len(car_rate) else 0.0 for slot in slots]
    return CarCancelTable(slots, forced_mask, n_steps, slot_flat, need_mask, trusted, revert_rate, penalty_rate, floor_kw)


def step_reverted(table, k, mask):
    """Whether step k's dispatch rate reverts: it can revert, nothing trusted covers it, and every dispatch covering it is cancelled."""
    need = table.need_mask[k]
    return isfinite(table.revert_rate[k]) and not table.trusted[k] and need != 0 and not (need & ~mask)
