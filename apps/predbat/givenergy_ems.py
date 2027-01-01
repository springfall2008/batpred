# -----------------------------------------------------------------------------
# Predbat Home Battery System
# Copyright Trefor Southwell 2026 - All Rights Reserved
# This application maybe used for personal use only and not for commercial use
# -----------------------------------------------------------------------------
# fmt off
# pylint: disable=consider-using-f-string
# pylint: disable=line-too-long
# pylint: disable=attribute-defined-outside-init
"""
What a GivEnergy EMS looks like to Predbat, shared by every component that drives one (GE Cloud, and GivTCP since
#6497): the GEE inverter type's behaviour, and the house load worked out from the EMS's daily counters.
"""

from datetime import datetime, timedelta

from utils import dp4

# How a GEE inverter (a whole plant driven through its EMS) behaves, as a component's capabilities row states it
GEE_CAPABILITIES = {
    "support_charge_freeze": True,
    "support_discharge_freeze": False,
    "support_feedin_first": False,
    "can_span_midnight": False,
    "charge_discharge_with_rate": False,
    "charge_control_immediate": True,
    "target_soc_used_for_discharge": False,
}

# The whole day, as an EMS site's slot 1 windows are held: a battery inverter's own, so they never override a command from
# the EMS (#3781), and the EMS's discharge slot 1, as the plant cannot discharge outside it (#6693)
EMS_SLOT_FULL_DAY_START = "00:00"
EMS_SLOT_FULL_DAY_END = "23:59"

# A write putting an EMS site back to its baseline that failed is not tried again for this long, doubling on each further
# failure up to the maximum, so a register the EMS keeps refusing does not cost a set of retries on every poll
EMS_REPAIR_BACKOFF_SECONDS = 60 * 60
EMS_REPAIR_BACKOFF_MAX_SECONDS = 24 * 60 * 60

# The daily counters an EMS's house load is balanced from
EMS_COUNTER_NAMES = ("import", "export", "solar", "discharge", "charge")

# How close to local midnight (either side) a fall in an EMS daily counter is taken as the daily reset, and the fall
# below which a change is rounding noise (also the level under which a counter counts as freshly reset)
EMS_LOAD_RESET_WINDOW_MINUTES = 60
EMS_LOAD_RESET_STEP_KWH = 1.0


def ems_load_balance(counters):
    """
    House load from an EMS's daily counters by energy balance: what came in from the grid, the panels and
    the battery, less what went out to the grid and into the battery. Never below 0.
    """
    return max(0.0, counters["import"] - counters["export"] + counters["solar"] + counters["discharge"] - counters["charge"])


def ems_load_step(state, counters, now):
    """
    Advance an EMS's derived load_today by one read of its daily counters: (new state, load in kWh). Pure.

    GivEnergy does not reset the five counters together at midnight - one may read 0 while another still holds
    yesterday's total for a poll or two - and a balance taken across that split would jump by tens of kWh, which
    load_today's history would count as load. So each counter is held at its highest value of the day, and once one
    falls by EMS_LOAD_RESET_STEP_KWH or more near local midnight (or on a later day, should reads have stalled across
    midnight) the load reads 0 until every counter has reset, or EMS_LOAD_RESET_WINDOW_MINUTES pass. A fall at any
    other time is ignored.

    state is None before the first read. A first read in the hour after midnight with any counter still above
    EMS_LOAD_RESET_STEP_KWH may be such a split, so it holds at 0 as a reset would, until the counters have all reset
    or the hour is over; earlier in the day the counters first seen are today's.
    """
    window = timedelta(minutes=EMS_LOAD_RESET_WINDOW_MINUTES)
    if state is None:
        state = {"latched": dict(counters), "day": now.date(), "reset_from": None, "reset_since": None}
        after_midnight = now.hour * 60 + now.minute < EMS_LOAD_RESET_WINDOW_MINUTES
        if after_midnight and any(value >= EMS_LOAD_RESET_STEP_KWH for value in counters.values()):
            # Counted from midnight, so the hold ends when the window after midnight does
            state["reset_from"] = dict(counters)
            state["reset_since"] = now.replace(hour=0, minute=0, second=0, microsecond=0)
    else:
        state = {"latched": dict(state["latched"]), "day": state["day"], "reset_from": state["reset_from"], "reset_since": state["reset_since"]}
        latched = state["latched"]
        if state["reset_from"] is None:
            minute_of_day = now.hour * 60 + now.minute
            near_midnight = minute_of_day < EMS_LOAD_RESET_WINDOW_MINUTES or minute_of_day >= 24 * 60 - EMS_LOAD_RESET_WINDOW_MINUTES
            fallen = any(latched[name] - counters[name] >= EMS_LOAD_RESET_STEP_KWH for name in counters)
            if fallen and (near_midnight or now.date() > state["day"]):
                state["reset_from"] = dict(latched)
                state["reset_since"] = now
            else:
                for name in counters:
                    latched[name] = max(latched[name], counters[name])
    if state["reset_from"] is not None:
        reset_from = state["reset_from"]
        all_reset = all(counters[name] < EMS_LOAD_RESET_STEP_KWH or counters[name] <= reset_from[name] - EMS_LOAD_RESET_STEP_KWH for name in counters)
        if all_reset or (now - state["reset_since"]) >= window:
            # The day the new counters belong to: a reset just before midnight starts tomorrow
            state = {"latched": dict(counters), "day": (now + window).date(), "reset_from": None, "reset_since": None}
    load = 0.0 if state["reset_from"] is not None else ems_load_balance(state["latched"])
    return state, dp4(load)


class EMSLoadReset:
    """
    A component's derived EMS load_today, one ems_load_step() state per EMS, with a reset in progress kept in storage
    so a restart part-way through one carries on holding at 0 rather than taking the partly reset counters as today's.
    Outside a reset the counters a fresh start first sees are today's (ems_load_step()), so nothing else is kept.

    The component sets ems_load_state = {} and the two class attributes below; storage keys are str(ems).
    """

    EMS_LOAD_STORAGE_MODULE = None
    EMS_LOAD_LOG_NAME = None

    async def ems_load_update(self, ems, counters, now):
        """The derived load_today in kWh of the EMS keyed ems, from one read of its daily counters."""
        state = self.ems_load_state.get(ems)
        if state is None:
            state = await self.restore_ems_load_reset(ems, now)
        was_resetting = state is not None and state["reset_from"] is not None
        state, load = ems_load_step(state, counters, now)
        self.ems_load_state[ems] = state
        if (state["reset_from"] is not None) != was_resetting:
            await self.save_ems_load_reset()
        return load

    async def save_ems_load_reset(self):
        """Keep the EMS load resets in progress in storage, the counters each started from and when; an empty map when there are none."""
        storage = self.storage
        if not storage:
            return
        resets = {str(ems): {"reset_from": state["reset_from"], "reset_since": state["reset_since"].isoformat()} for ems, state in self.ems_load_state.items() if state["reset_from"] is not None}
        await storage.save(self.EMS_LOAD_STORAGE_MODULE, "ems_load_reset", resets, format="json", expiry=None)

    async def restore_ems_load_reset(self, ems, now):
        """
        The ems_load_step() state of a load reset that was in progress for the EMS keyed ems when the component last
        stopped, or None when there was none, it has run its EMS_LOAD_RESET_WINDOW_MINUTES, or storage holds nothing usable.
        """
        storage = self.storage
        if not storage:
            return None
        resets = await storage.load(self.EMS_LOAD_STORAGE_MODULE, "ems_load_reset")
        entry = resets.get(str(ems)) if isinstance(resets, dict) else None
        if not isinstance(entry, dict):
            return None
        try:
            reset_since = datetime.fromisoformat(entry["reset_since"])
            reset_from = {name: float(entry["reset_from"][name]) for name in EMS_COUNTER_NAMES}
            age = now - reset_since
        except (KeyError, TypeError, ValueError):
            return None
        if age < timedelta(0) or age >= timedelta(minutes=EMS_LOAD_RESET_WINDOW_MINUTES):
            return None
        self.log("{}: EMS {} restarted part-way through its midnight counter reset (started {}), holding load_today at 0 until it completes".format(self.EMS_LOAD_LOG_NAME, ems, reset_since))
        return {"latched": dict(reset_from), "day": reset_since.date(), "reset_from": reset_from, "reset_since": reset_since}
