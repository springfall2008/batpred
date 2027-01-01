"""Tests for the Appliances page's API, run against the real additional load engine."""

import json
from datetime import datetime
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

import pytz
from aiohttp import web
from aiohttp.test_utils import TestClient, TestServer

from tests.test_additional_load_forecast import configure_additional_load_test, set_additional_load_test_clock
from tests.test_infra import run_async
from tests.test_web_theme import MemoryStorage, Request
from web_appliances import DEFAULT_APPLIANCES, MAX_APPLIANCES, WebAppliances, day_slots

THURSDAY = pytz.timezone("Europe/London").localize(datetime(2026, 12, 31))
AFTERNOON, EVENING, OVERNIGHT, TOMORROW_MORNING = "2026-12-31-afternoon", "2026-12-31-evening", "2026-12-31-overnight", "2027-01-01-morning"


def make_api(my_predbat, minutes=14 * 60 + 15):
    """Return the page's API on Thursday 31 December 2026, at 14:15 unless told otherwise, with nothing planned."""
    my_predbat.midnight_utc = THURSDAY
    configure_additional_load_test(my_predbat)
    my_predbat.args["house_load_additional_forecast"] = []
    my_predbat.forecast_minutes = 48 * 60
    set_additional_load_test_clock(my_predbat, minutes)
    return WebAppliances(SimpleNamespace(base=my_predbat, storage=MemoryStorage(), log=my_predbat.log))


def call(handler, data=None, **query):
    """Call a handler and return its JSON answer."""
    request = Request(data)
    request.query = query
    return json.loads(run_async(handler(request)).text)


def refusal(handler, data=None, status=400):
    """Call a handler that must refuse the request with the given status, and return the reason it gives."""
    try:
        call(handler, data)
    except web.HTTPException as error:
        assert error.status == status, (error.status, error.text)
        return error.text
    raise AssertionError("{} should have been refused with {}".format(data, status))


def tick(api, appliance, slot, planned=True):
    """Tick or untick a box and return the answer."""
    return call(api.post_plan, {"appliance": appliance, "slot": slot, "planned": planned})


def planned(answer):
    """Return what is ticked in an answer, as {appliance: {slot: kWh}}."""
    return {appliance["name"]: appliance["planned"] for appliance in answer["appliances"] if appliance["planned"]}


def ends(answer):
    """Return when the ticked loads that don't end with their part of the day do, as {appliance: {slot: time}}."""
    return {appliance["name"]: appliance["ends"] for appliance in answer["appliances"] if appliance["ends"]}


def commands(my_predbat):
    """Return the stored load commands as {name: (start_time, duration, energy)}."""
    return {name: (args["start_time"], args["duration"], args["energy"]) for name, args in my_predbat.additional_load_api_commands()}


def forecast_energy(my_predbat, start, end):
    """Return the kWh the engine adds to the load forecast between two times, in hours from midnight."""
    my_predbat.rebuild_additional_load_forecasts()
    adjust = my_predbat.house_load_additional_forecast_adjust
    return round(sum(adjust.get(minute, 0) for minute in range(int(start * 60), int(end * 60))) / my_predbat.plan_interval_minutes, 2)


def check_day_slots():
    """Check the parts of the day on offer, their names and when the one under way is planned from."""

    def on_offer(minutes, interval=30):
        """Return each part on offer as (label, hours, start_time, duration)."""
        return [(slot["label"], slot["hours"], slot["start_time"], slot["duration"]) for slot in day_slots(THURSDAY, minutes, interval)]

    assert on_offer(14 * 60 + 15) == [
        ("This afternoon", "until 17:00", "Thu 14:30", 2.5),
        ("This evening", "17:00–23:00", "Thu 17:00", 6),
        ("Overnight", "23:00–06:00", "Thu 23:00", 7),
        ("Tomorrow morning", "06:00–12:00", "Fri 06:00", 6),
        ("Tomorrow afternoon", "12:00–17:00", "Fri 12:00", 5),
        ("Tomorrow evening", "17:00–23:00", "Fri 17:00", 6),
    ]
    # After midnight the night under way began yesterday, and "tomorrow" is still the next day
    assert on_offer(2 * 60 + 5)[:2] == [("Rest of the night", "until 06:00", "Thu 02:30", 3.5), ("This morning", "06:00–12:00", "Thu 06:00", 6)]
    assert [slot["id"] for slot in day_slots(THURSDAY, 125, 30)][:2] == ["2026-12-30-overnight", "2026-12-31-morning"]
    # Late in the evening the next plan slot is tomorrow's, and the list reaches the day after
    late = on_offer(23 * 60 + 40)
    assert late[0] == ("Overnight", "until 06:00", "Fri 00:00", 6)
    assert [slot[0] for slot in late[4:]] == ["Tomorrow night", "Saturday morning"]
    # A part starts on time when it starts now, and is gone once it has no whole plan slot left
    assert on_offer(17 * 60)[0] == ("This evening", "17:00–23:00", "Thu 17:00", 6)
    assert on_offer(16 * 60 + 35)[0][0] == "This evening"
    assert on_offer(16 * 60 + 35, interval=5)[0] == ("This afternoon", "until 17:00", "Thu 16:35", 25 / 60)


def check_list(my_predbat):
    """Check the saved list: its defaults, what it accepts, edits made in two places and storage errors."""
    api = make_api(my_predbat)
    storage = api.interface.storage
    answer = call(api.get)
    assert [{key: appliance[key] for key in ("name", "energy", "hours")} for appliance in answer["appliances"]] == DEFAULT_APPLIANCES
    assert answer["revision"] == 0 and not planned(answer) and len(answer["slots"]) == 6 and answer["others"] == []
    assert set(answer["slots"][0]) == {"id", "label", "hours"}

    answer = call(api.post, {"revision": 0, "appliances": [{"name": "  Café machine ", "energy": 2.346, "hours": 1.5}]})
    assert answer["revision"] == 1 and answer["appliances"] == [{"name": "Café machine", "energy": 2.35, "hours": 1.5, "planned": {}, "ends": {}}]
    assert storage.data == {"revision": 1, "appliances": [{"name": "Café machine", "energy": 2.35, "hours": 1.5}]}
    assert call(WebAppliances(api.interface).get)["appliances"] == answer["appliances"], "The list should survive a restart"
    assert "somewhere else" in refusal(api.post, {"revision": 0, "appliances": []}, status=409)

    oven = {"name": "Oven", "energy": 1.5, "hours": 1}
    for name in ("", "   ", "!!", "x" * 31, "Oven, big", "Oven?", "a=b", "a&b", "[Oven]", "Oven (big)", "Oven+", "<b>Oven</b>", "Oven\n2", None):
        assert "name" in refusal(api.post, {"revision": 1, "appliances": [{**oven, "name": name}]}), name
    for energy in (0, -1, 0.001, 51, "1.5", True, None, float("nan"), float("inf"), 10**400):
        assert "kWh" in refusal(api.post, {"revision": 1, "appliances": [{**oven, "energy": energy}]}), energy
    for hours in (0, 49, "2"):
        assert "hours" in refusal(api.post, {"revision": 1, "appliances": [{**oven, "hours": hours}]}), hours
    assert "already an appliance called Oven" in refusal(api.post, {"revision": 1, "appliances": [oven, {**oven, "name": "oven!"}]})
    many = [{**oven, "name": "Oven {}".format(number)} for number in range(MAX_APPLIANCES + 1)]
    assert "room" in refusal(api.post, {"revision": 1, "appliances": many})
    assert len(call(api.post, {"revision": 1, "appliances": many[1:]})["appliances"]) == MAX_APPLIANCES
    for invalid in ({"revision": 2}, {"revision": 2, "appliances": ["Oven"]}, ["Oven"], None):
        assert "Invalid" in refusal(api.post, invalid)
    broken = SimpleNamespace(json=AsyncMock(side_effect=json.JSONDecodeError("bad", "", 0)))
    try:
        run_async(api.post(broken))
        raise AssertionError("A body that is not JSON should be refused")
    except web.HTTPBadRequest:
        pass

    # Nothing that goes wrong with storage may look like a saved change, or like a list that was never saved
    assert call(api.post, {"revision": 2, "appliances": []})["appliances"] == [], "An emptied list should stay empty"
    storage.fail = True
    refusal(api.post, {"revision": 3, "appliances": [oven]}, status=503)
    storage.load = AsyncMock(return_value=None)
    refusal(api.get, status=503)
    api.interface.storage = None
    refusal(api.get, status=503)


def check_ticks(my_predbat):
    """Check that a ticked box puts the appliance's energy into the engine's forecast for that part of the day, and only once."""
    api = make_api(my_predbat)
    my_predbat.update_pending, my_predbat.plan_valid = False, True
    answer = tick(api, "Oven", EVENING)
    assert planned(answer) == {"Oven": {EVENING: 1.5}} and answer["others"] == []
    assert commands(my_predbat) == {"Oven": ("Thu 17:00", "6.0", "1.5")}
    assert my_predbat.update_pending and not my_predbat.plan_valid, "A tick should ask for a new plan"
    assert forecast_energy(my_predbat, 17, 23) == 1.5 and forecast_energy(my_predbat, 0, 72) == 1.5
    assert planned(call(api.get)) == {"Oven": {EVENING: 1.5}} and call(api.get)["others"] == [], "A ticked load is not listed twice"

    # Ticking it again, or from a page that has not caught up, changes nothing
    my_predbat.update_pending = False
    assert planned(tick(api, "Oven", EVENING)) == {"Oven": {EVENING: 1.5}}
    assert len(commands(my_predbat)) == 1 and not my_predbat.update_pending

    # The part under way takes the whole energy in the time that is left, and a long run goes on past the end of its part
    tick(api, "Hob", AFTERNOON)
    tick(api, "3D printer", TOMORROW_MORNING)
    assert commands(my_predbat)["Hob"] == ("Thu 14:30", "2.5", "1") and commands(my_predbat)["3D printer"] == ("Fri 06:00", "8", "1")
    assert forecast_energy(my_predbat, 14.5, 17) == 1 and forecast_energy(my_predbat, 30, 38) == 1

    # The same appliance twice is two loads, each with its own box
    answer = tick(api, "Oven", TOMORROW_MORNING)
    assert planned(answer)["Oven"] == {EVENING: 1.5, TOMORROW_MORNING: 1.5} and "Oven 2" in commands(my_predbat)
    assert forecast_energy(my_predbat, 0, 72) == 5

    # A box stays ticked while its part of the day is under way
    set_additional_load_test_clock(my_predbat, 19 * 60 + 5)
    answer = call(api.get)
    assert answer["slots"][0] == {"id": EVENING, "label": "This evening", "hours": "until 23:00"} and planned(answer)["Oven"][EVENING] == 1.5

    # Unticking takes out that load alone, and doing it twice is harmless
    my_predbat.update_pending, my_predbat.plan_valid = False, True
    assert planned(tick(api, "Oven", EVENING, planned=False))["Oven"] == {TOMORROW_MORNING: 1.5}
    assert my_predbat.update_pending and not my_predbat.plan_valid
    assert planned(tick(api, "Oven", EVENING, planned=False))["Oven"] == {TOMORROW_MORNING: 1.5}
    # The engine keeps the hours that have gone in today's totals, so only what is still to come goes
    assert forecast_energy(my_predbat, 19, 23) == 0
    assert forecast_energy(my_predbat, 30, 36) == 2.25, "The oven, and 6 of the 3D printer's 8 hours"

    # A page left open can ask for a time that has passed or an appliance that has been deleted
    assert "no longer" in refusal(api.post_plan, {"appliance": "Oven", "slot": AFTERNOON, "planned": True}, status=409)
    assert "no longer" in refusal(api.post_plan, {"appliance": "Kettle", "slot": EVENING, "planned": True}, status=409)
    for invalid in ({"appliance": "Oven", "slot": EVENING}, {"appliance": "Oven", "slot": EVENING, "planned": 1}, []):
        refusal(api.post_plan, invalid)


def check_long_runs(my_predbat):
    """Check that a load that goes on past its part of the day says when it ends, and stays ticked until then so it isn't ticked twice."""
    api = make_api(my_predbat)
    for appliance in ("Hob", "3D printer"):
        answer = tick(api, appliance, AFTERNOON)
    answer = tick(api, "Oven", EVENING)
    assert ends(answer) == {"3D printer": {AFTERNOON: "22:30"}}, "Only the one that goes on past 17:00 needs a time"

    # Before the evening has begun, and while it is under way, the printer that is still running has the evening's box
    for minutes in (16 * 60 + 35, 17 * 60 + 5, 22 * 60 + 25):
        set_additional_load_test_clock(my_predbat, minutes)
        answer = call(api.get)
        assert planned(answer) == {"Oven": {EVENING: 1.5}, "3D printer": {EVENING: 1}} and ends(answer) == {"3D printer": {EVENING: "22:30"}}, minutes
    set_additional_load_test_clock(my_predbat, 16 * 60 + 35)
    my_predbat.rebuild_additional_load_forecasts()
    assert [load["name"] for load in call(api.get)["others"]] == ["Hob"], "The hob is over by 17:00, so it is not one for the evening"

    # Ticking the evening as well, which is how one long print was counted twice, changes nothing
    set_additional_load_test_clock(my_predbat, 19 * 60 + 5)
    energy = forecast_energy(my_predbat, 19, 72)
    before = commands(my_predbat)
    tick(api, "3D printer", EVENING)
    assert commands(my_predbat) == before and forecast_energy(my_predbat, 19, 72) == energy and call(api.get)["others"] == []

    # Editing the appliance must not start the run again, and a second one later in the day has its own box
    appliances = [{key: appliance[key] for key in ("name", "energy", "hours")} for appliance in answer["appliances"]]
    appliances[-1]["hours"] = 30
    answer = call(api.post, {"revision": 0, "appliances": appliances})
    assert commands(my_predbat) == before and ends(answer) == {"3D printer": {EVENING: "22:30"}}
    answer = tick(api, "3D printer", OVERNIGHT)
    assert ends(answer) == {"3D printer": {EVENING: "22:30", OVERNIGHT: "Sat 05:00"}}, "More than a day later needs the day too"

    # Unticking stops it, and one that has run its time clears itself
    assert planned(tick(api, "3D printer", EVENING, planned=False))["3D printer"] == {OVERNIGHT: 1}
    assert forecast_energy(my_predbat, 19, 23) == 1, "The 4 hours that are left of the oven's 6"
    my_predbat.api_select("load_forecast_delta_api", "Oven 5?start_time=18:30&duration=1&energy=0.5")
    assert ends(call(api.get)).get("Oven") is None, "The box ends with the last of its loads"
    tick(api, "Oven", EVENING, planned=False)
    my_predbat.api_select("load_forecast_delta_api", "Oven 5?start_time=19:00&duration=1&energy=0.5")
    assert ends(call(api.get))["Oven"] == {EVENING: "20:00"}
    set_additional_load_test_clock(my_predbat, 20 * 60 + 5)
    my_predbat.rebuild_additional_load_forecasts()
    answer = call(api.get)
    assert "Oven" not in planned(answer) and answer["others"] == []


def check_names(my_predbat):
    """Check a load never takes a name that is in use, as the engine would ignore it or replace the other one."""
    api = make_api(my_predbat)
    my_predbat.args["house_load_additional_forecast"] = [{"name": "oven", "start_time": "18:00", "duration": 1, "energy": 0.5}]
    call(api.post, {"revision": 0, "appliances": [{"name": "Oven", "energy": 1.5, "hours": 1}, {"name": "Oven 2", "energy": 2, "hours": 1}]})
    answer = tick(api, "Oven", EVENING)
    assert list(commands(my_predbat)) == ["Oven 3"] and planned(answer) == {"Oven": {EVENING: 1.5}}
    answer = tick(api, "Oven 2", EVENING)
    assert list(commands(my_predbat)) == ["Oven 3", "Oven 2"] and planned(answer) == {"Oven": {EVENING: 1.5}, "Oven 2": {EVENING: 2}}
    assert forecast_energy(my_predbat, 17, 23) == 4, "Both ovens and the apps.yaml load should be in the forecast"


def check_edits(my_predbat):
    """Check that what is planned follows an appliance that is edited or deleted, and leaves the others alone."""
    api = make_api(my_predbat)
    oven, hob = {"name": "Oven", "energy": 1.5, "hours": 1}, {"name": "Hob", "energy": 1, "hours": 1}
    call(api.post, {"revision": 0, "appliances": [oven, hob]})
    for appliance, slot in (("Oven", EVENING), ("Oven", TOMORROW_MORNING), ("Hob", EVENING)):
        tick(api, appliance, slot)
    hob_command = commands(my_predbat)["Hob"]
    grill = {"name": "Grill", "energy": 2, "hours": 10}
    answer = call(api.post, {"revision": 1, "appliances": [grill, hob]})
    assert planned(answer) == {"Grill": {EVENING: 2, TOMORROW_MORNING: 2}, "Hob": {EVENING: 1}}
    assert commands(my_predbat) == {"Hob": hob_command, "Grill": ("Thu 17:00", "10", "2"), "Grill 2": ("Fri 06:00", "10", "2")}

    # Adding one changes nothing that is planned
    before = commands(my_predbat)
    kettle = {"name": "Kettle", "energy": 0.1, "hours": 0.1}
    assert planned(call(api.post, {"revision": 2, "appliances": [grill, hob, kettle]})) == planned(answer) and commands(my_predbat) == before

    answer = call(api.post, {"revision": 3, "appliances": [hob, kettle]})
    assert planned(answer) == {"Hob": {EVENING: 1}} and answer["others"] == [] and list(commands(my_predbat)) == ["Hob"]


def check_edits_while_running(my_predbat):
    """Check that a use that has already started is not started again by an edit, and goes when its appliance is deleted."""
    # Each has 3 of the print's 8 hours left, from the next plan slot
    for slot, minutes, next_slot in ((EVENING, 22 * 60, 22), (AFTERNOON, 19 * 60 + 5, 19.5)):
        api = make_api(my_predbat)
        oven, printer = {"name": "Oven", "energy": 1.5, "hours": 1}, {"name": "3D printer", "energy": 1, "hours": 8}
        call(api.post, {"revision": 0, "appliances": [oven, printer]})
        tick(api, "3D printer", slot)
        tick(api, "3D printer", TOMORROW_MORNING)
        set_additional_load_test_clock(my_predbat, minutes)
        running = commands(my_predbat)["3D printer"]
        assert forecast_energy(my_predbat, next_slot, 30) == 0.38

        # New details are for the uses still to come
        answer = call(api.post, {"revision": 1, "appliances": [oven, {**printer, "energy": 3}]})
        assert planned(answer) == {"3D printer": {EVENING: 1, TOMORROW_MORNING: 3}} and commands(my_predbat)["3D printer"] == running, slot
        assert forecast_energy(my_predbat, next_slot, 30) == 0.38, slot

        # So is a new name, and the one under way is still on the page
        answer = call(api.post, {"revision": 2, "appliances": [oven, {**printer, "name": "Resin printer"}]})
        assert planned(answer) == {"Resin printer": {TOMORROW_MORNING: 1}} and [load["name"] for load in answer["others"]] == ["3D printer"], slot
        assert commands(my_predbat)["3D printer"] == running and forecast_energy(my_predbat, next_slot, 30) == 0.38, slot

        call(api.post, {"revision": 3, "appliances": [oven, printer]})
        answer = call(api.post, {"revision": 4, "appliances": [oven]})
        assert not planned(answer) and answer["others"] == [] and not commands(my_predbat), "Deleting it takes out the one under way too"
        assert forecast_energy(my_predbat, next_slot, 72) == 0, slot

    # One ticked for the part under way starts at the next plan slot, so until then an edit still changes it
    api = make_api(my_predbat)
    tick(api, "Oven", AFTERNOON)
    set_additional_load_test_clock(my_predbat, 14 * 60 + 25)
    answer = call(api.post, {"revision": 0, "appliances": [{"name": "Oven", "energy": 2, "hours": 1} if appliance["name"] == "Oven" else appliance for appliance in DEFAULT_APPLIANCES]})
    assert planned(answer) == {"Oven": {AFTERNOON: 2}} and forecast_energy(my_predbat, 14.5, 17) == 2


def check_other_loads(my_predbat):
    """Check that loads from apps.yaml and automations are shown, and that only an automation's can be removed."""
    api = make_api(my_predbat)
    my_predbat.args["house_load_additional_forecast"] = [
        {"name": "immersion", "start_time": "04:00", "duration": 1, "energy": 3},
        {"name": "pump", "start_time": "23:00", "end_time": "01:00", "slot_energy": 0.25},
        {"name": "unused", "enabled": False, "start_time": "04:00", "duration": 1, "energy": 3},
    ]
    for command in (
        "Oven?start_time=18:30&duration=1&energy=1.5",
        "oven 7?start_time=20:00&duration=1&energy=0.5",
        "Hob?start_time=18:00&duration=1&energy=1&weighting=1",
        "dehumidifier?start_time=22:00&duration=4&energy=0.6",
        "Dishwasher?mode=flexible&start_time=Fri 01:00&end_time=05:00&duration=2&energy=1.2",
        "broken?start_time=18:00&duration=1&energy=nan",
        "endless?start_time=18:00&duration=1&energy=inf",
    ):
        my_predbat.api_select("load_forecast_delta_api", command)
    my_predbat.rebuild_additional_load_forecasts()
    answer = call(api.get)
    # A plain load from an automation ticks the appliance's box, with the energy of every load in it
    assert planned(answer) == {"Oven": {EVENING: 2}}
    others = {load["name"]: load for load in answer["others"]}
    assert others == {
        "immersion": {"name": "immersion", "when": "Every day, 04:00 to 05:00", "energy": 3, "removable": False},
        "pump": {"name": "pump", "when": "Every day, 23:00 to 01:00", "energy": 1, "removable": False},
        "Hob": {"name": "Hob", "when": "Thu 18:00 to 19:00", "energy": 1, "removable": True},
        "dehumidifier": {"name": "dehumidifier", "when": "Thu 22:00 to Fri 02:00", "energy": 0.6, "removable": True},
        "Dishwasher": {"name": "Dishwasher", "when": "Fri 01:00 to 05:00", "energy": 1.2, "removable": True},
    }

    # A removed load goes from the page at once, before the forecast is rebuilt, and an apps.yaml one stays
    for name in ("dehumidifier", "dehumidifier", "immersion", "never heard of it"):
        my_predbat.update_pending = False
        answer = call(api.delete_plan, name=name)
        assert my_predbat.update_pending == (name == "dehumidifier" and "dehumidifier" in others), name
        others.pop("dehumidifier", None)
        assert {load["name"] for load in answer["others"]} == set(others)
    call(api.delete_plan)
    assert not planned(tick(api, "Oven", EVENING, planned=False)), "Unticking should take out every load in the box"
    assert "Oven" not in commands(my_predbat) and "oven 7" not in commands(my_predbat)


def check_engine_refusals(my_predbat):
    """Check that a change the engine did not make is reported, not shown as done."""
    api = make_api(my_predbat)
    with patch.object(my_predbat, "async_api_select", AsyncMock()):
        assert "could not add Oven" in refusal(api.post_plan, {"appliance": "Oven", "slot": EVENING, "planned": True}, status=503)
    tick(api, "Oven", EVENING)
    with patch.object(my_predbat, "run_in_executor", AsyncMock()):
        assert "could not remove Oven" in refusal(api.post_plan, {"appliance": "Oven", "slot": EVENING, "planned": False}, status=503)
    assert planned(call(api.get)) == {"Oven": {EVENING: 1.5}}


async def check_routes(api):
    """Check the page and its API are served by the web server, with refusals as plain text the page can show."""
    from web import WebInterface

    interface = WebInterface.__new__(WebInterface)
    interface.base = SimpleNamespace(config_root=".")
    interface.initialize(web_port=5052)
    interface.appliances_page = api
    app = web.Application()
    interface._register_modern_ui_routes(app)
    client = TestClient(TestServer(app))
    await client.start_server()
    try:
        assert (await client.get("/ui/appliances")).status == 200
        response = await client.get("/api/appliances")
        assert response.status == 200 and response.headers["Cache-Control"] == "no-store" and len((await response.json())["slots"]) == 6
        response = await client.post("/api/appliances/plan", json={"appliance": "Oven", "slot": EVENING, "planned": True})
        assert response.status == 200 and planned(await response.json()) == {"Oven": {EVENING: 1.5}}
        response = await client.delete("/api/appliances/plan", params={"name": "Oven"})
        assert response.status == 200 and not planned(await response.json())
        response = await client.post("/api/appliances", json={"revision": 5, "appliances": []})
        assert response.status == 409 and (await response.text()).startswith("The appliances have been changed")
    finally:
        await client.close()


def run_web_appliances_tests(my_predbat):
    """Run the Appliances page's API tests in the standard Predbat test suite."""
    check_day_slots()
    check_list(my_predbat)
    check_ticks(my_predbat)
    check_long_runs(my_predbat)
    check_names(my_predbat)
    check_edits(my_predbat)
    check_edits_while_running(my_predbat)
    check_other_loads(my_predbat)
    check_engine_refusals(my_predbat)
    run_async(check_routes(make_api(my_predbat)))
    print("PASS: appliances are planned for a rough part of the day")
    return False
