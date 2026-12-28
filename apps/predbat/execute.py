"""Execution module for applying optimised charge/discharge plans to inverters.

Handles the translation of PredBat's optimised plan into concrete inverter
control actions. Manages charge window programming, discharge/export scheduling,
reserve level adjustments, and multi-inverter balancing.
"""

# -----------------------------------------------------------------------------
# Predbat Home Battery System
# Copyright Trefor Southwell 2026 - All Rights Reserved
# This application maybe used for personal use only and not for commercial use
# -----------------------------------------------------------------------------
# fmt off
# pylint: disable=consider-using-f-string
# pylint: disable=line-too-long
# pylint: disable=attribute-defined-outside-init

from datetime import timedelta, datetime
from functools import partial
from const import (
    MINUTE_WATT,
    CAR_CHARGING_POWER_NEGATIVE_W,
    RUN_EVERY,
    INVERTER_QUICK_UPDATE_SECONDS,
    EXPORT_LIMIT_IDLE,
    EXPORT_MODE_TARGET,
    EXPORT_MODE_FREEZE,
    EXPORT_MODE_IDLE,
    CHARGE_STATE_PRECEDENCE,
    EXPORT_STATE_PRECEDENCE,
    RUN_STATE_DEMAND,
    RUN_STATE_CHARGING,
    RUN_STATE_FREEZE_CHARGING,
    RUN_STATE_HOLD_CHARGING,
    RUN_STATE_EXPORTING,
    RUN_STATE_FREEZE_EXPORTING,
    RUN_STATE_HOLD_EXPORTING,
    RUN_STATE_CROSS_CHARGING,
    RUN_STATE_HOLD_FOR_CAR,
    RUN_STATE_HOLD_FOR_IBOOST,
    RUN_STATE_READ_ONLY,
    RUN_STATE_CALIBRATION,
    EXPORT_STATUS_NONE,
    EXPORT_STATUS_TARGET,
    EXPORT_STATUS_FREEZE,
    RESERVE_HOLD_MARGIN_PERCENT,
    RESERVE_HOLD_HYSTERESIS_PERCENT,
    CHARGE_WINDOW_HOLD_HYSTERESIS_PERCENT,
    CHARGE_WINDOW_HOLD_MINUTES,
    CHARGE_WINDOW_HOLD_RENEW_MARGIN,
    INVERTER_MODE_CHARGING,
    INVERTER_MODE_DEMAND,
    INVERTER_MODE_EXPORTING,
    INVERTER_MODE_FREEZE_EXPORT,
    INVERTER_MODE_HOLD,
)
from battery_rate_grid import COLUMNS, rate_grid_curve
from utils import (
    services_send_power,
    dp0,
    dp2,
    dp3,
    calc_percent_limit,
    find_charge_rate,
    balance_inverters,
    learn_rate_ceilings,
    allocate_export_rates,
    export_mode_of,
    export_power_of,
    export_target_of,
    get_charge_rate_curve,
    get_discharge_rate_curve,
    compute_window_minutes,
)
from predbat_metrics import metrics
from inverter import Inverter, calibration_reported
import time
from control_monitor import GRACE_S, MODE_CHARGING, MODE_EXPORTING, MODE_FREEZE_CHARGING, MODE_FREEZE_EXPORTING, format_failure

"""
Execute Predbat plan
"""

# The precedence lists themselves live in const.py, as output.py's history reconstruction needs the
# same most-active-first ordering to collapse a slot that changed state part way through (#4843).
CHARGE_SIDE_STATES = set(CHARGE_STATE_PRECEDENCE)
EXPORT_SIDE_STATES = set(EXPORT_STATE_PRECEDENCE)


def hold_reserve_percent(inverter, target_percent, no_discharge=False):
    """Reserve percent that holds an inverter's battery at target_percent.

    Most inverters only stop discharging at the reserve, so one above the target keeps the SoC from
    drifting down. An inverter that charges from the grid to reach a reserve above its SoC (a Tesla
    Powerwall does, even with grid charging disallowed) would turn that into a grid import, and each
    cycle's rounded-up SoC would ratchet the reserve higher again, so it never gets a reserve above
    the SoC rounded down.

    A Powerwall also honours no reserve between 80 and 100 (inv_reserve_full_only_above_80, GH#6046), and
    its component holds a request up there near the requested level, letting the battery give up a few
    percent first. no_discharge is for a hold that must not discharge at all - the battery must not feed
    the car - and above 80% it asks for 100 on such an inverter, accepting a grid top-up to full instead.
    """
    if inverter.inv_reserve_above_soc_charges_from_grid:
        live_percent = int(inverter.soc_kw / inverter.soc_max * 100.0) if inverter.soc_max > 0 else 0
        percent = min(target_percent, live_percent, 100)
        if no_discharge and inverter.inv_reserve_full_only_above_80 and percent > 80:
            return 100
        return percent
    return min(target_percent + 1, 100)


def resolve_multi_inverter_status(status_per_inverter, current_status):
    """Resolve one headline status across a multi-inverter fleet.

    ``status_per_inverter`` holds each inverter's own final core charge/export state, keyed by
    inverter id, as recorded during execute_plan()'s per-inverter loop - a plain dict overwrite per
    inverter, so it correctly reflects each inverter's own last-set state even if that inverter's own
    processing passed through more than one core-state assignment.

    If inverters disagree across the charge/export divide (one genuinely charging while another
    discharges at the same time) that's real cross-charging, not noise - surfaced explicitly rather
    than silently showing whichever inverter happened to be processed last. If they only disagree on
    sub-state within the same side (e.g. one still actively Charging, another already Hold charging),
    the most active one is shown - it's the most informative and matches what the fleet is actually
    doing overall.

    Falls through to ``current_status`` unchanged when no inverter reached a core charge/export state
    at all (pure Demand, Read-Only, Calibration, or a Hold-for-car/iBoost annotation with nothing else
    going on) - those cases are already correct and untouched by this resolution. Calibration always
    wins outright even if ``status_per_inverter`` holds a stale core state from an inverter processed
    before the one that entered calibration mode, since calibration force-overrides every inverter's
    controls and that must not be hidden behind a leftover Charging/Exporting label.
    """
    if current_status == RUN_STATE_CALIBRATION:
        return current_status
    states_present = set(status_per_inverter.values())
    charge_states_present = states_present & CHARGE_SIDE_STATES
    export_states_present = states_present & EXPORT_SIDE_STATES
    if charge_states_present and export_states_present:
        return RUN_STATE_CROSS_CHARGING
    if charge_states_present:
        return next(candidate for candidate in CHARGE_STATE_PRECEDENCE if candidate in charge_states_present)
    if export_states_present:
        return next(candidate for candidate in EXPORT_STATE_PRECEDENCE if candidate in export_states_present)
    return current_status


def build_status_extra(status_extra_parts):
    """Assemble the per-inverter status detail text recorded during execute_plan().

    Each entry is ``(inverter_id, lead, label, detail)``: ``lead`` is the introductory word used by the
    first inverter ("target"/"current SoC"), ``label`` is that inverter's own core charge/export state
    and ``detail`` the SoC figures.

    The per-inverter ``label`` only carries information when the fleet's inverters actually disagree.
    #4466 added it so a mixed fleet could be read at all, but emitting it unconditionally repeated the
    headline status on every system whose inverters agree - a single-inverter install showed
    "Exporting target Exporting 19%-5%". Labels are therefore dropped when every segment carries the
    same one, restoring the pre-#4466 text for a single inverter and for any fleet acting in unison,
    and kept when they differ.
    """
    if not status_extra_parts:
        return ""
    show_labels = len({label for _, _, label, _ in status_extra_parts}) > 1
    status_extra = ""
    for inverter_id, lead, label, detail in status_extra_parts:
        # Only the first inverter introduces the text; the rest are appended after a separator.
        status_extra += " {}".format(lead) if inverter_id == 0 else " /"
        status_extra += " {} {}".format(label, detail) if show_labels else " {}".format(detail)
    return status_extra


def export_target_percent_or_zero(export_limit):
    """The SoC percentage an export instruction targets, or 0 where it carries no target.

    Only EXPORT_MODE_TARGET has a target; export_target_of returns None for the other two modes so a
    caller cannot use their sentinels as if they were one. Every value this feeds here - the
    discharge floor, the displayed target, the inverter target register - is a percentage, so the
    two modes resolve to the bottom of the range rather than to None.

    Spelled out rather than written `or 0` at each site: that reads as a guard against a falsy
    target, which is not what is being guarded. The distinction matters because the callers all sit
    inside a target-mode branch already, so the fallback is unreachable for them and a reader needs
    to see that it is a type normalisation and not a live default.
    """
    target = export_target_of(export_limit)
    return 0 if target is None else target


def split_change_by_rate(change_kwh, members):
    """Split a fleet-wide change in stored energy across the inverters by their rate share, within each one's room.

    Each inverter is given its share of the change in proportion to its rate (its charge rate when charging, its
    export or discharge rate when exporting), so that they all finish together. An inverter that would go past its own limit (its capacity when
    charging, its reserve when exporting) is held at that limit and the energy it could not take is shared out
    among the others in the same proportion, repeating until nothing is left or every inverter is at its limit.
    When no inverter reaches a limit this is exactly the plain rate split.

    This is deliberately not a split by capacity that tries to end the inverters level: an inverter that is
    ahead of the fleet's SoC % but still has room keeps its share, which is what stops the premature charge
    pause described in #1484 (fixed by #1492).

    Parameters:
    - change_kwh (float): the fleet change in stored energy, positive to charge and negative to export
    - members (list): one (soc_kw, soc_max, reserve, rate) tuple per inverter, where rate is the rate that
      inverter delivers at: its charge rate when charging, its export or discharge rate when exporting

    Returns:
    - list: the target kWh for each inverter, in the same order. If the change is more than the inverters
      have room for, each is taken to its limit.
    """
    direction = 1 if change_kwh >= 0 else -1
    room = [max(soc_max - soc_kw, 0.0) if direction > 0 else max(soc_kw - reserve, 0.0) for soc_kw, soc_max, reserve, _rate in members]
    moved = [0.0] * len(members)
    open_members = list(range(len(members)))
    remaining = abs(change_kwh)
    while open_members and remaining > 1e-9:
        total_rate = sum(members[index][3] for index in open_members)
        if total_rate <= 0:
            break
        shares = {index: remaining * members[index][3] / total_rate for index in open_members}
        full = [index for index in open_members if shares[index] > room[index]]
        if not full:
            # Nothing else reaches a limit, so every inverter still open takes its share and that is the end of it
            for index in open_members:
                moved[index] = shares[index]
            break
        # Inverters that cannot take their share are filled to their limit and the rest is shared among the others
        for index in full:
            remaining -= room[index]
            moved[index] = room[index]
            open_members.remove(index)
    return [member[0] + direction * amount for member, amount in zip(members, moved)]


# Columns of the balance sensor's hourly counts, and how many recent events it shows
BALANCE_COUNT_INDEX = {"hold": 0, "release": 1, "cross_charge": 2, "ceiling": 3}
BALANCE_EVENTS_KEPT = 10


class Execute:
    """Execution mixin for applying optimised plans to physical inverters.

    Translates the best charge/discharge plan into concrete inverter
    control actions including window programming, rate setting, reserve
    adjustment, and multi-inverter balancing.
    """

    def clear_control_ledger(self, reason):
        """Drop every control ownership record, if the ledger is configured.

        Called wherever PredBat stops controlling the inverter - read-only mode and calibration.

        Deliberately global, and both callers are genuinely fleet-wide even though they read as
        though they were per-inverter. set_read_only is one config flag for the whole install. And
        the calibration branch, on finding ANY inverter in calibration, writes charge rate,
        discharge rate, battery target and reserve to EVERY inverter through the ordinary helpers
        before breaking out - so every inverter's ownership is conferred there and every
        inverter's has to go. Scoping this to the inverter that happened to trigger it would leave
        the others owning values calibration itself had just written.

        Logged because a user whose detection reports nothing needs to be able to find out why.
        """
        if self.control_ledger is None:
            return
        if self.control_ledger.records:
            self.log("Control ledger: dropping ownership of {} control(s) - {}".format(len(self.control_ledger.records), reason))
        self.control_ledger.clear()

    def build_inverter_snapshot(self):
        """
        Build the plain per-inverter readings that balance_inverters() consumes.

        Keeping the readings as plain scalars is what lets the balancing algorithm live in utils as
        a pure function, testable without a PredBat instance or a mock Home Assistant.

        Each inverter's rate ceilings are first capped at what learn_rate_ceilings() has seen it really
        deliver, so a derated peer is not counted on for its configured rate. The learned ceilings are
        stored back on the inverters for the next pass - the one piece of balancing state that has to
        outlive a pass, because the evidence for it (the grid short while a hold was in place) is gone
        once the hold is released.

        Returns:
        - list: one dict per inverter, indexed by inverter id
        """
        snapshot = []
        for inverter in self.inverters:
            snapshot.append(
                {
                    "soc_percent": inverter.soc_percent,
                    "reserve_percent": inverter.reserve_percent_current,
                    "battery_power": inverter.battery_power,
                    "pv_power": inverter.pv_power,
                    "grid_power": inverter.grid_power,
                    # Nonzero rates retain their existing scaling; an actual zero must survive the
                    # prediction rate floor, or a hold reads back as a release.
                    "charge_rate_now": 0 if inverter.charge_rate_is_zero else inverter.charge_rate_now * MINUTE_WATT,
                    "discharge_rate_now": 0 if inverter.discharge_rate_is_zero else inverter.discharge_rate_now * MINUTE_WATT,
                    "battery_rate_max_charge": inverter.battery_rate_max_charge * MINUTE_WATT,
                    "battery_rate_max_discharge": inverter.battery_rate_max_discharge * MINUTE_WATT,
                    "in_calibration": inverter.in_calibration,
                    "learned_charge_ceiling": inverter.balance_ceiling_charge,
                    "learned_discharge_ceiling": inverter.balance_ceiling_discharge,
                }
            )
        learn_rate_ceilings(snapshot, self.now_utc.timestamp())
        for inverter, entry in zip(self.inverters, snapshot):
            inverter.balance_ceiling_charge = entry["learned_charge_ceiling"]
            inverter.balance_ceiling_discharge = entry["learned_discharge_ceiling"]
        return snapshot

    def balance_inverter_rates(self, intent):
        """
        Apply fleet balancing to the executor's rate intent, if it is enabled.

        Args:
            intent (dict): inverter id -> rate intent, mutated in place
        """
        if len(self.inverters) < 2:
            return
        if not self.balance_inverters_enable or self.set_read_only:
            # Nothing is held by balancing now; a later enable must not report releases for holds made before
            self.balance_held_previous = {}
            self.publish_balance_inverters("read_only" if self.set_read_only else "off")
            return
        snapshot = self.build_inverter_snapshot()
        decisions = balance_inverters(
            intent,
            snapshot,
            self.balance_inverters_charge,
            self.balance_inverters_discharge,
            self.balance_inverters_crosscharge,
            self.balance_inverters_threshold_charge,
            self.balance_inverters_threshold_discharge,
            log_to=self.log,
        )
        self.record_balance_decisions(snapshot, decisions)

    def record_balance_decisions(self, snapshot, decisions):
        """
        Turn one balancing pass into hold, release and ceiling events, and publish the balance sensor.

        A hold is an inverter/direction balancing holds this pass that it did not hold the pass before, and a
        release the other way round - so the 60s re-application of a hold that is still wanted is not counted
        again. A ceiling event is a learned rate ceiling present now that was not the pass before, so a ceiling
        relearned after it expired counts again. Each event is counted into its hour's bucket of
        balance_counts, which give the 24-hour totals, and the ten most recent are kept to show.

        Args:
            snapshot (list): the readings balancing was given, after learn_rate_ceilings()
            decisions (dict): what balance_inverters() returned
        """
        now = self.now_utc.timestamp()
        stamp = self.now_utc.isoformat()
        new_events = []
        held_now = {id: {direction: reason for direction, reason in holds.items() if reason} for id, holds in decisions["holds"].items()}
        held_now = {id: holds for id, holds in held_now.items() if holds}
        previous = self.balance_held_previous
        for id, holds in held_now.items():
            for direction, reason in holds.items():
                if direction not in previous.get(id, {}):
                    new_events.append([now, stamp, "hold", id, direction, reason])
        for id, holds in previous.items():
            for direction, reason in holds.items():
                if direction not in held_now.get(id, {}):
                    new_events.append([now, stamp, "release", id, direction, reason])
        ceilings_now = []
        for id, entry in enumerate(snapshot):
            for direction in ("charge", "discharge"):
                learned = entry.get("learned_" + direction + "_ceiling")
                if learned is None:
                    continue
                key = "{}:{}".format(id, direction)
                ceilings_now.append(key)
                if key not in self.balance_ceilings_previous:
                    new_events.append([now, stamp, "ceiling", id, direction, int(round(learned[0]))])
        self.balance_ceilings_previous = ceilings_now
        self.balance_held_previous = held_now
        self.balance_last_decisions = decisions
        hour = int(now // 3600 * 3600)
        bucket = self.balance_counts.setdefault(hour, [0, 0, 0, 0])
        for event in new_events:
            action, reason = event[2], event[5]
            bucket[BALANCE_COUNT_INDEX[action]] += 1
            if action == "hold" and reason == "cross_charge":
                bucket[BALANCE_COUNT_INDEX["cross_charge"]] += 1
        self.balance_events = (self.balance_events + new_events)[-BALANCE_EVENTS_KEPT:]
        self.publish_balance_inverters()

    def restore_balance_history(self, entity):
        """
        Read the balance sensor's own history back after a restart, once, before it is first published again.

        The sensor is the durable store, as for the control-failure sensors: its "history" attribute holds the
        hourly counts behind the 24-hour totals and "events" the most recent events. load_previous_value_from_ha()
        reads the current state, or the last recorded one when Home Assistant itself has restarted. What is read
        back is added to anything counted since the start - this process only counts events after it - and
        anything unreadable is ignored, so the totals restart from what was counted since.

        Args:
            entity (str): the balance sensor's entity id
        """
        self.balance_restored = True
        history = self.load_previous_value_from_ha(entity, attribute="history")
        if isinstance(history, dict):
            for hour_text, counts in history.items():
                try:
                    hour = int(float(hour_text))
                    counts = [int(value) for value in counts]
                except (TypeError, ValueError):
                    continue
                if len(counts) != len(BALANCE_COUNT_INDEX):
                    continue
                bucket = self.balance_counts.setdefault(hour, [0] * len(BALANCE_COUNT_INDEX))
                for index, value in enumerate(counts):
                    bucket[index] += value
        events = self.load_previous_value_from_ha(entity, attribute="events")
        if isinstance(events, list):
            restored = []
            for event in events:
                try:
                    epoch = datetime.fromisoformat(event["time"]).timestamp()
                    restored.append([epoch, event["time"], event["action"], event["inverter"], event["direction"], event["detail"]])
                except (TypeError, ValueError, KeyError, AttributeError):
                    continue
            self.balance_events = (restored + self.balance_events)[-BALANCE_EVENTS_KEPT:]

    def publish_balance_inverters(self, status=None):
        """
        Publish sensor.<prefix>_balance_inverters: how many inverters balancing is holding now, why, and what it has done.

        The state is the number of inverters with a balancing hold in either direction. Attributes give the
        status ("off", "read_only", "calibrating", "balanced" or "holding"), the fleet direction, SoC spread and
        spare PV the last pass judged on, each inverter's holds with their reasons and any learned rate ceiling with
        its age, counts of holds, releases, cross-chargers caught and ceilings learned over the last 24 hours (since
        Predbat started, if that is sooner), and the most recent events. Not published for a single inverter.

        Args:
            status (str): "off" or "read_only" when balancing did not run this pass; otherwise worked out from the
                last decisions
        """
        if not self.inverters or len(self.inverters) < 2:
            return
        entity = "sensor." + self.prefix + "_balance_inverters"
        if not self.balance_restored:
            self.restore_balance_history(entity)
        now = self.now_utc.timestamp()
        # An hour's bucket counts towards the 24-hour totals while any of it is within the last 24 hours
        self.balance_counts = {hour: counts for hour, counts in self.balance_counts.items() if hour + 3600 > now - 24 * 60 * 60}
        decisions = self.balance_last_decisions if status is None else None
        held = self.balance_held_previous if status is None else {}
        inverters = []
        for inverter in self.inverters:
            holds = held.get(inverter.id, {})
            entry = {"id": inverter.id, "soc_percent": inverter.soc_percent, "charge_hold": holds.get("charge"), "discharge_hold": holds.get("discharge")}
            for direction, learned in (("charge", inverter.balance_ceiling_charge), ("discharge", inverter.balance_ceiling_discharge)):
                entry[direction + "_ceiling_w"] = int(round(learned[0])) if learned else None
                entry[direction + "_ceiling_age_minutes"] = int((now - learned[1]) // 60) if learned else None
            inverters.append(entry)
        count = sum(1 for entry in inverters if entry["charge_hold"] or entry["discharge_hold"])
        if status is None:
            status = "calibrating" if decisions and decisions["status"] == "calibrating" else ("holding" if count else "balanced")
        totals = [sum(counts[index] for counts in self.balance_counts.values()) for index in range(len(BALANCE_COUNT_INDEX))]
        holds_24h = totals[BALANCE_COUNT_INDEX["hold"]]
        releases_24h = totals[BALANCE_COUNT_INDEX["release"]]
        cross_24h = totals[BALANCE_COUNT_INDEX["cross_charge"]]
        ceilings_24h = totals[BALANCE_COUNT_INDEX["ceiling"]]
        self.dashboard_item(
            entity,
            state=count,
            attributes={
                "friendly_name": "Balance inverters - inverters held",
                "icon": "mdi:scale-balance",
                "state_class": "measurement",
                "unit_of_measurement": "inverters",
                "status": status,
                "fleet_direction": decisions["direction"] if decisions else None,
                "spread_percent": dp2(decisions["spread_percent"]) if decisions and decisions["spread_percent"] is not None else None,
                "spare_pv_w": dp0(decisions["spare_pv_w"]) if decisions and decisions["spare_pv_w"] is not None else None,
                "inverters": inverters,
                "holds_24h": holds_24h,
                "releases_24h": releases_24h,
                "cross_charges_caught_24h": cross_24h,
                "ceilings_learned_24h": ceilings_24h,
                "events": [{"time": event[1], "action": event[2], "inverter": event[3], "direction": event[4], "detail": event[5]} for event in self.balance_events],
                # The hourly counts behind the totals, [holds, releases, cross-chargers caught, ceilings learned] by
                # hour start - read back after a restart, and small enough for the recorder however busy balancing is
                "history": {str(hour): counts for hour, counts in sorted(self.balance_counts.items())},
            },
        )
        m = metrics()
        m.balance_held.set(count)
        m.balance_holds_24h.set(holds_24h)
        m.balance_cross_charges_24h.set(cross_24h)
        m.balance_ceilings_learned_24h.set(ceilings_24h)

    def allocate_fleet_export_rates(self):
        """
        Split the planned fleet export power across the inverters, by how much each has to shed.

        A fleet-level pre-pass because it needs every inverter's target, which is why it cannot
        live inside execute_plan's per-inverter loop. adjust_battery_target_multi(check=True) is
        the existing non-writing probe, so nothing is written here.

        Outside low power mode the planned power equals the sum of the ceilings, so every inverter
        clamps at its own maximum and this reproduces today's uniform scaling exactly.

        Returns:
        - dict: inverter id -> export rate in W, empty when no export is planned
        """
        if not self.export_limits_best or not self.set_export_window:
            return {}
        if export_mode_of(self.export_limits_best[0]) != EXPORT_MODE_TARGET:
            return {}

        export_rate_adjust = export_power_of(self.export_limits_best[0]) if self.set_export_low_power else 1.0
        export_target_percent = self.export_target_soc_percent()

        needs = []
        max_rates = []
        for inverter in self.inverters:
            inv_target_percent = self.adjust_battery_target_multi(inverter, export_target_percent, False, True, check=True)
            target_kwh = inv_target_percent * inverter.soc_max / 100.0
            needs.append(max(0.0, inverter.soc_kw - target_kwh))
            max_rates.append(inverter.battery_rate_max_export * MINUTE_WATT)

        allocation = allocate_export_rates(needs, max_rates, sum(max_rates) * export_rate_adjust)
        result = {}
        for index, inverter in enumerate(self.inverters):
            result[inverter.id] = allocation[index]
        self.log("Export allocation: needs {}kWh ceilings {}W adjust {} -> {}W".format([dp2(need) for need in needs], [dp0(rate) for rate in max_rates], export_rate_adjust, [dp0(rate) for rate in allocation]))
        return result

    def export_reserve_rate(self, inverter, fleet_target_kwh):
        """Return the watts this battery can spend on forced export until the next plan."""
        target_kwh = fleet_target_kwh
        if len(self.inverters) > 1:
            fleet_target_percent = fleet_target_kwh * 100 / self.soc_max
            target_percent = self.adjust_battery_target_multi(inverter, fleet_target_percent, False, True, check=True)
            target_kwh = target_percent * inverter.soc_max / 100
        # Allow one SoC reporting step and an extra minute for telemetry and control lag.
        # Local inverter cut-offs are still needed if telemetry or the plan stops running.
        headroom = inverter.soc_kw - max(target_kwh, inverter.reserve) - inverter.soc_max / 100
        horizon = RUN_EVERY + INVERTER_QUICK_UPDATE_SECONDS / 60
        return int(max(0, headroom) * self.battery_loss_discharge * MINUTE_WATT / horizon)

    def apply_rate_intent(self, intent):
        """
        Apply a balanced intent across the fleet, keeping balancing's own changes silent.

        A rate balancing overrides is written without notifying, and so is the write that takes it
        back off again - the release edge matters as much as the hold, or a fleet drifting in and
        out of balance notifies on every transition. Which rates were overridden last pass is
        remembered for exactly that reason.

        Args:
            intent (dict): inverter id -> rate intent, already balanced
        """
        baseline = self.inverter_rate_intent
        overridden_now = {}
        for inverter in self.inverters:
            if inverter.id not in intent:
                continue
            entry = intent[inverter.id]
            base = baseline.get(inverter.id, {})
            previously = self.inverter_balance_overridden.get(inverter.id, ())
            charge_overridden = entry.get("charge_rate", None) != base.get("charge_rate", None)
            discharge_overridden = entry.get("discharge_rate", None) != base.get("discharge_rate", None)
            overridden_now[inverter.id] = {direction for direction, flag in (("charge", charge_overridden), ("discharge", discharge_overridden)) if flag}
            self.apply_inverter_rates(
                inverter,
                entry,
                notify_charge=not (charge_overridden or "charge" in previously),
                notify_discharge=not (discharge_overridden or "discharge" in previously),
            )
        self.inverter_balance_overridden = overridden_now

    def apply_inverter_rates(self, inverter, intent, notify_charge=True, notify_discharge=True):
        """
        Write one inverter's charge and discharge rates from its intent.

        The single point at which a rate reaches the hardware. A rate of None means no branch of
        execute_plan claimed it, so the inverter returns to its own maximum - which is what the
        resetCharge / resetDischarge flags used to express at the end of the per-inverter loop.

        Because "max" is resolved here rather than produced by the balancer, a deliberate hold of
        rate 0 can no longer be overwritten by a second writer (F5 / #829).

        Args:
            inverter: the Inverter to write to
            intent (dict): keys charge_rate and discharge_rate (W, or None for max)
            notify_charge (bool): whether a charge rate change should notify the user
            notify_discharge (bool): likewise for discharge. apply_rate_intent() decides both;
                balancing's own changes are silent on BOTH edges, as the old timer-based balancer
                was, since it runs on a minute cadence.
        """
        charge_rate = intent.get("charge_rate", None)
        discharge_rate = intent.get("discharge_rate", None)
        export_cap = intent.get("export_cap")
        if export_cap is not None:
            discharge_rate = min(discharge_rate, export_cap)

        # A rate nobody claimed is only reset to maximum where the executor is actually driving
        # the windows. With both off - Monitor, Control SoC only - an unclaimed rate is left
        # exactly as it is. A rate something DID claim, executor or balancer, is always written.
        reset_rates = intent.get("reset_rates", True)

        # Rates are truncated with int() here (a calculated 1819.9999999999998 W is written as 1819 W). Inverter.adjust_*_rate() rounds,
        # but is handed a whole number, so the truncation is what takes effect
        if charge_rate is None:
            if reset_rates:
                inverter.adjust_charge_rate(int(inverter.battery_rate_max_charge * MINUTE_WATT), notify=notify_charge)
        else:
            inverter.adjust_charge_rate(int(charge_rate), notify=notify_charge)
        if discharge_rate is None:
            if reset_rates:
                inverter.adjust_discharge_rate(int(inverter.battery_rate_max_discharge * MINUTE_WATT), notify=notify_discharge)
        elif export_cap is not None:
            if not inverter.adjust_discharge_rate(int(discharge_rate), notify=notify_discharge, strict_limit=True):
                self.log("Inverter {} export stopped because the discharge cap could not be confirmed".format(inverter.id))
                inverter.adjust_force_export(False)
                inverter.adjust_export_immediate(int(EXPORT_LIMIT_IDLE))
                discharge_rate = 0
        else:
            inverter.adjust_discharge_rate(int(discharge_rate), notify=notify_discharge)

        # After the rates, and before a hold's charge window is opened. Balancing stops a charge with a rate of 0, which an
        # inverter told its mode does not act on by itself: in Demand that is a freeze export, and in a charge a hold
        mode = intent.get("inverter_mode")
        if mode is not None:
            if charge_rate == 0:
                mode = {INVERTER_MODE_DEMAND: INVERTER_MODE_FREEZE_EXPORT, INVERTER_MODE_CHARGING: INVERTER_MODE_HOLD}.get(mode, mode)
            inverter.set_explicit_mode(mode)

        # The rate this inverter was actually asked for, after balancing - what the control-failure
        # monitor judges measured power against. None when nothing was written (Monitor mode).
        if charge_rate is not None:
            inverter.requested_charge_w = int(charge_rate)
        else:
            inverter.requested_charge_w = int(inverter.battery_rate_max_charge * MINUTE_WATT) if reset_rates else None
        if discharge_rate is not None:
            inverter.requested_discharge_w = int(discharge_rate)
        else:
            inverter.requested_discharge_w = int(inverter.battery_rate_max_discharge * MINUTE_WATT) if reset_rates else None

    def record_control_expectations(self, status_per_inverter, monitor_slots, now=None):
        """
        Tell the control-failure monitor what each inverter should now be doing.

        Called at the end of execute_plan() once every inverter's status is final. An inverter is
        judged only while its final status is the mode its slot was recorded for; in read-only mode
        or while any inverter is calibrating nothing is judged at all.

        Args:
            status_per_inverter (dict): inverter id -> final core status from execute_plan()
            monitor_slots (dict): inverter id -> (mode, slot start minutes, slot end minutes, target percent)
            now (float): epoch seconds, defaults to time.time()
        """
        # getattr: partial Execute stubs in the tests never create a monitor
        monitor = getattr(self, "control_monitor", None)
        if monitor is None:
            return
        if now is None:
            now = time.time()
        if self.set_read_only or any(inverter.in_calibration for inverter in self.inverters):
            monitor.clear_expectation()
            return
        for inverter in self.inverters:
            slot = monitor_slots.get(inverter.id)
            if slot is None or slot[0] != status_per_inverter.get(inverter.id):
                monitor.clear_expectation(inverter.id)
                continue
            mode, start_minutes, end_minutes, target_percent = slot
            slot_start = (self.midnight_utc + timedelta(minutes=start_minutes)).timestamp()
            slot_end = (self.midnight_utc + timedelta(minutes=end_minutes)).timestamp()
            # An inverter read less often than every GRACE_S (GE Cloud above its 5-minute default, #6471) is given until a
            # reading taken after the command; at 5 minutes or less the usual grace already covers one poll
            grace_s = inverter.inv_reading_interval_s + 60 if inverter.inv_reading_interval_s and inverter.inv_reading_interval_s > GRACE_S else GRACE_S
            monitor.set_expectation(inverter.id, mode, slot_start, slot_end, target_percent, now, grace_s=grace_s)

    def expected_battery_rates(self, inverter):
        """
        The charge and discharge power, in W, this inverter's battery can be expected to deliver now.

        The control-failure monitor judges measured power against these rather than the raw rates
        written, which stay at maximum outside low-power mode: the battery's charge and discharge
        curves taper near full and empty, a cold battery is temperature-capped, and while exporting
        strong solar leaves the battery only the AC headroom (hybrid inverters) and export headroom
        that the PV is not already using. None of those are a failure to follow the command.

        Args:
            inverter: the Inverter, with requested_charge_w / requested_discharge_w as last written

        Returns:
            (charge_w, discharge_w): each the written rate capped as above, or None where no rate was written
        """
        charge_w = getattr(inverter, "requested_charge_w", None)
        discharge_w = getattr(inverter, "requested_discharge_w", None)
        if charge_w is not None:
            charge_curve = rate_grid_curve(self.rate_grids()[0], inverter.battery_temperature, rated=inverter.battery_rate_max_charge)
            curve_w = MINUTE_WATT * get_charge_rate_curve(inverter.soc_kw, charge_w / MINUTE_WATT, inverter.soc_max, inverter.battery_rate_max_charge, charge_curve, 0)
            charge_w = int(round(min(charge_w, curve_w)))
        if discharge_w is not None:
            discharge_curve = rate_grid_curve(self.rate_grids()[1], inverter.battery_temperature, rated=inverter.battery_rate_max_discharge)
            curve_w = MINUTE_WATT * get_discharge_rate_curve(inverter.soc_kw, discharge_w / MINUTE_WATT, inverter.soc_max, inverter.battery_rate_max_discharge, discharge_curve, 0)
            limit_w = min(discharge_w, curve_w)
            # inverter_limit / export_limit are kW-per-minute like the rates. An inverter_limit of 0 means not set. The
            # export_limit always applies: 0 means no export, as the plan reads it, and an unset one is
            # EXPORT_LIMIT_DEFAULT_W, too large to cap anything
            if self.inverter_hybrid and inverter.inverter_limit:
                limit_w = min(limit_w, max(0, inverter.inverter_limit * MINUTE_WATT - inverter.pv_power))
            limit_w = min(limit_w, max(0, inverter.export_limit * MINUTE_WATT + inverter.load_power - inverter.pv_power))
            discharge_w = int(round(limit_w))
        return charge_w, discharge_w

    def charge_taper_fraction(self, inverter):
        """
        How far the charge curve's fall-off with SoC has cut this inverter's battery's charge rate: the curve's ceiling at
        this SoC as a fraction of its ceiling at the curve's peak, both for the battery's temperature.

        Both ceilings are taken at the battery's rated rate, not the rate written, so the fraction depends on the curve
        alone: a site writing less than the curve's peak (an inverter or fuse limit, a multi-inverter balance, low-power
        charging) gets the same fraction as one writing the full rate. A cold battery capped at every SoC has the same
        ceiling at this SoC as at the peak, so its fraction stays 1. The control-failure monitor uses it to tell a charge
        deep in the SoC taper, where the curve is only an estimate, from one the curve does not cut (#6817).

        Args:
            inverter: the Inverter, with requested_charge_w as last written

        Returns:
            The fraction (0 to 1), or None where no charge rate was written or the curve allows nothing at its peak
        """
        if inverter.requested_charge_w is None:
            return None
        rated = inverter.battery_rate_max_charge
        charge_curve = rate_grid_curve(self.rate_grids()[0], inverter.battery_temperature, rated=rated)
        # Every SoC at the curve's peak; the rated rate and absolute temperature cap that follow are kept as they are
        peak_curve = (max(charge_curve[:COLUMNS]),) * COLUMNS + tuple(charge_curve[COLUMNS:])
        at_soc = get_charge_rate_curve(inverter.soc_kw, rated, inverter.soc_max, rated, charge_curve, 0)
        at_peak = get_charge_rate_curve(inverter.soc_kw, rated, inverter.soc_max, rated, peak_curve, 0)
        if at_peak <= 0:
            return None
        return at_soc / at_peak

    def observe_control_failures(self, now=None):
        """
        Judge each inverter's fresh reading against what it was last told to do.

        Called at the end of fetch_inverter_data(), quick or full. Read-only mode or calibration that
        started since the last plan run clears every expectation here, so nothing is counted in the
        minutes before execute_plan() next runs. Calibration is read live from the sensor: the quick
        poll skips refresh_config(), so the cached in_calibration can lag a cycle that just began. A reading whose battery_power could not be read is
        skipped - judging its stand-in 0W would report an idle battery that may not be idle.

        Args:
            now (float): epoch seconds, defaults to time.time()
        """
        monitor = getattr(self, "control_monitor", None)
        if monitor is None or not monitor.tracking or not self.inverters:
            return
        if now is None:
            now = time.time()
        if self.set_read_only or any(inverter.in_calibration or calibration_reported(self.get_arg("battery_calibration", default=None, index=inverter.id)) for inverter in self.inverters):
            monitor.clear_expectation()
            return
        for inverter in self.inverters:
            # Untracked inverters have nothing to judge. getattr: the test doubles predate
            # battery_power_valid; a real Inverter always has it
            if inverter.id not in monitor.tracking or not getattr(inverter, "battery_power_valid", True):
                continue
            charge_w, discharge_w = self.expected_battery_rates(inverter)
            # How far the curve has cut the charge rate at this SoC, so a charge deep in the battery's SoC taper is judged on whether it charges at all (#6817)
            event = monitor.observe(inverter.id, inverter.battery_power, inverter.soc_percent, charge_w, discharge_w, now, charge_taper_fraction=self.charge_taper_fraction(inverter))
            if event is not None:
                self.log(format_failure(event, self.local_tz))

    def queue_immediate(self, immediate_calls, call):
        """
        Make an immediate charge/export call now, or add it to immediate_calls to make after the rates are set.

        immediate_calls is None unless a start or freeze service sends {power} (services_send_power()).
        Those are sent the stored rate, and execute_plan() only writes this cycle's rates after its
        per-inverter loop, so a call made in the loop sent the previous cycle's rate (#5252). Otherwise
        there is no {power} to get wrong, so the call is made where it is, in the same order as the
        inverter's other writes as before.
        """
        if immediate_calls is None:
            call()
        else:
            immediate_calls.append(call)

    def start_capped_export(self, inverter, start, end, target):
        """Start forced export only after the rate pass has applied a positive, capped rate."""
        rate = inverter.requested_discharge_w
        if rate and inverter.adjust_force_export(True, start, end, discharge_rate_limit=rate) is not False:
            if target is not None:
                inverter.adjust_export_immediate(target)
        else:
            inverter.adjust_force_export(False)
            inverter.adjust_export_immediate(int(EXPORT_LIMIT_IDLE))

    def execute_plan(self):
        # Per-inverter detail segments, assembled into the status text after the headline status is
        # resolved - see build_status_extra() for why they can't be concatenated inline.
        status_extra_parts = []
        status_hold_car = ""  # car hold status text
        status_hold_iboost = ""  # iBoost hold status text
        status_freeze_export = ""  # freeze export during demand status text
        # Each inverter's own final core charge/export state, keyed by inverter id - used after the
        # loop to detect genuine cross-charging (one inverter charging while another discharges at
        # the same time) rather than silently showing whichever inverter's status happened to be
        # set last, which hides that the fleet is fighting itself.
        status_per_inverter = {}

        in_alert = self.alert_active_keep.get(self.minutes_now, 0) > 0
        in_manual_soc = self.manual_soc_keep.get(self.minutes_now, 0) > 0
        in_manual_soc_max = self.manual_soc_max_keep.get(self.minutes_now, 0) > 0

        # Safeguard for set_charge_freeze_only: the planner never selects a charge target above the
        # reserve while the switch is on, but a plan computed before it was turned on can still be
        # in play (plans are only recomputed every few minutes, and are held across cycles by
        # metric_min_improvement_plan), and with calculate_best_charge off the limits come from the
        # inverter's own settings rather than the planner at all. Clamp here so the battery can
        # never be charged from the grid, whatever the plan says.
        if self.set_charge_freeze_only:
            for window_n in range(len(self.charge_limit_best)):
                if self.charge_limit_best[window_n] > self.reserve and not self.is_freeze_charge(self.charge_limit_best[window_n]):
                    self.log("Warn: Charge limit {}kWh for window {} clamped to freeze charge as set_charge_freeze_only is enabled".format(self.charge_limit_best[window_n], window_n))
                    self.charge_limit_best[window_n] = self.reserve

        if self.holiday_days_left > 0:
            status = RUN_STATE_DEMAND + " (Holiday)"
        else:
            status = RUN_STATE_DEMAND

        # A 0 A current hold stays in force through the cycle but must be renewed by this cycle's mimic_target_soc,
        # or end_current_hold_cycle() below releases it and restores the current (#5972)
        for inverter in self.inverters:
            inverter.start_current_hold_cycle()

        if self.inverter_needs_reset:
            self.reset_inverter()

        # Belt and braces: the read-only branch below runs before anything that could confer
        # ownership - but ownership from BEFORE read-only was enabled would survive, and
        # PredBat is no longer controlling anything, so it is not ours to claim. set_read_only
        # is a global flag, so this is decided once rather than re-decided per inverter.
        if self.set_read_only:
            self.clear_control_ledger("read-only mode is enabled, so Predbat is not setting anything")
            solis = self.solis_read_only_component()
            if solis and solis.read_only_reset_error:
                # Publish Idle as a clean Demo cycle does at the end of this function, so only the warning differs
                self.set_charge_export_status(False, False, True)
                self.isCharging = False
                self.isExporting = False
                return "Warn: Solis handover unconfirmed", solis.read_only_reset_error

        isCharging = False
        isExporting = False
        # Control SOC only: a charge the inverter is running in its own window, which Predbat does not command
        soc_only_charging = False
        # Which kind of export is running, tracked separately from isExporting so the UI can tell
        # active export (stored capacity going to the grid) from freeze export (PV surplus only) (#5125)
        exporting_to_target = False
        exporting_freeze = False
        intent = {}
        # Where a service sends {power}, the immediate calls (adjust_charge_immediate /
        # adjust_export_immediate) are queued here and made after apply_rate_intent(), so the {power}
        # they send is the rate actually set this cycle - balanced - rather than the previous cycle's
        # (#5252). See queue_immediate().
        immediate_calls = [] if services_send_power(self.args) else None
        capped_export_calls = []
        # For an inverter that holds in a live charge window (hold_in_charge_window): the window the charge plan wants, kept
        # until the cycle's holds are known, and the calls that open a hold's window, made after the rates are set
        charge_window_requests = {}
        charge_window_hold_calls = []
        export_rate_alloc = self.allocate_fleet_export_rates()
        # Inverter id -> (mode, slot start minutes, slot end minutes, target percent), for the
        # control-failure monitor. Only the four judged modes are recorded.
        monitor_slots = {}

        # Inverters in calibration mode are driven by their own firmware, so while any is calibrating
        # the plan is not executed on any inverter this cycle (read-only mode, below, still wins).
        # Deciding this before the loop keeps the inverters ahead of a calibrating one from being given
        # this cycle's charge or export only to have it taken away again.
        for inverter in self.inverters:
            self.count_inverter_writes.setdefault(inverter.id, 0)
        calibrating = [] if self.set_read_only else [inverter for inverter in self.inverters if inverter.in_calibration]
        if calibrating:
            status = RUN_STATE_CALIBRATION
            calibrating_ids = ", ".join(str(inverter.id) for inverter in calibrating)
            self.log("Inverter(s) {} in calibration mode, not executing plan and enabling charge/discharge at full rate.".format(calibrating_ids))
            for inverter in self.inverters:
                # Calibration runs at full rate, so a 0 A current hold must not survive into the writes below (#5972)
                inverter.release_current_holds()
                inverter.charge_window_hold_active = False
                inverter.adjust_charge_rate(inverter.battery_rate_max_charge * MINUTE_WATT)
                inverter.adjust_discharge_rate(inverter.battery_rate_max_discharge * MINUTE_WATT)
                inverter.adjust_battery_target(100.0, False)
                inverter.adjust_reserve(0)
                inverter.set_explicit_mode(INVERTER_MODE_DEMAND)
                # Cancel a charge or export the other inverters were left with by the last cycle, as
                # reset_inverter() does, or they go on grid charging or force exporting at the full rates
                # above for as long as calibration lasts. A calibrating inverter's own charge and export
                # modes are its firmware's, so only the rates, target and reserve above are written to it.
                if not inverter.in_calibration:
                    if self.set_charge_window:
                        inverter.disable_charge_window()
                        inverter.adjust_charge_immediate(0)
                        inverter.adjust_pause_mode()
                    if self.set_export_window:
                        inverter.adjust_force_export(False)
                        inverter.adjust_export_immediate(int(EXPORT_LIMIT_IDLE))
            # Those writes go through the ordinary helpers, so they CONFER ownership - in
            # exactly the mode where the inverter's own firmware is driving its settings.
            # A value found moved next cycle is the inverter calibrating, not a third
            # party, so ownership is dropped after the writes rather than before them.
            self.clear_control_ledger("inverter(s) {} calibrating, so the firmware is driving the settings".format(calibrating_ids))

        # Skipped entirely while an inverter calibrates
        for inverter in [] if calibrating else self.inverters:
            # Read-only mode
            if self.set_read_only:
                if self.set_read_only_axle:
                    status = RUN_STATE_READ_ONLY + " (Axle)"
                else:
                    status = RUN_STATE_READ_ONLY
                inverter.charge_window_hold_active = False
                continue

            charge_rate = None
            discharge_rate = None
            rate_owner = "demand"
            export_cap = None
            # Whether an unclaimed rate should be reset to maximum at all. This is what the
            # resetCharge / resetDischarge flags carried: in Monitor and Control-SoC-only modes
            # both windows are off and they started FALSE, so no rate was written. Predbat is
            # watching in those modes, not controlling.
            reset_rates = self.set_charge_window or self.set_export_window
            pause_charge_requested = False
            pause_discharge_requested = False
            resetPause = self.set_charge_window or self.set_export_window
            resetReserve = self.set_charge_window or self.set_export_window
            hold_reserve = None
            # The SoC to hold at in a live charge window, for an inverter that holds that way, or None when nothing holds it.
            # window_hold_dip keeps such a hold through a small dip below the target, rather than charging the dip back
            window_hold_percent = None
            window_hold_dip = CHARGE_WINDOW_HOLD_HYSTERESIS_PERCENT if inverter.inv_hold_in_charge_window and inverter.charge_window_hold_active else 0
            running_charge_window = (inverter.charge_start_time_minutes, inverter.charge_end_time_minutes)
            disabled_charge_window = False
            discharging_to_target = False
            disabled_export = False
            # Whether this inverter is freeze exporting, planned or in Demand (set_freeze_export_during_demand)
            freeze_exporting = False

            if self.set_charge_window or self.set_export_window:
                inverter.ems_discharge_slot_reset()

            # Re-programme charge window based on low rates?
            if self.set_charge_window and self.charge_window_best:
                # Find the next best window and save it
                window = self.charge_window_best[0]
                minutes_start = window["start"]
                minutes_end = window["end"]

                # Combine contiguous windows
                for windows in self.charge_window_best:
                    if minutes_end == windows["start"]:
                        minutes_end = windows["end"]
                        if self.debug_enable:
                            self.log("Combine window with next window {}-{}".format(self.time_abs_str(windows["start"]), self.time_abs_str(windows["end"])))

                # The slot the control-failure monitor judges: the planned windows, before the register
                # adjustments below move the start/end, but only while the charge/freeze instruction
                # stays the same. The inverter schedule above combines across a freeze window; the
                # monitor must not, or a Charging run after it re-attaches to the first run's event.
                charge_slot_freeze = self.is_freeze_charge(self.charge_limit_best[0])
                charge_slot_end = window["end"]
                for window_n in range(1, min(len(self.charge_window_best), len(self.charge_limit_best))):
                    next_window = self.charge_window_best[window_n]
                    if next_window["start"] != charge_slot_end or self.is_freeze_charge(self.charge_limit_best[window_n]) != charge_slot_freeze:
                        break
                    charge_slot_end = next_window["end"]
                charge_slot = (window["start"], charge_slot_end)

                # Avoid adjust avoid start time forward when it's already started
                if (inverter.charge_start_time_minutes <= self.minutes_now) and (self.minutes_now >= minutes_start):
                    self.log("Include original charge start {}, keeping this instead of new start {}".format(self.time_abs_str(inverter.charge_start_time_minutes), self.time_abs_str(minutes_start)))
                    minutes_start = inverter.charge_start_time_minutes

                # Avoid having too long a period to configure as registers only support 24-hours
                if (minutes_start < self.minutes_now) and ((minutes_end - minutes_start) >= 24 * 60):
                    minutes_start = int(self.minutes_now / self.plan_interval_minutes) * self.plan_interval_minutes
                    self.log("Move on charge window start time to avoid wrap - new start {}".format(self.time_abs_str(minutes_start)))

                # Moving the start on does not shorten a window that runs a day or more past it (merged charge and freeze
                # slots reaching this time tomorrow). Written as clock times, its start and end would then be equal, which
                # an inverter reads as no window at all, so end it a minute short of a day; the plan rewrites it every cycle.
                # The clock skew is added to the written times later, so an end skew past the start skew shortens it further
                charge_window_max = 24 * 60 - 1 - max(0, self.inverter_clock_skew_end - self.inverter_clock_skew_start)
                if (minutes_end - minutes_start) > charge_window_max:
                    minutes_end = minutes_start + charge_window_max
                    self.log("Charge window still a day or longer, end moved to {}".format(self.time_abs_str(minutes_end)))

                # Span midnight allowed?
                if not inverter.inv_can_span_midnight:
                    # A running overnight window can retain yesterday's start. Start
                    # at today's midnight, and cap future windows at their own day end.
                    minutes_start = max(minutes_start, 0)
                    minutes_end = min(minutes_end, (minutes_start // (24 * 60) + 1) * (24 * 60) - 1)

                # Are we currently in the export window?
                inExportWindow = False
                if self.set_export_window and self.export_window_best:
                    if self.minutes_now >= self.export_window_best[0]["start"] and self.minutes_now < self.export_window_best[0]["end"]:
                        inExportWindow = True

                # Check if start is within 24 hours of now and end is in the future
                if (not inExportWindow) and ((minutes_start - self.minutes_now) < (24 * 60)) and (minutes_end > self.minutes_now):
                    charge_start_time = self.midnight_utc + timedelta(minutes=minutes_start)
                    charge_end_time = self.midnight_utc + timedelta(minutes=minutes_end)
                    self.log("Inverter {} Charge window will be: {} - {} - current SoC {}%, target {}%".format(inverter.id, charge_start_time, charge_end_time, inverter.soc_percent, calc_percent_limit(self.charge_limit_best[0], self.soc_max)))
                    # Are we actually charging?
                    if self.minutes_now >= minutes_start and self.minutes_now < minutes_end:
                        is_freeze_charge = self.is_freeze_charge(self.charge_limit_best[0])
                        target_soc = calc_percent_limit(self.charge_limit_best[0], self.soc_max) if not is_freeze_charge else calc_percent_limit(inverter.soc_kw, inverter.soc_max)
                        inv_target_soc_percent = self.adjust_battery_target_multi(inverter, target_soc, True, False, check=True, isFreezeCharge=is_freeze_charge)

                        current_charge_rate = inverter.get_current_charge_rate()

                        # How much PV is still forecast before this charge window closes?
                        pv_window_kwh = 0.0
                        if self.set_charge_low_power:
                            for pv_minute in range(self.minutes_now, window["end"]):
                                pv_window_kwh += self.pv_forecast_minute.get(pv_minute, 0.0)

                        new_charge_rate, new_charge_rate_real = find_charge_rate(
                            self.minutes_now,
                            inverter.soc_kw,
                            window,
                            inv_target_soc_percent * inverter.soc_max / 100.0,
                            inverter.battery_rate_max_charge,
                            inverter.soc_max,
                            rate_grid_curve(self.rate_grids()[0], inverter.battery_temperature, rated=inverter.battery_rate_max_charge),
                            self.set_charge_low_power,
                            self.charge_low_power_margin,
                            self.battery_rate_min,
                            self.battery_rate_max_scaling,
                            self.battery_loss,
                            self.log,
                            current_charge_rate=current_charge_rate / MINUTE_WATT,
                            pv_window_kwh=pv_window_kwh,
                            low_power_pv_threshold_w=self.low_power_pv_threshold_w,
                            solar_full_rate=self.set_charge_low_power_solar_full_rate,
                        )
                        new_charge_rate = int(new_charge_rate * MINUTE_WATT)

                        self.log(
                            "Inverter {} Target SoC {}%, (this inverter {}%), battery temperature {}°C, select charge rate {}W (real {}W), current charge rate {}W".format(
                                inverter.id, dp0(target_soc), dp0(inv_target_soc_percent), inverter.battery_temperature, new_charge_rate, dp0(new_charge_rate_real * MINUTE_WATT), current_charge_rate
                            )
                        )

                        # No deadband here: adjust_charge_rate already suppresses a change below
                        # 5% of max, which lines up with the GE power steps. The 10% that used to
                        # live here came from the same PR (#1676) as that 5% and was never
                        # reconciled with it; being the stricter of the two it was the only one
                        # that ever fired. Intent now carries the rate we actually want rather
                        # than one a deadband has rounded off.
                        #
                        # That 5% governs the power register. Inverters with
                        # inv_output_charge_control == "current" drive a timed-current register as
                        # their real control and re-assert it every cycle by design (#4415), with
                        # write_and_poll_value's own read-compare deciding whether a write is
                        # needed - so on those types a sub-5% change can still write. That is
                        # deliberate: deadbanding the real control would cost precision, not
                        # writes.
                        max_rate = inverter.battery_rate_max_charge * MINUTE_WATT
                        charge_rate = new_charge_rate
                        rate_owner = "charge"

                        if inverter.inv_charge_discharge_with_rate:
                            discharge_rate = 0

                        # Can only freeze charge for this inverter if its SoC is above reserve and it can hold via reserve/pause
                        can_freeze_charge = True
                        if inverter.soc_kw < inverter.reserve:
                            can_freeze_charge = False
                        if not inverter.inv_has_timed_pause and not inverter.inv_hold_in_charge_window and (inverter.reserve_max < inverter.soc_percent):
                            can_freeze_charge = False
                        if self.is_freeze_charge(self.charge_limit_best[0]) and can_freeze_charge:
                            if inverter.inv_hold_in_charge_window:
                                self.request_charge_window(charge_window_requests, inverter, charge_start_time, charge_end_time)
                                window_hold_percent = inverter.soc_percent
                            elif self.set_soc_enable and ((self.set_reserve_enable and self.set_reserve_hold and inverter.reserve_max >= inverter.soc_percent) or inverter.inv_has_timed_pause):
                                inverter.disable_charge_window()
                                disabled_charge_window = True
                                if self.set_reserve_enable and (not inverter.inv_has_timed_pause):
                                    hold_reserve = hold_reserve_percent(inverter, inverter.soc_percent)
                                    resetReserve = False
                            else:
                                inverter.adjust_charge_window(charge_start_time, charge_end_time, self.minutes_now)

                            if inverter.inv_has_timed_pause:
                                inverter.adjust_pause_mode(pause_discharge=True)
                                pause_discharge_requested = True
                                resetPause = False
                            else:
                                discharge_rate = 0

                            status = RUN_STATE_FREEZE_CHARGING
                            status_per_inverter[inverter.id] = status
                            monitor_slots[inverter.id] = (MODE_FREEZE_CHARGING, charge_slot[0], charge_slot[1], None)
                            status_extra_parts.append((inverter.id, "target", status, "{}%".format(inverter.soc_percent)))  # Append multi-inverter target SoC's together
                            self.log("Inverter {} Freeze charging with SoC {}%".format(inverter.id, inverter.soc_percent))
                        else:
                            # We can only hold charge if a) we have a way to hold the charge level on the reserve or with a pause feature
                            # and the current charge level is above the target for all inverters
                            if self.set_soc_enable and (inverter.soc_percent >= inv_target_soc_percent or (inv_target_soc_percent < 100.0 and inverter.soc_percent >= inv_target_soc_percent - window_hold_dip)):
                                status = RUN_STATE_HOLD_CHARGING
                                status_per_inverter[inverter.id] = status
                                self.log(
                                    "Inverter {} Hold charging as SoC {}% is above target SoC {}% (global soc target {}%) set_discharge_during_charge {}".format(
                                        inverter.id, inverter.soc_percent, dp0(inv_target_soc_percent), dp0(target_soc), self.set_discharge_during_charge
                                    )
                                )

                                if (inv_target_soc_percent < 100.0 or inverter.inv_hold_in_charge_window) and (inverter.soc_percent >= inv_target_soc_percent - 1.0):
                                    # If we are at or above the target, or within 1% below it, hold charge by disabling the charge window.
                                    # Only keep charging enabled if SOC is more than 1% below target.
                                    if inverter.inv_hold_in_charge_window and not (self.set_discharge_during_charge and inverter.soc_percent > inv_target_soc_percent + 1.0):
                                        # Hold by leaving the window live with no charge rate, rather than clearing it for the reserve (#6333)
                                        self.request_charge_window(charge_window_requests, inverter, charge_start_time, charge_end_time)
                                        window_hold_percent = inv_target_soc_percent
                                    elif not inverter.inv_hold_in_charge_window and self.set_soc_enable and ((self.set_reserve_enable and self.set_reserve_hold and inverter.reserve_max >= inv_target_soc_percent) or inverter.inv_has_timed_pause):
                                        inverter.disable_charge_window()
                                        disabled_charge_window = True

                                        # Hold on reserve if we can't pause or won't pause the discharge (due to higher battery level)
                                        if self.set_reserve_enable and (not inverter.inv_has_timed_pause or (inverter.soc_percent > inv_target_soc_percent)):
                                            hold_reserve = min(hold_reserve_percent(inverter, inv_target_soc_percent), inverter.reserve_max)
                                            resetReserve = False
                                    elif self.set_discharge_during_charge and (inverter.inv_hold_in_charge_window or not inverter.inv_has_target_soc) and inverter.soc_percent > inv_target_soc_percent + 1.0:
                                        # Neither the reserve nor a pause can floor the battery at the target, and nor can the window, as the inverter has
                                        # no target SoC - or it does not discharge at all inside a window (hold_in_charge_window). It would be frozen at
                                        # the current SoC (#5937), but the plan has the battery cover the house until it
                                        # is within 1% of the target (see prediction.py), so run in demand mode with no charge window until the target is reached.
                                        self.request_charge_window(charge_window_requests, inverter)
                                        disabled_charge_window = True
                                        discharging_to_target = True
                                        # Leave the rates as demand would, or the crosscharge balancer treats this inverter as charging
                                        # The balancer still holds this discharge on cycles where another inverter is charging with balance_inverters_enable
                                        # on, as it does any demand-mode discharger beside a planned charge, so the target is then reached more slowly
                                        charge_rate = None
                                        discharge_rate = None
                                        rate_owner = "demand"
                                        self.log("Inverter {} discharging to target SoC {}% as it cannot hold there".format(inverter.id, dp0(inv_target_soc_percent)))
                                    else:
                                        inverter.adjust_charge_window(charge_start_time, charge_end_time, self.minutes_now)

                                    # Pause the discharge only if we are actually at or below the target Soc.
                                    if inverter.soc_percent <= inv_target_soc_percent:
                                        if inverter.inv_has_timed_pause:
                                            inverter.adjust_pause_mode(pause_discharge=True)
                                            pause_discharge_requested = True
                                            resetPause = False
                                        else:
                                            discharge_rate = 0
                                    # Else we will be holding on reserve
                                else:
                                    # Still charging or we have no way to hold on either reserve or pause the discharge
                                    self.request_charge_window(charge_window_requests, inverter, charge_start_time, charge_end_time)
                            else:
                                status = RUN_STATE_CHARGING
                                status_per_inverter[inverter.id] = status
                                monitor_slots[inverter.id] = (MODE_CHARGING, charge_slot[0], charge_slot[1], inv_target_soc_percent)
                                self.request_charge_window(charge_window_requests, inverter, charge_start_time, charge_end_time)

                            status_extra_parts.append((inverter.id, "target", status, "{}%-{}%".format(inverter.soc_percent, inv_target_soc_percent)))  # append multi-inverter target SoC's together

                        if not self.set_discharge_during_charge and resetPause:
                            # Do we discharge discharge during charge
                            if inverter.inv_has_timed_pause:
                                inverter.adjust_pause_mode(pause_discharge=True)
                                pause_discharge_requested = True
                                resetPause = False
                            else:
                                discharge_rate = 0
                            self.log("Disabling discharge during charge due to set_discharge_during_charge being False")

                        isCharging = True
                        self.isCharging_Target = self.charge_limit_best[0]
                    else:
                        # Configure the charge window start/end times if in the time window to set them
                        if (self.minutes_now < minutes_end) and ((minutes_start - self.minutes_now) <= self.set_window_minutes):
                            # We must re-program if we are about to start a new charge window or the currently configured window is about to start or has started
                            # If we are going into freeze mode but haven't yet then don't configure the charge window as it will mean a spike of charging first
                            if not isCharging and self.is_freeze_charge(self.charge_limit_best[0]):
                                self.log("Charge window will be disabled as freeze charging is planned")
                                self.request_charge_window(charge_window_requests, inverter)
                            else:
                                self.log(
                                    "Inverter {} configuring charge window now (now {} target set_window_minutes {} charge start time {}".format(inverter.id, self.time_abs_str(self.minutes_now), self.set_window_minutes, self.time_abs_str(minutes_start))
                                )

                                # Track IOG action latency for SLO metrics (if this is an IOG slot)
                                if self.octopus_intelligent_charging:
                                    # Calculate latency from slot start time
                                    slot_start_timestamp = charge_start_time.timestamp()
                                    current_timestamp = time.time()
                                    latency = max(0, current_timestamp - slot_start_timestamp)  # Don't record negative latency

                                    # Only record if we're within reasonable window (e.g., within 10 minutes of start)
                                    if latency < 600:  # 10 minutes
                                        self.iog_last_action_latency_seconds = latency
                                        self.iog_last_action_status = "success"
                                        metrics().iog_action_latency_seconds.observe(latency)
                                        metrics().iog_actions_total.labels(status="success").inc()
                                        self.log("IOG action latency: {:.1f} seconds from slot start".format(latency))

                                self.request_charge_window(charge_window_requests, inverter, charge_start_time, charge_end_time)
                        else:
                            # If there is a previous set charge window, but its more than the set window minutes in the future but we are not close to it then we can leave it enabled for now
                            # saves register writes and avoids turning off the window before the inverter knows it finished
                            # Only for an inverter with no charge enable switch, where turning the charge off means rewriting the
                            # window itself (#2993). With a switch it is one write that leaves the times alone, and leaving it on
                            # arms every other slot the inverter has: on a GivEnergy 3-phase the unused slots, held at 00:00-00:00,
                            # are live for the first minute of the day and charged from the grid at full rate (#5371)
                            if (not inverter.inv_has_charge_enable_time) and (inverter.charge_start_time_minutes != inverter.charge_end_time_minutes) and (inverter.charge_start_time_minutes - self.minutes_now) > self.set_window_minutes:
                                self.log(
                                    "Inverter {} leaving charge window as already set and more than set_window_minutes {} away (now {} charge start time {})".format(
                                        inverter.id, self.set_window_minutes, self.time_abs_str(self.minutes_now), self.time_abs_str(inverter.charge_start_time_minutes)
                                    )
                                )
                            else:
                                self.log(
                                    "Inverter {} disabled charge window while waiting for schedule (now {} target set_window_minutes {} charge start time {}) original inverter start time {}".format(
                                        inverter.id, self.time_abs_str(self.minutes_now), self.set_window_minutes, self.time_abs_str(minutes_start), self.time_abs_str(inverter.charge_start_time_minutes)
                                    )
                                )
                                self.request_charge_window(charge_window_requests, inverter)
                else:
                    self.log(
                        "Inverter {} Disabled charge window while waiting for schedule (now {} target set_window_minutes {} charge start time {})".format(
                            inverter.id, self.time_abs_str(self.minutes_now), self.set_window_minutes, self.time_abs_str(minutes_start)
                        )
                    )
                    self.request_charge_window(charge_window_requests, inverter)
            elif self.set_charge_window:
                self.log("Inverter {} No charge window yet, waiting for schedule.".format(inverter.id))
                self.request_charge_window(charge_window_requests, inverter)
            else:
                self.log("Inverter {} Set charge window is disabled".format(inverter.id))
                # Control SOC only: the inverter runs its own charge window and Predbat only sets the target, so none
                # of the above runs. While that window is running with a target above the reserve the battery is
                # charging all the same, so record it - for the status, the planner's keep of a running charge
                # (isCharging), the SoC reset and the Demand-only export freeze - without sending a charge command (#5991)
                if self.set_soc_enable and self.charge_limit_best and inverter.charge_start_time_minutes <= self.minutes_now < inverter.charge_end_time_minutes:
                    target_soc = calc_percent_limit(self.charge_limit_best[0], self.soc_max)
                    if target_soc > self.reserve_percent:
                        soc_only_charging = True
                        self.isCharging_Target = self.charge_limit_best[0]
                        status = RUN_STATE_HOLD_CHARGING if inverter.soc_percent >= target_soc else RUN_STATE_CHARGING
                        status_per_inverter[inverter.id] = status
                        status_extra_parts.append((inverter.id, "target", status, "{}%-{}%".format(inverter.soc_percent, target_soc)))
                        self.log("Inverter {} is running its own charge window to target SoC {}% (Control SOC only)".format(inverter.id, target_soc))

            # Set discharge modes/window?
            if self.set_export_window and self.export_window_best:
                window = self.export_window_best[0]
                minutes_start = window["start"]
                minutes_end = window["end"]

                # Avoid adjust avoid start time forward when it's already started
                if (inverter.discharge_start_time_minutes <= self.minutes_now) and (self.minutes_now >= minutes_start):
                    minutes_start = inverter.discharge_start_time_minutes
                    # Don't allow overlap with charge window. An empty charge window (start == end) holds nothing to
                    # overlap, and one starting just as the export ends only touches it; counting either as an overlap
                    # rewrote the start to "now" on every cycle of the export, a register write each time.
                    charge_window_set = inverter.charge_end_time_minutes > inverter.charge_start_time_minutes
                    if charge_window_set and minutes_start < inverter.charge_end_time_minutes and minutes_end > inverter.charge_start_time_minutes:
                        minutes_start = max(window["start"], self.minutes_now)
                    else:
                        self.log(
                            "Include original export start {} with our start which is {} (charge start {} end {})".format(
                                self.time_abs_str(inverter.discharge_start_time_minutes),
                                self.time_abs_str(minutes_start),
                                self.time_abs_str(inverter.charge_start_time_minutes),
                                self.time_abs_str(inverter.charge_end_time_minutes),
                            )
                        )

                # Avoid having too long a period to configure as registers only support 24-hours
                if (minutes_start < self.minutes_now) and ((minutes_end - minutes_start) >= 24 * 60):
                    minutes_start = int(self.minutes_now / self.plan_interval_minutes) * self.plan_interval_minutes
                    self.log("Move on export window start time to avoid wrap - new start {}".format(self.time_abs_str(minutes_start)))

                # As for the charge window: a window still a day or longer would be written with equal start and end clock
                # times, so end it short of a day, leaving room for the 1 minute export_adjust adds below and for the clock skew
                export_window_max = 24 * 60 - 2 - max(0, self.inverter_clock_skew_discharge_end - self.inverter_clock_skew_discharge_start)
                if (minutes_end - minutes_start) > export_window_max:
                    minutes_end = minutes_start + export_window_max
                    self.log("Export window still a day or longer, end moved to {}".format(self.time_abs_str(minutes_end)))

                export_adjust = 1
                # Span midnight allowed?
                if not inverter.inv_can_span_midnight:
                    # A running overnight window can retain yesterday's start. Start
                    # at today's midnight, and cap future windows at their own day end.
                    minutes_start = max(minutes_start, 0)
                    minutes_end = min(minutes_end, (minutes_start // (24 * 60) + 1) * (24 * 60) - 1)
                    export_adjust = 0

                # Overlap into charge slot if 1 minute was added, then don't add the 1 minute
                if inverter.charge_start_time_minutes == minutes_end:
                    export_adjust = 0

                # Turn minutes into time
                discharge_start_time = self.midnight_utc + timedelta(minutes=minutes_start)
                discharge_end_time = self.midnight_utc + timedelta(minutes=(minutes_end + export_adjust))  # Add in 1 minute margin to allow Predbat to restore demand mode
                discharge_soc = max((export_target_percent_or_zero(self.export_limits_best[0]) * self.soc_max) / 100.0, self.reserve, self.best_soc_min)
                self.log("Next export window will be: {} - {} at reserve {}".format(discharge_start_time, discharge_end_time, self.export_limits_best[0]))
                if (self.minutes_now >= minutes_start) and (self.minutes_now < minutes_end) and (export_mode_of(self.export_limits_best[0]) != EXPORT_MODE_IDLE):
                    target_export = not self.set_export_freeze_only and export_mode_of(self.export_limits_best[0]) == EXPORT_MODE_TARGET and self.soc_kw > discharge_soc
                    if target_export:
                        export_rate = export_rate_alloc[inverter.id]
                        safe_rate = self.export_reserve_rate(inverter, discharge_soc)
                        if safe_rate < export_rate:
                            export_cap = inverter.limit_export_rate(safe_rate)
                            self.log("Inverter {} export reduced from {}W to {}W near the target SoC".format(inverter.id, dp0(export_rate), export_cap))
                    if target_export and export_cap != 0:
                        discharge_rate = min(export_rate, export_cap) if export_cap is not None else export_rate
                        rate_owner = "export"
                        if export_cap is None:
                            inverter.adjust_force_export(True, discharge_start_time, discharge_end_time)
                        elif not self.set_soc_enable:
                            capped_export_calls.append(partial(self.start_capped_export, inverter, discharge_start_time, discharge_end_time, None))
                        if inverter.inv_charge_discharge_with_rate:
                            charge_rate = 0
                        isExporting = True
                        exporting_to_target = True
                        # The window carries a plain-number target once clipped; fall back to the
                        # instruction's own target rather than to the instruction itself
                        target = self.export_window_best[0].get("target")
                        if target is None:
                            target = export_target_percent_or_zero(self.export_limits_best[0])
                        self.isExporting_Target = int(target)

                        status = RUN_STATE_EXPORTING
                        status_per_inverter[inverter.id] = status
                        # adjust_reserve() clamps to each inverter's own minimum, so an inverter with
                        # a higher reserve rightly stops above the fleet target - judge it at its own
                        monitor_target = max(calc_percent_limit(discharge_soc, self.soc_max), inverter.reserve_percent or 0)
                        monitor_slots[inverter.id] = (MODE_EXPORTING, window["start"], window["end"], monitor_target)
                        status_extra_parts.append((inverter.id, "target", status, "{}%-{}%".format(inverter.soc_percent, int(target))))  # append multi-inverter target SoC's together
                        # Immediate export mode
                    else:
                        # Return to demand when this battery has no usable export headroom.
                        export_cap = None
                        inverter.adjust_force_export(False)
                        disabled_export = True
                        if self.set_export_freeze and export_mode_of(self.export_limits_best[0]) == EXPORT_MODE_FREEZE:
                            # In export freeze mode we disable charging during export slots
                            if inverter.inv_charge_discharge_with_rate:
                                charge_rate = 0
                            if inverter.inv_has_timed_pause:
                                inverter.adjust_pause_mode(pause_charge=True)
                                pause_charge_requested = True
                                resetPause = False
                            else:
                                charge_rate = 0

                            self.log("Export Freeze as exporting is now at/below target - current SoC {}kWh and target {}kWh".format(self.soc_kw, discharge_soc))
                            status = RUN_STATE_FREEZE_EXPORTING
                            status_per_inverter[inverter.id] = status
                            monitor_slots[inverter.id] = (MODE_FREEZE_EXPORTING, window["start"], window["end"], None)
                            # Discharge limit (99) is meaningless when Freeze Exporting so don't display it
                            status_extra_parts.append((inverter.id, "current SoC", status, "{}%".format(inverter.soc_percent)))  # append multi-inverter target SoC's together
                            isExporting = True
                            exporting_freeze = True
                            freeze_exporting = True
                            target = self.export_window_best[0].get("target")
                            if target is None:
                                target = export_target_percent_or_zero(self.export_limits_best[0])
                            self.isExporting_Target = int(target)
                        else:
                            status = RUN_STATE_HOLD_EXPORTING
                            status_per_inverter[inverter.id] = status
                            target = self.export_window_best[0].get("target")
                            if target is None:
                                target = export_target_percent_or_zero(self.export_limits_best[0])
                            status_extra_parts.append((inverter.id, "target", status, "{}%-{}%".format(inverter.soc_percent, inverter.soc_percent)))  # append multi-inverter target SoC's together
                            self.isExporting_Target = inverter.soc_percent
                            self.log("Export Hold (Demand mode) as export is now at/below target or freeze only is set - current SoC {}kWh and target {}kWh".format(self.soc_kw, discharge_soc))
                else:
                    if (self.minutes_now < minutes_end) and ((minutes_start - self.minutes_now) <= self.set_window_minutes) and (export_mode_of(self.export_limits_best[0]) == EXPORT_MODE_TARGET):
                        # We can't schedule freeze export only full export
                        # Don't turn off ECO mode for GE inverters except when we are within the export window as it will stop the battery being used
                        ge_inverters = inverter.inv_has_ge_eco_toggle or inverter.inv_has_ge_inverter_mode
                        # A pre-armed window can start before the plan writes its export rate.
                        # Near the target, leave it disabled until the active cycle can cap it.
                        can_prearm = inverter.inv_has_discharge_enable_time and not ge_inverters and self.export_reserve_rate(inverter, discharge_soc) >= inverter.battery_rate_max_discharge * MINUTE_WATT
                        inverter.adjust_force_export(can_prearm, discharge_start_time, discharge_end_time)
                    else:
                        self.log("Not setting export as we are not yet within the export window - next time is {} - {}".format(self.time_abs_str(minutes_start), self.time_abs_str(minutes_end)))
                        inverter.adjust_force_export(False)
            elif self.set_export_window:
                self.log("No export window planned")
                inverter.adjust_force_export(False)

            # if Predbat is not currently Charging or Exporting, and set_freeze_export_during_demand is On, then disable charging (i.e. set Freeze Export) (to prevent cross charging)
            if (not isCharging) and (not soc_only_charging) and (not isExporting) and self.set_freeze_export_during_demand:
                self.log("In Demand mode, turning on Freeze Export")
                freeze_exporting = True

                # In export freeze mode we disable charging
                if inverter.inv_charge_discharge_with_rate:
                    charge_rate = 0
                if inverter.inv_has_timed_pause:
                    inverter.adjust_pause_mode(pause_charge=True)
                    pause_charge_requested = True
                    resetPause = False
                else:
                    charge_rate = 0

                status_freeze_export = " [" + RUN_STATE_FREEZE_EXPORTING + "]"

            # Car charging from battery disable? Applies regardless of car_energy_reported_load - that
            # switch only controls whether EV energy is included in the CT-clamp house-load model, not
            # whether we enforce the discharge hold.
            carHolding = False
            if self.set_charge_window and not self.car_charging_from_battery:
                for car_n in range(self.num_cars):
                    car_hold = False
                    if car_n < len(self.car_charging_now) and self.car_charging_now[car_n]:
                        # The car is drawing power now, in a slot or not. car_charging_now adds no slot (a slot drives the
                        # charger, so it kept the charge going), so it holds here directly - and ahead of the modelled
                        # car SoC, which a sensor reporting the car charging outranks.
                        self.log("Car charging from battery is off, car {} is charging now".format(car_n))
                        car_hold = True
                    elif self.car_charging_slots[car_n]:
                        window = self.car_charging_slots[car_n][0]
                        if self.car_charging_soc[car_n] >= self.car_charging_limit[car_n]:
                            self.log("Car {} is already charged, ignoring additional charging slot from {} - {}".format(car_n, self.time_abs_str(window["start"]), self.time_abs_str(window["end"])))
                        elif self.minutes_now >= window["start"] and self.minutes_now < window["end"] and window.get("kwh", 0) > 0 and (window["start"], window["end"]) not in self.car_cancelled_for_export.get(car_n, []):
                            self.log("Car charging from battery is off, next slot for car {} is {} - {}".format(car_n, self.time_abs_str(window["start"]), self.time_abs_str(window["end"])))
                            car_hold = True
                    if car_hold:
                        # Don't disable discharge while this inverter is force exporting, but otherwise turn it off to prevent
                        # draining the battery. Not isExporting: a freeze export sets that too, yet leaves the inverter in
                        # demand with discharge live, so the hold is all that keeps the battery out of the car (#5612).
                        if status_per_inverter.get(inverter.id) != RUN_STATE_EXPORTING:
                            # Not while this inverter is actually charging, unless it can pause: the battery is being
                            # filled from the grid, so it cannot be feeding the car. A discharge rate of 0 adds nothing
                            # then, and some GivEnergy inverters will not grid-charge at all with it at 0 and the SoC on
                            # the reserve (#5419); pinning reserve just above a rising SoC costs a write for every 1% of
                            # the climb (#3899). Both are left to reset below for the duration, and applied once charging
                            # stops - which is the point the inverter returns to demand and the hold starts to mean
                            # something. A timed pause is one latched write that blocks only discharge, so it stays on
                            # through the charge, covering the moments the inverter reaches its target before Predbat
                            # sees it. The sibling iBoost hold below already sits out a charge for the same reason.
                            hold_deferred = (not inverter.inv_has_timed_pause) and status_per_inverter.get(inverter.id) == RUN_STATE_CHARGING
                            hold_applied = True
                            if hold_deferred:
                                self.log("Inverter {} is charging, so the hold for car {} leaves the discharge rate and reserve alone until charging stops".format(inverter.id, car_n))
                            else:
                                if inverter.inv_has_timed_pause:
                                    if resetPause:
                                        inverter.adjust_pause_mode(pause_discharge=True)
                                        pause_discharge_requested = True
                                        resetPause = False
                                    # The timed pause is a single write per cycle: once a freeze has claimed it to pause
                                    # charge only, discharge stays live, so don't log or publish a hold that didn't happen
                                    hold_applied = pause_discharge_requested
                                else:
                                    if discharge_rate is None:
                                        discharge_rate = 0
                                    if inverter.inv_hold_in_charge_window:
                                        window_hold_percent = inverter.soc_percent if window_hold_percent is None else window_hold_percent
                                    elif self.set_reserve_enable:
                                        hold_reserve = hold_reserve_percent(inverter, inverter.soc_percent, no_discharge=True)
                                        resetReserve = False
                                if hold_applied:
                                    self.log("Disabling battery discharge whilst car {} is charging".format(car_n))
                                else:
                                    self.log("Inverter {} timed pause is already pausing charge only, so the hold for car {} cannot also pause discharge".format(inverter.id, car_n))
                            # carHolding still drives the charge freeze/stop service call after the loop, so it is kept even
                            # when the timed pause could not be applied - only the published status follows hold_applied
                            carHolding = True
                            if hold_applied and (RUN_STATE_HOLD_FOR_CAR not in status) and (status_hold_car == ""):
                                if status == RUN_STATE_DEMAND:
                                    status = RUN_STATE_HOLD_FOR_CAR
                                else:
                                    status_hold_car = ", " + RUN_STATE_HOLD_FOR_CAR
                        break

            # iBoost running?
            boostHolding = False
            if self.set_charge_window and self.iboost_enable and self.iboost_prevent_discharge and self.iboost_running_full:
                # Only pause discharge on this inverter, and only annotate the status as held for
                # iBoost, if the fleet isn't already Charging/Exporting - pausing would conflict with
                # that, and the annotation must stay coupled to whether a hold actually happened here.
                if status not in [RUN_STATE_EXPORTING, RUN_STATE_CHARGING]:
                    if inverter.inv_has_timed_pause:
                        if resetPause:
                            inverter.adjust_pause_mode(pause_discharge=True)
                            pause_discharge_requested = True
                            resetPause = False
                    else:
                        if discharge_rate is None:
                            discharge_rate = 0
                        if inverter.inv_hold_in_charge_window:
                            window_hold_percent = inverter.soc_percent if window_hold_percent is None else window_hold_percent
                        elif self.set_reserve_enable:
                            hold_reserve = hold_reserve_percent(inverter, inverter.soc_percent)
                            resetReserve = False
                    boostHolding = True
                    self.log("Disabling battery discharge whilst iBoost is running")
                    if (RUN_STATE_HOLD_FOR_IBOOST not in status) and (status_hold_iboost == ""):
                        if status == RUN_STATE_DEMAND:
                            status = RUN_STATE_HOLD_FOR_IBOOST
                        else:
                            status_hold_iboost = ", " + RUN_STATE_HOLD_FOR_IBOOST

            # The charge, car and iBoost holds above can each want a different reserve in the same cycle, and the
            # last one to claim it wins. Written once here, as a write from each of them flipped the register
            # between two values on every cycle for as long as the holds overlapped (#6333).
            if hold_reserve is not None:
                inverter.adjust_reserve(hold_reserve)

            # The same for the charge window of an inverter that holds in one: the charge plan's window, unless something above
            # holds the battery. A hold's window is opened only after its target and rate of 0 are set, or an inverter coming
            # from Demand could charge at the full rate until they were. The reserve is left to go to its minimum below
            inverter.charge_window_hold_active = window_hold_percent is not None
            if window_hold_percent is not None:
                charge_rate = 0
                discharge_rate = 0
                hold_start, hold_end = self.charge_window_for_hold(inverter, charge_window_requests.get(inverter.id), running_charge_window, carHolding or boostHolding)
                charge_window_hold_calls.append(partial(inverter.adjust_charge_window, hold_start, hold_end, self.minutes_now))
                self.log("Inverter {} holding at {}% in a charge window {} - {} with no charge rate".format(inverter.id, dp0(window_hold_percent), hold_start, hold_end))
            elif inverter.id in charge_window_requests:
                window_start, window_end = charge_window_requests[inverter.id]
                if window_start is None:
                    inverter.disable_charge_window()
                else:
                    inverter.adjust_charge_window(window_start, window_end, self.minutes_now)

            # An inverter with no reserve register only has the reserve in the plan: in Demand its own
            # self-consumption carries on serving the house from the battery down to the device's cut-off
            # (#5358). Where the type says a zero discharge rate stops discharge but still lets PV charge,
            # hold the plan's floor with it. Not while charging or force exporting, where the rate is
            # already decided, nor in Monitor or Control SoC only (reset_rates is False there). Once held, the
            # SoC has to rise a further RESERVE_HOLD_HYSTERESIS_PERCENT before the hold lets go; that state is
            # kept while a car or iBoost hold has claimed the rate, so it isn't lost when they end.
            hold_limit_percent = inverter.reserve_percent + RESERVE_HOLD_MARGIN_PERCENT + (RESERVE_HOLD_HYSTERESIS_PERCENT if inverter.reserve_hold_active else 0)
            inverter.reserve_hold_active = (
                reset_rates and inverter.inv_reserve_via_discharge_rate and status_per_inverter.get(inverter.id) not in [RUN_STATE_CHARGING, RUN_STATE_EXPORTING] and inverter.reserve_percent > 0 and inverter.soc_percent <= hold_limit_percent
            )
            if inverter.reserve_hold_active and discharge_rate is None:
                discharge_rate = 0
                self.log("Inverter {} SoC {}% is close to the {}% reserve, disabling battery discharge as the inverter has no reserve setting".format(inverter.id, inverter.soc_percent, inverter.reserve_percent))

            # Reset pause mode; rates are resolved once by the apply pass after the loop
            if resetPause:
                inverter.adjust_pause_mode()

            intent[inverter.id] = {
                "charge_rate": charge_rate,
                "discharge_rate": discharge_rate,
                "pause_charge": pause_charge_requested,
                "pause_discharge": pause_discharge_requested,
                "owner": rate_owner,
                "reset_rates": reset_rates,
            }
            if reset_rates and inverter.inv_explicit_inverter_mode:
                # A freeze export comes before a hold for the car or iBoost: it must still export the solar, and the hold's
                # charge window at a rate of 0 keeps the battery out of the car either way (#6333)
                if freeze_exporting:
                    intent[inverter.id]["inverter_mode"] = INVERTER_MODE_FREEZE_EXPORT
                elif window_hold_percent is not None:
                    intent[inverter.id]["inverter_mode"] = INVERTER_MODE_HOLD
                else:
                    intent[inverter.id]["inverter_mode"] = {RUN_STATE_CHARGING: INVERTER_MODE_CHARGING, RUN_STATE_EXPORTING: INVERTER_MODE_EXPORTING}.get(status_per_inverter.get(inverter.id), INVERTER_MODE_DEMAND)
            if export_cap is not None:
                intent[inverter.id]["export_cap"] = export_cap

            # Set the SoC just before or within the charge window
            if self.set_soc_enable:
                if isExporting:
                    export_target_percent = self.export_target_soc_percent()
                    if not disabled_export and not self.set_reserve_enable:
                        # If we are discharging and not setting reserve then we should reset the target SoC to the discharge target
                        # as some inverters can use this as a target for discharge
                        self.adjust_battery_target_multi(inverter, export_target_percent, isCharging, isExporting)
                    elif not inverter.inv_has_discharge_enable_time:
                        self.adjust_battery_target_multi(inverter, 0, isCharging, isExporting)
                    elif not self.inverter_hybrid and self.inverter_soc_reset and inverter.inv_has_target_soc:
                        # AC Coupled, charge to 100% on solar
                        self.log("Resetting charging SoC to 100% as we are not charging and inverter_soc_reset is enabled")
                        self.adjust_battery_target_multi(inverter, 100.0, isCharging, isExporting)
                    else:
                        # Reset to 0
                        self.adjust_battery_target_multi(inverter, 0, isCharging, isExporting)

                    # Immediate controls
                    if self.set_export_freeze and export_mode_of(self.export_limits_best[0]) == EXPORT_MODE_FREEZE:
                        self.queue_immediate(immediate_calls, partial(inverter.adjust_export_immediate, inverter.soc_percent, freeze=True))
                    elif not disabled_export:
                        # Each inverter's own share of the fleet target, the same split the export rates were allocated by, as an
                        # inverter driven by discharge_start_service stops itself at the target it is sent
                        immediate_target = self.adjust_battery_target_multi(inverter, export_target_percent, isCharging, isExporting, check=True)
                        if export_cap is not None:
                            capped_export_calls.append(partial(self.start_capped_export, inverter, discharge_start_time, discharge_end_time, immediate_target))
                        else:
                            self.queue_immediate(immediate_calls, partial(inverter.adjust_export_immediate, immediate_target))
                    else:
                        self.queue_immediate(immediate_calls, partial(inverter.adjust_export_immediate, int(EXPORT_LIMIT_IDLE)))  # Dead code right, but kept in case other logic changes

                elif window_hold_percent is not None:
                    # The hold's window is not open yet, so its target cannot be decided from the window times as below
                    self.log("Inverter {} setting charging SoC to {}% for the hold in its charge window".format(inverter.id, dp0(window_hold_percent)))
                    inverter.adjust_battery_target(window_hold_percent, isCharging, isExporting, isFreezeCharge=True)
                    if isCharging:
                        self.queue_immediate(immediate_calls, partial(inverter.adjust_charge_immediate, window_hold_percent, freeze=True))

                elif self.charge_limit_best and (self.minutes_now < inverter.charge_end_time_minutes) and ((inverter.charge_start_time_minutes - self.minutes_now) <= self.set_soc_minutes) and not (disabled_charge_window):
                    if inverter.inv_has_charge_enable_time or isCharging:
                        # In charge freeze hold the target SoC at the current value
                        if self.is_freeze_charge(self.charge_limit_best[0]):
                            if isCharging:
                                inv_target_soc_percent = self.adjust_battery_target_multi(inverter, calc_percent_limit(self.soc_kw, self.soc_max), isCharging, isExporting, isFreezeCharge=True)
                                self.log("Inverter {} within charge freeze setting target SoC to SoC {} global target {}".format(inverter.id, dp0(inv_target_soc_percent), dp0(self.soc_kw)))
                                if inverter.soc_kw >= inverter.reserve:
                                    self.queue_immediate(immediate_calls, partial(inverter.adjust_charge_immediate, inv_target_soc_percent, freeze=True))
                                else:
                                    self.queue_immediate(immediate_calls, partial(inverter.adjust_charge_immediate, inv_target_soc_percent, freeze=False))
                            elif not inverter.inv_has_target_soc:
                                self.log("Inverter {} setting charging SoC to 0% as we are not charging and inverter doesn't support target SoC".format(inverter.id))
                                self.adjust_battery_target_multi(inverter, 0, isCharging, isExporting)
                            else:
                                # Not yet in the freeze, hold at 100% target SoC
                                self.log("Inverter {} not yet in charge freeze, holding target SoC at 100%".format(inverter.id))
                                self.adjust_battery_target_multi(inverter, 100.0, isCharging, isExporting)
                        else:
                            # If not charging and not hybrid we should reset the target % to 100 to avoid losing solar
                            if not self.inverter_hybrid and self.inverter_soc_reset and not (isCharging or soc_only_charging) and inverter.inv_has_target_soc:
                                self.log("Inverter {} resetting charging SoC as we are not charging and inverter_soc_reset is enabled".format(inverter.id))
                                self.adjust_battery_target_multi(inverter, 100.0, isCharging, isExporting)
                            elif isCharging:
                                target_soc = calc_percent_limit(max(self.charge_limit_best[0], self.reserve), self.soc_max)
                                self.log("Inverter {} setting charging SoC to {}% as per target".format(inverter.id, target_soc))
                                inv_target_soc = self.adjust_battery_target_multi(inverter, target_soc, isCharging, isExporting)
                                self.queue_immediate(immediate_calls, partial(inverter.adjust_charge_immediate, inv_target_soc))
                            elif not inverter.inv_has_target_soc:
                                self.log("Inverter {} setting charging SoC to 0% as we are not charging and inverter doesn't support target SoC".format(inverter.id))
                                self.adjust_battery_target_multi(inverter, 0, isCharging, isExporting)
                            else:
                                target_soc = calc_percent_limit(max(self.charge_limit_best[0], self.reserve), self.soc_max)
                                self.log("Inverter {} setting charging SoC to {}% as per target for when charge window starts".format(inverter.id, target_soc))
                                self.adjust_battery_target_multi(inverter, target_soc, isCharging, isExporting)
                    else:
                        if not inverter.inv_has_target_soc:
                            # If the inverter doesn't support target SoC and soc_enable is on then do that logic here:
                            if not isCharging and not isExporting:
                                self.log("Inverter {} setting charging SoC to 0% as we are not charging or exporting and inverter doesn't support target SoC".format(inverter.id))
                                self.adjust_battery_target_multi(inverter, 0, isCharging, isExporting)
                        elif not self.inverter_hybrid and self.inverter_soc_reset and inverter.inv_has_target_soc:
                            # AC Coupled, charge to 100 on solar
                            self.log("Inverter {} resetting charging SoC to 100% as we are not charging and inverter_soc_reset is enabled".format(inverter.id))
                            self.adjust_battery_target_multi(inverter, 100.0, isCharging, isExporting)
                        else:
                            # Hybrid, no charge timer, set target SoC back to 0
                            self.log("Inverter {} setting charging SoC to 0% as we are not charging and the inverter doesn't support charge enable time".format(inverter.id))
                            self.adjust_battery_target_multi(inverter, 0, isCharging, isExporting)
                else:
                    if not inverter.inv_has_target_soc:
                        self.adjust_battery_target_multi(inverter, 0, isCharging, isExporting)
                        self.log("Inverter {} setting charging SoC to 0% as we are not within the charge window and inverter doesn't support target SoC".format(inverter.id))
                    elif not self.inverter_hybrid and self.inverter_soc_reset:
                        self.log(
                            "Inverter {} resetting charging SoC as we are not within the window or charge is disabled and inverter_soc_reset is enabled (now {} target set_soc_minutes {} charge start time {})".format(
                                inverter.id, self.time_abs_str(self.minutes_now), self.set_soc_minutes, self.time_abs_str(inverter.charge_start_time_minutes)
                            )
                        )
                        self.adjust_battery_target_multi(inverter, 100.0, isCharging, isExporting)
                    else:
                        self.log(
                            "Inverter {} not setting charging SoC as we are not within the window (now {} target set_soc_minutes {} charge start time {})".format(
                                inverter.id, self.time_abs_str(self.minutes_now), self.set_soc_minutes, self.time_abs_str(inverter.charge_start_time_minutes)
                            )
                        )
                        if not inverter.inv_has_charge_enable_time:
                            self.adjust_battery_target_multi(inverter, 0, isCharging, isExporting)

                    # Charge immediate
                    if isCharging:
                        if discharging_to_target:
                            # Stop rather than freeze, so a service-controlled inverter returns to demand and covers the house,
                            # unless a car or iBoost hold wants the battery held, as it would be outside a charge window
                            if carHolding or boostHolding:
                                self.queue_immediate(immediate_calls, partial(inverter.adjust_charge_immediate, inverter.soc_percent, freeze=True))
                            else:
                                self.queue_immediate(immediate_calls, partial(inverter.adjust_charge_immediate, 0))
                        elif self.is_freeze_charge(self.charge_limit_best[0]):
                            inv_target_soc_percent = self.adjust_battery_target_multi(inverter, calc_percent_limit(self.soc_kw, self.soc_max), isCharging, isExporting, check=True, isFreezeCharge=True)
                            self.queue_immediate(immediate_calls, partial(inverter.adjust_charge_immediate, inv_target_soc_percent, freeze=True))
                        else:
                            inv_target_soc_percent = self.adjust_battery_target_multi(inverter, calc_percent_limit(max(self.charge_limit_best[0], self.reserve), self.soc_max), isCharging, isExporting, check=True)
                            if not inverter.inv_has_target_soc and not resetReserve and inverter.soc_percent > hold_reserve_percent(inverter, inv_target_soc_percent):
                                # Hold on the reserve written above: the freeze service (Back-up on FoxESS) would ignore it and pin the battery
                                self.queue_immediate(immediate_calls, partial(inverter.adjust_charge_immediate, 0))
                            else:
                                self.queue_immediate(immediate_calls, partial(inverter.adjust_charge_immediate, inv_target_soc_percent, freeze=True))

            # Charging/Discharging off via service
            # Skipped while exporting: adjust_export_immediate() above already issues its own
            # charge_stop as part of starting the export, so this unconditional charge-off call adds
            # nothing but a second, later charge_stop_service write - on service-template inverters
            # (e.g. Tesla) that write a shared mode-select entity, this trailing call clobbered the
            # mode discharge_start_service had just set (GH#4165, GH#4641).
            if not isCharging and not isExporting and self.set_charge_window:
                if carHolding or boostHolding:
                    self.queue_immediate(immediate_calls, partial(inverter.adjust_charge_immediate, inverter.soc_percent, freeze=True))
                else:
                    self.queue_immediate(immediate_calls, partial(inverter.adjust_charge_immediate, 0))
            if not isExporting and self.set_export_window:
                self.queue_immediate(immediate_calls, partial(inverter.adjust_export_immediate, int(EXPORT_LIMIT_IDLE)))

            # Reset reserve as discharge is enable but not running right now
            if self.set_reserve_enable and resetReserve:
                inverter.adjust_reserve(0)

        # Keep the EXECUTOR's intent as the poll's baseline, captured before balancing mutates it.
        # Storing the balanced intent instead would bake temporary holds into the baseline, and the
        # poll would re-apply them every cycle - the balancer returns without touching a rate once
        # the fleet is back in balance, so the hold would stick until the next plan run.
        self.inverter_rate_intent = {inverter_id: dict(value) for inverter_id, value in intent.items()}

        self.balance_inverter_rates(intent)

        # Release the 0 A current holds no mimic_target_soc renewed this cycle, after balancing and before the rates are
        # applied. A direction the rate pass below writes gets its current from there; read-only writes nothing (#5972)
        for inverter in self.inverters:
            entry = intent.get(inverter.id)
            rate_pass_writes = set()
            if entry:
                for direction in ("charge", "discharge"):
                    if entry.get(direction + "_rate", None) is not None or entry.get("reset_rates", True):
                        rate_pass_writes.add(direction)
            inverter.end_current_hold_cycle(rate_pass_writes=rate_pass_writes, read_only=self.set_read_only)

        # Single point at which rates reach the hardware. Runs after the loop so a balancer can see
        # the whole fleet before anything is written. Inverters that were skipped by the read-only
        # branch (continue), or skipped while an inverter calibrates, recorded no intent and are not written.
        self.apply_rate_intent(intent)

        # A hold's charge window opens only now its rate is 0
        for call in charge_window_hold_calls:
            call()

        # Now the rates are set, start or stop each inverter through its services, in the order the loop chose
        for call in (immediate_calls or []) + capped_export_calls:
            call()

        # After the queued calls, so a slot's grace period starts once its start service has been called
        self.record_control_expectations(status_per_inverter, monitor_slots)

        # Count register writes - after the apply pass so the rate writes land in this cycle's count
        for inverter in self.inverters:
            self.log("Inverter {} count register writes {}".format(inverter.id, inverter.count_register_writes))
            if inverter.count_register_writes > 0:
                metrics().inverter_register_writes_total.inc(inverter.count_register_writes)
            self.count_inverter_writes[inverter.id] += inverter.count_register_writes
            inverter.count_register_writes = 0

        # Resolve the headline status across all inverters rather than leaving whichever inverter was
        # processed last to silently win.
        status = resolve_multi_inverter_status(status_per_inverter, status)
        status_extra = build_status_extra(status_extra_parts)

        # Set the charge/discharge status information
        # When inverters disagree, active export wins - stored capacity really is leaving a battery,
        # which is the state the user needs to be shown (#5125)
        if exporting_to_target:
            export_status = EXPORT_STATUS_TARGET
        elif exporting_freeze:
            export_status = EXPORT_STATUS_FREEZE
        else:
            export_status = EXPORT_STATUS_NONE
        # A Control SOC only charge is a charge for everything but the commands sent above
        self.set_charge_export_status(isCharging or soc_only_charging, isExporting, not (isCharging or soc_only_charging or isExporting), export_status=export_status)
        self.isCharging = isCharging or soc_only_charging
        self.isExporting = isExporting

        # append the status texts together
        status += status_hold_car + status_hold_iboost + status_freeze_export

        if in_alert > 0:
            status += " [Alert]"
        if in_manual_soc:
            status += " [Manual SoC]"
        if in_manual_soc_max:
            status += " [Manual SoC Max]"

        return status, status_extra

    def request_charge_window(self, requests, inverter, start_time=None, end_time=None):
        """
        Write the charge window the charge plan wants, or for an inverter that holds in a live one, keep it until the holds are known.

        Such an inverter (inv_hold_in_charge_window) has a car or iBoost hold's window in the same registers, and those holds
        are only worked out after the charge plan and the export. Writing the plan's window first would close or move the hold's
        window, and the hold put it back, on every cycle. Its window times are still updated here, as the export reads them.

        Args:
            requests (dict): inverter id -> (start, end) kept for later, (None, None) being no window
            inverter: the inverter to write
            start_time (datetime): window start, or None to turn the window off
            end_time (datetime): window end, or None to turn the window off
        """
        if inverter.inv_hold_in_charge_window:
            requests[inverter.id] = (start_time, end_time)
            if start_time is None:
                inverter.charge_start_time_minutes = inverter.charge_end_time_minutes = self.forecast_minutes
            else:
                inverter.charge_start_time_minutes, inverter.charge_end_time_minutes = compute_window_minutes(start_time, end_time, self.minutes_now)
        elif start_time is None:
            inverter.disable_charge_window()
        else:
            inverter.adjust_charge_window(start_time, end_time, self.minutes_now)

    def charge_window_for_hold(self, inverter, requested, running, extend):
        """
        The charge window to hold an inverter's battery in, open now (#6333).

        The charge plan's own window is used when it covers now, then the one the inverter is already running, so a hold does
        not move the start once it has begun. A car or iBoost hold can have neither, or outlast it, so its window is given an
        end on a CHARGE_WINDOW_HOLD_MINUTES boundary once less than CHARGE_WINDOW_HOLD_RENEW_MARGIN is left. The window never
        runs into a planned export: an inverter that shares one slot between the two would hold the export back.

        Args:
            inverter: the inverter to hold
            requested (tuple): (start, end) datetimes the charge plan asked for, (None, None) for no window, or None
            running (tuple): (start, end) minutes of the inverter's window as the cycle began
            extend (bool): the hold is for a car or iBoost, so it can go on past the end of the charge plan's window

        Returns:
            tuple: (start, end) datetimes
        """
        windows = [running]
        if requested and requested[0] is not None:
            windows.insert(0, compute_window_minutes(requested[0], requested[1], self.minutes_now))
        this_slot = self.minutes_now // CHARGE_WINDOW_HOLD_MINUTES * CHARGE_WINDOW_HOLD_MINUTES
        start, end = next(((start, end) for start, end in windows if start <= self.minutes_now < end), (this_slot, self.minutes_now))
        if extend and end - self.minutes_now < CHARGE_WINDOW_HOLD_RENEW_MARGIN:
            end = this_slot + 2 * CHARGE_WINDOW_HOLD_MINUTES
        if self.set_export_window:
            for window, limit in zip(self.export_window_best, self.export_limits_best):
                if window["start"] > self.minutes_now and export_mode_of(limit) == EXPORT_MODE_TARGET:
                    end = min(end, window["start"])
        if not inverter.inv_can_span_midnight:
            start = max(start, 0)
            end = min(end, (start // (24 * 60) + 1) * (24 * 60) - 1)
        # Registers hold clock times, so a window of a day or more would read as none at all
        start = max(start, end - (24 * 60 - 1))
        return self.midnight_utc + timedelta(minutes=start), self.midnight_utc + timedelta(minutes=end)

    def adjust_battery_target_multi(self, inverter, soc, is_charging, is_exporting, isFreezeCharge=False, check=False):
        """
        Adjust target SoC based on the current SoC of all the inverters accounting for their
        charge rates (export or discharge rates when exporting) and battery capacities. What an inverter
        has no room for is given to the others, see split_change_by_rate()
        """
        target_kwh = dp2(self.soc_max * (soc / 100.0))
        soc_percent = calc_percent_limit(self.soc_kw, self.soc_max)

        if isFreezeCharge:
            new_soc_percent = calc_percent_limit(max(inverter.soc_kw, inverter.reserve), inverter.soc_max)
            if not check:
                self.log("Inverter {} adjust target SoC for hold to {}% based on requested all inverter SoC {}%".format(inverter.id, dp0(new_soc_percent), soc))
        elif soc == 100.0:
            new_soc_percent = 100.0
            if not check:
                self.log("Inverter {} adjust target SoC for charge to {}% based on requested all inverter SoC {}%".format(inverter.id, dp0(new_soc_percent), soc))
        elif soc == 0.0:
            new_soc_percent = 0.0
            if not check:
                self.log("Inverter {} adjust target SoC for export to {}% based on requested all inverter SoC {}%".format(inverter.id, dp0(new_soc_percent), soc))
        else:
            add_kwh = target_kwh - self.soc_kw
            # Split the change by rate share so the inverters finish together, giving what one has no room for to the others.
            # The rate is the one each inverter will actually deliver at: the charge rate when charging, the export rate for a forced
            # export (inverter_limit_export, which is what the plan models and allocate_fleet_export_rates() allocates by) and the
            # discharge rate for any other discharge. This used the charge rate for all three, which misjudged any inverter whose
            # discharge or export rate differs from its charge rate, and gave an inverter limited to a rate of 0 a share of a
            # change it could not deliver.
            if add_kwh >= 0:
                rates = [inv.battery_rate_max_charge for inv in self.inverters]
            elif is_exporting:
                rates = [inv.battery_rate_max_export for inv in self.inverters]
            else:
                rates = [inv.battery_rate_max_discharge for inv in self.inverters]
            members = [(inv.soc_kw, inv.soc_max, inv.reserve, rate) for inv, rate in zip(self.inverters, rates)]
            new_soc_kwh = split_change_by_rate(add_kwh, members)[self.inverters.index(inverter)]
            new_soc_kwh = max(min(new_soc_kwh, inverter.soc_max), inverter.reserve)
            add_this = new_soc_kwh - inverter.soc_kw
            new_soc_percent = calc_percent_limit(new_soc_kwh, inverter.soc_max)
            if not check:
                self.log(
                    "Inverter {} adjust target SoC for charge to {}% ({}kWh/{}kWh {}kWh) based on going from {}% -> {}% total add is {}kWh and this battery needs to add {}kWh to get to {}kWh".format(
                        inverter.id, soc, dp2(target_kwh), dp2(self.soc_max), dp2(inverter.soc_max), soc_percent, dp0(new_soc_percent), dp2(add_kwh), dp2(add_this), dp2(new_soc_kwh)
                    )
                )
        if not check:
            inverter.adjust_battery_target(new_soc_percent, is_charging, is_exporting, isFreezeCharge=isFreezeCharge)
        return new_soc_percent

    def export_target_soc_percent(self):
        """
        Work out the SoC % to hand to the inverter as the export target

        Normally this is just the planned export limit. Where Predbat does not own a reserve register
        (set_reserve_enable off) the target is the only thing carrying the floor, so it is raised to the
        reserve. A planned limit of 0 means "empty it as far as you are allowed" - discharge_soc resolves
        that against the reserve when deciding how far to actually export, but an inverter whose service
        maps this target onto a device reserve would be told to drain the battery flat instead.

        Left alone when Predbat does own the reserve: adjust_reserve enforces the floor there and the two
        registers are independent, so raising the target would change behaviour for no benefit.

        Returns:
        - int: export target as a percentage of the battery
        """
        target = export_target_percent_or_zero(self.export_limits_best[0])
        if not self.set_reserve_enable:
            target = max(target, calc_percent_limit(max(self.reserve, self.best_soc_min), self.soc_max))
        return target

    def is_freeze_charge(self, charge_limit_kwh):
        """
        Check if a charge limit (in kWh) represents a freeze charge (i.e., equals reserve)
        Uses percentage comparison to avoid floating point rounding issues
        """
        return calc_percent_limit(charge_limit_kwh, self.soc_max) == self.reserve_percent

    def solis_read_only_component(self):
        """Find the native Solis controller only when it serves this executor's inverters and has control enabled.

        A monitor-only component (solis_control_enable: false) never wrote a schedule, so there is
        nothing to hand over and the inverters take the ordinary local reset instead.
        """
        if self.components and any(inverter.inverter_type == "SolisCloud" for inverter in self.inverters):
            solis = self.components.get_component("solis")
            if solis and solis.control_enable:
                return solis
        return None

    def reset_inverter(self):
        """
        Reset inverter to safe mode
        """
        solis = self.solis_read_only_component() if self.set_read_only and self.inverter_needs_reset_force == "set_read_only" else None
        if not self.set_read_only or (self.inverter_needs_reset_force in ["set_read_only"]):
            self.last_service_hash = {}
            # Don't reset in read only mode unless forced
            for inverter in self.inverters:
                if solis and inverter.inverter_type == "SolisCloud":
                    continue  # Local slot entities cannot confirm this asynchronous controller's cleanup.
                self.log("Reset inverter settings to safe mode (set_charge_window={} set_export_window={} force={})".format(self.set_charge_window, self.set_export_window, self.inverter_needs_reset_force))
                # execute_plan() calls this just before it applies the plan, which writes the charge window and both rates itself
                # while it controls the charge window. Leave them to it for an inverter holding in a live charge window: a settings
                # change otherwise closed the window and sent the full rates, then put the hold back, and the battery cycled in
                # between (#6333). A forced reset may be leaving control altogether, so it still writes them.
                keep_window_hold = inverter.charge_window_hold_active and self.set_charge_window and not self.inverter_needs_reset_force
                if keep_window_hold:
                    self.log("Inverter {} is holding in its charge window, so the plan that follows sets its window and rates".format(inverter.id))
                    self.isCharging = False
                elif self.set_charge_window or (self.inverter_needs_reset_force in ["set_read_only", "mode"]):
                    # Safe mode is not a hold, so a 0 A current hold must not survive into the rate write below. The
                    # adjust_battery_target(100) below releases both directions on GS anyway, through mimic_target_soc's ECO
                    # path; an export-only reset leaves the charge hold for end_current_hold_cycle() (#5972)
                    inverter.release_current_holds(["charge"])
                    inverter.adjust_charge_rate(inverter.battery_rate_max_charge * MINUTE_WATT)
                    inverter.disable_charge_window()
                    inverter.adjust_charge_immediate(0)
                    inverter.adjust_battery_target(100.0, False)
                    inverter.adjust_pause_mode()
                    inverter.set_explicit_mode(INVERTER_MODE_DEMAND)
                    self.isCharging = False
                if self.set_charge_window or self.set_export_window or (self.inverter_needs_reset_force in ["set_read_only", "mode"]):
                    inverter.adjust_reserve(0)
                if self.set_export_window or (self.inverter_needs_reset_force in ["set_read_only", "mode"]):
                    inverter.release_current_holds(["discharge"])
                    if not keep_window_hold:
                        inverter.adjust_discharge_rate(inverter.battery_rate_max_discharge * MINUTE_WATT)
                    inverter.adjust_force_export(False)
                    inverter.adjust_export_immediate(int(EXPORT_LIMIT_IDLE))
                    self.isExporting = False

        if solis and not solis.request_read_only_reset():
            self.record_status("Warn: Solis handover unconfirmed", solis.read_only_reset_error, had_errors=True)
        self.inverter_needs_reset = False
        self.inverter_needs_reset_force = ""

    def fetch_inverter_data(self, quick=False):
        """
        Fetch data about the inverters

        quick is the dashboard refresh from quick_inverter_data_update(), every
        INVERTER_QUICK_UPDATE_SECONDS. It reads live status only: no refresh_config() and no
        per-cycle inverter diagnostics (clock skew, soc_max, charge windows and settings). That is
        what the quick path did before the objects persisted, and it keeps check_clock_skew()'s
        auto-restart, the battery size tracking reads and the set_reserve_min write to once per
        plan cycle.

        Verbosity is deliberately tied to quick rather than to whether the Inverter objects were
        just created: those objects now persist, so tying it to creation would silence the
        diagnostics for the life of the process after the first cycle (#5126 review). That log is
        the primary triage evidence for "the plan is wrong" and inverter-write reports.
        """
        # Find the inverters
        self.num_inverters = int(self.get_arg("num_inverters", 1))
        self.charge_window = []
        self.export_window = []
        self.export_limits = []
        self.inverter_data_last_fetch = datetime.now()
        found_first = False

        # Accumulate inverter totals into locals; only write to self.* once the loop
        # is complete so the web server never observes a partial (mid-loop) sum.
        current_charge_limit_kwh = 0.0
        soc_kw = 0.0
        soc_max = 0.0
        reserve = 0.0
        reserve_current = 0.0
        battery_rate_max_charge = 0.0
        battery_rate_max_charge_dc = 0.0
        battery_rate_max_discharge = 0.0
        battery_rate_max_export = 0.0
        battery_rate_min = 0
        charge_rate_now = 0.0
        discharge_rate_now = 0.0
        pv_power = 0
        load_power = 0
        battery_power = 0
        battery_temperature = 0
        grid_power = 0
        inverter_limit = 0.0
        export_limit = 0.0
        inverter_support_feedin_first = True
        battery_export_permitted = True
        min_export_minutes = 5
        inverter_reserve_full_only_above_80 = False
        inverter_hold_blocks_solar = False

        # Create the inverters only when we don't already have the right number of them. The objects
        # persist across cycles: rebuilding them every cycle wiped any state they accumulated, which
        # is why the committed-schedule guard never suppressed a repeated commit (#4712).
        #
        # Nothing else needs to force a rebuild. refresh_config() below re-reads everything derived
        # from config, including inverter_type and every inv_* capability flag derived from it, and
        # re-creates the type-named dummy entities - so a component whose automatic_config() sets the
        # type after these objects were built (a deferred AlphaESS startup, say) is absorbed by the
        # refresh. An earlier version of this rebuilt on a same-count type change too, which threw
        # away the commit-once state for every inverter - forcing exactly the redundant commit and
        # button press this guard exists to prevent - to redo work the refresh had already done
        # (#5126 review).
        create = (not self.inverters) or (len(self.inverters) != self.num_inverters)
        if create:
            self.inverters = []

        # For each inverter get the details
        for id in range(self.num_inverters):
            if create:
                try:
                    inverter = Inverter(self, id, quiet=quick)
                except Exception as e:
                    self.log("Error: Failed to create inverter {}: {}, your configuration may be incorrect".format(id, e))
                    self.inverters = []
                    return False
                self.inverters.append(inverter)
            else:
                inverter = self.inverters[id]
                try:
                    if not quick:
                        inverter.refresh_config()
                except Exception as e:
                    # The objects are left intact, unlike the construction path above where the list
                    # is only half built. refresh_config() has transient ways to raise on a live
                    # system - an entity reading back None through int(), say - and discarding every
                    # inverter's commit-once state because one of them hiccuped forces the redundant
                    # commit and button press this guard exists to prevent, on hardware where that is
                    # a non-volatile write (#5126 review).
                    self.log("Error: Failed to refresh inverter {}: {}, your configuration may be incorrect".format(id, e))
                    return False
            inverter.update_status(self.minutes_now, quiet=quick)

            # As the inverters will run in lockstep, we will initially look at the programming of the first enabled one for the current window setting
            if not found_first:
                found_first = True
                self.charge_window = inverter.charge_window
                self.export_window = inverter.export_window
                self.export_limits = inverter.export_limits
                if not inverter.inv_support_charge_freeze:
                    # Force off unsupported feature
                    self.log("Note: Inverter does not support charge freeze - disabled")
                    self.set_charge_freeze = False
                if not inverter.inv_has_reserve_soc:
                    self.log("Note: Inverter does not support reserve - disabling reserve functions")
                    self.set_reserve_enable = False
                    self.set_reserve_hold = False
                    self.set_discharge_during_charge = True
            # Fleet-wide like the capability below, and for the same reason: the prediction models one
            # combined battery, so a single inverter that keeps charging from solar through a Freeze
            # Export means the plan's hold does not happen (#5082).
            if not inverter.inv_support_discharge_freeze:
                # Force off unsupported feature
                self.log("Note: Inverter {} does not support discharge freeze - disabled".format(inverter.id))
                self.set_export_freeze = False
                self.set_export_freeze_only = False
            # Unlike the first-inverter-only settings above this is a fleet-wide capability: the
            # prediction models one combined battery, so a single inverter that just disables
            # charging during Freeze Export means the fleet as a whole cannot recapture PV.
            if not inverter.inv_support_feedin_first:
                inverter_support_feedin_first = False
            # Fleet-wide too: one combined export window drives every inverter, so the slowest sets the minimum (GH#6434)
            min_export_minutes = max(min_export_minutes, inverter.inv_min_export_minutes)
            # One combined battery is modelled, so a single Powerwall that runs 81-96% holds as a sawtooth makes the
            # prediction cost the top-ups for the fleet (#6423) - the penalty only discourages such holds
            if inverter.inv_reserve_full_only_above_80:
                inverter_reserve_full_only_above_80 = True
            # Fleet-wide as well: an inverter that holds in a charge window with no charge rate is taken to store no solar
            # while it does, so one of them means the plan cannot count on a hold or freeze charge to store any (#6333)
            if inverter.inv_hold_in_charge_window:
                inverter_hold_blocks_solar = True
            # Fleet-wide for the same reason, applied after the loop
            if not inverter.inv_battery_export_permitted:
                self.log("Note: Inverter {} is not permitted to export battery energy - export windows disabled".format(inverter.id))
                battery_export_permitted = False
            current_charge_limit_kwh += dp2(inverter.current_charge_limit * inverter.soc_max / 100.0)
            soc_max += inverter.soc_max
            soc_kw += inverter.soc_kw
            reserve += inverter.reserve
            reserve_current += inverter.reserve_current
            battery_rate_max_charge += inverter.battery_rate_max_charge
            battery_rate_max_charge_dc += inverter.battery_rate_max_charge_dc
            battery_rate_max_discharge += inverter.battery_rate_max_discharge
            battery_rate_max_export += inverter.battery_rate_max_export
            charge_rate_now += inverter.charge_rate_now
            discharge_rate_now += inverter.discharge_rate_now
            battery_rate_min += inverter.battery_rate_min
            inverter_limit += inverter.inverter_limit
            export_limit += inverter.export_limit
            pv_power += inverter.pv_power
            load_power += inverter.load_power
            battery_power += inverter.battery_power
            grid_power += inverter.grid_power
            battery_temperature += inverter.battery_temperature

        # Atomically publish all accumulated totals so the web server never reads partial sums
        self.current_charge_limit_kwh = current_charge_limit_kwh
        self.soc_max = dp3(soc_max)
        self.soc_kw = dp3(soc_kw)
        self.reserve = dp3(reserve)
        self.reserve_current = dp3(reserve_current)
        self.battery_rate_max_charge = battery_rate_max_charge
        self.battery_rate_max_charge_dc = battery_rate_max_charge_dc
        self.battery_rate_max_discharge = battery_rate_max_discharge
        self.battery_rate_max_export = battery_rate_max_export
        self.battery_rate_min = battery_rate_min
        self.charge_rate_now = charge_rate_now
        self.discharge_rate_now = discharge_rate_now
        self.inverter_limit = inverter_limit
        self.export_limit = export_limit
        self.pv_power = pv_power
        self.load_power = load_power
        self.battery_power = battery_power
        self.grid_power = grid_power
        self.battery_temperature = int(dp0(battery_temperature / self.num_inverters))
        self.current_charge_limit = calc_percent_limit(self.current_charge_limit_kwh, self.soc_max)
        self.inverter_support_feedin_first = inverter_support_feedin_first
        # Rounded up to the 5 minute step the export search moves in
        self.min_export_minutes = int((min_export_minutes + 4) // 5 * 5)
        self.inverter_reserve_full_only_above_80 = inverter_reserve_full_only_above_80
        self.inverter_hold_blocks_solar = inverter_hold_blocks_solar
        # A site barred from exporting battery energy gets no export windows. Only those are skipped, not the
        # battery: it still covers the house load and spare solar is still exported, so the rest of the model
        # stays true (GH#5710). set_export_window stays on so a window already on the inverter is switched off.
        # A change either way replans this cycle, as a reused or restored plan was made under the other answer.
        if battery_export_permitted != self.battery_export_permitted:
            self.plan_valid = False
        self.battery_export_permitted = battery_export_permitted
        if not battery_export_permitted:
            self.calculate_best_export = False

        # Additional PVs without inverters
        pv_power_sensors = self.get_arg("pv_power", [], indirect=False)
        if pv_power_sensors and isinstance(pv_power_sensors, list):
            for idx in range(0, len(pv_power_sensors)):
                if idx >= self.num_inverters:
                    pv_power = self.get_arg("pv_power", default=0.0, index=idx, required_unit="W")
                    try:
                        self.pv_power += pv_power
                    except (TypeError, ValueError):
                        self.log("Warn: Invalid PV power value for sensor {}".format(pv_power_sensors[idx]))

        self.update_car_charging_power()

        self.soc_percent = calc_percent_limit(self.soc_kw, self.soc_max)
        self.reserve_percent = calc_percent_limit(self.reserve, self.soc_max)
        self.reserve_current_percent = calc_percent_limit(self.reserve_current, self.soc_max)

        if self.debug_enable:
            self.log(
                "Found {} inverters totals: min reserve {}%, current reserve {}%, soc_max {}%, SoC {}%, charge rate {}kW, discharge rate {}kW, battery_rate_min {}W, AC limit {}kW, export limit {}kW, loss charge {}%, loss discharge {}%, inverter loss {}%".format(
                    len(self.inverters),
                    self.reserve,
                    self.reserve_current,
                    self.soc_max,
                    self.soc_kw,
                    self.charge_rate_now * MINUTE_WATT,
                    self.discharge_rate_now * MINUTE_WATT,
                    self.battery_rate_min * MINUTE_WATT,
                    dp3(self.inverter_limit * MINUTE_WATT),
                    dp3(self.export_limit * MINUTE_WATT),
                    100 - int(self.battery_loss * 100),
                    100 - int(self.battery_loss_discharge * 100),
                    100 - int(self.inverter_loss * 100),
                )
            )

        # The rate grids read the whole fleet's history (the plan models it as one battery), so they are updated once every
        # inverter exists and is refreshed - on a fresh start the others are only created after inverter 0 - and after the
        # totals above, which size the manual grid. With battery_rate_grid_auto off they only gather evidence.
        if self.inverters:
            self.battery_rate_grid_update(self.inverters[0], False)
            self.battery_rate_grid_update(self.inverters[0], True)
            self.publish_battery_rate_grid_sensors()

        # Work out current charge limits and publish charge limit base
        self.charge_limit = [self.current_charge_limit * self.soc_max / 100.0 for i in range(len(self.charge_window))]
        self.publish_charge_limit(self.charge_limit, self.charge_window, best=False)
        self.publish_inverter_data()
        self.publish_inverter_config()
        self.observe_control_failures()
        self.power_flow_updated_at = datetime.now().timestamp()
        return True

    def is_template_mode(self):
        """
        True while the apps.yaml template is unedited ('Template: True'), so the plan must not run
        """
        return self.get_arg("template", False)

    def quick_inverter_data_update(self):
        """
        Quick update of inverter data for dashboard
        """
        # While template mode is set update_pred() early-returns before fetch_config_options(), so
        # the attributes update_status() reads (e.g. inverter_clock_skew_discharge_start) were
        # never created - running it would AttributeError every cycle, and for inverters without
        # has_charge_enable_time it would reach write_and_poll_switch("scheduled_charge_enable")
        # and write the real device with no plan in place (#4965)
        if self.is_template_mode():
            # fetch_inverter_data() and the plan run never stamp this in template mode, so without
            # a stamp here the quick-update throttle would pass on every tick of
            # update_time_loop instead of once per INVERTER_QUICK_UPDATE_SECONDS
            self.inverter_data_last_fetch = datetime.now()
            return False
        if self.inverters is None:
            return False
        # Its own control-ledger cycle. This runs every INVERTER_QUICK_UPDATE_SECONDS and reaches update_status(), which
        # writes scheduled_charge_enable through write_and_poll_switch - so it both observes and
        # confirms. Without advancing the cycle, every observation here was unconditionally STALE
        # (cycle <= confirmed_cycle) and its confirmations collided with the plan run's. Every
        # entry point that can observe or confirm gets its own cycle.
        if self.control_ledger is not None:
            self.control_ledger.begin_cycle()
        if self.fetch_inverter_data(quick=True):
            self.publish_inverter_data()
            self.rebalance_inverter_rates()
            return True
        return False

    def rebalance_inverter_rates(self):
        """
        Re-derive the balance skew against fresh SoC and re-apply the executor's intent.

        The second caller of the single write path. execute_plan() owns the intent; this only
        adjusts a COPY of it, so the poll can never invent a rate the executor did not ask for and
        successive polls cannot compound their own skew on top of each other.

        Does nothing until execute_plan() has run at least once, so a poll that beats the first
        plan run cannot write anything.
        """
        if not self.inverter_rate_intent:
            return
        if not self.balance_inverters_enable or self.set_read_only:
            return

        # A poll can land between an inverter entering calibration and the next plan run, with the
        # previous plan's intent still stored. balance_inverters() declines to act on a calibrating
        # fleet, but applying the stale intent would still write planned rates over the full-rate
        # calibration settings - every 60s until execute_plan next clears it. Drop it here instead.
        if any(inverter.in_calibration for inverter in self.inverters):
            self.log("Balance: an inverter is calibrating, discarding the stored rate intent")
            self.inverter_rate_intent = {}
            return
        intent = {inverter_id: dict(value) for inverter_id, value in self.inverter_rate_intent.items()}

        # The stored intent carries explicit watt targets from the last plan run, but the limits
        # were just re-read - some configurations source inverter_limit_charge/_discharge from
        # live BMS sensors, so a ceiling can drop between plan runs. Clamp before balancing, or
        # the poll re-applies an above-ceiling rate and the capacity guard overestimates what the
        # fleet can deliver on top of it.
        for inverter in self.inverters:
            entry = intent.get(inverter.id)
            if not entry:
                continue
            if entry.get("charge_rate") is not None:
                entry["charge_rate"] = min(entry["charge_rate"], inverter.battery_rate_max_charge * MINUTE_WATT)
            if entry.get("discharge_rate") is not None:
                entry["discharge_rate"] = min(entry["discharge_rate"], inverter.battery_rate_max_discharge * MINUTE_WATT)

        self.balance_inverter_rates(intent)
        self.apply_rate_intent(intent)

    def update_car_charging_power(self):
        """
        Read the live car charging power (W) from the optional car_charging_power sensors

        This is a monitoring input only - the plan still models car charging from
        car_charging_energy - so it is kept apart from the inverter totals above. Several
        chargers can be listed and are summed, as car_charging_energy allows. A charger that
        is configured but reading zero is not the same as no charger at all, so whether the
        key is set at all is recorded separately: that is what decides if the car appears on
        the power flow diagram and is published as a sensor.
        """
        sensors = self.get_arg("car_charging_power", None, indirect=False)
        if not isinstance(sensors, list):
            sensors = [sensors] if sensors else []

        # The apps.yaml templates ship this as a regular expression matching the common chargers.
        # auto_config(final=True) deletes the key when nothing matched, but until it has run the
        # literal "re:" string is still here - treat it as unconfigured so a household with no
        # charger never gets a car drawn on the power flow diagram.
        # Each sensor keeps its position in the list, which is the index its car_charging_power_invert entry is read at.
        sensors = [(index, sensor) for index, sensor in enumerate(sensors) if sensor and not (isinstance(sensor, str) and sensor.startswith("re:"))]

        if not sensors:
            self.car_charging_power_configured = False
            self.car_charging_power = 0
            return

        # car_charging_power_invert is one true/false for every charger, or a list matching
        # car_charging_power by position. Read once and looked up here rather than with
        # get_arg(index=...), which warns every cycle about a single value read at a later index
        # and about a list shorter than the sensor list; a missing entry means not inverted.
        invert_setting = self.get_arg("car_charging_power_invert", False, indirect=False)

        car_charging_power = 0.0
        negative_sensors = []
        for index, sensor in sensors:
            # Resolved one entity at a time rather than by index, as auto_config() leaves a None
            # in place of a list entry whose regular expression found nothing and an index-based
            # read would then stop at the hole instead of the chargers after it.
            #
            # No numeric default is passed, and the conversion happens here, because get_arg would
            # report a charger sitting at 'unavailable' with nothing plugged in as an error and
            # leave the whole run flagged with errors - which is normal for a charger, not a fault.
            value = self.resolve_arg("car_charging_power", sensor, default=None, required_unit="W")
            try:
                value = float(value)
            except (ValueError, TypeError):
                continue
            # Predbat's convention is positive while the car charges, as its own charger
            # integrations report. Some sensors use the battery convention instead (negative while
            # charging, #6587); car_charging_power_invert flips those, as battery_power_invert and
            # grid_power_invert do for the inverter sensors.
            if isinstance(invert_setting, list):
                invert = invert_setting[index] if index < len(invert_setting) else False
            else:
                invert = invert_setting
            invert = self.get_arg_bool(invert)
            reading = value
            if invert:
                value = -value
            # Every consumer would read a negative value differently: the new power flow card
            # clamps it to idle, the Overview card shows its magnitude and the House figure grows
            # by it. Clamp each charger at zero here, so all of them agree and a wrongly-signed
            # charger cannot cancel out another one, and warn so the sensor gets fixed. Discharging
            # a car into the house (V2H) is not modelled; it would need its own setting.
            # Warned once per sensor rather than every cycle. A wrongly-signed sensor still reads 0
            # whenever the car is idle, so only a genuine positive charging reading re-arms it -
            # proof the sensor has been fixed - and a fixed sensor that later breaks is reported again.
            if value <= -CAR_CHARGING_POWER_NEGATIVE_W:
                if sensor not in self.car_charging_power_negative_warned:
                    # The sensor's own reading, as the user will see it in Home Assistant, and which way the setting is now
                    negative_sensors.append("{} (reads {} W, car_charging_power_invert is {})".format(sensor, dp0(reading), "true" if invert else "false"))
                    self.car_charging_power_negative_warned.add(sensor)
            elif value >= CAR_CHARGING_POWER_NEGATIVE_W:
                self.car_charging_power_negative_warned.discard(sensor)
            car_charging_power += max(0.0, value)

        if negative_sensors:
            self.log(
                "Warn: car_charging_power reads negative for {}. Predbat expects the charger power to be positive while the car is charging, so the negative reading is treated as zero; set car_charging_power_invert in apps.yaml the other way for that charger".format(
                    ", ".join(negative_sensors)
                )
            )

        # Published together, after every sensor has been read, so the web server - which runs in
        # its own thread and reads the pair independently - can never see a car declared but its
        # power still left over from the previous cycle. Same reason fetch_inverter_data publishes
        # its accumulated totals in one go rather than as it sums them.
        self.car_charging_power = car_charging_power
        self.car_charging_power_configured = True

    def publish_inverter_data(self):
        """
        Publish inverter data to dashboard
        """
        self.dashboard_item(
            self.prefix + ".pv_power",
            state=dp3(self.pv_power / 1000.0),
            attributes={
                "friendly_name": "Current PV Power",
                "state_class": "measurement",
                "unit_of_measurement": "kW",
                "device_class": "power",
                "icon": "mdi:battery",
            },
        )
        self.dashboard_item(
            self.prefix + ".grid_power",
            state=dp3(self.grid_power / 1000.0),
            attributes={
                "friendly_name": "Current Grid Power",
                "state_class": "measurement",
                "unit_of_measurement": "kW",
                "device_class": "power",
                "icon": "mdi:battery",
            },
        )
        self.dashboard_item(
            self.prefix + ".load_power",
            state=dp3(self.load_power / 1000.0),
            attributes={
                "friendly_name": "Current Load Power",
                "state_class": "measurement",
                "unit_of_measurement": "kW",
                "device_class": "power",
                "icon": "mdi:battery",
            },
        )
        self.dashboard_item(
            self.prefix + ".battery_power",
            state=dp3(self.battery_power / 1000.0),
            attributes={
                "friendly_name": "Current Battery Power",
                "state_class": "measurement",
                "unit_of_measurement": "kW",
                "device_class": "power",
                "icon": "mdi:battery",
            },
        )
        if self.car_charging_power_configured:
            # Only published when a charger sensor is actually configured - a sensor pinned at
            # zero for everyone else is noise, and its absence is how upstream consumers tell
            # "no car charger" from "car charger idle"
            self.dashboard_item(
                self.prefix + ".car_charging_power",
                state=dp3(self.car_charging_power / 1000.0),
                attributes={
                    "friendly_name": "Current Car Charging Power",
                    "state_class": "measurement",
                    "unit_of_measurement": "kW",
                    "device_class": "power",
                    "icon": "mdi:ev-station",
                },
            )

        # Power a load could take now without importing or draining the battery.
        #
        # The car's own draw is added back so the sensor keeps reading what is available for it
        # rather than collapsing once the charger starts. Only when the charger is inside the CT
        # clamp: outside it the grid reading never saw the car, so adding it would invent a surplus
        # equal to the charger draw. prediction.py branches on the same flag.
        car_add_back = self.car_charging_power if self.car_energy_reported_load else 0.0

        # Subtracting battery discharge keeps battery power from being reported as solar. Battery
        # charging is not added back, so a charging battery takes the surplus first.
        solar_surplus = max(0.0, self.grid_power + car_add_back - max(0.0, self.battery_power))

        # Nothing can be spare that was never generated. A grid sensor wired positive-on-import
        # without grid_power_invert would otherwise make the surplus track the import, and this
        # sensor switches real load on.
        solar_surplus = min(solar_surplus, max(0.0, self.pv_power))
        self.dashboard_item(
            self.prefix + ".solar_surplus_power",
            state=dp3(solar_surplus / 1000.0),
            attributes={
                "friendly_name": "Current solar surplus power",
                "state_class": "measurement",
                "unit_of_measurement": "kW",
                "device_class": "power",
                "icon": "mdi:solar-power",
                "grid_power": dp3(self.grid_power / 1000.0),
                "battery_power": dp3(self.battery_power / 1000.0),
                "pv_power": dp3(self.pv_power / 1000.0),
                "car_charging_power": dp3(self.car_charging_power / 1000.0),
                "car_charging_power_configured": self.car_charging_power_configured,
                "car_charging_power_included": bool(self.car_energy_reported_load),
            },
        )

    def publish_inverter_config(self):
        """
        Publish the static configuration the prediction runs from, aggregated over all the inverters

        These come from apps.yaml or are read back off the inverters, so unlike the settings in
        CONFIG_ITEMS they have no entity of their own. Power values are held internally in kW per
        minute and are converted to kW here to match the other power sensors.
        """
        self.dashboard_item(
            "sensor." + self.prefix + "_inverter_config",
            state=dp3(self.inverter_limit * MINUTE_WATT / 1000.0),
            attributes={
                "friendly_name": "Predbat Inverter Config",
                "state_class": "measurement",
                "unit_of_measurement": "kW",
                "device_class": "power",
                "icon": "mdi:transmission-tower",
                "inverter_limit": dp3(self.inverter_limit * MINUTE_WATT / 1000.0),
                "export_limit": dp3(self.export_limit * MINUTE_WATT / 1000.0),
                "pv_ac_limit": dp3(self.pv_ac_limit * MINUTE_WATT / 1000.0),
                "site_import_limit": dp3(self.site_import_limit * MINUTE_WATT / 1000.0),
                "battery_rate_max_charge": dp3(self.battery_rate_max_charge * MINUTE_WATT / 1000.0),
                "battery_rate_max_charge_dc": dp3(self.battery_rate_max_charge_dc * MINUTE_WATT / 1000.0),
                "battery_rate_max_discharge": dp3(self.battery_rate_max_discharge * MINUTE_WATT / 1000.0),
                "battery_rate_max_export": dp3(self.battery_rate_max_export * MINUTE_WATT / 1000.0),
                "battery_rate_min": dp3(self.battery_rate_min * MINUTE_WATT / 1000.0),
                "soc_max": dp3(self.soc_max),
                "reserve": dp3(self.reserve),
                "num_inverters": self.num_inverters,
                "num_cars": self.num_cars,
                "inverter_can_charge_during_export": self.inverter_can_charge_during_export,
                "inverter_support_feedin_first": self.inverter_support_feedin_first,
                "metric_standing_charge": dp2(self.metric_standing_charge),
                "forecast_minutes": self.forecast_minutes,
                "plan_interval_minutes": self.plan_interval_minutes,
            },
        )
