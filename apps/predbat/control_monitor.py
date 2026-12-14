# -----------------------------------------------------------------------------
# Predbat Home Battery System
# Copyright Trefor Southwell 2026 - All Rights Reserved
# This application maybe used for personal use only and not for commercial use
# -----------------------------------------------------------------------------
# Control failure monitor - detect Predbat's own commands not taking effect
# -----------------------------------------------------------------------------

"""Detect when the battery is not doing what Predbat commanded.

The control ledger (control_ledger.py) catches settings changed OUTSIDE Predbat. This catches the
other half: Predbat asked for Charging, Exporting, Freeze charging or Freeze exporting, and the
battery's measured power says it is not happening. In Demand (Eco) mode it judges the whole site instead: over
15-minute windows the batteries should cover load - PV, discharging for the house and charging from spare solar, and a
window where the whole fleet sits idle instead is a failure. Only idleness is judged: a fleet moving in any direction,
including one inverter cross-charging another, is not.

The expensive failure here is a false alarm, so judgement is deliberately conservative: a grace
period after entering a mode, a shortfall measured against the rate the battery can actually
deliver (the rate written, capped by the charge/discharge curve and battery temperature, and when
exporting by the AC and export headroom left after solar - so low-power, tapering, cold and
solar-limited batteries are not failures; the caller works that rate out and passes it in), no
judgement once the slot has ended, and several consecutive failing readings before anything is
reported. Each failed slot is reported, and counted, once.

This module has no engine dependencies so it can be tested standalone.
"""

from datetime import datetime

MODE_CHARGING = "Charging"
MODE_EXPORTING = "Exporting"
MODE_FREEZE_CHARGING = "Freeze charging"
MODE_FREEZE_EXPORTING = "Freeze exporting"
JUDGED_MODES = (MODE_CHARGING, MODE_EXPORTING, MODE_FREEZE_CHARGING, MODE_FREEZE_EXPORTING)

# Seconds after entering a mode in a slot before any reading is judged - the inverter needs time to
# act on the command, and cloud integrations can take minutes to report it.
GRACE_S = 300
# Consecutive failing readings after grace before a slot is declared failed.
CONFIRM_READINGS = 3
# Charging/Exporting fail when the measured power is below this fraction of the rate written.
FAIL_FRACTION = 0.25
# Below this requested rate there is too little power to judge; also the wrong-way flow a Freeze
# mode tolerates before it counts as failing.
FLOOR_W = 200
# Cap on the failed time credited between two readings, so a long gap in polling is not counted.
MAX_GAP_S = 120
# A reading closer than this to the previous one is ignored - a plan-cycle fetch and the 60s poll
# can land seconds apart and return the same sensor value.
MIN_GAP_S = 30
# The rolling window the 24h sensor reports over.
DEFAULT_WINDOW_S = 86400
# While the restore is unresolved, every this-many attempts (and the first) also searches history;
# the attempts in between read the entities' current state only. At one attempt per plan cycle this
# is roughly hourly, so a fresh install that never fails does not query 30 days of history forever.
RESTORE_HISTORY_EVERY = 12

# Demand (Eco) mode is judged for the whole site rather than per inverter.
MODE_DEMAND = "Demand"
SITE = "site"  # the inverter field of a Demand event
# The thresholds below are provisional placeholders, to be tuned against fleet data.
DEMAND_WINDOW_S = 900  # 15-minute integration window
DEMAND_MIN_READINGS = 8  # a window with fewer readings is not judged
DEMAND_FLOOR_W = 300  # an expected average below this is not judged
DEMAND_IDLE_FRACTION = 0.25  # gross battery activity below this fraction of expected is idle
DEMAND_MAX_GAP_S = 360  # a longer gap between readings discards the open window (a slow plan run is shorter)
DEMAND_STALE_S = 1800  # Demand not re-asserted by a plan run for this long stops being judged
DEMAND_MERGE_S = 3600  # a period's first failure extends a failure restored from before it that ended within this
# Within this of the reserve an inverter is expected not to discharge. Batteries stop short of the reserve Predbat sets:
# GivEnergy 2-3% above it, and some inverters (Sigenergy) hold a floor of their own above Predbat's reserve
DEMAND_RESERVE_MARGIN_PERCENT = 6
# At or above this SoC an inverter is expected not to charge: charging tapers well before full, so a battery at 90%+
# taking little of the surplus PV is not a failure
DEMAND_FULL_PERCENT = 90
# A window with this many readings where load - PV exceeded what the fleet can discharge is not judged: a load that
# size (typically an EV charger) is one the batteries cannot cover, and many are set up deliberately not to serve it
DEMAND_OVER_LIMIT_READINGS = 3
# A reading with load below DEMAND_NO_LOAD_W while PV is above DEMAND_FLOOR_W shows a load sensor that is not
# reporting (a house always draws something), which would have the batteries expected to absorb all of the PV. A
# window with DEMAND_NO_LOAD_READINGS or more of them is not judged
DEMAND_NO_LOAD_W = 50
DEMAND_NO_LOAD_READINGS = 3

DEMAND_PASS = "pass"
DEMAND_UNJUDGED = "unjudged"
DEMAND_IDLE = "idle"


def event_key(event):
    """Return the identity of a failure event: (inverter, mode, slot_start)."""
    return (event.get("inverter"), event.get("mode"), event.get("slot_start"))


def _is_number(value):
    """True for an int or float that is not a bool."""
    return isinstance(value, (int, float)) and not isinstance(value, bool)


def is_valid_event(event):
    """True when a restored event has every field the monitor relies on, with sane types."""
    if not isinstance(event, dict):
        return False
    inverter_id = event.get("inverter")
    if inverter_id == SITE:
        if event.get("mode") != MODE_DEMAND:
            return False
    elif not isinstance(inverter_id, int) or isinstance(inverter_id, bool):
        return False
    elif event.get("mode") not in JUDGED_MODES:
        return False
    return all(_is_number(event.get(field)) for field in ("slot_start", "slot_end", "at", "failed_minutes"))


def judge_reading(mode, requested_w, target_percent, battery_power_w, soc_percent):
    """
    Judge one reading against the mode Predbat commanded.

    Battery power follows Predbat's convention: negative is charging, positive is discharging.

    Returns:
        True if the reading is failing, False if it is passing, None if it cannot be judged (the
        target is already reached, or too little power was requested to tell).
    """
    if mode == MODE_CHARGING:
        if requested_w is None or requested_w < FLOOR_W or target_percent is None or soc_percent >= target_percent:
            return None
        return -battery_power_w < FAIL_FRACTION * requested_w
    if mode == MODE_EXPORTING:
        if requested_w is None or requested_w < FLOOR_W or target_percent is None or soc_percent <= target_percent:
            return None
        return battery_power_w < FAIL_FRACTION * requested_w
    if mode == MODE_FREEZE_CHARGING:
        return battery_power_w > FLOOR_W
    if mode == MODE_FREEZE_EXPORTING:
        return -battery_power_w > FLOOR_W
    return None


def demand_expected_w(load_w, pv_w, charge_capability_w, discharge_capability_w):
    """
    The battery power one reading in Demand should show: load - PV, positive for discharge, clamped to what the
    batteries can charge or discharge right now.
    """
    return max(-charge_capability_w, min(discharge_capability_w, load_w - pv_w))


def judge_demand_window(expected_w, gross_w):
    """
    Judge one Demand window from its average expected battery power and the fleet's average gross activity.

    Gross activity is the sum of every inverter's battery power ignoring direction, so a fleet cross-charging
    itself (one inverter charging from another) is active even though its net flow is near zero. Only an idle fleet
    fails: one moving in any direction, by any amount, is not judged a failure here.

    Returns:
        DEMAND_UNJUDGED when too little was expected to tell, DEMAND_IDLE when the fleet stayed idle, else DEMAND_PASS.
    """
    expected_size = abs(expected_w)
    if expected_size < DEMAND_FLOOR_W:
        return DEMAND_UNJUDGED
    if gross_w < DEMAND_IDLE_FRACTION * expected_size:
        return DEMAND_IDLE
    return DEMAND_PASS


def format_failure(event, tz=None):
    """Return the one-line Warn: log message for a newly confirmed failure."""

    def clock(timestamp):
        """Format an epoch timestamp as HH:MM in tz."""
        return datetime.fromtimestamp(timestamp, tz).strftime("%H:%M")

    measured = int(event.get("measured_w") or 0)
    if measured < 0:
        power_text = "battery charging at {}W".format(-measured)
    elif measured > 0:
        power_text = "battery discharging at {}W".format(measured)
    else:
        power_text = "battery idle"
    mode = event["mode"]
    if mode == MODE_DEMAND:
        expected = int(round(event.get("requested_w") or 0))
        direction = "discharge" if expected >= 0 else "charge"
        detail = "batteries idle ({}W moved) vs {}W {} expected (load - PV)".format(abs(measured), abs(expected), direction)
        return "Warn: Control failure: site {} {}-{} - {}".format(mode, clock(event["slot_start"]), clock(event["slot_end"]), detail)
    if mode == MODE_CHARGING:
        detail = "{} vs {}W charge requested".format(power_text, int(event["requested_w"]))
    elif mode == MODE_EXPORTING:
        detail = "{} vs {}W discharge requested".format(power_text, int(event["requested_w"]))
    elif mode == MODE_FREEZE_CHARGING:
        detail = "{}, {} allows at most {}W discharge".format(power_text, mode, FLOOR_W)
    else:
        detail = "{}, {} allows at most {}W charge".format(power_text, mode, FLOOR_W)
    return "Warn: Control failure: inverter {} {} {}-{} - {}".format(event["inverter"], mode, clock(event["slot_start"]), clock(event["slot_end"]), detail)


class ControlMonitor:
    """Track, per inverter, whether the battery is following the mode Predbat commanded."""

    def __init__(self):
        """Start with nothing tracked, no events and a total of zero."""
        self.tracking = {}  # inverter id -> per-slot tracking state
        self.events = []  # oldest first; also the durable store published in the sensor attributes
        self.total = 0  # lifetime count of failed slots
        self.restored = False  # True once the total has been read back from its entity, or first written
        self.restored_added = 0  # how much restore() added to total, so a reader can tell it from new failures
        self.restore_attempts = 0  # restore reads made while unresolved, for the history cadence
        self.demand = None  # the site's active Demand period, or None

    def _find_event(self, inverter_id, mode, slot_start):
        """Return the newest event for this inverter and mode whose slot contains slot_start, or None."""
        for event in reversed(self.events):
            if event.get("inverter") == inverter_id and event.get("mode") == mode and event["slot_start"] <= slot_start <= event["slot_end"]:
                return event
        return None

    def _attach_event(self, inverter_id, track):
        """
        Attach unattached tracking to an existing event for its slot, if there is one.

        Tracking can exist before the event that owns its slot does - after a restart execute_plan()
        sets the expectation before the publish cycle restores the events - so this is retried
        wherever such an event may have appeared. The two then share the merged slot.
        """
        if track["event"] is not None:
            return
        event = self._find_event(inverter_id, track["mode"], track["slot_start"])
        if event is None:
            return
        slot_end = max(event["slot_end"], track["slot_end"])
        track["event"] = event
        track["slot_start"] = event["slot_start"]
        track["slot_end"] = slot_end
        event["slot_end"] = slot_end

    def set_expectation(self, inverter_id, mode, slot_start, slot_end, target_percent, now, grace_s=GRACE_S):
        """
        Record what this inverter should be doing until the next plan run.

        The same mode with a start inside the current slot is the same slot - the planner splits a
        long charge into back-to-back windows - so it is extended in place and keeps its grace and
        counters. Anything else starts fresh tracking, attached to any existing event for that slot
        so that a re-entry, or a restart, cannot count it twice.

        Two ends are kept. slot_end is the span the slot has covered, only ever widened, which is what
        events are matched and de-duplicated on. deadline is the end most recently commanded, which
        is what judgement stops at: a replan can shorten the active window, and the inverter then
        rightly leaves the mode at the new end even if the next plan run is skipped.

        grace_s is how long after entering the mode before readings are judged: GRACE_S, or longer for an inverter
        whose readings arrive less often, so a reading taken before the command is not judged as its failure.
        """
        current = self.tracking.get(inverter_id)
        if current and current["mode"] == mode and current["slot_start"] <= slot_start <= current["slot_end"]:
            current["slot_end"] = max(current["slot_end"], slot_end)
            current["deadline"] = slot_end
            current["target_percent"] = target_percent
            if current["event"] is None:
                self._attach_event(inverter_id, current)
            else:
                current["event"]["slot_end"] = max(current["event"]["slot_end"], current["slot_end"])
            return
        deadline = slot_end
        event = self._find_event(inverter_id, mode, slot_start)
        if event is not None:
            slot_start = event["slot_start"]
            slot_end = max(slot_end, event["slot_end"])
            event["slot_end"] = slot_end
        self.tracking[inverter_id] = {
            "mode": mode,
            "slot_start": slot_start,
            "slot_end": slot_end,
            "deadline": deadline,
            "target_percent": target_percent,
            "entered_at": now,
            "grace_s": grace_s,
            "consecutive": 0,
            "pending_s": 0.0,
            "last_observed_at": None,
            "event": event,
        }

    def clear_expectation(self, inverter_id=None):
        """Stop judging one inverter, or every inverter when inverter_id is None. Recorded events are kept."""
        if inverter_id is None:
            self.tracking.clear()
            self.clear_demand()
        else:
            self.tracking.pop(inverter_id, None)

    def observe(self, inverter_id, battery_power_w, soc_percent, requested_charge_w, requested_discharge_w, now):
        """
        Judge one reading for one inverter.

        The requested rates are passed per reading rather than fixed when the expectation is set,
        because the 60s balancer can change them between plan runs. Charging is judged against the
        charge rate, Exporting against the discharge rate; the Freeze modes ignore both.

        Nothing is judged once the commanded end (the deadline) has passed: the 60s poll keeps
        observing when a plan run is skipped, and the battery has rightly left the mode by then.

        Returns:
            The new event dict when this reading confirms the slot as failed, otherwise None. A slot
            returns an event at most once.
        """
        track = self.tracking.get(inverter_id)
        if track is None or now >= track["deadline"]:
            return None
        last = track["last_observed_at"]
        if last is not None and now - last < MIN_GAP_S:
            return None
        track["last_observed_at"] = now
        grace_end = track["entered_at"] + track["grace_s"]
        if now < grace_end:
            return None

        mode = track["mode"]
        if mode == MODE_CHARGING:
            requested_w = requested_charge_w
        elif mode == MODE_EXPORTING:
            requested_w = requested_discharge_w
        else:
            requested_w = None
        if not judge_reading(mode, requested_w, track["target_percent"], battery_power_w, soc_percent):
            track["consecutive"] = 0
            track["pending_s"] = 0.0
            return None

        credited = 0.0
        if last is not None:
            credited = max(0.0, min(now - max(last, grace_end), MAX_GAP_S))

        event = track["event"]
        if event is not None:
            event["failed_minutes"] += credited / 60.0
            # Already counted; kept up so failing() can tell a slot still failing from one that cleared
            track["consecutive"] += 1
            return None

        track["consecutive"] += 1
        track["pending_s"] += credited
        if track["consecutive"] < CONFIRM_READINGS:
            return None

        event = {
            "inverter": inverter_id,
            "mode": mode,
            "slot_start": track["slot_start"],
            "slot_end": track["slot_end"],
            "at": now,
            "requested_w": requested_w,
            "measured_w": battery_power_w,
            "failed_minutes": track["pending_s"] / 60.0,
        }
        self.events.append(event)
        track["event"] = event
        self.total += 1
        return event

    def set_demand(self, now, grace_s=GRACE_S):
        """
        Record that the whole site is in Demand until the next plan run.

        Starts a Demand period if none is active. While one is, this only refreshes it, so its grace, open window and
        event carry on across plan runs; a period not refreshed within DEMAND_STALE_S expires.
        """
        if self.demand is not None:
            self.demand["refreshed_at"] = now
            return
        self.demand = {
            "period_start": now,
            "entered_at": now,
            "refreshed_at": now,
            "grace_s": grace_s,
            "window_start": None,
            "last_at": None,
            "last_expected": 0.0,
            "last_measured": 0.0,
            "last_gross": 0.0,
            "expected_ws": 0.0,
            "measured_ws": 0.0,
            "gross_ws": 0.0,
            "readings": 0,
            "first_inputs": None,
            "changed": False,
            "over_limit": 0,
            "no_load": 0,
            "judged": False,
            "last_verdict": None,
            "last_judged_at": None,
            "event": None,
        }

    def clear_demand(self):
        """Stop judging Demand: drop the active period and its open window. Recorded events are kept."""
        self.demand = None

    @staticmethod
    def _open_demand_window(demand, now, expected_w, measured_w, gross_w, inputs, over_limit, no_load):
        """
        Start a new integration window at this reading.

        inputs is the reading's raw (load, PV, net battery, gross battery) tuple, which later readings are compared
        with to tell a live window from one whose telemetry never changed; over_limit is 1 when this reading's
        load - PV exceeded what the fleet can discharge, else 0; no_load is 1 when this reading showed no load
        while PV was generating, else 0.
        """
        demand["window_start"] = now
        demand["last_at"] = now
        demand["last_expected"] = expected_w
        demand["last_measured"] = measured_w
        demand["last_gross"] = gross_w
        demand["expected_ws"] = 0.0
        demand["measured_ws"] = 0.0
        demand["gross_ws"] = 0.0
        demand["readings"] = 1
        demand["first_inputs"] = inputs
        demand["changed"] = False
        demand["over_limit"] = over_limit
        demand["no_load"] = no_load

    def _demand_event(self, demand, window_start):
        """
        The Demand event a failing window starting at window_start extends, or None for a new one.

        Within a period that is the event of the current failing run, released by a passing window. The period's
        first judged window may also extend a failure from before it - restored across a restart, or from just
        before a short charge or export - that ended within DEMAND_MERGE_S, so it is not counted twice.
        """
        if demand["event"] is not None:
            return demand["event"]
        if demand["judged"]:
            return None
        for event in reversed(self.events):
            if event.get("inverter") == SITE and event.get("mode") == MODE_DEMAND and event["slot_end"] >= window_start - DEMAND_MERGE_S:
                return event
        return None

    def observe_demand(self, load_w, pv_w, battery_w, gross_w, charge_capability_w, discharge_capability_w, now):
        """
        Integrate one site reading into the open Demand window, judging the window once it is DEMAND_WINDOW_S long.

        battery_w is the fleet's net battery power (positive is discharging) and gross_w the sum of each inverter's
        battery power ignoring direction. A reading inside the grace period, or closer than MIN_GAP_S to the last, is
        ignored; a gap longer than DEMAND_MAX_GAP_S throws the open window away and starts a new one. The reading
        that closes a window also opens the next. Demand not refreshed by set_demand() within DEMAND_STALE_S expires.

        A window is left unjudged when it has fewer than DEMAND_MIN_READINGS readings, when no reading in it differed
        from the first (telemetry that stopped updating, such as a cloud API repeating its last values), when load -
        PV exceeded the fleet's discharge capability in DEMAND_OVER_LIMIT_READINGS or more readings, or when load read
        below DEMAND_NO_LOAD_W while PV was above DEMAND_FLOOR_W in DEMAND_NO_LOAD_READINGS or more readings.

        Returns:
            None until a window closes, then a dict with window_start, window_end, expected_w, measured_w, gross_w
            (averages in W), readings, verdict, reason (why an unjudged window was not judged, else None), and event -
            the newly created event, or None when nothing new was counted.
        """
        demand = self.demand
        if demand is None:
            return None
        if now - demand["refreshed_at"] > DEMAND_STALE_S:
            self.demand = None
            return None
        last = demand["last_at"]
        if last is not None and now - last < MIN_GAP_S:
            return None
        if now < demand["entered_at"] + demand["grace_s"]:
            return None
        expected_w = demand_expected_w(load_w, pv_w, charge_capability_w, discharge_capability_w)
        inputs = (load_w, pv_w, battery_w, gross_w)
        over_limit = 1 if discharge_capability_w > 0 and load_w - pv_w > discharge_capability_w else 0
        no_load = 1 if load_w < DEMAND_NO_LOAD_W and pv_w > DEMAND_FLOOR_W else 0
        if demand["window_start"] is None or last is None or now - last > DEMAND_MAX_GAP_S:
            self._open_demand_window(demand, now, expected_w, battery_w, gross_w, inputs, over_limit, no_load)
            return None

        gap = now - last
        demand["expected_ws"] += (demand["last_expected"] + expected_w) / 2.0 * gap
        demand["measured_ws"] += (demand["last_measured"] + battery_w) / 2.0 * gap
        demand["gross_ws"] += (demand["last_gross"] + gross_w) / 2.0 * gap
        demand["readings"] += 1
        demand["over_limit"] += over_limit
        demand["no_load"] += no_load
        if inputs != demand["first_inputs"]:
            demand["changed"] = True
        demand["last_at"] = now
        demand["last_expected"] = expected_w
        demand["last_measured"] = battery_w
        demand["last_gross"] = gross_w
        window_start = demand["window_start"]
        elapsed = now - window_start
        if elapsed < DEMAND_WINDOW_S:
            return None

        average_expected = demand["expected_ws"] / elapsed
        average_measured = demand["measured_ws"] / elapsed
        average_gross = demand["gross_ws"] / elapsed
        readings = demand["readings"]
        reason = None
        if readings < DEMAND_MIN_READINGS:
            reason = "too few readings"
        elif not demand["changed"]:
            reason = "readings unchanged"
        elif demand["over_limit"] >= DEMAND_OVER_LIMIT_READINGS:
            reason = "load above discharge limit in {} readings".format(demand["over_limit"])
        elif demand["no_load"] >= DEMAND_NO_LOAD_READINGS:
            reason = "no load with PV in {} readings".format(demand["no_load"])
        verdict = DEMAND_UNJUDGED if reason else judge_demand_window(average_expected, average_gross)
        new_event = None
        if verdict == DEMAND_IDLE:
            event = self._demand_event(demand, window_start)
            if event is not None:
                # Re-confirmed now: a Demand failure can run for days, and recent_events() and prune() go by "at",
                # so leaving it at the first window would drop a still-failing event out of the 24-hour count
                event["at"] = now
                event["slot_end"] = max(event["slot_end"], now)
                event["failed_minutes"] += elapsed / 60.0
                event["requested_w"] = int(round(average_expected))
                event["measured_w"] = int(round(average_gross))
                event["verdict"] = verdict
            else:
                event = {
                    "inverter": SITE,
                    "mode": MODE_DEMAND,
                    "slot_start": demand["period_start"],
                    "slot_end": now,
                    "at": now,
                    "requested_w": int(round(average_expected)),
                    "measured_w": int(round(average_gross)),
                    "verdict": verdict,
                    "failed_minutes": elapsed / 60.0,
                }
                self.events.append(event)
                self.total += 1
                new_event = event
            demand["event"] = event
        elif verdict == DEMAND_PASS:
            demand["event"] = None
        if verdict != DEMAND_UNJUDGED:
            demand["judged"] = True
        demand["last_verdict"] = verdict
        demand["last_judged_at"] = now
        self._open_demand_window(demand, now, expected_w, battery_w, gross_w, inputs, over_limit, no_load)
        return {
            "window_start": window_start,
            "window_end": now,
            "expected_w": average_expected,
            "measured_w": average_measured,
            "gross_w": average_gross,
            "readings": readings,
            "verdict": verdict,
            "reason": reason,
            "event": new_event,
        }

    def failing(self, now):
        """
        Whether any inverter's slot is confirmed failed and its latest judged reading is still failing.

        A passing reading, or one that cannot be judged (the target reached), clears it, as does the
        commanded end passing or the expectation being cleared.

        Called from component threads while the plan thread adds and removes tracking, so it iterates a copy.

        Args:
            now (float): epoch seconds
        """
        for track in list(self.tracking.values()):
            if track["event"] is not None and track["consecutive"] > 0 and now < track["deadline"]:
                return True
        demand = self.demand
        return demand is not None and demand["last_verdict"] == DEMAND_IDLE and now - demand["last_judged_at"] <= 2 * DEMAND_WINDOW_S

    def recent_events(self, now, window_s=DEFAULT_WINDOW_S):
        """Return the events confirmed within the last window_s seconds, oldest first."""
        return [event for event in self.events if event["at"] >= now - window_s]

    def newest_events(self, limit):
        """Return the newest limit events, oldest first - the list published as the durable store."""
        return self.events[-limit:] if limit > 0 else []

    def prune(self, now, window_s=DEFAULT_WINDOW_S):
        """Drop events older than the window, except one still attached to a live slot."""
        live = [track.get("event") for track in self.tracking.values() if track.get("event") is not None]
        if self.demand is not None and self.demand["event"] is not None:
            live.append(self.demand["event"])
        self.events = [event for event in self.events if event["at"] >= now - window_s or any(event is owned for owned in live)]

    @staticmethod
    def by_mode(events):
        """Count events per mode."""
        counts = {}
        for event in events:
            counts[event["mode"]] = counts.get(event["mode"], 0) + 1
        return counts

    def restore(self, events, total):
        """
        Merge the events and lifetime total read back from the sensors after a restart.

        Events are merged on every call, de-duplicated by event_key and keeping the larger
        failed_minutes, and any tracking not yet attached to an event is attached to a restored
        event for its slot - so a slot that failed before the restart is not counted again. The
        total is merged once, the first time it reads as a number, as restored + total: until then
        the in-memory total holds only failures counted by this process, and taking the max would
        drop them.

        Returns:
            True once the total has been restored, now or on an earlier call.
        """
        if isinstance(events, list):
            for item in events:
                if not is_valid_event(item):
                    continue
                existing = next((event for event in self.events if event_key(event) == event_key(item)), None)
                if existing is None:
                    self.events.append(dict(item))
                else:
                    existing["failed_minutes"] = max(existing["failed_minutes"], item["failed_minutes"])
            self.events.sort(key=lambda event: event["at"])
        for inverter_id, track in self.tracking.items():
            self._attach_event(inverter_id, track)
        if self.restored:
            return True
        try:
            restored_total = int(float(total))
        except (TypeError, ValueError, OverflowError):
            return False
        if restored_total < 0:
            return False
        self.total += restored_total
        self.restored_added += restored_total
        self.restored = True
        return True

    def history_read_due(self):
        """
        Count one restore attempt and say whether it should also search history.

        True on the first attempt and every RESTORE_HISTORY_EVERY attempts after it; the attempts
        in between read current state only.
        """
        due = self.restore_attempts % RESTORE_HISTORY_EVERY == 0
        self.restore_attempts += 1
        return due
