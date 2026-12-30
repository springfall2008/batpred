# -----------------------------------------------------------------------------
# Predbat Home Battery System
# Copyright Trefor Southwell 2026 - All Rights Reserved
# This application maybe used for personal use only and not for commercial use
# -----------------------------------------------------------------------------

"""Clipping exposure: how much solar each PV scenario could lose to the inverter or export limit before midnight.

This is a measure of exposure, independent of any plan. For each 5-minute step of a scenario's PV and the central load:

- on a hybrid inverter, the PV the inverter can pass is min(inverter limit, (export limit + load) / inverter loss) -
  the inverter limit applies on the DC side and the export limit on the AC side, after the inverter's loss - and the
  rest must go into the battery (on the DC side) or be lost;
- on an AC-coupled system, the solar inverter's own clipping (pv_ac_limit) is lost whatever the battery does, so only
  solar beyond the export limit plus load counts, and the battery can only take it as fast as the battery inverter
  charges.

The part the battery could take at its maximum charge rate is the potential clipping: lost unless the battery has
room then. Anything beyond that is lost even with an empty battery. After the last step with any excess, the refill is
the solar to spare over load (positive steps only) up to midnight: what could top the battery up again if more room was
made than the clipping used. Energies are priced at each step's own export rate.
"""

from const import PREDICT_STEP

CLIP_SCENARIOS = (("pv10", "PV10"), ("pv50", "PV50"), ("pv90", "PV90"))


def clip_charge_rate(hybrid, rate_ac, rate_dc, scaling, inverter_limit):
    """The fastest the battery can take solar over the limit, in kWh per minute, as prediction.py charges it from PV.

    A hybrid charges from PV on the DC side at the DC rate; an AC-coupled battery charges through its own inverter, so
    at no more than that inverter's limit. scaling is battery_rate_max_scaling (times charge_scaling10 for PV10).
    """
    if hybrid:
        return rate_dc * scaling
    return min(rate_ac * scaling, inverter_limit)


def clip_exposure(pv_step, load_step, steps, minutes_now, inverter_limit, export_limit, charge_rate, hybrid, rate_export, pv_ac_limit=0.0, inverter_loss=1.0):
    """The clipping exposure of one PV scenario over the given number of steps from now.

    pv_step and load_step are kWh per PREDICT_STEP keyed by minutes from now; the limits and charge_rate are kWh per
    minute; rate_export is keyed by minutes from midnight. Returns a dict of kWh, pence, hours and the window's first
    and last minute (from midnight), or None for the window when nothing is over the limit. inverter_loss is the
    fraction the inverter passes on (1 minus the inverter_loss setting).
    """
    inverter_step = inverter_limit * PREDICT_STEP
    export_step = export_limit * PREDICT_STEP
    charge_step = charge_rate * PREDICT_STEP
    pv_ac_step = pv_ac_limit * PREDICT_STEP

    flows = []
    for offset in range(0, steps * PREDICT_STEP, PREDICT_STEP):
        pv = pv_step.get(offset, 0.0)
        load = load_step.get(offset, 0.0)
        if hybrid:
            room = min(inverter_step, (export_step + load) / inverter_loss)
        else:
            if pv_ac_step > 0:
                pv = min(pv, pv_ac_step)
            room = export_step + load
        flows.append((offset, pv, load, max(pv - room, 0.0)))

    over = [offset for offset, _, _, excess in flows if excess > 0]
    result = {
        "window_start": None,
        "window_end": None,
        "potential_kwh": 0.0,
        "potential_cost": 0.0,
        "unavoidable_kwh": 0.0,
        "refill_kwh": 0.0,
        "refill_cost": 0.0,
        "refill_hours": 0.0,
        "export_rate_max_after": 0.0,
    }
    if not over:
        return result
    window_end = over[-1] + PREDICT_STEP
    result["window_start"] = minutes_now + over[0]
    result["window_end"] = minutes_now + window_end

    for offset, pv, load, excess in flows:
        rate = rate_export.get(minutes_now + offset, 0.0)
        potential = min(excess, charge_step)
        result["potential_kwh"] += potential
        result["potential_cost"] += potential * rate
        result["unavoidable_kwh"] += excess - potential
        if offset >= window_end:
            spare = max(pv - load, 0.0)
            result["refill_kwh"] += spare
            result["refill_cost"] += spare * rate
            if spare > 0:
                result["refill_hours"] += PREDICT_STEP / 60.0
            result["export_rate_max_after"] = max(result["export_rate_max_after"], rate)
    return result
