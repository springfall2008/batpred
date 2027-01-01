"""Appliances the user expects to use, planned as named loads for a rough part of the day."""

import asyncio
import math
import re
from datetime import datetime, timedelta
from itertools import count

from aiohttp import web

from utils import dp2

# A typical use of each, for a list that has not been changed yet
DEFAULT_APPLIANCES = [
    {"name": "Washing machine", "energy": 1, "hours": 2},
    {"name": "Tumble dryer", "energy": 2.5, "hours": 2},
    {"name": "Dishwasher", "energy": 1.2, "hours": 2},
    {"name": "Oven", "energy": 1.5, "hours": 1},
    {"name": "Hob", "energy": 1, "hours": 1},
    {"name": "3D printer", "energy": 1, "hours": 8},
]
# When each part of the day starts and ends, in hours from midnight
DAY_PARTS = (("morning", 6, 12), ("afternoon", 12, 17), ("evening", 17, 23), ("overnight", 23, 30))
SLOTS_SHOWN = 6
MAX_APPLIANCES = 30
MAX_NAME_LENGTH = 30
MAX_ENERGY = 50
MAX_HOURS = 48
# These have a meaning in a load_forecast_delta_api command or in HTML
BAD_NAME_CHARACTERS = re.compile(r"[,?=&()\[\]+<>\x00-\x1f]")


def day_slots(midnight, minutes_now, interval):
    """
    Return the parts of the day to offer, soonest first, with "opens" and "end" in minutes from midnight.

    The part under way is planned from the next plan slot, so none of a load's energy goes to time that has passed.
    """
    next_slot = math.ceil(minutes_now / interval) * interval
    slots = []
    for day in range(-1, 3):
        for part, start_hour, end_hour in DAY_PARTS:
            opens, end = (day * 24 + start_hour) * 60, (day * 24 + end_hour) * 60
            if end <= next_slot:
                continue
            start = max(opens, next_slot)
            opens_time, start_time, end_time = (midnight.replace(tzinfo=None) + timedelta(minutes=minutes) for minutes in (opens, start, end))
            if part == "overnight":
                label = {-1: "Rest of the night", 0: "Overnight"}.get(day, "Tomorrow night")
            else:
                label = "{} {}".format({0: "This", 1: "Tomorrow"}.get(day, opens_time.strftime("%A")), part)
            slots.append(
                {
                    "id": "{:%Y-%m-%d}-{}".format(opens_time, part),
                    "label": label,
                    "hours": "until {:%H:%M}".format(end_time) if opens < next_slot else "{:%H:%M}–{:%H:%M}".format(opens_time, end_time),
                    "opens": opens,
                    "end": end,
                    "start_time": start_time.strftime("%a %H:%M"),
                    "duration": (end - start) / 60,
                }
            )
    return slots[:SLOTS_SHOWN]


def valid_amount(value, limit):
    """Return True for a number above 0, once rounded for saving, and up to the limit."""
    return type(value) in (int, float) and 0 < value <= limit and dp2(value) > 0


class WebAppliances:
    """Keep the list of appliances, and plan the ones that are ticked as named loads (see additional_load.py)."""

    def __init__(self, interface):
        """Keep changes serialised within the web server."""
        self.interface = interface
        self.base = interface.base
        self.lock = asyncio.Lock()

    async def load(self):
        """Return the saved list, or the usual appliances when none has been saved."""
        storage = self.interface.storage
        if not storage:
            raise web.HTTPServiceUnavailable(text="Appliance storage is unavailable")
        saved = await storage.load("web", "appliances")
        if saved is None:
            if await storage.age("web", "appliances") is not None:
                raise web.HTTPServiceUnavailable(text="The saved appliances could not be read")
            return {"revision": 0, "appliances": DEFAULT_APPLIANCES}
        return saved

    def clean(self, appliances):
        """Return a submitted list as it is saved, or refuse one that could not be planned, saying why in words for the user."""
        if not isinstance(appliances, list) or not all(isinstance(appliance, dict) for appliance in appliances):
            raise web.HTTPBadRequest(text="Invalid appliances")
        if len(appliances) > MAX_APPLIANCES:
            raise web.HTTPBadRequest(text=f"There is only room for {MAX_APPLIANCES} appliances.")
        cleaned = {}
        for appliance in appliances:
            name = appliance.get("name")
            name = name.strip() if isinstance(name, str) else ""
            if len(name) > MAX_NAME_LENGTH or not re.search("[a-z0-9]", name.lower()) or BAD_NAME_CHARACTERS.search(name):
                raise web.HTTPBadRequest(text=f"Enter a name of up to {MAX_NAME_LENGTH} characters, using letters and numbers and none of , ? = & ( ) [ ] + < >")
            if not valid_amount(appliance.get("energy"), MAX_ENERGY):
                raise web.HTTPBadRequest(text=f"The energy for {name} must be above 0 and no more than {MAX_ENERGY} kWh.")
            if not valid_amount(appliance.get("hours"), MAX_HOURS):
                raise web.HTTPBadRequest(text=f"The time {name} runs for must be above 0 and no more than {MAX_HOURS} hours.")
            # Loads are told apart by this form of their name, so "Oven" and "oven!" can't both be planned
            safe_name = self.base.additional_load_safe_name(name)
            if safe_name in cleaned:
                raise web.HTTPBadRequest(text=f"There is already an appliance called {cleaned[safe_name]['name']}.")
            cleaned[safe_name] = {"name": name, "energy": dp2(appliance["energy"]), "hours": dp2(appliance["hours"])}
        return list(cleaned.values())

    def slots(self):
        """Return the parts of the day to offer, by the clock the loads are planned with."""
        midnight, minutes_now = self.base.additional_load_time_origin()
        return day_slots(midnight, minutes_now, self.base.plan_interval_minutes)

    def runs(self, appliances):
        """
        Return the loads in the forecast that a ticked box stands for, as (load name, appliance name, slot, kWh, start, end).

        The start and end are in minutes from midnight. A load still running from an earlier part of the day stands in the first box.
        """
        owners = {self.base.additional_load_safe_name(appliance["name"]): appliance["name"] for appliance in appliances}
        slots = self.slots()
        runs = []
        for name, args in self.base.additional_load_api_commands():
            safe_name = self.base.additional_load_safe_name(name)
            owner = owners.get(safe_name) or owners.get(re.sub(r"_\d+$", "", safe_name))
            start = self.base.additional_load_stamp_to_minutes(args.get("_requested_start"))
            # One with other settings, such as a flexible load, is more than a ticked box can show
            simple = {key for key in args if not key.startswith("_")} == {"start_time", "duration", "energy"}
            if not owner or start is None or not simple or not re.fullmatch(r"\d*\.?\d+", str(args["energy"])):
                continue
            end = start + self.base.additional_load_duration_minutes(args["duration"])
            shown_from = max(start, slots[0]["opens"])
            slot = next((slot for slot in slots if slot["opens"] <= shown_from < min(slot["end"], end)), None)
            if slot:
                runs.append((name, owner, slot, float(args["energy"]), start, end))
        return runs

    def others(self, ticked):
        """Return the loads in the forecast that no ticked box stands for, such as one from apps.yaml or an automation."""
        others = []
        for name, forecast in list(self.base.house_load_additional_forecasts.items()):
            daily = forecast["source"] == "yaml"
            energy = forecast["energy"] if forecast["energy"] is not None else forecast["slot_energy"] * forecast["_weight_total"]
            start, end = (forecast["suggested_" + edge] or forecast["requested_" + edge] for edge in ("start", "end"))
            # The forecast is only rebuilt with the next plan, so leave out a load that has just been removed
            if name in ticked or not forecast["enabled"] or not start or not end or not 0 < energy < math.inf or not (daily or self.base.has_additional_load_api_command(name)):
                continue
            start, end = datetime.fromisoformat(start), datetime.fromisoformat(end)
            if daily:
                when = "Every day, {:%H:%M} to {:%H:%M}".format(start, end)
            else:
                when = "{:%a %H:%M} to {}".format(start, end.strftime("%H:%M" if start.date() == end.date() else "%a %H:%M"))
            others.append({"name": name, "when": when, "energy": dp2(energy), "removable": not daily})
        return others

    def answer(self, saved):
        """Answer with everything the page shows, so a change needs no second request."""
        runs = self.runs(saved["appliances"])
        midnight, _ = self.base.additional_load_time_origin()
        appliances = []
        for appliance in saved["appliances"]:
            planned, ends = {}, {}
            # In the order they end, so a box that stands for several gets the time of the last
            for _, owner, slot, energy, _, end in sorted(runs, key=lambda run: run[-1]):
                if owner == appliance["name"]:
                    planned[slot["id"]] = dp2(planned.get(slot["id"], 0) + energy)
                    end_time = midnight.replace(tzinfo=None) + timedelta(minutes=end)
                    # Most are spread over their part of the day and end with it, which needs no saying
                    ends[slot["id"]] = None if end == slot["end"] else end_time.strftime("%H:%M" if end - slot["opens"] < 24 * 60 else "%a %H:%M")
            appliances.append({**appliance, "planned": planned, "ends": {slot_id: end for slot_id, end in ends.items() if end}})
        data = {
            "revision": saved["revision"],
            "appliances": appliances,
            "slots": [{key: slot[key] for key in ("id", "label", "hours")} for slot in self.slots()],
            "others": self.others([name for name, *_ in runs]),
        }
        return web.json_response(data, headers={"Cache-Control": "no-store"})

    def request_plan(self):
        """Ask for a new plan straight away, as a change to the load_forecast_delta_api select does."""
        self.base.update_pending = True
        self.base.plan_valid = False

    async def add(self, appliance, slot, appliances):
        """Plan a use of an appliance, spread over the part of the day or, when that is longer, the hours it runs for."""
        in_use = [other["name"] for other in appliances if other["name"] != appliance["name"]]
        in_use += [name for name, _ in self.base.additional_load_api_commands()]
        in_use += [load.get("name", "") for load in self.base.additional_load_yaml_items(report=False)]
        in_use = {self.base.additional_load_safe_name(name) for name in in_use}
        # A second use planned at once, or one that shares its name with an apps.yaml load, has a number added
        names = (appliance["name"] if number == 1 else "{} {}".format(appliance["name"], number) for number in count(1))
        name = next(name for name in names if self.base.additional_load_safe_name(name) not in in_use)
        command = "{}?start_time={}&duration={}&energy={}".format(name, slot["start_time"], dp2(max(slot["duration"], appliance["hours"])), appliance["energy"])
        self.interface.log("Appliances: adding {} to the load forecast".format(command))
        await self.base.async_api_select("load_forecast_delta_api", command)
        if not self.base.has_additional_load_api_command(name):
            raise web.HTTPServiceUnavailable(text=f"Predbat could not add {name} to the forecast.")
        self.request_plan()

    async def remove(self, name):
        """Take a load out of the forecast, if it is still in it."""
        if not self.base.has_additional_load_api_command(name):
            return
        self.interface.log("Appliances: removing {} from the load forecast".format(name))
        await self.base.run_in_executor(self.base.delete_additional_load_forecast, name)
        if self.base.has_additional_load_api_command(name):
            raise web.HTTPServiceUnavailable(text=f"Predbat could not remove {name} from the forecast.")
        self.request_plan()

    async def update_runs(self, before, after):
        """Plan the ticked uses of an edited appliance again with its new details, and remove those of a deleted one."""
        for name, owner, slot, _, start, _ in self.runs(before):
            index = next(index for index, appliance in enumerate(before) if appliance["name"] == owner)
            # One still running from an earlier part of the day is left alone, as planning it again would start it afresh
            if before[index] in after or start < slot["opens"]:
                continue
            await self.remove(name)
            # The page changes one appliance at a time, so in a list of the same length this is the same one, edited
            if len(after) == len(before):
                await self.add(after[index], slot, after)

    async def read(self, request):
        """Return the JSON object sent with a change."""
        try:
            data = await request.json()
        except (ValueError, TypeError):
            data = None
        if not isinstance(data, dict):
            raise web.HTTPBadRequest(text="Invalid request")
        return data

    async def get(self, request):
        """Return the appliances, what is planned for them and the times on offer."""
        async with self.lock:
            return self.answer(await self.load())

    async def post(self, request):
        """Save the list of appliances, unless it has changed since the page read it."""
        data = await self.read(request)
        async with self.lock:
            saved = await self.load()
            if data.get("revision") != saved["revision"]:
                raise web.HTTPConflict(text="The appliances have been changed somewhere else. Close this and try again.")
            updated = {"revision": saved["revision"] + 1, "appliances": self.clean(data.get("appliances"))}
            if not await self.interface.storage.save("web", "appliances", updated, format="json", expiry=None):
                raise web.HTTPServiceUnavailable(text="Unable to save the appliances")
            await self.update_runs(saved["appliances"], updated["appliances"])
            return self.answer(updated)

    async def post_plan(self, request):
        """Tick or untick an appliance for a part of the day."""
        data = await self.read(request)
        if type(data.get("planned")) is not bool:
            raise web.HTTPBadRequest(text="Invalid request")
        async with self.lock:
            saved = await self.load()
            appliance = next((appliance for appliance in saved["appliances"] if appliance["name"] == data.get("appliance")), None)
            slot = next((slot for slot in self.slots() if slot["id"] == data.get("slot")), None)
            if not appliance or not slot:
                raise web.HTTPConflict(text="That appliance or time is no longer on offer.")
            planned = [name for name, owner, run_slot, *_ in self.runs(saved["appliances"]) if owner == appliance["name"] and run_slot["id"] == slot["id"]]
            if data["planned"] and not planned:
                await self.add(appliance, slot, saved["appliances"])
            elif not data["planned"]:
                for name in planned:
                    await self.remove(name)
            return self.answer(saved)

    async def delete_plan(self, request):
        """Remove a load that no box stands for from the forecast (?name=<load name>)."""
        async with self.lock:
            saved = await self.load()
            await self.remove(request.query.get("name", ""))
            return self.answer(saved)
