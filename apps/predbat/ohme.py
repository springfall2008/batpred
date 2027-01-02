# -----------------------------------------------------------------------------
# Predbat Home Battery System
# Copyright Trefor Southwell 2026 - All Rights Reserved
# This application maybe used for personal use only and not for commercial use
# -----------------------------------------------------------------------------
# Ohme API library.
# Credits to: https://github.com/dan-r/ohmepy for the original code.
# -----------------------------------------------------------------------------


"""Ohme EV charger integration.

Provides monitoring and control of Ohme EV chargers including charge
session tracking, mode control (smart/max/paused), and integration with
Octopus Intelligent dispatch for coordinated EV charging.
"""

import asyncio
import json
from enum import Enum
from typing import Any, Optional, Self, Mapping
from dataclasses import dataclass
import datetime
import aiohttp
import time
from typing import Dict, List, Union
from datetime import timedelta, timezone
from const import TIME_FORMAT_HA, DISPATCH_SOURCE_CHARGER_SCHEDULE
from component_base import ComponentBase, new_http_session, writes
from coordinator import car_record, charger_record
from car_charger_control import CarChargerControl, ChargerControlDeferred, parse_control_setting
from predbat_metrics import record_api_call

GOOGLE_API_KEY = "AIzaSyC8ZeZngm33tpOXLpbXeKfwtyZ1WrkbdBY"  # cspell:disable-line
VERSION = "1.5.1"


JsonValueType = Union[Dict[str, "JsonValueType"], List["JsonValueType"], str, int, float, bool, None]

# Ohme attribute table for Home Assistant entities
ohme_attribute_table = {
    "mode": {"friendly_name": "Ohme Charge Mode", "icon": "mdi:ev-station"},
    "status": {"friendly_name": "Ohme Charger Status", "icon": "mdi:ev-station"},
    "power_watts": {"friendly_name": "Ohme Power", "icon": "mdi:lightning-bolt", "unit_of_measurement": "W", "device_class": "power"},
    "power_amps": {"friendly_name": "Ohme Current", "icon": "mdi:current-ac", "unit_of_measurement": "A", "device_class": "current"},
    "power_volts": {"friendly_name": "Ohme Voltage", "icon": "mdi:sine-wave", "unit_of_measurement": "V", "device_class": "voltage"},
    # "ct_amps": {"friendly_name": "Ohme CT Clamp Current", "icon": "mdi:current-ac", "unit_of_measurement": "A", "device_class": "current"},
    "max_charge": {"friendly_name": "Ohme Max Charge Enabled", "icon": "mdi:battery-charging-100"},
    # "available": {"friendly_name": "Ohme Available", "icon": "mdi:connection"},
    "target_soc": {"friendly_name": "Ohme Target SOC", "icon": "mdi:battery-charging", "unit_of_measurement": "%", "device_class": "battery", "min": 0, "max": 100, "step": 1},
    "target_time": {"friendly_name": "Ohme Target Time", "icon": "mdi:clock-outline"},
    "preconditioning": {"friendly_name": "Ohme Preconditioning", "icon": "mdi:air-conditioner", "unit_of_measurement": "mins", "min": 0, "max": 60, "step": 5},
    "slots": {"friendly_name": "Ohme Charge Slots", "icon": "mdi:calendar-clock"},
    "energy": {"friendly_name": "Ohme Session Energy", "icon": "mdi:lightning-bolt", "unit_of_measurement": "Wh", "device_class": "energy"},
    "battery_percent": {"friendly_name": "Ohme Battery Percent", "icon": "mdi:battery", "unit_of_measurement": "%", "device_class": "battery"},
    "current_vehicle": {"friendly_name": "Ohme Current Vehicle", "icon": "mdi:car"},
    "connected": {"friendly_name": "Ohme Car Connected", "icon": "mdi:ev-plug-type2"},
    "plugged": {"friendly_name": "Ohme Car Plugged In", "icon": "mdi:ev-plug-type2"},
    "energy_today": {"friendly_name": "Ohme Charge Energy Today", "icon": "mdi:ev-station", "unit_of_measurement": "kWh", "device_class": "energy", "state_class": "total"},
    "approve_charge": {"friendly_name": "Ohme Approve Charge", "icon": "mdi:check-circle-outline"},
}

# Delivered-energy sensor built by OhmeAPI.update_energy_today() - see that method for why
# Ohme's own energy figure cannot be used for this
ENERGY_TODAY_ENTITY = "sensor.predbat_ohme_energy_today"
POWER_WATTS_ENTITY = "sensor.predbat_ohme_power_watts"
BATTERY_PERCENT_ENTITY = "sensor.predbat_ohme_battery_percent"
# The charge session's slots, published in the shape of Octopus Intelligent dispatches
SLOT_ACTIVE_ENTITY = "binary_sensor.predbat_ohme_slot_active"

# What Predbat's car slot args are wired to the session slots as - see OhmeAPI.update_slot_mode().
# Dispatches bring the Intelligent cheap rate with them, a charger schedule is car load only
SLOT_MODE_INTELLIGENT = "octopus_intelligent"
SLOT_MODE_CHARGER = "charger_schedule"

# How often the Predbat-led control loop re-evaluates the plan. The plan is minute-granular so a
# finer cadence buys nothing, and this matches the gateway EV charger control loop
CONTROL_INTERVAL_SECONDS = 60

# Where the held charger and its saved target are kept across a restart
OHME_STORAGE_MODULE = "ohme"
OHME_CONTROL_STATE = "control_state"

# The charger-facing entities for the discovery catalogue's chargers record - see
# OhmeAPI.build_discovery(). Predbat standard name -> entity descriptor. All of them are published
# unconditionally by publish_data(), and always all reported: the coordinator writes the car settings
# from them, and a charger missing one is not given a car.
CHARGER_DISCOVERY_ENTITY_SPEC = {
    "car_charging_planned": {"entity_id": "binary_sensor.predbat_ohme_connected", "domain": "binary_sensor", "access": "r"},
    "car_charging_plugged": {"entity_id": "binary_sensor.predbat_ohme_plugged", "domain": "binary_sensor", "access": "r"},
    "car_charging_energy": {"entity_id": ENERGY_TODAY_ENTITY, "domain": "sensor", "access": "r"},
    "car_charging_power": {"entity_id": POWER_WATTS_ENTITY, "domain": "sensor", "access": "r"},
}

# The car-facing entities for the discovery catalogue's cars record - see OhmeAPI.build_discovery().
# Predbat standard name -> entity descriptor, filtered down to what Home Assistant has actually seen
# by ComponentBase.discovery_entities(). The last three are exactly the entities
# automatic_config_octopus_intelligent() wires octopus_intelligent_slot/octopus_ready_time/
# octopus_charge_limit to, and are published unconditionally by publish_data() regardless of
# whether Intelligent wiring is actually in use.
CAR_DISCOVERY_ENTITY_SPEC = {
    "car_charging_soc": {"entity_id": BATTERY_PERCENT_ENTITY, "domain": "sensor", "access": "r"},
    "octopus_intelligent_slot": {"entity_id": SLOT_ACTIVE_ENTITY, "domain": "binary_sensor", "access": "r"},
    "octopus_ready_time": {"entity_id": "select.predbat_ohme_target_time", "domain": "select", "access": "rw"},
    "octopus_charge_limit": {"entity_id": "number.predbat_ohme_target_percent", "domain": "number", "access": "rw"},
}


# Longest gap between power readings we will still integrate over. The charge session is polled
# every 120 seconds, so a longer gap means Predbat stalled or was restarted and we have no evidence
# of what the charger did meanwhile - under-counting is safe, inventing energy is not
MAX_ENERGY_GAP_SECONDS = 600

BASE_TIME = datetime.datetime.strptime("00:00", "%H:%M")
OPTIONS_TIME = [((BASE_TIME + timedelta(seconds=minute * 60)).strftime("%H:%M")) for minute in range(0, 24 * 60, 1)]


def time_next_occurs(hour: int, minute: int) -> datetime.datetime:
    """Find when this time next occurs."""
    current = datetime.datetime.now()
    target = current.replace(hour=hour, minute=minute, second=0, microsecond=0)
    if target <= datetime.datetime.now():
        target = target + datetime.timedelta(days=1)

    return target


@dataclass
class ChargeSlot:
    """Dataclass for reporting an individual charge slot."""

    start: datetime.datetime
    end: datetime.datetime
    energy: float

    def __str__(self):
        return f"{self.start.strftime('%H:%M')}-{self.end.strftime('%H:%M')}"

    def to_dict(self) -> dict[str, JsonValueType]:
        """Convert to a JSON-serializable dictionary."""
        return {
            "start": str(self.start.isoformat()),
            "end": str(self.end.isoformat()),
            "energy": float(self.energy),
        }


def slot_list(data: Dict[str, Any]) -> List[ChargeSlot]:
    """Get list of charge slots with energy delta summed for merged slots."""
    session_slots = data.get("allSessionSlots", [])
    if not session_slots:
        return []

    slots: List[ChargeSlot] = []

    for slot in session_slots:
        start_time = datetime.datetime.fromtimestamp(slot["startTimeMs"] / 1000).replace(microsecond=0).astimezone()
        end_time = datetime.datetime.fromtimestamp(slot["endTimeMs"] / 1000).replace(microsecond=0).astimezone()

        hours = (end_time - start_time).total_seconds() / 3600
        energy = round((slot["watts"] * hours) / 1000, 2)

        slots.append(ChargeSlot(start_time, end_time, energy))

    # Merge adjacent slots
    merged_slots: List[ChargeSlot] = []
    for slot in slots:
        if merged_slots and merged_slots[-1].end == slot.start:
            # Merge slot by extending the end time and summing energy
            merged_slots[-1] = ChargeSlot(
                merged_slots[-1].start,
                slot.end,
                merged_slots[-1].energy + slot.energy,
            )
        else:
            merged_slots.append(slot)

    return merged_slots


def vehicle_to_name(vehicle: Dict[str, Any]) -> str:
    """Translate vehicle object to human readable name."""
    if vehicle.get("name") is not None:
        return vehicle["name"]

    model: Dict[str, Any] = vehicle.get("model") or {}
    brand: Dict[str, Any] = model.get("brand") or {}

    brand_name = brand.get("name") or model.get("make") or "Unknown"
    model_name = model.get("modelName") or "Unknown"
    year_from = model.get("availableFromYear")
    year_to = model.get("availableToYear") or ""

    if year_from is None:
        return f"{brand_name} {model_name}"

    return f"{brand_name} {model_name} ({year_from}-{year_to})"


class ChargerStatus(Enum):
    """Charger state enum."""

    UNPLUGGED = "unplugged"
    PENDING_APPROVAL = "pending_approval"
    CHARGING = "charging"
    PLUGGED_IN = "plugged_in"
    PAUSED = "paused"
    FINISHED = "finished"


# Charger states that mean a car is plugged in and still wants charge, used for car_charging_planned.
# FINISHED is excluded deliberately - the car is still plugged in but has nothing left to take
CONNECTED_STATUSES = (ChargerStatus.PENDING_APPROVAL, ChargerStatus.CHARGING, ChargerStatus.PLUGGED_IN, ChargerStatus.PAUSED)


# The statuses in which an Ohme draws nothing, so a force hold needs to send it nothing
OHME_FORCE_STOPPED = (ChargerStatus.PAUSED, ChargerStatus.UNPLUGGED, ChargerStatus.FINISHED)


class ChargerMode(Enum):
    """Charger mode enum."""

    SMART_CHARGE = "smart_charge"
    MAX_CHARGE = "max_charge"
    PAUSED = "paused"


@dataclass
class ChargerPower:
    """Dataclass for reporting power status of charger."""

    watts: float
    amps: float
    volts: int | None
    ct_amps: float


class OhmeAPI(ComponentBase, CarChargerControl):
    """Ohme API component for EV charger integration."""

    def initialize(self, email, password, ohme_automatic=False, ohme_automatic_octopus_intelligent=None, ohme_control=False):
        """Initialise the Ohme API component"""
        self.email = email
        self.password = password
        self.client = OhmeApiClient(email, password, self.log, self.http_session)
        self.queued_events = []
        self.ohme_automatic = ohme_automatic
        # Tri-state: True/False force the Intelligent wiring on or off, None auto-detects it
        self.ohme_automatic_octopus_intelligent = parse_control_setting(ohme_automatic_octopus_intelligent)
        self.ohme_control = parse_control_setting(ohme_control)
        # No control switch: read only mode is what releases an Ohme charger. The storage keeps the held
        # charger and its saved target across a restart, so one an earlier session held is still released
        # once control is off (#5788)
        self.charger_control_setup("Ohme API", "charger", OHME_STORAGE_MODULE, OHME_CONTROL_STATE, "control_enabled", control=self.ohme_control, switch_prefix="ohme", control_setting="ohme_control")
        # Whether the car is on Octopus Intelligent as last decided, None until the first decision
        self.octopus_intelligent = None
        # Octopus Intelligent is driving a live device and wires the car slots to it itself - the car, another
        # charger or this Ohme - so its own dispatches are the plan, see octopus_intelligent_wanted()
        self.octopus_other_device = False
        # That device is this Ohme: Octopus starts and stops this very charger, so Predbat never drives it
        self.octopus_drives_ohme = False
        # How the car slot args are wired to the session slots, None when they are not - see update_slot_mode()
        self.slot_mode = None
        # The mode the args were last wired for. Kept apart from slot_mode so that a wiring change
        # lost to a failed poll is still owed, and made on the next one
        self.slot_mode_applied = None
        # Whether Predbat drives the charger while Octopus drives the car, as last decided - see update_slot_mode()
        self.follows_car = False
        # On Octopus Intelligent, the sensor Octopus's own record of the dispatches is read from, None
        # when there is not one and Ohme's slots are all there is - see octopus_dispatch_sensor()
        self.slot_source = None
        self.slot_source_applied = None
        # Ohme's own schedule is Predbat's car charging plan, as load only - see charger_slots_wanted()
        self.charger_slots = False
        # The reason charger_slots_wanted() last stood down, so it is only logged when it changes
        self.charger_slots_blocked = None
        # Whether automatic_config() has registered the charger as car 0, and has warned that there is no discovery coordinator
        self.automatic_config_done = False
        self.no_coordinator_warned = False
        # The charger's own target percent as it was before Predbat took control, restored on release
        self.control_saved_target = None
        self.control_max_charge_started = False
        self.energy_today = 0.0
        self.energy_today_date = None
        self.energy_last_time = None
        self.energy_last_watts = 0.0
        self.energy_restored = False

    def last_updated_time(self):
        """
        Get the last successful update time from the client
        """
        if self.client:
            return self.client.last_success_timestamp
        return None

    async def run(self, seconds, first):
        """
        Main run loop
        """
        if first:
            self.log("Ohme API: Started")
            # Until the charger is handed over and reported the coordinator has no answer for it, so control leaves it as it
            # is rather than following car 0, which may be another charger's
            self.charger_control_discovery = bool(self.ohme_automatic and self._coordinator() is not None)
        # Every cycle until it succeeds, before anything decides control: a read that failed at start-up
        # must not lose a charger an earlier session held. Here as well as in the shared tick, as Ohme's own
        # stand-down hand-back runs outside it
        if not self.charger_control_loaded:
            await self.charger_control_load_enabled()
        elif self.charger_control_save_pending and not self.charger_control_active:
            # The shared tick retries a failed save, but only runs while control is on - this covers a
            # stand-down hand-back whose save failed
            await self.charger_control_save()

        # Process queued events
        refresh = False
        if self.queued_events:
            while self.queued_events:
                event = self.queued_events.pop(0)
                handler, *args = event
                try:
                    await handler(*args)
                except ApiException as e:
                    self.log("Warn: Ohme API: Event handler error: {}".format(e))
            refresh = True

        if first or refresh or (seconds % (30 * 60)) == 0:
            await self.client.async_update_device_info()
            # Advanced settings are broken in latest API
            # await self.client.async_get_advanced_settings()

        poll = first or refresh or (seconds % 120) == 0

        # Who schedules the charge is decided ahead of the publish, as it sets how the session slots
        # are published. Re-decided on every poll rather than once, so a move on or off an Octopus
        # Intelligent tariff is picked up without a restart - see update_slot_mode()
        if poll and self.client.serial:
            await self.update_slot_mode()

        if poll:
            await self.client.async_get_charge_session()
            await self.publish_data()

        # Unconditional and outside the one-off automatic_config() below, so a transient failure to
        # file the report is retried rather than lost - see
        # ComponentBase.refresh_discovery(). Placed after publish_data() has already run this cycle
        # (the "seconds % 120" block above, guaranteed on the first cycle since that condition is
        # "first or ..."), so the entities this reports against already exist by the time it runs,
        # and ahead of automatic_config(), so the coordinator has the charger when it is opted in.
        self.refresh_discovery()

        # Until it has been done once: the serial may not be known on the first cycle, or the coordinator's pass may fail
        if self.client.serial and self.ohme_automatic and not self.automatic_config_done:
            await self.automatic_config()
        # The slots are car 0's, which is another charger's until discovery has given the Ohme that number
        is_car_0 = self.automatic_config_done or not self.charger_control_discovery
        # After the publish, so the slots already read the new way when the args move. Compared
        # against what was last wired rather than done on the change alone: if the session fetch or
        # the publish above fails, this is skipped, and has to still be owed on the next poll
        if poll and self.client.serial and is_car_0 and (self.slot_mode != self.slot_mode_applied or self.slot_source != self.slot_source_applied):
            await self.apply_slot_mode()
            self.slot_mode_applied = self.slot_mode
            self.slot_source_applied = self.slot_source

        # With ohme_control off - Octopus driving the charger - only a hold for a slot cancelled for an export runs
        if (seconds % CONTROL_INTERVAL_SECONDS) == 0 and (self.charger_control_active or self.charger_control_force_tick_wanted()):
            try:
                if self.charger_control_active:
                    self.charger_control_publish_guest("ohme")
                    await self.charger_control_tick(self.now_utc_exact)
                else:
                    await self.charger_control_force_tick(self.now_utc_exact)
            except ApiException as exc:
                # Ohme can refuse a command for reasons Predbat cannot see - the car unplugged since
                # it was paused, say. Monitoring still worked, so this is a warning rather than a failed
                # cycle, and nothing is recorded as done, so the next cycle tries again - which for a
                # release is what stops a paused car being stranded.
                self.log("Warn: Ohme API: Charge control failed: {}".format(exc))

        self.update_success_timestamp()
        return True

    def enable_control(self, octopus_intelligent):
        """
        Decide whether Predbat-led charge control should run, and say why when it will not.

        Only an explicit ohme_control: true turns it on. Left unset, the Ohme keeps to its own
        schedule and that schedule is Predbat's car plan (see charger_slots_wanted()): the user
        may have set it up deliberately, and max charge would override the target set in the
        Ohme app.
        """
        self.charger_control_active = False
        if not self.ohme_control:
            return
        if not self.ohme_automatic:
            self.log("Warn: Ohme API: ohme_control needs ohme_automatic set to register the car, charge control is disabled")
            return
        if octopus_intelligent:
            self.log("Warn: Ohme API: ohme_control is ignored on Octopus Intelligent - Octopus already schedules the charge")
            return
        self.charger_control_active = True
        self.log("Info: Ohme API: Predbat-led charge control enabled")

    def charger_mode(self):
        """
        The charger's current mode, or None when there is no session to read it from.
        """
        try:
            return self.client.mode
        except (KeyError, TypeError):
            return None

    def charger_target(self):
        """
        The charger's own target percent, or None when there is no rule to read it from.
        """
        try:
            return self.client.target_soc
        except (KeyError, TypeError):
            return None

    def price_poll_seconds(self):
        """Allow for the charge session poll, which runs every other control tick."""
        return 120

    def price_snapshot(self, client):
        """Do not approve pending cars or change the target of an already charging car."""
        if not client.serial or client.status not in (ChargerStatus.PLUGGED_IN, ChargerStatus.PAUSED, ChargerStatus.CHARGING):
            return None
        mode = self.charger_mode()
        if mode is None:
            return None
        active = mode is ChargerMode.MAX_CHARGE
        observed = client.last_success_timestamp.timestamp() if client.last_success_timestamp else 0
        return dict(start=not active, active=active, busy=active or client.status is ChargerStatus.CHARGING or client.power.watts > 0, paused=mode is ChargerMode.PAUSED, target=self.charger_target(), observed=observed)

    @writes
    async def price_start(self, client):
        """Temporarily use the charger Max Charge command."""
        await client.async_max_charge(True)

    @writes
    async def price_restore(self, client, prior):
        """Restore the pre-charge target and any pause after leaving Max Charge."""
        mode = self.charger_mode()
        if mode is None and client.status in CONNECTED_STATUSES:
            # CALCULATING and DELIVERING are not evidence that Max Charge has stopped.
            return False
        if mode is ChargerMode.MAX_CHARGE:
            await client.async_max_charge(False)
            if prior["target"] is not None:
                await client.async_set_target(target_percent=prior["target"])
            if prior["paused"]:
                await client.async_pause_charge()
        return True

    def charger_control_chargers(self):
        """The one Ohme charger on the account, which follows car 0."""
        return [(self.client.serial or "ohme", self.client)]

    def charger_control_device_id(self, key, client):
        """The charger's device_id in the discovery report, None while its serial is not known."""
        return self.discovery_device_id()

    def charger_control_car_plugged(self, client):
        """Is a car plugged in to the Ohme - with no session read yet, as charger_mode(), it reads as plugged in."""
        try:
            return client.status is not ChargerStatus.UNPLUGGED
        except (KeyError, TypeError):
            return True

    def charger_control_car_count(self):
        """With no discovery coordinator the account's one charger follows car 0, whatever num_cars says."""
        return 1

    def charger_control_drifted(self, client, charge):
        """Has the charger moved away from the state we last set, e.g. changed in the Ohme app."""
        mode = self.charger_mode()
        if mode is None:
            # Nothing plugged in to correct
            return False
        if charge:
            return mode is not ChargerMode.MAX_CHARGE
        return mode is not ChargerMode.PAUSED

    def charger_control_extra_state(self):
        """Save the charger's own target and whether Predbat started max charge, which a release needs."""
        return {"saved_target": self.control_saved_target, "max_charge_started": self.control_max_charge_started}

    def charger_control_restore_extra(self, saved):
        """Restore what charger_control_extra_state() saved, keeping anything this session already knows."""
        if self.control_saved_target is None and isinstance(saved.get("saved_target"), (int, float)):
            self.control_saved_target = saved["saved_target"]
        if saved.get("max_charge_started"):
            self.control_max_charge_started = True

    @writes
    async def charger_control_send(self, client, charge, car_n):
        """Max charge inside a planned window, paused outside one."""
        if charge:
            # Snapshot the user's target before max charge overrides it, so release can put it back
            if self.control_saved_target is None:
                self.control_saved_target = self.charger_target()
            self.log("Info: Ohme API: Charge window active, setting max charge")
            await client.async_max_charge(True)
            self.control_max_charge_started = True
        else:
            self.log("Info: Ohme API: Outside the charge plan, pausing the charger")
            await client.async_pause_charge()

    @writes
    async def charger_control_release_one(self, client, charge):
        """Hand the charger back to Ohme's own smart schedule."""
        self.log("Info: Ohme API: Releasing the charger back to Ohme")
        if not charge:
            await client.async_resume_charge()
        await client.async_max_charge(False)
        self.control_max_charge_started = False
        # Max charge overrides the charger's own target percent, so put back what the user had
        # before Predbat took over - otherwise Ohme's smart schedule is left charging to the wrong
        # level once we hand it back
        if self.control_saved_target is not None:
            await client.async_set_target(target_percent=self.control_saved_target)
            self.log("Info: Ohme API: Restored the charger target to {}%".format(self.control_saved_target))
            self.control_saved_target = None

    @writes
    async def charger_control_hand_to_octopus(self, client, charge):
        """Hand the charger to Octopus without starting a charge.

        Max charge is what forces a charge now, so it goes first; resuming a paused charger then
        only returns it to Ohme's smart schedule, which Octopus drives.
        """
        self.log("Info: Ohme API: Octopus Intelligent drives the charger, handing it back")
        # Only undo a max charge Predbat started - one the user set themselves is not ours to cancel
        if charge or self.control_max_charge_started:
            await client.async_max_charge(False)
            self.control_max_charge_started = False
        if self.control_saved_target is not None:
            await client.async_set_target(target_percent=self.control_saved_target)
            self.control_saved_target = None
        if not charge:
            await client.async_resume_charge()

    def force_status(self, client):
        """The charger's status for a force hold, or ChargerControlDeferred when there is no charge session to read it from."""
        try:
            return client.status
        except (KeyError, TypeError):
            raise ChargerControlDeferred()

    def charger_control_can_force_hold(self, client):
        """Can the Ohme be force-held off for a slot cancelled for an export: with ohme_automatic, which registers it as car 0.

        Without it the Ohme may be wired to another car by hand, so a slot cancelled for car 0 could hold off the
        charger another car is on.
        """
        return bool(self.ohme_automatic)

    @writes
    async def charger_control_force_pause(self, client, saved):
        """Take one step towards stopping a force-held Ohme: record whether it was already paused, then pause it.

        The first call only records that, so it is saved before the pause goes out and the hand-back resumes only a
        pause the hold sent - one the user made in the Ohme app stays. Nothing is sent to a charger already paused,
        unplugged or finished. One with no session read is left for the next cycle.
        """
        status = self.force_status(client)
        if not isinstance(saved, dict) or "was_paused" not in saved:
            return {"was_paused": status is ChargerStatus.PAUSED}
        if status not in OHME_FORCE_STOPPED:
            self.log("Info: Ohme API: pausing the charger for a hold for an export")
            await client.async_pause_charge()
        return saved

    def charger_control_force_stopped(self, client, saved):
        """Is a force-held Ohme confirmed stopped: paused, unplugged or finished. Unknown is not stopped."""
        try:
            return client.status in OHME_FORCE_STOPPED
        except (KeyError, TypeError):
            return False

    @writes
    async def charger_control_force_resume(self, client, saved):
        """Take one step towards handing back a force-held Ohme: resume it, only if the hold paused it and it is still paused."""
        if saved.get("was_paused") is not False:
            return
        if self.force_status(client) is ChargerStatus.PAUSED:
            self.log("Info: Ohme API: resuming the charger after its hold for an export")
            await client.async_resume_charge()

    async def charger_control_force_handed_back(self, client, saved):
        """Is the hand-back confirmed: nothing of the hold's to undo, or the charger no longer paused. Unknown is not confirmed."""
        if saved.get("was_paused") is not False:
            return True
        try:
            return client.status is not ChargerStatus.PAUSED
        except (KeyError, TypeError):
            return False

    def octopus_intelligent_wanted(self):
        """
        Decide whether to take the Octopus Intelligent car slots from Ohme.

        The apps.yaml flag is a tri-state. Set explicitly it always wins, so a user who wants the
        slots read straight from Octopus (or who has no Octopus component for us to ask) keeps
        control. Left unset it is auto-detected, but only when ohme_automatic is on - otherwise
        enabling this would start rewiring the config of every existing Ohme user who has asked
        Predbat for nothing.

        Detection needs more than an Intelligent tariff: it is the device Octopus Intelligent drives
        that says whose slots are the dispatches (#5402). Where that is the car itself - a BMW or a
        Volkswagen linked to Octopus directly - Octopus schedules the charge through the car and the
        Ohme is only the socket, so Ohme's session has nothing to do with what Octopus bills as
        off-peak. The slots are then left to the Octopus component, and octopus_other_device is set
        so nothing of Ohme's stands in for them - see charger_slots_wanted() and update_slot_mode().

        The same holds where the device is this Ohme. Octopus's dispatch sensor then carries the car
        slots, ready time and charge limit just the same, and Ohme's session slots are only a relayed
        copy of those dispatches - minutes late, at times stale or missing one, and with no source, so
        a boost started from the Ohme app was priced as an off-peak dispatch. octopus_drives_ohme is set
        as well, so Predbat never drives a charger Octopus is driving.
        """
        if self.ohme_automatic_octopus_intelligent is not None:
            self.octopus_other_device = False
            self.octopus_drives_ohme = False
            return bool(self.ohme_automatic_octopus_intelligent)
        if not self.ohme_automatic:
            self.octopus_other_device = False
            self.octopus_drives_ohme = False
            return False

        # OctopusAPI has already detected this by the time we first run - it sits earlier in
        # COMPONENT_LIST and Components.start() waits for each component's first run in turn
        octopus = self.base.components.get_component("octopus") if self.base.components else None
        tariff_code = (getattr(octopus, "tariffs", {}) or {}).get("import", {}).get("tariffCode") if octopus else None
        if not tariff_code:
            # No tariff to judge by - never an Octopus customer, or the Octopus component is between
            # fetches. This is asked again on every poll, so an answer already given is kept rather
            # than dropping an Intelligent car's cheap rate over a gap in the account data
            return bool(self.octopus_intelligent)
        if not octopus.is_intelligent_go_tariff(tariff_code):
            self.octopus_other_device = False
            self.octopus_drives_ohme = False
            return False

        # The devices Octopus Intelligent is live on. OctopusAPI keeps the last known set through a
        # failed poll, and holds only LIVE devices, so this does not flap with the API. A suspended
        # device is one the customer has turned smart charging off for: Octopus is not scheduling it,
        # which is also why OctopusAPI.automatic_config() leaves it out of its own car slot wiring
        devices = list((octopus.get_intelligent_devices() or {}).values())
        active = [device for device in devices if not device.get("suspended")]
        self.octopus_drives_ohme = any(self.is_ohme_charger(device) for device in active)
        self.octopus_other_device = bool(active)
        if active:
            # Octopus is driving the Ohme or something else, and wires the car slots to its dispatches itself
            return False
        if devices:
            # Every device is suspended, so Octopus is scheduling nothing and there are no dispatches
            # to take from anyone. Whatever charging happens is on the charger's own schedule
            return False
        # An Intelligent tariff with no Intelligent device at all. Octopus has nothing to wire the car
        # slots to, so Ohme's slots are the only record of the charge there is: keep taking them, as
        # was done before the device was looked at
        return True

    @staticmethod
    def is_ohme_charger(device):
        """
        Is this Octopus Intelligent device an Ohme charger, going by what Octopus says it is.
        """
        return bool(device.get("is_charger")) and str(device.get("provider") or "").strip().lower() == "ohme"

    async def update_slot_mode(self):
        """
        Decide who schedules the car, and so how the session slots are published and wired.

        Run on every poll. The answer follows the Octopus tariff, which can change under a running
        Predbat: left as first decided, a car moved onto Intelligent would never earn its cheap rate
        and one moved off it would go on being given one, until the next restart.

        Only decides: run() wires the args to match with apply_slot_mode(), once the slots have
        been published the new way.
        """
        was_other_device = self.octopus_other_device
        was_drives_ohme = self.octopus_drives_ohme
        octopus_intelligent = self.octopus_intelligent_wanted()
        # While Octopus drives the car, Predbat drives the charger only when asked to follow the car's
        # dispatches - or when Intelligent charging is off in Predbat, which then plans the car itself
        follows_car = bool(self.get_arg("octopus_intelligent_charger_follows_car", False)) or not self.get_arg("octopus_intelligent_charging", True)
        octopus_changed = octopus_intelligent != self.octopus_intelligent or self.octopus_other_device != was_other_device or self.octopus_drives_ohme != was_drives_ohme
        # The switch only matters while Octopus drives the car, so a change elsewhere is not a decision to remake
        follows_changed = follows_car != self.follows_car and self.octopus_other_device and not self.octopus_drives_ohme
        self.follows_car = follows_car
        if octopus_changed or follows_changed:
            if not octopus_changed:
                self.log("Info: Ohme API: Octopus Intelligent drives the car, and Predbat {} the charger".format("now drives" if follows_car else "no longer drives"))
            elif octopus_intelligent:
                self.log("Info: Ohme API: Octopus Intelligent is in use, taking the car slots from Ohme")
            elif self.octopus_drives_ohme:
                self.log("Info: Ohme API: Octopus Intelligent drives this Ohme - leaving the car slots, ready time and charge limit to Octopus")
            elif self.octopus_other_device:
                self.log("Info: Ohme API: Octopus Intelligent is driving another device, not this charger - leaving the car slots to Octopus")
            elif self.octopus_intelligent is not None:
                self.log("Info: Ohme API: Octopus Intelligent is no longer in use, the Ohme slots no longer carry the Intelligent rate")
            self.octopus_intelligent = octopus_intelligent
            # Predbat-led control is ruled out wherever Octopus schedules the charge, whichever device
            # it does that through, so it follows the same change - unless Octopus drives the car and
            # the user has asked for the charger to be driven to the car's dispatches. Never while
            # Octopus drives this Ohme itself: the two would fight over the one charger
            self.enable_control(octopus_intelligent or self.octopus_drives_ohme or (self.octopus_other_device and not follows_car))

        # Predbat has stood down but is still holding the charger: hand it back. Checked on every
        # poll rather than only on the change, as charger_control_release() forgets the charger last -
        # a hand-back that failed part way is tried again until the charger really is released
        if not self.charger_control_active and self.charger_control_state:
            try:
                if octopus_intelligent or self.octopus_drives_ohme:
                    # Octopus drives this charger: hand it over without starting a charge outside a dispatch
                    self.log("Info: Ohme API: Octopus Intelligent now schedules the charge, handing the charger to Octopus")
                    await self.charger_control_hand_over_all()
                else:
                    # Octopus drives the car: nobody drives the charger, so a stop is undone
                    self.log("Info: Ohme API: Predbat no longer drives the charger, releasing it")
                    await self.charger_control_release()
            except ApiException as exc:
                # As in run()'s control tick: a refused command must not cost the rest of the poll, and
                # the charger is still held, so the next poll tries again
                self.log("Warn: Ohme API: Handing the charger back failed: {}".format(exc))

        if octopus_intelligent:
            slot_mode = SLOT_MODE_INTELLIGENT
        elif self.charger_slots_wanted(octopus_intelligent):
            slot_mode = SLOT_MODE_CHARGER
        else:
            slot_mode = None
        self.charger_slots = slot_mode == SLOT_MODE_CHARGER
        self.slot_mode = slot_mode
        # Asked on every poll, like the mode: the Octopus component wires its dispatch sensor when it
        # finds a device and clears it when the last one goes, and the Ohme wiring has to follow
        slot_source = self.octopus_dispatch_sensor() if slot_mode == SLOT_MODE_INTELLIGENT else None
        if slot_mode == SLOT_MODE_INTELLIGENT and (slot_source != self.slot_source or self.slot_mode_applied != SLOT_MODE_INTELLIGENT):
            if slot_source:
                self.log("Info: Ohme API: Taking the planned car slots from Ohme and the completed dispatches from {}".format(slot_source))
            else:
                self.log("Info: Ohme API: No Octopus dispatch sensor is set in octopus_intelligent_slot, so the completed car slots come from Ohme too - they are only kept until the car is unplugged")
        self.slot_source = slot_source

    def octopus_dispatch_sensor(self):
        """
        The sensor holding Octopus's own record of the car's dispatches, or None when there is not one.

        Ohme knows the charge that is planned sooner and better than Octopus reports it, but only for
        the session in progress: unplug the car and every slot it charged in is gone, and with them
        the off-peak rate those minutes were billed at (#5413). Octopus keeps its completed dispatches,
        so where octopus_intelligent_slot already points at a sensor of Octopus's - wired by the
        Octopus component, or set in apps.yaml to the Octopus Energy integration's - that sensor is
        left as the record of what has been dispatched and Ohme supplies the plan beside it.

        An Ohme sensor is not such a record, whether ours or the Ohme integration's. Nor is an
        unmatched regex from the apps.yaml default, still its literal "re:" string at this point.
        """
        existing = self.get_arg("octopus_intelligent_slot", default=None, indirect=False)
        if isinstance(existing, list):
            existing = existing[0] if existing else None
        if not existing or not isinstance(existing, str) or existing.startswith("re:"):
            return None
        if existing == SLOT_ACTIVE_ENTITY or existing.split(".")[-1].startswith("ohme_"):
            return None
        return existing

    async def apply_slot_mode(self):
        """
        Wire Predbat's car slot args for the mode update_slot_mode() settled on.
        """
        if self.slot_mode == SLOT_MODE_INTELLIGENT:
            await self.automatic_config_octopus_intelligent()
            return
        # Only the Intelligent wiring holds the ready time and charge limit against the Octopus component
        if self.base.car_slot_owner == "ohme":
            self.base.car_slot_owner = None
        self.clear_planned_slots()
        if self.slot_mode == SLOT_MODE_CHARGER:
            await self.automatic_config_charger_slots()
        else:
            self.clear_car_slots()

    def charger_slots_wanted(self, octopus_intelligent):
        """
        Decide whether Ohme's own schedule should be Predbat's car charging plan.

        Whoever starts and stops the charger owns the plan. With ohme_control that is Predbat, which
        plans the charge itself. On Octopus Intelligent the slots are dispatches and bring the cheap
        rate with them. Otherwise it is Ohme: a plan of Predbat's own would be carried out by nothing,
        while the charger follows a schedule Predbat is not showing (#5399). The session slots are
        used as the plan instead, as car load only - they earn no cheap rate on any other tariff.

        Left alone when the car slots are already wired to something else, whether in apps.yaml or
        by the Octopus component for its own Intelligent devices. Never used while Octopus
        Intelligent drives another device: Octopus schedules that charge, not Ohme.
        """
        if not self.ohme_automatic or octopus_intelligent or self.octopus_other_device or self.charger_control_active:
            self.charger_slots_blocked = None
            return False
        existing = self.get_arg("octopus_intelligent_slot", default=None, indirect=False)
        if isinstance(existing, list) and len(existing) == 1:
            existing = existing[0]
        # An unmatched regex from the apps.yaml default is still its literal "re:" string at this
        # point - that is not a real entity
        if existing and existing != SLOT_ACTIVE_ENTITY and not (isinstance(existing, str) and existing.startswith("re:")) and not self.dispatch_sensor_spent(existing):
            # Asked on every poll, so only said when it changes
            if existing != self.charger_slots_blocked:
                self.log("Info: Ohme API: Leaving octopus_intelligent_slot set to {} rather than taking the car charging plan from Ohme".format(existing))
            self.charger_slots_blocked = existing
            return False
        self.charger_slots_blocked = None
        return True

    def user_car_soc_configured(self):
        """
        Has the user set car 0's car_charging_soc to a sensor of their own, rather than leaving it to Ohme.

        Ohme only ever registers car 0. Its entry does not count when it is unset, or is a template's
        regex that matched nothing (fetch.car_arg_configured), or names an Ohme sensor - Predbat's own,
        set here on a previous run or written into apps.yaml by hand, or one left over from the Home
        Assistant Ohme integration, which this component replaces.
        """
        if not self.car_arg_configured("car_charging_soc", 0):
            return False
        value = self.get_arg("car_charging_soc", default=None, indirect=False)
        entry = value[0] if isinstance(value, list) else value
        return not (isinstance(entry, str) and entry.split(".")[-1].startswith(("predbat_ohme_", "ohme_")))

    async def automatic_config(self):
        """
        Hand the Ohme charger to the discovery coordinator, which writes the car settings and num_cars from every integration's chargers.

        It goes ahead of the other integrations' chargers, so it is always car 0, the car whose slots, ready time and
        charge limit Ohme supplies - that Octopus Intelligent wiring is separate, see automatic_config_octopus_intelligent().
        A car_charging_energy the user set is kept only while the Ohme is the only charger, and a car_charging_now unless
        the PredBat Hub's charger is there too. Only the car's SoC is written here, as the coordinator does not write one.
        run() calls this each cycle, once the report is filed, until automatic_config_done is set.
        """
        if not self.allow_automatic_charger_config(first=True, keep_user_settings=("car_charging_now",), keep_resolved_user_settings=("car_charging_energy",)):
            if not self.no_coordinator_warned:
                self.no_coordinator_warned = True
                self.log("Warn: Ohme API: automatic configuration needs the discovery coordinator, which is not available - no charger is configured")
            return
        told = self.discovery_charger_car(self.discovery_device_id())
        if not told or told[0] != 0:
            # The report was not filed or the coordinator's pass failed, which each say so themselves: car 0 may be another charger's
            return
        self.log("Info: Ohme API: Registered the Ohme charger as a car")
        # Ohme only knows the SoC of a car it has an API link to, and reads 0 otherwise, so a car
        # SoC sensor the user set in apps.yaml for car 0 (from the car's own integration) is kept (#6475).
        # Otherwise Ohme's sensor goes in car 0's place, keeping any entries the user gave other cars
        if self.user_car_soc_configured():
            self.set_arg_auto("car_charging_soc", [BATTERY_PERCENT_ENTITY], overwrite=False)
        else:
            existing = self.get_arg("car_charging_soc", default=None, indirect=False)
            others = existing[1:] if isinstance(existing, list) else []
            self.set_arg("car_charging_soc", [BATTERY_PERCENT_ENTITY] + others)
        self.automatic_config_done = True

    async def automatic_config_octopus_intelligent(self):
        """
        Automatically set the predbat entities to take the Intelligent car slots from Ohme.

        Claims the car slot args so OctopusAPI.automatic_config() stops re-wiring the ready time and
        charge limit to its own entities - it re-runs whenever the tariff or intelligent device set
        moves, which would otherwise silently undo this part way through a run. The claim does not
        cover octopus_intelligent_slot, which the Octopus component goes on wiring to its dispatch
        sensor: where there is one it stays as the record of the completed dispatches, and Ohme
        supplies only the planned ones - see octopus_dispatch_sensor().
        """
        self.log("Info: Ohme API: Setting Predbat to use Ohme")
        self.base.car_slot_owner = "ohme"
        if self.slot_source:
            self.wire_planned_slots()
        else:
            self.wire_car_slots()

    def dispatch_sensor_spent(self, entity_id):
        """
        Is this the Octopus dispatch sensor Ohme's planned slots were last read beside, now with nothing more to give.

        On Octopus Intelligent that sensor is left in octopus_intelligent_slot as the record of the
        completed dispatches. Once Intelligent no longer schedules anything - the tariff has gone, or
        every device is suspended - it is not a plan of anyone's, and left there it would keep the
        car on dispatches that never come. Not so while Octopus drives another device, whose
        dispatches that sensor is about to carry.

        Takes octopus_intelligent_slot as it is set, so a list of several cars as well as one sensor:
        octopus_dispatch_sensor() reads the first of the list, and the rest are Octopus's dispatch
        sensors for the same account, spent along with it.
        """
        entities = entity_id if isinstance(entity_id, list) else [entity_id]
        return bool(self.slot_source_applied) and self.slot_source_applied in entities and not self.octopus_intelligent and not self.octopus_other_device

    async def automatic_config_charger_slots(self):
        """
        Automatically set the predbat entities to take the car charging plan from Ohme's own schedule.

        The same wiring as automatic_config_octopus_intelligent(), so the slots become the car plan
        the way Intelligent dispatches do. What differs is how publish_data() labels them: as a
        charger schedule, which is never priced as a cheap slot.

        The car slots are deliberately not claimed from the Octopus component here. If Octopus
        finds an Intelligent device of its own - ohme_automatic_octopus_intelligent set to false on
        an Intelligent tariff, say - it must be free to wire the slots to its own dispatches, or
        that car would be left on a schedule that never earns its cheap rate.
        """
        self.log("Info: Ohme API: Predbat is not controlling the charger, taking the car charging plan from Ohme's own schedule")
        self.wire_car_slots()

    def clear_car_slots(self):
        """
        Take the car slot args back off the Ohme entities, where they are still on them.

        For when nothing of Ohme's should be the car plan any more - Predbat-led control taking
        over from Intelligent, where Predbat plans the charge itself. Wiring that has since been
        pointed elsewhere, by the Octopus component or the user, is not ours to clear.
        """
        existing = self.get_arg("octopus_intelligent_slot", default=None, indirect=False)
        if isinstance(existing, list) and len(existing) == 1:
            existing = existing[0]
        if existing != SLOT_ACTIVE_ENTITY:
            return
        self.log("Info: Ohme API: The Ohme slots are no longer the car charging plan, clearing the car slot wiring")
        self.set_arg("octopus_intelligent_slot", [])
        self.set_arg("octopus_ready_time", [])
        self.set_arg("octopus_charge_limit", [])

    def clear_planned_slots(self):
        """
        Take the planned slot arg, and the ready time and charge limit wired with it, back off the Ohme entities.

        For leaving the wiring wire_planned_slots() made, where octopus_intelligent_slot was never
        Ohme's and so clear_car_slots() finds nothing to do. Anything since pointed elsewhere is left.
        """
        existing = self.get_arg("octopus_intelligent_planned_slot", default=None, indirect=False)
        if isinstance(existing, list) and len(existing) == 1:
            existing = existing[0]
        if existing != SLOT_ACTIVE_ENTITY:
            return
        self.set_arg("octopus_intelligent_planned_slot", [])
        slot = self.get_arg("octopus_intelligent_slot", default=None, indirect=False)
        if isinstance(slot, list) and len(slot) == 1:
            slot = slot[0]
        if self.dispatch_sensor_spent(slot):
            self.set_arg("octopus_intelligent_slot", [])
        for arg in ("octopus_ready_time", "octopus_charge_limit"):
            current = self.get_arg(arg, default=None, indirect=False)
            if isinstance(current, list) and len(current) == 1:
                current = current[0]
            if current == CAR_DISCOVERY_ENTITY_SPEC[arg]["entity_id"]:
                self.set_arg(arg, [])

    def wire_car_slots(self):
        """
        Point the car slot args at the Ohme entities.
        """
        self.set_arg("octopus_intelligent_slot", SLOT_ACTIVE_ENTITY)
        # The slot sensor now carries the planned slots as well, nothing is read beside it
        self.set_arg("octopus_intelligent_planned_slot", [])
        self.set_arg("octopus_ready_time", CAR_DISCOVERY_ENTITY_SPEC["octopus_ready_time"]["entity_id"])
        self.set_arg("octopus_charge_limit", CAR_DISCOVERY_ENTITY_SPEC["octopus_charge_limit"]["entity_id"])

    def wire_planned_slots(self):
        """
        Point the planned slot arg at the Ohme slots, leaving octopus_intelligent_slot on Octopus's sensor.

        The ready time and charge limit are Ohme's either way: they are set on the charger, which is
        what Octopus is scheduling.
        """
        self.set_arg("octopus_intelligent_planned_slot", [SLOT_ACTIVE_ENTITY])
        self.set_arg("octopus_ready_time", CAR_DISCOVERY_ENTITY_SPEC["octopus_ready_time"]["entity_id"])
        self.set_arg("octopus_charge_limit", CAR_DISCOVERY_ENTITY_SPEC["octopus_charge_limit"]["entity_id"])

    def discovery_device_id(self):
        """The charger's device_id in the discovery report, None while its serial is not known."""
        return "ohme:{}".format(self.client.serial) if self.client.serial else None

    def _discovery_vehicle(self):
        """
        (vehicle_id, make, model) for the Ohme account's current vehicle, or (None, None, None).

        Reads self.client._cars directly - the same list current_vehicle()/vehicles() already
        expose as display strings, but with the id and make/model split back out rather than
        flattened into one name. This is the data automatic_config() never looks at: Predbat
        indexes cars, not chargers, and Ohme is the one charger integration that can describe the
        vehicle behind the connection rather than emit an empty stub (see build_discovery()). The
        selected vehicle is always index 0, matching current_vehicle()'s own convention. A vehicle
        with no "id" is treated as unknown rather than risking a device_id built from something
        else in the payload - build_discovery() falls back to a stub in that case.
        """
        cars = getattr(self.client, "_cars", None) or []
        if not cars:
            return None, None, None
        vehicle = cars[0]
        vehicle_id = vehicle.get("id")
        if not vehicle_id:
            return None, None, None
        model_info = vehicle.get("model") or {}
        brand = model_info.get("brand") or {}
        make = brand.get("name") or model_info.get("make")
        model = model_info.get("modelName")
        return str(vehicle_id), make, model

    def build_discovery(self):
        """
        Describe the discovered charger and its car for the discovery catalogue.

        Two records, deliberately never merged into one: Predbat indexes cars, not chargers (a car
        can arrive with a stub charger, and vice versa - see the design note in
        docs/superpowers/specs/2026-09-10-discovery-catalogue-design.md), so a charger and the
        vehicle behind it are always reported as separate records, cross-linked in both directions
        (serves_cars / charged_by) rather than resolved into one.

        The charger record - device_id "ohme:{serial}" - carries the serial in hardware_ids, the
        vendor and, where the API has reported it, the model name in info. No rated power is
        reported: neither this client nor upstream ohmepy parses a max-current/max-power field
        anywhere in the account or charge-device payloads it reads, and inventing one would be
        exactly the kind of fabricated record the catalogue design forbids - ratings is therefore
        never populated at all rather than populated with a guess.

        The car record is a stub - device_id "ohme:{serial}:car", flags ["stub"] - unless the Ohme
        account reports a current vehicle (self.client._cars, via _discovery_vehicle()), which this
        component discards today. When one is known, the record instead carries a genuine identity:
        device_id "ohme:{vehicle id}" with make/model in info. This is the one place a charger
        integration can do better than the stub every other charger in this catalogue is limited to.

        Entities are split by what they actually describe, not by which record happens to publish
        them: car_charging_planned/energy/power - the charger's own readings - go on the charger;
        car_charging_soc and the three Octopus Intelligent entities Ohme publishes - facts about the
        car and its charge target - go on the car, each checked against the state store by
        discovery_entities(). The charger's are not checked: one missing would leave the charger
        waiting for a car. car_charging_now is deliberately not reported: Ohme publishes no separate
        "drawing power right now" entity, and the coordinator uses the power sensor for it, which
        counts as charging from CAR_CHARGING_NOW_POWER_W.

        Reporting is independent of self.ohme_automatic: it describes what the Ohme account itself
        holds, not whether the charger was handed over to be set up - that distinction is what
        the report's own "automatic" flag is for, not a gate on reporting here. A user running Ohme
        manually (ohme_automatic: false) is exactly the installation a discovery catalogue most wants
        to describe, so this must run either way - see run()'s unconditional call to
        refresh_discovery(), which calls this.

        Returns None until the charger has a serial: every identity in both records is derived from
        it, so there is nothing to describe before it arrives, and refresh_discovery() treats None
        as "nothing to report yet" and simply asks again next cycle.
        """
        serial = self.client.serial
        charger_device_id = self.discovery_device_id()
        if not charger_device_id:
            return None
        vehicle_id, make, model = self._discovery_vehicle()
        car_device_id = "ohme:{}".format(vehicle_id) if vehicle_id else "ohme:{}:car".format(serial)

        charger_info = {"vendor": "Ohme"}
        device_model = (self.client.device_info or {}).get("model")
        if device_model:
            charger_info["model"] = device_model

        charger = charger_record(
            charger_device_id,
            serves_cars=[car_device_id],
            hardware_ids={"serial": serial},
            info=charger_info,
            entities=CHARGER_DISCOVERY_ENTITY_SPEC,
            connection="cloud",
        )

        car_info = {}
        if make:
            car_info["make"] = make
        if model:
            car_info["model"] = model
        car = car_record(
            car_device_id,
            charged_by=charger_device_id,
            flags=None if vehicle_id else ["stub"],
            info=car_info,
            entities=self.discovery_entities(CAR_DISCOVERY_ENTITY_SPEC),
        )

        return {"automatic": self.ohme_automatic, "automatic_chargers": False, "chargers": [charger], "cars": [car]}

    def restore_energy_today(self, now):
        """
        Seed today's charge energy from the sensor published before the last restart.

        Without this a Predbat restart drops the running total back to zero mid-day, and any
        charging already delivered today stops being subtracted from the load history.
        """
        self.energy_today_date = now.date()
        previous_date = self.base.load_previous_value_from_ha(ENERGY_TODAY_ENTITY, attribute="energy_date")
        if previous_date != now.date().isoformat():
            # Nothing published yet, or a total left over from an earlier day
            return
        try:
            self.energy_today = max(0.0, float(self.base.load_previous_value_from_ha(ENERGY_TODAY_ENTITY)))
        except (TypeError, ValueError):
            return
        self.log("Info: Ohme API: Restored {} kWh of charge energy already delivered today".format(self.energy_today))

    def update_energy_today(self, watts, now):
        """
        Integrate the charger's power reading into a daily incrementing energy total (kWh).

        Ohme reports the car's absolute battery content rather than the energy the charger has
        delivered, so its own energy figure cannot drive car_charging_energy - it reads zero for
        cars that do not report SoC, and jumps by the whole battery content for those that do.
        Summing power over time gives a real delivered-energy figure instead, which is what the
        Home Assistant Ohme integration now recommends since its energy sensor was removed.

        A left Riemann sum is used - each interval is charged at the power seen at its start - so
        the ramp missed at the beginning of a charge is traded against the tail counted at the end
        rather than systematically over-counting.
        """
        if not self.energy_restored:
            self.energy_restored = True
            self.restore_energy_today(now)

        last_time = self.energy_last_time
        last_watts = self.energy_last_watts
        self.energy_last_time = now
        self.energy_last_watts = watts if watts and watts > 0 else 0.0

        if last_time is None or now <= last_time:
            return self.energy_today

        gap_seconds = (now - last_time).total_seconds()
        interval_seconds = gap_seconds

        # Roll the day over before any early return below, so a stall spanning midnight cannot
        # leave yesterday's total being published against yesterday's date into the new day
        if self.energy_today_date != now.date():
            # Past midnight - the finished day's total stays in Home Assistant's history, so start
            # again and count only the part of this interval that falls on the new day. The time of
            # day is by definition the time elapsed since local midnight, so take it from the wall
            # clock rather than building a midnight datetime - there is then no timezone offset to
            # attach, and none to get wrong
            self.energy_today = 0.0
            self.energy_today_date = now.date()
            interval_seconds = min(interval_seconds, now.hour * 3600 + now.minute * 60 + now.second)

        # Measured against the original gap, not the part of it that fell after midnight - a stall
        # is no more evidence of what the charger did either side of midnight
        if gap_seconds > MAX_ENERGY_GAP_SECONDS:
            self.log("Warn: Ohme API: {}s since the last power reading, not counting that gap rather than assuming the charger ran throughout".format(int(gap_seconds)))
            return self.energy_today

        self.energy_today += last_watts * interval_seconds / 3600.0 / 1000.0
        return self.energy_today

    async def publish_data(self):
        """
        Publish data to HA using dashboard_item
        """
        mode = self.client.mode
        status = self.client.status
        power = self.client.power
        max_charge = self.client.max_charge
        available = self.client.available
        target_soc = self.client.target_soc
        target_time = self.client.target_time
        preconditioning = self.client.preconditioning
        slots = self.client.slots
        energy = self.client.energy
        battery = self.client.battery
        vehicle = self.client.current_vehicle

        # self.log("Info: Ohme API: Mode: %s, Status: %s, Power: %sW, %sA, %sV, CT: %sA, Max Charge: %s, Available: %s, Target SoC: %s%%, Target Time: %s, Preconditioning: %s mins, Vehicle: %s, Slots: %s" % (
        #         mode, status, power.watts, power.amps, power.volts, power.ct_amps, max_charge, available, target_soc,
        #         target_time, preconditioning, vehicle, slots)
        #        )

        # Create entity name prefix
        entity_name_sensor = "sensor.predbat_ohme"
        entity_name_number = "number.predbat_ohme"
        entity_name_select = "select.predbat_ohme"
        entity_name_switch = "switch.predbat_ohme"
        entity_name_binary_sensor = "binary_sensor.predbat_ohme"

        # Publish mode and status
        if mode is None:
            mode = "disconnected"
        else:
            mode = str(mode.value)
        self.dashboard_item(entity_name_sensor + "_mode", state=mode, attributes=ohme_attribute_table.get("mode", {}), app="ohme")

        if status is None:
            status = "unknown"
        else:
            status = str(status.value)
        self.dashboard_item(entity_name_sensor + "_status", state=status, attributes=ohme_attribute_table.get("status", {}), app="ohme")

        # Publish power data
        if power:
            self.dashboard_item(POWER_WATTS_ENTITY, state=power.watts, attributes=ohme_attribute_table.get("power_watts", {}), app="ohme")
            self.dashboard_item(entity_name_sensor + "_power_amps", state=power.amps, attributes=ohme_attribute_table.get("power_amps", {}), app="ohme")
            self.dashboard_item(entity_name_sensor + "_power_volts", state=power.volts, attributes=ohme_attribute_table.get("power_volts", {}), app="ohme")
            # self.dashboard_item(entity_name_sensor + "_ct_amps", state=power.ct_amps, attributes=ohme_attribute_table.get("ct_amps", {}), app="ohme")

        # A car is plugged in and still wants charge - drives car_charging_planned under ohme_automatic
        self.dashboard_item(entity_name_binary_sensor + "_connected", state="on" if self.client.status in CONNECTED_STATUSES else "off", attributes=ohme_attribute_table.get("connected", {}), app="ohme")
        # A car is plugged in, whether or not it wants charge - drives car_charging_plugged under ohme_automatic
        plugged = "unknown" if status == "unknown" else ("off" if status == ChargerStatus.UNPLUGGED.value else "on")
        self.dashboard_item(entity_name_binary_sensor + "_plugged", state=plugged, attributes=ohme_attribute_table.get("plugged", {}), app="ohme")

        # Delivered-energy total, suitable for car_charging_energy unlike Ohme's own energy figure
        # Predbat's configured timezone, not the host's - the daily reset and the date this total is
        # filed under have to follow the user's local midnight, which a UTC container would not
        energy_today = self.update_energy_today(power.watts if power else 0, self.now_utc_exact)
        energy_today_attributes = ohme_attribute_table.get("energy_today", {}).copy()
        energy_today_attributes["energy_date"] = self.energy_today_date.isoformat() if self.energy_today_date else None
        self.dashboard_item(ENERGY_TODAY_ENTITY, state=round(energy_today, 3), attributes=energy_today_attributes, app="ohme")

        # Publish boolean states
        self.dashboard_item(entity_name_switch + "_max_charge", state=max_charge, attributes=ohme_attribute_table.get("max_charge", {}), app="ohme")
        self.dashboard_item(entity_name_binary_sensor + "_available", state="on" if available else "off", attributes=ohme_attribute_table.get("available", {}), app="ohme")

        # Publish target data
        self.dashboard_item(entity_name_number + "_target_percent", state=target_soc, attributes=ohme_attribute_table.get("target_soc", {}), app="ohme")

        # Target time
        target_time_str = "00:00"
        if target_time and len(target_time) == 2:
            target_time_str = f"{target_time[0]:02d}:{target_time[1]:02d}"
        target_attributes = ohme_attribute_table.get("target_time", {})
        target_attributes["options"] = OPTIONS_TIME
        self.dashboard_item(entity_name_select + "_target_time", state=target_time_str, attributes=target_attributes, app="ohme")

        # Publish preconditioning
        self.dashboard_item(entity_name_number + "_preconditioning", state=preconditioning, attributes=ohme_attribute_table.get("preconditioning", {}), app="ohme")

        # Publish slot information
        slot_attributes = ohme_attribute_table.get("slots", {}).copy()

        planned_dispatches = []
        completed_dispatches = []
        slot_active = False
        for slot in slots:
            start = slot.start
            end = slot.end
            slot_energy = slot.energy  # Renamed to avoid collision with session energy variable
            is_completed = False
            if end < datetime.datetime.now().astimezone():
                is_completed = True
            if start <= datetime.datetime.now().astimezone() <= end:
                slot_active = True
            dispatch = {"start": start.strftime(TIME_FORMAT_HA), "end": end.strftime(TIME_FORMAT_HA), "energy": -slot_energy, "location": "AT_HOME"}
            if self.charger_slots:
                # Ohme's own schedule on a tariff with no dispatch rate: car load, not a cheap slot
                dispatch["source"] = DISPATCH_SOURCE_CHARGER_SCHEDULE
            if is_completed:
                completed_dispatches.append(dispatch)
            else:
                planned_dispatches.append(dispatch)

        if slots:
            slot_attributes["planned_dispatches"] = planned_dispatches
            slot_attributes["completed_dispatches"] = completed_dispatches
        self.dashboard_item(SLOT_ACTIVE_ENTITY, state=slot_active, attributes=slot_attributes, app="ohme")

        # Publish energy and battery data
        self.dashboard_item(entity_name_sensor + "_energy", state=energy, attributes=ohme_attribute_table.get("energy", {}), app="ohme")
        self.dashboard_item(entity_name_sensor + "_battery_percent", state=battery, attributes=ohme_attribute_table.get("battery_percent", {}), app="ohme")
        self.dashboard_item(entity_name_sensor + "_current_vehicle", state=vehicle, attributes=ohme_attribute_table.get("current_vehicle", {}), app="ohme")

        # Approve charge switch
        self.dashboard_item(entity_name_switch + "_approve_charge", state="off", attributes=ohme_attribute_table.get("approve_charge", {}), app="ohme")

    # Event stubs to queue for main thread
    async def select_event(self, entity_id, value):
        self.queued_events.append((self.select_event_handler, entity_id, value))

    async def number_event(self, entity_id, value):
        self.queued_events.append((self.number_event_handler, entity_id, value))

    async def switch_event(self, entity_id, service):
        self.queued_events.append((self.switch_event_handler, entity_id, service))

    # event handlers
    @writes
    async def select_event_handler(self, entity_id, value):
        """
        Select event
        """
        if entity_id.endswith("_target_time"):
            if value in OPTIONS_TIME:
                hour, minute = map(int, value.split(":"))
                await self.client.async_set_target(target_time=(hour, minute))
                self.log(f"Info: Ohme API: Set target time to {hour:02d}:{minute:02d}")
            else:
                self.log(f"Warn: Ohme API: Invalid target time value: {value}")

    @writes
    async def number_event_handler(self, entity_id, value):
        """
        Number event
        """
        # Must match the entity published by publish_data() (number.predbat_ohme_target_percent),
        # which is also what ohme_automatic_octopus_intelligent binds octopus_charge_limit to
        if entity_id.endswith("_target_percent"):
            if (isinstance(value, float) or isinstance(value, int)) and 0 <= value <= 100:
                await self.client.async_set_target(target_percent=int(value))
            else:
                self.log(f"Warn: Ohme API: Invalid target SoC value: {value}")
        elif entity_id.endswith("_preconditioning"):
            try:
                value = int(value)
            except (ValueError, TypeError):
                self.log(f"Warn: Ohme API: Invalid preconditioning value: {value}")
                return
            if value == 0:
                self.log(f"Info: Ohme API: Set preconditioning to off")
                await self.client.async_set_target(pre_condition_length=0)
            else:
                self.log(f"Info: Ohme API: Set preconditioning length to {int(value)} mins")
                await self.client.async_set_target(pre_condition_length=int(value))

    @writes
    async def switch_event_handler(self, entity_id, service):
        """
        Switch event
        """
        if await self.charger_control_guest_event(entity_id, service):
            return
        if entity_id.endswith("_max_charge"):
            if service == "turn_on":
                await self.client.async_max_charge(True)
            elif service == "turn_off":
                await self.client.async_max_charge(False)
        elif entity_id.endswith("_approve_charge"):
            if service == "turn_on":
                if self.client.status != ChargerStatus.PENDING_APPROVAL:
                    self.log("Warn: Ohme API: Charger not pending approval")
                    return
                await self.client.async_approve_charge()
                self.log("Info: Ohme API: Approved charge")


class OhmeApiClient:
    """API client for Ohme EV chargers."""

    def __init__(self, email: str, password: str, log, session_factory=None):
        if email is None or password is None:
            raise AuthException("Credentials not provided")

        # Credentials from configuration
        self.email = email
        self._password = password
        self.log = log
        # Called for every HTTP session; the owning component passes its http_session
        self._session_factory = session_factory or new_http_session

        # Charger and its capabilities
        self.device_info: dict[str, Any] = {}
        self._charge_session: dict[str, Any] = {}
        self._advanced_settings: dict[str, Any] = {}
        self._next_session: dict[str, Any] = {}
        self._cars: list[Any] = []

        self.energy: float = 0.0
        self.battery: int = 0

        self._capabilities: dict[str, bool | str | list[str]] = {}
        self._configuration: dict[str, bool | str] = {}
        self.ct_connected: bool = False
        self.cap_available: bool = True
        self.cap_enabled: bool = False
        self.solar_capable: bool = False

        # Authentication
        self._token_birth: float = 0.0
        self._token: str | None = None
        self._refresh_token: str | None = None

        # User info
        self.serial = ""

        # Sessions
        self._session = None
        self._close_session = False
        self._timeout = 10
        self._last_rule: dict[str, Any] = {}
        self.last_success_timestamp = None

    # Auth methods

    async def async_login(self) -> bool:
        """Refresh the user auth token from the stored credentials."""
        if self._session is None:
            self._session = self._session_factory()
            self._close_session = True

        async with asyncio.timeout(self._timeout):
            async with self._session.post(
                f"https://www.googleapis.com/identitytoolkit/v3/relyingparty/verifyPassword?key={GOOGLE_API_KEY}",
                data={
                    "email": self.email,
                    "password": self._password,
                    "returnSecureToken": True,
                },
            ) as resp:
                if resp.status != 200:
                    raise AuthException("Incorrect credentials")

                resp_json = await resp.json()
                self._token_birth = time.time()
                self._token = resp_json["idToken"]
                self._refresh_token = resp_json["refreshToken"]
                return True
        raise AuthException("Incorrect credentials")

    async def _async_refresh_session(self) -> bool:
        """Refresh auth token if needed."""
        if self._token is None:
            return await self.async_login()

        # Don't refresh token unless its over 45 mins old
        if time.time() - self._token_birth < 2700:
            return True

        if self._session is None:
            self._session = self._session_factory()
            self._close_session = True

        async with asyncio.timeout(self._timeout):
            async with self._session.post(
                f"https://securetoken.googleapis.com/v1/token?key={GOOGLE_API_KEY}",
                data={
                    "grantType": "refresh_token",
                    "refreshToken": self._refresh_token,
                },
            ) as resp:
                if resp.status != 200:
                    text = await resp.text()
                    msg = f"Warn: Ohme auth refresh: {text}"
                    self.log(msg)
                    raise AuthException(msg)

                resp_json = await resp.json()
                self._token_birth = time.time()
                self._token = resp_json["id_token"]
                self._refresh_token = resp_json["refresh_token"]
                return True

    # Internal methods

    async def _handle_api_error(self, url: str, resp: aiohttp.ClientResponse):
        """Raise an exception if API response failed."""
        if resp.status != 200:
            text = await resp.text()
            msg = f"Warn:Ohme API response error: {url}, {resp.status}; {text}"
            self.log(msg)
            if resp.status in (401, 403):
                record_api_call("ohme", False, "auth_error")
            else:
                record_api_call("ohme", False, "server_error")
            raise ApiException(msg)

    async def _make_request(
        self,
        method: str,
        url: str,
        data: Optional[Mapping[str, str | bool]] = None,
        skip_json: bool = False,
    ):
        """Make an HTTP request."""
        await self._async_refresh_session()

        if self._session is None:
            self._session = self._session_factory()
            self._close_session = True

        async with asyncio.timeout(self._timeout):
            try:
                async with self._session.request(
                    method=method,
                    url=f"https://api.ohme.io{url}",
                    data=json.dumps(data) if data and method in {"PUT", "POST", "PATCH"} else data,
                    headers={
                        "Authorization": f"Firebase {self._token}",
                        "Content-Type": "application/json",
                        "User-Agent": f"ohmepy/{VERSION}",
                    },
                ) as resp:
                    # self.log("Info: %s request to %s, status code %s" % (method, url, resp.status))
                    await self._handle_api_error(url, resp)

                    if skip_json and method == "POST":
                        result = await resp.text()
                    else:
                        result = await resp.json() if method != "PUT" else True
                    record_api_call("ohme")
                    return result
            except (aiohttp.ClientError, asyncio.TimeoutError) as e:
                record_api_call("ohme", False, "connection_error")
                raise ApiException(f"Ohme connection error: {e}") from e

    def _charge_in_progress(self) -> bool:
        """Is a charge in progress? Used to determine if schedule or session should be adjusted."""
        return self.status is not ChargerStatus.UNPLUGGED and self.status is not ChargerStatus.PENDING_APPROVAL

    # Simple getters

    def is_capable(self, capability: str) -> bool:
        """Return whether or not this model has a given capability."""
        return bool(self._capabilities[capability])

    def configuration_value(self, value: str) -> bool:
        """Return a boolean configuration value."""
        return bool(self._configuration.get(value))

    @property
    def status(self) -> ChargerStatus:
        """Return status from enum."""
        if self._charge_session["mode"] == "PENDING_APPROVAL":
            return ChargerStatus.PENDING_APPROVAL
        elif self._charge_session["mode"] == "DISCONNECTED":
            return ChargerStatus.UNPLUGGED
        elif self._charge_session["mode"] == "STOPPED":
            return ChargerStatus.PAUSED
        elif self._charge_session["mode"] == "FINISHED_CHARGE":
            return ChargerStatus.FINISHED
        elif self._charge_session.get("power") and self._charge_session["power"].get("watt", 0) > 0:
            return ChargerStatus.CHARGING
        else:
            return ChargerStatus.PLUGGED_IN

    @property
    def mode(self) -> Optional[ChargerMode]:
        """Return status from enum."""
        if self._charge_session["mode"] == "SMART_CHARGE":
            return ChargerMode.SMART_CHARGE
        elif self._charge_session["mode"] == "MAX_CHARGE":
            return ChargerMode.MAX_CHARGE
        elif self._charge_session["mode"] == "STOPPED":
            return ChargerMode.PAUSED

        return None

    @property
    def max_charge(self) -> bool:
        """Get if max charge is enabled."""
        return self._charge_session.get("mode") == "MAX_CHARGE"

    @property
    def available(self) -> bool:
        """CT reading."""
        return self._advanced_settings.get("online", False)

    @property
    def power(self) -> ChargerPower:
        """Return all power readings."""

        charge_power = self._charge_session.get("power") or {}
        return ChargerPower(
            watts=charge_power.get("watt", 0),
            amps=charge_power.get("amp", 0),
            volts=charge_power.get("volt", None),
            ct_amps=self._advanced_settings.get("clampAmps", 0),
        )

    @property
    def target_soc(self) -> int:
        """Target state of charge."""
        if self.status is ChargerStatus.PAUSED and self._charge_session.get("suspendedRule") is not None:
            return self._charge_session.get("suspendedRule", {}).get("targetPercent", 0)
        elif self._charge_in_progress():
            return int(self._charge_session["appliedRule"]["targetPercent"])

        return int(self._next_session.get("targetPercent", 0))

    @property
    def target_time(self) -> tuple[int, int]:
        """Target state of charge."""
        if self._charge_in_progress():
            target = int(self._charge_session["appliedRule"]["targetTime"])
        else:
            target = int(self._next_session.get("targetTime", 0))

        return (target // 3600, (target % 3600) // 60)

    @property
    def preconditioning(self) -> int:
        """Preconditioning time."""
        if self._charge_in_progress():
            if self._last_rule.get("preconditioningEnabled"):
                return int(self._last_rule.get("preconditionLengthMins", 0))
        else:
            if self._next_session.get("preconditioningEnabled"):
                return int(self._next_session.get("preconditionLengthMins", 0))

        return 0

    @property
    def slots(self) -> list[ChargeSlot]:
        """Slot list."""
        return slot_list(self._charge_session)

    @property
    def next_slot_start(self) -> datetime.datetime | None:
        """Next slot start."""
        return min(
            (slot.start for slot in self.slots if slot.start > datetime.datetime.now().astimezone()),
            default=None,
        )

    @property
    def next_slot_end(self) -> datetime.datetime | None:
        """Next slot start."""
        return min(
            (slot.end for slot in self.slots if slot.end > datetime.datetime.now().astimezone()),
            default=None,
        )

    @property
    def vehicles(self) -> list[str]:
        """Return a list of vehicle names."""
        output = []
        for vehicle in self._cars:
            output.append(vehicle_to_name(vehicle))
        return output

    @property
    def current_vehicle(self) -> Optional[str]:
        """Returns the name of the currently selected vehicle."""
        # The selected vehicle is the first one in this list
        if len(self._cars) > 0:
            return vehicle_to_name(self._cars[0])
        return None

    # Push methods

    async def async_pause_charge(self) -> bool:
        """Pause an ongoing charge"""
        result = await self._make_request("POST", f"/v1/chargeSessions/{self.serial}/stop", skip_json=True)
        return bool(result)

    async def async_resume_charge(self) -> bool:
        """Resume a paused charge"""
        result = await self._make_request("POST", f"/v1/chargeSessions/{self.serial}/resume", skip_json=True)
        return bool(result)

    async def async_approve_charge(self) -> bool:
        """Approve a charge"""
        result = await self._make_request("PUT", f"/v1/chargeSessions/{self.serial}/approve?approve=true")
        return bool(result)

    async def async_max_charge(self, state: bool = True) -> bool:
        """Enable max charge"""
        result = await self._make_request(
            "PUT",
            f"/v2/charge-devices/{self.serial}/charge-sessions/active/{self.serial}/max-charge?enabled=" + str(state).lower(),
        )
        return bool(result)

    async def async_set_mode(self, mode: ChargerMode | str) -> None:
        """Set charger mode."""
        if isinstance(mode, str):
            mode = ChargerMode(mode)

        if mode is ChargerMode.MAX_CHARGE:
            await self.async_max_charge(True)
        elif mode is ChargerMode.SMART_CHARGE:
            await self.async_max_charge(False)
        elif mode is ChargerMode.PAUSED:
            await self.async_pause_charge()

    async def async_change_price_cap(self, enabled: Optional[bool] = None, cap: Optional[float] = None) -> bool:
        """Change price cap settings."""
        settings = await self._make_request("GET", "/v1/users/me/settings")
        if enabled is not None:
            settings["chargeSettings"][0]["enabled"] = enabled

        if cap is not None:
            settings["chargeSettings"][0]["value"] = cap

        result = await self._make_request("PUT", "/v1/users/me/settings", data=settings)
        return bool(result)

    async def async_update_schedule(
        self,
        target_percent: Optional[int] = None,
        target_time: Optional[tuple[int, int]] = None,
        pre_condition: Optional[bool] = None,
        pre_condition_length: Optional[int] = None,
    ) -> bool:
        """Update the schedule for the next charge."""
        rule = self._next_session

        # Account for user having no rules
        if not rule:
            return False

        # Update percent and time if provided
        if target_percent is not None:
            rule["targetPercent"] = target_percent
        if target_time is not None:
            rule["targetTime"] = (target_time[0] * 3600) + (target_time[1] * 60)

        # Update pre-conditioning if provided
        if pre_condition is not None:
            rule["preconditioningEnabled"] = pre_condition
        if pre_condition_length:
            rule["preconditionLengthMins"] = pre_condition_length

        await self._make_request("PUT", f"/v1/chargeRules/{rule['id']}", data=rule)
        return True

    async def async_set_target(
        self,
        target_percent: Optional[int] = None,
        target_time: Optional[tuple[int, int]] = None,
        pre_condition_length: Optional[int] = None,
    ) -> bool:
        """Set a target time/percentage/preconditioning on the applicable rule.

        Upstream moved this from a PUT against the now-dead /v1/chargeSessions/{id}/rule (which
        served both an in-progress session and the next scheduled one, chosen by
        _charge_in_progress()) to a single PATCH against /v2/users/me/charge-rules/{id} that works
        for either case - the id itself already resolves to whichever rule is live (issue #4719).
        async_update_schedule (PUT /v1/chargeRules/{id}) is untouched upstream and still used for
        the next-session case elsewhere, so it is kept as-is alongside this.
        """
        data: dict = {}

        if target_percent is not None:
            data["targetPercent"] = target_percent

        if target_time is not None:
            data["targetTime"] = (target_time[0] * 3600) + (target_time[1] * 60)

        if pre_condition_length is not None:
            data["preconditioning"] = {
                "enabled": pre_condition_length > 0,
                "lengthMins": pre_condition_length or 15,
                "temperature": None,
            }

        session_id = self._last_rule.get("id")
        if session_id is None:
            session_id = self._next_session.get("id")

        await self._make_request(
            "PATCH",
            f"/v2/users/me/charge-rules/{session_id}?persist=true&recalculateSession=true",
            data=data,
        )
        return True

    async def async_set_configuration_value(self, values: Mapping[str, bool]) -> bool:
        """Set a configuration value or values."""
        result = await self._make_request("PUT", f"/v1/chargeDevices/{self.serial}/appSettings", data=values)
        await asyncio.sleep(1)  # The API is slow to update after this request

        return bool(result)

    async def async_set_vehicle(self, selected_name: str) -> bool:
        """Set the vehicle to be charged."""
        for vehicle in self._cars:
            if vehicle_to_name(vehicle) == selected_name:
                await self._make_request("PUT", f"/v1/car/{vehicle['id']}/select")

                return True
        return False

    # Pull methods

    async def async_get_charge_session(self) -> None:
        """Fetch charge sessions endpoint."""
        # Retry if state is CALCULATING or DELIVERING
        for attempt in range(3):
            resp = await self._make_request("GET", "/v1/chargeSessions")
            resp = resp[0]

            if resp.get("mode") != "CALCULATING" and resp.get("mode") != "DELIVERING":
                self.last_success_timestamp = datetime.datetime.now(timezone.utc)
                break

            if attempt < 2:  # Only sleep if there are more retries left
                await asyncio.sleep(1)

        self._charge_session = resp

        # Store last rule
        if resp["mode"] == "SMART_CHARGE" and "appliedRule" in resp:
            self._last_rule = resp["appliedRule"]

        # Get energy reading
        if self._charge_in_progress() and resp.get("batterySoc") is not None:
            self.energy = max(0, self.energy, resp["batterySoc"].get("wh") or 0)
        else:
            self.energy = 0

        self.battery = ((resp.get("car") or {}).get("batterySoc") or {}).get("percent") or (resp.get("batterySoc") or {}).get("percent") or 0

        resp = await self._make_request("GET", "/v1/chargeSessions/nextSessionInfo")
        self._next_session = resp.get("rule", {})

    async def async_get_advanced_settings(self) -> None:
        """Get advanced settings (mainly for CT clamp reading)"""
        resp = await self._make_request("GET", f"/v1/chargeDevices/{self.serial}/advancedSettings")

        self._advanced_settings = resp

        # clampConnected is not reliable, so check clampAmps being > 0 as an alternative
        if resp["clampConnected"] or (isinstance(resp.get("clampAmps"), float) and resp.get("clampAmps") > 0):
            self.ct_connected = True

    async def async_update_device_info(self) -> bool:
        """Update _device_info with our charger model."""
        resp = await self._make_request("GET", "/v1/users/me/account")
        self._cars = resp.get("cars") or []

        try:
            self.cap_enabled = resp["userSettings"]["chargeSettings"][0]["enabled"]
        except Exception:
            pass

        device = resp["chargeDevices"][0]

        self._capabilities = device["modelCapabilities"]
        self._configuration = device["optionalSettings"]
        self.serial = device["id"]

        self.device_info = {
            "name": device["modelTypeDisplayName"],
            "model": device["modelTypeDisplayName"].replace("Ohme ", ""),
            "sw_version": device["firmwareVersionLabel"],
        }

        if resp["tariff"] is not None and resp["tariff"]["dsrTariff"]:
            self.cap_available = False

        solar_modes = device["modelCapabilities"]["solarModes"]
        if isinstance(solar_modes, list) and len(solar_modes) == 1:
            self.solar_capable = True

        return True

    async def close(self) -> None:
        """Close open client session."""
        if self._session and self._close_session:
            await self._session.close()

    async def __aenter__(self) -> Self:
        """Async enter."""
        return self

    async def __aexit__(self, *_exc_info: object) -> None:
        """Async exit."""
        await self.close()


# Exceptions
class ApiException(Exception): ...


class AuthException(ApiException): ...
