# -----------------------------------------------------------------------------
# Predbat Home Battery System
# Copyright Trefor Southwell 2026 - All Rights Reserved
# This application maybe used for personal use only and not for commercial use
# -----------------------------------------------------------------------------
# fmt off
# pylint: disable=consider-using-f-string
# pylint: disable=line-too-long
# pylint: disable=attribute-defined-outside-init


"""Output and sensor publishing module.

Publishes prediction results, plans, rates, status, and metrics as Home
Assistant entities. Generates HTML plan visualisations, car charging
schedules, rate window sensors, and financial metric summaries.
"""

import math
import copy
from html import escape as escape_html
from datetime import datetime, timedelta, timezone
from predbat import THIS_VERSION_DISPLAY
from const import (
    PV_COLOR_CURTAILED,
    CURTAIL_MODE_OFF,
    CURTAIL_MODE_SOLAR_OFF,
    CURTAIL_EXPORT_OFF,
    CURTAIL_EXPORT_FILLING,
    CURTAIL_EXPORT_BLOCK,
    CURTAIL_SOLAR_OFF,
    CURTAIL_SOLAR_HEADROOM,
    CURTAIL_SOLAR_OFF_FULL,
    FORCE_HOLD_LEAD_MINUTES,
    TIME_FORMAT,
    PREDICT_STEP,
    RUN_EVERY,
    EXPORT_LIMIT_IDLE,
    MINUTE_WATT,
    FULL_EXPORT_POWER,
    EXPORT_MODE_TARGET,
    EXPORT_MODE_FREEZE,
    EXPORT_MODE_IDLE,
    CHARGE_STATE_PRECEDENCE,
    EXPORT_STATE_PRECEDENCE,
    COMPONENT_ERROR_STATUS_PREFIX,
    COMPONENT_ERROR_STATUS_SUFFIX,
    RUN_STATE_NAMES,
    STATUS_STATE_MAX_LENGTH,
    EXPORT_STATUS_NONE,
)
from battery_rate_grid import rate_grid_curve
from utils import (
    curtailed_pv_slot,
    local_day_end_minute,
    start_of_local_day,
    dp0,
    dp1,
    dp2,
    dp3,
    calc_percent_limit,
    minute_data,
    minute_data_state,
    find_charge_rate,
    export_mode_of,
    export_target_of,
    export_power_of,
    export_limit_sort_key,
    pack_export_limit,
    export_limit_from_stored,
    minutes_to_time,
    str2time,
)
from prediction import Prediction
from billing import attach_billing, billing_entity_id, parse_axle_events, parse_saving_events, saving_session_events, BILLING_DAYS, BILLING_EVENT_LABELS, BILLING_SLOT_FORMAT

# Per-slot plan "why" reason templates. Keyed by a stable reason code, each template is
# rendered client-side (web_helper.py) by substituting {placeholder} names against the row's
# own "reasons" params - published once here rather than duplicating the rendered sentence on
# every row (per maintainer review on PR #4311).
REASON_TEMPLATES = {
    "demand_rising": "Demand — battery level is expected to rise from solar generation; no charging or exporting is scheduled this slot.",
    "demand_falling": "Demand — the battery is expected to discharge to cover house load; no charging or exporting is scheduled this slot.",
    "demand_steady": "Demand — battery level is expected to stay steady; no charging or exporting is scheduled this slot.",
    "hold_for_car": "Hold for car — for at least half of this slot the battery is prevented from discharging while the car charges; house load beyond what solar covers then comes from the grid.",
    # First half of a split slot held for a car - worded like the demand_before_export_* codes below
    "hold_for_car_before_export": "Until {split_time}, the battery is prevented from discharging while the car charges.",
    # Used for the first half of a split slot where the export window only starts partway through -
    # deliberately worded without the "nothing is scheduled this slot" clause of the plain demand
    # reasons above, which would contradict the export reason sitting alongside it in the same slot.
    "demand_before_export_rising": "Until {split_time}, the battery level is expected to rise from solar generation.",
    "demand_before_export_falling": "Until {split_time}, the battery is expected to discharge to cover house demand.",
    "demand_before_export_steady": "Until {split_time}, the battery level is expected to stay steady.",
    "freeze_charge": "Freeze charging — the battery holds at the current level rather than charging further this slot (import rate {rate}p/kWh vs. the calculated {threshold}p/kWh threshold).",
    "hold_charge_at_target": "Holding — the battery is already predicted to be at or above the {target_percent}% target for this window without charging further.",
    "charge_low_rate": "Charging up to {target_percent}% at {rate_kw}kW at the import rate for this slot of ({rate}p/kWh).",
    # Curtailment at a negative price (curtail_on_negative_export_price, live plan only), listed before the battery reason
    "curtail_export_block": "Export curtailed — the export rate is negative ({curtail_rate}p/kWh), so export is held at zero and solar beyond the house and battery is curtailed.",
    "curtail_export_filling": "Negative export rate ({curtail_rate}p/kWh) — solar still reaches the grid while the battery fills, then export is curtailed.",
    "curtail_solar_off_full": "Solar off — at a negative price ({curtail_rate}p/kWh) generating costs more than it is worth this slot.",
    "curtail_solar_headroom": "Solar limited to {pv_limit_kw}kW, the battery's spare DC charge rate, while the grid charges it at a negative import rate ({curtail_rate}p/kWh).",
    # freeze_export while the plan curtails export: the surplus is not going to the grid, so leave that part out
    "freeze_export_curtailed": "Freezing export — the battery holds rather than discharging to the grid this slot.",
    "freeze_export": "Freezing export — solar surplus passes straight to the grid, but it's not worth discharging the battery to sell more this slot.",
    "hold_export_unreachable": "Export window active but not triggered — the battery isn't predicted to reach the {target_percent}% level needed to export this slot.",
    "export_high_rate": "Exporting down to {target_percent}% at {rate_kw}kW at the export rate of ({rate}p/kWh) using stored energy back to the grid.",
    "export_high_rate_limited": "Exporting down to {target_percent}%, discharging at up to {rate_kw}kW (grid export limited to {export_limit_kw}kW) at the export rate of ({rate}p/kWh) using stored energy back to the grid.",
    "manual_override_charge": "You manually set this slot to charge.",
    "manual_override_freeze_charge": "You manually set this slot to freeze charging.",
    "manual_override_export": "You manually set this slot to export.",
    "manual_override_freeze_export": "You manually set this slot to freeze exporting.",
    "manual_override_demand": "You manually set this slot to demand mode.",
    "mixed_slot_states": "This slot did not hold one state throughout - Predbat was in: {states}. The cell shows the most significant of them.",
    "status_warning": "Predbat reported a problem during this slot: {warnings}",
}

# The plan is scored against the expected forecast and its PV10 and PV90 alternatives, but the table shows only
# the expected one (#5871). A row carries the other scenarios' values as positional lists in this order, with the
# order and the scenario names published once per plan rather than repeated on every row.
PLAN_SCENARIO_FIELDS = ["soc_percent", "pv_forecast", "load_forecast", "cost_change", "total_cost"]
# PV10 is the low solar, high use case and PV90 the high solar, low use one
PLAN_SCENARIO_NAMES = {"10": "Pessimistic", "90": "Optimistic"}


def event_slot_contains_minute(slot, minute, midnight_utc, start_key="start", end_key="end"):
    """Return whether an event slot contains an absolute plan minute."""
    start = slot.get(start_key)
    end = slot.get(end_key)
    if not start or not end:
        return False
    try:
        start_minute = minutes_to_time(str2time(start), midnight_utc)
        end_minute = minutes_to_time(str2time(end), midnight_utc)
    except (TypeError, ValueError):
        return False
    return start_minute <= minute < end_minute


def plan_rate_event_type(base, minute):
    """Return the programme that produced a plan row's generic ``saving`` rate tag."""
    matching_free_slots = [slot for slot in base.octopus_free_slots if event_slot_contains_minute(slot, minute, base.midnight_utc)]
    if any(slot.get("event_type") == "WEEKEND_HAPPY_HOUR" for slot in matching_free_slots):
        return "octopus_happy_hour"
    if any(slot.get("event_type") == "FREE_ELECTRICITY" for slot in matching_free_slots):
        return "octopus_free_electricity"
    if any("POWER_UP" in str(slot.get("event_type", "")).upper() or slot.get("event_type") == "TURN_UP" for slot in matching_free_slots):
        return "octopus_power_up"
    if matching_free_slots:
        return "octopus_free_electricity"
    for slot in base.octopus_saving_slots:
        active_undated_slot = slot.get("state") and not slot.get("start") and not slot.get("end") and (base.minutes_now // 30) * 30 <= minute < (base.minutes_now // 30) * 30 + 30
        if active_undated_slot or event_slot_contains_minute(slot, minute, base.midnight_utc):
            return "octopus_power_down"
    for slot in base.axle_sessions:
        if event_slot_contains_minute(slot, minute, base.midnight_utc, "start_time", "end_time"):
            return "axle_{}".format(slot.get("import_export", "event"))
    return "energy_event"


def yesterday_slot_is_exporting(slot_status):
    """True when a historical ``predbat.status`` string (already lower-cased) represents export
    activity for the "yesterday" plan reconstruction in ``calculate_yesterday()``.

    Includes "cross-charging" explicitly - it genuinely straddles both sides of the fleet at once,
    but as a string it contains "charging" and not "exporting", so a plain substring check on
    "exporting" alone would silently drop the export half of a real cross-charging slot.
    """
    return "exporting" in slot_status or "cross-charging" in slot_status


def split_status_warning(status):
    """Split a historical ``predbat.status`` string into the charge/export state it records and the
    warning or error it carries, for the "yesterday" plan reconstruction in ``calculate_yesterday()``.

    Returns ``(state, warning)``, either of which may be empty.

    A run that raises a warning records its state after it in square brackets -
    ``"Warn: ... [Exporting]"`` - so the status still starts with the warning for anything that
    checks for one. A bare warning or error, with no state after it, is from a run that executed
    nothing, or from history recorded before the state was kept, and says nothing about the
    charge/export state: it maps to an empty state that matches neither side. The reconstruction
    classifies states by substring, so reading one as a state rebuilt a day of force exports as
    charge holds, from a warning about "car_charging_soc". The component-error summary is the one
    bare error that carries the run's state inside it, and is unwrapped to that.
    """
    lowered = status.lower()
    component_prefix = COMPONENT_ERROR_STATUS_PREFIX.lower()
    component_suffix = COMPONENT_ERROR_STATUS_SUFFIX.lower()
    if lowered.startswith(component_prefix) and component_suffix in lowered:
        return status[len(component_prefix) : lowered.index(component_suffix)].strip(), status
    # Predheat words its warnings "Warn - ..." rather than "Warn: ...", so both forms are recognised
    if lowered.startswith("warn:") or lowered.startswith("warn -") or lowered.startswith("error:"):
        open_index = run_state_suffix_index(status)
        if open_index is None:
            return "", status
        return status[open_index + 1 : -1], status[:open_index].rstrip()
    return status, ""


def run_state_suffix_index(status):
    """Find the run's state recorded after a warning - the ``[Exporting]`` of ``"Warn: ... [Exporting]"``.

    Returns the index of the suffix's opening bracket, or None when the status does not end in one.

    The bracket is matched by balance from the end, as a state carries brackets of its own
    (``"Demand [Freeze exporting]"``, ``"Charging [Alert]"``), and is only taken as a state when its
    contents start with one of RUN_STATE_NAMES followed by nothing or a qualifier: a warning that
    interpolates a list or an entity can end in brackets that are not a state at all.
    """
    if not status.endswith("]"):
        return None
    depth = 0
    open_index = None
    for index in range(len(status) - 1, -1, -1):
        if status[index] == "]":
            depth += 1
        elif status[index] == "[":
            depth -= 1
            if depth == 0:
                open_index = index
                break
    if not open_index or status[open_index - 1] != " ":
        return None
    run_state = status[open_index + 1 : -1]
    for name in RUN_STATE_NAMES:
        if run_state == name or run_state.startswith((name + ",", name + " [", name + " (")):
            return open_index
    return None


def status_with_run_state(warning, run_state):
    """The status sensor state for a run that raised ``warning``: the warning, then the run's state in
    square brackets, within the length Home Assistant accepts.

    The state is at the end, so clamping the whole string would cut it off first - on exactly the long
    warnings, such as the window warnings that list every inverter component (#4990). The warning is
    shortened instead, so the History view can always read the state back.
    """
    suffix = " [{}]".format(run_state)
    return warning[: max(0, STATUS_STATE_MAX_LENGTH - len(suffix))] + suffix


def more_active_slot_status(current, candidate, precedence):
    """Pick the more significant of two ``predbat.status`` strings, used to break a tie in
    ``dominant_slot_status()`` below.

    ``precedence`` is one of the most-active-first lists in const.py, matched case-insensitively and
    exactly - "freeze exporting" contains "exporting", so a substring test would rank every export
    sub-state as a full export. "Cross-charging" appears in neither list yet counts on both sides
    (see ``yesterday_slot_is_exporting``); it ranks above everything, because a fleet charging and
    discharging at once is the state a reader most needs to see. Anything else - Demand, Read-Only,
    a Hold-for-car annotation - ranks last, and an incumbent is kept on a tie so the *first* of two
    equal states wins rather than the last.
    """
    if not current:
        return candidate

    def rank(status):
        if status == "cross-charging":
            return -1
        for index, entry in enumerate(precedence):
            if status == entry.lower():
                return index
        return len(precedence)

    return candidate if rank(candidate) < rank(current) else current


def dominant_slot_status(minute_counts, precedence):
    """Pick the ``predbat.status`` that held the most minutes of a history slot, from a
    ``{status: minutes}`` tally.

    ``calculate_yesterday()`` renders each 30-minute slot as a single charge or export state, but a
    slot can legitimately contain more than one - a force export that hits its target part way
    through drops to freeze export, and a manual override can change the state at any minute. The
    reconstruction used to assign unconditionally as it scanned, so whichever state ran *last* won
    and an earlier one that actually held the slot vanished: #4840's force export from 17:05-17:17
    was erased by the freeze export that followed it at 17:18, and the History view showed no export
    at all. The cell should instead show whichever state genuinely dominated the slot's minutes.

    A tie - most often an exact even split - is broken with ``more_active_slot_status``, which also
    carries the cross-charging special case.
    """
    if not minute_counts:
        return ""

    most_minutes = max(minute_counts.values())
    dominant = ""
    for status, minutes in minute_counts.items():
        if minutes == most_minutes:
            dominant = more_active_slot_status(dominant, status, precedence)
    return dominant


# How long after building no older days the History view tries again
HISTORY_DAYS_RETRY_MINUTES = 180
# The longest local day, at a clock change: older History days are rebuilt once in each
HISTORY_DAY_MINUTES = 25 * 60
# The event entities whose recorded on/off history marks the History view's rows, and the event tag each records
HISTORY_EVENT_ENTITIES = (("octopus_saving_session", "saving"), ("octopus_free_electricity", "free"), ("axle_session", "axle"))
# The rate tags that are a user's override: a manual rate (manual) or an apps.yaml rates_import/export_override (user, increment)
RATE_OVERRIDE_TAGS = ("manual", "user", "increment")

# Plan state build_history_days() winds back to each older day and puts back afterwards
HISTORY_DAY_FAKED_STATE = (
    "minutes_now",
    "midnight_utc",
    "forecast_minutes",
    "rate_import",
    "rate_export",
    "rate_import_replicated",
    "rate_export_replicated",
    "alert_active_keep",
    "cost_today_sofar",
    "import_today_now",
    "export_today_now",
    "carbon_today_sofar",
    "pv_today_now",
    "load_minutes_now",
    "car_charging_hold",
    "iboost_energy_subtract",
    "load_exclude_subtract",
    "iboost_enable",
    "plan_debug",
    "carbon_enable",
    "predict_soc_best",
    "predict_soc",
    "predict_metric_best",
    "predict_clipped_best",
    "predict_export_best",
    "predict_battery_power_best",
    "predict_grid_power_best",
    "predict_iboost_best",
    "predict_carbon_best",
)


class Output:
    """Output and sensor publishing mixin.

    Publishes prediction results, plans, rates, status, and metrics as
    Home Assistant entities. Generates HTML plan visualisations, car
    charging schedules, and financial metric summaries.
    """

    def publish_car_plan(self, after_plan=False):
        """
        Publish the car charging plan

        after_plan is True for the publish straight after planning, False for the one at fetch, before it.
        """
        postfix = ""
        # Always derived fresh from the plan as it stands, which at fetch time is last cycle's, so then only what the last
        # publish cancelled or a charger is holding off (see car_cancelled_for_export_windows()): the slots it cancels are
        # left out of the plan, and listed apart so a charger holds the car off for them (cancelled_for_export)
        self.car_cancelled_for_export = self.car_cancelled_for_export_windows(after_plan=after_plan)
        for car_n in range(self.num_cars):
            # A list of its own per car - shared, every car after the first also carried the windows of
            # the cars before it, and a charger driven from its car's plan would charge in them
            plan = []
            if car_n > 0:
                postfix = "_" + str(car_n)
            cancelled_windows = self.car_cancelled_for_export.get(car_n, [])
            cancelled_for_export = []
            cancelled_slots = []
            live_slots = []
            for window in self.car_charging_slots[car_n]:
                if (window["start"], window["end"]) in cancelled_windows:
                    cancelled_for_export.append({"start": self.time_abs_str(window.get("start_orig", window["start"])), "end": self.time_abs_str(window["end"])})
                    cancelled_slots.append(window)
                else:
                    live_slots.append(window)
            self.publish_car_cancelled(postfix, cancelled_slots, cancelled_for_export)
            if not live_slots:
                self.dashboard_item(
                    "binary_sensor." + self.prefix + "_car_charging_slot" + postfix,
                    state="off",
                    attributes={
                        "planned": plan,
                        "cost": None,
                        "kWh": None,
                        "cancelled_for_export": cancelled_for_export,
                        "friendly_name": "Predbat car charging slot" + postfix,
                        "icon": "mdi:home-lightning-bolt-outline",
                    },
                )
                self.dashboard_item(
                    self.prefix + ".car_charging_start" + postfix,
                    state="",
                    attributes={
                        "friendly_name": "Predbat car charge start time car" + postfix,
                        "timestamp": None,
                        "minutes_to": self.forecast_minutes,
                        "state_class": None,
                        "unit_of_measurement": None,
                        "device_class": "timestamp",
                        "icon": "mdi:table-clock",
                    },
                )
            else:
                window = live_slots[0]
                if self.minutes_now >= window["start"] and self.minutes_now < window["end"] and window["kwh"] > 0:
                    slot = True
                else:
                    slot = False

                # Show when the window really began, not the planner's clamped start, so the
                # displayed start time stops walking forward once charging is underway (#269).
                # Octopus slots carry no start_orig and show their own start - which the Octopus
                # component trims to now once a dispatch is underway, so those still move.
                window_start = window.get("start_orig", window["start"])

                time_format_time = "%H:%M:%S"
                car_startt = self.midnight_utc + timedelta(minutes=window_start)
                car_start_time_str = car_startt.strftime(time_format_time)
                minutes_to = max(window_start - self.minutes_now, 0)
                self.dashboard_item(
                    self.prefix + ".car_charging_start" + postfix,
                    state=car_start_time_str,
                    attributes={
                        "friendly_name": "Predbat car charge start time car" + postfix,
                        "timestamp": car_startt.strftime(TIME_FORMAT),
                        "minutes_to": minutes_to,
                        "state_class": None,
                        "unit_of_measurement": None,
                        "device_class": "timestamp",
                        "icon": "mdi:table-clock",
                    },
                )

                total_kwh = 0
                total_cost = 0
                for window in live_slots:
                    start = self.time_abs_str(window.get("start_orig", window["start"]))
                    end = self.time_abs_str(window["end"])
                    kwh = dp2(window["kwh"])
                    average = dp2(window["average"])
                    cost = dp2(window["cost"])

                    show = {}
                    show["start"] = start
                    show["end"] = end
                    show["kwh"] = kwh
                    show["average"] = average
                    show["cost"] = cost
                    if window.get("kwh_cancelled"):
                        show["kwh_cancelled"] = dp2(window["kwh_cancelled"])
                    total_cost += cost
                    total_kwh += kwh
                    plan.append(show)

                self.dashboard_item(
                    "binary_sensor." + self.prefix + "_car_charging_slot" + postfix,
                    state="on" if slot else "off",
                    attributes={
                        "planned": plan,
                        "cost": dp2(total_cost),
                        "kwh": dp2(total_kwh),
                        "cancelled_for_export": cancelled_for_export,
                        "friendly_name": "Predbat car charging slot" + postfix,
                        "icon": "mdi:home-lightning-bolt-outline",
                    },
                )
        self.car_plan_published = self.now_utc

    def publish_car_cancelled(self, postfix, cancelled_slots, cancelled_for_export):
        """
        Publish binary_sensor.<prefix>_car_charging_cancelled<postfix>: on from FORCE_HOLD_LEAD_MINUTES before one of the
        car's slots the plan cancels for an export to its end - when Predbat's own holds start - for a user's own
        automation to hold a charger Predbat does not control off.

        cancelled_slots are the car's cancelled slots in time order, and cancelled_for_export their published windows.
        next_start and next_end are the cancelled slot under way, or else the next one.
        """
        state = False
        next_slot = None
        for window in cancelled_slots:
            if window["end"] <= self.minutes_now:
                continue
            if window["start"] - FORCE_HOLD_LEAD_MINUTES <= self.minutes_now:
                state = True
            if next_slot is None:
                next_slot = window
        self.dashboard_item(
            "binary_sensor." + self.prefix + "_car_charging_cancelled" + postfix,
            state="on" if state else "off",
            attributes={
                "cancelled_for_export": cancelled_for_export,
                "next_start": self.time_abs_str(next_slot.get("start_orig", next_slot["start"])) if next_slot else None,
                "next_end": self.time_abs_str(next_slot["end"]) if next_slot else None,
                "friendly_name": "Predbat car charging cancelled" + postfix,
                "icon": "mdi:car-off",
            },
        )

    def publish_rates_export(self):
        """
        Publish the export rates
        """
        window_str = ""
        if self.high_export_rates_tariff:
            window_n = 0
            for window in self.high_export_rates_tariff:
                rate_high_start = window["start"]
                rate_high_end = window["end"]
                rate_high_average = window["average"]
                rate_high_minutes_to_start = max(rate_high_start - self.minutes_now, 0)
                rate_high_minutes_to_end = max(rate_high_end - self.minutes_now, 0)

                if window_str:
                    window_str += ", "
                window_str += "{}: {} - {} @ {}".format(window_n, self.time_abs_str(rate_high_start), self.time_abs_str(rate_high_end), rate_high_average)

                rate_high_start_date = self.midnight_utc + timedelta(minutes=rate_high_start)
                rate_high_end_date = self.midnight_utc + timedelta(minutes=rate_high_end)

                time_format_time = "%H:%M:%S"

                if window_n == 0:
                    self.dashboard_item(
                        self.prefix + ".high_rate_export_start",
                        state=rate_high_start_date.strftime(time_format_time),
                        attributes={
                            "date": rate_high_start_date.strftime(TIME_FORMAT),
                            "friendly_name": "Next high export rate start",
                            "state_class": "timestamp",
                            "icon": "mdi:table-clock",
                            "minutes_to": rate_high_minutes_to_start,
                            "rate": dp2(rate_high_average),
                        },
                    )
                    self.dashboard_item(
                        self.prefix + ".high_rate_export_end",
                        state=rate_high_end_date.strftime(time_format_time),
                        attributes={
                            "date": rate_high_end_date.strftime(TIME_FORMAT),
                            "friendly_name": "Next high export rate end",
                            "state_class": "timestamp",
                            "icon": "mdi:table-clock",
                            "minutes_to": rate_high_minutes_to_end,
                            "rate": dp2(rate_high_average),
                        },
                    )
                    self.dashboard_item(
                        self.prefix + ".high_rate_export_cost",
                        state=dp2(rate_high_average),
                        attributes={
                            "friendly_name": "Next high export rate cost",
                            "state_class": "measurement",
                            "unit_of_measurement": self.currency_symbols[1],
                            "icon": "mdi:currency-usd",
                        },
                    )
                    in_high_rate = self.minutes_now >= rate_high_start and self.minutes_now <= rate_high_end
                    self.dashboard_item(
                        "binary_sensor." + self.prefix + "_high_rate_export_slot",
                        state="on" if in_high_rate else "off",
                        attributes={"friendly_name": "Predbat high rate slot", "icon": "mdi:home-lightning-bolt-outline"},
                    )
                    high_rate_minutes = (rate_high_end - self.minutes_now) if in_high_rate else (rate_high_end - rate_high_start)
                    self.dashboard_item(
                        self.prefix + ".high_rate_export_duration",
                        state=high_rate_minutes,
                        attributes={"friendly_name": "Next high export rate duration", "state_class": "measurement", "unit_of_measurement": "minutes", "icon": "mdi:table-clock"},
                    )
                if window_n == 1:
                    self.dashboard_item(
                        self.prefix + ".high_rate_export_start_2",
                        state=rate_high_start_date.strftime(time_format_time),
                        attributes={
                            "date": rate_high_start_date.strftime(TIME_FORMAT),
                            "friendly_name": "Next+1 high export rate start",
                            "state_class": "timestamp",
                            "icon": "mdi:table-clock",
                            "rate": dp2(rate_high_average),
                            "minutes_to": rate_high_minutes_to_start,
                        },
                    )
                    self.dashboard_item(
                        self.prefix + ".high_rate_export_end_2",
                        state=rate_high_end_date.strftime(time_format_time),
                        attributes={
                            "date": rate_high_end_date.strftime(TIME_FORMAT),
                            "friendly_name": "Next+1 high export rate end",
                            "state_class": "timestamp",
                            "icon": "mdi:table-clock",
                            "rate": dp2(rate_high_average),
                            "minutes_to": rate_high_minutes_to_end,
                        },
                    )
                    self.dashboard_item(
                        self.prefix + ".high_rate_export_cost_2",
                        state=dp2(rate_high_average),
                        attributes={
                            "friendly_name": "Next+1 high export rate cost",
                            "state_class": "measurement",
                            "unit_of_measurement": self.currency_symbols[1],
                            "icon": "mdi:currency-usd",
                        },
                    )
                window_n += 1

        if window_str:
            self.log("High export rate windows [{}]".format(window_str))

        # Clear rates that aren't available
        if not self.high_export_rates_tariff:
            self.log("No high rate period found")
            self.dashboard_item(
                self.prefix + ".high_rate_export_start",
                state="undefined",
                attributes={
                    "date": None,
                    "friendly_name": "Next high export rate start",
                    "device_class": "timestamp",
                    "icon": "mdi:table-clock",
                    "minutes_to": self.forecast_minutes,
                    "rate": None,
                },
            )
            self.dashboard_item(
                self.prefix + ".high_rate_export_end",
                state="undefined",
                attributes={
                    "date": None,
                    "friendly_name": "Next high export rate end",
                    "device_class": "timestamp",
                    "icon": "mdi:table-clock",
                    "minutes_to": self.forecast_minutes,
                    "rate": None,
                },
            )
            self.dashboard_item(
                self.prefix + ".high_rate_export_cost",
                state=dp2(self.rate_export_average),
                attributes={
                    "friendly_name": "Next high export rate cost",
                    "state_class": "measurement",
                    "unit_of_measurement": self.currency_symbols[1],
                    "icon": "mdi:currency-usd",
                },
            )
            self.dashboard_item(
                "binary_sensor." + self.prefix + "_high_rate_export_slot",
                state="off",
                attributes={"friendly_name": "Predbat high export rate slot", "icon": "mdi:home-lightning-bolt-outline"},
            )
            self.dashboard_item(
                self.prefix + ".high_rate_export_duration",
                state=0,
                attributes={"friendly_name": "Next high export rate duration", "state_class": "measurement", "unit_of_measurement": "minutes", "icon": "mdi:table-clock"},
            )
        if len(self.high_export_rates_tariff) < 2:
            self.dashboard_item(
                self.prefix + ".high_rate_export_start_2",
                state="undefined",
                attributes={
                    "date": None,
                    "friendly_name": "Next+1 high export rate start",
                    "device_class": "timestamp",
                    "icon": "mdi:table-clock",
                    "minutes_to": self.forecast_minutes,
                    "rate": None,
                },
            )
            self.dashboard_item(
                self.prefix + ".high_rate_export_end_2",
                state="undefined",
                attributes={
                    "date": None,
                    "friendly_name": "Next+1 high export rate end",
                    "device_class": "timestamp",
                    "icon": "mdi:table-clock",
                    "minutes_to": self.forecast_minutes,
                    "rate": None,
                },
            )
            self.dashboard_item(
                self.prefix + ".high_rate_export_cost_2",
                state=dp2(self.rate_export_average),
                attributes={
                    "friendly_name": "Next+1 high export rate cost",
                    "state_class": "measurement",
                    "unit_of_measurement": self.currency_symbols[1],
                    "icon": "mdi:currency-usd",
                },
            )

    def publish_rates_import(self):
        """
        Publish the import rates

        The low rate sensors come from low_rates_tariff, the tariff's own cheap windows, rather than the
        plan's charge windows, which a saving session or Axle event can widen to every slot (GH#5050)
        """
        window_str = ""
        # Output rate info
        if self.low_rates_tariff:
            window_n = 0
            for window in self.low_rates_tariff:
                rate_low_start = window["start"]
                rate_low_end = window["end"]
                rate_low_average = window["average"]
                rate_low_minutes_to_start = max(rate_low_start - self.minutes_now, 0)
                rate_low_minutes_to_end = max(rate_low_end - self.minutes_now, 0)

                if window_str:
                    window_str += ", "
                window_str += "{}: {} - {} @ {}".format(window_n, self.time_abs_str(rate_low_start), self.time_abs_str(rate_low_end), rate_low_average)

                rate_low_start_date = self.midnight_utc + timedelta(minutes=rate_low_start)
                rate_low_end_date = self.midnight_utc + timedelta(minutes=rate_low_end)

                time_format_time = "%H:%M:%S"
                if window_n == 0:
                    self.dashboard_item(
                        self.prefix + ".low_rate_start",
                        state=rate_low_start_date.strftime(time_format_time),
                        attributes={
                            "date": rate_low_start_date.strftime(TIME_FORMAT),
                            "friendly_name": "Next low rate start",
                            "minutes_to": rate_low_minutes_to_start,
                            "device_class": "timestamp",
                            "state_class": None,
                            "rate": dp2(rate_low_average),
                            "icon": "mdi:table-clock",
                        },
                    )
                    self.dashboard_item(
                        self.prefix + ".low_rate_end",
                        state=rate_low_end_date.strftime(time_format_time),
                        attributes={
                            "date": rate_low_end_date.strftime(TIME_FORMAT),
                            "minutes_to": rate_low_minutes_to_end,
                            "friendly_name": "Next low rate end",
                            "device_class": "timestamp",
                            "state_class": None,
                            "rate": dp2(rate_low_average),
                            "icon": "mdi:table-clock",
                        },
                    )
                    self.dashboard_item(
                        self.prefix + ".low_rate_cost",
                        state=dp2(rate_low_average),
                        attributes={
                            "friendly_name": "Next low rate cost",
                            "state_class": "measurement",
                            "unit_of_measurement": self.currency_symbols[1],
                            "icon": "mdi:currency-usd",
                        },
                    )
                    in_low_rate = self.minutes_now >= rate_low_start and self.minutes_now <= rate_low_end
                    self.dashboard_item(
                        "binary_sensor." + self.prefix + "_low_rate_slot",
                        state="on" if in_low_rate else "off",
                        attributes={"friendly_name": "Predbat low rate slot", "icon": "mdi:home-lightning-bolt-outline"},
                    )
                    low_rate_minutes = (rate_low_end - self.minutes_now) if in_low_rate else (rate_low_end - rate_low_start)
                    self.dashboard_item(
                        self.prefix + ".low_rate_duration",
                        state=low_rate_minutes,
                        attributes={"friendly_name": "Next low rate duration", "state_class": "measurement", "unit_of_measurement": "minutes", "icon": "mdi:table-clock"},
                    )
                if window_n == 1:
                    self.dashboard_item(
                        self.prefix + ".low_rate_start_2",
                        state=rate_low_start_date.strftime(time_format_time),
                        attributes={
                            "date": rate_low_start_date.strftime(TIME_FORMAT),
                            "friendly_name": "Next+1 low rate start",
                            "device_class": "timestamp",
                            "state_class": None,
                            "rate": dp2(rate_low_average),
                            "minutes_to": rate_low_minutes_to_start,
                            "icon": "mdi:table-clock",
                        },
                    )
                    self.dashboard_item(
                        self.prefix + ".low_rate_end_2",
                        state=rate_low_end_date.strftime(time_format_time),
                        attributes={
                            "date": rate_low_end_date.strftime(TIME_FORMAT),
                            "friendly_name": "Next+1 low rate end",
                            "device_class": "timestamp",
                            "state_class": None,
                            "rate": dp2(rate_low_average),
                            "minutes_to": rate_low_minutes_to_end,
                            "icon": "mdi:table-clock",
                        },
                    )
                    self.dashboard_item(
                        self.prefix + ".low_rate_cost_2",
                        state=rate_low_average,
                        attributes={
                            "friendly_name": "Next+1 low rate cost",
                            "state_class": "measurement",
                            "unit_of_measurement": self.currency_symbols[1],
                            "icon": "mdi:currency-usd",
                        },
                    )
                window_n += 1

        self.log("Low import rate windows [{}]".format(window_str))

        # Clear rates that aren't available
        if not self.low_rates_tariff:
            self.log("No low rate period found")
            self.dashboard_item(
                self.prefix + ".low_rate_start",
                state="undefined",
                attributes={
                    "date": None,
                    "friendly_name": "Next low rate start",
                    "device_class": "timestamp",
                    "state_class": None,
                    "minutes_to": self.forecast_minutes,
                    "rate": None,
                    "icon": "mdi:table-clock",
                },
            )
            self.dashboard_item(
                self.prefix + ".low_rate_end",
                state="undefined",
                attributes={
                    "date": None,
                    "friendly_name": "Next low rate end",
                    "device_class": "timestamp",
                    "state_class": None,
                    "minutes_to": self.forecast_minutes,
                    "rate": None,
                    "icon": "mdi:table-clock",
                },
            )
            self.dashboard_item(
                self.prefix + ".low_rate_cost",
                state=self.rate_average,
                attributes={"friendly_name": "Next low rate cost", "state_class": "measurement", "unit_of_measurement": self.currency_symbols[1], "icon": "mdi:currency-usd"},
            )
            self.dashboard_item(
                self.prefix + ".low_rate_duration",
                state=0,
                attributes={"friendly_name": "Next low rate duration", "state_class": "measurement", "unit_of_measurement": "minutes", "icon": "mdi:table-clock"},
            )
            self.dashboard_item("binary_sensor." + self.prefix + "_low_rate_slot", state="off", attributes={"friendly_name": "Predbat low rate slot", "icon": "mdi:home-lightning-bolt-outline"})
        if len(self.low_rates_tariff) < 2:
            self.dashboard_item(
                self.prefix + ".low_rate_start_2",
                state="undefined",
                attributes={
                    "date": None,
                    "friendly_name": "Next+1 low rate start",
                    "device_class": "timestamp",
                    "state_class": None,
                    "minutes_to": self.forecast_minutes,
                    "rate": None,
                    "icon": "mdi:table-clock",
                },
            )
            self.dashboard_item(
                self.prefix + ".low_rate_end_2",
                state="undefined",
                attributes={
                    "date": None,
                    "friendly_name": "Next+1 low rate end",
                    "device_class": "timestamp",
                    "state_class": None,
                    "minutes_to": self.forecast_minutes,
                    "rate": None,
                    "icon": "mdi:table-clock",
                },
            )
            self.dashboard_item(
                self.prefix + ".low_rate_cost_2",
                state=self.rate_average,
                attributes={"friendly_name": "Next+1 low rate cost", "state_class": "measurement", "unit_of_measurement": self.currency_symbols[1], "icon": "mdi:currency-usd"},
            )

    def rate_range_text(self, rate_dict, start_minute, end_minute, fallback_value):
        """
        Format a rate as a single value, or a "{min}-{max}" range when the minutes from
        start_minute to end_minute (a merged/rowspan plan cell) don't all share the same rate.
        """
        values = set()
        for minute in range(start_minute, end_minute, self.plan_interval_minutes):
            values.add(dp2(rate_dict.get(minute, fallback_value)))
        if not values:
            return "{:.2f}".format(fallback_value)
        low, high = min(values), max(values)
        if low == high:
            return "{:.2f}".format(low)
        return "{:.2f}-{:.2f}".format(low, high)

    def adjust_symbol(self, adjust_type):
        """
        Returns an HTML symbol based on the adjust rate type.

        Parameters:
        - adjust_type (str): The type of adjustment.

        Returns:
        - symbol (str): The symbol corresponding to the adjust_type.
        """
        symbol = ""
        if adjust_type:
            if adjust_type == "offset":
                symbol = "? &#8518;"
            elif adjust_type == "future":
                symbol = "? &#x2696;"
            elif adjust_type == "user":
                symbol = "&#61;"
            elif adjust_type == "manual":
                symbol = "&#8526;"
            elif adjust_type == "increment":
                symbol = "&#177;"
            elif adjust_type == "saving":
                symbol = "&dollar;"
            else:
                symbol = "?"
        return symbol

    def get_html_plan_header(self, plan_debug):
        """
        Returns the header row for the HTML plan.
        """
        html = ""
        html += "<tr>"
        html += "<th><b>Time</b></th>"
        if plan_debug:
            html += "<th><b>Import {} (w/loss)</b></th>".format(self.currency_symbols[1])
            html += "<th><b>Export {} (w/loss)</b></th>".format(self.currency_symbols[1])
        else:
            html += "<th><b>Import {}</b></th>".format(self.currency_symbols[1])
            html += "<th><b>Export {}</b></th>".format(self.currency_symbols[1])
        html += "<th colspan=2><b>State</b></th>"  # state can potentially be two cells for charging and exporting in the same slot
        html += "<th><b>Limit %</b></th>"
        if plan_debug:
            html += "<th><b>PV kWh (10%)</b></th>"
            html += "<th><b>Load kWh (10%)</b></th>"
            html += "<th><b>Clip kWh</b></th>"
        else:
            html += "<th><b>PV kWh</b></th>"
            html += "<th><b>Load kWh</b></th>"
        if plan_debug and self.load_forecast:
            html += "<th><b>XLoad kWh</b></th>"
        if self.num_cars > 0:
            html += "<th><b>Car kWh</b></th>"
        if self.iboost_enable:
            html += "<th><b>iBoost kWh</b></th>"
        html += "<th><b>SoC %</b></th>"
        html += "<th><b>Cost</b></th>"
        html += "<th><b>Total</b></th>"
        if self.carbon_enable:
            html += "<th><b>CO2 g/kWh</b></th>"
            html += "<th><b>CO2 kg</b></th>"
        html += "</tr>"
        return html

    def band_rate_text(self, rate, export=False):
        """
        Turn the rate into some text
        """
        rate = dp2(rate)

        if not export:
            if self.rate_min == self.rate_max:
                text = "fixed"
            elif rate == 0:
                text = "free"
            elif rate < 0:
                text = "negative"
            else:
                rate_frac = (rate - self.rate_min) / (self.rate_max - self.rate_min)
                if rate_frac <= 0.33:
                    text = "cheap"
                elif rate_frac <= 0.67:
                    text = "expensive"
                else:
                    text = "very expensive"
        else:
            if self.rate_export_min == self.rate_export_max:
                text = "fixed"
            elif rate == 0:
                text = "zero"
            elif rate < 0:
                text = "negative"
            else:
                rate_frac = (rate - self.rate_export_min) / (self.rate_export_max - self.rate_export_min)
                if rate_frac <= 0.25:
                    text = "very low"
                elif rate_frac <= 0.5:
                    text = "low"
                elif rate_frac <= 0.75:
                    text = "good"
                else:
                    text = "very good"
        return text

    def get_rate_text(self, minute, export=False, with_value=False):
        """
        Get the rate text for the given minute
        """

        if not export:
            rate_import = dp1(self.rate_import.get(minute, 0))
            band = self.band_rate_text(rate_import)
            if with_value:
                band += " ({}{})".format(rate_import, self.currency_symbols[1])
        else:
            rate_export = dp1(self.rate_export.get(minute, 0))
            band = self.band_rate_text(rate_export, export=True)
            if with_value:
                band += " ({}{})".format(rate_export, self.currency_symbols[1])
        return band

    def rate_text_scan(self, export=False):
        """
        Create text description for each rate band
        """
        rate_array = []

        end_plan = min(self.end_record, self.forecast_minutes) + self.minutes_now
        rate_text = self.get_rate_text(self.minutes_now, export=export)
        if export:
            rate_amount = dp1(self.rate_export.get(self.minutes_now, 0))
        else:
            rate_amount = dp1(self.rate_import.get(self.minutes_now, 0))
        rate_amount_min = rate_amount
        rate_amount_max = rate_amount
        start_minute = self.minutes_now
        rate_range = "({}{})".format(rate_amount_min, self.currency_symbols[1])

        for minute in range(self.minutes_now, end_plan):
            if export:
                rate_amount = dp1(self.rate_export.get(minute, 0))
            else:
                rate_amount = dp1(self.rate_import.get(minute, 0))
            rate_text_new = self.get_rate_text(minute, export=export)
            if rate_text != rate_text_new:
                rate_array.append({"start": start_minute, "end": minute, "rate": rate_text, "range": rate_range})
                start_minute = minute
                rate_text = rate_text_new
                rate_amount_min = rate_amount
                rate_amount_max = rate_amount
            rate_amount_min = min(rate_amount_min, rate_amount)
            rate_amount_max = max(rate_amount_max, rate_amount)
            if rate_amount_min == rate_amount_max:
                rate_range = "({}{})".format(rate_amount_min, self.currency_symbols[1])
            else:
                rate_range = "({}{} - {}{})".format(rate_amount_min, self.currency_symbols[1], rate_amount_max, self.currency_symbols[1])
        # Add the last rate band
        if minute > start_minute:
            rate_array.append({"start": start_minute, "end": end_plan, "rate": rate_text, "range": rate_range})

        return rate_array

    def duration_string(self, minutes):
        """
        Convert a number of minutes into a string
        """

        text = ""
        if minutes < 60:
            text = "{} minutes".format(minutes)
        else:
            hours = int(minutes / 60)
            minutes = minutes - (hours * 60)
            # Round minutes to nearest 15 minutes
            minutes = round(minutes / 15)

            if hours >= 8:
                text = "{} hours".format(hours)
            elif minutes == 0:
                if hours == 1:
                    text = "{} hour".format(hours)
                else:
                    text = "{} hours".format(hours)
            else:
                minutes_text = ""
                if minutes == 1:
                    minutes_text = "and a quarter"
                elif minutes == 2:
                    minutes_text = "and a half"
                elif minutes == 3:
                    minutes_text = "and three quarters"
                if hours == 1 and minutes == 0:
                    text = "{} {}".format(hours, minutes_text)
                else:
                    text = "{} {} hours".format(hours, minutes_text)
        return text

    def get_next_charge_window(self, minute_now):
        # Work out when the next charge or export window is
        charge_window_n = -1
        for minute in range(minute_now, self.forecast_minutes + minute_now, PREDICT_STEP):
            charge_window_n = self.in_charge_window(self.charge_window_best, minute)
            if charge_window_n >= 0 and self.charge_limit_best[charge_window_n] == 0:
                charge_window_n = -1
            if charge_window_n >= 0:
                break
        return charge_window_n

    def get_next_export_window(self, minutes_now):
        # Work out when the next charge or export window is
        export_window_n = -1
        for minute in range(minutes_now, self.forecast_minutes + minutes_now, PREDICT_STEP):
            export_window_n = self.in_charge_window(self.export_window_best, minute)
            if export_window_n >= 0 and export_mode_of(self.export_limits_best[export_window_n]) == EXPORT_MODE_IDLE:
                export_window_n = -1
            if export_window_n >= 0:
                break
        return export_window_n

    def charge_window_target_percent(self, charge_window_n):
        """Return the SoC percentage a charge window is shown as charging to: its planned target, else its limit."""
        return calc_percent_limit(self.charge_window_best[charge_window_n].get("target", self.charge_limit_best[charge_window_n]), self.soc_max)

    def charge_window_held(self, charge_window_n, lowest_soc_percent):
        """Return True if a charge window whose SoC never falls below lowest_soc_percent is shown as HoldChrg, holding at its target."""
        if self.is_freeze_charge(self.charge_limit_best[charge_window_n]):
            return False
        return self.charge_window_target_percent(charge_window_n) <= lowest_soc_percent

    def get_charge_export_text(self, minutes_now, charge_window_n, export_window_n):
        """
        Get the charge export text for the given minute
        """
        if export_window_n >= 0:
            # The window carries a plain-number target once clipped; fall back to the instruction's
            # own target rather than the instruction, which would print as a tuple. A stored target
            # can itself still be the tuple/list/mapping instruction - from a replayed debug dump or
            # a plan saved before the window was clipped this cycle - so normalise it the same way
            # publish_html_plan does, rather than trusting get()'s fallback to catch every case: a
            # *present* legacy value would otherwise print as "force exporting to (0, 47, 0.7)%"
            # (GitHub Copilot review, PR #5047).
            stored_target = self.export_window_best[export_window_n].get("target")
            if isinstance(stored_target, (tuple, list, dict)):
                target_export = export_target_of(export_limit_from_stored(stored_target))
            elif stored_target is not None:
                target_export = stored_target
            else:
                target_export = export_target_of(self.export_limits_best[export_window_n])
            if export_mode_of(self.export_limits_best[export_window_n]) == EXPORT_MODE_FREEZE:
                text = "freeze exporting for the next {}".format(self.duration_string(self.export_window_best[export_window_n]["end"] - minutes_now))  # don't include target % for freeze exporting as (the 99%) is meaningless
            else:
                text = "force exporting to {}% for the next {}".format(target_export, self.duration_string(self.export_window_best[export_window_n]["end"] - minutes_now))
        elif charge_window_n >= 0:
            target_charge = self.charge_window_target_percent(charge_window_n)
            if self.charge_limit_best[charge_window_n] == self.reserve:
                text = "freeze charging to {}% for the next {}".format(target_charge, self.duration_string(self.charge_window_best[charge_window_n]["end"] - minutes_now))
            else:
                text = "charging to {}% for the next {}".format(target_charge, self.duration_string(self.charge_window_best[charge_window_n]["end"] - minutes_now))
        else:
            charge_window_n = self.get_next_charge_window(minutes_now)
            export_window_n = self.get_next_export_window(minutes_now)
            next_charge_export = minutes_now + self.forecast_minutes
            if charge_window_n >= 0:
                next_charge_export = min(self.charge_window_best[charge_window_n]["start"], next_charge_export)
            if export_window_n >= 0:
                next_charge_export = min(self.export_window_best[export_window_n]["start"], next_charge_export)
            if next_charge_export < minutes_now + self.forecast_minutes:
                text = "in eco mode for the next {}".format(self.duration_string(next_charge_export - minutes_now))
            else:
                text = "in eco mode"
        return text

    def get_charge_type(self, charge_limit, current=False):
        """
        Get the charge type for the given charge limit
        """
        if self.is_freeze_charge(charge_limit):
            if current:
                return "freeze charging"
            else:
                return "charge freeze"
        else:
            if current:
                return "charging"
            else:
                return "charge"

    def get_export_type(self, export_limit, current=False):
        """
        Get the export type for the given export limit
        """
        if export_mode_of(export_limit) == EXPORT_MODE_FREEZE:
            if current:
                return "freeze exporting"
            else:
                return "export freeze"
        else:
            if current:
                return "exporting"
            else:
                return "export"

    def get_pv_forecast_slots(self, pv_forecast_minute_step):
        pv_forecast_slots = []
        for minute_relative in range(0, self.forecast_minutes, self.plan_interval_minutes):
            minute_relative_start = minute_relative
            minute_relative_slot_end = minute_relative + self.plan_interval_minutes

            pv_forecast = 0.0
            for offset in range(minute_relative_start, minute_relative_slot_end, PREDICT_STEP):
                pv_forecast += pv_forecast_minute_step.get(offset, 0.0)

            if pv_forecast <= 0.01:
                text = "no solar generation"
            elif pv_forecast <= 0.1:
                text = "hardly any solar generation"
            elif pv_forecast <= 0.2:
                text = "some solar generation"
            elif pv_forecast <= 0.5:
                text = "a good amount of solar generation"
            else:
                text = "a lot of solar generation"
            minute_abs_start = self.minutes_now + minute_relative_start
            minute_abs_slot_end = self.minutes_now + minute_relative_slot_end
            if len(pv_forecast_slots) > 0 and pv_forecast_slots[-1]["text"] == text:
                pv_forecast_slots[-1]["end"] = minute_abs_slot_end
            else:
                pv_forecast_slots.append({"start": minute_abs_start, "end": minute_abs_slot_end, "text": text, "pv_forecast": pv_forecast})
        return pv_forecast_slots

    def get_text_plan_html(self, sentence):
        """
        Return the Predbat plan as an html text string
        """
        sentence_clean = sentence
        sentence_clean = sentence_clean.replace("&", "&amp;")
        sentence_clean = sentence_clean.replace("%", "&percnt;")
        sentence_clean = sentence_clean.replace("<", "&lt;")
        sentence_clean = sentence_clean.replace(">", "&gt;")
        sentence_lines = sentence_clean.split("\n")
        sentence_clean = ""
        for line in sentence_lines:
            line = line.strip()
            if line.startswith("- "):
                line = line[2:]
            if line:
                sentence_clean += "<li>{}</li>\n".format(line)
        sentence_clean = "<ul>\n" + sentence_clean + "</ul>\n"
        return sentence_clean

    def car_charging_now_sentence(self):
        """
        The plan-details line about the car right now (GH#3017)

        A car that reports charging (car_charging_now) is charging, and so is a car the plan charges in the current slot -
        unless every car planned now has a car_charging_now reading of not charging (not plugged in yet, or the charger
        not started), when the charge is described as planned rather than happening. Without a reading (no sensor, or
        unknown/unavailable) there is no evidence against the plan, so its word stands.
        """
        charging_now = any(self.car_charging_now_active(car_n) for car_n in range(self.num_cars))
        planned_cars = [car_n for car_n in range(min(self.num_cars, len(self.car_charging_slots))) if self.car_charge_slot_kwh(self.minutes_now, self.minutes_now + PREDICT_STEP, car_n=car_n) > 0]
        if not charging_now and not planned_cars:
            return ""
        if not charging_now and all(car_n < len(self.car_charging_now_state) and self.car_charging_now_state[car_n] is False for car_n in planned_cars):
            return "- Your car is planned to charge now.\n"
        return "- Your car is currently charging.\n"

    def short_textual_plan(self, soc_min, soc_min_minute, pv_forecast_minute_step, pv_forecast_minute_step10, load_minutes_step, load_minutes_step10, end_record, publish=True):
        """
        The short textual plan gives a summary in text format of the current plan
        """

        sentence = ""
        pv_forecast_slots = self.get_pv_forecast_slots(pv_forecast_minute_step)

        # Step 1 find out the textual name of all the rates in the next 24 hours and put them into buckets
        rate_bucket_import = self.rate_text_scan(export=False)
        rate_bucket_export = self.rate_text_scan(export=True)
        self.log("Rate array import {} export {}".format(rate_bucket_import, rate_bucket_export))

        rate_import_str = rate_bucket_import[0]["rate"]
        rate_import_duration = rate_bucket_import[0]["end"] - rate_bucket_import[0]["start"]
        rate_export_str = rate_bucket_export[0]["rate"]
        rate_export_duration = rate_bucket_export[0]["end"] - rate_bucket_export[0]["start"]

        midnight_today_minute = 24 * 60 - self.minutes_now
        midnight_tomorrow_minute = 24 * 60 + midnight_today_minute

        metric_midnight_today = self.predict_metric_best.get(midnight_today_minute, 0.0)
        metric_midnight_tomorrow = self.predict_metric_best.get(midnight_tomorrow_minute, None)

        if metric_midnight_tomorrow is not None:
            metric_midnight_tomorrow -= metric_midnight_today

        if metric_midnight_tomorrow is None:
            sentence += "- Your estimated bill for today is {}{:.2f}\n".format(self.currency_symbols[0], dp2(metric_midnight_today / 100))
        else:
            sentence += "- Your estimated bill for today is {}{:.2f} and tomorrow is {}{:.2f}\n".format(
                self.currency_symbols[0],
                dp2(metric_midnight_today / 100),
                self.currency_symbols[0],
                dp2(metric_midnight_tomorrow / 100),
            )

        if rate_import_str != "fixed":
            sentence += "- Import rates are {} {} for the next {}".format(rate_import_str, rate_bucket_import[0]["range"], self.duration_string(rate_import_duration))
            if len(rate_bucket_import) > 1:
                sentence += " and then {} {} for the next {}".format(rate_bucket_import[1]["rate"], rate_bucket_import[1]["range"], self.duration_string(rate_bucket_import[1]["end"] - rate_bucket_import[1]["start"]))
            sentence += ".\n"
        if rate_export_str != "fixed":
            sentence += "- Export rates are {} {} for the next {}".format(rate_export_str, rate_bucket_export[0]["range"], self.duration_string(rate_export_duration))
            if len(rate_bucket_export) > 1:
                sentence += " and then {} {} for the next {}".format(rate_bucket_export[1]["rate"], rate_bucket_export[1]["range"], self.duration_string(rate_bucket_export[1]["end"] - rate_bucket_export[1]["start"]))
            sentence += ".\n"

        # Step 2 - find the current state of charge
        soc_percent = calc_percent_limit(self.predict_soc_best.get(0, 0.0), self.soc_max)

        # Find if the battery is charging, discharging or force exporting
        charge_window_n = self.in_charge_window(self.charge_window_best, self.minutes_now)
        if charge_window_n >= 0 and self.charge_limit_best[charge_window_n] == 0:
            charge_window_n = -1

        export_window_n = self.in_charge_window(self.export_window_best, self.minutes_now)
        if export_window_n >= 0 and export_mode_of(self.export_limits_best[export_window_n]) == EXPORT_MODE_IDLE:
            export_window_n = -1

        charge_export_text = self.get_charge_export_text(self.minutes_now, charge_window_n, export_window_n)
        sentence += "- The battery is currently at {}% and is {}.\n".format(soc_percent, charge_export_text)
        sentence += self.curtail_text_sentence()

        # Solar
        solar_ramp = ""
        if len(pv_forecast_slots) > 1:
            if pv_forecast_slots[1]["pv_forecast"] > pv_forecast_slots[0]["pv_forecast"]:
                solar_ramp = " and then it will increase"
            elif pv_forecast_slots[1]["pv_forecast"] < pv_forecast_slots[0]["pv_forecast"]:
                solar_ramp = " and then it will decrease"
            else:
                solar_ramp = " and then remaining stable"
        sentence += "- For the next {} there will be {}{}.\n".format(self.duration_string(pv_forecast_slots[0]["end"] - pv_forecast_slots[0]["start"]), pv_forecast_slots[0]["text"], solar_ramp)

        # Battery
        soc_min_percent = calc_percent_limit(soc_min, self.soc_max)
        if soc_min_minute < self.forecast_minutes + self.minutes_now:
            if soc_min_percent <= self.reserve_percent:
                if soc_min_minute <= self.minutes_now:
                    # We know we ran out as it says the percentage above anyhow
                    pass
                else:
                    if self.in_charge_window(self.charge_window_best, soc_min_minute) >= 0 or self.in_charge_window(self.charge_window_best, soc_min_minute + 10) >= 0:
                        sentence += "- You have enough battery to reach the next charge.\n"
                    else:
                        sentence += "- You will run out of battery in {}.\n".format(self.duration_string(soc_min_minute - self.minutes_now))
            else:
                sentence += "- You will reach a minimum of {}% battery in {}.\n".format(soc_min_percent, self.duration_string(soc_min_minute - self.minutes_now))

        sentence += self.car_charging_now_sentence()

        sentence += self.get_additional_load_text()

        charge_window_n_next = self.get_next_charge_window(self.minutes_now)
        export_window_n_next = self.get_next_export_window(self.minutes_now)
        if charge_window_n < 0 and charge_window_n_next >= 0:
            charge_type = self.get_charge_type(self.charge_limit_best[charge_window_n_next])
            car_charging_kwh = self.car_charge_slot_kwh(self.charge_window_best[charge_window_n_next]["start"], self.charge_window_best[charge_window_n_next]["end"])

            sentence += "- Your next {} slot will be in {} where import rates will be {}".format(
                charge_type, self.duration_string(self.charge_window_best[charge_window_n_next]["start"] - self.minutes_now), self.get_rate_text(self.charge_window_best[charge_window_n_next]["start"], export=False, with_value=True)
            )
            if car_charging_kwh > 0:
                sentence += " and your car will be charged with {} kWh.\n".format(car_charging_kwh)
            else:
                sentence += ".\n"

        elif charge_window_n < 0:
            sentence += "- No charging is planned.\n"

        if export_window_n < 0 and export_window_n_next >= 0:
            export_type = self.get_export_type(self.export_limits_best[export_window_n_next])
            sentence += "- Your next {} slot will be in {} where export rates will be {}.\n".format(
                export_type, self.duration_string(self.export_window_best[export_window_n_next]["start"] - self.minutes_now), self.get_rate_text(self.export_window_best[export_window_n_next]["start"], export=True, with_value=True)
            )

        if publish:
            # Existing HTML version used by the classic Predbat interface.
            self.text_plan = self.get_text_plan_html(sentence)

            # Keep the original textual version as well so that newer
            # interfaces can consume it without having to parse HTML.
            self.text_plan_raw = sentence

        return sentence

    def curtail_solar_rate(self):
        """
        The rate that turns the solar off or limits it in the current curtail mode (see curtail_control_slot()): the
        "export" rate in solar_production_off, and the "import" rate in curtail_excess_and_negative_buy.
        """
        return "export" if self.curtail_mode == CURTAIL_MODE_SOLAR_OFF else "import"

    def curtail_text_sentence(self):
        """
        One line for the textual plan on curtailment at a negative price (issue #3986): what is curtailed now and for
        how long, or else when the next curtailment starts. Empty when curtail_on_negative_export_price is off or the
        next 24 hours have none.
        """
        if self.curtail_mode == CURTAIL_MODE_OFF:
            return ""
        slots = self.curtail_control_slots()
        if not slots:
            return ""

        def call(slot):
            return ("solar", slot["solar"]) if slot["solar"] != CURTAIL_SOLAR_OFF else ("export", slot["export"])

        def rate_text(rate):
            return "{}{}".format(dp2(rate), self.currency_symbols[1])

        solar_rate = self.curtail_solar_rate()

        now = slots[0]
        if call(now)[1] != CURTAIL_EXPORT_OFF:
            end = next((slot["minute"] for slot in slots[1:] if call(slot) != call(now)), slots[-1]["minute"] + PREDICT_STEP)
            duration = self.duration_string(end - self.minutes_now)
            if now["solar"] == CURTAIL_SOLAR_HEADROOM:
                return "- Solar is limited to {} kW for the next {} while the grid charges the battery at a negative import rate ({}).\n".format(dp1(now["pv_limit_w"] / 1000.0), duration, rate_text(now["rate_import"]))
            if now["solar"] == CURTAIL_SOLAR_OFF_FULL:
                return "- Solar is turned off for the next {} because the {} rate is negative ({}).\n".format(duration, solar_rate, rate_text(now["rate_" + solar_rate]))
            if now["export"] == CURTAIL_EXPORT_FILLING:
                return "- The export rate is negative ({}): for the next {} solar still goes to the grid while the battery fills, then export is curtailed.\n".format(rate_text(now["rate_export"]), duration)
            return "- Export is curtailed for the next {} because the export rate is negative ({}).\n".format(duration, rate_text(now["rate_export"]))

        before, upcoming = next(((before, slot) for before, slot in zip(slots, slots[1:]) if call(slot)[1] != CURTAIL_EXPORT_OFF), (None, None))
        if upcoming is None:
            return ""
        duration = self.duration_string(upcoming["minute"] - self.minutes_now)
        if upcoming["solar"] != CURTAIL_SOLAR_OFF:
            action = "limited" if upcoming["solar"] == CURTAIL_SOLAR_HEADROOM else "turned off"
            rate = rate_text(upcoming["rate_" + solar_rate])
            if before["rate_" + solar_rate] < 0:
                # The rate is negative already, so what changes is the charge window that curtail_excess_and_negative_buy waits for
                return "- Solar will be {} in {} when a charge window starts at a negative import rate ({}).\n".format(action, duration, rate)
            return "- Solar will be {} in {} when the {} rate turns negative ({}).\n".format(action, duration, solar_rate, rate)
        return "- Export will be curtailed in {} when the export rate turns negative ({}).\n".format(duration, rate_text(upcoming["rate_export"]))

    def get_charge_rate_kw(self, charge_window_n, minute_start, minute_relative_start, pv_forecast_minute_step):
        """
        Work out the actual planned charge rate (kW) for a charge_window_best slot. Unlike export,
        which stores a fixed reduced rate in the fractional part of export_limits_best, low power
        charging (set_charge_low_power) throttles the rate dynamically minute-by-minute, so it has
        to be recomputed the same way the prediction engine works it out (find_charge_rate()), and
        then capped at the inverter limit as the prediction does (GH#5394).
        """
        window = self.charge_window_best[charge_window_n]
        soc = self.predict_soc_best.get(minute_relative_start, self.soc_kw)
        pv_window_kwh = 0.0
        if self.set_charge_low_power:
            window_end_rel = min(window["end"] - self.minutes_now, self.forecast_minutes)
            pv_window_kwh = sum(pv_forecast_minute_step.get(m, 0.0) for m in range(minute_relative_start, window_end_rel, PREDICT_STEP))
        _, charge_rate_now_curve = find_charge_rate(
            minute_start,
            soc,
            window,
            self.charge_limit_best[charge_window_n],
            self.battery_rate_max_charge,
            self.soc_max,
            rate_grid_curve(self.rate_grids()[0], self.battery_temperature, rated=self.battery_rate_max_charge),
            self.set_charge_low_power,
            self.charge_low_power_margin,
            self.battery_rate_min,
            self.battery_rate_max_scaling,
            self.battery_loss,
            None,
            pv_window_kwh=pv_window_kwh,
            low_power_pv_threshold_w=self.low_power_pv_threshold_w,
            solar_full_rate=self.set_charge_low_power_solar_full_rate,
        )
        # The prediction then clamps the grid side of the charge at the inverter limit (less inverter
        # losses); a hybrid can add DC-coupled PV on top of that, an AC-coupled inverter cannot.
        charge_rate_limit = self.inverter_limit * self.inverter_loss
        if self.inverter_hybrid:
            charge_rate_limit += pv_forecast_minute_step.get(minute_relative_start, 0.0) / PREDICT_STEP
        charge_rate_now_curve = min(charge_rate_now_curve, charge_rate_limit)
        return dp2(charge_rate_now_curve * MINUTE_WATT / 1000.0)

    def plan_scenario_sources(self):
        """
        The final plan's PV10 and PV90 runs to show beside the expected one (#5871), keyed by scenario.

        Each entry is (soc by minute, metric by minute, PV step, load step). The PV and load come from the same step
        arrays the plan's scenario runs used, not the caller's, so a row never pairs a scenario's SoC with PV it
        wasn't simulated against. A scenario the plan is not scored
        against is left out: PV10 at a zero weight (its run is still made, for the Best10 chart), and PV90 at a zero
        weight, when it is not run and its SoC series is empty.
        """
        sources = {}
        if self.predict_soc_best10 and self.pv_metric10_weight > 0:
            sources["10"] = (self.predict_soc_best10, self.predict_metric_best10, self.pv_forecast_minute10_step, self.load_minutes_step10)
        if self.predict_soc_best90:
            sources["90"] = (self.predict_soc_best90, self.predict_metric_best90, self.pv_forecast_minute90_step, self.load_minutes_step90)
        return sources

    def plan_local_stamp(self, minute):
        """
        The instant minute real minutes after midnight_utc, in the configured timezone

        midnight_utc carries the UTC offset of the run that built it (now with the clock set to 00:00), so
        midnight_utc + timedelta(minutes=minute) prints that one offset's wall clock for every slot. Across a clock change
        the slots on the other side were labelled an hour out (GH#1566): adding the minutes in UTC and converting back gives
        the wall clock the slot really has. The UTC add is right even after the change, when midnight_utc is an hour away
        from the real start of the day, because the minute keys count from the same midnight_utc anchor.
        """
        return (self.midnight_utc.astimezone(timezone.utc) + timedelta(minutes=minute)).astimezone(self.local_tz)

    def plan_row_scenarios(self, scenario_sources, minute_relative_start, minute_relative_slot_end, expected):
        """
        A plan row's values under each other scenario, in PLAN_SCENARIO_FIELDS order (#5871).

        expected is the row's own values in the same order. A scenario whose values all match them, at the
        precision the table shows, is left out, so rows where the scenarios agree carry nothing extra.
        Returns a dict keyed by scenario, or None when every scenario matches.
        """
        result = {}
        for key, (soc, metric, pv_step, load_step) in scenario_sources.items():
            pv = 0.0
            load = 0.0
            for offset in range(minute_relative_start, minute_relative_slot_end, PREDICT_STEP):
                pv += pv_step.get(offset, 0.0)
                load += load_step.get(offset, 0.0)
            metric_start = metric.get(minute_relative_start, 0.0)
            metric_end = metric.get(minute_relative_slot_end, metric_start)
            # + 0.0 turns a rounded -0.0 into 0.0, so it compares equal and reads cleanly
            values = [calc_percent_limit(soc.get(minute_relative_start, 0.0), self.soc_max), dp2(pv) + 0.0, dp2(load) + 0.0, dp2((metric_end - metric_start) / 100.0) + 0.0, dp2(metric_start / 100.0) + 0.0]
            if values != expected:
                result[key] = values
        return result or None

    def plan_scenario_soc_title(self, soc_percent, row_scenarios):
        """
        A title attribute listing a plan row's SoC in every scenario, one per line (#5871).

        Returns "" when the row carries no scenarios or every scenario shows the same SoC. The web UI builds the same
        tooltip, and those for the PV, load, cost and total cells, with scenarioTitle() in web_helper.py.
        """
        if not row_scenarios:
            return ""
        socs = [("Expected", soc_percent)] + [(PLAN_SCENARIO_NAMES[key], scenario[0]) for key, scenario in sorted(row_scenarios.items())]
        if all(value == soc_percent for _, value in socs):
            return ""
        # One scenario per line - &#10; is a line break inside a title attribute
        return ' title="' + "&#10;".join("{} {}%".format(label, value) for label, value in socs) + '"'

    def publish_html_plan(
        self, pv_forecast_minute_step, pv_forecast_minute_step10, load_minutes_step, load_minutes_step10, end_record, publish=True, prediction=None, car_hold_minutes=None, status_warnings=None, show_scenarios=False, curtail_control=False
    ):
        """
        Publish the current plan in HTML format

        show_scenarios adds the final plan's PV10 and PV90 outcomes to each row: a SoC tooltip in the HTML, and
        per-row lists in the JSON that the web UI turns into tooltips (#5871). Only the live plan passes it - the History, compare and debug-pass
        tables have no matching scenario runs.

        car_hold_minutes, when given, is the set of plan minutes whose recorded status was "Hold for car":
        the Yesterday actual-history table shows measured SoC, so its car icon comes from what happened
        rather than from predict_car_hold_best (see plan_row_holding_for_car()).

        status_warnings maps plan minutes to the warning or error Predbat reported then. Only the
        History view passes it, to flag the slots whose recorded state ran alongside a problem.

        curtail_control adds each JSON row's curtail_export and curtail_solar calls, the same per-slot states
        the curtail sensors publish (issue #3986), so the web UI can show them beside the battery action. Only
        the live plan passes it, and only rows of a plan with curtail_on_negative_export_price on carry them.
        """
        html = ""
        plan_debug = self.plan_debug
        mode = self.predbat_mode
        if self.set_read_only:
            if self.set_read_only_axle:
                mode += " (read only - Axle)"
            else:
                mode += " (read only)"
        if self.debug_enable:
            mode += " (debug)"
        html += "<table>"
        html += "<tr>"
        html += self.get_html_plan_header(plan_debug)
        # Use plan_interval_minutes instead of hardcoded 30
        minute_now_align = int(self.minutes_now / self.plan_interval_minutes) * self.plan_interval_minutes
        end_plan = min(end_record, self.forecast_minutes) + minute_now_align
        rowspan = 0
        in_span = False
        start_span = False
        cell_style = 'style="padding: 4px;"'
        pv_total = 0
        load_total = 0
        xload_total = 0
        car_total = 0
        raw_plan = {}
        raw_plan["rows"] = []
        scenario_sources = self.plan_scenario_sources() if show_scenarios else {}
        if scenario_sources:
            raw_plan["scenario_fields"] = PLAN_SCENARIO_FIELDS
            raw_plan["scenario_names"] = {key: PLAN_SCENARIO_NAMES[key] for key in scenario_sources}

        import_cost_threshold = self.rate_import_cost_threshold
        export_cost_threshold = self.rate_export_cost_threshold

        if self.rate_best_cost_threshold_charge:
            import_cost_threshold = self.rate_best_cost_threshold_charge
        if self.rate_best_cost_threshold_export:
            export_cost_threshold = self.rate_best_cost_threshold_export

        def import_rate_color(rate):
            """Colour an import rate the same way as the plan's own Import p column (blue/green/yellow/red)."""
            if rate <= 0:
                return "#74C1FF"
            elif rate <= import_cost_threshold:
                return "#3AEE85"
            elif rate > (import_cost_threshold * 1.5):
                return "#F18261"
            return "#FFFFAA"

        raw_plan["import_cost_threshold"] = import_cost_threshold
        raw_plan["export_cost_threshold"] = export_cost_threshold
        # Reason templates are shared by the legacy and modern plan views. Replace the
        # historical pence label once here so every client receives the configured minor unit.
        raw_plan["reason_templates"] = {code: template.replace("p/kWh", "{}/kWh".format(self.currency_symbols[1])) for code, template in REASON_TEMPLATES.items()}

        raw_plan["description"] = [line.strip()[2:] if line.strip().startswith("- ") else line.strip() for line in self.text_plan_raw.splitlines() if line.strip()]

        raw_plan["currency_symbols"] = self.currency_symbols
        raw_plan["currency_code"] = self.get_currency_code()
        raw_plan["soc"] = prediction.soc_kw if prediction is not None else self.soc_kw
        raw_plan["soc_max"] = prediction.soc_max if prediction is not None else self.soc_max
        raw_plan["reserve"] = self.reserve
        raw_plan["metric_battery_cycle"] = self.metric_battery_cycle
        raw_plan["time"] = self.midnight_utc.strftime(TIME_FORMAT)
        raw_plan["timezone"] = getattr(self.local_tz, "zone", self.args.get("timezone", "Europe/London"))
        raw_plan["mode"] = mode
        raw_plan["plan_debug"] = plan_debug
        raw_plan["plan_daily_cost"] = self.get_arg("plan_daily_cost", False)
        raw_plan["forecast_minutes"] = self.forecast_minutes
        raw_plan["end_record"] = end_record
        raw_plan["end_plan"] = end_plan
        raw_plan["num_cars"] = self.num_cars
        raw_plan["iboost_enable"] = self.iboost_enable
        raw_plan["carbon_enable"] = self.carbon_enable
        raw_plan["manual_load_value"] = self.get_arg("manual_load_value", 0.5)

        # Per-step curtailment calls from now, indexed by (minute - minutes_now) // PREDICT_STEP
        curtail_slots = []
        if curtail_control and self.curtail_mode != CURTAIL_MODE_OFF:
            curtail_slots = self.curtail_control_slots(hours=self.forecast_minutes // 60 + 1)

        rate_start = self.midnight_utc
        for minute in range(minute_now_align, end_plan, self.plan_interval_minutes):
            minute_relative = minute - self.minutes_now
            minute_relative_start = max(minute_relative, 0)
            minute_start = minute_relative_start + self.minutes_now
            minute_relative_end = minute_relative + self.plan_interval_minutes
            minute_end = minute_relative_end + self.minutes_now
            minute_relative_slot_end = min(minute_relative_end, self.forecast_minutes - PREDICT_STEP)

            minute_timestamp = self.plan_local_stamp(minute_relative_start + self.minutes_now)

            rate_start = minute_timestamp
            # From minute_start, not the aligned interval start: the first row covers now to the end of its
            # interval, like its times and kWh, and a rate that changed earlier in the interval (a cancelled
            # Intelligent dispatch, say) no longer applies to it. Every later row starts on its interval anyway.
            rate_value_import = dp2(self.rate_import.get(minute_start, 0))
            rate_value_export = dp2(self.rate_export.get(minute_start, 0))
            # Default to a single value; overridden to a "{min}-{max}" range below when this row
            # turns out to be the first of a merged/rowspan cell whose minutes span more than one
            # distinct rate - only the first row of a span is ever actually rendered as a tooltip.
            rate_text_import = "{:.2f}".format(rate_value_import)
            rate_text_export = "{:.2f}".format(rate_value_export)
            charge_window_n = -1
            export_window_n = -1
            periods_left = int((end_plan - minute + self.plan_interval_minutes - 1) / self.plan_interval_minutes)

            show_limit = ""

            for try_minute in range(minute_start, minute_end, PREDICT_STEP):
                charge_window_n = self.in_charge_window(self.charge_window_best, try_minute)
                if charge_window_n >= 0 and self.charge_limit_best[charge_window_n] == 0:
                    charge_window_n = -1
                if charge_window_n >= 0:
                    break

            for try_minute in range(minute_start, minute_end, PREDICT_STEP):
                export_window_n = self.in_charge_window(self.export_window_best, try_minute)
                if export_window_n >= 0 and export_mode_of(self.export_limits_best[export_window_n]) == EXPORT_MODE_IDLE:
                    export_window_n = -1
                if export_window_n >= 0:
                    break

            start_span = False
            if in_span:
                rowspan = max(rowspan - 1, 0)
                if rowspan == 0:
                    in_span = False

            if charge_window_n >= 0 and not in_span:
                charge_end_minute = self.charge_window_best[charge_window_n]["end"]
                discharge_intersect = -1
                for try_minute in range(minute_start, charge_end_minute, PREDICT_STEP):
                    discharge_intersect = self.in_charge_window(self.export_window_best, try_minute)
                    if discharge_intersect >= 0 and export_mode_of(self.export_limits_best[discharge_intersect]) == EXPORT_MODE_IDLE:
                        discharge_intersect = -1
                    if discharge_intersect >= 0:
                        break
                if discharge_intersect >= 0:
                    charge_end_minute = min(charge_end_minute, self.export_window_best[discharge_intersect]["start"])

                # The span drawn ends at the last whole row before the window ends, is cut by an export or leaves the plan
                span_end = minute + min(int((charge_end_minute - minute) / self.plan_interval_minutes), periods_left) * self.plan_interval_minutes

                # A window that charges up to its target and then holds there ends this span at the earliest slot
                # boundary from which SoC stays at the target to the span's end, so the rest starts its own span and
                # is labelled HoldChrg rather than Chrg (#5990). Staying there is the test the HoldChrg label applies.
                if export_window_n < 0:
                    held_from = None
                    lowest_percent = float("inf")
                    check_minute = span_end - self.minutes_now
                    for split_minute in reversed(range(minute, span_end, self.plan_interval_minutes)):
                        while check_minute >= max(split_minute - self.minutes_now, minute_relative_start):
                            lowest_percent = min(lowest_percent, calc_percent_limit(self.predict_soc_best.get(check_minute, 0.0), self.soc_max))
                            check_minute -= PREDICT_STEP
                        if not self.charge_window_held(charge_window_n, lowest_percent):
                            break
                        held_from = split_minute
                    # Held from the first row means the whole span is held, so there is nothing to split
                    if held_from is not None and held_from > minute:
                        span_end = held_from
                        charge_end_minute = held_from

                rowspan = int((span_end - minute) / self.plan_interval_minutes)
                if rowspan > 1 and (export_window_n < 0):
                    in_span = True
                    start_span = True
                    # Judge the label on the span drawn, not the whole window
                    minute_relative_end = span_end - self.minutes_now
                    rate_text_import = self.rate_range_text(self.rate_import, minute_start, charge_end_minute, rate_value_import)
                else:
                    rowspan = 0

            if export_window_n >= 0 and not in_span:
                export_end_minute = self.export_window_best[export_window_n]["end"]
                rowspan = min(int((export_end_minute - minute) / self.plan_interval_minutes), periods_left)
                start = self.export_window_best[export_window_n]["start"]
                if start <= minute and rowspan > 1 and (charge_window_n < 0):
                    in_span = True
                    start_span = True
                    # Judge the label on the span drawn, not the whole window
                    minute_relative_end = minute + rowspan * self.plan_interval_minutes - self.minutes_now
                    rate_text_export = self.rate_range_text(self.rate_export, minute_start, export_end_minute, rate_value_export)
                else:
                    rowspan = 0

            in_alert = self.alert_active_keep.get(minute, 0) > 0
            in_manual_soc = self.manual_soc_keep.get(minute, 0) > 0
            # A 0% ceiling is a real target (empty the battery), so mark by presence rather than value
            in_manual_soc_max = minute in self.manual_soc_max_keep

            pv_forecast = 0
            load_forecast = 0
            pv_forecast10 = 0
            load_forecast10 = 0
            extra_forecast_array = [0 for i in range(len(self.load_forecast_array))]
            for offset in range(minute_relative_start, minute_relative_slot_end, PREDICT_STEP):
                pv_forecast += pv_forecast_minute_step.get(offset, 0.0)
                load_forecast += load_minutes_step.get(offset, 0.0)
                pv_forecast10 += pv_forecast_minute_step10.get(offset, 0.0)
                load_forecast10 += load_minutes_step10.get(offset, 0.0)
                id = 0
                for xload in self.load_forecast_array:
                    for step in range(PREDICT_STEP):
                        extra_forecast_array[id] += self.get_from_incrementing(xload, offset + self.minutes_now + step, backwards=False)
                    id += 1

            pv_forecast = dp2(pv_forecast)
            load_forecast = dp2(load_forecast)
            pv_forecast10 = dp2(pv_forecast10)
            load_forecast10 = dp2(load_forecast10)
            pv_total += pv_forecast
            load_total += load_forecast

            raw_pv_forecast = pv_forecast
            raw_load_forecast = load_forecast
            raw_pv_total = pv_total
            raw_load_total = load_total

            extra_forecast = ""
            extra_forecast_total = 0
            for value in extra_forecast_array:
                if extra_forecast:
                    extra_forecast += ", "
                extra_forecast += str(dp2(value))
                extra_forecast_total += value
            xload_total += extra_forecast_total

            raw_extra_forecast = extra_forecast
            raw_extra_forecast_total = dp2(xload_total)

            soc_percent = calc_percent_limit(self.predict_soc_best.get(minute_relative_start, 0.0), self.soc_max)
            soc_percent_end = calc_percent_limit(self.predict_soc_best.get(minute_relative_slot_end, 0.0), self.soc_max)
            soc_min_window = self.soc_max
            soc_max_window = 0
            for minute_check in range(minute_relative_start, minute_relative_end + PREDICT_STEP, PREDICT_STEP):
                soc_min_window = min(self.predict_soc_best.get(minute_check, 0), soc_min_window)
                soc_max_window = max(self.predict_soc_best.get(minute_check, 0), soc_max_window)
            soc_percent_min_window = calc_percent_limit(soc_min_window, self.soc_max)
            soc_percent_max_window = calc_percent_limit(soc_max_window, self.soc_max)

            soc_change = self.predict_soc_best.get(minute_relative_slot_end, 0.0) - self.predict_soc_best.get(minute_relative_start, 0.0)
            metric_start = self.predict_metric_best.get(minute_relative_start, 0.0)
            metric_end = self.predict_metric_best.get(minute_relative_slot_end, metric_start)
            metric_change = metric_end - metric_start
            row_scenarios = None
            if scenario_sources:
                row_expected = [soc_percent, raw_pv_forecast, raw_load_forecast, dp2(metric_change / 100.0), dp2(metric_start / 100.0)]
                row_scenarios = self.plan_row_scenarios(scenario_sources, minute_relative_start, minute_relative_slot_end, row_expected)

            # Raw state for raw plan
            raw_state = "Demand"
            raw_state_target = ""
            raw_state_override = ""
            reason_parts = []

            soc_sym = ""
            if abs(soc_change) < 0.05:
                soc_sym = "&rarr;"
            elif soc_change >= 0:
                soc_sym = "&nearr;"
            else:
                soc_sym = "&searr;"

            # The discharge hold for a charging car, so the row explains a held SoC with the same "Hold for
            # car" execute.py shows live. A charge or export row replaces this state and reason below (a split
            # row checks its own pre-export segment), so only a Demand row needs it.
            holding_for_car = charge_window_n < 0 and export_window_n < 0 and self.plan_row_holding_for_car(minute_start, minute_end, car_hold_minutes)

            state = "&#128663;" if holding_for_car else soc_sym
            state_color = "#FFFFFF"
            if minute in self.manual_demand_times:
                state += " &#8526;"
                raw_state_override = "Manual demand"

            if holding_for_car:
                demand_reason = {"code": "hold_for_car", "params": {}}
            elif soc_sym == "&nearr;":
                demand_reason = {"code": "demand_rising", "params": {}}
            elif soc_sym == "&searr;":
                demand_reason = {"code": "demand_falling", "params": {}}
            else:
                demand_reason = {"code": "demand_steady", "params": {}}
            if raw_state_override == "Manual demand":
                demand_reason = [demand_reason, {"code": "manual_override_demand", "params": {}}]
            else:
                demand_reason = [demand_reason]

            pv_color = "#FFFFFF"
            load_color = "#FFFFFF"
            extra_color = "#FFFFFF"
            rate_color_import = "#FFFFAA"
            rate_color_export = "#FFFFFF"
            soc_color = "#3AEE85"
            pv_symbol = ""
            split = False
            raw_state_mixed = None

            if soc_percent < 20.0:
                soc_color = "#F18261"
            elif soc_percent < 50.0:
                soc_color = "#FFFF00"

            if pv_forecast >= 0.2:
                pv_color = "#FFAAAA"
                pv_symbol = "&#9728;"
            elif pv_forecast >= 0.1:
                pv_color = "#FFFF00"
                pv_symbol = "&#9728;"
            elif pv_forecast == 0.0:
                pv_forecast = "&#9866;"

            # Mark PV the plan expects to be held back under curtail_on_negative_export_price in lilac, so curtailed
            # solar is set apart from solar that is used or exported (issue #3986): only slots where some is actually
            # held back (see curtailed_pv_slot). Each step of the row is checked, as for curtail_export/curtail_solar, so
            # a rate that turns negative part-way through a row tints it with the badge. With the feature off this never
            # triggers, leaving the plan unchanged.
            if self.curtail_mode != CURTAIL_MODE_OFF and raw_pv_forecast > 0:
                planner_import, planner_export = self.planner_rates()
                for offset in range(minute_relative_start, minute_relative_slot_end, PREDICT_STEP):
                    step_minute = offset + self.minutes_now
                    step_window_n = self.in_charge_window(self.charge_window_best, step_minute)
                    step_in_charge_window = step_window_n >= 0 and self.charge_limit_best[step_window_n] != 0
                    step_clipped = self.predict_clipped_best.get(offset + PREDICT_STEP, 0) - self.predict_clipped_best.get(offset, 0)
                    if curtailed_pv_slot(self.curtail_mode, pv_forecast_minute_step.get(offset, 0.0), planner_export.get(step_minute, 0), planner_import.get(step_minute, 0), step_in_charge_window, round(step_clipped, 4)):
                        pv_color = PV_COLOR_CURTAILED
                        break

            pv_forecast = str(pv_forecast)
            if plan_debug and pv_forecast10 > 0.0:
                pv_forecast += " (%s)" % (str(pv_forecast10))

            if load_forecast >= 0.5:
                load_color = "#F18261"
            elif load_forecast >= 0.25:
                load_color = "#FFFF00"
            elif load_forecast > 0.0:
                load_color = "#AAFFAA"

            if extra_forecast_total >= 0.5:
                extra_color = "#F18261"
            elif extra_forecast_total >= 0.25:
                extra_color = "#FFFF00"
            elif extra_forecast_total > 0.0:
                extra_color = "#AAFFAA"

            load_forecast = str(load_forecast)

            if minute in self.manual_load_adjust:
                load_forecast += " &#8526;"

            if plan_debug and load_forecast10 > 0.0:
                load_forecast += " (%s)" % (str(load_forecast10))

            rate_color_import = import_rate_color(rate_value_import)  # blue for negative, then green, yellow and red

            if rate_value_export >= (1.5 * export_cost_threshold):
                rate_color_export = "#F18261"
            elif rate_value_export >= export_cost_threshold:
                rate_color_export = "#FFFFAA"
            elif rate_value_export > (0.5 * export_cost_threshold):
                rate_color_export = "#48deff"
            else:
                rate_color_export = "#dcdcdc"

            had_state = False

            if charge_window_n >= 0:
                limit = self.charge_limit_best[charge_window_n]
                limit_percent = self.charge_window_target_percent(charge_window_n)
                if limit > 0.0:
                    if self.is_freeze_charge(limit):
                        state = "FrzChrg&rarr;"
                        state_color = "#EEEEEE"
                        raw_state = "FrzChrg"
                        limit_percent = soc_percent
                        reason_parts.append({"code": "freeze_charge", "params": {"rate": rate_text_import, "threshold": "{:.2f}".format(import_cost_threshold)}})
                    elif self.charge_window_held(charge_window_n, soc_percent_min_window):
                        state = "HoldChrg&rarr;"
                        state_color = "#34DBEB"
                        raw_state = "HoldChrg"
                        reason_parts.append({"code": "hold_charge_at_target", "params": {"target_percent": limit_percent}})
                    else:
                        state = "Chrg&nearr;"
                        state_color = "#3AEE85"
                        raw_state = "Chrg"
                        rate_kw = self.get_charge_rate_kw(charge_window_n, minute_start, minute_relative_start, pv_forecast_minute_step)
                        reason_parts.append({"code": "charge_low_rate", "params": {"target_percent": limit_percent, "rate": rate_text_import, "rate_kw": "{:.2f}".format(rate_kw)}})

                    if self.charge_window_best[charge_window_n]["start"] in self.manual_charge_times:
                        state += " &#8526;"
                        raw_state_override = "Manual charge"
                        reason_parts.append({"code": "manual_override_charge", "params": {}})
                    elif self.charge_window_best[charge_window_n]["start"] in self.manual_freeze_charge_times:
                        state += " &#8526;"
                        raw_state_override = "Manual charge freeze"
                        reason_parts.append({"code": "manual_override_freeze_charge", "params": {}})
                    show_limit = str(limit_percent)
                    had_state = True
                    if plan_debug:
                        show_limit += " ({})".format(str(calc_percent_limit(limit, self.soc_max)))
                    raw_state_target = str(limit_percent)
            else:
                if export_window_n >= 0:
                    start = self.export_window_best[export_window_n]["start"]
                    if start > minute:
                        # This branch describes only the pre-export segment, so the car hold is
                        # judged on that segment rather than the whole row
                        holding_for_car_segment = self.plan_row_holding_for_car(minute_start, start, car_hold_minutes)

                        soc_change_this = self.predict_soc_best.get(max(start - self.minutes_now, 0), 0.0) - self.predict_soc_best.get(minute_relative_start, 0.0)
                        split_time_str = self.plan_local_stamp(start).strftime("%H:%M")
                        if holding_for_car_segment:
                            state = "&#128663;"
                            reason_parts.append({"code": "hold_for_car_before_export", "params": {"split_time": split_time_str}})
                        # Same near-flat tolerance as the whole-slot demand arrow above - testing
                        # soc_change_this >= 0 first would make the steady case unreachable and
                        # render a flat pre-window period as rising
                        elif abs(soc_change_this) < 0.05:
                            state = " &rarr;"
                            reason_parts.append({"code": "demand_before_export_steady", "params": {"split_time": split_time_str}})
                        elif soc_change_this >= 0:
                            state = " &nearr;"
                            reason_parts.append({"code": "demand_before_export_rising", "params": {"split_time": split_time_str}})
                        else:
                            state = " &searr;"
                            reason_parts.append({"code": "demand_before_export_falling", "params": {"split_time": split_time_str}})
                        state_color = "#FFFFFF"
                        show_limit = ""
                        had_state = True

            if export_window_n >= 0:
                limit = self.export_limits_best[export_window_n]
                # The displayed target is the SoC percentage the instruction aims at, not the
                # instruction itself - a mode carries no target, hence the None
                target = export_target_of(limit)
                if "target" in self.export_window_best[export_window_n]:
                    stored_target = self.export_window_best[export_window_n]["target"]
                    # A replayed debug dump can carry the instruction itself here, from before the
                    # window target was stored as a plain number - take the target out of it. The
                    # normal case is already a plain number, and must stay one: export_limit_from_stored
                    # treats its input as a packed limit, not a target percentage, so running an
                    # ordinary target through it misreads 47.0 as a packed instruction and can hand
                    # back None (GH copilot review #5047 - fixed a raise here, introduced a None).
                    if isinstance(stored_target, (tuple, list, dict)):
                        target = export_target_of(export_limit_from_stored(stored_target))
                    else:
                        target = stored_target

                if export_mode_of(limit) == EXPORT_MODE_FREEZE:  # freeze exporting
                    if not had_state:
                        state = ""
                    if state:
                        state += "</td><td bgcolor=#AAAAAA " + cell_style + ">"  # charging and freeze exporting in same slot, split the state into two
                        split = True
                    else:
                        state_color = "#AAAAAA"
                    state += "FrzExp&rarr;"
                    raw_state = "FrzExp"
                    show_limit = ""  # suppress displaying the limit (of 99) when freeze exporting as its a meaningless number
                    reason_parts.append({"code": "freeze_export", "params": {}})
                elif export_mode_of(limit) != EXPORT_MODE_IDLE:
                    if not had_state:
                        state = ""
                    if state:
                        state += "</td><td bgcolor=#FFFF00 " + cell_style + ">"  # charging and exporting in the same slot, split the state into two
                        split = True
                    else:
                        state_color = "#FFFF00"
                    if target is not None and target > soc_percent_max_window:
                        state += "HoldExp&searr;"
                        raw_state = "HoldExp"
                        reason_parts.append({"code": "hold_export_unreachable", "params": {"target_percent": dp2(target)}})
                    else:
                        state += "Exp&searr;"
                        raw_state = "Exp"
                        export_rate_adjust = export_power_of(limit)
                        rate_kw = dp2(self.battery_rate_max_export * export_rate_adjust * MINUTE_WATT / 1000.0)
                        export_limit_kw = dp2(self.export_limit * MINUTE_WATT / 1000.0)
                        if export_limit_kw < rate_kw:
                            # The discharge command is above the grid connection cap, which the model already clips export to (#6844)
                            reason_parts.append({"code": "export_high_rate_limited", "params": {"target_percent": dp2(target), "rate": rate_text_export, "rate_kw": "{:.2f}".format(rate_kw), "export_limit_kw": "{:.2f}".format(export_limit_kw)}})
                        else:
                            reason_parts.append({"code": "export_high_rate", "params": {"target_percent": dp2(target), "rate": rate_text_export, "rate_kw": "{:.2f}".format(rate_kw)}})
                    show_limit = str(dp2(target))
                    raw_state_target = str(dp2(target))

                    if export_power_of(limit) < FULL_EXPORT_POWER:
                        # Snail symbol
                        state += "&#x1F40C;"

                    if plan_debug:
                        show_limit += " ({})".format(dp2(export_limit_sort_key(limit)))

                if self.export_window_best[export_window_n]["start"] in self.manual_export_times:
                    state += " &#8526;"
                    raw_state_override = "Manual export"
                    reason_parts.append({"code": "manual_override_export", "params": {}})
                elif self.export_window_best[export_window_n]["start"] in self.manual_freeze_export_times:
                    state += " &#8526;"
                    raw_state_override = "Manual export freeze"
                    reason_parts.append({"code": "manual_override_freeze_export", "params": {}})

            # A history slot can hold more than one state - Predbat re-runs every few minutes and a
            # manual override can land on any minute - but a row shows exactly one. Mark a collapsed
            # slot with an asterisk and list what actually happened in the row's reasons, which is a
            # list and so copes with all six states a 30 minute slot can hold, unlike the two-way
            # state/state2 split cell (#4843). Only calculate_yesterday()'s reconstruction sets
            # "mixed" - forward plan windows never carry it, so the live plan is untouched.
            mixed_states = []
            if charge_window_n >= 0:
                mixed_states += self.charge_window_best[charge_window_n].get("mixed", [])
            if export_window_n >= 0:
                mixed_states += self.export_window_best[export_window_n].get("mixed", [])
            if mixed_states:
                state += "*"
                raw_state_mixed = [entry.capitalize() for entry in mixed_states]
                reason_parts.append({"code": "mixed_slot_states", "params": {"states": ", ".join(raw_state_mixed)}})

            # Flag a History slot that ran alongside a warning or error. The state shown is still the
            # one Predbat executed; the flag says something else needed attention at the time.
            warning_reasons = []
            if status_warnings:
                slot_warnings = []
                for try_minute in range(minute_start, minute_end):
                    warning_text = status_warnings.get(try_minute)
                    if warning_text and warning_text not in slot_warnings:
                        slot_warnings.append(warning_text)
                if slot_warnings:
                    state += " &#128681;"
                    warning_reasons.append({"code": "status_warning", "params": {"warnings": "; ".join(slot_warnings)}})

            # Alert
            if in_alert:
                soc_sym = "&#127785; " + soc_sym
            if in_manual_soc:
                soc_sym = "&#9998; " + soc_sym
            if in_manual_soc_max:
                soc_sym = "&#11015; " + soc_sym

            # Import and export rates -> to string
            adjust_type = self.rate_import_replicated.get(minute_start, None)
            adjust_symbol = self.adjust_symbol(adjust_type)
            if adjust_symbol:
                rate_str_import = "<i>%02.02f %s</i>" % (rate_value_import, adjust_symbol)
            else:
                rate_str_import = "%02.02f" % (rate_value_import)

            if plan_debug:
                rate_str_import += " (%02.02f)" % (self.loss_adjusted_import_rate(rate_value_import))

            if charge_window_n >= 0:
                rate_str_import = "<b>" + rate_str_import + "</b>"

            adjust_type = self.rate_export_replicated.get(minute_start, None)
            adjust_symbol = self.adjust_symbol(adjust_type)
            if adjust_symbol:
                rate_str_export = "<i>%02.02f %s</i>" % (rate_value_export, adjust_symbol)
            else:
                rate_str_export = "%02.02f" % (rate_value_export)

            if plan_debug:
                rate_str_export += " (%02.02f)" % (self.loss_adjusted_export_rate(rate_value_export))

            if export_window_n >= 0:
                rate_str_export = "<b>" + rate_str_export + "</b>"

            # Total cost at start of slot, add leading minus if negative
            if metric_start >= 0:
                total_str = self.currency_symbols[0] + "%02.02f" % (metric_start / 100.0)
            else:
                total_str = "-" + self.currency_symbols[0] + "%02.02f" % (abs(metric_start) / 100.0)

            # Cost predicted for this slot
            if metric_change >= 10.0:
                cost_str = "+%d %s " % (int(metric_change), self.currency_symbols[1])
                cost_str += " &nearr;"
                cost_color = "#F18261"
            elif metric_change >= 0.5:
                cost_str = "+%d %s " % (int(metric_change), self.currency_symbols[1])
                cost_str += " &nearr;"
                cost_color = "#FFFF00"
            elif metric_change <= -0.5:
                cost_str = "-%d %s " % (int(abs(metric_change)), self.currency_symbols[1])
                cost_str += " &searr;"
                cost_color = "#3AEE85"
            else:
                cost_str = " &rarr;"
                cost_color = "#FFFFFF"

            # Car charging?
            car_rate = None
            car_charging_cancelled = 0.0
            if self.num_cars > 0:
                car_charging_kwh = self.car_charge_slot_kwh(minute_start, minute_end)
                car_total += car_charging_kwh
                # A slot dynamic load cancelled (the car is not charging) is not planned for, but is still
                # shown with a "?" so the car's own plan stays visible - alongside another car's live
                # charging in the same step, not only when no car is charging
                car_charging_cancelled = self.car_charge_slot_kwh_cancelled(minute_start, minute_end)
                if car_charging_kwh > 0.0:
                    car_charging_str = str(car_charging_kwh)
                    if car_charging_cancelled > 0.0:
                        car_charging_str += " +" + str(car_charging_cancelled) + "?"
                    car_color = "FFFF00"
                    car_rate = self.car_charge_slot_rate(minute_start, minute_end)
                elif car_charging_cancelled > 0.0:
                    car_charging_str = str(car_charging_cancelled) + "?"
                    car_color = "#FFFFCC"
                else:
                    car_charging_str = "&#9866;"
                    car_color = "#FFFFFF"

            # The car's own rate can diverge from the general household rate once its IOG dispatch
            # cap is used up for the day - the car falls back to the peak rate while the house keeps
            # its real (possibly still cheap) rate for the same clock-time (batpred#4646). Split the
            # Import p cell to show both when that happens.
            rate_split = car_rate is not None and abs(car_rate - rate_value_import) > 0.01
            if rate_split:
                car_rate_color = import_rate_color(car_rate)

            # iBoost
            iboost_amount_str = "&#9866;"
            iboost_color = "#FFFFFF"
            if self.iboost_enable:
                iboost_amount = self.predict_iboost_best.get(minute_relative_start, 0)
                iboost_amount_end = self.predict_iboost_best.get(minute_relative_slot_end, 0)
                iboost_amount_prev = self.predict_iboost_best.get(minute_relative_slot_end - PREDICT_STEP, 0)
                if iboost_amount_prev > iboost_amount_end:
                    # Reset condition, scale to full slot size as last 5 minutes is missing in data
                    divide_by = max(minute_relative_slot_end - PREDICT_STEP - minute_relative_start, PREDICT_STEP)
                    iboost_change = (iboost_amount_prev - iboost_amount) * (minute_relative_slot_end - minute_relative_start) / divide_by
                else:
                    iboost_change = max(iboost_amount_end - iboost_amount, 0.0)
                if iboost_change > 0:
                    iboost_color = "#FFFF00"
                    iboost_amount_str = str(dp2(iboost_amount)) + " (+" + str(dp2(iboost_change)) + ")"
                else:
                    if iboost_amount > 0:
                        iboost_amount_str = str(dp2(iboost_amount))

            if self.carbon_enable:
                # Work out carbon intensity and carbon use
                carbon_amount = self.predict_carbon_best.get(minute_relative_start, 0)
                carbon_amount_end = self.predict_carbon_best.get(minute_relative_slot_end, carbon_amount)
                carbon_change = carbon_amount_end - carbon_amount
                carbon_change = dp2(carbon_change)
                carbon_intensity = dp0(self.carbon_intensity.get(minute_relative_start, 0))

                if carbon_intensity >= 450:
                    carbon_intensity_color = "#8B0000"
                elif carbon_intensity >= 290:
                    carbon_intensity_color = "#FF0000"
                elif carbon_intensity >= 200:
                    carbon_intensity_color = "#FFA500"
                elif carbon_intensity >= 120:
                    carbon_intensity_color = "#FFFF00"
                elif carbon_intensity >= 40:
                    carbon_intensity_color = "#90EE90"
                else:
                    carbon_intensity_color = "#00FF00"

                carbon_str = str(dp2(carbon_amount / 1000.0))
                if carbon_change >= 10:
                    carbon_str += " &nearr;"
                    carbon_color = "#FFAA00"
                elif carbon_change <= -10:
                    carbon_str += " &searr;"
                    carbon_color = "#00FF00"
                else:
                    carbon_str += " &rarr;"
                    carbon_color = "#FFFFFF"

            # Work out clipped
            clipped_amount = self.predict_clipped_best.get(minute_relative_start, 0)
            clipped_amount_end = self.predict_clipped_best.get(minute_relative_slot_end, clipped_amount)
            clipped_change = clipped_amount_end - clipped_amount
            clipped_change = dp2(clipped_change)
            if clipped_change == 0:
                clipped_str = "&#9866;"
            else:
                clipped_str = str(clipped_change)
            clipped_color = "#FFFFFF"
            if clipped_change >= 0.1:
                clipped_color = "#FFAA00"
            elif clipped_change >= 0.01:
                clipped_color = "#FFFF00"

            # Table row
            html += '<tr style="color:black">'
            html += "<td id=time bgcolor=#FFFFFF>" + rate_start.strftime("%a %H:%M") + "</td>"
            if rate_split:
                house_title = escape_html("House rate: {:.2f}{}/kWh".format(rate_value_import, self.currency_symbols[1]), quote=True)
                car_title = escape_html("Car rate: {:.2f}{}/kWh (differs from house rate)".format(car_rate, self.currency_symbols[1]), quote=True)
                html += "<td id=import data-minute=" + str(minute) + " data-rate=" + str(rate_value_import) + ' style="padding:0;">'
                html += '<div style="display:flex;">'
                html += '<div style="flex:1;padding:4px;background-color:' + rate_color_import + ';" title="' + house_title + '">' + str(rate_str_import) + "</div>"
                html += '<div style="flex:1;padding:4px;background-color:' + car_rate_color + ';" title="' + car_title + '">' + "{:.2f}".format(car_rate) + "</div>"
                html += "</div></td>"
            else:
                html += "<td id=import data-minute=" + str(minute) + " data-rate=" + str(rate_value_import) + " " + cell_style + " bgcolor=" + rate_color_import + ">" + str(rate_str_import) + " </td>"
            html += "<td id=export data-minute=" + str(minute) + " data-rate=" + str(rate_value_export) + " " + cell_style + " bgcolor=" + rate_color_export + ">" + str(rate_str_export) + " </td>"
            if start_span:
                if split:  # for slots that are both charging and exporting, just output the (split cell) state
                    html += "<td "
                else:  # otherwise (non-split slots), display the state spanning over two cells
                    html += "<td colspan=2 "
                html += cell_style + " "
                html += "rowspan=" + str(rowspan) + " bgcolor=" + state_color + ">" + state + "</td>"
                html += "<td rowspan=" + str(rowspan) + " bgcolor=#FFFFFF> " + show_limit + "</td>"
            elif not in_span:
                if split:
                    html += "<td "
                else:
                    html += "<td colspan=2 "
                html += cell_style + " "
                html += "bgcolor=" + state_color + ">" + state + "</td>"
                html += "<td bgcolor=#FFFFFF> " + show_limit + "</td>"
            html += "<td id=pv bgcolor=" + pv_color + ">" + str(pv_forecast) + pv_symbol + "</td>"
            html += "<td id=load data-minute=" + str(minute) + " bgcolor=" + load_color + ">" + str(load_forecast) + "</td>"
            if plan_debug:
                html += "<td id=clip bgcolor=" + clipped_color + ">" + clipped_str + "</td>"
            if plan_debug and self.load_forecast:
                html += "<td id=extra bgcolor=" + extra_color + ">" + str(extra_forecast) + "</td>"
            if self.num_cars > 0:  # Don't display car charging data if there's no car
                html += "<td id=car bgcolor=" + car_color + ">" + car_charging_str + "</td>"
            if self.iboost_enable:
                html += "<td bgcolor=" + iboost_color + ">" + iboost_amount_str + " </td>"
            # Only the SoC cell carries the scenario tooltip in the HTML, where it is repeated on every row; the web
            # UI builds tooltips for the other cells from the row's JSON (#5871)
            html += "<td id=soc data-minute=" + str(minute) + " bgcolor=" + soc_color + self.plan_scenario_soc_title(soc_percent, row_scenarios) + ">" + str(soc_percent) + soc_sym + "</td>"
            html += "<td id=cost bgcolor=" + cost_color + ">" + str(cost_str) + "</td>"
            html += "<td id=total_cost bgcolor=#FFFFFF>" + str(total_str) + "</td>"
            if self.carbon_enable:
                html += "<td id=carbon bgcolor=" + carbon_intensity_color + ">" + str(carbon_intensity) + " </td>"
                html += "<td id=total_carbon bgcolor=" + carbon_color + "> " + str(carbon_str) + " </td>"
            html += "</tr>\n"

            # Json row
            json_row = {}
            json_row["time"] = rate_start.strftime(TIME_FORMAT)
            json_row["slot_minute"] = minute  # aligned slot minute used by the override system
            json_row["import_rate"] = rate_value_import
            json_row["export_rate"] = rate_value_export
            import_rate_adjust_type = self.rate_import_replicated.get(minute)
            if import_rate_adjust_type is not None:
                json_row["import_rate_adjust_type"] = import_rate_adjust_type
            # Live plan only: the other views draw another day or tariff, which io_adjusted doesn't describe (#5567)
            if publish and self.io_adjusted.get(minute):
                json_row["import_rate_dispatch"] = True
            export_rate_adjust_type = self.rate_export_replicated.get(minute)
            if export_rate_adjust_type is not None:
                json_row["export_rate_adjust_type"] = export_rate_adjust_type
            if import_rate_adjust_type == "saving" or export_rate_adjust_type == "saving":
                json_row["rate_event_type"] = plan_rate_event_type(self, minute_start)
            # Add adjusted rates (always included for client-side debug toggle)
            json_row["import_rate_adjusted"] = dp2(self.loss_adjusted_import_rate(rate_value_import))
            json_row["export_rate_adjusted"] = dp2(self.loss_adjusted_export_rate(rate_value_export))
            json_row["state"] = raw_state
            json_row["state_target"] = raw_state_target
            json_row["state_override"] = raw_state_override
            json_row["state_mixed"] = raw_state_mixed
            json_row["state_html"] = state

            curtail_reasons = []
            if curtail_slots:
                # The row's strongest call: block over filling for export, off_full over headroom for solar
                row_slots = []
                for try_minute in range(minute_start, minute_end, PREDICT_STEP):
                    index = (try_minute - self.minutes_now) // PREDICT_STEP
                    if 0 <= index < len(curtail_slots):
                        row_slots.append(curtail_slots[index])
                export_states = {slot["export"] for slot in row_slots}
                solar_states = {slot["solar"] for slot in row_slots}
                pv_limits = [slot["pv_limit_w"] for slot in row_slots if slot["solar"] == CURTAIL_SOLAR_HEADROOM]
                json_row["curtail_export"] = next((state for state in (CURTAIL_EXPORT_BLOCK, CURTAIL_EXPORT_FILLING) if state in export_states), CURTAIL_EXPORT_OFF)
                json_row["curtail_solar"] = next((state for state in (CURTAIL_SOLAR_OFF_FULL, CURTAIL_SOLAR_HEADROOM) if state in solar_states), CURTAIL_SOLAR_OFF)
                # Put first: the battery reason alone can say the surplus goes to the grid when it is curtailed. The rate quoted is the
                # lowest over the steps that make the call, as a price can turn negative part-way through a row that opens positive
                if json_row["curtail_solar"] != CURTAIL_SOLAR_OFF:
                    # Only the rate the mode acts on: with both negative, the other can be the lower of the two
                    solar_rate = "rate_" + self.curtail_solar_rate()
                    curtail_rate = min(slot[solar_rate] for slot in row_slots if slot["solar"] == json_row["curtail_solar"])
                    params = {"curtail_rate": "{:.2f}".format(curtail_rate)}
                    if pv_limits:
                        params["pv_limit_kw"] = "{:.1f}".format(min(pv_limits) / 1000.0)
                    curtail_reasons.append({"code": "curtail_solar_" + json_row["curtail_solar"], "params": params})
                elif json_row["curtail_export"] != CURTAIL_EXPORT_OFF:
                    curtail_rate = min(slot["rate_export"] for slot in row_slots if slot["export"] == json_row["curtail_export"])
                    curtail_reasons.append({"code": "curtail_export_" + json_row["curtail_export"], "params": {"curtail_rate": "{:.2f}".format(curtail_rate)}})

            battery_reasons = reason_parts if reason_parts else demand_reason
            if curtail_slots and (json_row["curtail_export"] == CURTAIL_EXPORT_BLOCK or json_row["curtail_solar"] != CURTAIL_SOLAR_OFF):
                battery_reasons = [dict(reason, code="freeze_export_curtailed") if reason.get("code") == "freeze_export" else reason for reason in battery_reasons]
            json_row["reasons"] = curtail_reasons + battery_reasons + warning_reasons

            # Parse state_html to extract structured data for client-side rendering
            if split and "</td><td" in state:
                # Extract two states from split cell HTML
                parts = state.split("</td><td")
                state_text1 = parts[0]
                # Extract bgcolor from second part (e.g., "bgcolor=#FFFF00 style=...")
                import re

                bgcolor_match = re.search(r"bgcolor=(#[A-F0-9]{6})", parts[1], re.IGNORECASE)
                state2_color = bgcolor_match.group(1) if bgcolor_match else "#FFFFFF"
                # Extract text after the closing ">"
                text_match = re.search(r">(.+)$", parts[1])
                state_text2 = text_match.group(1) if text_match else ""
                json_row["state_text"] = state_text1
                json_row["state_color"] = state_color
                json_row["state2_text"] = state_text2
                json_row["state2_color"] = state2_color
            else:
                # Single state cell
                json_row["state_text"] = state
                json_row["state_color"] = state_color
                json_row["state2_text"] = None
                json_row["state2_color"] = None

            json_row["show_limit"] = show_limit
            json_row["pv_forecast"] = raw_pv_forecast
            json_row["pv_forecast10"] = pv_forecast10
            # Rounded here rather than in the accumulator: these are running sums, so adding
            # ~96 two-decimal values gives 0.41000000000000003 and the like. The accumulator
            # keeps full precision so the rounding cannot drift over the length of the plan.
            json_row["pv_forecast_total"] = dp2(raw_pv_total)
            json_row["load_forecast"] = raw_load_forecast
            json_row["load_forecast10"] = load_forecast10
            json_row["load_forecast_total"] = dp2(raw_load_total)
            json_row["clipped"] = clipped_change
            # Grid export energy for this slot, so the UI can total kWh and income per action (#6844).
            # Left out when there is no series (a replayed history day), so the UI hides it rather than showing zero
            if self.predict_export_best:
                export_amount = self.predict_export_best.get(minute_relative_start, 0)
                json_row["export_kwh"] = dp3(max(self.predict_export_best.get(minute_relative_slot_end, export_amount) - export_amount, 0))

            # Average battery and grid power (kW) over the slot, signed as in predbat.battery_power_best and grid_power_best (#6715)
            stamps = [(self.midnight_utc + timedelta(minutes=self.minutes_now + step)).strftime(TIME_FORMAT) for step in range(minute_relative_start, minute_relative_slot_end, PREDICT_STEP)]
            for name, series in (("battery_power", self.predict_battery_power_best), ("grid_power", self.predict_grid_power_best)):
                power = [series[stamp] for stamp in stamps if stamp in series]
                if power:
                    json_row[name] = dp2(sum(power) / len(power))

            # Add color information for client-side rendering
            json_row["rate_color_import"] = rate_color_import
            json_row["rate_color_export"] = rate_color_export
            json_row["pv_color"] = pv_color
            json_row["load_color"] = load_color
            json_row["soc_color"] = soc_color
            json_row["cost_color"] = cost_color
            json_row["clipped_color"] = clipped_color

            if self.load_forecast:
                json_row["extra_load"] = raw_extra_forecast
                json_row["extra_load_total"] = dp2(raw_extra_forecast_total)
                json_row["extra_color"] = extra_color
            if self.num_cars > 0:
                json_row["car_charging"] = car_charging_kwh
                if car_charging_cancelled > 0.0:
                    json_row["car_charging_cancelled"] = car_charging_cancelled
                json_row["car_color"] = car_color
                json_row["car_rate"] = car_rate
                json_row["car_rate_color"] = car_rate_color if rate_split else None
                json_row["rate_split"] = rate_split
            if self.iboost_enable:
                json_row["iboost"] = iboost_amount
                json_row["iboost_change"] = iboost_change
                json_row["iboost_color"] = iboost_color
            json_row["soc_percent"] = soc_percent
            json_row["soc_change"] = dp2(soc_change)
            json_row["soc_sym"] = soc_sym
            json_row["alert"] = in_alert
            json_row["cost_change"] = dp2(metric_change / 100.0)
            json_row["total_cost"] = dp2(metric_start / 100.0)
            if row_scenarios:
                json_row["scenarios"] = row_scenarios
            if self.carbon_enable:
                json_row["carbon_intensity"] = carbon_intensity
                json_row["carbon_change"] = carbon_change
                json_row["total_carbon"] = dp2(carbon_amount / 1000.0)
                json_row["carbon_intensity_color"] = carbon_intensity_color
                json_row["carbon_color"] = carbon_color
            # Add rowspan hints for client-side rendering
            json_row["rowspan_state"] = rowspan if start_span else 0
            json_row["skip_state_cell"] = in_span and not start_span
            json_row["rowspan_limit"] = rowspan if start_span else 0
            json_row["skip_limit_cell"] = in_span and not start_span
            json_row["split"] = split
            raw_plan["rows"].append(json_row)

        # End of plan costs
        if metric_end >= 0:
            total_str = self.currency_symbols[0] + "%02.02f" % (metric_end / 100.0)
        else:
            total_str = "-" + self.currency_symbols[0] + "%02.02f" % (abs(metric_end) / 100.0)
        html += '<tr style="color:black">'
        html += "<td></td><td></td><td></td><td></td><td></td><td></td>"
        html += "<td bgcolor=#FFFFFF><b>{}</b></td>".format(dp2(pv_total))
        html += "<td bgcolor=#FFFFFF><b>{}</b></td>".format(dp2(load_total))
        if plan_debug:
            clipped_amount_end = self.predict_clipped_best.get(minute_relative_slot_end, clipped_amount)
            html += "<td bgcolor=#FFFFFF><b>{}</b></td>".format(dp2(clipped_amount_end))
        if plan_debug and self.load_forecast:
            html += "<td bgcolor=#FFFFFF><b>{}</b></td>".format(dp2(xload_total))
        if self.num_cars > 0:
            html += "<td bgcolor=#FFFFFF><b>{}</b></td>".format(dp2(car_total))
        if self.iboost_enable:
            iboost_amount_str = "&#9866;"
            iboost_amount_end = self.predict_iboost_best.get(minute_relative_slot_end, 0)
            if iboost_amount_end > 0:
                iboost_amount_str = str(dp2(iboost_amount_end))
            html += "<td bgcolor=#FFFFFF><b>{}</b></td>".format(iboost_amount_str)
        html += "<td bgcolor=#FFFFFF><b>" + str(soc_percent_end) + "</b></td>"
        html += "<td></td>"  # Soc change
        html += "<td bgcolor=#FFFFFF><b>" + str(total_str) + "</b></td>"
        if self.carbon_enable:
            carbon_amount_end = self.predict_carbon_best.get(minute_relative_slot_end, carbon_amount)
            html += "<td></td><td bgcolor=#FFFFFF><b>{}</b></td>".format(dp2(carbon_amount_end / 1000.0))
        html += "</tr>\n"
        html += "</table>"
        html = html.replace("£", "&#163;")

        # Json end of plan costs
        totals = {}
        totals["total_cost"] = dp2(metric_end / 100.0)
        totals["pv_forecast"] = dp2(pv_total)
        totals["load_forecast"] = dp2(load_total)
        clipped_amount_end = self.predict_clipped_best.get(minute_relative_slot_end, clipped_amount)
        totals["clipped"] = dp2(clipped_amount_end)
        if self.load_forecast:
            totals["extra_load"] = dp2(xload_total)
        if self.num_cars > 0:
            totals["car_charging"] = dp2(car_total)
        totals["soc_percent"] = soc_percent_end
        if self.iboost_enable:
            totals["iboost"] = dp2(iboost_amount_end)
        if self.carbon_enable:
            totals["carbon_intensity"] = carbon_intensity
            totals["total_carbon"] = dp2(carbon_amount_end / 1000.0)
        raw_plan["totals"] = totals

        # Add timestamp to the plan data
        raw_plan["timestamp"] = self.now_utc_real.isoformat()

        if publish:
            # The live plan is republished on every re-plan; the web page's stale check reads this
            raw_plan["refresh_minutes"] = self.calculate_plan_every
            self.dashboard_item(self.prefix + ".plan_html", state="", attributes={"text": self.text_plan, "html": html, "raw": raw_plan, "friendly_name": "Plan in HTML", "icon": "mdi:web-box"})

        return html, raw_plan

    def publish_rates(self, rates, export, gas=False):
        """
        Publish the rates for charts
        Create rates/time every plan_interval_minutes

        Where a rate source gave a low/high range with its prices (rate_import_band / rate_export_band), the
        import and export sensors also carry it as results_range: time -> [low, high], on the same times as
        results. A time with no range has low and high both at its rate, so a chart shading the range shows
        nothing there rather than bridging the gap between two ranges.
        """
        rates_time = {}
        range_time = {}
        band = {} if gas else (self.rate_export_band if export else self.rate_import_band)
        for minute in range(-24 * 60, self.minutes_now + self.forecast_minutes + 24 * 60, self.plan_interval_minutes):
            minute_timestamp = self.midnight_utc + timedelta(minutes=minute)
            stamp = minute_timestamp.strftime(TIME_FORMAT)
            rates_time[stamp] = dp2(rates.get(minute, 0))
            if band:
                price_low, price_high = band.get(minute, (rates.get(minute, 0), rates.get(minute, 0)))
                range_time[stamp] = [dp2(price_low), dp2(price_high)]

        if export:
            self.publish_rates_export()
        elif gas:
            pass
        else:
            self.publish_rates_import()

        if export:
            attributes = {
                "min": dp2(self.rate_export_min),
                "max": dp2(self.rate_export_max),
                "average": dp2(self.rate_export_average),
                "threshold": dp2(self.rate_export_cost_threshold),
                "results": self.filtered_times(rates_time),
                "friendly_name": "Export rates",
                "state_class": "measurement",
                "unit_of_measurement": self.currency_symbols[1],
                "icon": "mdi:currency-usd",
            }
            if range_time:
                attributes["results_range"] = self.filtered_times(range_time)
            self.dashboard_item(self.prefix + ".rates_export", state=dp2(rates.get(self.minutes_now, 0)), attributes=attributes)
        elif gas:
            self.dashboard_item(
                self.prefix + ".rates_gas",
                state=dp2(rates.get(self.minutes_now, 0)),
                attributes={
                    "min": dp2(self.rate_gas_min),
                    "max": dp2(self.rate_gas_max),
                    "average": dp2(self.rate_gas_average),
                    "results": self.filtered_times(rates_time),
                    "friendly_name": "Gas rates",
                    "state_class": "measurement",
                    "unit_of_measurement": self.currency_symbols[1],
                    "icon": "mdi:currency-usd",
                },
            )
        else:
            attributes = {
                "min": dp2(self.rate_min),
                "max": dp2(self.rate_max),
                "average": dp2(self.rate_average),
                "threshold": dp2(self.rate_import_cost_threshold),
                "results": self.filtered_times(rates_time),
                "friendly_name": "Import rates",
                "state_class": "measurement",
                "unit_of_measurement": self.currency_symbols[1],
                "icon": "mdi:currency-usd",
            }
            if range_time:
                attributes["results_range"] = self.filtered_times(range_time)
            self.dashboard_item(self.prefix + ".rates", state=dp2(rates.get(self.minutes_now, 0)), attributes=attributes)
        return rates

    def over_cap_premium(self, over_cap_minutes, minute, car_energy):
        """
        The extra cost of the car's charging in minute when it is beyond the Octopus Intelligent cap: the gap from the
        house rate to the peak rate, on the energy the car sensor measured, or on the dispatch's own energy for the
        minute without one (car_energy None). Only energy already charged is costed, never what is still planned.
        """
        if minute not in over_cap_minutes:
            return 0.0
        energy = over_cap_minutes[minute] if car_energy is None else car_energy
        return max(0.0, self.rate_max_base - self.rate_import.get(minute, 0)) * energy

    def car_outside_clamp_energy(self, energy_import, energy_export, load_energy, car_energy):
        """
        A minute's import, export and load as the supply meter sees them, and the car energy imported from the grid.

        With the charger outside the CT clamp (car_energy_reported_load off) the import and load sensors miss the car,
        but the meter bills it. The car sits between the clamp and the meter, so what the clamp counts as export goes
        into the car first, as the prediction treats it, and only the rest is imported. Inside the clamp the sensors
        already have the car, so they are returned as they are and all the car's energy counts as imported.
        """
        if self.car_energy_reported_load or car_energy <= 0:
            return energy_import, energy_export, load_energy, car_energy
        car_from_export = min(car_energy, energy_export)
        car_import = car_energy - car_from_export
        return energy_import + car_import, energy_export - car_from_export, load_energy + car_energy, car_import

    def today_cost(self, import_today, export_today, car_today, load_today, save=True):
        """
        Work out energy costs today (approx)
        """
        day_cost = 0
        day_cost_import = 0
        day_cost_export = 0
        day_cost_nosc = 0
        day_import = 0
        day_export = 0
        day_car = 0
        day_cost_car = 0
        day_energy = 0
        day_load = 0
        day_energy_export = 0
        day_energy_total = 0
        day_cost_time = {}
        day_cost_time_import = {}
        day_cost_time_export = {}
        car_cost_time = {}
        day_carbon_time = {}
        carbon_g = 0
        curr = self.currency_symbols[1]

        hour_cost = 0
        hour_cost_import = 0
        hour_cost_export = 0
        hour_cost_car = 0
        hour_energy = 0
        hour_energy_export = 0
        hour_energy_import = 0
        hour_energy_car = 0
        hour_load = 0
        hour_carbon_g = 0

        # Work out change in battery value
        battery_level_now = self.soc_kwh_history.get(0, 0)
        battery_level_hour = self.soc_kwh_history.get(60, 0)
        battery_level_midnight = self.soc_kwh_history.get(self.minutes_since_day_start(), 0)
        battery_change_hour = battery_level_now - battery_level_hour
        battery_change_midnight = battery_level_now - battery_level_midnight
        # Shared with the planner's own metric so the reported battery value matches the plan it
        # reports on. This previously omitted the rate_max ceiling that battery_value_rate applies,
        # which over-valued the battery here relative to the plan on flat or near-flat tariffs.
        rate_forward = self.battery_value_rate(self.minutes_now)
        value_increase_hour = battery_change_hour * rate_forward * self.metric_battery_value_scaling
        value_increase_day = battery_change_midnight * rate_forward * self.metric_battery_value_scaling

        if save:
            self.log(
                "Battery level now {}kWh, -1hr ago {}kWh, at midnight {}kWh, battery value change in the last hour {}{}, change today {}{}, rate_forward {}{}".format(
                    dp2(battery_level_now), dp2(battery_level_hour), dp2(battery_level_midnight), dp2(value_increase_hour), curr, dp2(value_increase_day), curr, dp2(rate_forward), curr
                )
            )

        # Car charging beyond the Octopus Intelligent cap is billed at the peak rate while the house keeps its own,
        # so the minutes gone beyond it carry the difference on top of the house rate the loops below charge
        over_cap_minutes = {}
        for car_n in range(min(self.num_cars, len(self.octopus_slots))):
            for minute, kwh in self.octopus_over_cap_minutes(car_n, self.octopus_slots[car_n]).items():
                over_cap_minutes[minute] = over_cap_minutes.get(minute, 0.0) + kwh

        for minute_back in range(60):
            minute = self.minutes_now - minute_back
            energy_import = self.get_from_incrementing(import_today, minute_back)
            load_energy = self.get_from_incrementing(load_today, minute_back)

            if car_today:
                energy_car = self.get_from_incrementing(car_today, minute_back)
            else:
                energy_car = 0

            if export_today:
                energy_export = self.get_from_incrementing(export_today, minute_back)
            else:
                energy_export = 0

            energy_import, energy_export, load_energy, car_import = self.car_outside_clamp_energy(energy_import, energy_export, load_energy, energy_car)

            hour_energy += energy_import - energy_export
            hour_energy_import += energy_import
            hour_energy_export += energy_export
            hour_energy_car += energy_car

            hour_load += load_energy

            if self.rate_import:
                hour_cost += self.rate_import.get(minute, 0) * energy_import
                hour_cost_import += self.rate_import.get(minute, 0) * energy_import
                hour_cost_car += self.rate_import.get(minute, 0) * energy_car
                premium = self.over_cap_premium(over_cap_minutes, minute, car_import if car_today else None)
                hour_cost_car += premium
                hour_cost += premium

            if self.rate_export:
                hour_cost -= self.rate_export.get(minute, 0) * energy_export
                hour_cost_export -= self.rate_export.get(minute, 0) * energy_export

            if self.carbon_enable:
                hour_carbon_g += self.carbon_history.get(minute_back, 0) * energy_import
                hour_carbon_g -= self.carbon_history.get(minute_back, 0) * energy_export

        if save:
            self.log(
                "Last hour: net energy {}kWh, import {}kWh, export {}kWh, car {}kWh, load {}kWh, net cost {}{}, import {}{}, export {}{}, car {}{}, carbon {}kg".format(
                    dp2(hour_energy),
                    dp2(hour_energy_import),
                    dp2(hour_energy_export),
                    dp2(hour_energy_car),
                    dp2(hour_load),
                    dp2(hour_cost),
                    curr,
                    dp2(hour_cost_import),
                    curr,
                    dp2(hour_cost_export),
                    curr,
                    dp2(hour_cost_car),
                    curr,
                    dp2(hour_carbon_g / 1000.0),
                )
            )

        # Today runs from the real start of the day. On a clock-change day that is not minute 0 of this plan-aligned loop
        # (whose history reads line up with the rate tables), but the change away from it: an hour earlier after the autumn
        # change, later after the spring one. Starting at 0 dropped today's first hour or counted yesterday's last (GH#5760)
        day_start_minute = self.clock_change_minutes_today()
        # Add in standing charge, from the run at the reset itself too, so cost_today never reads 0 at midnight
        if self.minutes_now >= day_start_minute:
            day_cost += self.metric_standing_charge
        for minute in range(day_start_minute, self.minutes_now):
            minute_back = self.minutes_now - minute - 1
            energy = 0
            car_energy = 0
            energy = self.get_from_incrementing(import_today, minute_back)
            load_energy = self.get_from_incrementing(load_today, minute_back)

            if car_today:
                car_energy = self.get_from_incrementing(car_today, minute_back)

            if export_today:
                energy_export = self.get_from_incrementing(export_today, minute_back)
            else:
                energy_export = 0
            energy, energy_export, load_energy, car_import = self.car_outside_clamp_energy(energy, energy_export, load_energy, car_energy)
            day_energy += energy
            day_energy_export += energy_export
            day_energy_total += energy - energy_export
            day_load += load_energy

            day_import += energy
            day_car += car_energy
            if self.rate_import:
                day_cost += self.rate_import.get(minute, 0) * energy
                day_cost_import += self.rate_import.get(minute, 0) * energy
                day_cost_nosc += self.rate_import.get(minute, 0) * energy
                day_cost_car += self.rate_import.get(minute, 0) * car_energy
                premium = self.over_cap_premium(over_cap_minutes, minute, car_import if car_today else None)
                day_cost_car += premium
                day_cost += premium
                day_cost_nosc += premium

            day_export += energy_export
            if self.rate_export:
                day_cost -= self.rate_export.get(minute, 0) * energy_export
                day_cost_nosc -= self.rate_export.get(minute, 0) * energy_export
                day_cost_export -= self.rate_export.get(minute, 0) * energy_export

            if self.carbon_enable:
                carbon_g += self.carbon_history.get(minute_back, 0) * energy
                carbon_g -= self.carbon_history.get(minute_back, 0) * energy_export

            if (minute % 5) == 0:
                minute_timestamp = self.midnight_utc + timedelta(minutes=minute)
                stamp = minute_timestamp.strftime(TIME_FORMAT)
                day_cost_time[stamp] = dp2(day_cost)
                car_cost_time[stamp] = dp2(day_cost_car)
                day_cost_time_import[stamp] = dp2(day_cost_import)
                day_cost_time_export[stamp] = dp2(day_cost_export)
                day_carbon_time[stamp] = dp2(carbon_g)

        day_pkwh = self.rate_import.get(0, 0)
        day_car_pkwh = self.rate_import.get(0, 0)
        day_import_pkwh = self.rate_import.get(0, 0)
        day_export_pkwh = self.rate_export.get(0, 0)
        day_load_pkwh = self.rate_import.get(0, 0)
        hour_pkwh = self.rate_import.get(0, 0)
        hour_pkwh_import = self.rate_import.get(0, 0)
        hour_pkwh_car = self.rate_import.get(0, 0)
        hour_pkwh_export = self.rate_export.get(0, 0)
        hour_load_pkwh = self.rate_import.get(0, 0)

        if day_load > 0:
            day_pkwh = (day_cost_nosc - value_increase_day) / day_load
            day_load_pkwh = day_cost_nosc / day_load
        if day_car > 0:
            day_car_pkwh = day_cost_car / day_car
        if day_import > 0:
            day_import_pkwh = day_cost_import / day_import
        if day_export > 0:
            day_export_pkwh = day_cost_export / day_export
        if hour_load > 0:
            hour_pkwh = (hour_cost - value_increase_hour) / hour_load
            hour_load_pkwh = hour_cost / hour_load
        if hour_energy_import > 0:
            hour_pkwh_import = hour_cost_import / hour_energy_import
        if hour_energy_export > 0:
            hour_pkwh_export = hour_cost_export / hour_energy_export
        if hour_energy_car > 0:
            hour_pkwh_car = hour_cost_car / hour_energy_car

        load_cost_day = day_pkwh * day_load
        load_cost_hour = hour_pkwh * hour_load

        if save:
            self.dashboard_item(
                self.prefix + ".cost_today",
                state=dp2(day_cost),
                attributes={
                    "results": self.filtered_times(day_cost_time),
                    "friendly_name": "Cost so far today (since midnight)",
                    "state_class": "measurement",
                    "unit_of_measurement": self.currency_symbols[1],
                    "icon": "mdi:currency-usd",
                    "energy": dp2(day_energy_total),
                    "energy_import": dp2(day_import),
                    "energy_export": dp2(day_export),
                    "energy_car": dp2(day_car),
                    "energy_load": dp2(day_load),
                    "cost_energy": dp2(day_cost_nosc),
                    "cost_load": dp2(load_cost_day),
                    "cost_import": dp2(day_cost_import),
                    "cost_export": dp2(day_cost_export),
                    "cost_car": dp2(day_cost_car),
                    "carbon": dp2(carbon_g / 1000.0),
                },
            )
            self.dashboard_item(
                self.prefix + ".ppkwh_today",
                state=dp2(day_pkwh),
                attributes={
                    "friendly_name": "Cost today in p/kWh",
                    "state_class": "measurement",
                    "unit_of_measurement": self.currency_symbols[1],
                    "icon": "mdi:currency-usd",
                    "p/kWh": dp2(day_pkwh),
                    "p/kWh_car": dp2(day_car_pkwh),
                    "p/kWh_import": dp2(day_import_pkwh),
                    "p/kWh_export": dp2(day_export_pkwh),
                    "p/kWh_load": dp2(day_load_pkwh),
                    "p/kWh_forward": dp2(rate_forward),
                    "battery_now": dp2(battery_level_now),
                    "battery_midnight": dp2(battery_level_midnight),
                    "battery_value_change": dp2(value_increase_day),
                },
            )
            self.dashboard_item(
                self.prefix + ".cost_hour",
                state=dp2(hour_cost),
                attributes={
                    "friendly_name": "Cost in last hour",
                    "state_class": "measurement",
                    "unit_of_measurement": self.currency_symbols[1],
                    "icon": "mdi:currency-usd",
                    "energy": dp2(hour_energy),
                    "energy_import": dp2(hour_energy_import),
                    "energy_export": dp2(hour_energy_export),
                    "energy_car": dp2(hour_energy_car),
                    "energy_load": dp2(hour_load),
                    "cost_energy": dp2(hour_cost),
                    "cost_import": dp2(hour_cost_import),
                    "cost_export": dp2(hour_cost_export),
                    "cost_car": dp2(hour_cost_car),
                    "cost_load": dp2(load_cost_hour),
                    "carbon": dp2(hour_carbon_g / 1000.0),
                },
            )
            self.dashboard_item(
                self.prefix + ".ppkwh_hour",
                state=dp2(hour_pkwh),
                attributes={
                    "friendly_name": "Cost in p/kWh",
                    "state_class": "measurement",
                    "unit_of_measurement": self.currency_symbols[1],
                    "icon": "mdi:currency-usd",
                    "p/kWh": dp2(hour_pkwh),
                    "p/kWh_car": dp2(hour_pkwh_car),
                    "p/kWh_import": dp2(hour_pkwh_import),
                    "p/kWh_export": dp2(hour_pkwh_export),
                    "p/kWh_load": dp2(hour_load_pkwh),
                    "p/kWh_forward": dp2(rate_forward),
                    "battery_now": dp2(battery_level_now),
                    "battery_hour": dp2(battery_level_hour),
                    "battery_value_change": dp2(value_increase_hour),
                },
            )
            if self.num_cars > 0:
                self.dashboard_item(
                    self.prefix + ".cost_today_car",
                    state=dp2(day_cost_car),
                    attributes={
                        "results": self.filtered_times(car_cost_time),
                        "friendly_name": "Car cost so far today (approx)",
                        "state_class": "measurement",
                        "unit_of_measurement": self.currency_symbols[1],
                        "icon": "mdi:currency-usd",
                        "energy": dp2(day_car),
                        "p/kWh": dp2(day_car_pkwh),
                    },
                )
            if self.carbon_enable:
                self.dashboard_item(
                    self.prefix + ".carbon_today",
                    state=dp2(carbon_g),
                    attributes={
                        "results": self.filtered_times(day_carbon_time),
                        "friendly_name": "Carbon today so far",
                        "state_class": "measurement",
                        "unit_of_measurement": "g",
                        "icon": "mdi:carbon-molecule",
                    },
                )
            self.dashboard_item(
                self.prefix + ".cost_today_import",
                state=dp2(day_cost_import),
                attributes={
                    "results": self.filtered_times(day_cost_time_import),
                    "friendly_name": "Cost so far today import",
                    "state_class": "measurement",
                    "unit_of_measurement": self.currency_symbols[1],
                    "icon": "mdi:currency-usd",
                    "energy": dp2(day_import),
                    "p/kWh": dp2(day_import_pkwh),
                },
            )
            self.dashboard_item(
                self.prefix + ".cost_today_export",
                state=dp2(day_cost_export),
                attributes={
                    "results": self.filtered_times(day_cost_time_export),
                    "friendly_name": "Cost so far today export",
                    "state_class": "measurement",
                    "unit_of_measurement": self.currency_symbols[1],
                    "icon": "mdi:currency-usd",
                    "energy": dp2(day_export),
                    "p/kWh": dp2(day_export_pkwh),
                },
            )
            self.log(
                "Today's energy total net {}kWh, import {}kWh, export {}kWh, cost {}{}, import {}{}, export {}{}, carbon {}kg".format(
                    dp2(day_energy_total), dp2(day_energy), dp2(day_energy_export), dp2(day_cost), curr, dp2(day_cost_import), curr, dp2(day_cost_export), curr, dp2(carbon_g / 1000.0)
                )
            )
        return day_cost, carbon_g

    def publish_export_limit(self, export_window, export_limits, best):
        """
        Create entity to chart export limit

        Args:
            export_window (list): List of dictionaries representing the export window.
            export_limits (list): List of export limits in percent.
            best (bool): Flag indicating whether to push as base or as best

        Returns:
            None
        """
        export_limit_time = {}
        export_limit_time_kw = {}

        export_limit_soc = self.soc_max
        export_limit_percent = EXPORT_LIMIT_IDLE
        export_limit_first = False
        prev_limit = -1

        for minute in range(0, self.forecast_minutes + self.minutes_now, 5):
            window_n = self.in_charge_window(export_window, minute)
            minute_timestamp = self.midnight_utc + timedelta(minutes=minute)
            stamp = minute_timestamp.strftime(TIME_FORMAT)
            if window_n >= 0 and (export_mode_of(export_limits[window_n]) != EXPORT_MODE_IDLE):
                limit = export_limits[window_n]
                # Published as a chart series, so this wants the target SoC percentage for target
                # windows; the packed-sort sentinel still represents freeze.
                soc_perc = float(export_target_of(limit)) if export_mode_of(limit) == EXPORT_MODE_TARGET else float(export_limit_sort_key(limit))
                soc_kw = (soc_perc * self.soc_max) / 100.0
                if not export_limit_first:
                    export_limit_soc = soc_kw
                    export_limit_percent = soc_perc
                    export_limit_first = True
            else:
                soc_perc = EXPORT_LIMIT_IDLE
                soc_kw = self.soc_max
            if prev_limit != soc_perc:
                export_limit_time[stamp] = soc_perc
                export_limit_time_kw[stamp] = dp2(soc_kw)
            prev_limit = soc_perc

        export_start_str = ""
        export_end_str = ""
        export_start_date = None
        export_end_date = None
        export_average = None
        export_start_in_minutes = self.forecast_minutes
        export_end_in_minutes = self.forecast_minutes

        if export_window and (export_window[0]["end"] < (24 * 60 + self.minutes_now)):
            export_start_minutes = export_window[0]["start"]
            export_end_minutes = export_window[0]["end"]
            export_average = export_window[0].get("average", None)
            export_start_in_minutes = max(export_start_minutes - self.minutes_now, 0)
            export_end_in_minutes = max(export_end_minutes - self.minutes_now, 0)

            time_format_time = "%H:%M:%S"
            export_startt = self.midnight_utc + timedelta(minutes=export_start_minutes)
            export_endt = self.midnight_utc + timedelta(minutes=export_end_minutes)
            export_start_str = export_startt.strftime(time_format_time)
            export_end_str = export_endt.strftime(time_format_time)
            export_start_date = export_startt.strftime(TIME_FORMAT)
            export_end_date = export_endt.strftime(TIME_FORMAT)

        if best:
            self.dashboard_item(
                self.prefix + ".best_export_limit_kw",
                state=dp2(export_limit_soc),
                attributes={
                    "results": self.filtered_times(export_limit_time_kw),
                    "friendly_name": "Predicted export limit kWh best",
                    "state_class": "measurement",
                    "unit_of_measurement": "kWh",
                    "icon": "mdi:battery-charging",
                },
            )
            self.dashboard_item(
                self.prefix + ".best_export_limit",
                state=export_limit_percent,
                attributes={
                    "results": self.filtered_times(export_limit_time),
                    "rate": export_average,
                    "friendly_name": "Predicted export limit best",
                    "state_class": "measurement",
                    "unit_of_measurement": "%",
                    "icon": "mdi:battery-charging",
                },
            )
            self.dashboard_item(
                self.prefix + ".best_export_start",
                state=export_start_str,
                attributes={
                    "minutes_to": export_start_in_minutes,
                    "timestamp": export_start_date,
                    "friendly_name": "Predicted export start time best",
                    "device_class": "timestamp",
                    "state_class": None,
                    "unit_of_measurement": None,
                    "icon": "mdi:table-clock",
                    "rate": export_average,
                },
            )
            self.dashboard_item(
                self.prefix + ".best_export_end",
                state=export_end_str,
                attributes={
                    "minutes_to": export_end_in_minutes,
                    "timestamp": export_end_date,
                    "friendly_name": "Predicted export end time best",
                    "device_class": "timestamp",
                    "state_class": None,
                    "unit_of_measurement": None,
                    "icon": "mdi:table-clock",
                    "rate": export_average,
                },
            )
        else:
            self.dashboard_item(
                self.prefix + ".export_limit_kw",
                state=dp2(export_limit_soc),
                attributes={
                    "results": self.filtered_times(export_limit_time_kw),
                    "friendly_name": "Predicted export limit kWh",
                    "state_class": "measurement",
                    "unit_of_measurement": "kWh",
                    "icon": "mdi:battery-charging",
                },
            )
            self.dashboard_item(
                self.prefix + ".export_limit",
                state=export_limit_percent,
                attributes={
                    "results": self.filtered_times(export_limit_time),
                    "rate": export_average,
                    "friendly_name": "Predicted export limit",
                    "state_class": "measurement",
                    "unit_of_measurement": "%",
                    "icon": "mdi:battery-charging",
                },
            )
            self.dashboard_item(
                self.prefix + ".export_start",
                state=export_start_str,
                attributes={
                    "minutes_to": export_start_in_minutes,
                    "timestamp": export_start_date,
                    "friendly_name": "Predicted export start time",
                    "device_class": "timestamp",
                    "state_class": None,
                    "unit_of_measurement": None,
                    "icon": "mdi:table-clock",
                    "rate": export_average,
                },
            )
            self.dashboard_item(
                self.prefix + ".export_end",
                state=export_end_str,
                attributes={
                    "minutes_to": export_end_in_minutes,
                    "timestamp": export_end_date,
                    "friendly_name": "Predicted export end time",
                    "device_class": "timestamp",
                    "state_class": None,
                    "unit_of_measurement": None,
                    "icon": "mdi:table-clock",
                    "rate": export_average,
                },
            )

    def publish_charge_limit(self, charge_limit, charge_window, best=False, soc=None):
        """
        Create entity to chart charge limit

        Parameters:

        - charge_limit (list): List of charge limits in kWh
        - charge_window (list): List of charge window dictionaries
        - best (bool, optional): Flag indicating if we publish as base or as best
        - soc (dict, optional): Dictionary of the predicted SoC over time

        """
        # Calculate charge_limit_percent from charge_limit
        if soc is None:
            soc = {}
        charge_limit_percent = calc_percent_limit(charge_limit, self.soc_max)

        charge_limit_time = {}
        charge_limit_time_kw = {}
        prev_perc = -1

        for minute in range(0, self.forecast_minutes + self.minutes_now, 5):
            window = self.in_charge_window(charge_window, minute)
            minute_timestamp = self.midnight_utc + timedelta(minutes=minute)
            stamp = minute_timestamp.strftime(TIME_FORMAT)
            if window >= 0:
                soc_perc = charge_limit_percent[window]
                soc_kw = charge_limit[window]
            else:
                soc_perc = 0
                soc_kw = 0

            # Convert % of charge freeze to current SoC number
            if soc_perc == self.reserve_percent:
                offset = int((minute - self.minutes_now) / 5) * 5
                soc_kw = soc.get(offset, soc_kw)

            if prev_perc != soc_perc:
                charge_limit_time[stamp] = soc_perc
                charge_limit_time_kw[stamp] = soc_kw
            prev_perc = soc_perc

        charge_limit_first = 0
        charge_limit_percent_first = 0
        charge_average_first = None
        charge_start_str = ""
        charge_end_str = ""
        charge_start_date = None
        charge_end_date = None
        charge_start_in_minutes = self.forecast_days * 24 * 60
        charge_end_in_minutes = self.forecast_days * 24 * 60

        if charge_limit and charge_window[0]["end"] <= (24 * 60 + self.minutes_now):
            charge_limit_first = charge_limit[0]
            charge_limit_percent_first = charge_limit_percent[0]
            charge_start_minutes = charge_window[0]["start"]
            charge_end_minutes = charge_window[0]["end"]
            charge_average_first = charge_window[0].get("average", None)
            charge_start_in_minutes = max(charge_start_minutes - self.minutes_now, 0)
            charge_end_in_minutes = max(charge_end_minutes - self.minutes_now, 0)

            time_format_time = "%H:%M:%S"
            charge_startt = self.midnight_utc + timedelta(minutes=charge_start_minutes)
            charge_endt = self.midnight_utc + timedelta(minutes=charge_end_minutes)
            charge_start_str = charge_startt.strftime(time_format_time)
            charge_end_str = charge_endt.strftime(time_format_time)
            charge_start_date = charge_startt.strftime(TIME_FORMAT)
            charge_end_date = charge_endt.strftime(TIME_FORMAT)

        if best:
            self.dashboard_item(
                self.prefix + ".best_charge_limit_kw",
                state=dp2(charge_limit_first),
                attributes={
                    "results": self.filtered_times(charge_limit_time_kw),
                    "friendly_name": "Predicted charge limit kWh best",
                    "state_class": "measurement",
                    "unit_of_measurement": "kWh",
                    "icon": "mdi:battery-charging",
                },
            )
            self.dashboard_item(
                self.prefix + ".best_charge_limit",
                state=charge_limit_percent_first,
                attributes={
                    "results": self.filtered_times(charge_limit_time),
                    "friendly_name": "Predicted charge limit best",
                    "state_class": "measurement",
                    "unit_of_measurement": "%",
                    "icon": "mdi:battery-charging",
                    "rate": charge_average_first,
                },
            )
            self.dashboard_item(
                self.prefix + ".best_charge_start",
                state=charge_start_str,
                attributes={
                    "timestamp": charge_start_date,
                    "minutes_to": charge_start_in_minutes,
                    "friendly_name": "Predicted charge start time best",
                    "device_class": "timestamp",
                    "state_class": None,
                    "unit_of_measurement": None,
                    "icon": "mdi:table-clock",
                    "rate": charge_average_first,
                },
            )
            self.dashboard_item(
                self.prefix + ".best_charge_end",
                state=charge_end_str,
                attributes={
                    "timestamp": charge_end_date,
                    "minutes_to": charge_end_in_minutes,
                    "friendly_name": "Predicted charge end time best",
                    "device_class": "timestamp",
                    "state_class": None,
                    "unit_of_measurement": None,
                    "icon": "mdi:table-clock",
                    "rate": charge_average_first,
                },
            )
        else:
            self.dashboard_item(
                self.prefix + ".charge_limit_kw",
                state=dp2(charge_limit_first),
                attributes={
                    "results": self.filtered_times(charge_limit_time_kw),
                    "friendly_name": "Predicted charge limit kWh",
                    "state_class": "measurement",
                    "unit_of_measurement": "kWh",
                    "icon": "mdi:battery-charging",
                },
            )
            self.dashboard_item(
                self.prefix + ".charge_limit",
                state=charge_limit_percent_first,
                attributes={
                    "results": self.filtered_times(charge_limit_time),
                    "friendly_name": "Predicted charge limit",
                    "state_class": "measurement",
                    "unit_of_measurement": "%",
                    "icon": "mdi:battery-charging",
                    "rate": charge_average_first,
                },
            )
            self.dashboard_item(
                self.prefix + ".charge_start",
                state=charge_start_str,
                attributes={
                    "timestamp": charge_start_date,
                    "minutes_to": charge_start_in_minutes,
                    "friendly_name": "Predicted charge start time",
                    "device_class": "timestamp",
                    "state_class": None,
                    "unit_of_measurement": None,
                    "icon": "mdi:table-clock",
                    "rate": charge_average_first,
                },
            )
            self.dashboard_item(
                self.prefix + ".charge_end",
                state=charge_end_str,
                attributes={
                    "timestamp": charge_end_date,
                    "minutes_to": charge_end_in_minutes,
                    "friendly_name": "Predicted charge end time",
                    "device_class": "timestamp",
                    "state_class": None,
                    "unit_of_measurement": None,
                    "icon": "mdi:table-clock",
                    "rate": charge_average_first,
                },
            )

    def record_status(self, message, debug="", had_errors=False, notify=False, extra=""):
        """
        Records status to HA sensor
        """
        # Component threads (GE Cloud, Solis, ...) record status too, so the read-modify-write of
        # error_count and the current_status/status_warning pair must not interleave with the main loop.
        # The sensor write under the lock is a REST call with a timeout, so a slow Home Assistant does
        # hold up other status writes. The notification is sent after the lock is released: over the
        # websocket it waits on another thread for up to two minutes, which would stall them far longer.
        notify_message = None
        with self.status_lock:
            if not extra:
                extra = ""

            # A warning that repeats the one already shown with the previous run's state keeps that
            # state after it, rather than flipping the sensor back to the bare warning for the few
            # seconds until this run's own state is added - two state changes every cycle for as long
            # as the warning recurs. Any different warning or error, including the ones a run records
            # when it bails out without executing, is shown bare. The state's detail is kept with it.
            state_message = message
            sensor_state = message[:STATUS_STATE_MAX_LENGTH]
            detail = extra
            if had_errors and self.status_state and self.status_state != message:
                shown_run_state, shown_warning = split_status_warning(self.status_state)
                if shown_run_state and shown_warning == message:
                    state_message = self.status_state
                    sensor_state = status_with_run_state(message, shown_run_state)
                    detail = self.status_detail

            self.status_state = state_message
            self.status_detail = detail
            self.current_status = state_message + detail
            if notify and self.previous_status != message and self.set_status_notify:
                if self.had_errors and had_errors:
                    # Already in error state, do not notify second error in a single run (spam)
                    pass
                else:
                    notify_message = f"{self.prefix.capitalize()} status change to: {message}{extra}"
                    self.previous_status = message

            error_count = self.get_state_wrapper(self.prefix + ".status", attribute="error_count", default=0)
            try:
                error_count = int(error_count)
            except (ValueError, TypeError):
                error_count = 0

            if had_errors:
                error_count += 1

            status_text = (state_message + detail).lower()
            status_icon = "mdi:information"
            if "hold for car" in status_text:
                status_icon = "mdi:car"
            elif status_text.startswith("demand"):
                # "house" is only an alias of the MDI icon "home"; Home Assistant does not resolve aliases, so it would draw nothing (#6606)
                status_icon = "mdi:home"
            elif status_text.startswith("charg"):
                status_icon = "mdi:battery-charging"
            elif status_text.startswith("export"):
                status_icon = "mdi:transmission-tower-export"

            # Home Assistant rejects entity states over 255 characters, and this message is the state
            # of the status sensor. Clamp what is written as the state - the full text survives in
            # current_status, the log line and the notification, and attributes have no such cap.
            # Motivated by the window warnings listing every configured inverter component (#4990):
            # three or more of those push past 255, so the dashboard would keep a stale status on
            # exactly the cycles the warning matters.
            self.dashboard_item(
                self.prefix + ".status",
                state=sensor_state,
                attributes={
                    "friendly_name": "Status",
                    "detail": detail,
                    "icon": status_icon,
                    "last_updated": self.now_utc_real.strftime(TIME_FORMAT),
                    "debug": debug,
                    "version": THIS_VERSION_DISPLAY,
                    "error": (had_errors or self.had_errors),
                    "error_count": error_count,
                    "run_state": self.status_run_state or "",
                },
            )

            if had_errors:
                self.log("Warn: record_status {}".format(message + extra))
            else:
                self.log("Info: record_status {}".format(message + extra))

            if had_errors:
                self.had_errors = True
                # Kept so the end of the run can add the state it executed after it
                self.status_warning = message
                self.status_warning_debug = debug

        if notify_message:
            self.call_notify(notify_message)

    def reset_run_status(self):
        """
        Clear the run's error flag and the warning it recorded, at the start of a plan update.

        Taken under the status lock, as record_status() is: a component thread recording a warning
        between these resets would otherwise leave had_errors set with its warning text cleared, so
        the end of the run could not add its state after that warning.
        """
        with self.status_lock:
            self.had_errors = False
            self.status_warning = None
            self.status_warning_debug = ""

    def record_status_under_warning(self, run_status, extra=""):
        """
        Put the state a run executed back on the status sensor, after the warning it raised.

        A warning or error recorded during a run takes over the status sensor, and the run's own
        state used to be only logged, so a warning that recurs every cycle erased the executed state
        from the sensor for as long as it lasted - the History view rebuilds past slots from this
        sensor's history and had nothing to show. The warning leads and the state follows in square
        brackets ("Warn: ... [Exporting]"), so the status still starts with the warning for the web
        dashboard, the gateway and user templates that check for one, and the History view reads the
        state back with split_status_warning(). The warning's own debug is kept, error_count is not
        counted again and no notification is sent - this is the same warning, not a new one. extra
        is the run's detail (e.g. its target SoC), written as the sensor's detail as a clean run would.

        Does nothing when no warning was recorded this run (e.g. a component thread set had_errors
        on its own), leaving the sensor as it was.
        """
        # Same lock as record_status() - see there.
        with self.status_lock:
            if not self.status_warning:
                return
            error_count = self.get_state_wrapper(self.prefix + ".status", attribute="error_count", default=0)
            try:
                error_count = int(error_count)
            except (ValueError, TypeError):
                error_count = 0
            if not extra:
                extra = ""
            message = "{} [{}]".format(self.status_warning, run_status)
            self.status_state = message
            self.status_detail = extra
            self.current_status = message + extra
            self.dashboard_item(
                self.prefix + ".status",
                state=status_with_run_state(self.status_warning, run_status),
                attributes={
                    "friendly_name": "Status",
                    "detail": extra,
                    "icon": "mdi:information",
                    "last_updated": self.now_utc_real.strftime(TIME_FORMAT),
                    "debug": self.status_warning_debug,
                    "version": THIS_VERSION_DISPLAY,
                    "error": True,
                    "error_count": error_count,
                    "run_state": self.status_run_state or "",
                },
            )

    def publish_last_started(self):
        """
        Publish the last started time sensor
        """
        self.dashboard_item(
            self.prefix + ".last_started",
            state=self.started_time.strftime(TIME_FORMAT),
            attributes={
                "friendly_name": "Predbat Last Started",
                "device_class": "timestamp",
                "icon": "mdi:clock-start",
            },
        )

    def load_today_comparison(self, load_minutes, load_forecast, car_minutes, import_minutes, minutes_now, step=5, save=True):
        """
        Compare predicted vs actual load
        """
        load_total_pred = 0
        load_total_pred_now = 0
        load_total_pred_day = 0
        car_total_pred = 0
        car_total_actual = 0
        car_value_pred = 0
        car_value_actual = 0
        actual_total_now = 0
        actual_total_today = 0
        import_ignored_load_pred = 0
        import_ignored_load_actual = 0
        load_predict_day_stamp = {}
        load_actual_stamp = {}
        load_predict_data = {}
        additional_predict_data = {}
        additional_total_now = 0.0
        total_forecast_value_pred = 0
        total_forecast_value_pred_now = 0

        # The day runs from its real start, which on a clock-change day is the change away from minute 0 of this plan-aligned
        # loop: today then lasts 25 hours (autumn) or 23 (spring), and starting at 0 dropped its first hour or counted
        # yesterday's last (GH#5760). The history reads below stay aligned with the plan minutes
        day_start_minute = self.clock_change_minutes_today()
        day_end_minute = local_day_end_minute(self.now_utc, self.local_tz)
        for minute in range(day_start_minute, day_end_minute, step):
            # Just before an autumn change the day's extra hour can reach beyond a day ahead of now, where a same-time-yesterday
            # read has no data and would wrap round to two days back, so those rows are left out (GH#5760)
            if minute + step - 1 - minutes_now > 24 * 60:
                continue

            import_value_today = 0
            load_value_today = 0
            load_value_today_raw = 0

            if minute < minutes_now:
                for offset in range(step):
                    import_value_today += self.get_from_incrementing(import_minutes, minutes_now - minute - offset - 1)
                    load_value_today, load_value_today_raw = self.get_filtered_load_minute(load_minutes, minutes_now - minute - 1, historical=False, step=step)

            forecast_value_pred = 0
            for offset in range(step):
                # The load forecast starts at midnight_utc; before it (today's first hour after an autumn change) there is
                # none, and a negative index would wrap round to tonight's forecast
                if minute + offset >= 0:
                    forecast_value_pred += self.get_from_incrementing(load_forecast, minute + offset, backwards=False)

            if self.load_forecast_only:
                load_value_pred, load_value_pred_raw = (0, 0)
            else:
                load_value_pred, load_value_pred_raw = self.get_filtered_load_minute(load_minutes, minute - minutes_now, historical=True, step=step)

            # Add in forecast load
            load_value_pred += forecast_value_pred
            load_value_pred_raw += forecast_value_pred

            # Consistently-scaled prediction for THIS minute, applying load_scaling,
            # load_scaling_dynamic, and manual_load_adjust the same way whether the minute is
            # in the past or future. This feeds load_total_pred_day below, which is the sole
            # source for load_energy_predicted's state/today/today_so_far/today_remaining/results
            # (batpred#4496 follow-up). Using it consistently across the whole day is what makes
            # that "predicted" total (and its chart) stay flat as minutes_now advances - it isn't
            # meant to reflect what actually happened today, only the model's day-ahead forecast
            # under today's scaling settings, so every bucket needs the same treatment regardless
            # of whether it has elapsed yet.
            manual_adjust_day = 0.0
            if self.manual_load_adjust:
                manual_adjust_day = self.manual_load_adjust.get(minute, 0) * step / float(self.plan_interval_minutes)
                manual_adjust_day = max(manual_adjust_day, -load_value_pred)
            scaling_dynamic_day = self.load_scaling_dynamic.get(minute, 1.0) if self.load_scaling_dynamic else 1.0
            load_value_pred_day = (load_value_pred + manual_adjust_day) * self.load_scaling * scaling_dynamic_day

            # Named loads (house_load_additional_forecast) go on top unscaled, as add_additional_load_to_step_data()
            # adds them to the plan after load_scaling and the in-day adjustment. They count towards the predicted
            # and adjusted totals; the divergence ratio below takes those that have run out of the actual load, so it
            # compares like with like against the raw model.
            additional_value_pred = 0.0
            if self.house_load_additional_forecast_adjust:
                for offset in range(step):
                    additional_value_pred += self.house_load_additional_forecast_adjust.get(minute + offset, 0.0) / float(self.plan_interval_minutes)
            load_value_pred_day += additional_value_pred
            additional_predict_data[minute] = additional_value_pred

            # For FUTURE minutes only, apply load_scaling, load_scaling_dynamic, and
            # manual_load_adjust so the published today_remaining attribute matches
            # step_data_history() (fetch.py), which the plan itself uses to build
            # load_minutes_step as (value + load_extra) * scaling_dynamic * scale_fixed, where
            # load_extra includes manual_load_adjust, scaling_dynamic is load_scaling_dynamic,
            # and scale_fixed includes the flat load_scaling. load_scaling_dynamic carries
            # saving-session/free-electricity-event scaling as well as any per-window override
            # from rates_import_override/the manual API (e.g. a "power up" event) - a first pass
            # at this fix (#4506) only applied the flat load_scaling and missed both of these,
            # confirmed against a real follow-up report on issue #4496 where a 1.5x
            # load_scaling_dynamic override for a 2-hour power-up event wasn't reflected in
            # today_remaining at all.
            #
            # Minutes already elapsed today are deliberately left untouched here: load_total_pred
            # and load_total_pred_now below feed the actual-vs-predicted divergence ratio, which
            # compares actual consumption against the raw model, not an adjusted one.
            if minute >= minutes_now:
                load_value_pred += manual_adjust_day
                load_value_pred_raw += manual_adjust_day

                load_value_pred *= self.load_scaling * scaling_dynamic_day
                load_value_pred_raw *= self.load_scaling * scaling_dynamic_day

            # Track (but no longer exclude) periods where import exceeds raw load, assumed to
            # include deliberate battery charging (overnight for example). The house's own load
            # during that minute was still genuinely consumed regardless of how much extra was
            # imported to charge the battery, so it stays in the actual/predicted totals - only
            # the import beyond that load was going to the battery, not the load itself.
            # Previously this zeroed the whole bucket's load out of both totals, which silently
            # dropped real consumption on any install that routinely grid-charges overnight
            # (batpred#4154, #2537).
            car_value_actual = load_value_today_raw - load_value_today
            car_value_pred = load_value_pred_raw - load_value_pred
            if minute < minutes_now and import_value_today >= load_value_today_raw:
                import_ignored_load_actual += import_value_today - load_value_today_raw
                import_ignored_load_pred += import_value_today - load_value_today_raw

            # Only count totals until now
            if minute < minutes_now:
                load_total_pred_now += load_value_pred
                car_total_pred += car_value_pred
                actual_total_now += load_value_today
                car_total_actual += car_value_actual
                actual_total_today += load_value_today
                total_forecast_value_pred_now += forecast_value_pred
                additional_total_now += additional_value_pred
            else:
                actual_total_today += load_value_pred

            load_total_pred += load_value_pred
            load_total_pred_day += load_value_pred_day
            total_forecast_value_pred += forecast_value_pred

            load_predict_data[minute] = load_value_pred

            # Store for charts
            minute_timestamp = self.midnight_utc + timedelta(seconds=60 * minute)
            stamp = minute_timestamp.strftime(TIME_FORMAT)
            load_predict_day_stamp[stamp] = dp3(load_total_pred_day)
            load_actual_stamp[stamp] = dp3(actual_total_today)

        # Fetch yesterday's in-day adjustment factor from history
        yesterday_adjustment = 1.0
        # Yesterday's last minute is more than a day back late on an autumn clock-change day (a 25-hour day), so fetch two
        # days of history then (GH#5760)
        yesterday_adjustment_days = 2 if minutes_now - day_start_minute + 1 > 24 * 60 else 1
        yesterday_adjustment_data = self.get_history_wrapper(entity_id=self.prefix + ".load_inday_adjustment", days=yesterday_adjustment_days, required=False)
        if yesterday_adjustment_data:
            # Extract yesterday's final adjustment value at midnight position
            yesterday_data, _ = minute_data(
                yesterday_adjustment_data[0],
                yesterday_adjustment_days,
                self.now_utc,
                "state",
                "last_updated",
                backwards=True,
                clean_increment=False,
                smoothing=False,
                divide_by=1.0,
                scale=1.0,
            )
            # minute_data() keys history by real minutes back from now, and minutes_now counts from midnight_utc, which on a
            # clock-change day is not the real start of the day - without the correction the lookup lands an hour off
            # yesterday's final value (GH#5760)
            minutes_back = minutes_now - day_start_minute + 1
            yesterday_adjustment_pct = yesterday_data.get(minutes_back, 100.0)
            yesterday_adjustment = yesterday_adjustment_pct / 100.0  # Convert from percentage to factor

            # Cap adjustment within 1/2 to 2x
            yesterday_adjustment = max(yesterday_adjustment, 0.5)
            yesterday_adjustment = min(yesterday_adjustment, 2.0)

        difference = 1.0
        # Three hours of today's data, counted in real minutes since the day began (GH#5760)
        # Named loads that have run are in the actual load but not in the model it is compared with, so they are
        # taken out first: otherwise each one would scale up the rest of the day's forecast as well as being added to it
        actual_total_model = actual_total_today - additional_total_now
        if minutes_now - day_start_minute >= 180 and actual_total_now >= 1.0 and actual_total_model > 0.0:
            # Make a ratio only if we have enough data to consider the outcome
            difference = 1.0 + ((actual_total_model - load_total_pred) / actual_total_model)

        # Calculate blending weight for yesterday vs today adjustment: 100% yesterday for the first 3 hours,
        # then a linear blend across the day. Shared with step_data_history(), which carries the adjustment
        # past midnight on this same curve so the plan matches what will actually be applied tomorrow.
        yesterday_weight = self.inday_yesterday_weight(minutes_now)

        # Work out divergence
        using_load_ml_forecast = self.get_arg("load_ml_enable", False) and self.get_arg("load_ml_source", False)
        apply_inday_adjustment = self.calculate_inday_adjustment and (not using_load_ml_forecast)
        today_damped_factor = 1.0
        if not apply_inday_adjustment:
            difference_cap = 1.0
            self.load_inday_carry = 0.0
        else:
            # Apply damping factor to today's adjustment
            today_damped_factor = (difference - 1.0) * self.metric_inday_adjust_damping + 1.0

            # Blend yesterday's and today's adjustment factors
            difference_cap = (yesterday_adjustment * yesterday_weight) + (today_damped_factor * (1.0 - yesterday_weight))

            # What the blend comes to once yesterday's part has faded out
            difference_faded = difference_cap - (yesterday_adjustment - 1.0) * yesterday_weight

            # Cap adjustment within 1/2 to 2x
            difference_cap = max(difference_cap, 0.5)
            difference_cap = min(difference_cap, 2.0)

            # Yesterday's part fades through the rest of today, see inday_adjustment_at(). This is yesterday's factor
            # less 1 unless a limit applies. Then the fade runs between the limited values: taking all of yesterday off
            # a factor already held at the limit would lift the forecast when both days are low
            self.load_inday_carry = (difference_cap - min(max(difference_faded, 0.5), 2.0)) / yesterday_weight if yesterday_weight > 0 else 0.0

        if save:
            self.log(
                "Today's load divergence {}%, in-day adjustment {}%, damping {}x, yesterday {}% today {}% blend {}%".format(
                    dp2(difference * 100.0), dp2(difference_cap * 100.0), self.metric_inday_adjust_damping, dp2(yesterday_adjustment * 100.0), dp2(today_damped_factor * 100.0) if apply_inday_adjustment else 100.0, dp2(yesterday_weight * 100.0)
                )
            )
            self.log(
                "Today's predicted so far {}kWh with {}kWh car/iBoost/excluded load removed, {}kWh import ignored, and {}kWh forecast extra.".format(
                    dp2(load_total_pred_now), dp2(car_total_pred), dp2(import_ignored_load_pred), dp2(total_forecast_value_pred_now)
                )
            )
            self.log("Today's actual load so far {}kWh with {}kWh car/iBoost/excluded load removed, and {}kWh import ignored.".format(dp2(actual_total_now), dp2(car_total_actual), dp2(import_ignored_load_actual)))

        # Create adjusted curve
        load_adjusted_stamp = {}
        load_adjusted = actual_total_now
        for minute in range(0, 24 * 60, step):
            if minute >= minutes_now:
                load = load_predict_data[minute] * self.inday_adjustment_at(minute, difference_cap, self.load_inday_carry, minutes_now) + additional_predict_data.get(minute, 0.0)
                load_adjusted += load
                minute_timestamp = self.midnight_utc + timedelta(seconds=60 * minute)
                stamp = minute_timestamp.strftime(TIME_FORMAT)
                load_adjusted_stamp[stamp] = dp3(load_adjusted)

        if save:
            self.dashboard_item(
                self.prefix + ".load_inday_adjustment",
                state=dp2(difference_cap * 100.0),
                attributes={
                    "damping": self.metric_inday_adjust_damping,
                    "yesterday_adjustment": dp2(yesterday_adjustment * 100.0),
                    "yesterday_weight": dp2(yesterday_weight * 100.0),
                    "friendly_name": "Load in-day adjustment factor",
                    "state_class": "measurement",
                    "unit_of_measurement": "%",
                    "icon": "mdi:percent",
                },
            )
            self.dashboard_item(
                self.prefix + ".load_energy_actual",
                state=dp3(actual_total_today),
                attributes={
                    "results": self.filtered_times(load_actual_stamp),
                    "friendly_name": "Load energy actual (filtered)",
                    "state_class": "measurement",
                    "unit_of_measurement": "kWh",
                    "icon": "mdi:percent",
                },
            )
        load_so_far = self.filtered_today(load_predict_day_stamp, stamp=self.now_utc)
        load_today = self.filtered_today(load_predict_day_stamp)
        load_today_remaining = None
        if (load_so_far is not None) and (load_today is not None):
            load_today_remaining = load_today - load_so_far

        if save:
            self.dashboard_item(
                self.prefix + ".load_energy_predicted",
                state=dp3(load_total_pred_day),
                attributes={
                    "results": self.filtered_times(load_predict_day_stamp),
                    "today": dp2(load_today) if load_today is not None else 0.0,
                    "today_so_far": dp2(load_so_far) if load_so_far is not None else 0.0,
                    "today_remaining": dp2(load_today_remaining) if load_today_remaining is not None else 0.0,
                    "friendly_name": "Load energy predicted (filtered)",
                    "state_class": "measurement",
                    "unit_of_measurement": "kWh",
                    "icon": "mdi:percent",
                },
            )

        load_so_far = self.filtered_today(load_adjusted_stamp, stamp=self.now_utc)
        load_today = self.filtered_today(load_adjusted_stamp)
        load_today_remaining = None
        if (load_so_far is not None) and (load_today is not None):
            load_today_remaining = load_today - load_so_far

        if save:
            self.dashboard_item(
                self.prefix + ".load_energy_adjusted",
                state=dp3(load_adjusted),
                attributes={
                    "results": self.filtered_times(load_adjusted_stamp),
                    "today": dp2(load_today) if load_today is not None else 0.0,
                    "today_so_far": dp2(load_so_far) if load_so_far is not None else 0.0,
                    "today_remaining": dp2(load_today_remaining) if load_today_remaining is not None else 0.0,
                    "friendly_name": "Load energy prediction adjusted",
                    "state_class": "measurement",
                    "unit_of_measurement": "kWh",
                    "icon": "mdi:percent",
                },
            )

        return difference_cap

    def get_load_divergence(self, minutes_now, load_minutes):
        """
        Work out the divergence between peak and average load over the next period
        """
        load_total = 0
        load_count = 0
        load_min = 99999
        load_max = 0
        look_over = 60 * 8

        for minute in range(0, look_over, PREDICT_STEP):
            load, load_raw = self.get_filtered_load_minute(load_minutes, minute, historical=True, step=PREDICT_STEP)
            load *= 1000 * 60 / PREDICT_STEP
            load_total += load
            load_count += 1
            load_min = min(load_min, load)
            load_max = max(load_max, load)
        load_mean = load_total / load_count
        load_diff_total = 0
        for minute in range(0, look_over, PREDICT_STEP):
            load = 0
            load, load_raw = self.get_filtered_load_minute(load_minutes, minute, historical=True, step=PREDICT_STEP)
            load *= 1000 * 60 / PREDICT_STEP
            load_diff = abs(load - load_mean)
            load_diff *= load_diff
            load_diff_total += load_diff

        load_std_dev = math.sqrt(load_diff_total / load_count)
        if load_mean > 0:
            load_divergence = load_std_dev / load_mean / 2.0
            load_divergence = min(load_divergence, 1.0)
        else:
            self.log("Warn: Load mean is zero, unable to calculate divergence!")
            load_divergence = 0

        self.log("Load divergence over {} hours mean {}W, min {}W, max {}W, std dev {}W, divergence {}%".format(look_over / 60.0, dp2(load_mean), dp2(load_min), dp2(load_max), dp2(load_std_dev), dp2(load_divergence * 100.0)))
        if self.metric_load_divergence_enable:
            return dp2(load_divergence)
        else:
            return None

    def set_charge_export_status(self, isCharging, isExporting, isDemand, export_status=EXPORT_STATUS_NONE):
        """
        Reports status on charging/exporting to binary sensor

        :param export_status: which kind of export is running (EXPORT_STATUS_TARGET/FREEZE/NONE), published
            as the export_status attribute so the UI can tell active export from freeze export (#5125)
        """
        self.dashboard_item("binary_sensor." + self.prefix + "_charging", state="on" if isCharging else "off", attributes={"friendly_name": "Predbat is charging", "icon": "mdi:battery-arrow-up"})
        self.dashboard_item(
            "binary_sensor." + self.prefix + "_exporting",
            state="on" if isExporting else "off",
            attributes={"friendly_name": "Predbat is force exporting", "icon": "mdi:battery-arrow-down", "export_status": export_status if isExporting else EXPORT_STATUS_NONE},
        )
        self.dashboard_item("binary_sensor." + self.prefix + "_demand", state="on" if isDemand else "off", attributes={"friendly_name": "Predbat is in demand mode", "icon": "mdi:battery-arrow-up"})

        # Taken from the plan, not from isExporting above. isExporting is off in read only mode,
        # off during Hold exporting, and only on for the minutes an export is commanded, whereas an
        # automation needs to know a slot is running for its whole duration including freeze export.
        export_window_n = self.in_charge_window(self.export_window_best, self.minutes_now)
        in_export_slot = self.set_export_window and export_window_n >= 0 and export_mode_of(self.export_limits_best[export_window_n]) != EXPORT_MODE_IDLE
        self.dashboard_item(
            "binary_sensor." + self.prefix + "_force_export_slot",
            state="on" if in_export_slot else "off",
            attributes={"friendly_name": "Predbat is in a force export slot", "icon": "mdi:transmission-tower-export"},
        )

    def yesterday_reconstruct_car_slots(self, end_record, yesterday_load_step, minutes_now):
        """Rebuild car charging slots for yesterday and today-so-far, and subtract them from the load band.

        :param end_record: last plan-axis minute to reconstruct. calculate_yesterday widens
            yesterday_load_step to cover today-so-far too (0 = yesterday midnight, up to
            24*60 + minutes_now = now), so this must be passed the same width - reconstructing
            only the first 24*60 minutes leaves today's sessions in the raw, unsplit load band
            until the next day's run rolls them into the now-covered "yesterday" range (#5004).
        :param yesterday_load_step: load per PREDICT_STEP, keyed on that same plan axis.
        :param minutes_now: real minutes_now of the live plan. calculate_yesterday fakes
            self.minutes_now to 0 before calling this, but car_charging_energy is still
            indexed in minutes before the real now, so the lookup must use the real value
            (#5004).
        """
        # Normalize to list for multi-car support
        entity_id_config = self.get_arg("octopus_intelligent_slot", indirect=False)
        if entity_id_config and not isinstance(entity_id_config, list):
            entity_id_list = [entity_id_config]
        elif entity_id_config:
            entity_id_list = entity_id_config
        else:
            entity_id_list = []

        # re-load car charging slots for yesterday (for octopus if enabled).
        for car_n in range(min(len(entity_id_list), self.num_cars, len(self.octopus_slots))):
            self.car_charging_slots[car_n] = self.load_octopus_slots(car_n, self.octopus_slots[car_n], self.octopus_intelligent_consider_full)

        # re-construct car charging slots from non-octopus using the car energy sensor
        # sum the energy over each 30 minutes and add it to the car plan if missing
        if self.num_cars > 0 and self.car_charging_energy:
            for start_minute in range(0, end_record, self.plan_interval_minutes):
                car_energy = 0
                # end_record is minutes_now + 24*60 - the real "now" on this widened axis - but
                # end_record is not generally a multiple of plan_interval_minutes (minutes_now is
                # only rounded to PREDICT_STEP, 5 minutes, not to the 30-minute plan interval), so
                # the last bucket can run past it. get_historical_base()'s minute_previous
                # (minutes_now + 24*60) - minute then goes negative for those extra minutes, and
                # get_from_incrementing() silently wraps a negative index by +24*60 - reading
                # yesterday's data at roughly the same clock time instead of "nothing yet", and
                # miscounting it into today's final bucket (the ghost-slot mechanism #5004 was
                # fixed for elsewhere, review on #5048). Clamp the inner scan to end_record so it
                # never reads past the real "now" this function was asked to reconstruct up to.
                for minute in range(start_minute, min(start_minute + self.plan_interval_minutes, end_record)):
                    car_energy += self.get_historical_base(self.car_charging_energy, minute, minutes_now + 24 * 60)
                if car_energy > 0.1:
                    # Only add the slot if there isn't already one covering this time period
                    if not any(slot["start"] <= start_minute < slot["end"] for slot in self.car_charging_slots[0]):
                        self.car_charging_slots[0].append({"start": start_minute, "end": start_minute + self.plan_interval_minutes, "kwh": car_energy, "octopus": False})

        if self.car_energy_reported_load:
            # Walk through each car slot for each car and subtract it from the load
            # We assume the load sensor correct, so if the car slot over reports then can the car slot energy based on the possible load
            for car_n in range(self.num_cars):
                for slot in self.car_charging_slots[car_n]:
                    start_minutes = slot["start"]
                    end_minutes = slot["end"]
                    kwh = slot["kwh"]
                    kwh_drain = kwh / self.car_charging_loss
                    load_reported = 0

                    # Skip empty slot
                    if end_minutes <= start_minutes:
                        continue

                    for minute in range(start_minutes, end_minutes, PREDICT_STEP):
                        load_reported += yesterday_load_step.get(minute, 0)
                    if load_reported < kwh_drain:
                        # The slot is reporting more energy than the load, so we need to adjust the slot energy down to the real load
                        # e.g. Octopus can over report energy in the period
                        if load_reported * 10 < kwh_drain:
                            # Threshold where we assume no car charging at all
                            slot["kwh"] = 0
                        else:
                            slot["kwh"] = load_reported * self.car_charging_loss
                    khw = slot["kwh"]

                    # Subtract the energy for the period from the historical load as it will be added back in again during the simulation
                    total_hours = (end_minutes - start_minutes) / 60.0
                    subtract_amount = khw / total_hours * PREDICT_STEP / 60.0
                    for minute in range(start_minutes, end_minutes, PREDICT_STEP):
                        load_value = yesterday_load_step.get(minute, 0)
                        yesterday_load_step[minute] = max(load_value - subtract_amount, 0)

    def plan_row_holding_for_car(self, minute_start, minute_end, car_hold_minutes=None):
        """
        Whether a plan row (or a split row's pre-export segment) shows the battery held for a charging car:
        held for at least half of it. A shorter hold leaves the row its trend arrow, so a brief dispatch
        does not hide the battery discharging for the rest of the row, and a recorded status lagging a slot
        boundary by a minute or two does not put the car on the next row.

        With car_hold_minutes (the Yesterday actual-history table, whose SoC is measured) the held minutes
        are those whose recorded status was "Hold for car". Otherwise they are the steps the prediction that
        drew predict_soc_best held the battery for, so the car explains exactly the SoC shown beside it.
        """
        if minute_end <= minute_start:
            return False
        if car_hold_minutes is not None:
            held = sum(1 for minute in range(minute_start, minute_end) if minute in car_hold_minutes)
        else:
            held = sum(PREDICT_STEP for minute in range(minute_start, minute_end, PREDICT_STEP) if (minute - self.minutes_now) in self.predict_car_hold_best)
        return held * 2 >= minute_end - minute_start

    def history_slot(self, when):
        """Which plan slot the plan history rebuild at when counts towards, as (date, slot number from midnight, UTC offset).

        Slots are plan_interval_minutes long, shifted one run (RUN_EVERY) later: the run at a slot boundary
        writes predbat.cost_today seconds before calculate_yesterday() reads its history back from Home
        Assistant, so the slot just finished is rebuilt on the next run, once that value is recorded. This only
        helps when that next run re-plans; with calculate_plan_every at or above the slot length, re-plans can
        fall on boundaries and the rebuild then happens there.

        The UTC offset keeps the hour repeated when the clocks go back as separate slots, and the run is
        stepped back in UTC so the step itself lands on the right side of the change.
        """
        when = (when.astimezone(timezone.utc) - timedelta(minutes=RUN_EVERY)).astimezone(when.tzinfo)
        return when.date(), (when.hour * 60 + when.minute) // self.plan_interval_minutes, when.utcoffset()

    def history_refresh_minutes(self):
        """The longest the plan history should go between rebuilds: a slot, the run it waits, and up to one re-plan interval."""
        return self.plan_interval_minutes + RUN_EVERY + self.calculate_plan_every

    def history_day_refresh_minutes(self):
        """The longest an older History day should go between rebuilds: calculate_history_days() rebuilds them at least once a local
        day, on a re-plan that can land a slot, a run and a re-plan interval later than the day before, so the web page's stale
        warning on one means the daily rebuild has stopped."""
        return HISTORY_DAY_MINUTES + self.history_refresh_minutes()

    def calculate_yesterday(self):
        """
        Calculate the base plan for yesterday
        """

        # Recompute once per completed plan slot rather than every iteration: the plan history (the web page's
        # History view) shows each slot from what actually happened, so rebuilding as soon as a slot ends keeps the
        # last finished slot on show - the live Plan view starts at the current slot, so an hourly rebuild left the
        # slots since it in neither view. Each rebuild takes under a second, and it waits one run past the boundary
        # (see history_slot) so the boundary run's own writes are recorded. A day rolling over rebuilds straight away,
        # on the midnight re-plan, so the *_yesterday sensors move on to the day just ended without waiting a re-plan.
        # New billing (any half-hour arriving, import or export) rebuilds it too, so the Billed column fills in without waiting for the slot
        billing_mark = self.history_billing_mark(self.history_billing())
        if self.savings_last_updated and self.savings_last_updated.date() == self.now_utc.date() and self.history_slot(self.savings_last_updated) == self.history_slot(self.now_utc) and billing_mark == self.yesterday_billing_mark:
            return
        self.yesterday_billing_mark = billing_mark

        # Everything below is anchored on yesterday's recorded cost, so fetch that before doing any of
        # the expensive work - when Home Assistant isn't recording predbat.cost_today there is nothing
        # to compute and the step data and rate scans below would only be thrown away again
        cost_today_data = self.get_history_wrapper(entity_id=self.prefix + ".cost_today", days=2, required=False)
        if not cost_today_data:
            self.log("Warn: Calculate yesterday: No history for {}.cost_today, so the savings and plan history can not be computed - check that Home Assistant is recording this entity (see the recorder notes in the FAQ)".format(self.prefix))
            # Record the attempt so this is retried in the next slot rather than every cycle
            self.savings_last_updated = self.now_utc
            return

        # Unlike cost above, missing carbon_today history isn't fatal to this function - carbon is an
        # optional add-on metric, so a user who has just turned it on (and so has no history for it yet)
        # should still get their savings/plan history, just with carbon_yesterday reading 0 until a full
        # day of predbat.carbon_today history has accumulated for it to read back.
        carbon_today_data = self.get_history_wrapper(entity_id=self.prefix + ".carbon_today", days=2, required=False) if self.carbon_enable else None
        if self.carbon_enable and not carbon_today_data:
            self.log("Warn: Calculate yesterday: No history for {}.carbon_today yet, carbon_yesterday will read 0 and carbon_total can't increment until a day of history has built up".format(self.prefix))

        self.log("Calculating data from yesterday for savings calculation")

        # step_data_history() only fills in offsets up to self.forecast_minutes + plan_interval_minutes.
        # The History view built below needs a full "yesterday" (24h) plus "today so far" up to now, i.e.
        # offsets up to 24*60 + self.minutes_now - widen forecast_minutes before building these step arrays,
        # not just later when the "yesterday" plan_html is rendered, or any offset beyond the live plan's
        # normal horizon silently reads back as zero load/PV for the rest of the day.
        end_record = 24 * 60
        forecast_minutes_before_yesterday_step = self.forecast_minutes
        self.forecast_minutes = max(self.forecast_minutes, end_record + self.minutes_now)
        try:
            yesterday_load_step = self.step_data_history(self.load_minutes, 0, forward=False, scale_today=1.0, scale_fixed=1.0, base_offset=24 * 60 + self.minutes_now)
            yesterday_pv_step = self.step_data_history(self.pv_today, 0, forward=False, scale_today=1.0, scale_fixed=1.0, base_offset=24 * 60 + self.minutes_now)
            yesterday_pv_step_zero = self.step_data_history(None, 0, forward=False, scale_today=1.0, scale_fixed=1.0, base_offset=24 * 60 + self.minutes_now)
        finally:
            self.forecast_minutes = forecast_minutes_before_yesterday_step
        # How far back yesterday's last minute is in the history below. minute_data() keys history by real minutes back from
        # now, and minutes_now counts from midnight_utc, which on a clock-change day is not the real start of the day: without
        # the correction the autumn lookup lands an hour into today (reading today's standing charge as yesterday's cost) and
        # the spring one an hour before yesterday ended (GH#5760)
        minutes_back = self.minutes_since_day_start() + 1
        # The per-minute arrays below stay on the History view's own axis - minute m is midnight_utc - 1 day + m, the axis
        # load, PV, rates, status and billing are all built on - so they keep the uncorrected offset
        minutes_back_axis = self.minutes_now + 1

        # Get yesterday's SoC
        try:
            soc_yesterday = float(self.get_state_wrapper(self.prefix + ".savings_total_soc", default=0.0))
        except (ValueError, TypeError):
            soc_yesterday = 0.0

        # Shift rates back
        past_rates = self.history_to_future_rates(self.rate_import, 24 * 60, end_record + self.minutes_now)
        past_rates_no_io = self.history_to_future_rates(self.rate_import_no_io, 24 * 60, end_record + self.minutes_now)
        past_rates_export = self.history_to_future_rates(self.rate_export, 24 * 60, end_record + self.minutes_now)

        # Assume user might charge at the lowest rate only, for fixed tariff
        # Only use yesterday's rate range (k < end_record) for the threshold to prevent today's rates
        # (which are added progressively as minutes_now increases) from changing the baseline charge
        # windows on each recalculation and causing savings_yesterday to fluctuate.
        charge_window_best = []
        rate_low = self.compute_rate_low_for_yesterday(past_rates, end_record)
        combine_charge = self.combine_charge_slots

        # Find the best charge windows yesterday
        if self.calculate_savings_max_charge_slots > 0:
            self.combine_charge_slots = True
            # Only check variability in yesterday's rates to avoid today's variable tariff rates
            # triggering charge window detection when yesterday had a flat tariff
            no_io_yesterday_values = [v for k, v in past_rates_no_io.items() if k < end_record]
            if no_io_yesterday_values and (min(no_io_yesterday_values) != max(no_io_yesterday_values)):
                # Use the Non-IO rates when finding charge windows as hardwired charge wouldn't account for this
                charge_window_best, lowest, highest = self.rate_scan_window(past_rates_no_io, 5, rate_low, False, return_raw=True)
            self.combine_charge_slots = combine_charge

        # We only have 24 hour for prediction so trim charge slots starting after midnight
        charge_window_best = [c for c in charge_window_best if c["start"] < 24 * 60]

        # Cap charge window best at calculate_savings_max_charge_slots only
        if self.calculate_savings_max_charge_slots > 0 and len(charge_window_best) > self.calculate_savings_max_charge_slots:
            keep_last = False
            if len(charge_window_best) >= 2:
                first_charge_slot = charge_window_best[0]
                last_charge_slot = charge_window_best[-1]
                # If first and last could be combined as the last is end of day and first is start of day then allow us to keep last
                if first_charge_slot["start"] == 0 and last_charge_slot["end"] >= 24 * 60:
                    keep_last = True

            if keep_last:
                charge_window_best = charge_window_best[0 : self.calculate_savings_max_charge_slots] + [charge_window_best[-1]]
            else:
                charge_window_best = charge_window_best[0 : self.calculate_savings_max_charge_slots]

        # Set to charge to 100% on the first low rate window
        charge_limit_best = [self.soc_max for c in range(len(charge_window_best))]
        self.log("Yesterday basic charge window best: {} charge limit best: {} based on max charge slots {}".format(charge_window_best, charge_limit_best, self.calculate_savings_max_charge_slots))

        # Get Cost yesterday
        cost_data, _ = minute_data(cost_today_data[0], 2, self.now_utc, "state", "last_updated", backwards=True, clean_increment=False, smoothing=False, divide_by=1.0, scale=1.0)
        cost_data_per_kwh, _ = minute_data(cost_today_data[0], 2, self.now_utc, "p/kWh", "last_updated", attributes=True, backwards=True, clean_increment=False, smoothing=False, divide_by=1.0, scale=1.0)
        cost_yesterday = cost_data.get(minutes_back, 0.0)
        cost_yesterday_per_kwh = cost_data_per_kwh.get(minutes_back, 0.0)

        # Get Carbon yesterday, read back the same way as cost above - predbat.carbon_today's own
        # recorded history at 23:59 yesterday is its final value for the day, before it resets to 0.
        # carbon_enable_real is captured now because self.carbon_enable is temporarily forced False
        # further down (to keep the no-PV/battery baseline simulation from computing carbon too) for
        # longer than this function's remaining "yesterday" publishing runs after it.
        carbon_enable_real = self.carbon_enable
        carbon_yesterday = 0.0
        if carbon_today_data:
            carbon_data, _ = minute_data(carbon_today_data[0], 2, self.now_utc, "state", "last_updated", backwards=True, clean_increment=False, smoothing=False, divide_by=1.0, scale=1.0)
            carbon_yesterday = carbon_data.get(minutes_back, 0.0)
        # The Cost column's running total, carried across each local midnight where cost_today resets so that
        # metric_end - metric_start in publish_html_plan never goes negative there (e.g. -376p instead of +26p).
        # On the day after a clock change a midnight sits an hour off a multiple of 1440 on this axis, and the view
        # can hold one of the day before's last hour, so the midnights are found from real instants
        view_minutes = end_record + self.minutes_now
        midnight_rows = self.history_day_boundaries(self.midnight_utc - timedelta(days=1), view_minutes)
        cost_yesterday_array = self.history_cumulative_array(cost_data, self.minutes_now + 24 * 60, view_minutes - 1, midnight_rows)

        # Get battery level yesterday - prefer the already-fetched in-memory history, fall back to HA query
        battery_data = self.soc_kwh_history
        if not battery_data:
            battery_today_data = self.get_history_wrapper(entity_id=self.prefix + ".soc_kw_h0", days=2, required=False)
            if battery_today_data:
                battery_data, _ = minute_data(battery_today_data[0], 2, self.now_utc, "state", "last_updated", backwards=True, clean_increment=False, smoothing=False, divide_by=1.0, scale=1.0)
            else:
                self.log("Info: Calculate yesterday: No soc_kw_h0 history available, using saved soc value as fallback")
                battery_data = {}
        battery_soc_yesterday = battery_data.get(minutes_back, soc_yesterday)
        battery_soc_yesterday_array = {}
        for minute in range(0, end_record + self.minutes_now):
            battery_soc_yesterday_array[minute] = battery_data.get(minutes_back_axis + 24 * 60 - minute - 5, soc_yesterday)  # -5 gives 4 minutes into new data to allow for reset

        # Get status history
        predbat_status_data = self.get_history_wrapper(entity_id=self.prefix + ".status", days=2, required=False)

        # Work out battery value yesterday
        overall_metric, battery_value_yesterday = self.compute_metric(end_record, battery_soc_yesterday, battery_soc_yesterday, cost_yesterday, cost_yesterday, 0, 0, 0, 0, 0, 0, 0, 0)
        cost_yesterday_adjusted = cost_yesterday - battery_value_yesterday

        cost_today_car_data = None
        if self.num_cars > 0:
            cost_today_car_data = self.get_history_wrapper(entity_id=self.prefix + ".cost_today_car", days=2, required=False)

        if not cost_today_car_data:
            cost_today_car_data = {}
            cost_data_car = {}
            cost_yesterday_car = 0
            cost_data_car_per_kwh = 0
            cost_car_per_kwh = 0
        else:
            cost_data_car, _ = minute_data(cost_today_car_data[0], 2, self.now_utc, "state", "last_updated", backwards=True, clean_increment=False, smoothing=False, divide_by=1.0, scale=1.0)
            cost_data_car_per_kwh, _ = minute_data(cost_today_car_data[0], 2, self.now_utc, "p/kWh", "last_updated", attributes=True, backwards=True, clean_increment=False, smoothing=False, divide_by=1.0, scale=1.0)
            cost_yesterday_car = cost_data_car.get(minutes_back, 0.0)
            cost_car_per_kwh = cost_data_car_per_kwh.get(minutes_back, 0.0)

        # Save state
        minutes_now = self.minutes_now
        midnight_utc = self.midnight_utc
        forecast_minutes = self.forecast_minutes
        cost_today_sofar = self.cost_today_sofar
        import_today_now = self.import_today_now
        export_today_now = self.export_today_now
        pv_today_now = self.pv_today_now
        carbon_today_sofar = self.carbon_today_sofar
        car_charging_hold = self.car_charging_hold
        iboost_energy_subtract = self.iboost_energy_subtract
        load_exclude_subtract = self.load_exclude_subtract
        load_minutes_now = self.load_minutes_now
        soc_max = self.soc_max
        rate_import = self.rate_import
        rate_export = self.rate_export
        iboost_enable = self.iboost_enable
        num_cars = self.num_cars
        plan_debug = self.plan_debug
        carbon_enable = self.carbon_enable
        rate_import_replicated = self.rate_import_replicated
        rate_export_replicated = self.rate_export_replicated
        alert_active_keep = self.alert_active_keep
        car_charging_slots_backup = copy.deepcopy(self.car_charging_slots)
        car_charging_soc = list(self.car_charging_soc)

        # Fake to yesterday state
        self.minutes_now = 0
        self.cost_today_sofar = 0
        self.import_today_now = 0
        self.export_today_now = 0
        self.carbon_today_sofar = 0
        self.midnight_utc = self.midnight_utc - timedelta(days=1)
        self.forecast_minutes = end_record
        self.pv_today_now = 0
        self.car_charging_hold = False
        self.iboost_energy_subtract = False
        self.load_exclude_subtract = False
        self.load_minutes_now = 0
        self.rate_import = past_rates
        self.rate_export = past_rates_export
        self.iboost_enable = False
        self.plan_debug = False
        self.carbon_enable = False
        self.rate_import_replicated = {}
        self.rate_export_replicated = {}
        # The live alerts are on today's minutes; the History view shows the recorded ones
        self.alert_active_keep = self.history_events_in_view(self.history_recorded_alerts(2), self.midnight_utc, end_record + minutes_now)[0]
        # Reset car SOC to 0 so the prediction can add back the full car energy from IOG slots.
        # The current car_charging_soc reflects today's state; if the car is already at its limit
        # the Prediction would compute car_load_scale=0 and omit all car energy from the metric.
        self.car_charging_soc = [0] * len(self.car_charging_soc)

        # re-construct car charging slots from non-octopus using the sensor
        # Pass the real minutes_now: self.minutes_now has been faked to 0 above, but the car
        # energy history is still indexed from the real now (#5004). Pass end_record + minutes_now,
        # not the bare yesterday-only end_record, so the reconstruction reaches as far into today
        # as yesterday_load_step itself already does - otherwise today's sessions are left in the
        # raw load band until the next day's run (#5004 follow-up).
        self.yesterday_reconstruct_car_slots(end_record + minutes_now, yesterday_load_step, minutes_now)

        # Simulate yesterday
        self.prediction = Prediction(self, yesterday_pv_step, yesterday_pv_step, yesterday_load_step, yesterday_load_step, soc_kw=soc_yesterday)
        (
            metric_baseline,
            import_kwh_battery,
            import_kwh_house,
            export_kwh,
            soc_min,
            final_soc,
            soc_min_minute,
            battery_cycle,
            metric_keep,
            final_iboost,
            final_carbon_g,
        ) = self.run_prediction(charge_limit_best, charge_window_best, [], [], False, end_record=end_record, save="yesterday")

        # Add back in battery value
        overall_metric, battery_value_baseline = self.compute_metric(
            end_record, final_soc, final_soc, metric_baseline, metric_baseline, final_iboost, final_iboost, battery_cycle, metric_keep, final_carbon_g, import_kwh_battery, import_kwh_house, export_kwh
        )
        metric_baseline_adjusted = metric_baseline - battery_value_baseline

        # Create the HTML plan for yesterday
        previous_charge_limit_best = self.charge_limit_best
        previous_charge_window_best = self.charge_window_best
        previous_export_limits_best = self.export_limits_best
        previous_export_window_best = self.export_window_best
        self.charge_limit_best = charge_limit_best
        self.charge_window_best = charge_window_best
        self.export_limits_best = []
        self.export_window_best = []
        plan_html_baseline, plan_json_baseline = self.plan_write_debug(True, None, yesterday_pv_step, yesterday_pv_step, yesterday_load_step, yesterday_load_step, end_record, prediction=self.prediction)
        plan_json_baseline["refresh_minutes"] = self.history_refresh_minutes()

        # Now show what really happened yesterday (and today so far). There is no recorded export series, so the
        # baseline run's must not be shown as the day's export; build_history_days() clears it the same way
        saved_export_best = self.predict_export_best
        saved_battery_power_best = self.predict_battery_power_best
        saved_grid_power_best = self.predict_grid_power_best
        self.predict_export_best = {}
        self.predict_battery_power_best = {}
        self.predict_grid_power_best = {}
        plan_html_yesterday, plan_json_yesterday = self.replay_history_day(
            view_minutes=end_record + minutes_now,
            status_offset=minutes_now + end_record,
            pv_step=yesterday_pv_step,
            load_step=yesterday_load_step,
            soc_array=battery_soc_yesterday_array,
            cost_array=cost_yesterday_array,
            status_data=predbat_status_data,
            prediction=self.prediction,
            refresh_minutes=self.history_refresh_minutes(),
        )
        self.predict_export_best = saved_export_best
        self.predict_battery_power_best = saved_battery_power_best
        self.predict_grid_power_best = saved_grid_power_best
        self.forecast_minutes = end_record

        # Events recorded on the event entities, which outlast the rates' own tags (a restart clears those)
        events = self.history_events(rate_import_replicated, rate_export_replicated, 24 * 60)
        recorded_events, event_labels = self.history_events_in_view(self.history_recorded_events(2), midnight_utc - timedelta(days=1), end_record + minutes_now)
        events.update(recorded_events)
        if event_labels:
            plan_json_yesterday["history_events"] = event_labels

        # Put what the supplier actually billed beside each slot, where it has been published
        billing = self.history_billing()
        if billing:
            import_cost_data = None
            if (billing.get("legs") or {}).get("export") is None:
                import_cost_data = self.history_minute_data(".cost_today_import", 2)
            self.attach_history_billing(
                plan_json_yesterday,
                billing,
                midnight_utc - timedelta(days=1),
                end_record + minutes_now,
                minutes_now + end_record,
                cost_data,
                import_cost_data,
                events,
            )

        # Restore state
        self.charge_limit_best = previous_charge_limit_best
        self.charge_window_best = previous_charge_window_best
        self.export_limits_best = previous_export_limits_best
        self.export_window_best = previous_export_window_best

        # Get currency code
        curr = self.currency_symbols[0]

        # Work out savings
        saving = metric_baseline - cost_yesterday
        saving_adjusted = metric_baseline_adjusted - cost_yesterday_adjusted

        self.log(
            "Yesterday: Predbat disabled was {}{} (adjusted {}{}) vs {}{} (adjusted {}{}), saving {}{} (adjusted {}{}) with import {}kWh, export {}kWh, battery_cycle {}kWh, start_soc {}kWh,  final_soc {}kWh and battery_value {}kWh".format(
                curr,
                dp2(metric_baseline / 100),
                curr,
                dp2(metric_baseline_adjusted / 100),
                curr,
                dp2(cost_yesterday / 100),
                curr,
                dp2(cost_yesterday_adjusted / 100),
                curr,
                dp2(saving / 100),
                curr,
                dp2(saving_adjusted / 100),
                dp2(import_kwh_house + import_kwh_battery),
                dp2(export_kwh),
                dp2(battery_cycle),
                dp2(soc_yesterday),
                dp2(final_soc),
                dp2(battery_value_baseline),
            )
        )
        self.savings_today_predbat = saving
        self.savings_today_predbat_adjusted = saving_adjusted
        self.savings_today_predbat_soc = final_soc
        self.savings_today_actual = cost_yesterday
        self.cost_yesterday_car = cost_yesterday_car
        self.carbon_yesterday = carbon_yesterday

        # Save state
        self.dashboard_item(
            self.prefix + ".cost_yesterday",
            state=dp2(cost_yesterday),
            attributes={
                "friendly_name": "Cost yesterday",
                "state_class": "measurement",
                "unit_of_measurement": self.currency_symbols[1],
                "icon": "mdi:currency-usd",
                "p/kWh": dp2(cost_yesterday_per_kwh),
                "final_soc": dp2(battery_soc_yesterday),
                "battery_value": dp2(battery_value_yesterday),
                "cost_yesterday_real": dp2(cost_yesterday),
                "cost_yesterday_adjusted": dp2(cost_yesterday_adjusted),
                "html": plan_html_yesterday,
                "json": plan_json_yesterday,
            },
        )
        if carbon_enable_real:
            self.dashboard_item(
                self.prefix + ".carbon_yesterday",
                state=dp2(carbon_yesterday),
                attributes={
                    "friendly_name": "Carbon yesterday",
                    "state_class": "measurement",
                    "unit_of_measurement": "g",
                    "icon": "mdi:carbon-molecule",
                },
            )
        if num_cars > 0:
            self.dashboard_item(
                self.prefix + ".cost_yesterday_car",
                state=dp2(cost_yesterday_car),
                attributes={
                    "friendly_name": "Cost yesterday car",
                    "state_class": "measurement",
                    "unit_of_measurement": self.currency_symbols[1],
                    "icon": "mdi:currency-usd",
                    "p/kWh": dp2(cost_car_per_kwh),
                },
            )

        self.dashboard_item(
            self.prefix + ".savings_yesterday_predbat",
            state=dp2(saving_adjusted),
            attributes={
                "import": dp2(import_kwh_house + import_kwh_battery),
                "export": dp2(export_kwh),
                "actual_cost_real": dp2(cost_yesterday),
                "actual_cost_adjusted": dp2(cost_yesterday_adjusted),
                "actual_final_soc": dp2(battery_soc_yesterday),
                "actual_battery_value": dp2(battery_value_yesterday),
                "predicted_battery_cycle": dp2(battery_cycle),
                "predicted_cost_real": dp2(metric_baseline),
                "predicted_cost_adjusted": dp2(metric_baseline_adjusted),
                "predicted_final_soc": dp2(soc_yesterday),
                "predicted_battery_value": dp2(battery_value_baseline),
                "saving_real": dp2(saving),
                "saving_adjusted": dp2(saving_adjusted),
                "friendly_name": "Predbat savings yesterday",
                "state_class": "measurement",
                "unit_of_measurement": self.currency_symbols[1],
                "icon": "mdi:currency-usd",
                "html": plan_html_baseline,
                "json": plan_json_baseline,
            },
        )

        # Simulate no PV or battery
        self.prediction = Prediction(self, yesterday_pv_step_zero, yesterday_pv_step_zero, yesterday_load_step, yesterday_load_step, soc_kw=0, soc_max=0)
        metric_no_pvbat, import_kwh_battery, import_kwh_house, export_kwh, soc_min, final_soc, soc_min_minute, battery_cycle, metric_keep, final_iboost, final_carbon_g = self.run_prediction([], [], [], [], False, end_record=end_record, save="yesterday")

        # Add back in battery value
        overall_metric, battery_value_no_pvbat = self.compute_metric(
            end_record, final_soc, final_soc, metric_no_pvbat, metric_no_pvbat, final_iboost, final_iboost, battery_cycle, metric_keep, final_carbon_g, import_kwh_battery, import_kwh_house, export_kwh
        )
        metric_no_pvbat_adjusted = metric_no_pvbat - battery_value_no_pvbat

        # Work out savings
        saving_no_pvbat = metric_no_pvbat - cost_yesterday
        saving_no_pvbat_adjusted = metric_no_pvbat_adjusted - cost_yesterday_adjusted
        self.savings_today_pvbat = saving_no_pvbat_adjusted
        self.log(
            "Yesterday: No Battery/PV system cost predicted was {}{} (adjusted {}{}) vs {}{} (adjusted {}{}), saving {}{} (adjusted {}{}) with import {}kWh, export {}kWh and battery_value {}kWh".format(
                curr,
                dp2(metric_no_pvbat / 100),
                curr,
                dp2(metric_no_pvbat_adjusted / 100),
                curr,
                dp2(cost_yesterday / 100),
                curr,
                dp2(cost_yesterday_adjusted / 100),
                curr,
                dp2(saving_no_pvbat / 100),
                curr,
                dp2(saving_no_pvbat_adjusted / 100),
                dp2(import_kwh_house + import_kwh_battery),
                dp2(export_kwh),
                dp2(battery_value_no_pvbat),
            )
        )

        if 0:
            previous_charge_limit_best = self.charge_limit_best
            previous_charge_window_best = self.charge_window_best
            self.charge_limit_best = []
            self.charge_window_best = []
            self.plan_write_debug(True, "plan_yesterday_no_pv_bat.html", yesterday_pv_step, yesterday_pv_step, yesterday_load_step, yesterday_load_step, end_record)
            self.charge_limit_best = previous_charge_limit_best
            self.charge_window_best = previous_charge_window_best

        # Save state
        self.dashboard_item(
            self.prefix + ".savings_yesterday_pvbat",
            state=dp2(saving_no_pvbat_adjusted),
            attributes={
                "import": dp2(import_kwh_house + import_kwh_battery),
                "export": dp2(export_kwh),
                "battery_cycle": dp2(battery_cycle),
                "actual_cost_real": dp2(cost_yesterday),
                "actual_cost_adjusted": dp2(cost_yesterday_adjusted),
                "actual_final_soc": dp2(battery_soc_yesterday),
                "actual_battery_value": dp2(battery_value_yesterday),
                "predicted_cost_real": dp2(metric_no_pvbat),
                "predicted_cost_adjusted": dp2(metric_no_pvbat_adjusted),
                "predicted_final_soc": dp2(final_soc),
                "predicted_battery_value": dp2(battery_value_no_pvbat),
                "saving_real": dp2(saving_no_pvbat),
                "saving_adjusted": dp2(saving_no_pvbat_adjusted),
                "friendly_name": "PV/Battery system savings yesterday",
                "state_class": "measurement",
                "unit_of_measurement": self.currency_symbols[1],
                "icon": "mdi:currency-usd",
            },
        )

        # Restore state
        self.minutes_now = minutes_now
        self.midnight_utc = midnight_utc
        self.forecast_minutes = forecast_minutes
        self.cost_today_sofar = cost_today_sofar
        self.import_today_now = import_today_now
        self.export_today_now = export_today_now
        self.carbon_today_sofar = carbon_today_sofar
        self.pv_today_now = pv_today_now
        self.car_charging_hold = car_charging_hold
        self.iboost_energy_subtract = iboost_energy_subtract
        self.load_exclude_subtract = load_exclude_subtract
        self.load_minutes_now = load_minutes_now
        self.soc_max = soc_max
        self.rate_import = rate_import
        self.rate_export = rate_export
        self.iboost_enable = iboost_enable
        self.num_cars = num_cars
        self.plan_debug = plan_debug
        self.carbon_enable = carbon_enable
        self.rate_import_replicated = rate_import_replicated
        self.rate_export_replicated = rate_export_replicated
        self.alert_active_keep = alert_active_keep
        self.car_charging_slots = car_charging_slots_backup
        self.car_charging_soc = car_charging_soc

        # Update timestamp
        self.savings_last_updated = self.now_utc

    def replay_history_day(self, view_minutes, status_offset, pv_step, load_step, soc_array, cost_array, status_data, prediction, refresh_minutes):
        """
        Render a past day for the History view from what was recorded rather than simulated.

        The plan table is drawn from the recorded SoC (soc_array) and cost (cost_array), with the
        charge and export windows rebuilt from the recorded predbat.status history. view_minutes is how
        many minutes the view covers from its midnight, and status_offset is how many minutes before now
        the view's minute 0 was, which is how status_data (keyed by minutes ago) lines up with it.
        refresh_minutes is how long the view may go before it is rebuilt, for the web page's stale warning.

        Must be called with the plan state already wound back to the day being shown (minutes_now 0,
        midnight_utc and the rates for that day), as calculate_yesterday() does. The charge/export
        windows and forecast_minutes it changes are put back before it returns; predict_soc_best,
        predict_soc and predict_metric_best are left holding the replay, as they always have been.

        Returns (plan_html, plan_json).
        """
        previous_charge_limit_best = self.charge_limit_best
        previous_charge_window_best = self.charge_window_best
        previous_export_limits_best = self.export_limits_best
        previous_export_window_best = self.export_window_best
        previous_forecast_minutes = self.forecast_minutes
        self.charge_limit_best = []
        self.charge_window_best = []
        self.export_limits_best = []
        self.export_window_best = []
        self.predict_soc_best = soc_array
        self.predict_soc = soc_array
        self.predict_metric_best = cost_array

        # Fake charge/export windows based on previous predbat status
        car_hold_minutes = set()
        status_warnings = {}
        if status_data:
            predbat_status = minute_data_state(status_data[0], max(2, -(-status_offset // (24 * 60))), self.now_utc, "state", "last_updated")
            for minute in predbat_status:
                status, warning = split_status_warning(predbat_status[minute])
                if "," in status:
                    # If there are multiple statuses take the first one
                    status = status.split(",")[0].strip()
                predbat_status[minute] = status
                if warning:
                    # predbat_status is keyed by minutes ago; plan-minute m is (status_offset - m) ago.
                    # minute_data_state() holds each recorded status until the next one, so across a gap in
                    # the recorder the warning is held along with the state it arrived with - the flag
                    # stays with the state the slot shows, which is rebuilt from the same held value.
                    status_warnings[status_offset - minute] = warning
            # The car icon on this table follows the recorded "Hold for car" status, as its SoC is measured.
            # predbat_status is keyed by minutes ago; plan-minute m is (status_offset - m) ago.
            car_hold_minutes = {status_offset - minutes_ago for minutes_ago, status in predbat_status.items() if status.lower() == "hold for car"}
            # Ignore the first and last edge_minutes of each slot when they don't hold one state
            # throughout - Predbat's reported status can lag a slot boundary by a minute or two while
            # it catches up to a replan, and that leftover from the previous (or next) slot must not
            # be mistaken for a real part of this one. A status occupying the *whole* edge window,
            # though, is indistinguishable from a genuine replan landing right at the boundary, so it
            # is trusted like any interior minute rather than discarded on principle.
            edge_minutes = 5
            for minute in range(0, view_minutes, self.plan_interval_minutes):
                minute_offset = status_offset - minute

                # predbat_status is keyed by minutes AGO, so the status for plan-minute
                # (minute + slot_offset) lives at (minute_offset - slot_offset).
                slot_statuses = [predbat_status.get(minute_offset - slot_offset, "").lower() for slot_offset in range(self.plan_interval_minutes)]
                tally_start = 0 if len(set(slot_statuses[:edge_minutes])) == 1 else edge_minutes
                tally_end = self.plan_interval_minutes if len(set(slot_statuses[-edge_minutes:])) == 1 else self.plan_interval_minutes - edge_minutes

                # A warning in an edge window the tally does not trust came in with the previous (or
                # next) slot's leftover status, so it must not flag this slot either - the flag names
                # a problem that ran alongside the minutes this slot's state was rebuilt from.
                for slot_offset in list(range(0, tally_start)) + list(range(tally_end, self.plan_interval_minutes)):
                    status_warnings.pop(minute + slot_offset, None)

                charge_start_minute = None
                charge_end_minute = None
                export_start_minute = None
                export_end_minute = None

                # Walk exactly the minutes the tally below trusts. The two must agree: the tally
                # decides *whether* a slot rebuilds a charge or export window and this walk decides
                # *where* that window starts, so a state the tally counts but this walk never sees
                # produces a window with start/end still None, and in_charge_window() then compares
                # an int against None and takes down the whole update_pred() cycle (regression from #4872).
                # A state found anywhere in the slot's leading edge window still snaps back to the
                # slot boundary, as it always has - a state already running that early reads as
                # having opened the slot, and the History view renders whole slots regardless.
                for slot_offset in range(tally_start, tally_end):
                    slot_status = slot_statuses[slot_offset]
                    real_minute = minute if slot_offset <= edge_minutes else minute + slot_offset

                    # Cross-charging genuinely straddles both sides - track it as both an exporting
                    # and a charging slot (its name contains "charging" but not "exporting"), so
                    # these are independent "if"s rather than "if/elif".
                    # One side starting *later* than the other ends the earlier one - the slot hands
                    # off mid-way. Starting at the same minute is not a handoff but an overlap: both
                    # run the whole slot, which is exactly what cross-charging is. Ending the earlier
                    # side at the later one's start would then close it at its own start minute, and
                    # a zero-width window renders as nothing at all - which is how the export half of
                    # a cross-charging slot went missing again after #4466 restored it.
                    if yesterday_slot_is_exporting(slot_status) and export_start_minute is None:
                        export_start_minute = real_minute
                        if charge_start_minute is not None and charge_start_minute < export_start_minute:
                            charge_end_minute = export_start_minute
                    if "charging" in slot_status and charge_start_minute is None:
                        charge_start_minute = real_minute
                        if export_start_minute is not None and export_start_minute < charge_start_minute:
                            export_end_minute = charge_start_minute

                # Assume slots end at end of period if not found
                if export_end_minute is None and export_start_minute is not None:
                    export_end_minute = minute + self.plan_interval_minutes
                if charge_end_minute is None and charge_start_minute is not None:
                    charge_end_minute = minute + self.plan_interval_minutes

                # Tally how many trusted minutes each status held, so the cell can show whichever one
                # actually dominated the slot rather than whichever the scan above happened to detect
                # first (#4843).
                export_minute_counts = {}
                charge_minute_counts = {}
                for slot_offset in range(tally_start, tally_end):
                    slot_status = slot_statuses[slot_offset]
                    if yesterday_slot_is_exporting(slot_status):
                        export_minute_counts[slot_status] = export_minute_counts.get(slot_status, 0) + 1
                    if "charging" in slot_status:
                        charge_minute_counts[slot_status] = charge_minute_counts.get(slot_status, 0) + 1

                export_during_slot = dominant_slot_status(export_minute_counts, EXPORT_STATE_PRECEDENCE)
                charge_during_slot = dominant_slot_status(charge_minute_counts, CHARGE_STATE_PRECEDENCE)

                if yesterday_slot_is_exporting(export_during_slot):
                    # Assume exporting at this time
                    export_window = {"start": export_start_minute, "end": export_end_minute}
                    if len(export_minute_counts) > 1:
                        export_window["mixed"] = list(export_minute_counts.keys())
                    self.export_window_best.append(export_window)
                    if "freeze" in export_during_slot:
                        # Assume freeze export
                        self.export_limits_best.append(pack_export_limit(EXPORT_MODE_FREEZE))
                    else:
                        soc_was = soc_array.get(export_end_minute, 0.0)
                        soc_percent = calc_percent_limit(soc_was, self.soc_max)
                        # A target instruction, not the bare percentage this used to append. A bare
                        # number still decodes through the legacy path, but only by accident, and
                        # not at the top of the range: a slot that ended at 99% read back as a
                        # freeze and one at 100% as an idle window, dropping it from the History
                        # view entirely.
                        self.export_limits_best.append(pack_export_limit(EXPORT_MODE_TARGET, soc_percent))

                if "charging" in charge_during_slot:
                    # Assume charging at this time
                    charge_window = {"start": charge_start_minute, "end": charge_end_minute}
                    if len(charge_minute_counts) > 1:
                        charge_window["mixed"] = list(charge_minute_counts.keys())
                    self.charge_window_best.append(charge_window)
                    if "freeze" in charge_during_slot:
                        # Assume freeze charge
                        self.charge_limit_best.append(self.reserve)
                    else:
                        self.charge_limit_best.append(soc_array.get(charge_end_minute, 0.0))

        # Render the day with the charge/export windows it actually ran
        self.forecast_minutes = view_minutes
        plan_html, plan_json = self.publish_html_plan(
            pv_step,
            pv_step,
            load_step,
            load_step,
            view_minutes,
            publish=False,
            prediction=prediction,
            car_hold_minutes=car_hold_minutes,
            status_warnings=status_warnings,
        )
        plan_json["refresh_minutes"] = refresh_minutes

        self.charge_limit_best = previous_charge_limit_best
        self.charge_window_best = previous_charge_window_best
        self.export_limits_best = previous_export_limits_best
        self.export_window_best = previous_export_window_best
        self.forecast_minutes = previous_forecast_minutes
        return plan_html, plan_json

    def history_billing(self):
        """The sensor.predbat_billing attributes the History view needs, or None when there is no billing to show."""
        entity = billing_entity_id(self.prefix)
        slots = self.get_state_wrapper(entity_id=entity, attribute="slots", default=None)
        if not isinstance(slots, dict) or not slots.get("import"):
            return None
        return {
            "slots": slots,
            "legs": self.get_state_wrapper(entity_id=entity, attribute="legs", default=None) or {},
            "complete_until": self.get_state_wrapper(entity_id=entity, attribute="complete_until", default=None),
            "supplier": self.get_state_wrapper(entity_id=entity, attribute="supplier", default=None),
            "credit_events": self.get_state_wrapper(entity_id=entity, attribute="credit_events", default=None) or [],
            # Axle VPP events, current and past, which Axle pays separately from the bill
            "axle_events": list(self.axle_sessions or []),
            # Joined Octopus saving sessions, current and past, priced as fetch_octopus_sessions() prices them; Octopus rewards them in points
            "saving_events": saving_session_events(
                self.octopus_saving_joined_events,
                self.get_arg("octopus_saving_session_octopoints_per_penny", 8),
                self.get_arg("octopus_saving_session_rate", 0.0),
                # fetch_octopus_sessions() only adds a session to the export rate when the export tariff pays
                on_export=self.rate_export_max > 0,
            ),
        }

    @staticmethod
    def history_billing_mark(billing):
        """A mark that changes whenever any billed half-hour arrives, import or export, a late one filling a gap included, a billed half-hour's cost is revised, a credited event or its credit changes, or an Axle event or saving session changes; None without billing."""
        slots = (billing or {}).get("slots") or {}
        # The totals catch a half-hour revised in place, as when Octopus re-prices an Intelligent dispatch's a day or so later (#6252)
        mark = [[len(slots.get(leg) or {}), max(slots.get(leg) or {}, default=None)] + [round(sum((slot or {}).get(field) or 0.0 for slot in (slots.get(leg) or {}).values()), 4) for field in ("cost", "kwh", "standing")] for leg in ("import", "export")]
        mark.append([[event.get("start"), event.get("credit")] for event in (billing or {}).get("credit_events") or []])
        # Only Axle events over the billed half-hours: a managed price curve adds future ones every few minutes and an old one ages out every
        # half-hour, neither of which changes a billed row
        # (compared as slot keys, which sort as UTC times, so a key that can't be read changes nothing)
        keys = sorted(set(slots.get("import") or {}) | set(slots.get("export") or {}))
        if keys:
            spans = [(start.astimezone(timezone.utc).strftime(BILLING_SLOT_FORMAT), end.astimezone(timezone.utc).strftime(BILLING_SLOT_FORMAT), direction, pence) for start, end, direction, pence in parse_axle_events((billing or {}).get("axle_events"))]
            mark.append([list(span) for span in spans if span[0] <= keys[-1] and span[1] > keys[0]])
            # ... and the saving sessions over them, with every field attach_billing() reads (its points rate, an award being posted, or
            # becoming expected or not, included)
            sessions = [(start.astimezone(timezone.utc).strftime(BILLING_SLOT_FORMAT), end.astimezone(timezone.utc).strftime(BILLING_SLOT_FORMAT)) + tuple(rest) for start, end, *rest in parse_saving_events((billing or {}).get("saving_events"))]
            mark.append([list(span) for span in sessions if span[0] <= keys[-1] and span[1] > keys[0]])
        return mark if mark[0][0] else None

    def history_minute_data(self, suffix, days):
        """Read a Predbat entity's recorded state history as minute data keyed by minutes ago, or None when there is none.

        Minutes from before the first recorded point are dropped, so a missing key really means "not recorded".
        """
        history = self.get_history_wrapper(entity_id=self.prefix + suffix, days=days, required=False)
        if not history or not history[0]:
            return None
        data, _ = minute_data(history[0], days, self.now_utc, "state", "last_updated", backwards=True, clean_increment=False, smoothing=False, divide_by=1.0, scale=1.0)
        reach = None
        for point in history[0]:
            try:
                first = datetime.fromisoformat(str(point.get("last_updated")).replace("Z", "+00:00"))
            except (TypeError, ValueError):
                continue
            if first.tzinfo is not None:
                reach = int((self.now_utc - first).total_seconds() // 60)
                break
        if data and reach is not None:
            data = {minute: value for minute, value in data.items() if minute <= reach}
        return data or None

    def history_day_boundaries(self, view_midnight, view_minutes):
        """The view minutes (from 0 up to view_minutes) at which a local midnight falls, from real instants.

        A day is 23 or 25 hours long when the clocks change, and the yesterday + today view can start an hour
        either side of a midnight, so these are never assumed to be multiples of 1440.
        """
        start = view_midnight.astimezone(timezone.utc)
        end = start + timedelta(minutes=view_minutes)
        boundaries = []
        day = start.astimezone(self.local_tz).date()
        while True:
            midnight = self.local_midnight_utc(day).astimezone(timezone.utc)
            if midnight > end:
                break
            minute = int((midnight - start).total_seconds() // 60)
            if minute >= 0:
                boundaries.append(minute)
            day += timedelta(days=1)
        return boundaries

    @staticmethod
    def history_cumulative_array(data, status_offset, view_minutes, boundaries):
        """Turn a per-day running total that resets at local midnight (keyed by minutes ago) into one running total from the view's minute 0.

        Read 4 minutes into each minute's data, and at each midnight in boundaries carry the day's final value
        across the reset. Used for both the older days and the yesterday + today view's Cost column.

        At a midnight the new day's total is taken as 0 rather than read. Before today_cost() added the standing charge
        on the run at the reset itself, cost_today was published as 0 there and took in the charge with the next full
        update, often more than 4 minutes later, and the recorder still holds those days. Pinning it to 0 puts the standing
        charge in the row that starts at midnight either way, as long as it is recorded within that first row.
        """
        array = {}
        carry = 0.0
        resets = set(boundaries)
        for minute in range(0, view_minutes + 1):
            if minute in resets:
                if minute > 0:
                    carry += data.get(status_offset - minute + 1, 0.0)
                array[minute] = carry
            else:
                array[minute] = data.get(status_offset - minute - 4, 0.0) + carry
        return array

    def history_row_costs(self, cost_array, view_minutes, standing_pence, boundaries):
        """Predbat's cost for each History row, in pence, from a running cost array, without the standing charge.

        The running array starts each day at 0 at its midnight (history_cumulative_array()), so the row that starts at
        (or spans) a midnight in boundaries carries that day's standing charge, and it is taken off there.
        """
        costs = {}
        for minute in range(0, view_minutes, self.plan_interval_minutes):
            start = cost_array.get(minute, 0.0)
            end_minute = min(minute + self.plan_interval_minutes, view_minutes)
            cost = cost_array.get(end_minute, start) - start
            cost -= standing_pence * sum(1 for boundary in boundaries if minute <= boundary < end_minute)
            costs[minute] = cost
        return costs

    def history_row_meter_kwh(self, status_offset, view_minutes):
        """Predbat's recorded import and export kWh for each History row as the supply meter saw them, or None for one with no sensor.

        A car outside the CT clamp is added from its own sensor the way today_cost() costs it (car_outside_clamp_energy()),
        so the rows match the supplier's metered kWh, which include the car.
        """
        if not self.import_today:
            return None, None
        car_today = self.car_charging_energy if self.num_cars > 0 else None
        import_rows = {}
        export_rows = {}
        for minute in range(0, view_minutes, self.plan_interval_minutes):
            import_kwh = 0.0
            export_kwh = 0.0
            for offset in range(minute, min(minute + self.plan_interval_minutes, view_minutes)):
                index = status_offset - offset - 1
                energy_import = self.get_from_incrementing(self.import_today, index)
                energy_export = self.get_from_incrementing(self.export_today, index) if self.export_today else 0.0
                car_energy = self.get_from_incrementing(car_today, index) if car_today else 0.0
                energy_import, energy_export, _, _ = self.car_outside_clamp_energy(energy_import, energy_export, 0.0, car_energy)
                import_kwh += energy_import
                export_kwh += energy_export
            import_rows[minute] = import_kwh
            export_rows[minute] = export_kwh
        return import_rows, export_rows if self.export_today else None

    @staticmethod
    def history_events(rate_import_replicated, rate_export_replicated, offset):
        """The rate tags (saving event, manual rate...) for a History view, keyed by its own minutes; offset maps a rate minute onto the view."""
        events = {}
        for tags in (rate_export_replicated or {}, rate_import_replicated or {}):
            for minute, tag in tags.items():
                events[minute + offset] = tag
        return events

    @staticmethod
    def history_slot_floor(when):
        """when rounded down to the start of its half-hour, in UTC."""
        when = when.astimezone(timezone.utc)
        return when.replace(minute=(when.minute // 30) * 30, second=0, microsecond=0)

    def history_recorded_events(self, days):
        """The saving session, free electricity, Axle and rate override events recorded over the last days, as [(start_utc, end_utc, tag)].

        Read from the on/off history of the entities octopus_saving_session, octopus_free_electricity and axle_session
        point at, and of Predbat's own import/export rate override sensors. The sensors change a few minutes after an event does and events run on half-hours, so each change is
        rounded down to its half-hour; an event still on is taken to run to now. An entity found with no history is not read again for
        up to a run longer than history_refresh_minutes() (HAHistory.allow_empty_cache), so that the next rebuild is answered from the cache;
        an event that starts in that time can be marked that much later (50 minutes with the default plan_interval_minutes and calculate_plan_every).
        """
        sources = []
        for arg, tag in HISTORY_EVENT_ENTITIES:
            entity_id = self.get_arg(arg, None, indirect=False) if arg in self.args else None
            if entity_id and isinstance(entity_id, str):
                sources.append((entity_id, tag))
        sources.append(("binary_sensor." + self.prefix + "_rate_override_import", "manual"))
        sources.append(("binary_sensor." + self.prefix + "_rate_override_export", "manual"))
        ha_history = self.components.get_component("ha_history") if self.components else None
        # Longer than the longest gap between History rebuilds (one a plan slot, see history_slot), with a run to spare, so the
        # empty entry one rebuild stores still answers the next. HISTORY_EMPTY_RECHECK_SECONDS suits the 2-minute tracked refresh,
        # but at 30 minutes it is no longer than the default slot, so it would expire just as the next rebuild reads
        empty_recheck_seconds = (self.history_refresh_minutes() + RUN_EVERY) * 60
        spans = []
        for entity_id, default_tag in sources:
            # tracked=False: read only when the History view is rebuilt. Tracking would add these rarely-changing
            # entities to HAHistory's 2-minute refresh, which re-reads a day (or the whole window, while empty) each time.
            # They are usually empty, so an empty read is cached for a while rather than repeated on every rebuild
            if ha_history:
                ha_history.allow_empty_cache(entity_id, recheck_seconds=empty_recheck_seconds)
            history = self.get_history_wrapper(entity_id=entity_id, days=days, required=False, tracked=False)
            if not history or not history[0]:
                continue

            def event_tag(point, default_tag=default_tag):
                """The tag of the event a history point records as on, or None for one that is off."""
                if str(point.get("state")).lower() not in ("on", "true"):
                    return None
                # The rate override sensors say which kind of override in their tag attribute
                tag = (point.get("attributes") or {}).get("tag")
                return tag if tag in BILLING_EVENT_LABELS else default_tag

            spans += self.history_tag_spans(history[0], event_tag)
        return spans

    def history_tag_spans(self, points, tag_of):
        """The [(start_utc, end_utc, tag)] spans of recorded history points for which tag_of(point) gives a tag, in whole half-hours."""
        spans = []
        on_since = None
        on_tag = None
        for point in points:
            try:
                when = datetime.fromisoformat(str(point.get("last_changed") or point.get("last_updated")).replace("Z", "+00:00"))
            except (TypeError, ValueError):
                continue
            if when.tzinfo is None:
                continue
            tag = tag_of(point)
            if on_since is not None and tag != on_tag:
                spans.append((on_since, max(self.history_slot_floor(when), on_since + timedelta(minutes=30)), on_tag))
                on_since = None
            if tag is not None and on_since is None:
                on_since = self.history_slot_floor(when)
                on_tag = tag
        if on_since is not None:
            spans.append((on_since, max(self.now_utc.astimezone(timezone.utc), on_since + timedelta(minutes=30)), on_tag))
        return spans

    def history_recorded_alerts(self, days):
        """The weather alerts recorded over the last days as [(start_utc, end_utc, 1)], from the alert feed's status sensor, whose state is the active alert's text (#3345)."""
        if not (self.components and self.components.get_component("alert_feed")):
            return []
        entity_id = "sensor." + self.prefix + "_alertfeed_status"
        ha_history = self.components.get_component("ha_history")
        if ha_history:
            # As in history_recorded_events: an empty read lasts until the next rebuild rather than being repeated on it
            ha_history.allow_empty_cache(entity_id, recheck_seconds=(self.history_refresh_minutes() + RUN_EVERY) * 60)
        history = self.get_history_wrapper(entity_id=entity_id, days=days, required=False, tracked=False)
        if not history or not history[0]:
            return []
        # Home Assistant restarting says nothing about the alert, so what was recorded before it still holds
        points = [point for point in history[0] if point.get("state") not in (None, "unknown", "unavailable")]
        return self.history_tag_spans(points, lambda point: 1 if point.get("state") else None)

    @staticmethod
    def history_events_in_view(spans, view_midnight, view_minutes):
        """Map recorded event spans onto one History view: ({view minute: tag}, [the labels of the events in it])."""
        events = {}
        for start, end, tag in spans:
            first = max(0, int((start - view_midnight).total_seconds() // 60))
            last = min(view_minutes, int((end - view_midnight).total_seconds() // 60))
            for minute in range(first, last):
                events[minute] = tag
        labels = sorted({BILLING_EVENT_LABELS[tag] for tag in events.values() if tag in BILLING_EVENT_LABELS})
        return events, labels

    def attach_history_billing(self, plan_json, billing, view_midnight_utc, view_minutes, status_offset, cost_data, import_cost_data, events):
        """Attach the billing to one History view's plan JSON.

        cost_data and import_cost_data are the recorded cost_today / cost_today_import histories (minute data
        keyed by minutes ago). With no export meter being read, Billed is import-only and is compared with
        Predbat's import cost rather than its net cost, which counts export earnings the bill would not. With an
        export meter, a row whose export billing hasn't arrived (or failed to read) shows its import charge, flagged as
        waiting for export, with no Diff and left out of the summary. Without the history
        it needs nothing is shown.
        """
        import_only = (billing.get("legs") or {}).get("export") is None
        data = import_cost_data if import_only else cost_data
        if not data:
            return
        boundaries = self.history_day_boundaries(view_midnight_utc, view_minutes)
        array = self.history_cumulative_array(data, status_offset, view_minutes, boundaries)
        costs = self.history_row_costs(array, view_minutes, 0.0 if import_only else self.metric_standing_charge, boundaries)
        import_kwh, export_kwh = self.history_row_meter_kwh(status_offset, view_minutes)
        attach_billing(
            plan_json,
            billing,
            view_midnight_utc,
            self.plan_interval_minutes,
            costs,
            self.metric_standing_charge,
            events,
            import_only,
            import_kwh,
            None if import_only else export_kwh,
            billing.get("axle_events"),
            billing.get("saving_events"),
        )

    def local_midnight_utc(self, day):
        """Local midnight at the start of date day, as a local-time aware datetime like self.midnight_utc (the plan table shows its times as they are)."""
        return start_of_local_day(day, self.local_tz)

    def calculate_history_days(self):
        """Build the History view for the days before yesterday, for the day picker, and publish them as predbat.plan_history.

        Rebuilt once per local date, or sooner when the billing changes: new billing published (its complete_until moves on)
        or a billed half-hour revised in place, as when Octopus re-prices an Intelligent dispatch a day or so later.
        Only days the loaded load history reaches (max_days_previous) and the recorded rates cover are built.
        """
        today = self.now_utc.astimezone(self.local_tz).date()
        billing = self.history_billing()
        billing_mark = self.history_billing_mark(billing)
        retry_due = self.history_days_retry_at is not None and self.now_utc >= self.history_days_retry_at
        if self.history_days_built_for == today and self.history_days_billing_mark == billing_mark and not retry_due:
            return
        self.history_days_built_for = today
        self.history_days_billing_mark = billing_mark
        self.history_days_retry_at = None
        days = {}
        days_back_max = min(BILLING_DAYS, self.max_days_previous - 1)
        if days_back_max >= 2:
            try:
                days = self.build_history_days(today, days_back_max, billing)
            except (KeyError, TypeError, ValueError, IndexError, AttributeError, ZeroDivisionError) as error:
                # The older days are a view; a failure here must never stop the plan
                self.log("Warn: History: could not build the older days for the History view: {}".format(error))
                days = {}
            if not days:
                # History not readable yet (just started, recorder slow): try again in a few hours rather than tomorrow
                self.history_days_retry_at = self.now_utc + timedelta(minutes=HISTORY_DAYS_RETRY_MINUTES)
        self.dashboard_item(self.prefix + ".plan_history", state=len(days), attributes={"friendly_name": "Plan history days", "icon": "mdi:history", "days": days})

    def build_history_days(self, today, days_back_max, billing):
        """Replay each day from 2 to days_back_max days back; returns {"YYYY-MM-DD": plan_json}."""
        history_days = days_back_max + 2
        cost_data = self.history_minute_data(".cost_today", history_days)
        rates_data = self.history_minute_data(".rates", history_days)
        if not cost_data or not rates_data:
            return {}
        rates_export_data = self.history_minute_data(".rates_export", history_days) or {}
        soc_data = self.history_minute_data(".soc_kw_h0", history_days) or self.soc_kwh_history
        status_data = self.get_history_wrapper(entity_id=self.prefix + ".status", days=history_days, required=False)
        import_cost_data = self.history_minute_data(".cost_today_import", history_days) if billing and (billing.get("legs") or {}).get("export") is None else None
        event_spans = self.history_recorded_events(history_days)
        alert_spans = self.history_recorded_alerts(history_days)

        saved = {name: getattr(self, name) for name in HISTORY_DAY_FAKED_STATE}
        saved["car_charging_slots"] = copy.deepcopy(self.car_charging_slots)
        now_utc = self.now_utc
        minutes_now = self.minutes_now
        days = {}
        try:
            for days_back in range(2, days_back_max + 1):
                day = today - timedelta(days=days_back)
                view_midnight = self.local_midnight_utc(day)
                view_minutes = int((self.local_midnight_utc(day + timedelta(days=1)) - view_midnight).total_seconds() // 60)
                status_offset = int((now_utc - view_midnight).total_seconds() // 60)
                # Leave out a day the recorded rates or costs don't cover, rather than show it at 0p
                if any((status_offset - view_minutes + 1) not in data or status_offset not in data for data in (rates_data, cost_data)):
                    continue

                self.minutes_now = minutes_now
                self.forecast_minutes = max(saved["forecast_minutes"], view_minutes)
                load_step = self.step_data_history(self.load_minutes, 0, forward=False, scale_today=1.0, scale_fixed=1.0, base_offset=status_offset)
                pv_step = self.step_data_history(self.pv_today, 0, forward=False, scale_today=1.0, scale_fixed=1.0, base_offset=status_offset)

                cost_array = self.history_cumulative_array(cost_data, status_offset, view_minutes, self.history_day_boundaries(view_midnight, view_minutes))
                soc_array = {minute: soc_data.get(status_offset - minute - 4, 0.0) for minute in range(0, view_minutes + 1)}

                self.minutes_now = 0
                self.midnight_utc = view_midnight
                self.rate_import = {minute: rates_data.get(status_offset - minute, 0.0) for minute in range(0, view_minutes + self.plan_interval_minutes)}
                self.rate_export = {minute: rates_export_data.get(status_offset - minute, 0.0) for minute in range(0, view_minutes + self.plan_interval_minutes)}
                self.rate_import_replicated = {}
                self.rate_export_replicated = {}
                self.alert_active_keep = self.history_events_in_view(alert_spans, view_midnight, view_minutes)[0]
                self.cost_today_sofar = 0
                self.import_today_now = 0
                self.export_today_now = 0
                self.carbon_today_sofar = 0
                self.pv_today_now = 0
                self.load_minutes_now = 0
                self.car_charging_hold = False
                self.iboost_energy_subtract = False
                self.load_exclude_subtract = False
                self.iboost_enable = False
                self.plan_debug = False
                self.carbon_enable = False
                self.car_charging_slots = [[] for _ in range(self.num_cars)]
                # Simulated values with no recorded history behind them: show nothing rather than another day's
                self.predict_clipped_best = {}
                self.predict_export_best = {}
                self.predict_battery_power_best = {}
                self.predict_grid_power_best = {}
                self.predict_iboost_best = {}
                self.predict_carbon_best = {}

                plan_html, plan_json = self.replay_history_day(
                    view_minutes=view_minutes,
                    status_offset=status_offset,
                    pv_step=pv_step,
                    load_step=load_step,
                    soc_array=soc_array,
                    cost_array=cost_array,
                    status_data=status_data,
                    prediction=None,
                    # Rebuilt once a day rather than once a slot, as the rolling History view is
                    refresh_minutes=self.history_day_refresh_minutes(),
                )
                # The renderer adds minutes to a fixed-offset midnight; label each row in the local time it really was
                if hasattr(self.local_tz, "normalize"):
                    for row in plan_json.get("rows") or []:
                        if row.get("slot_minute") is not None:
                            row["time"] = self.local_tz.normalize(view_midnight + timedelta(minutes=row["slot_minute"])).strftime(TIME_FORMAT)
                events, event_labels = self.history_events_in_view(event_spans, view_midnight, view_minutes)
                if event_labels:
                    plan_json["history_events"] = event_labels
                if billing:
                    self.minutes_now = minutes_now
                    self.attach_history_billing(plan_json, billing, view_midnight, view_minutes, status_offset, cost_data, import_cost_data, events)
                days[day.isoformat()] = plan_json
        finally:
            for name in HISTORY_DAY_FAKED_STATE:
                setattr(self, name, saved[name])
            self.car_charging_slots = saved["car_charging_slots"]
        return days

    def publish_rate_overrides(self):
        """Publish whether the current slot's import and export rates are a user override, so the History view can mark them later from the recorded history."""
        for direction, tags in (("import", self.rate_import_replicated), ("export", self.rate_export_replicated)):
            tag = (tags or {}).get(self.minutes_now)
            tag = tag if tag in RATE_OVERRIDE_TAGS else None
            self.dashboard_item(
                "binary_sensor." + self.prefix + "_rate_override_" + direction,
                state="on" if tag else "off",
                attributes={"friendly_name": "Predbat {} rate override".format(direction), "icon": "mdi:cash-edit", "tag": tag},
            )

    def publish_rate_and_threshold(self):
        """
        Publish energy rate data and thresholds
        """
        curr = self.currency_symbols[1]

        # Find discharging windows
        if self.rate_export:
            if self.rate_best_cost_threshold_export:
                self.rate_export_cost_threshold = self.rate_best_cost_threshold_export
                self.log("Export threshold used for optimisation was {}{}".format(self.rate_export_cost_threshold, curr))
            # With saving sessions valued at their real reward when planning against the baseline (#2090)
            self.publish_rates(self.rate_export_display or self.rate_export, True)

        # Find charging windows
        if self.rate_import:
            if self.rate_best_cost_threshold_charge:
                self.rate_import_cost_threshold = self.rate_best_cost_threshold_charge
                self.log("Import threshold used for optimisation was {}{}".format(self.rate_import_cost_threshold, curr))
            self.publish_rates(self.rate_import_display or self.rate_import, False)

        # And gas
        if self.rate_gas:
            self.publish_rates(self.rate_gas, False, gas=True)

    def log_option_best(self):
        """
        Log options
        """
        curr = self.currency_symbols[1]

        opts = ""
        opts += "mode({}), ".format(self.predbat_mode)
        opts += "calculate_export_oncharge({}), ".format(self.calculate_export_oncharge)
        opts += "set_export_freeze_only({}), ".format(self.set_export_freeze_only)
        opts += "set_export_block_cheap_import({}), ".format(self.set_export_block_cheap_import)
        opts += "set_charge_freeze_only({}), ".format(self.set_charge_freeze_only)
        opts += "set_discharge_during_charge({}), ".format(self.set_discharge_during_charge)
        opts += "combine_charge_slots({}), ".format(self.combine_charge_slots)
        opts += "combine_export_slots({}), ".format(self.combine_export_slots)
        opts += "combine_rate_threshold({}), ".format(self.combine_rate_threshold)
        opts += "best_soc_min({} kWh), ".format(self.best_soc_min)
        opts += "best_soc_max({} kWh), ".format(self.best_soc_max)
        opts += "best_soc_keep({} kWh), ".format(self.best_soc_keep)
        opts += "inverter_loss({}%), ".format(int((1 - self.inverter_loss) * 100.0))
        opts += "battery_loss({}%), ".format(int((1 - self.battery_loss) * 100.0))
        opts += "battery_loss_discharge ({}%), ".format(int((1 - self.battery_loss_discharge) * 100.0))
        opts += "inverter_hybrid({}), ".format(self.inverter_hybrid)
        opts += "metric_min_improvement({}{}), ".format(self.metric_min_improvement, curr)
        opts += "metric_min_improvement_export({}{}), ".format(self.metric_min_improvement_export, curr)
        opts += "metric_min_improvement_export_freeze({}{}), ".format(self.metric_min_improvement_export_freeze, curr)
        opts += "metric_battery_cycle({}{}/kWh), ".format(self.metric_battery_cycle, curr)
        if self.metric_battery_grid_charge_cost:
            opts += "metric_battery_grid_charge_cost({}{}/kWh), ".format(self.metric_battery_grid_charge_cost, curr)
        opts += "metric_battery_value_scaling({} x) ".format(self.metric_battery_value_scaling)
        if self.carbon_enable:
            opts += ", metric_carbon({}{}/kg) ".format(self.carbon_metric, curr)
        self.log("Calculate Best options: " + opts)

    def compute_rate_low_for_yesterday(self, past_rates, end_record):
        """
        Compute the lowest rate from yesterday's rate range only (k < end_record).

        Restricts the threshold to yesterday's window so that today's rates, which are
        progressively appended to past_rates as minutes_now increases, cannot lower the
        threshold and cause different charge windows to be found on each hourly savings
        recalculation.
        """
        yesterday_values = [v for k, v in past_rates.items() if k < end_record]
        if yesterday_values:
            return min(yesterday_values)
        if past_rates:
            return min(past_rates.values())
        return 0.0

    def history_to_future_rates(self, rates, offset, end_record):
        """
        Shift rates from the past into a future array
        """
        future_rates = {}
        if rates:
            for minute in range(0, end_record):
                future_rates[minute] = rates.get(minute - offset, 0.0)
        return future_rates

    def window_as_text(self, windows, percents, ignore_min=False, ignore_max=False):
        """
        Convert window in minutes to text string
        """
        txt = "[ "
        first_window = True
        for window_n in range(len(windows)):
            window = windows[window_n]
            if len(percents) <= window_n:
                percent = 0.0
            else:
                percent = percents[window_n]
            average = window["average"]

            if ignore_min and percent == 0.0:
                continue
            if ignore_max and export_mode_of(percent) == EXPORT_MODE_IDLE:
                continue

            if not first_window:
                txt += ", "
            first_window = False
            start_timestamp = self.midnight_utc + timedelta(minutes=window["start"])
            start_time = start_timestamp.strftime("%d-%m %H:%M:%S")
            end_timestamp = self.midnight_utc + timedelta(minutes=window["end"])
            end_time = end_timestamp.strftime("%d-%m %H:%M:%S")
            txt += start_time + " - "
            txt += end_time
            txt += " @ {}{} {}%".format(dp2(average), self.currency_symbols[1], dp2(export_limit_sort_key(percent)))
        txt += " ]"
        return txt

    def dashboard_item(self, entity, state, attributes, app=None):
        """
        Publish state and log dashboard item
        """
        self.set_state_wrapper(entity_id=entity, state=state, attributes=attributes)
        if app:
            self.dashboard_index_app[entity] = app
        else:
            if entity not in self.dashboard_index:
                self.dashboard_index.append(entity)
        self.dashboard_values[entity] = {}
        self.dashboard_values[entity]["state"] = state
        self.dashboard_values[entity]["attributes"] = attributes
