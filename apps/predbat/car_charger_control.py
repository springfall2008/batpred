# -----------------------------------------------------------------------------
# Predbat Home Battery System
# Copyright Trefor Southwell 2026 - All Rights Reserved
# This application maybe used for personal use only and not for commercial use
# -----------------------------------------------------------------------------
"""Predbat-led EV charger control, shared by the charger components.

Each charger component used to carry its own copy of the same loop: read the car
charging plan, start the charger inside a planned window and stop it outside one,
put it back when something else changes it, and hand it back when Predbat is put in
read only mode or its control switch is turned off. CarChargerControl owns that loop
once; a component supplies only what is specific to its charger.
"""

from datetime import datetime, timedelta, timezone
import threading
import math
import json

from component_base import writes
from const import FORCE_HOLD_LEAD_MINUTES, PREDBAT_MODE_OPTIONS, PREDBAT_MODE_MONITOR
from utils import parse_car_plan_windows, in_car_plan_window, strptime_aware


def parse_dispatch_time(value):
    """Parse a dispatch start or end from an Octopus or Kraken dispatch sensor, or None.

    Octopus writes "2026-06-01T01:00:00+0000", Kraken ISO with a trailing Z.
    """
    if not isinstance(value, str) or not value:
        return None
    try:
        parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError:
        try:
            parsed = strptime_aware(value, "%Y-%m-%dT%H:%M:%S%z")
        except ValueError:
            return None
    # A time with no offset cannot be compared with the clock; both sources write UTC
    return parsed if parsed.tzinfo else parsed.replace(tzinfo=timezone.utc)


# A guest switch left on turns itself off after this long, for chargers that cannot tell a car was unplugged
GUEST_CHARGING_MAX_HOURS = 12

# How long a charger is held as it is while the Octopus or Kraken component wires its Intelligent devices.
# Discovery normally finishes in the first cycle or two; past this, one that never gets there (a failed login,
# say) is treated as cannot tell - warned about once, and a charger Predbat holds is handed back
OCTOPUS_DISCOVERY_WAIT_MINUTES = 15


# A hand-back still not confirmed this long after a force hold's end is warned about - it goes on being retried
FORCE_HOLD_SAFETY_MINUTES = 15

# Serialises the charger components' updates to the base's car_force_hold_until and car_charging_guest. Each update
# builds a new dict and rebinds it rather than changing the one in place, as the planner iterates them on another
# thread (plan.py car_cancel_slots()), and a dict changing size under that loop raises; the lock stops two
# components' copies from each dropping the other's change
FORCE_HOLD_PUBLISH_LOCK = threading.Lock()

# The strings get_arg() reads as true for a boolean setting
CONTROL_TRUE_STRINGS = ("on", "true", "yes", "enabled", "enable", "connected")


def parse_control_setting(value):
    """Normalise a charger's control setting from apps.yaml to None, True or False.

    The settings have no default, so that unset can mean "follow the automatic setup" - but
    that also skips get_arg()'s boolean conversion, which only runs against a boolean
    default. Without this a quoted "false", or a 0, would read as set and not False.
    """
    if value is None or isinstance(value, bool):
        return value
    if isinstance(value, str):
        return value.strip().lower() in CONTROL_TRUE_STRINGS
    return bool(value)


class ChargerControlDeferred(Exception):
    """Raised by a component's charger_control_release_one() when the charger cannot be released yet.

    For a charger that has not been heard from, say. Unlike a failure it is not reported: the
    charger stays held and the release is tried again next cycle.
    """


def _ev_timestamp(value):
    """Read an absolute supplier time without guessing the local time zone."""
    stamp = datetime.fromisoformat(value.replace("Z", "+00:00"))
    if stamp.tzinfo is None:
        raise ValueError("Missing timezone")
    return stamp.timestamp()


class PriceTariff:
    """Supplier checks shared by Hub and direct chargers."""

    @staticmethod
    def cheap(api, now, threshold, spans):
        """Check a booked credit or the explicit import tariff at one instant."""
        if any(_ev_timestamp(s["start"]) <= now < _ev_timestamp(s["end"]) for s in spans):
            return threshold >= 0
        # The optimizer also includes smart dispatch discounts and forecast
        # repetitions. Neither establishes the price of an Octopus Boost.
        rates = api.tariffs["import"].get("data") or []
        matches = [r["value_inc_vat"] for r in rates if r.get("valid_from") and _ev_timestamp(r["valid_from"]) <= now and (not r.get("valid_to") or now < _ev_timestamp(r["valid_to"]))]
        return bool(matches) and all(type(rate) in (float, int) and math.isfinite(rate) and rate <= threshold for rate in matches)

    @staticmethod
    async def supplier(api, device, action):
        """Submit one supplier command on the Octopus component loop."""
        mutation = "mutation { updateBoostCharge(input: {deviceId: %s, action: %s}) { id } }" % (json.dumps(device), action)
        data = await api.on_component_loop(api.async_graphql_query(mutation, "price-boost-" + action.lower(), returns_data=False), timeout=15, what="Price Boost request")
        return bool(data and (data.get("updateBoostCharge") or {}).get("id"))

    @staticmethod
    async def state(api, device):
        """Return the SmartFlex state, False for a missing or suspended device, or None for a failed poll."""
        query = "query { devices(accountNumber: %s, deviceId: %s) { id status { currentState isSuspended } } }" % (json.dumps(api.account_id), json.dumps(device))
        try:
            data = await api.on_component_loop(api.async_graphql_query(query, "price-boost-state"), timeout=12, what="Price Boost state")
        except (TimeoutError, OSError):
            return None
        if not data or data.get("devices") is None:
            return None
        for row in data["devices"]:
            if row["id"] == device:
                status = row.get("status") or {}
                if status.get("isSuspended") is True:
                    return False
                return status.get("currentState") if status.get("isSuspended") is False else None
        return False


class DirectPriceCharge(PriceTariff):
    """Use one explicitly selected direct charger, independently of the ordinary schedule."""

    def __init__(self, provider):
        """Keep charger ownership separate from schedule and export holds."""
        self.provider = provider
        self.owner = None
        self.previous = None
        self.window = None
        self.blocked = False
        self.resume_at = None

    def budget(self, component, now, spans, period):
        """Reserve one poll plus command latency at 24 kW of whole-home import before starting another interval."""
        previous = self.previous
        try:
            entities = component.get_arg("import_today", None, indirect=False)
            if isinstance(entities, str):
                entities = [entities]
            if not entities or not isinstance(entities, list):
                return False
            total = 0
            stamps = []
            for entity in entities:
                raw = component.get_state_wrapper(entity, raw=True)
                stamp = _ev_timestamp(raw["last_changed"])
                value = float(component.get_state_wrapper(entity, required_unit="kWh"))
                if not 0 <= now - stamp <= period + 60 or not math.isfinite(value) or value < 0:
                    return False
                stamps.append(stamp)
                total += value
        except (ValueError, KeyError, TypeError, AttributeError):
            return False
        self.previous = (min(stamps), max(stamps), total)
        for span in spans:
            start, end = _ev_timestamp(span["start"]), _ev_timestamp(span["end"])
            if not start <= now < end:
                continue
            if end - start != 3600:
                return False
            if not self.window or self.window[0] != start:
                baseline = self.previous if max(stamps) <= start else previous
                if not baseline or not start - period - 60 <= baseline[0] <= baseline[1] <= start:
                    return False
                self.window = (start, baseline[2])
            if previous and (total < previous[2] or min(stamps) < previous[0]):
                self.window = (start, None)
            initial = self.window[1]
            reserve = 24 * (min(end, now + period + 30) - min(stamps)) / 3600
            if initial is None or total < initial:
                return False
            if total - initial >= 15.5 - reserve:
                if self.owner:
                    self.resume_at = end
                return False
            return True
        return True

    def awaiting_start(self, snapshot, now, period):
        """Do not mistake an unchanged pre-start reading for a stop or a manual override."""
        # GE Cloud handles pending commands itself and can stop without a new poll.
        if self.provider == "gecloud" or self.owner.get("confirmed") or not snapshot or not snapshot["start"] or snapshot["active"]:
            return False
        prior = self.owner["prior"]
        if any(snapshot.get(key) != prior.get(key) for key in ("mode", "paused", "target")):
            return False
        # Wallbox and Zappi run control after polling. Ohme and Hypervolt can tick
        # without a new mode reading, even after the usual poll and command delay.
        started = self.owner["started"]
        return now < started + period + 30 or snapshot.get("observed", now) <= started

    async def release(self, component, api, chargers, now):
        """Cancel only our supplier request, or restore only the charger we changed."""
        saved = self.owner
        if saved["supplier"]:
            if not saved.get("finished") and (not api or not await self.supplier(api, saved["device"], "CANCEL")):
                return
        else:
            handle = chargers.get(saved["key"])
            if handle is None or self.awaiting_start(component.price_snapshot(handle), now, component.price_poll_seconds()):
                return
            if not await component.price_restore(handle, saved["prior"]):
                return
        self.owner = None
        self.blocked = True
        await component.price_save()
        component.log("Info: {} price charging ended".format(self.provider))

    def restore(self, document):
        """Recover an outstanding release before considering another start."""
        saved = document.get("price_charge")
        if isinstance(saved, dict) and {"supplier", "device", "key", "prior", "started"} <= saved.keys():
            self.owner = dict(saved, ending=True)

    async def eligible(self, component, api, chargers, now, threshold):
        """Choose the supplier or the physical charger from a live, unsuspended Octopus response."""
        if type(threshold) not in (int, float) or not -100 <= threshold <= 100 or not api or len(chargers) != 1:
            return None
        if not api.is_intelligent_go_tariff(api.tariffs["import"]["tariffCode"]) or len(api.intelligent_devices) != 1:
            return None
        device, info = next(iter(api.intelligent_devices.items()))
        if info.get("is_charger") is not False or info.get("status") != "LIVE" or info.get("suspended") is not False:
            return None
        key, handle = next(iter(chargers.items()))
        period = component.price_poll_seconds()
        spans = api.billing_credit_events()
        budget = self.budget(component, now, spans, period) if spans else True
        if self.resume_at is not None and now >= self.resume_at:
            self.blocked = False
            self.resume_at = None
        if not self.cheap(api, now, threshold, spans):
            self.blocked = False
            return None
        if self.blocked or not budget or not self.cheap(api, now + period + 30, threshold, spans):
            return None
        if any(_ev_timestamp(slot["start"]) <= now + period + 30 and now < _ev_timestamp(slot["end"]) and slot.get("source") not in ("BOOST", "bump-charge") for slot in info.get("planned_dispatches", [])):
            return None
        if not component.charger_control_connected(handle):
            return None
        prior = component.price_snapshot(handle)
        if prior is None:
            return None
        if self.owner:
            if key != self.owner["key"] or device != self.owner["device"]:
                return None
            if self.owner["supplier"] and now - self.owner["started"] < 120:
                return self.owner
        elif prior["busy"]:
            return None
        state = await self.state(api, device)
        if self.owner:
            if self.owner["supplier"]:
                if state and state != "BOOSTING":
                    self.owner["finished"] = True
                return self.owner if state in (None, "BOOSTING") else None
            # A missed poll can preserve a charge, but cannot authorise a new one.
            if state not in (None, "SMART_CONTROL_NOT_AVAILABLE"):
                return None
            if prior["active"]:
                self.owner["confirmed"] = True
                return self.owner
            return self.owner if self.awaiting_start(prior, now, period) else None
        if state not in ("SMART_CONTROL_CAPABLE", "SMART_CONTROL_NOT_AVAILABLE"):
            return None
        if state == "SMART_CONTROL_NOT_AVAILABLE" and not prior["start"]:
            return None
        return dict(key=key, device=device, supplier=state == "SMART_CONTROL_CAPABLE", prior=prior, started=now)

    async def tick(self, component, now, threshold):
        """Persist the original mode before a write, including a write whose response might be lost."""
        storage = component.storage
        if not storage or component.charger_control_read_only_now():
            return
        if threshold is None and not self.owner:
            return
        api = component.base.components.get_component("octopus")
        chargers = {str(key): handle for key, handle in component.charger_control_chargers()}
        candidate = None
        if not (self.owner and self.owner.get("ending")) and not component.charger_control_force_holds and not component.charger_control_guest and not component.charger_control_state and not component.charger_control_active:
            try:
                if component.base.predbat_mode in PREDBAT_MODE_OPTIONS and component.base.predbat_mode != PREDBAT_MODE_OPTIONS[PREDBAT_MODE_MONITOR]:
                    candidate = await self.eligible(component, api, chargers, now.timestamp(), threshold)
            except (KeyError, AttributeError, TypeError, ValueError, OSError, TimeoutError) as error:
                component.log("Warn: Price charging unavailable ({})".format(type(error).__name__))
        if component.charger_control_read_only_now():
            return
        if self.owner:
            if not candidate:
                self.owner["ending"] = True
                await self.release(component, api, chargers, now.timestamp())
            return
        if not candidate:
            return
        candidate["ending"] = True
        self.owner = candidate
        if not await component.price_save():
            self.owner = None
            return
        if candidate["supplier"]:
            if not await self.supplier(api, candidate["device"], "BOOST"):
                return
        else:
            await component.price_start(chargers[candidate["key"]])
        candidate["ending"] = False
        component.log("Info: {} price charging requested".format(self.provider))


class CarChargerControl:
    """Mixin that drives a component's EV chargers from Predbat's per-car charging plan.

    The component calls charger_control_setup() from initialize(), decides for itself
    whether control may run (setting charger_control_active), and calls
    charger_control_tick() from its run loop.

    It supplies the charger-specific parts:

    - charger_control_chargers(): (key, handle) pairs. The key must be stable and hashable;
      the handle is passed back to the methods below. With discovery off they are in car
      order, so the Nth charger follows car N.
    - charger_control_send(handle, charge, car_n): turn the charger on or off.
    - charger_control_release_one(handle, charge): hand a charger Predbat last set to
      charge back to its owner.

    and may override:

    - charger_control_connected(handle): False leaves the charger alone this cycle.
    - charger_control_drifted(handle, charge): True when the charger is no longer in the
      state Predbat last set, so it is set again.
    - charger_control_car_count(): how many cars have a plan to follow, with discovery off.
    - charger_control_device_id(key, handle): the charger's device_id in the component's
      discovery report, needed with discovery on.
    - charger_control_car_plugged(handle): False once a car is unplugged, which ends guest
      charging. Defaults to charger_control_connected().
    - charger_control_hand_to_octopus(handle, charge): let go of a charger Octopus is taking
      over, without starting a charge.
    - charger_control_unplugged(handle): True when the charger reports its car unplugged, so a
      charger Predbat stopped is released then rather than holding the next car. Defaults to False.

    With charger_control_discovery on - set by the component once allow_automatic_charger_config()
    has returned True - each charger follows the car the discovery coordinator gave it, whatever
    its place in the list. Nothing is started or stopped until a plan made after the number was
    given is published, and a charger the coordinator has not answered for yet is neither driven
    nor released. See charger_control_assignments() and charger_control_plan_ready().

    Chargers with no car to follow are left alone rather than stopped: a charger whose
    car has no plan would otherwise read as "not planned" and be stopped mid-charge. One
    Predbat was already holding when its car went away is released rather than stranded.

    The guest charging switch hands the chargers back so a car Predbat is not planning for
    can charge. It turns itself off when a car plugged in after it was switched on is
    unplugged again, on chargers that can tell, and otherwise after GUEST_CHARGING_MAX_HOURS.

    A car whose Octopus Intelligent dispatches are delivered by Octopus driving the charger
    itself is left to Octopus - see charger_control_octopus_drives_charger(). Where Octopus
    instead drives the car, the charger is left alone too, unless the user turns on
    octopus_intelligent_charger_follows_car - Predbat then drives the charger from the slot
    sensor that carries the Octopus dispatches, so the car cannot charge outside them on its
    own timers. See charger_control_octopus_drives_car().

    send and release_one must raise when the charger refuses, so nothing is recorded as
    done and the next cycle tries again; the component catches it in its run loop. A release
    that cannot happen yet raises ChargerControlDeferred instead, which keeps the charger held
    without being reported.

    For a component with storage, the chargers Predbat holds are saved with the control switch,
    so a restart can still release a charger an earlier session stopped. A stop is recorded
    before it is sent, as one whose reply is lost may still have been applied.

    A force hold keeps a car off through a slot the plan has cancelled for an export
    (car_charging_cancel_for_export), overriding whoever drives the charger - Octopus included,
    so it runs whether or not Predbat-led control is on. See charger_control_force_hold_tick().
    A component that can do it overrides:

    - charger_control_can_force_hold(handle): True for a charger that can be force-held.
    - charger_control_force_pause(handle, saved): one step towards stopping the charger,
      returning the pre-hold state to keep (saved is None on the first call).
    - charger_control_force_stopped(handle, saved): is the charger confirmed stopped? Asked every
      cycle of the hold, and the pause sent again whenever it is not.
    - charger_control_force_resume(handle, saved): one step towards handing back exactly what
      force_pause changed.
    - charger_control_force_handed_back(handle, saved): is the hand-back confirmed?

    The pause and resume raise on a refusal, as send does, and are tried again next cycle.
    """

    def charger_control_setup(self, log_name, noun, storage_module=None, storage_key=None, storage_field=None, control=None, switch_prefix=None, control_setting=None):
        """Initialise the shared control state.

        Args:
            log_name: How the component names itself in log lines, e.g. "myenergi".
            noun: What the chargers are called in log lines, e.g. "Zappi".
            storage_module, storage_key, storage_field: Where the control switch and the chargers
                Predbat holds are persisted - for a component with no switch (Ohme), just the latter.
                Left as None neither survives a restart.
            control: The component's control setting from apps.yaml. None (unset) lets control
                run wherever the component's automatic setup maps chargers to cars; False turns
                it off; True also drives a charger whose Octopus arrangement cannot be told.
            switch_prefix: The component's entity name, e.g. "gecloud", for its guest charging
                switch. Left as None the component has no guest switch.
            control_setting: The apps.yaml name of the control setting, e.g. "ge_cloud_evc_control",
                named in the warning when Predbat cannot tell whether Octopus drives a charger.
        """
        self.charger_control_config = control
        self.charger_control_log_name = log_name
        self.charger_control_noun = noun
        self.charger_control_storage = (storage_module, storage_key, storage_field) if storage_module else None
        self.charger_control_active = False
        # Do the chargers follow the car numbers the discovery coordinator gives them, rather than their place in the list
        self.charger_control_discovery = False
        # charger key -> the car it was last seen to have with discovery on, None for no car
        self.charger_control_given_cars = {}
        # The runtime switch, on unless the user turns it off. Restored from storage at startup.
        self.charger_control_enabled = True
        # Why control was last released, None while Predbat holds the chargers
        self.charger_control_released = None
        # car_n -> [(start, end)] from the last plan read
        self.charger_control_windows = {}
        # charger key -> True/False, the state Predbat last set. Only chargers Predbat has moved are here.
        # Saved with the control switch when the component has storage.
        self.charger_control_state = {}
        # Held chargers whose state is not confirmed - a stop that did not confirm, or one restored after a
        # restart - so the plan's command is sent again even though it matches what is held
        self.charger_control_unconfirmed = set()
        # A save of the control state that has not gone through yet
        self.charger_control_save_pending = False
        # Whether the saved control state has been read; a read that failed is tried again each tick
        self.charger_control_loaded = False
        self.charger_control_setting = control_setting
        # car_n -> why that car's charger is left alone ("octopus", "car", "discovering", "discovery_failed" or "unknown"), so
        # each reason is logged once rather than every cycle, and again only when it changes
        self.charger_control_octopus_cars = {}
        # car_n -> when that car began waiting for Octopus or Kraken discovery. Kept per car, so one car whose
        # driver is known cannot keep restarting the clock of another still waiting
        self.charger_control_discovery_since = {}
        self.charger_control_switch_prefix = switch_prefix
        self.price_charge = DirectPriceCharge(switch_prefix)
        # Guest charging: deliberately not persisted, so a restart puts Predbat back in charge
        self.charger_control_guest = False
        # When the first control cycle saw guest charging on; the chargers seen empty since, and those
        # a car has then been plugged in to - only an unplug from one of those ends guest charging
        self.charger_control_guest_since = None
        self.charger_control_guest_empty = set()
        self.charger_control_guest_connected = set()
        # charger key -> its force hold: {"car": car_n, "end": ISO 8601 with offset, "saved": what force_pause
        # returned (None until it first has), "stopped": confirmed stopped, "warned": the overdue warning given}.
        # Saved with the control switch, so a restart still hands back a charger an earlier session held off
        self.charger_control_force_holds = {}
        # charger key -> the end of a hold the user ended themselves, so it is not started again for the rest of that slot.
        # Saved beside the holds, so a restart mid-slot does not start it again
        self.charger_control_force_hold_ended = {}
        # car_n -> the value this component last put in the base's car_force_hold_until, so only its own entry is ever cleared
        self.charger_control_force_hold_published = {}

    def charger_control_connected(self, handle):
        """Is a car on the cable - chargers that cannot tell are always treated as connected."""
        return True

    def charger_control_drifted(self, handle, charge):
        """Has the charger moved away from the state Predbat last set - never, unless the charger can tell."""
        return False

    def charger_control_car_plugged(self, handle):
        """Is a car plugged in, for ending guest charging - kept apart from charger_control_connected().

        A charger can report its plug state without Predbat also skipping commands to it while
        it is empty, which is what charger_control_connected() returning False would mean.
        """
        return self.charger_control_connected(handle)

    def charger_control_unplugged(self, handle):
        """Does the charger report its car unplugged - never, unless the charger can tell."""
        return False

    def charger_control_car_count(self):
        """How many cars have a plan to follow, with discovery off."""
        return self.num_cars

    def charger_control_device_id(self, key, handle):
        """The charger's device_id in the component's discovery report - None, which reads as not told its car, unless the component says."""
        return None

    def charger_control_told(self, key, handle):
        """The discovery coordinator's answer for a charger: (car or None, when given), or None when it has not been told either way."""
        device_id = self.charger_control_device_id(key, handle)
        return None if device_id is None else self.discovery_charger_car(device_id)

    def charger_control_assignments(self):
        """Which car each charger follows, as (car, key, handle), car None for a charger with no car.

        With discovery off a charger's car is its place in the list, up to charger_control_car_count(). With it on, it is the
        car the coordinator gave it. A charger it has not answered for is left out: letting go of one only because its
        report is not in yet would start a charge Predbat had stopped.
        """
        chargers = self.charger_control_chargers()
        if not self.charger_control_discovery:
            car_count = self.charger_control_car_count()
            return [(car_n if car_n < car_count else None, key, handle) for car_n, (key, handle) in enumerate(chargers)]
        try:
            # The live setting, as self.num_cars lags a cycle behind the coordinator raising it
            num_cars = int(float(self.get_arg("num_cars", None)))
        except (TypeError, ValueError, OverflowError):
            num_cars = 0
        assignments = []
        for key, handle in chargers:
            told = self.charger_control_told(key, handle)
            if told is not None:
                car_n = told[0]
                assignments.append((car_n if car_n is not None and car_n < num_cars else None, key, handle))
        return assignments

    def charger_control_plan_ready(self, car_n, key, handle):
        """Is car_n still this charger's car, with a car plan published from a cycle that began after it was given it - always, with discovery off.

        An older plan was made for whichever charger had the number before, or by an earlier run. The car is asked again as the
        coordinator can change it, and a newer plan be published, while another charger is sent its command.
        """
        if not self.charger_control_discovery:
            return True
        told = self.charger_control_told(key, handle)
        published = self.base.car_plan_published
        return told is not None and told[0] == car_n and published is not None and published > told[1]

    async def charger_control_follow_numbers(self):
        """Carry what is kept per car number over to the numbers discovery now gives the chargers.

        Why a car was left alone, and how long it had waited for Octopus, belong to the charger that had the number, so both
        are dropped for the old and the new car. A force hold moves with its charger - compared with the hold's own car,
        as one restored after a restart carries the earlier run's number.
        """
        if not self.charger_control_discovery:
            return
        assignments = self.charger_control_assignments()
        for car_n, key, _handle in assignments:
            previous = self.charger_control_given_cars.get(key)
            if key in self.charger_control_given_cars and previous == car_n:
                continue
            self.charger_control_given_cars[key] = car_n
            for changed in (previous, car_n):
                self.charger_control_octopus_cars.pop(changed, None)
                self.charger_control_discovery_since.pop(changed, None)
        moved = set()
        for car_n, key, _handle in assignments:
            hold = self.charger_control_force_holds.get(key)
            # One with no car now keeps its number, for the hand-back to tell the planner
            if hold is not None and car_n is not None and hold["car"] != car_n:
                moved.add(hold["car"])
                hold["car"] = car_n
        if moved:
            # The planner hears the new cars from the hold's own step, later this cycle
            for car_n in moved - {hold["car"] for hold in self.charger_control_force_holds.values()}:
                self.charger_control_clear_force_hold_until(car_n)
            await self.charger_control_save()

    def charger_control_octopus_drives_charger(self, car_n):
        """Does Octopus Intelligent deliver this car's dispatches by driving its charger?

        True: Octopus switches the charger itself, so Predbat must leave it alone or the two
        would fight - whatever octopus_intelligent_charging says, as that switch only changes
        Predbat's own planning and Octopus goes on driving the charger regardless. False: there
        is no Octopus Intelligent car here, or Octopus drives the car rather than the charger -
        see charger_control_octopus_drives_car() for what Predbat does then. None: the car is on
        Octopus Intelligent but which device Octopus drives cannot be told, or not yet.

        Read from the car's own wired dispatch sensor rather than from any one component:
        the Octopus and Kraken components both publish the device's is_charger on it, and
        reading it there cannot pair a car with some other car's device.
        """
        slot = self.charger_control_dispatch_sensor(car_n)
        if not slot:
            # Not wired for this car - but the Octopus component may simply not have got there yet
            return None if self.charger_control_octopus_discovering() else False
        if car_n == 0 and self.charger_control_slots_claimed():
            # Another charger component (Ohme) supplies car 0's Intelligent slots from the charger itself
            return True
        return self.charger_control_dispatch_is_charger(slot)

    def charger_control_slots_claimed(self):
        """Has another charger component (Ohme) claimed car 0's Intelligent car wiring.

        The claim is for car 0 alone, the car that component wires. Since #5443 it covers only the
        ready time and charge limit: the Ohme supplies the planned slots, and the Octopus component
        goes on wiring its own dispatch sensors into octopus_intelligent_slot, one per device. So a
        second car has a sensor of its own and is judged on what that sensor says.
        """
        owner = getattr(self.base, "car_slot_owner", None)
        return bool(owner and owner != "octopus")

    def charger_control_dispatch_is_charger(self, slot):
        """What a dispatch sensor says about whether its Intelligent device is the charger: True, False or None.

        None for a sensor that does not say - not published yet, one that never does (the Octopus
        Energy HA integration, an Ohme slot sensor), or one that has lost its value, which is not
        the same as "not the charger".
        """
        is_charger = self.get_state_wrapper(slot, attribute="is_charger")
        if is_charger is None:
            return None
        if isinstance(is_charger, str) and is_charger.strip().lower() in ("unknown", "unavailable", "none", ""):
            return None
        return parse_control_setting(is_charger)

    def charger_control_octopus_drives_car(self, car_n):
        """Does Octopus Intelligent deliver this car's dispatches by driving the car itself?

        The car is the Intelligent device (a BMW or Volkswagen linked to Octopus, say), so the car
        starts and stops its own charge and the charger only supplies it. Predbat then leaves the
        charger alone unless switch.predbat_octopus_intelligent_charger_follows_car is on, in which
        case it drives the charger to the dispatches so the car cannot also charge on its own timers.
        """
        slot = self.charger_control_dispatch_sensor(car_n)
        if not slot:
            return False
        if car_n == 0 and self.charger_control_slots_claimed():
            return False
        return self.charger_control_dispatch_is_charger(slot) is False

    def charger_control_octopus_discovering(self):
        """Is the Octopus or Kraken component still to wire its Intelligent devices into the car slots?

        Only a component running its automatic setup ever wires them, so one with
        octopus_automatic off is never "still discovering" - waiting on it would leave the
        charger alone for good. How long each car has waited is kept, see charger_control_discovery_overdue().
        """
        components = getattr(self.base, "components", None)
        discovering = False
        if components:
            octopus = components.get_component("octopus")
            # Kraken wires its SmartFlex devices in the same run that first succeeds - from its cache,
            # or from a fresh discovery - so until then its slots may simply not be there yet
            kraken = components.get_component("kraken")
            discovering = (octopus is not None and octopus.automatic and octopus.intelligent_config_devices is None) or (kraken is not None and not kraken.api_started)
        if not discovering:
            self.charger_control_discovery_since = {}
        return discovering

    def charger_control_discovery_overdue(self, car_n):
        """Has car car_n's wait for Octopus or Kraken discovery gone on past OCTOPUS_DISCOVERY_WAIT_MINUTES?

        The clock starts the first time this is asked for the car during a wait.

        Discovery normally finishes in a cycle or two. One that does not - a Kraken login that keeps
        failing, say - still cannot say whether Octopus drives the charger, so it is then treated as
        "cannot tell" rather than waited on for good.
        """
        since = self.charger_control_discovery_since.setdefault(car_n, datetime.now())
        return (datetime.now() - since).total_seconds() >= OCTOPUS_DISCOVERY_WAIT_MINUTES * 60

    def charger_control_log_left_alone(self, car_n, why):
        """Say why a car's charger is being left alone.

        Waiting for Octopus discovery normally clears within a cycle or two, so it is Info. A
        dispatch sensor that does not say which device Octopus drives never clears on its own,
        and leaves the charger uncontrolled, so it is a warning naming the setting that fixes it.
        """
        name = self.charger_control_log_name
        noun = self.charger_control_noun
        if why == "octopus":
            self.log("Info: {}: Octopus Intelligent drives car {}'s {}, leaving it to Octopus".format(name, car_n, noun))
        elif why == "car":
            self.log(
                "Info: {}: Octopus Intelligent drives car {} itself, leaving its {} alone - in expert mode, turn on switch.{}_octopus_intelligent_charger_follows_car for Predbat to drive the {} to the dispatches".format(
                    name, car_n, noun, self.prefix, noun
                )
            )
        elif why == "discovering":
            self.log("Info: {}: waiting for the Octopus or Kraken component to find its devices before controlling car {}'s {}".format(name, car_n, noun))
        elif why == "discovery_failed":
            setting = self.charger_control_setting or "the {} control setting".format(noun)
            self.log(
                "Warn: {}: the Octopus or Kraken component has not found its devices after {} minutes, so Predbat cannot tell whether Octopus Intelligent drives car {}'s {} and is leaving it alone. Check that component, or set {}: true in apps.yaml if the {} is not the Octopus device".format(
                    name, OCTOPUS_DISCOVERY_WAIT_MINUTES, car_n, noun, setting, noun
                )
            )
        else:
            setting = self.charger_control_setting or "the {} control setting".format(noun)
            self.log(
                "Warn: {}: cannot tell whether Octopus Intelligent drives car {}'s {} - its dispatch sensor does not say - so Predbat is leaving the {} alone. Set {}: true in apps.yaml if the {} is not the Octopus device".format(
                    name, car_n, noun, noun, setting, noun
                )
            )

    @writes
    async def charger_control_hand_to_octopus(self, handle, charge):
        """Let go of a charger Octopus is taking over, without starting a charge.

        A normal release undoes a stop so a car is never stranded, but here Octopus decides
        when the charger runs - starting it would charge outside its dispatches. A charger
        Predbat had left running is released as usual; one it had stopped is left for Octopus.
        """
        if charge:
            await self.charger_control_release_one(handle, charge)

    def charger_control_guest_entity(self):
        """The guest charging switch's entity id, or None for a component without one."""
        if self.charger_control_switch_prefix is None:
            return None
        return "switch.{}_{}_guest_charging".format(self.prefix, self.charger_control_switch_prefix)

    def charger_control_publish_guest(self, app):
        """Publish the guest charging switch - called only while control is active."""
        entity = self.charger_control_guest_entity()
        if entity is None:
            return
        self.dashboard_item(
            entity,
            state="on" if self.charger_control_guest else "off",
            attributes={"friendly_name": "{} Guest Charging".format(self.charger_control_noun), "icon": "mdi:account-arrow-right"},
            app=app,
        )

    async def charger_control_guest_event(self, entity_id, service):
        """Handle the guest charging switch, returning True when entity_id was it."""
        if self.charger_control_switch_prefix is None or not entity_id.endswith("_{}_guest_charging".format(self.charger_control_switch_prefix)):
            return False
        self.charger_control_set_guest(not self.charger_control_guest if service == "toggle" else service == "turn_on")
        return True

    def charger_control_set_guest(self, on, why=None):
        """Turn guest charging on or off, starting its unplug and time limits afresh."""
        self.charger_control_guest = bool(on)
        self.charger_control_guest_since = None
        self.charger_control_guest_empty = set()
        self.charger_control_guest_connected = set()
        self.log("Info: {}: guest charging switched {}{}".format(self.charger_control_log_name, "on" if on else "off", " - {}".format(why) if why else ""))

    def charger_control_guest_over(self, now):
        """Why guest charging should end now, or None while it should carry on.

        A charger only ends it by going empty, then plugged in, then empty again after it was
        switched on. A car already on a charger at that point may be the owner's, unplugged to
        make way for the guest, so its unplug must not end it - the cost is that a guest who
        plugged in first is left to the time limit. Chargers that cannot tell always read as
        plugged in, which also leaves them to the time limit.
        """
        if self.charger_control_guest_since is None:
            self.charger_control_guest_since = now
        if (now - self.charger_control_guest_since).total_seconds() >= GUEST_CHARGING_MAX_HOURS * 3600:
            return "on for {} hours".format(GUEST_CHARGING_MAX_HOURS)
        for car_n, key, handle in self.charger_control_assignments():
            if car_n is None:
                continue
            if not self.charger_control_car_plugged(handle):
                if key in self.charger_control_guest_connected:
                    return "the guest's car was unplugged from {} {}".format(self.charger_control_noun, key)
                self.charger_control_guest_empty.add(key)
            elif key in self.charger_control_guest_empty:
                self.charger_control_guest_connected.add(key)
        return None

    def charger_control_read_only_now(self):
        """Is Predbat in read only mode: the setting, or Axle's VPP read only.

        Not the base's set_read_only attribute: reset() leaves it True until the first update_pred(),
        which comes after a component's first runs, so it would release every charger Predbat holds on
        each restart. Axle forces read only by setting only the attribute, so its own flag is read too.
        """
        return bool(self.get_arg("set_read_only", False)) or bool(self.base.set_read_only_axle)

    async def charger_control_set_enabled(self, enabled):
        """Handle the control switch being turned on or off, and persist it."""
        self.charger_control_enabled = bool(enabled)
        self.log("Info: {}: {} control switched {}".format(self.charger_control_log_name, self.charger_control_noun, "on" if self.charger_control_enabled else "off"))
        await self.charger_control_save_enabled()

    async def charger_control_save_enabled(self):
        """Persist the control switch so an off survives a restart - see charger_control_save()."""
        await self.charger_control_save()

    async def charger_control_save(self):
        """Persist the control switch and the chargers Predbat holds.

        Without the switch a restart would silently take back a charger the user had deliberately
        released, which they would only notice when the car charged at the wrong time; without the
        held chargers it would forget one it had stopped, and could never release it.
        Fails soft: no Storage component just means neither survives a restart.
        """
        if self.charger_control_storage is None or self.storage is None:
            return
        module, key, field = self.charger_control_storage
        # Set until a save goes through, so a failed one is tried again even if nothing has changed since
        self.charger_control_save_pending = True
        try:
            # Storage reports serialisation and I/O failures by returning False rather than raising
            document = dict(self.charger_control_extra_state())
            if self.price_charge.owner:
                document["price_charge"] = dict(self.price_charge.owner)
            document.update({field: self.charger_control_enabled, "held": dict(self.charger_control_state)})
            if self.charger_control_force_holds:
                # Only while there is one: the whole document is rewritten each save, so leaving it out is no holds,
                # and the document is unchanged for anyone not using car_charging_cancel_for_export
                document["force_holds"] = {key: dict(hold) for key, hold in self.charger_control_force_holds.items()}
            ended = {key: end.isoformat() for key, end in self.charger_control_force_hold_ended.items() if end is not None}
            if ended:
                # Likewise only while there is one, so a restart mid-slot keeps the user's "no hold for the rest of this slot"
                document["force_hold_ended"] = ended
            if await self.storage.save(module, key, document) is False:
                raise OSError("storage refused the save")
            self.charger_control_save_pending = False
        except Exception as exc:
            self.log("Warn: {}: could not save the {} control state, it may revert to the last saved state on restart: {}".format(self.charger_control_log_name, self.charger_control_noun, exc))

    def charger_control_extra_state(self):
        """Anything else of the component's own to save in the same document - none unless it says so."""
        return {}

    def charger_control_restore_extra(self, saved):
        """Restore what charger_control_extra_state() saved, from the loaded document - nothing unless the component says so."""

    async def charger_control_load_enabled(self):
        """Restore the control switch, and the chargers Predbat held, from storage; the switch is left on when nothing is saved.

        Returns False only when the read failed, so a component can try again next cycle.

        Called before the first control cycle: the switch has to carry its restored state
        from the start, or a restart with control switched off would take the charger back
        for a cycle and then hand it over again.
        """
        if self.charger_control_storage is None or self.storage is None:
            self.charger_control_loaded = True
            return True
        module, key, field = self.charger_control_storage
        try:
            saved = await self.storage.load(module, key)
        except Exception as exc:
            self.log("Warn: {}: could not read the {} control switch state: {}".format(self.charger_control_log_name, self.charger_control_noun, exc))
            return False
        self.charger_control_loaded = True
        if not isinstance(saved, dict):
            return True
        self.price_charge.restore(saved)
        if field in saved:
            self.charger_control_enabled = bool(saved[field])
            if not self.charger_control_enabled:
                self.log("Info: {}: {} control is switched off from the last session".format(self.charger_control_log_name, self.charger_control_noun))
        held = saved.get("held")
        if isinstance(held, dict):
            # Merged under what this session already holds, which is newer
            for charger_key, charge in held.items():
                if str(charger_key) not in self.charger_control_state:
                    self.charger_control_state[str(charger_key)] = bool(charge)
                    # Not confirmed: the charger may have been changed while Predbat was down, and not every
                    # charger can tell, so the first cycle sends the plan's command again as it did before
                    self.charger_control_unconfirmed.add(str(charger_key))
        self.charger_control_restore_force_holds(saved.get("force_holds"))
        self.charger_control_restore_force_hold_ended(saved.get("force_hold_ended"))
        self.charger_control_restore_extra(saved)
        return True

    def charger_control_restore_force_holds(self, force_holds):
        """Restore the force holds an earlier session saved, under any this session already has.

        A hold that cannot be read is dropped with a warning: what it would have to hand back is unknown,
        and keeping it would only stall the charger's control for good.
        """
        if not isinstance(force_holds, dict):
            return
        for charger_key, hold in force_holds.items():
            key = str(charger_key)
            if key in self.charger_control_force_holds:
                continue
            end = self.charger_control_force_hold_end(hold)
            if end is None or not isinstance(hold.get("car"), int) or isinstance(hold.get("car"), bool):
                self.log("Warn: {}: could not read the saved force hold on {} {}, dropping it - check the {} is charging as it should".format(self.charger_control_log_name, self.charger_control_noun, key, self.charger_control_noun))
                continue
            saved = hold.get("saved")
            self.charger_control_force_holds[key] = {
                "car": hold["car"],
                "end": end.isoformat(),
                "saved": saved if isinstance(saved, dict) else None,
                "stopped": bool(hold.get("stopped")),
                "warned": bool(hold.get("warned")),
            }
            with FORCE_HOLD_PUBLISH_LOCK:
                # Only the component restarted: what the planner still has from before is this hold's own to clear
                published = self.base.car_force_hold_until.get(hold["car"])
                if published == end:
                    self.charger_control_force_hold_published[hold["car"]] = published

    def charger_control_restore_force_hold_ended(self, ended):
        """Restore the holds the user ended in an earlier session, under any this session has; an unreadable one is skipped.

        Skipping one only means a still-cancelled slot may be held again, as it was before these were saved.
        """
        if not isinstance(ended, dict):
            return
        for charger_key, end in ended.items():
            key = str(charger_key)
            end = self.charger_control_force_hold_end({"end": end})
            if end is not None and key not in self.charger_control_force_hold_ended:
                self.charger_control_force_hold_ended[key] = end

    def charger_control_refresh_windows(self, now):
        """Read Predbat's planned car charging windows into charger_control_windows: for every car, or with discovery on the chargers' own.

        The slot sensor's own on/off state only refreshes on Predbat's 5 minute cycle, so the
        planned attribute is parsed and judged against the clock here instead - otherwise
        every window boundary would be acted on up to 5 minutes late.

        Returns True once at least one car's plan has been read, False while no slot sensor
        has ever been published - which is what stops a restart stopping a charge before
        Predbat has decided anything. A car whose own plan has not been published yet is left
        out of charger_control_windows, so it reads as unknown rather than as an empty plan; one
        whose plan has gone missing after being read keeps the windows last read.
        """
        windows = {}
        found = False
        if self.charger_control_discovery:
            cars = [car_n for car_n, _key, _handle in self.charger_control_assignments() if car_n is not None]
        else:
            cars = range(self.charger_control_car_count())
        for car_n in cars:
            postfix = "" if car_n == 0 else "_{}".format(car_n)
            planned = self.get_state_wrapper("binary_sensor.{}_car_charging_slot{}".format(self.prefix, postfix), attribute="planned")
            if planned is None:
                # A plan read before and missing now (the sensor recreated, say) keeps its last
                # windows - they are absolute times - rather than turning into an empty plan that
                # would stop a car mid-charge
                if car_n in self.charger_control_windows:
                    windows[car_n] = self.charger_control_windows[car_n]
                    found = True
                continue
            found = True
            windows[car_n] = parse_car_plan_windows(planned, now, self.local_tz)
        self.charger_control_windows = windows
        return found

    def charger_control_should_charge(self, car_n, now):
        """Is now inside one of the planned charging windows for this car, or an Octopus dispatch."""
        return in_car_plan_window(self.charger_control_windows.get(car_n, []), now) or self.charger_control_dispatch_active(car_n, now)

    def charger_control_dispatch_active(self, car_n, now):
        """Is an Octopus Intelligent dispatch running for this car right now?

        Only reached for a charger Predbat drives, so here Octopus drives the car. The plan
        carries the dispatches too, but is only republished every 5 minutes and leaves out a
        dispatch Octopus has not given any energy yet - following the dispatch sensor as well
        stops the charger holding the car off for the first minutes of a new dispatch. With
        octopus_intelligent_charging off Predbat follows only its own plan.

        The dispatch times on the sensor are judged against the clock rather than its on/off
        state, which only refreshes every couple of minutes and would run the charger on past
        the end of a dispatch. A sensor with no dispatch times falls back to its state.

        While Octopus Smart Control is off the sensor goes on listing the plan Octopus made
        before, which nothing will act on (#5339), so of the planned dispatches only a charger's
        own schedule is followed - a bump charge included, Octopus dispatches nothing to a
        suspended device - and the sensor's state, which reflects that plan too, is not fallen
        back on.
        """
        if not self.get_arg("octopus_intelligent_charging", True):
            return False
        slot = self.charger_control_dispatch_sensor(car_n)
        if not slot:
            return False
        smart_control_off = self.base.octopus_smart_control_off(car_n, save=False)
        dispatches = []
        for attribute in ("planned_dispatches", "completed_dispatches"):
            value = self.get_state_wrapper(slot, attribute=attribute)
            if isinstance(value, list):
                if smart_control_off and attribute == "planned_dispatches":
                    value = self.base.smart_control_off_slots(value, False)
                dispatches.extend(value)
        if not dispatches:
            return not smart_control_off and self.get_state_wrapper(slot) == "on"
        for dispatch in dispatches:
            if not isinstance(dispatch, dict):
                continue
            start = parse_dispatch_time(dispatch.get("start"))
            end = parse_dispatch_time(dispatch.get("end"))
            if start and end and start <= now < end:
                return True
        return False

    def charger_control_dispatch_sensor(self, car_n):
        """The Octopus Intelligent dispatch sensor wired to this car, or None."""
        slots = self.get_arg("octopus_intelligent_slot", None, indirect=False)
        if slots and not isinstance(slots, list):
            slots = [slots]
        if not slots or car_n >= len(slots):
            return None
        slot = slots[car_n]
        # An apps.yaml default whose regex matched nothing (yet) is still its literal "re:" string - not an entity
        if not slot or (isinstance(slot, str) and slot.startswith("re:")):
            return None
        return slot

    async def price_save(self):
        """Require a successful control state write before a charge command."""
        if not self.charger_control_storage or not self.storage:
            return False
        await self.charger_control_save()
        return not self.charger_control_save_pending

    def price_poll_seconds(self):
        """Direct charging is reconciled once per component poll."""
        return 60

    @writes
    async def charger_price_tick(self, now):
        """Run independently of permanent scheduling. A named integration prevents duplicate commands."""
        if not self.charger_control_switch_prefix or not self.charger_control_loaded:
            return
        target = self.get_arg("car_price_boost_charger", None, indirect=False)
        threshold = self.get_arg("car_price_boost_pence", None, indirect=False) if target == self.charger_control_switch_prefix else None
        if threshold is None and not self.price_charge.owner:
            return
        await self.price_charge.tick(self, now, threshold)

    async def charger_control_tick(self, now):
        """Run one cycle of charger control, releasing rather than just going quiet.

        Read only mode, the control switch and guest charging are all releases: Predbat may
        have left a charger stopped, and walking away from that would strand the car unable
        to charge - or leave the guest unable to.
        A component stop deliberately does not release, as that is nearly always a restart
        and releasing would glitch an in-progress charge.

        The caller passes now so every charger is judged against one instant.
        """
        if not self.charger_control_loaded:
            # A read that failed at start-up - or one a component never got to - is tried again, so a
            # charger an earlier session held is not forgotten for the rest of this one
            await self.charger_control_load_enabled()
        if self.charger_control_save_pending:
            # A save that failed is tried again each cycle, not only when a hold next changes
            await self.charger_control_save()
        await self.charger_control_follow_numbers()
        force_failure = None
        if self.charger_control_loaded:
            # Before the control checks, so a force hold runs with Predbat-led control off - Octopus driving the
            # charger, say. Not until the saved state has been read, as a save before then would overwrite it
            try:
                await self.charger_control_force_hold_tick(now)
            except self.charger_control_fatal_errors:
                raise
            except Exception as exc:
                # Raised once the rest of the cycle has run, so one charger refusing a hold step does not
                # also stop every other charger being driven from its plan
                force_failure = exc
        await self.charger_control_tick_control(now)
        await self.charger_price_tick(now)
        if force_failure is not None:
            raise force_failure

    def charger_control_force_tick_wanted(self):
        """Should a component whose Predbat-led control is off still run charger_control_force_tick(): the hold is
        wanted (the switch on, not read only), a hold is still under way and must be handed back, or guest charging
        is on - from a switch left over from when control was on - so the guest's car must reach the planner."""
        price = self.price_charge
        return (
            bool(self.charger_control_force_holds)
            or self.charger_control_force_hold_wanted()
            or bool(self.charger_control_guest)
            or bool(price.owner)
            or (price.provider in ("hypervolt", "ohme") and self.get_arg("car_price_boost_charger", None, indirect=False) == price.provider)
        )

    async def charger_control_force_tick(self, now):
        """Run only the force hold part of a cycle, for a component that does not tick while Predbat-led control is off.

        An Octopus-led car's charger is not driven by Predbat, so control is usually off, yet a slot the plan cancels
        must still be held off. As charger_control_tick() does, the saved state is read first and a failed save is
        retried, but nothing is released: Predbat-led control's releases stay with the component's full tick.
        """
        if not self.charger_control_loaded:
            await self.charger_control_load_enabled()
        if self.charger_control_save_pending:
            await self.charger_control_save()
        await self.charger_control_follow_numbers()
        if self.charger_control_guest:
            # Guest charging ends on the same terms as with control on, where charger_control_tick_control() checks it
            why = self.charger_control_guest_over(now)
            if why:
                self.charger_control_set_guest(False, why)
        if self.charger_control_loaded:
            await self.charger_control_force_hold_tick(now)
            await self.charger_price_tick(now)

    async def charger_control_tick_control(self, now):
        """The Predbat-led part of a cycle: release while control is off or handed back, otherwise drive from the plan."""
        if not self.charger_control_active:
            # A charger an earlier session held - control since turned off in apps.yaml - is still released.
            # Only for a component that ticks while control is off; one that does not leaves it held
            if self.charger_control_state:
                if self.charger_control_released is None:
                    self.log("Info: {}: releasing the {} because {} control is not enabled".format(self.charger_control_log_name, self.charger_control_noun, self.charger_control_noun))
                    self.charger_control_released = "Control not enabled"
                await self.charger_control_release_inactive()
            return
        if self.charger_control_guest:
            why = self.charger_control_guest_over(now)
            if why:
                self.charger_control_set_guest(False, why)
        reason = None
        if self.charger_control_read_only_now():
            reason = "Read only mode"
        elif not self.charger_control_enabled:
            reason = "The {} control switch".format(self.charger_control_noun)
        elif self.charger_control_guest:
            reason = "Guest charging"
        if reason:
            if self.charger_control_released is None:
                self.log("Info: {}: releasing the {} because of: {}".format(self.charger_control_log_name, self.charger_control_noun, reason))
                self.charger_control_released = reason
            # Every cycle while the reason holds, not just the first: a charger that refused, or could not
            # be released yet, is still held and is tried again. Once all are released this does nothing
            await self.charger_control_release()
            return
        if self.charger_control_released is not None:
            self.log("Info: {}: {} cleared, resuming {} control".format(self.charger_control_log_name, self.charger_control_released, self.charger_control_noun))
            self.charger_control_released = None
        await self.charger_control_apply(now)

    # Exceptions that stop charger_control_each() at once - an account-wide refusal such as a rate limit,
    # where going on to the next charger would only be refused too and the component must back off
    charger_control_fatal_errors = ()

    async def charger_control_each(self, steps):
        """Await each step in turn - one coroutine factory per charger - so one charger that
        refuses a command does not stop the others being handled. The first failure is raised
        once every step has had its turn, for the component's run loop to log and retry."""
        failure = None
        for step in steps:
            try:
                await step()
            except ChargerControlDeferred:
                # Kept held, and tried again next cycle without being reported
                continue
            except self.charger_control_fatal_errors:
                raise
            except Exception as exc:
                if failure is None:
                    failure = exc
        if failure is not None:
            raise failure

    async def charger_control_release(self):
        """Hand back every charger Predbat has moved, forgetting each once it is released.

        A charger that refuses stays held, so the next cycle retries just that one.
        """
        held = [(key, handle) for key, handle in self.charger_control_chargers() if key in self.charger_control_state and key not in self.charger_control_force_holds]
        await self.charger_control_each([lambda key=key, handle=handle: self.charger_control_release_held(key, handle) for key, handle in held])

    async def charger_control_release_inactive(self):
        """Hand back every held charger while control is off: to Octopus where Octopus now drives it, released otherwise.

        As the active path does - a plain release would start a charge Octopus is scheduling. A charger
        with no car, which cannot be asked about, is released.
        """
        steps = []
        for car_n, key, handle in self.charger_control_assignments():
            if key not in self.charger_control_state or key in self.charger_control_force_holds:
                # A force-held charger is the hold's to hand back - releasing it would undo the hold
                continue
            if car_n is not None and self.charger_control_octopus_drives_charger(car_n) is True:
                steps.append(lambda key=key, handle=handle: self.charger_control_hand_over_held(key, handle))
            else:
                steps.append(lambda key=key, handle=handle: self.charger_control_release_held(key, handle))
        await self.charger_control_each(steps)

    async def charger_control_hand_over_held(self, key, handle):
        """Hand one held charger to Octopus, then forget it - after, so a failed command is retried."""
        await self.charger_control_hand_to_octopus(handle, self.charger_control_state[key])
        await self.charger_control_forget(key)

    async def charger_control_forget(self, key):
        """Stop holding a charger, and save that."""
        del self.charger_control_state[key]
        self.charger_control_unconfirmed.discard(key)
        await self.charger_control_save()

    async def charger_control_hold(self, key, charge):
        """Hold a charger in the state Predbat set, saving only when that changes."""
        changed = self.charger_control_state.get(key) != charge
        self.charger_control_state[key] = charge
        if changed:
            # A save that failed earlier is retried at the start of each cycle, see charger_control_tick()
            await self.charger_control_save()

    async def charger_control_hand_over_all(self):
        """Hand every held charger to Octopus, each on its own so one refusing does not strand the rest."""
        held = [(key, handle) for key, handle in self.charger_control_chargers() if key in self.charger_control_state]
        await self.charger_control_each([lambda key=key, handle=handle: self.charger_control_hand_over_held(key, handle) for key, handle in held])

    async def charger_control_release_held(self, key, handle):
        """Release one charger Predbat holds, then forget it."""
        await self.charger_control_release_one(handle, self.charger_control_state[key])
        await self.charger_control_forget(key)

    async def charger_control_apply(self, now):
        """Drive every charger from its car's plan: on inside a planned window, off outside one.

        Predbat holds the charger for as long as it is in control, and puts it back if it has
        drifted from what was last set - purely edge-triggered control diverges silently once
        anything else touches the charger. A charger with no car connected is left alone.

        With discovery on and no plan read, nothing is started or stopped, but a charger with no car, unplugged
        or now Octopus's to drive is still let go.
        """
        assignments = self.charger_control_assignments()
        # Asked before the windows are read, as a plan published in between would not be the one just read
        ready = {key for car_n, key, handle in assignments if self.charger_control_plan_ready(car_n, key, handle)}
        if not self.charger_control_refresh_windows(now):
            if not self.charger_control_discovery:
                return
            ready = set()
        steps = [lambda key=key, handle=handle: self.charger_control_car_gone(key, handle) for car_n, key, handle in assignments if car_n is None]
        steps += [lambda car_n=car_n, key=key, handle=handle: self.charger_control_drive_one(car_n, key, handle, now, key in ready) for car_n, key, handle in assignments if car_n is not None]
        await self.charger_control_each(steps)

    async def charger_control_car_gone(self, key, handle):
        """Release a charger Predbat holds whose car has gone: num_cars dropped, or discovery gives it none.

        It would otherwise never be commanded again, left charging or stopped with nobody in control.
        """
        if key in self.charger_control_state and key not in self.charger_control_force_holds:
            self.log("Info: {}: {} {} no longer has a car to follow, releasing it".format(self.charger_control_log_name, self.charger_control_noun, key))
            await self.charger_control_release_held(key, handle)

    async def charger_control_drive_one(self, car_n, key, handle, now, ready):
        """Drive one charger from car car_n's plan, or leave it to Octopus - not one force-held, which the hold drives.

        ready is whether the plan just read is newer than the charger's car number; until it is, the charger keeps what
        Predbat last set.
        """
        if key in self.charger_control_force_holds:
            return
        if self.charger_control_discovery:
            told = self.charger_control_told(key, handle)
            if told is None or told[0] != car_n:
                # Given another car while the chargers before this one were sent their commands: letting go of it because of
                # the old car could start a charge Predbat had stopped, so it is left as it is until the next cycle
                return
        drives = self.charger_control_octopus_drives_charger(car_n)
        if drives is not None:
            # Known either way, so a later wait for discovery starts its clock afresh
            self.charger_control_discovery_since.pop(car_n, None)
        # Octopus drives the car itself: the charger is left alone too, unless the user has asked
        # Predbat to drive it to the dispatches - or has turned Octopus Intelligent charging off in
        # Predbat, which then plans the car itself and drives the charger to that plan
        car_driven = drives is False and self.get_arg("octopus_intelligent_charging", True) and not self.get_arg("octopus_intelligent_charger_follows_car", False) and self.charger_control_octopus_drives_car(car_n)
        # An explicit control: true is the user saying their charger is not the Octopus
        # device, so it overrides "cannot tell" - but never a known charge point
        if drives is True or car_driven or (drives is None and self.charger_control_config is not True):
            if drives:
                why = "octopus"
            elif car_driven:
                why = "car"
            elif self.charger_control_octopus_discovering():
                why = "discovery_failed" if self.charger_control_discovery_overdue(car_n) else "discovering"
            else:
                why = "unknown"
            if self.charger_control_octopus_cars.get(car_n) != why:
                self.charger_control_log_left_alone(car_n, why)
                self.charger_control_octopus_cars[car_n] = why
            if key in self.charger_control_state:
                if why == "octopus":
                    # Handed over before it is forgotten, so a failed command is retried next cycle
                    await self.charger_control_hand_over_held(key, handle)
                elif why != "discovering":
                    # Nobody is known to be taking it over - with Octopus driving the car, nobody drives the
                    # charger - so a stop is undone rather than left in place
                    await self.charger_control_release_held(key, handle)
                # While discovery is under way the charger stays as it is, and held, so it is settled
                # either way once discovery has finished - releasing would start a charge Predbat had stopped
            return
        if car_n in self.charger_control_octopus_cars:
            self.log("Info: {}: car {} is no longer left to Octopus, Predbat drives the {}".format(self.charger_control_log_name, car_n, self.charger_control_noun))
            del self.charger_control_octopus_cars[car_n]
        if self.charger_control_unplugged(handle):
            if key in self.charger_control_state:
                # Handed back when the car goes: a stop that outlived the unplug would hold the next car,
                # and a charger left allowed would charge it outside the plan
                self.log("Info: {}: car {} was unplugged from {} {}, releasing it".format(self.charger_control_log_name, car_n, self.charger_control_noun, key))
                await self.charger_control_release_held(key, handle)
            # An empty charger is not driven - stopping it now would only be released again next cycle
            return
        if not ready or not self.charger_control_plan_ready(car_n, key, handle):
            # Asked again, as the number may have changed while the chargers before this one were sent their commands
            return
        if not self.charger_control_connected(handle):
            return
        if car_n not in self.charger_control_windows and (key not in self.charger_control_state or key in self.charger_control_unconfirmed) and not self.charger_control_dispatch_active(car_n, now):
            # This car's plan has not been published yet - one car's slot sensor can appear before
            # another's - and no dispatch says to charge, so Predbat knows nothing to act on: an
            # absent plan is not an empty one, and stopping the charger would cut off a charge.
            # A charger Predbat already holds is still driven, so one a dispatch started is stopped
            # when the dispatch ends rather than left running with nobody in control - but not one only
            # restored after a restart, which waits for its plan like any other
            return
        charge = self.charger_control_should_charge(car_n, now)
        last = self.charger_control_state.get(key, None)
        drifted = self.charger_control_drifted(handle, charge)
        unconfirmed = key in self.charger_control_unconfirmed
        if last == charge and not drifted and not unconfirmed:
            return
        if last == charge and not unconfirmed:
            self.log("Info: {}: {} {} was changed away from what Predbat set, re-applying".format(self.charger_control_log_name, self.charger_control_noun, key))
        if charge:
            await self.charger_control_send(handle, charge, car_n)
            self.charger_control_unconfirmed.discard(key)
            await self.charger_control_hold(key, charge)
            return
        # A stop is recorded, and saved, before it is sent: one whose reply is lost may still have been
        # applied, and must then be released like any other. Until it confirms it is sent again each cycle
        self.charger_control_unconfirmed.add(key)
        await self.charger_control_hold(key, False)
        await self.charger_control_send(handle, charge, car_n)
        self.charger_control_unconfirmed.discard(key)

    def charger_control_can_force_hold(self, handle):
        """Can this charger be force-held off for a slot cancelled for an export - no, unless the component says so."""
        return False

    async def charger_control_force_pause(self, handle, saved):
        """Take one step towards stopping the charger, returning the pre-hold state to keep.

        saved is None on the first call, and what the last call returned after that. What is returned
        must be JSON-serialisable and hold no secrets, as it is saved. Raises on a refusal.
        """
        return saved or {}

    def charger_control_force_stopped(self, handle, saved):
        """Is the charger confirmed stopped - never, unless the component can tell."""
        return False

    async def charger_control_force_resume(self, handle, saved):
        """Take one step towards handing back exactly what force_pause changed. Raises on a refusal.

        saved is {} when no force_pause call had returned before the hold ended.
        """

    async def charger_control_force_handed_back(self, handle, saved):
        """Is the hand-back confirmed - yes, unless the component can tell."""
        return True

    def charger_control_force_hold_wanted(self):
        """Should cancelled slots be force-held: the switch is on, Predbat is not in read only mode, and guest charging is off.

        A guest's car is not one Predbat plans for, so a hold must never stop it: one under way is handed back.
        """
        return bool(self.get_arg("car_charging_cancel_for_export", False)) and not self.charger_control_read_only_now() and not self.charger_control_guest

    def charger_control_cancelled_windows(self, car_n, now):
        """Car car_n's slots the plan has cancelled for an export, as time-ordered (start, end) pairs.

        Read from the car charging slot sensor's cancelled_for_export attribute. Windows that touch or
        overlap are merged, so back-to-back cancelled slots are one hold rather than a hand-back and a
        fresh pause at the join.
        """
        postfix = "" if car_n == 0 else "_{}".format(car_n)
        cancelled = self.get_state_wrapper("binary_sensor.{}_car_charging_slot{}".format(self.prefix, postfix), attribute="cancelled_for_export")
        if not isinstance(cancelled, list):
            return []
        merged = []
        for start, end in sorted(parse_car_plan_windows(cancelled, now, self.local_tz)):
            if merged and start <= merged[-1][1]:
                merged[-1] = (merged[-1][0], max(merged[-1][1], end))
            else:
                merged.append((start, end))
        return merged

    def charger_control_force_hold_end(self, hold):
        """When a force hold ends, as an aware UTC datetime, or None for a record that cannot be read."""
        if not isinstance(hold, dict) or not isinstance(hold.get("end"), str):
            return None
        try:
            end = datetime.fromisoformat(hold["end"])
        except ValueError:
            return None
        # A time with no offset cannot be compared with the clock
        return end.astimezone(timezone.utc) if end.tzinfo else None

    def charger_control_force_hold_busy(self, now):
        """Is a force hold under way, or due to start soon - for a component to poll its chargers every cycle.

        Never with the switch off and no hold to hand back, so turning the feature off costs no extra calls. A hold on a
        charger the component no longer lists does not count: it has no step to poll for until the charger is back.
        """
        listed = {key for key, _handle in self.charger_control_chargers()}
        if any(key in listed for key in self.charger_control_force_holds):
            return True
        if not self.charger_control_force_hold_wanted():
            return False
        soon = timedelta(minutes=FORCE_HOLD_LEAD_MINUTES + 5)
        for car_n, _key, handle in self.charger_control_assignments():
            if car_n is None or not self.charger_control_can_force_hold(handle):
                continue
            for start, end in self.charger_control_cancelled_windows(car_n, now):
                if start - soon <= now < end:
                    return True
        return False

    def charger_control_set_force_hold_until(self, car_n, end):
        """Tell the planner car car_n is force-held until end.

        Read without a fallback: PredBat.reset() (and MockBase, for a command-line hold) set the dict up, and one
        made here instead would be one the planner never reads, leaving a held car unguarded with no error.
        """
        with FORCE_HOLD_PUBLISH_LOCK:
            hold_until = dict(self.base.car_force_hold_until)
            hold_until[car_n] = self.charger_control_force_hold_published[car_n] = end.astimezone(timezone.utc)
            self.base.car_force_hold_until = hold_until

    def charger_control_clear_force_hold_until(self, car_n):
        """Tell the planner car car_n is no longer force-held - unless another component has published a hold on it since.

        Compared by identity: when two components' chargers exchange cars, their holds often end at the same time.
        """
        with FORCE_HOLD_PUBLISH_LOCK:
            published = self.charger_control_force_hold_published.pop(car_n, None)
            hold_until = dict(self.base.car_force_hold_until)
            if published is None or hold_until.get(car_n) is not published:
                return
            del hold_until[car_n]
            self.base.car_force_hold_until = hold_until

    def charger_control_publish_guest_cars(self, assignments):
        """Tell the planner which cars are on a charger of this component's with guest charging on, whose slots are never cancelled.

        Unlike car_force_hold_until a base without the dict is tolerated, as every charger component publishes this
        each tick, switch on or off, so it runs against every component test's own base - most never plan for cars.
        Copy-on-write, so the planner can read the dict without the lock.
        """
        with FORCE_HOLD_PUBLISH_LOCK:
            current = getattr(self.base, "car_charging_guest", None) or {}
            guest = dict(current)
            name = self.charger_control_log_name
            served = set()
            for car_n, _key, _handle in assignments:
                if car_n is None:
                    continue
                served.add(car_n)
                if self.charger_control_guest:
                    guest[car_n] = name
                elif guest.get(car_n) == name:
                    del guest[car_n]
            # A car beyond the chargers or num_cars is no longer a guest's on our charger
            for car_n in [car_n for car_n, owner in guest.items() if owner == name and car_n not in served]:
                del guest[car_n]
            if guest != current or not hasattr(self.base, "car_charging_guest"):
                self.base.car_charging_guest = guest

    def charger_control_stopped(self):
        """The component is stopping: tell the planner none of its cars is a guest's any more, as only its tick would otherwise."""
        self.charger_control_publish_guest_cars([])

    async def charger_control_force_hold_tick(self, now):
        """Start, keep and hand back the force holds for slots the plan has cancelled for an export.

        A hold starts FORCE_HOLD_LEAD_MINUTES before a cancelled slot, or at once for one already under
        way, and is then committed: it runs to its end even if a later plan stops cancelling the slot, as
        the pause has gone out. It extends into a cancelled slot that starts by the time it ends. At its end,
        or as soon as the switch goes off, Predbat goes read only or guest charging goes on, the charger is handed back, and the
        hand-back is repeated until the charger confirms it. A hold on a charger with no car - num_cars dropped, say - is
        handed back too, and one on a charger no longer listed is handed back if it is listed again. One on a charger
        discovery has not answered for runs on to its end under the car it has.
        """
        wanted = self.charger_control_force_hold_wanted()
        chargers = self.charger_control_chargers()
        assignments = self.charger_control_assignments()
        self.charger_control_publish_guest_cars(assignments)
        if not wanted and not self.charger_control_force_holds:
            return
        # Before the steps, so a listed charger's hold on the same car sets the planner's hold back up this tick
        listed = {key for key, _handle in chargers}
        for key in [key for key in self.charger_control_force_holds if key not in listed]:
            await self.charger_control_force_hold_unlisted(key, listed, now)
        steps = [lambda car_n=car_n, key=key, handle=handle: self.charger_control_force_hold_one(car_n, key, handle, now, wanted) for car_n, key, handle in assignments if car_n is not None]
        others = [lambda key=key, handle=handle: self.charger_control_force_hand_back(key, handle, now) for car_n, key, handle in assignments if car_n is None and key in self.charger_control_force_holds]
        if self.charger_control_discovery:
            answered = {key for _car_n, key, _handle in assignments}
            others += [
                lambda car_n=self.charger_control_force_holds[key]["car"], key=key, handle=handle: self.charger_control_force_hold_one(car_n, key, handle, now, wanted)
                for key, handle in chargers
                if key in self.charger_control_force_holds and key not in answered
            ]
            # First, as these holds may be on a number that is now another charger's, whose own hold must be the last the planner hears
            steps = others + steps
        else:
            steps += others
        await self.charger_control_each(steps)

    async def charger_control_force_hold_unlisted(self, key, listed, now):
        """A force-held charger the component no longer lists - taken off the account, say - which nothing can be sent to.

        The hold is kept, so the charger is handed back if it is listed again. Once FORCE_HOLD_SAFETY_MINUTES past the
        hold's end the user is warned, once, and the planner stops hearing the car is held - unless a listed charger
        is holding the same car.
        """
        hold = self.charger_control_force_holds[key]
        if now < self.charger_control_force_hold_end(hold) + timedelta(minutes=FORCE_HOLD_SAFETY_MINUTES):
            return
        if not any(hold_key in listed and other["car"] == hold["car"] for hold_key, other in self.charger_control_force_holds.items()):
            self.charger_control_clear_force_hold_until(hold["car"])
        if not hold["warned"]:
            hold["warned"] = True
            self.log(
                "Warn: {}: {} {} is no longer listed, so it cannot be handed back after its hold for an export - it will be if it is listed again, check it is charging as it should".format(self.charger_control_log_name, self.charger_control_noun, key)
            )
            await self.charger_control_save()

    async def charger_control_force_hold_one(self, car_n, key, handle, now, wanted):
        """Start, keep or hand back one charger's force hold."""
        hold = self.charger_control_force_holds.get(key)
        if hold is None:
            if not wanted or not self.charger_control_can_force_hold(handle) or self.charger_control_unplugged(handle):
                return
            if not self.charger_control_plan_ready(car_n, key, handle):
                # The cancelled slots are from before the charger had this car, or it has another car now
                return
            ended = self.charger_control_force_hold_ended.get(key)
            if ended is not None:
                if now < ended:
                    return
                del self.charger_control_force_hold_ended[key]
            lead = timedelta(minutes=FORCE_HOLD_LEAD_MINUTES)
            window = next(((start, end) for start, end in self.charger_control_cancelled_windows(car_n, now) if start - lead <= now < end), None)
            if window is None:
                return
            end = window[1].astimezone(timezone.utc)
            hold = {"car": car_n, "end": end.isoformat(), "saved": None, "stopped": False, "warned": False}
            self.charger_control_force_holds[key] = hold
            self.log("Info: {}: holding car {}'s {} {} off until {} for a slot cancelled for an export".format(self.charger_control_log_name, car_n, self.charger_control_noun, key, window[1].strftime("%H:%M")))
            self.charger_control_set_force_hold_until(car_n, end)
            # Saved before the first pause is sent: one whose reply is lost may still have been applied,
            # and must then be handed back like any other
            await self.charger_control_save()
        end = self.charger_control_force_hold_end(hold)
        # A charger that can no longer be held - a hold restored after the component's car mapping changed - is handed back
        if wanted and now < end and self.charger_control_can_force_hold(handle):
            await self.charger_control_force_hold_keep(car_n, key, handle, hold, end, now)
        else:
            await self.charger_control_force_hand_back(key, handle, now)

    async def charger_control_force_hold_keep(self, car_n, key, handle, hold, end, now):
        """Keep a force hold: extend it into a cancelled slot that starts by its end, and pause whenever it is not stopped.

        Like starting one, extending it waits for a plan newer than the charger's car number; keeping it to its present end does not.
        """
        extended = end
        cancelled = self.charger_control_cancelled_windows(car_n, now) if self.charger_control_plan_ready(car_n, key, handle) else []
        for start, window_end in cancelled:
            if start <= extended < window_end:
                extended = window_end.astimezone(timezone.utc)
        if extended != end:
            hold["end"] = extended.isoformat()
            self.log("Info: {}: extending the hold on car {}'s {} {} to {}, into the next slot cancelled for an export".format(self.charger_control_log_name, car_n, self.charger_control_noun, key, extended.astimezone(self.local_tz).strftime("%H:%M")))
            await self.charger_control_save()
        self.charger_control_set_force_hold_until(hold["car"], extended)
        # Checked every cycle, not only until the first stop: a charger confirmed stopped can start a charge
        # again mid-hold - the car asking for one, a re-plug, the charger's own schedule
        if hold["stopped"] and self.charger_control_force_stopped(handle, hold["saved"]):
            return
        # Repeated each cycle until the charger reads back as stopped - a pause can be accepted and not land
        saved = await self.charger_control_force_pause(handle, hold["saved"])
        stopped = bool(self.charger_control_force_stopped(handle, saved))
        if saved != hold["saved"] or stopped != hold["stopped"]:
            hold["saved"] = saved
            hold["stopped"] = stopped
            await self.charger_control_save()

    async def charger_control_force_hand_back(self, key, handle, now):
        """Hand back one force-held charger, dropping the hold once the charger confirms it.

        Repeated each cycle until it confirms. One still owed FORCE_HOLD_SAFETY_MINUTES after the hold's end
        is warned about once, and goes on being retried.

        Until it confirms, the planner goes on hearing the car is held, a few minutes ahead at a time: a hand-back
        can take minutes to land (live, a Wallbox's OCPP-on write was answered 502 once, the retry went through, and
        the reconnect to Octopus then took about 2.5 minutes - about 7 from the first attempt), and meanwhile the car
        sits idle inside a live dispatch, which the "in a dispatch but not charging" check would take as the
        dispatch failing and cancel its slots - and their cheap rate.
        """
        hold = self.charger_control_force_holds[key]
        handed_back = False
        if hold["stopped"]:
            # No longer confirmed stopped once a resume may have gone out, applied or not, so if the hold is
            # wanted again before the hand-back confirms - the switch back on, read only over - it pauses afresh
            hold["stopped"] = False
            await self.charger_control_save()
        try:
            await self.charger_control_force_resume(handle, hold["saved"] or {})
            handed_back = await self.charger_control_force_handed_back(handle, hold["saved"] or {})
        finally:
            if not handed_back:
                self.charger_control_set_force_hold_until(hold["car"], now + timedelta(minutes=FORCE_HOLD_LEAD_MINUTES))
                end = self.charger_control_force_hold_end(hold)
                if not hold["warned"] and now >= end + timedelta(minutes=FORCE_HOLD_SAFETY_MINUTES):
                    hold["warned"] = True
                    self.log(
                        "Warn: {}: {} {} has still not confirmed it was handed back {} minutes after its hold for an export ended - still retrying, check it is charging as it should".format(
                            self.charger_control_log_name, self.charger_control_noun, key, FORCE_HOLD_SAFETY_MINUTES
                        )
                    )
                    await self.charger_control_save()
        if handed_back:
            self.log("Info: {}: {} {} handed back after its hold for an export".format(self.charger_control_log_name, self.charger_control_noun, key))
            await self.charger_control_drop_force_hold(key)

    async def charger_control_drop_force_hold(self, key):
        """Forget a force hold, tell the planner, and save that. Nothing to do for a hold already gone."""
        # A user ending a hold from a control event can meet a hand-back that has just confirmed it
        hold = self.charger_control_force_holds.pop(key, None)
        if hold is None:
            return
        self.charger_control_clear_force_hold_until(hold["car"])
        if key in self.charger_control_state:
            # The hold moved the charger behind Predbat-led control's back, so its next cycle sends the plan's
            # command again rather than trusting the state it last set
            self.charger_control_unconfirmed.add(key)
        await self.charger_control_save()

    async def charger_control_end_force_hold(self, key, why):
        """End a force hold without handing the charger back - the user has taken it back themselves.

        The slot may still be cancelled, but the hold is not started again until the next one: the user's
        say goes for the rest of this slot.
        """
        if key not in self.charger_control_force_holds:
            return
        self.log("Info: {}: ending the hold for an export on {} {}: {}".format(self.charger_control_log_name, self.charger_control_noun, key, why))
        self.charger_control_force_hold_ended[key] = self.charger_control_force_hold_end(self.charger_control_force_holds[key])
        await self.charger_control_drop_force_hold(key)
