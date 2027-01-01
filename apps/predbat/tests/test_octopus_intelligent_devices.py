"""
Tests for OctopusAPI async_get_intelligent_devices, covering the flexPlannedDispatches API key
and the energyAddedKwh delta field used by the new Octopus dispatch API.
"""

import asyncio
import copy
from datetime import datetime, timezone, timedelta
from unittest.mock import AsyncMock, MagicMock, patch

from octopus import OctopusAPI, DATE_TIME_STR_FORMAT, OCTOPUS_CAR_ENTITY_SPEC, CATALOGUE_AMBIGUOUS_CHARGER


def test_octopus_intelligent_devices_wrapper(my_predbat):
    """Wrapper to run the async dispatch-parsing tests plus the synchronous discovery-catalogue tests."""
    failed = asyncio.run(test_octopus_intelligent_devices(my_predbat))
    failed += test_build_discovery_cars_active_only(my_predbat)
    failed += test_build_discovery_meters_intelligent_go_flag(my_predbat)
    failed += test_build_discovery_cars_entity_map_matches_automatic_config(my_predbat)
    failed += test_build_discovery_meters_direction_distinct(my_predbat)
    failed += test_build_discovery_meters_carry_their_own_direction_mpan(my_predbat)
    failed += asyncio.run(test_find_tariffs_records_each_agreements_own_mpan(my_predbat))
    failed += test_build_discovery_cars_entities_only_when_published(my_predbat)
    failed += test_discovery_report_not_advanced_while_car_entities_incomplete(my_predbat)
    failed += test_discovery_report_failure_contained_and_retried(my_predbat)
    failed += test_build_discovery_round_trips_through_coordinator_and_redaction(my_predbat)
    failed += test_build_discovery_car_uuid_device_id_published_readable(my_predbat)
    failed += test_build_discovery_saving_session_programme(my_predbat)
    failed += test_build_discovery_no_saving_programme_until_joined(my_predbat)
    failed += test_build_discovery_free_electricity_programme_once_events_seen(my_predbat)
    failed += test_build_discovery_programmes_round_trip(my_predbat)
    failed += test_discovery_report_retried_via_unconditional_run_call_after_first_cycle_failure(my_predbat)
    failed += test_discovery_report_produced_when_automatic_is_false(my_predbat)
    failed += test_intelligent_dispatch_change_requests_replan(my_predbat)
    failed += test_car_slots_rewired_when_owner_changes(my_predbat)
    failed += test_car_slots_not_taken_without_a_device_to_wire(my_predbat)
    failed += test_catalogue_value_picks_between_conflicting_entries(my_predbat)
    failed += asyncio.run(test_intelligent_devices_ambiguous_catalogue(my_predbat))
    failed += test_ambiguous_charger_plans_at_configured_rate(my_predbat)
    failed += asyncio.run(test_planned_dispatches_follow_device_state(my_predbat))
    failed += asyncio.run(test_devices_list_failure_refreshes_known_devices(my_predbat))
    return failed


async def test_devices_list_failure_refreshes_known_devices(my_predbat):
    """
    A failed devices list must not stop the known devices being refreshed.

    Octopus can fail the devices list on one device's status alone - KT-CT-4360, "Device status could
    not be fetched", seen for a Wallbox charger seconds after the same query had answered. status is
    non-null in the schema, so the error nulls the whole list: {"devices": None}. Returning there kept
    the cache as it was - no fresh dispatches or settings for the poll, even though those queries still
    answered, and the running dispatch was not re-trimmed, so its energy was counted again until the
    list came back.

    - The known devices are refreshed from the cache when the list fails
    - The poll prunes nothing, as a failed list says nothing about which devices are still there
    - With the dispatch query failing too, the last plan is kept, ended dropped and running re-trimmed
    - With nothing cached a failed list is still a failed poll (None)
    - A device answered without a status does not crash the poll
    - An empty list is a failed list, and a cached vehicle is refreshed under its cache key
    - The devices list does not ask for the deprecated provider field
    """
    print("**** Running Octopus devices list failure tests ****")
    failed = 0
    ref_now = datetime(2026, 10, 25, 13, 12, 0, tzinfo=timezone.utc)

    class FixedTimeOctopusAPI(OctopusAPI):
        """OctopusAPI subclass that pins now_utc_exact to the test reference time."""

        @property
        def now_utc_exact(self):
            """Return the fixed test reference time."""
            return ref_now

    def make_api():
        """Create a fresh OctopusAPI instance on an Intelligent tariff with the log captured."""
        api = FixedTimeOctopusAPI(my_predbat, key="test-key", account_id="test-account", automatic=False)
        api.get_intelligent_completed_dispatches = MagicMock(return_value=[])
        api.get_state_wrapper = MagicMock(return_value=[])
        api.fetch_previous_dispatch = AsyncMock()
        api.log = MagicMock()
        api.tariffs = {"import": {"tariffCode": "E-1R-IOG-SMB-VAR-24-10-29-L", "deviceID": "meter-1"}}
        return api

    def slot_at(start_offset, end_offset, kwh):
        """A planned dispatch start_offset to end_offset minutes from ref_now."""
        return {
            "start": (ref_now + timedelta(minutes=start_offset)).strftime(DATE_TIME_STR_FORMAT),
            "end": (ref_now + timedelta(minutes=end_offset)).strftime(DATE_TIME_STR_FORMAT),
            "charge_in_kwh": kwh,
            "source": "SMART",
            "location": None,
        }

    def cached_charger(device_id, planned, **extra):
        """A charger as a previous successful poll left it in the cache."""
        device = {
            "deviceType": "ELECTRIC_VEHICLES",
            "status": "LIVE",
            "provider": "Wallbox",
            "model": "Pulsar Max",
            "is_charger": True,
            "charge_point_power_in_kw": 7.4,
            "vehicle_battery_size_in_kwh": None,
            "device_id": device_id,
            "suspended": False,
            "current_state": "SMART_CONTROL_IN_PROGRESS",
            "planned_dispatches": planned,
            "completed_dispatches": [],
        }
        device.update(extra)
        return device

    def warned(api, text):
        """Did the API log a warning containing text."""
        return any(str(call.args[0]).startswith("Warn:") and text in str(call.args[0]) for call in api.log.call_args_list if call.args)

    # Octopus's answer when one device's status could not be fetched (KT-CT-4360), as the GraphQL layer
    # hands it back with ignore_errors: the data, with the errors dropped
    list_failed = {"devices": None}
    settings_ok = {"devices": [{"id": "charger-1", "status": {"isSuspended": False}, "chargingPreferences": {}}]}
    fresh_slot = slot_at(600, 930, -38.698)

    def make_query(dispatches, settings=settings_ok, devices=list_failed):
        """A mock async_graphql_query answering each query from the given data, recording the contexts asked."""
        asked = []

        async def query(query, context, ignore_errors=False, returns_data=True):
            asked.append(context)
            if "get-intelligent-devices" in context:
                return devices
            if "get-intelligent-dispatches" in context:
                return dispatches
            if "get-intelligent-settings" in context:
                return settings
            return None

        return query, asked

    # ------------------------------------------------------------------
    # The known charger is refreshed from Octopus although the list failed
    # ------------------------------------------------------------------
    print("\n*** The known devices are refreshed when the devices list fails ***")
    api = make_api()
    api.intelligent_devices = {"charger-1": cached_charger("charger-1", [slot_at(60, 90, 3.7)])}
    dispatches = {
        "devices": [{"id": "charger-1", "status": {"currentState": "SMART_CONTROL_IN_PROGRESS"}}],
        "flexPlannedDispatches": [{"start": fresh_slot["start"], "end": fresh_slot["end"], "type": "SMART", "energyAddedKwh": "-38.698"}],
        "completedDispatches": [],
    }
    query, asked = make_query(dispatches)
    api.async_graphql_query = AsyncMock(side_effect=query)
    result = await api.async_get_intelligent_devices("test-account", "meter-1")
    device = (result or {}).get("charger-1", {})
    if "get-intelligent-dispatches" not in asked:
        print(f"ERROR: Expected the known charger's dispatches fetched when the devices list fails, asked {asked}")
        failed += 1
    elif device.get("planned_dispatches") != [fresh_slot]:
        print(f"ERROR: Expected the fresh planned dispatches {[fresh_slot]}, got {device.get('planned_dispatches')}")
        failed += 1
    elif (device.get("is_charger"), device.get("provider"), device.get("model"), device.get("status"), device.get("deviceType")) != (True, "Wallbox", "Pulsar Max", "LIVE", "ELECTRIC_VEHICLES"):
        print(f"ERROR: Expected the charger's identity carried over from the cache, got {device}")
        failed += 1
    elif not warned(api, "known device"):
        print(f"ERROR: Expected a warning that the devices list failed, logged {api.log.call_args_list}")
        failed += 1
    else:
        print("PASS: A failed devices list still refreshes the known charger's dispatches")

    # ------------------------------------------------------------------
    # The poll prunes nothing: a known device the poll could not refresh stays cached
    # ------------------------------------------------------------------
    print("\n*** A failed devices list prunes nothing ***")
    api = make_api()
    # charger-2 has never had its settings read, so a failed settings query skips it this poll
    api.intelligent_devices = {"charger-1": cached_charger("charger-1", []), "charger-2": {"device_id": "charger-2", "deviceType": "ELECTRIC_VEHICLES", "status": "LIVE", "is_charger": True, "planned_dispatches": [], "completed_dispatches": []}}

    async def query_settings_by_device(query, context, ignore_errors=False, returns_data=True):
        if "get-intelligent-devices" in context:
            return list_failed
        if "get-intelligent-dispatches" in context:
            return {"flexPlannedDispatches": [], "completedDispatches": []}
        if "get-intelligent-settings" in context:
            return settings_ok if "charger-1" in query else None
        return None

    api.async_graphql_query = AsyncMock(side_effect=query_settings_by_device)
    await api.async_update_intelligent_devices("test-account")
    if sorted(api.intelligent_devices) != ["charger-1", "charger-2"]:
        print(f"ERROR: Expected both known devices kept after a failed devices list, got {sorted(api.intelligent_devices)}")
        failed += 1
    else:
        print("PASS: A failed devices list leaves every known device cached")

    # Once the list answers again it is the record, and a device missing from it is pruned
    api.async_graphql_query = AsyncMock(
        side_effect=make_query(
            {"flexPlannedDispatches": [], "completedDispatches": []},
            devices={"devices": [{"id": "charger-1", "deviceType": "ELECTRIC_VEHICLES", "status": {"current": "LIVE"}, "__typename": "SmartFlexChargePoint", "make": "Wallbox", "model": "Pulsar Max"}]},
        )[0]
    )
    await api.async_update_intelligent_devices("test-account")
    if sorted(api.intelligent_devices) != ["charger-1"]:
        print(f"ERROR: Expected a device missing from a successful list pruned, got {sorted(api.intelligent_devices)}")
        failed += 1
    else:
        print("PASS: The next successful list prunes as before")

    # ------------------------------------------------------------------
    # The dispatch query failing too keeps the last plan, re-trimmed
    # ------------------------------------------------------------------
    print("\n*** A failed devices list and dispatch query keep the last plan, re-trimmed ***")
    api = make_api()
    # The previous poll, 2 minutes ago, left the running slot with 20 minutes and 2.0 kWh to go
    cached_planned = [slot_at(-60, -30, 3.5), slot_at(-2, 18, 2.0), slot_at(120, 180, 7.0)]
    api.intelligent_devices = {"charger-1": cached_charger("charger-1", cached_planned)}
    query, asked = make_query(None)
    api.async_graphql_query = AsyncMock(side_effect=query)
    result = await api.async_get_intelligent_devices("test-account", "meter-1")
    planned = (result or {}).get("charger-1", {}).get("planned_dispatches")
    if planned != [slot_at(0, 18, 1.8), slot_at(120, 180, 7.0)]:
        print(f"ERROR: Expected the ended slot dropped and the running one re-trimmed, got {planned}")
        failed += 1
    else:
        print("PASS: The last plan is kept with the ended slot dropped and the running one re-trimmed")

    # ------------------------------------------------------------------
    # With nothing cached there is nothing to refresh, and the poll has failed
    # ------------------------------------------------------------------
    print("\n*** A failed devices list with nothing cached is a failed poll ***")
    api = make_api()
    api.intelligent_devices = {}
    query, asked = make_query(None)
    api.async_graphql_query = AsyncMock(side_effect=query)
    result = await api.async_get_intelligent_devices("test-account", "meter-1")
    if result is not None:
        print(f"ERROR: Expected None for a failed devices list with nothing cached, got {result!r}")
        failed += 1
    else:
        print("PASS: A failed devices list with nothing cached reports a failed poll")

    # ------------------------------------------------------------------
    # A device without a status is not live, and does not crash the poll
    # ------------------------------------------------------------------
    print("\n*** A device answered without a status does not crash the poll ***")
    api = make_api()
    api.intelligent_devices = {}
    no_status = {"devices": [{"id": "charger-1", "deviceType": "ELECTRIC_VEHICLES", "status": None, "__typename": "SmartFlexChargePoint", "make": "Wallbox", "model": "Pulsar Max"}]}
    query, asked = make_query(None, devices=no_status)
    api.async_graphql_query = AsyncMock(side_effect=query)
    try:
        result = await api.async_get_intelligent_devices("test-account", "meter-1")
    except AttributeError as error:
        print(f"ERROR: A device with a null status crashed the poll: {error}")
        failed += 1
    else:
        if result != {}:
            print(f"ERROR: Expected a device with no status left out, got {result!r}")
            failed += 1
        else:
            print("PASS: A device with a null status is left out without a crash")

    # ------------------------------------------------------------------
    # An empty list is a failed list too - the meter is always listed - and a cached vehicle is refreshed
    # as a vehicle, under its cache key even where the entry does not repeat it
    # ------------------------------------------------------------------
    print("\n*** An empty devices list refreshes a known vehicle under its cache key ***")
    api = make_api()
    api.intelligent_devices = {"car-1": {"deviceType": "ELECTRIC_VEHICLES", "status": "LIVE", "provider": "Tesla", "model": "Model 3", "is_charger": False, "suspended": False, "planned_dispatches": [], "completed_dispatches": []}}
    queries = []

    async def query_empty_list(query, context, ignore_errors=False, returns_data=True):
        queries.append((context, query))
        if "get-intelligent-devices" in context:
            return {"devices": []}
        if "get-intelligent-dispatches" in context:
            return {"flexPlannedDispatches": [], "completedDispatches": []}
        if "get-intelligent-settings" in context:
            return {"devices": [{"id": "car-1", "status": {"isSuspended": False}, "chargingPreferences": {}}]}
        return None

    api.async_graphql_query = AsyncMock(side_effect=query_empty_list)
    await api.async_update_intelligent_devices("test-account")
    device = api.intelligent_devices.get("car-1", {})
    dispatch_queries = [query for context, query in queries if "get-intelligent-dispatches" in context]
    if len(dispatch_queries) != 1 or 'deviceId: "car-1"' not in dispatch_queries[0]:
        print(f"ERROR: Expected one dispatch query for car-1 after an empty devices list, got {dispatch_queries}")
        failed += 1
    elif sorted(api.intelligent_devices) != ["car-1"] or (device.get("device_id"), device.get("is_charger"), device.get("provider"), device.get("model")) != ("car-1", False, "Tesla", "Model 3"):
        print(f"ERROR: Expected car-1 refreshed as the same vehicle under its cache key, got {api.intelligent_devices}")
        failed += 1
    else:
        print("PASS: An empty devices list refreshes a known vehicle under its cache key")

    # ------------------------------------------------------------------
    # The deprecated provider field is not asked for: Octopus deprecated it on 2026-10-15 for removal on or
    # after 2027-04-15, and asking for a removed field fails the whole query
    # ------------------------------------------------------------------
    print("\n*** The devices list does not ask for the deprecated provider field ***")
    list_queries = [query for context, query in queries if "get-intelligent-devices" in context]
    if not list_queries or any(line.strip() == "provider" for line in list_queries[0].split("\n")):
        print(f"ERROR: Expected the devices list query without provider, got {list_queries}")
        failed += 1
    else:
        print("PASS: The devices list query does not ask for provider")

    return failed


async def test_planned_dispatches_follow_device_state(my_predbat):
    """
    The device's currentState, which the dispatch query already asks for, decides what a planned list means.

    - SMART_CONTROL_NOT_AVAILABLE (car unplugged) and SMART_CONTROL_OFF: Octopus is not dispatching, so any
      planned dispatches it still lists are dropped. Seen live: a plan of 11.2 kWh kept for ~12 hours after
      the car was unplugged, every slot of it never completed.
    - SMART_CONTROL_IN_PROGRESS with an empty planned list: Octopus answers [] for a few minutes while it
      re-plans a session that is still running (seen 2-8 minutes, up to 12 times a night). The last known
      planned dispatches are kept, for OCTOPUS_PLANNED_EMPTY_HOLD_MINUTES from the first empty answer.
    - The state is published with the device, and a failed dispatch query keeps the last known one.
    """
    print("**** Running Octopus planned dispatches follow device state tests ****")
    failed = 0
    clock = {"now": datetime(2026, 1, 15, 12, 0, 0, tzinfo=timezone.utc)}
    ref_now = clock["now"]

    class ClockOctopusAPI(OctopusAPI):
        """OctopusAPI with now_utc_exact read from the test clock."""

        @property
        def now_utc_exact(self):
            """Return the test clock time."""
            return clock["now"]

    def make_api():
        """A fresh API with the dispatch store mocked."""
        api = ClockOctopusAPI(my_predbat, key="test-key", account_id="test-account", automatic=False)
        api.get_intelligent_completed_dispatches = MagicMock(return_value=[])
        api.get_state_wrapper = MagicMock(return_value=[])
        return api

    def at(offset_minutes):
        """A time offset_minutes from ref_now, in the dispatch format."""
        return (ref_now + timedelta(minutes=offset_minutes)).strftime(DATE_TIME_STR_FORMAT)

    device_data = {
        "devices": [{"deviceType": "ELECTRIC_VEHICLES", "status": {"current": "LIVE"}, "__typename": "SmartFlexChargePoint", "make": "Ohme", "model": "Home Pro", "id": "device-abc"}],
    }
    answer = {"state": "SMART_CONTROL_IN_PROGRESS", "planned": [], "fail": False}

    async def mock_query(query, context, ignore_errors=False, returns_data=True):
        if "get-intelligent-devices" in context:
            return device_data
        elif "get-intelligent-dispatches" in context:
            if answer["fail"]:
                return None
            return {
                "devices": [{"id": "device-abc", "status": {"currentState": answer["state"]}}],
                "flexPlannedDispatches": answer["planned"],
                "completedDispatches": [],
            }
        elif "get-intelligent-settings" in context:
            return {"devices": [{"id": "device-abc", "status": {"isSuspended": False}, "chargingPreferences": {}}]}
        return None

    async def poll(api):
        """Poll as async_update_intelligent_devices() does, keeping the result as the next poll's cache."""
        result = await api.async_get_intelligent_devices("test-account", "device-abc")
        api.intelligent_devices = result
        return result["device-abc"]

    planned_answer = [{"start": at(60), "end": at(240), "type": "SMART", "energyAddedKwh": "-11.2"}]
    planned_kept = [{"start": at(60), "end": at(240), "charge_in_kwh": -11.2, "source": "SMART", "location": None}]

    # Unplugged, or smart control off: whatever Octopus still lists as planned is not going to happen
    for state in ("SMART_CONTROL_NOT_AVAILABLE", "SMART_CONTROL_OFF"):
        clock["now"] = ref_now
        api = make_api()
        api.async_graphql_query = AsyncMock(side_effect=mock_query)
        answer.update({"state": state, "planned": planned_answer, "fail": False})
        device = await poll(api)
        if device.get("planned_dispatches") != []:
            print(f"ERROR: Expected no planned dispatches while the device is {state}, got {device.get('planned_dispatches')}")
            failed += 1
        elif device.get("current_state") != state:
            print(f"ERROR: Expected current_state {state} published with the device, got {device.get('current_state')}")
            failed += 1
        else:
            print(f"PASS: Planned dispatches dropped while the device is {state}")

    # A smart charge in progress keeps its plan through an empty answer, for a while
    clock["now"] = ref_now
    api = make_api()
    api.async_graphql_query = AsyncMock(side_effect=mock_query)
    answer.update({"state": "SMART_CONTROL_IN_PROGRESS", "planned": planned_answer, "fail": False})
    device = await poll(api)
    if device.get("planned_dispatches") != planned_kept or device.get("current_state") != "SMART_CONTROL_IN_PROGRESS":
        print(f"ERROR: Expected the planned dispatch taken while smart control is in progress, got {device}")
        failed += 1

    answer["planned"] = []
    for minutes, expect_kept in ((2, True), (8, True), (12, False)):
        clock["now"] = ref_now + timedelta(minutes=minutes)
        device = await poll(api)
        kept = device.get("planned_dispatches") == planned_kept
        if kept != expect_kept:
            print(f"ERROR: {minutes} minutes into empty answers while smart control is in progress, expected the plan {'kept' if expect_kept else 'cleared'}, got {device.get('planned_dispatches')}")
            failed += 1
        else:
            print(f"PASS: {minutes} minutes into empty answers while smart control is in progress, the plan is {'kept' if expect_kept else 'cleared'}")

    # A planned list in between starts the hold again from the next empty answer
    clock["now"] = ref_now + timedelta(minutes=14)
    answer["planned"] = planned_answer
    await poll(api)
    answer["planned"] = []
    clock["now"] = ref_now + timedelta(minutes=20)
    device = await poll(api)
    if device.get("planned_dispatches") != planned_kept:
        print(f"ERROR: Expected the hold to restart after a planned list, got {device.get('planned_dispatches')}")
        failed += 1
    else:
        print("PASS: A planned list in between restarts the hold")

    # A failed dispatch query keeps the last known state as well as the plan, and the time it was read, so the Smart
    # Control record can tell the kept state from a fresh one (#6364)
    read_at = (ref_now + timedelta(minutes=20)).strftime("%Y-%m-%dT%H:%M:%S%z")
    if device.get("current_state_time") != read_at:
        print(f"ERROR: Expected current_state_time {read_at} from a working dispatch query, got {device.get('current_state_time')}")
        failed += 1
    answer["fail"] = True
    clock["now"] = ref_now + timedelta(minutes=21)
    device = await poll(api)
    if device.get("current_state") != "SMART_CONTROL_IN_PROGRESS":
        print(f"ERROR: Expected the last known state kept through a failed dispatch query, got {device.get('current_state')}")
        failed += 1
    elif device.get("current_state_time") != read_at:
        print(f"ERROR: Expected the time the kept state was read kept through a failed dispatch query, got {device.get('current_state_time')}")
        failed += 1
    else:
        print("PASS: The last known state, and when it was read, are kept through a failed dispatch query")

    # An answer without the device's state is unknown - the car might be plugged in - so a stale
    # SMART_CONTROL_NOT_AVAILABLE from an earlier poll must not go on dropping the plan
    clock["now"] = ref_now
    api = make_api()
    api.async_graphql_query = AsyncMock(side_effect=mock_query)
    answer.update({"state": "SMART_CONTROL_NOT_AVAILABLE", "planned": planned_answer, "fail": False})
    await poll(api)
    answer["state"] = None
    clock["now"] = ref_now + timedelta(minutes=2)
    device = await poll(api)
    if device.get("planned_dispatches") != planned_kept or device.get("current_state") is not None:
        print(f"ERROR: Expected an answer with no state taken as unknown and its plan kept, got state {device.get('current_state')} planned {device.get('planned_dispatches')}")
        failed += 1
    else:
        print("PASS: An answer with no state is unknown, and its planned dispatches are kept")

    # With no smart charge running, an empty answer still means no dispatches
    clock["now"] = ref_now
    api = make_api()
    api.async_graphql_query = AsyncMock(side_effect=mock_query)
    answer.update({"state": "SMART_CONTROL_IN_PROGRESS", "planned": planned_answer, "fail": False})
    await poll(api)
    answer.update({"state": "SMART_CONTROL_CAPABLE", "planned": []})
    clock["now"] = ref_now + timedelta(minutes=2)
    device = await poll(api)
    if device.get("planned_dispatches") != []:
        print(f"ERROR: Expected an empty answer to clear the plan with no smart charge in progress, got {device.get('planned_dispatches')}")
        failed += 1
    else:
        print("PASS: An empty answer clears the plan when no smart charge is in progress")

    return failed


def test_intelligent_dispatch_change_requests_replan(my_predbat):
    """
    A poll whose Octopus Intelligent dispatches differ from the last one asks for a replan straight away,
    through ComponentBase.request_replan(). Before, nothing did: a dispatch that appeared at 17:00:40 was
    only planned around at the 17:05 cycle, as nothing had the entity on its watch list.

    Compared on the same signature fetch uses (dispatch_slots_signature()), so an in-progress dispatch whose
    start and energy drift every poll does not replan each time, and the first poll after startup - when
    the startup cycle runs anyway - does not either.
    """
    print("\n*** Test: a change in Intelligent dispatches requests a replan ***")
    api = _make_discovery_api(my_predbat, "dispatch-replan")
    requests = []
    api.request_replan = lambda reason: requests.append(reason)
    now = api.now_utc_exact.replace(second=0, microsecond=0)

    def dispatch(start_offset, end_offset, kwh):
        """A dispatch start_offset to end_offset minutes from now, in the component's format."""
        return {
            "start": (now + timedelta(minutes=start_offset)).strftime("%Y-%m-%dT%H:%M:%S%z"),
            "end": (now + timedelta(minutes=end_offset)).strftime("%Y-%m-%dT%H:%M:%S%z"),
            "charge_in_kwh": kwh,
            "source": "smart-charge",
            "location": "AT_HOME",
        }

    def poll(planned):
        """One component poll publishing planned as the car's dispatches."""
        api.intelligent_devices = {"car-1": {"device_id": "car-1", "planned_dispatches": planned, "completed_dispatches": []}}
        asyncio.run(api.async_intelligent_update_sensor("dispatch-replan"))

    failed = 0
    poll([dispatch(-10, 30, 3.5)])
    if requests:
        print(f"ERROR: the first poll after startup should not request a replan, got {requests}")
        failed += 1
    # The in-progress dispatch's start is advanced to now and its energy scaled - not a real change
    poll([dispatch(0, 30, 2.6)])
    if requests:
        print(f"ERROR: a drifting in-progress dispatch should not request a replan, got {requests}")
        failed += 1
    poll([dispatch(0, 30, 2.6), dispatch(120, 150, 3.5)])
    if len(requests) != 1:
        print(f"ERROR: a new dispatch should request one replan, got {requests}")
        failed += 1
    poll([dispatch(0, 30, 2.6), dispatch(120, 150, 3.5)])
    if len(requests) != 1:
        print(f"ERROR: an unchanged poll should not request another replan, got {requests}")
        failed += 1
    # Octopus revising a future dispatch's energy is left to the next scheduled cycle
    poll([dispatch(0, 30, 2.6), dispatch(120, 150, 4.2)])
    if len(requests) != 1:
        print(f"ERROR: a revised energy on a future dispatch should not request a replan, got {requests}")
        failed += 1
    # ...but its energy going to none removes the car slot, which the plan must pick up
    poll([dispatch(0, 30, 2.6), dispatch(120, 150, 0)])
    if len(requests) != 2:
        print(f"ERROR: a future dispatch's energy going to none should request a replan, got {requests}")
        failed += 1
    poll([dispatch(0, 30, 2.6)])
    if len(requests) != 3:
        print(f"ERROR: a withdrawn dispatch should request a replan, got {requests}")
        failed += 1
    # Octopus's completed record for a dispatch that has already ended cannot change the plan ahead
    api.intelligent_devices = {"car-1": {"device_id": "car-1", "planned_dispatches": [dispatch(0, 30, 2.6)], "completed_dispatches": [dispatch(-120, -90, 3.4)]}}
    asyncio.run(api.async_intelligent_update_sensor("dispatch-replan"))
    if len(requests) != 3:
        print(f"ERROR: a completed record for a past dispatch should not request a replan, got {requests}")
        failed += 1
    # The last car deregistered: its dispatches are gone, which the plan must pick up
    api.intelligent_devices = {}
    asyncio.run(api.async_intelligent_update_sensor("dispatch-replan"))
    if len(requests) != 4:
        print(f"ERROR: losing the last car should request a replan, got {requests}")
        failed += 1
    asyncio.run(api.async_intelligent_update_sensor("dispatch-replan"))
    if len(requests) != 4:
        print(f"ERROR: still no cars should not request another replan, got {requests}")
        failed += 1
    if not failed:
        print("PASS: new and withdrawn dispatches request a replan, a drifting in-progress one does not")
    return failed


async def test_octopus_intelligent_devices(my_predbat):
    """
    Tests for async_get_intelligent_devices.

    Tests:
    - Test 1: flexPlannedDispatches key is read (not old plannedDispatches key)
    - Test 2: Old plannedDispatches key returns no planned dispatches (regression guard)
    - Test 3: energyAddedKwh field used for delta (new API field)
    - Test 4: delta field used as fallback when energyAddedKwh absent (backwards compat)
    - Test 5: Future planned dispatch is kept in planned list
    - Test 6: Completed dispatches are parsed correctly
    - Test 7: Planned dispatch with missing start/end is skipped
    - Test 8: In-progress flex dispatch not promoted to completed but trimmed to remainder (issue #4114)
    - Test 9: Future flex dispatch is left untrimmed in planned
    - Test 10: async_update_intelligent_devices prunes a device no longer returned as LIVE
    - Test 11: A transient settings-query failure does not evict a known device
    - Test 12: A successful poll finding no live EVs is distinguishable from a failed poll
    - Test 13: The cache empties when the last EV is deregistered, but survives a failed poll
    """
    print("**** Running Octopus intelligent devices tests ****")
    failed = 0

    # Use a fixed reference time for all tests so timestamps are deterministic
    # regardless of what previous tests may have set on my_predbat.
    ref_now = datetime(2026, 1, 15, 12, 0, 0, tzinfo=timezone.utc)
    future_start = (ref_now + timedelta(hours=1)).strftime(DATE_TIME_STR_FORMAT)
    future_end = (ref_now + timedelta(hours=2)).strftime(DATE_TIME_STR_FORMAT)
    past_start = (ref_now - timedelta(days=1)).strftime(DATE_TIME_STR_FORMAT)
    past_end = (ref_now - timedelta(days=1) + timedelta(hours=1)).strftime(DATE_TIME_STR_FORMAT)

    device_data = {
        "devices": [
            {
                "deviceType": "ELECTRIC_VEHICLES",
                "status": {"current": "LIVE"},
                "__typename": "SmartFlexVehicle",
                "make": "Tesla",
                "model": "Model 3",
                "id": "device-abc",
            }
        ],
        "chargePointVariants": [],
        "electricVehicles": [{"make": "Tesla", "models": [{"model": "Model 3", "batterySize": 75.0}]}],
    }

    settings_data = {
        "devices": [
            {
                "id": "device-abc",
                "status": {"isSuspended": False},
                "chargingPreferences": {
                    "weekdayTargetTime": "07:00",
                    "weekdayTargetSoc": 80,
                    "weekendTargetTime": "09:00",
                    "weekendTargetSoc": 90,
                    "minimumSoc": 20,
                    "maximumSoc": 100,
                },
            }
        ]
    }

    def make_api():
        """Create a fresh OctopusAPI instance with now_utc_exact fixed to ref_now."""

        class FixedTimeOctopusAPI(OctopusAPI):
            """OctopusAPI subclass that pins now_utc_exact to the test reference time."""

            @property
            def now_utc_exact(self):
                """Return the fixed test reference time."""
                return ref_now

        api = FixedTimeOctopusAPI(my_predbat, key="test-key", account_id="test-account", automatic=False)
        api.get_intelligent_completed_dispatches = MagicMock(return_value=[])
        api.get_state_wrapper = MagicMock(return_value=[])
        return api

    # ------------------------------------------------------------------
    # Test 1: flexPlannedDispatches key populates planned_dispatches
    # ------------------------------------------------------------------
    print("\n*** Test 1: flexPlannedDispatches key is read ***")
    api = make_api()

    dispatch_data_flex = {
        "flexPlannedDispatches": [
            {
                "start": future_start,
                "end": future_end,
                "energyAddedKwh": "10.5",
                "type": "smart-charge",
                "meta": {"source": "smart-charge", "location": "AT_HOME"},
            }
        ],
        "completedDispatches": [],
    }

    async def mock_query_flex(query, context, ignore_errors=False, returns_data=True):
        if "get-intelligent-devices" in context:
            return device_data
        elif "get-intelligent-dispatches" in context:
            return dispatch_data_flex
        elif "get-intelligent-settings" in context:
            return settings_data
        return None

    api.async_graphql_query = AsyncMock(side_effect=mock_query_flex)
    result = await api.async_get_intelligent_devices("test-account", "device-abc")

    if "device-abc" not in result:
        print("ERROR: device-abc not found in result")
        failed += 1
    else:
        planned = result["device-abc"].get("planned_dispatches", [])
        if len(planned) != 1:
            print(f"ERROR: Expected 1 planned dispatch, got {len(planned)}")
            failed += 1
        elif planned[0].get("charge_in_kwh") != 10.5:
            print(f"ERROR: Expected charge_in_kwh=10.5, got {planned[0].get('charge_in_kwh')}")
            failed += 1
        else:
            print("PASS: flexPlannedDispatches key correctly populates planned dispatches")

    # ------------------------------------------------------------------
    # Test 2: Old plannedDispatches key is NOT read (regression guard)
    # ------------------------------------------------------------------
    print("\n*** Test 2: Old plannedDispatches key returns no planned dispatches ***")
    api = make_api()

    dispatch_data_old_key = {
        "plannedDispatches": [  # old key — must NOT be read
            {
                "start": future_start,
                "end": future_end,
                "delta": "8.0",
                "type": "smart-charge",
                "meta": {},
            }
        ],
        "completedDispatches": [],
    }

    async def mock_query_old_key(query, context, ignore_errors=False, returns_data=True):
        if "get-intelligent-devices" in context:
            return device_data
        elif "get-intelligent-dispatches" in context:
            return dispatch_data_old_key
        elif "get-intelligent-settings" in context:
            return settings_data
        return None

    api.async_graphql_query = AsyncMock(side_effect=mock_query_old_key)
    result = await api.async_get_intelligent_devices("test-account", "device-abc")

    if "device-abc" not in result:
        print("ERROR: device-abc not found in result")
        failed += 1
    else:
        planned = result["device-abc"].get("planned_dispatches", [])
        if len(planned) != 0:
            print(f"ERROR: Old 'plannedDispatches' key should NOT be read — expected 0 planned, got {len(planned)}")
            failed += 1
        else:
            print("PASS: Old plannedDispatches key correctly ignored")

    # ------------------------------------------------------------------
    # Test 3: energyAddedKwh field used for delta
    # ------------------------------------------------------------------
    print("\n*** Test 3: energyAddedKwh field used for delta ***")
    api = make_api()

    dispatch_data_energy = {
        "flexPlannedDispatches": [
            {
                "start": future_start,
                "end": future_end,
                "energyAddedKwh": "15.25",
                "delta": "0.0",  # should be ignored when energyAddedKwh present
                "type": "smart-charge",
                "meta": {},
            }
        ],
        "completedDispatches": [],
    }

    async def mock_query_energy(query, context, ignore_errors=False, returns_data=True):
        if "get-intelligent-devices" in context:
            return device_data
        elif "get-intelligent-dispatches" in context:
            return dispatch_data_energy
        elif "get-intelligent-settings" in context:
            return settings_data
        return None

    api.async_graphql_query = AsyncMock(side_effect=mock_query_energy)
    result = await api.async_get_intelligent_devices("test-account", "device-abc")

    if "device-abc" in result:
        planned = result["device-abc"].get("planned_dispatches", [])
        if len(planned) == 1 and planned[0].get("charge_in_kwh") == 15.25:
            print("PASS: energyAddedKwh takes precedence over delta")
        else:
            print(f"ERROR: Expected charge_in_kwh=15.25, got {planned[0].get('charge_in_kwh') if planned else 'no dispatches'}")
            failed += 1
    else:
        print("ERROR: device-abc not found in result")
        failed += 1

    # ------------------------------------------------------------------
    # Test 4: delta field used as fallback when energyAddedKwh absent
    # ------------------------------------------------------------------
    print("\n*** Test 4: delta field used as fallback ***")
    api = make_api()

    dispatch_data_delta = {
        "flexPlannedDispatches": [
            {
                "start": future_start,
                "end": future_end,
                "delta": "7.5",
                "type": "smart-charge",
                "meta": {},
            }
        ],
        "completedDispatches": [],
    }

    async def mock_query_delta(query, context, ignore_errors=False, returns_data=True):
        if "get-intelligent-devices" in context:
            return device_data
        elif "get-intelligent-dispatches" in context:
            return dispatch_data_delta
        elif "get-intelligent-settings" in context:
            return settings_data
        return None

    api.async_graphql_query = AsyncMock(side_effect=mock_query_delta)
    result = await api.async_get_intelligent_devices("test-account", "device-abc")

    if "device-abc" in result:
        planned = result["device-abc"].get("planned_dispatches", [])
        if len(planned) == 1 and planned[0].get("charge_in_kwh") == 7.5:
            print("PASS: delta field used as fallback when energyAddedKwh absent")
        else:
            print(f"ERROR: Expected charge_in_kwh=7.5, got {planned[0].get('charge_in_kwh') if planned else 'no dispatches'}")
            failed += 1
    else:
        print("ERROR: device-abc not found in result")
        failed += 1

    # ------------------------------------------------------------------
    # Test 5: Future planned dispatch is kept in planned list
    # ------------------------------------------------------------------
    print("\n*** Test 5: Future planned dispatch stays in planned ***")
    api = make_api()

    dispatch_data_future = {
        "flexPlannedDispatches": [
            {
                "start": future_start,
                "end": future_end,
                "energyAddedKwh": "5.0",
                "type": "smart-charge",
                "meta": {"source": "smart-charge", "location": "AT_HOME"},
            }
        ],
        "completedDispatches": [],
    }

    async def mock_query_future(query, context, ignore_errors=False, returns_data=True):
        if "get-intelligent-devices" in context:
            return device_data
        elif "get-intelligent-dispatches" in context:
            return dispatch_data_future
        elif "get-intelligent-settings" in context:
            return settings_data
        return None

    api.async_graphql_query = AsyncMock(side_effect=mock_query_future)
    result = await api.async_get_intelligent_devices("test-account", "device-abc")

    if "device-abc" in result:
        planned = result["device-abc"].get("planned_dispatches", [])
        completed = result["device-abc"].get("completed_dispatches", [])
        if len(planned) == 1 and len(completed) == 0:
            print("PASS: Future planned dispatch stays in planned list")
        else:
            print(f"ERROR: Expected 1 planned / 0 completed, got {len(planned)} planned / {len(completed)} completed")
            failed += 1
    else:
        print("ERROR: device-abc not found in result")
        failed += 1

    # ------------------------------------------------------------------
    # Test 6: Completed dispatches are parsed correctly
    # ------------------------------------------------------------------
    print("\n*** Test 6: Completed dispatches parsed correctly ***")
    api = make_api()

    dispatch_data_completed = {
        "flexPlannedDispatches": [],
        "completedDispatches": [
            {
                "start": past_start,
                "end": past_end,
                "delta": "12.0",
                "meta": {"source": "smart-charge", "location": "AT_HOME"},
            }
        ],
    }

    async def mock_query_completed(query, context, ignore_errors=False, returns_data=True):
        if "get-intelligent-devices" in context:
            return device_data
        elif "get-intelligent-dispatches" in context:
            return dispatch_data_completed
        elif "get-intelligent-settings" in context:
            return settings_data
        return None

    api.async_graphql_query = AsyncMock(side_effect=mock_query_completed)
    result = await api.async_get_intelligent_devices("test-account", "device-abc")

    if "device-abc" in result:
        completed = result["device-abc"].get("completed_dispatches", [])
        if len(completed) == 1 and completed[0].get("charge_in_kwh") == 12.0:
            print("PASS: Completed dispatch parsed correctly")
        else:
            print(f"ERROR: Expected 1 completed dispatch with charge_in_kwh=12.0, got {completed}")
            failed += 1
    else:
        print("ERROR: device-abc not found in result")
        failed += 1

    # ------------------------------------------------------------------
    # Test 7: Planned dispatch with missing start/end is skipped
    # ------------------------------------------------------------------
    print("\n*** Test 7: Planned dispatch with missing start/end is skipped ***")
    api = make_api()

    dispatch_data_missing = {
        "flexPlannedDispatches": [
            {"energyAddedKwh": "5.0", "type": "smart-charge", "meta": {}},  # no start/end
            {
                "start": future_start,
                "end": future_end,
                "energyAddedKwh": "3.0",
                "type": "smart-charge",
                "meta": {},
            },
        ],
        "completedDispatches": [],
    }

    async def mock_query_missing(query, context, ignore_errors=False, returns_data=True):
        if "get-intelligent-devices" in context:
            return device_data
        elif "get-intelligent-dispatches" in context:
            return dispatch_data_missing
        elif "get-intelligent-settings" in context:
            return settings_data
        return None

    api.async_graphql_query = AsyncMock(side_effect=mock_query_missing)
    result = await api.async_get_intelligent_devices("test-account", "device-abc")

    if "device-abc" in result:
        planned = result["device-abc"].get("planned_dispatches", [])
        if len(planned) == 1:
            print("PASS: Dispatch missing start/end correctly skipped, valid dispatch kept")
        else:
            print(f"ERROR: Expected 1 valid planned dispatch, got {len(planned)}")
            failed += 1
    else:
        print("ERROR: device-abc not found in result")
        failed += 1

    # ------------------------------------------------------------------
    # Test 8: In-progress flex planned dispatch is NOT promoted to completed (issue #4114),
    # but IS trimmed to the remaining portion so already-delivered energy is not double counted.
    # A flexPlannedDispatches entry that started a few minutes ago must stay in the planned
    # list (not be fabricated into completed_dispatches - Octopus routinely withdraws such
    # provisional SMART flex slots), with its start advanced to now and charge_in_kwh scaled
    # down to the remaining time.
    # ------------------------------------------------------------------
    print("\n*** Test 8: In-progress flex dispatch not promoted, trimmed to remaining portion ***")
    api = make_api()

    # Slot started 10 min ago and ends 20 min from now -> 30 min total, 20 min remaining (2/3)
    in_progress_start = (ref_now - timedelta(minutes=10)).strftime(DATE_TIME_STR_FORMAT)
    in_progress_end = (ref_now + timedelta(minutes=20)).strftime(DATE_TIME_STR_FORMAT)
    expected_trimmed_start = ref_now.strftime(DATE_TIME_STR_FORMAT)
    expected_trimmed_kwh = round(0.367 * 20 / 30, 4)  # scaled to remaining portion, dp4
    dispatch_data_in_progress = {
        "flexPlannedDispatches": [
            {
                "start": in_progress_start,
                "end": in_progress_end,
                "energyAddedKwh": "0.367",
                "type": "smart-charge",
                "meta": {"source": "SMART"},  # no location, as flexPlannedDispatches carries no location
            }
        ],
        "completedDispatches": [],
    }

    async def mock_query_in_progress(query, context, ignore_errors=False, returns_data=True):
        if "get-intelligent-devices" in context:
            return device_data
        elif "get-intelligent-dispatches" in context:
            return dispatch_data_in_progress
        elif "get-intelligent-settings" in context:
            return settings_data
        return None

    api.async_graphql_query = AsyncMock(side_effect=mock_query_in_progress)
    result = await api.async_get_intelligent_devices("test-account", "device-abc")

    if "device-abc" not in result:
        print("ERROR: device-abc not found in result")
        failed += 1
    else:
        planned = result["device-abc"].get("planned_dispatches", [])
        completed = result["device-abc"].get("completed_dispatches", [])
        if len(completed) != 0:
            print(f"ERROR: In-progress flex dispatch was promoted to completed (got {len(completed)} completed): {completed}")
            failed += 1
        elif len(planned) != 1:
            print(f"ERROR: Expected 1 planned dispatch (kept in planned), got {len(planned)}")
            failed += 1
        elif planned[0].get("start") != expected_trimmed_start:
            print(f"ERROR: Expected in-progress slot start trimmed to now ({expected_trimmed_start}), got {planned[0].get('start')}")
            failed += 1
        elif planned[0].get("charge_in_kwh") != expected_trimmed_kwh:
            print(f"ERROR: Expected charge_in_kwh scaled to remaining ({expected_trimmed_kwh}), got {planned[0].get('charge_in_kwh')}")
            failed += 1
        else:
            print("PASS: In-progress flex dispatch kept in planned, not promoted, and trimmed to remaining portion")

    # ------------------------------------------------------------------
    # Test 9: Future flex dispatch (not yet started) is left untrimmed in planned
    # ------------------------------------------------------------------
    print("\n*** Test 9: Future flex dispatch is not trimmed ***")
    api = make_api()

    future_only_start = (ref_now + timedelta(minutes=30)).strftime(DATE_TIME_STR_FORMAT)
    future_only_end = (ref_now + timedelta(minutes=60)).strftime(DATE_TIME_STR_FORMAT)
    dispatch_data_future_only = {
        "flexPlannedDispatches": [
            {
                "start": future_only_start,
                "end": future_only_end,
                "energyAddedKwh": "2.0",
                "type": "smart-charge",
                "meta": {"source": "SMART"},
            }
        ],
        "completedDispatches": [],
    }

    async def mock_query_future_only(query, context, ignore_errors=False, returns_data=True):
        if "get-intelligent-devices" in context:
            return device_data
        elif "get-intelligent-dispatches" in context:
            return dispatch_data_future_only
        elif "get-intelligent-settings" in context:
            return settings_data
        return None

    api.async_graphql_query = AsyncMock(side_effect=mock_query_future_only)
    result = await api.async_get_intelligent_devices("test-account", "device-abc")

    if "device-abc" not in result:
        print("ERROR: device-abc not found in result")
        failed += 1
    else:
        planned = result["device-abc"].get("planned_dispatches", [])
        if len(planned) != 1:
            print(f"ERROR: Expected 1 planned dispatch, got {len(planned)}")
            failed += 1
        elif planned[0].get("start") != future_only_start:
            print(f"ERROR: Future slot start should be untouched ({future_only_start}), got {planned[0].get('start')}")
            failed += 1
        elif planned[0].get("charge_in_kwh") != 2.0:
            print(f"ERROR: Future slot charge_in_kwh should be untouched (2.0), got {planned[0].get('charge_in_kwh')}")
            failed += 1
        else:
            print("PASS: Future flex dispatch left untrimmed in planned")

    # ------------------------------------------------------------------
    # Test 10: async_update_intelligent_devices prunes a device Octopus no longer returns as
    # LIVE. Regression for a support ticket where a customer with one EV saw two Octopus
    # Intelligent device IDs in Predbat: a stale/ghost registration (invisible in the Octopus
    # app) was cached on a prior poll and never dropped once it stopped appearing in the live
    # devices() response, permanently occupying a car slot and holding num_cars up.
    # ------------------------------------------------------------------
    print("\n*** Test 10: Stale device pruned when no longer live ***")
    api = make_api()
    api.tariffs = {"import": {"tariffCode": "E-1R-INTELLI-VAR-24-10-29-A", "deviceID": "meter-1"}}

    # Cycle 1: Octopus returns two live devices
    api.async_get_intelligent_devices = AsyncMock(
        return_value={
            "device-real": {"device_id": "device-real", "completed_dispatches": [], "planned_dispatches": []},
            "device-ghost": {"device_id": "device-ghost", "completed_dispatches": [], "planned_dispatches": []},
        }
    )
    await api.async_update_intelligent_devices("test-account")

    if set(api.intelligent_devices.keys()) != {"device-real", "device-ghost"}:
        print(f"ERROR: Expected both devices cached after cycle 1, got {list(api.intelligent_devices.keys())}")
        failed += 1
    else:
        # Cycle 2: Octopus now only returns the real device - device-ghost has dropped out of
        # the live list (re-paired charger, deregistered vehicle, etc.)
        api.async_get_intelligent_devices = AsyncMock(return_value={"device-real": {"device_id": "device-real", "completed_dispatches": [], "planned_dispatches": []}})
        await api.async_update_intelligent_devices("test-account")

        if "device-ghost" in api.intelligent_devices:
            print(f"ERROR: Stale device-ghost was not pruned, still in intelligent_devices: {list(api.intelligent_devices.keys())}")
            failed += 1
        elif "device-real" not in api.intelligent_devices:
            print("ERROR: Real device was incorrectly removed along with the stale one")
            failed += 1
        else:
            print("PASS: Stale device no longer live was pruned, real device retained")

    # ------------------------------------------------------------------
    # Test 11: A device whose per-device settings query transiently fails must not be dropped
    # from the result. Dropping it makes async_update_intelligent_devices treat the device as no
    # longer LIVE and delete it from the cache (Test 10's pruning path), so one flaky GraphQL call
    # evicts a real car - and with the device set now driving automatic_config re-wiring
    # (issue #4648) that would flap the car slots on every blip. Reuse the last known settings
    # instead, so the suspended flag stays put until Octopus actually tells us otherwise.
    # ------------------------------------------------------------------
    print("\n*** Test 11: Transient settings-query failure does not evict a known device ***")
    api = make_api()

    async def mock_query_settings_fail(query, context, ignore_errors=False, returns_data=True):
        if "get-intelligent-devices" in context:
            return device_data
        elif "get-intelligent-dispatches" in context:
            return {"flexPlannedDispatches": [], "completedDispatches": []}
        elif "get-intelligent-settings" in context:
            return None
        return None

    # The device is already known from an earlier successful poll, and was suspended at the time
    api.intelligent_devices = {"device-abc": {"device_id": "device-abc", "suspended": True, "weekday_target_time": "07:00", "completed_dispatches": [], "planned_dispatches": []}}
    api.async_graphql_query = AsyncMock(side_effect=mock_query_settings_fail)

    result = await api.async_get_intelligent_devices("test-account", "device-abc")

    if "device-abc" not in result:
        print(f"ERROR: Known device evicted by a transient settings-query failure, got {list(result.keys())}")
        failed += 1
    elif result["device-abc"].get("suspended") is not True:
        print(f"ERROR: Expected the last known suspended state to be retained, got {result['device-abc'].get('suspended')}")
        failed += 1
    elif result["device-abc"].get("weekday_target_time") != "07:00":
        print(f"ERROR: Expected the last known charging preferences to be retained, got {result['device-abc'].get('weekday_target_time')}")
        failed += 1
    else:
        print("PASS: Known device retained with its last known settings when the settings query fails")

    # A device we have never seen before has no settings to fall back on, so it is still skipped
    # rather than being wired in with an unknown suspended state.
    api2 = make_api()
    api2.intelligent_devices = {}
    api2.async_graphql_query = AsyncMock(side_effect=mock_query_settings_fail)

    result2 = await api2.async_get_intelligent_devices("test-account", "device-abc")

    if "device-abc" in result2:
        print(f"ERROR: Unknown device should be skipped when its settings cannot be read, got {list(result2.keys())}")
        failed += 1
    else:
        print("PASS: Never-seen device is skipped when its settings query fails")

    # ------------------------------------------------------------------
    # Test 12: "the devices query failed" and "the account has no EVs on it any more" must not
    # look the same to the caller. Both used to return {}, so async_update_intelligent_devices
    # could not tell them apart and skipped pruning for both - which meant deregistering your last
    # EV left it cached and wired to a car slot forever. A failed query returns None; a successful
    # query that simply contains no live EV devices returns {}.
    # ------------------------------------------------------------------
    print("\n*** Test 12: Failed poll and genuinely empty account are distinguishable ***")
    api = make_api()

    async def mock_query_devices_fail(query, context, ignore_errors=False, returns_data=True):
        if "get-intelligent-devices" in context:
            return None
        return None

    api.async_graphql_query = AsyncMock(side_effect=mock_query_devices_fail)
    failed_result = await api.async_get_intelligent_devices("test-account", "device-abc")

    if failed_result is not None:
        print(f"ERROR: Expected None when the devices query fails, got {failed_result!r}")
        failed += 1
    else:
        print("PASS: Failed devices query reports None")

    # The electricity meter stays in the devices list after the EV is removed, so a genuinely
    # EV-free account still returns a non-empty devices list - just none of type ELECTRIC_VEHICLES.
    meter_only_data = {
        "devices": [
            {
                "deviceType": "ELECTRICITY_METERS",
                "status": {"current": "LIVE"},
                "__typename": "SmartFlexDevice",
                "id": "meter-1",
            }
        ]
    }

    async def mock_query_meter_only(query, context, ignore_errors=False, returns_data=True):
        if "get-intelligent-devices" in context:
            return meter_only_data
        return None

    api2 = make_api()
    api2.async_graphql_query = AsyncMock(side_effect=mock_query_meter_only)
    empty_result = await api2.async_get_intelligent_devices("test-account", "device-abc")

    if empty_result is None:
        print("ERROR: Expected {} for an account with no live EVs, got None")
        failed += 1
    elif empty_result != {}:
        print(f"ERROR: Expected no devices for a meter-only account, got {list(empty_result.keys())}")
        failed += 1
    else:
        print("PASS: Account with no live EVs reports an empty result, not a failure")

    # ------------------------------------------------------------------
    # Test 13: the cache follows that distinction - it empties when the last EV really is gone, and
    # is left alone when the poll simply failed.
    # ------------------------------------------------------------------
    print("\n*** Test 13: Cache empties on a real removal but survives a failed poll ***")
    api = make_api()
    api.tariffs = {"import": {"tariffCode": "E-1R-INTELLI-VAR-24-10-29-A", "deviceID": "meter-1"}}
    api.intelligent_devices = {"device-real": {"device_id": "device-real", "suspended": False, "completed_dispatches": [], "planned_dispatches": []}}

    api.async_get_intelligent_devices = AsyncMock(return_value=None)
    await api.async_update_intelligent_devices("test-account")

    if "device-real" not in api.intelligent_devices:
        print("ERROR: A failed poll wiped the intelligent device cache")
        failed += 1
    else:
        print("PASS: Cache retained when the poll fails")

        api.async_get_intelligent_devices = AsyncMock(return_value={})
        await api.async_update_intelligent_devices("test-account")

        if api.intelligent_devices != {}:
            print(f"ERROR: Expected the cache to empty once the last EV is deregistered, got {list(api.intelligent_devices.keys())}")
            failed += 1
        else:
            print("PASS: Cache empties once the last EV is deregistered")

    # ------------------------------------------------------------------
    # Test 14: a failed dispatch query keeps the device's last known planned dispatches, as a failed
    # settings query keeps its settings (Test 11). Publishing an empty list instead removed the car's
    # dispatches until the next successful poll - and a change in them now requests a replan, so the
    # plan was recomputed without them and then recomputed again two minutes later.
    #
    # Planned dispatches are never pruned, so the kept list must drop any that have ended since the last
    # poll, and re-trim the one in progress: the cache holds it as trimmed at the previous poll, so
    # reusing it as-is would count the energy delivered since then twice.
    # ------------------------------------------------------------------
    print("\n*** Test 14: A failed dispatch query keeps the last known planned dispatches ***")
    api = make_api()

    def slot_at(start_offset, end_offset, kwh):
        """A cached planned dispatch start_offset to end_offset minutes from ref_now."""
        return {
            "start": (ref_now + timedelta(minutes=start_offset)).strftime(DATE_TIME_STR_FORMAT),
            "end": (ref_now + timedelta(minutes=end_offset)).strftime(DATE_TIME_STR_FORMAT),
            "charge_in_kwh": kwh,
            "source": "smart-charge",
            "location": "AT_HOME",
        }

    ended_slot = slot_at(-60, -30, 3.5)
    # As the previous poll, 2 minutes ago, left it: start advanced to then, energy for the 20 minutes left
    running_slot = slot_at(-2, 18, 2.0)
    future_slot = slot_at(120, 180, 7.0)
    cached_planned = [ended_slot, running_slot, future_slot]
    cached_copy = [dict(x) for x in cached_planned]
    # Re-trimmed to the 18 of those 20 minutes still to run
    known_planned = [slot_at(0, 18, 1.8), future_slot]

    async def mock_query_dispatch_fail(query, context, ignore_errors=False, returns_data=True):
        if "get-intelligent-devices" in context:
            return device_data
        elif "get-intelligent-dispatches" in context:
            return None
        elif "get-intelligent-settings" in context:
            return {"devices": [{"id": "device-abc", "status": {"isSuspended": False}, "chargingPreferences": {}}]}
        return None

    api.intelligent_devices = {"device-abc": {"device_id": "device-abc", "suspended": False, "completed_dispatches": [], "planned_dispatches": cached_planned}}
    api.async_graphql_query = AsyncMock(side_effect=mock_query_dispatch_fail)
    result = await api.async_get_intelligent_devices("test-account", "device-abc")
    if result.get("device-abc", {}).get("planned_dispatches") != known_planned:
        print(f"ERROR: Expected the upcoming planned dispatches kept, the running one re-trimmed, got {result.get('device-abc', {}).get('planned_dispatches')}")
        failed += 1
    elif cached_planned != cached_copy:
        print(f"ERROR: Reusing the cached planned dispatches must not modify them in place, got {cached_planned}")
        failed += 1
    else:
        print("PASS: Last known planned dispatches kept when the dispatch query fails - ended dropped, running re-trimmed")

    # A device never seen before has nothing to keep
    api2 = make_api()
    api2.intelligent_devices = {}
    api2.async_graphql_query = AsyncMock(side_effect=mock_query_dispatch_fail)
    result2 = await api2.async_get_intelligent_devices("test-account", "device-abc")
    if result2.get("device-abc", {}).get("planned_dispatches") != []:
        print(f"ERROR: A never-seen device has no dispatches to keep, got {result2.get('device-abc', {}).get('planned_dispatches')}")
        failed += 1
    else:
        print("PASS: A never-seen device gets no planned dispatches when the dispatch query fails")

    # ------------------------------------------------------------------
    # Test 15: Octopus can answer the dispatch query but fail the planned dispatches alone - an error
    # (KT-CT-4340, "Unable to fetch planned dispatches") with flexPlannedDispatches null beside the rest
    # of the data. That is a failed fetch of the planned list, kept as in Test 14, and not a statement
    # that there are none: read as an empty list it dropped the car's plan until the next poll (#5492).
    # The completed dispatches in the same answer are still good. An empty list is Octopus saying there
    # are no planned dispatches, and still clears them.
    # ------------------------------------------------------------------
    print("\n*** Test 15: A dispatch answer with the planned dispatches null keeps the last known ones ***")
    completed_start = (ref_now - timedelta(minutes=180)).strftime(DATE_TIME_STR_FORMAT)
    completed_end = (ref_now - timedelta(minutes=150)).strftime(DATE_TIME_STR_FORMAT)
    dispatch_answer = {
        "devices": [{"id": "device-abc", "status": {"currentState": "SMART_CONTROL_IN_PROGRESS"}}],
        "flexPlannedDispatches": None,
        "completedDispatches": [{"start": completed_start, "end": completed_end, "delta": "-3.5", "meta": {"source": "smart-charge", "location": "AT_HOME"}}],
    }

    async def mock_query_planned_null(query, context, ignore_errors=False, returns_data=True):
        if "get-intelligent-devices" in context:
            return device_data
        elif "get-intelligent-dispatches" in context:
            return dispatch_answer
        elif "get-intelligent-settings" in context:
            return {"devices": [{"id": "device-abc", "status": {"isSuspended": False}, "chargingPreferences": {}}]}
        return None

    api = make_api()
    api.intelligent_devices = {"device-abc": {"device_id": "device-abc", "suspended": False, "completed_dispatches": [], "planned_dispatches": cached_planned}}
    api.async_graphql_query = AsyncMock(side_effect=mock_query_planned_null)
    result = await api.async_get_intelligent_devices("test-account", "device-abc")
    device_result = result.get("device-abc", {})
    if device_result.get("planned_dispatches") != known_planned:
        print(f"ERROR: Expected the last known planned dispatches kept when Octopus returns them as null, got {device_result.get('planned_dispatches')}")
        failed += 1
    elif cached_planned != cached_copy:
        print(f"ERROR: Reusing the cached planned dispatches must not modify them in place, got {cached_planned}")
        failed += 1
    elif [x.get("start") for x in device_result.get("completed_dispatches", [])] != [completed_start]:
        print(f"ERROR: Expected the completed dispatches in the same answer still taken, got {device_result.get('completed_dispatches')}")
        failed += 1
    else:
        print("PASS: Planned dispatches returned as null keep the last known ones - ended dropped, running re-trimmed, completed still taken")

    # With no smart charge in progress - an empty list while one is, Octopus re-planning, is Test 16's
    dispatch_answer["flexPlannedDispatches"] = []
    dispatch_answer["devices"] = [{"id": "device-abc", "status": {"currentState": "SMART_CONTROL_CAPABLE"}}]
    api = make_api()
    api.intelligent_devices = {"device-abc": {"device_id": "device-abc", "suspended": False, "completed_dispatches": [], "planned_dispatches": cached_planned}}
    api.async_graphql_query = AsyncMock(side_effect=mock_query_planned_null)
    result = await api.async_get_intelligent_devices("test-account", "device-abc")
    if result.get("device-abc", {}).get("planned_dispatches") != []:
        print(f"ERROR: An empty planned list from Octopus means no dispatches, got {result.get('device-abc', {}).get('planned_dispatches')}")
        failed += 1
    else:
        print("PASS: An empty planned list from Octopus still clears the planned dispatches")

    if failed == 0:
        print("\n**** All Octopus intelligent devices tests PASSED ****")
    else:
        print(f"\n**** Octopus intelligent devices tests FAILED ({failed} test(s) failed) ****")
    return failed


# ----------------------------------------------------------------------------------------------
# OctopusAPI.build_discovery() - the discovery catalogue reporter (meters, tariffs, cars).
#
# Unlike the async dispatch-parsing tests above, these build a real OctopusAPI against the shared
# my_predbat harness (real get_state_wrapper/set_state_wrapper/get_entity_name), since
# build_discovery()'s entity-existence check (see its docstring) has to be exercised against a
# real state store, not a mock. Each test uses its own account_id so entities published by one
# test cannot be mistaken for another's, since my_predbat's state store is shared across every
# test called from test_octopus_intelligent_devices_wrapper.
# ----------------------------------------------------------------------------------------------


def _make_discovery_api(my_predbat, account_id, automatic=True):
    """A real OctopusAPI instance for build_discovery()/refresh_discovery() tests."""
    return OctopusAPI(my_predbat, key="test-key", account_id=account_id, automatic=automatic)


def _publish_car_entities(my_predbat, api, device_id):
    """Publish all three of one device's car entities in my_predbat's state store, as async_intelligent_update_sensor() would."""
    index_suffix = api.device_id_to_index_suffix(device_id)
    for domain, suffix, _access in OCTOPUS_CAR_ENTITY_SPEC.values():
        my_predbat.set_state_wrapper(api.get_entity_name(domain, suffix, index=index_suffix), "on")


def test_build_discovery_cars_active_only(my_predbat):
    """Two active intelligent devices and one suspended yield exactly two car records - the same filter automatic_config() applies."""
    api = _make_discovery_api(my_predbat, "cars-active-only")
    api.intelligent_devices = {
        "smart-charge-1001": {"suspended": False},
        "smart-charge-1002": {"suspended": False},
        "smart-charge-1003": {"suspended": True},
    }

    report = api.build_discovery()

    device_ids = {record["device_id"] for record in report["cars"]}
    expected = {"octopus:smart-charge-1001", "octopus:smart-charge-1002"}
    if device_ids != expected:
        print(f"ERROR: expected car records for exactly the two active devices {expected}, got {device_ids}")
        return 1
    print("PASS: only active (non-suspended) intelligent devices produce a car record")
    return 0


def test_build_discovery_meters_intelligent_go_flag(my_predbat):
    """An Intelligent GO tariff code yields a meter whose tariff.flags contains intelligent_go."""
    api = _make_discovery_api(my_predbat, "meters-iog-flag")
    api.tariffs = {"import": {"tariffCode": "E-1R-INTELLI-VAR-24-10-29-A", "productCode": "INTELLI-VAR-24-10-29", "deviceID": "meter-1"}}

    report = api.build_discovery()

    flags = report["meters"][0].get("tariff", {}).get("flags", [])
    if "intelligent_go" not in flags:
        print(f"ERROR: expected 'intelligent_go' in tariff.flags, got {flags}")
        return 1
    print("PASS: an Intelligent GO tariff code yields tariff.flags containing intelligent_go")
    return 0


def test_build_discovery_cars_entity_map_matches_automatic_config(my_predbat):
    """The car record's entities point at exactly the entity names automatic_config() wires into apps.yaml for the same device."""
    api = _make_discovery_api(my_predbat, "cars-entity-map")
    device_id = "smart-charge-2001"
    api.intelligent_devices = {device_id: {"suspended": False}}
    _publish_car_entities(my_predbat, api, device_id)
    index_suffix = api.device_id_to_index_suffix(device_id)

    report = api.build_discovery()

    entities = report["cars"][0]["entities"]
    expected = {
        "octopus_intelligent_slot": api.get_entity_name("binary_sensor", "intelligent_dispatch", index=index_suffix),
        "octopus_intelligent_smart_control": api.get_entity_name("switch", "intelligent_smart_charge", index=index_suffix),
        "octopus_ready_time": api.get_entity_name("select", "intelligent_target_time", index=index_suffix),
        "octopus_charge_limit": api.get_entity_name("number", "intelligent_target_soc", index=index_suffix),
    }
    failed = 0
    for name, entity_id in expected.items():
        got = entities.get(name, {}).get("entity_id")
        if got != entity_id:
            print(f"ERROR: {name} entity_id mismatch: expected {entity_id}, got {got}")
            failed += 1
    if failed == 0:
        print("PASS: car entities match the same entity names automatic_config() wires into apps.yaml")
    return failed


def test_build_discovery_meters_direction_distinct(my_predbat):
    """An import and an export tariff yield two meter records with distinct direction."""
    api = _make_discovery_api(my_predbat, "meters-two-directions")
    api.tariffs = {
        "import": {"tariffCode": "E-1R-VAR-22-11-01-A", "productCode": "VAR-22-11-01", "deviceID": "meter-import"},
        "export": {"tariffCode": "E-1R-OUTGOING-VAR-22-11-01-A", "productCode": "OUTGOING-VAR-22-11-01", "deviceID": "meter-export"},
    }

    report = api.build_discovery()

    directions = {record["direction"] for record in report["meters"]}
    if len(report["meters"]) != 2 or directions != {"import", "export"}:
        print(f"ERROR: expected two meter records with distinct import/export directions, got {report['meters']}")
        return 1
    print("PASS: import and export tariffs yield two meter records with distinct direction")
    return 0


def test_build_discovery_meters_carry_their_own_direction_mpan(my_predbat):
    """
    Review round: each meter record carries ITS OWN agreement's MPAN, not the import one for both.

    self.mpan is set from the first active IMPORT meter's meterPoint only (async_find_tariffs), but
    export is a separate supply point with a different MPAN. Using self.mpan for both published the
    import MPAN as the export meter's identity AND gave the two records the same device_id, so a
    dump described one supply point where the account has two. async_find_tariffs() now records
    each agreement's own mpan per direction, which is what build_discovery() reads.
    """
    api = _make_discovery_api(my_predbat, "meters-own-mpan")
    api.mpan = "1111111111111"
    api.tariffs = {
        "import": {"tariffCode": "E-1R-VAR-22-11-01-A", "productCode": "VAR-22-11-01", "deviceID": "meter-import", "mpan": "1111111111111"},
        "export": {"tariffCode": "E-1R-OUTGOING-VAR-22-11-01-A", "productCode": "OUTGOING-VAR-22-11-01", "deviceID": "meter-export", "mpan": "2222222222222"},
    }

    report = api.build_discovery()

    by_direction = {record["direction"]: record for record in report["meters"]}
    failed = 0
    if by_direction["export"]["account_ids"]["mpan"] != "2222222222222":
        print("ERROR: the export meter must carry its own MPAN, got {}".format(by_direction["export"]["account_ids"]["mpan"]))
        failed += 1
    if by_direction["import"]["account_ids"]["mpan"] != "1111111111111":
        print("ERROR: the import meter must carry the import MPAN, got {}".format(by_direction["import"]["account_ids"]["mpan"]))
        failed += 1
    if by_direction["import"]["device_id"] == by_direction["export"]["device_id"]:
        print("ERROR: two supply points must not share one device_id, both are {}".format(by_direction["import"]["device_id"]))
        failed += 1

    # An export tariff whose agreement had no mpan must NOT fall back to the import one - an
    # unknown export supply point is reported as unknown, never as the import meter's identity.
    api.tariffs["export"].pop("mpan")
    export_record = {record["direction"]: record for record in api.build_discovery()["meters"]}["export"]
    if "mpan" in export_record.get("account_ids", {}):
        print("ERROR: an export agreement with no MPAN must not borrow the import one, got {}".format(export_record["account_ids"]))
        failed += 1
    if failed == 0:
        print("PASS: each meter record carries its own direction's MPAN and identity")
    return failed


async def test_find_tariffs_records_each_agreements_own_mpan(my_predbat):
    """
    Review round: async_find_tariffs() records the MPAN of the agreement it is reading, per direction.

    Import and export arrive as two separate electricityAgreements entries, each with its own
    meterPoint and MPAN. self.mpan keeps only the import one (first active import meter wins), so
    the per-direction value has to come off the agreement being processed.
    """
    fixed_time = datetime(2024, 3, 15, 14, 30, 0, tzinfo=timezone.utc)
    api = OctopusAPI(my_predbat, key="", account_id="", automatic=False)
    api.tariffs = {}
    api.account_data = {
        "account": {
            "electricityAgreements": [
                {
                    "meterPoint": {
                        "mpan": "1111111111111",
                        "meters": [{"activeFrom": "2024-01-01", "activeTo": None, "smartImportElectricityMeter": {"deviceId": "IMPORT-DEVICE-123"}}],
                        "agreements": [{"validFrom": "2024-01-01T00:00:00+00:00", "validTo": None, "tariff": {"tariffCode": "E-1R-AGILE-24-01-01-A", "productCode": "AGILE-24-01-01"}}],
                    }
                },
                {
                    "meterPoint": {
                        "mpan": "2222222222222",
                        "meters": [{"activeFrom": "2024-01-01", "activeTo": None, "smartExportElectricityMeter": {"deviceId": "EXPORT-DEVICE-456"}}],
                        "agreements": [{"validFrom": "2024-01-01T00:00:00+00:00", "validTo": None, "tariff": {"tariffCode": "E-1R-OUTGOING-24-01-01-A", "productCode": "OUTGOING-24-01-01"}}],
                    }
                },
            ],
            "gasAgreements": [],
        }
    }

    with patch.object(type(api), "now_utc_exact", new_callable=lambda: property(lambda self: fixed_time)):
        result = await api.async_find_tariffs()

    failed = 0
    if result.get("import", {}).get("mpan") != "1111111111111":
        print("ERROR: expected the import agreement's own MPAN, got {}".format(result.get("import", {}).get("mpan")))
        failed += 1
    if result.get("export", {}).get("mpan") != "2222222222222":
        print("ERROR: expected the export agreement's own MPAN, got {}".format(result.get("export", {}).get("mpan")))
        failed += 1
    if api.mpan != "1111111111111":
        print("ERROR: self.mpan must still be the import MPAN, got {}".format(api.mpan))
        failed += 1
    if failed == 0:
        print("PASS: each agreement's own MPAN is recorded per direction")
    return failed


def test_build_discovery_cars_entities_only_when_published(my_predbat):
    """
    A car's entities dict only lists what actually exists in the state store.

    Octopus publishes octopus_intelligent_slot/octopus_ready_time/octopus_charge_limit
    conditionally, never as a fixed set (see build_discovery()'s docstring) - the catalogue must
    never claim an entity exists that Home Assistant has never seen.
    """
    api = _make_discovery_api(my_predbat, "cars-entities-partial")
    device_id = "smart-charge-3001"
    api.intelligent_devices = {device_id: {"suspended": False}}
    index_suffix = api.device_id_to_index_suffix(device_id)
    # Only the dispatch slot sensor has been published so far - ready_time/charge_limit have not.
    my_predbat.set_state_wrapper(api.get_entity_name("binary_sensor", "intelligent_dispatch", index=index_suffix), "on")

    report = api.build_discovery()

    entities = report["cars"][0].get("entities", {})
    if set(entities) != {"octopus_intelligent_slot"}:
        print(f"ERROR: expected only octopus_intelligent_slot to be reported, got {list(entities)}")
        return 1
    print("PASS: build_discovery() reports only the car entities that actually exist in the state store")
    return 0


def test_discovery_report_not_advanced_while_car_entities_incomplete(my_predbat):
    """
    A report built before an active device's car entities exist is replaced once they appear.

    A report built one cycle too early (see build_discovery()'s ordering docstring) is still worth
    filing, but the catalogue must never be STUCK describing the incomplete car slot once Octopus
    goes on to publish the missing entities. refresh_discovery() compares the whole report, so the
    completed one differs and replaces it - and an unchanged cycle files nothing.
    """
    api = _make_discovery_api(my_predbat, "cars-incomplete-marker")
    device_id = "smart-charge-4001"
    api.intelligent_devices = {device_id: {"suspended": False}}
    reports = []
    api.report_discovery = lambda report: reports.append(report)

    api.refresh_discovery()

    failed = 0
    if reports and reports[0]["cars"][0].get("entities"):
        print(f"ERROR: the first report should carry no car entities - none are published yet, got {list(reports[0]['cars'][0]['entities'])}")
        failed += 1
    if len(reports) != 1:
        print(f"ERROR: expected exactly one report attempt, got {len(reports)}")
        failed += 1

    # Octopus has now published the device's entities - a later cycle's async_intelligent_update_sensor().
    _publish_car_entities(my_predbat, api, device_id)

    api.refresh_discovery()

    if api._discovery_report is None:
        print("ERROR: the marker should advance once the active device's car entities are complete")
        failed += 1
    if len(reports) != 2:
        print(f"ERROR: expected a second report attempt once entities were complete, got {len(reports)}")
        failed += 1
    elif len(reports[1]["cars"][0].get("entities", {})) != len(OCTOPUS_CAR_ENTITY_SPEC):
        print(f"ERROR: the replacement report should carry every car entity, got {list(reports[1]['cars'][0].get('entities', {}))}")
        failed += 1

    # An unchanged cycle must file nothing, or every install churns the catalogue every minute.
    api.refresh_discovery()
    if len(reports) != 2:
        print(f"ERROR: an unchanged cycle must not re-file the report, got {len(reports)}")
        failed += 1

    if failed == 0:
        print("PASS: a partial car report is replaced once the entities are published, then stops churning")
    return failed


def test_discovery_report_failure_contained_and_retried(my_predbat):
    """
    A bug in build_discovery() must not propagate out of refresh_discovery(), and the
    failed attempt is retried the next time it is called - not lost for the life of the process,
    even though "first" (the one-shot gate on the first of automatic_config()'s three call sites)
    never runs again once run() has returned True once.
    """
    api = _make_discovery_api(my_predbat, "discovery-failure-retry")
    api.tariffs = {"import": {"tariffCode": "E-1R-VAR-22-11-01-A", "productCode": "VAR-22-11-01", "deviceID": "meter-1"}}
    real_build_discovery = api.build_discovery
    api.build_discovery = MagicMock(side_effect=Exception("boom"))
    reports = []
    api.report_discovery = lambda report: reports.append(report)

    api.refresh_discovery()

    failed = 0
    if reports:
        print("ERROR: no report should have been recorded on the failing attempt")
        failed += 1
    if api._discovery_report is not None:
        print("ERROR: a failed report must not be marked as reported")
        failed += 1

    # The bug is fixed; calling it again - as the next automatic_config() call site would - retries and succeeds.
    api.build_discovery = real_build_discovery
    api.refresh_discovery()

    if len(reports) != 1:
        print(f"ERROR: the retried report should now succeed, got {len(reports)} reports")
        failed += 1
    if api._discovery_report is None:
        print("ERROR: the marker should advance once the retried report succeeds")
        failed += 1
    if failed == 0:
        print("PASS: a build_discovery() failure is contained and retried on the next call, not lost forever")
    return failed


def test_build_discovery_round_trips_through_coordinator_and_redaction(my_predbat):
    """
    Feed build_discovery()'s output through the real Coordinator.report()/assemble() and then
    through the real Redactor.

    This is the first discovery reporter carrying genuinely sensitive data (MPANs, account ids),
    so the check that matters most here is not just "nothing was silently dropped by validation"
    (the round-trip check that caught a real bug in each of the previous two reporters) but that
    the redacted catalogue never publishes a raw MPAN or account identifier in the clear, while the
    tariff and product codes - public Octopus product data, not customer data - DO survive.
    """
    from coordinator import Coordinator
    from mock_base import MockBase as SharedMockBase

    mpan = "1200023305967"
    account_id = "A-1234ABCD"
    api = _make_discovery_api(my_predbat, account_id)
    api.mpan = mpan
    api.tariffs = {
        "import": {
            "tariffCode": "E-1R-INTELLI-VAR-24-10-29-A",
            "productCode": "INTELLI-VAR-24-10-29",
            "deviceID": "meter-import",
            "standing": [{"value_inc_vat": 45.32, "valid_from": None, "valid_to": None}],
        },
        "export": {"tariffCode": "E-1R-AGILE-OUTGOING-19-05-13-A", "productCode": "AGILE-OUTGOING-19-05-13", "deviceID": "meter-export"},
    }
    device_id = "smart-charge-5001"
    api.intelligent_devices = {device_id: {"suspended": False, "vehicle_battery_size_in_kwh": 75.0, "charge_point_power_in_kw": 7.4}}
    _publish_car_entities(my_predbat, api, device_id)

    report = api.build_discovery()

    coordinator = Coordinator(SharedMockBase())
    coordinator.report("octopus", report)
    cleaned = coordinator.reports["octopus"]

    failed = 0

    def check(condition, message):
        """Record one failed assertion, printing its message, without aborting the remaining checks."""
        nonlocal failed
        if not condition:
            print("ERROR: " + message)
            failed += 1

    # Nothing intended for a typed container was silently dropped by validation.
    import_record = next(r for r in cleaned["meters"] if r["direction"] == "import")
    check(import_record.get("account_ids", {}).get("mpan") == mpan, "mpan dropped or altered by validation: {}".format(import_record.get("account_ids")))
    check(import_record.get("account_ids", {}).get("account") == account_id, "account dropped or altered by validation: {}".format(import_record.get("account_ids")))
    check(import_record.get("tariff", {}).get("info", {}).get("tariff_code") == "E-1R-INTELLI-VAR-24-10-29-A", "tariff_code dropped by validation: {}".format(import_record.get("tariff")))
    check(import_record.get("tariff", {}).get("info", {}).get("product_code") == "INTELLI-VAR-24-10-29", "product_code dropped by validation: {}".format(import_record.get("tariff")))
    check("intelligent_go" in import_record.get("tariff", {}).get("flags", []), "intelligent_go flag dropped by validation: {}".format(import_record.get("tariff")))
    check(import_record.get("ratings", {}).get("standing_charge_p") == 45.32, "standing_charge_p dropped or altered by validation: {}".format(import_record.get("ratings")))
    export_record = next(r for r in cleaned["meters"] if r["direction"] == "export")
    check("agile" in export_record.get("tariff", {}).get("flags", []), "agile flag dropped by validation: {}".format(export_record.get("tariff")))
    car_record = cleaned["cars"][0]
    check(len(car_record.get("entities", {})) == len(OCTOPUS_CAR_ENTITY_SPEC), "not every car entity survived validation: {}".format(car_record.get("entities")))
    check(car_record.get("ratings", {}).get("vehicle_battery_kwh") == 75.0, "vehicle battery size dropped or altered by validation: {}".format(car_record.get("ratings")))
    check(car_record.get("ratings", {}).get("charge_point_power_kw") == 7.4, "charge point power dropped or altered by validation: {}".format(car_record.get("ratings")))

    coordinator.assemble()
    catalogue_text = str(coordinator.catalogue())

    # Identifiers are not secret (maintainer decision, 2 Nov 2026): the MPAN, the account id and the car
    # entity ids get_entity_name() folds the account id into (lower-cased, "-" swapped for "_") all reach
    # the published catalogue unchanged, so a reader can re-bind configuration from them
    check(mpan in catalogue_text, "the MPAN is an identifier and must stay readable in the published catalogue")
    check(account_id in catalogue_text, "the account id is an identifier and must stay readable in the published catalogue")
    check(account_id.lower().replace("-", "_") in catalogue_text, "the car entity ids embedding the account id must reach the published catalogue unchanged")
    check("E-1R-INTELLI-VAR-24-10-29-A" in catalogue_text, "the tariff code should survive in the clear, but is missing from the redacted catalogue")
    check("INTELLI-VAR-24-10-29" in catalogue_text, "the product code should survive in the clear, but is missing from the redacted catalogue")

    if failed == 0:
        print("PASS: build_discovery() round-trips through the real Coordinator and Redactor - MPAN, account id, entity ids and tariff/product codes all readable")
    return failed


def test_build_discovery_car_uuid_device_id_published_readable(my_predbat):
    """A UUID-shaped Intelligent device id is an identifier, and identifiers are not secret (maintainer
    decision, 2 Nov 2026): the car record carries it in its device_id and in account_ids, and the
    published catalogue keeps both readable - nothing tokenises it."""
    api = _make_discovery_api(my_predbat, "cars-uuid-device-id")
    device_id = "0a1b2c3d-4e5f-6071-8293-a4b5c6d7e8f9"
    api.intelligent_devices = {device_id: {"suspended": False}}

    report = api.build_discovery()
    car_record = report["cars"][0]
    assert car_record["device_id"] == "octopus:{}".format(device_id)
    assert car_record.get("account_ids", {}).get("intelligent_device_id") == device_id, car_record

    from coordinator import Coordinator
    from mock_base import MockBase as SharedMockBase

    coordinator = Coordinator(SharedMockBase())
    coordinator.report("octopus", report)
    published = coordinator.catalogue()["cars"][0]

    assert published["device_id"] == "octopus:{}".format(device_id), published
    assert published["account_ids"]["intelligent_device_id"] == device_id, published
    print("PASS: a UUID-shaped Intelligent device id is published readable")
    return 0


def _programmes_api(my_predbat, account_id):
    """An Octopus component with an import meter, its session entities published in my_predbat's state store."""
    api = _make_discovery_api(my_predbat, account_id)
    api.mpan = "1300000000001"
    api.tariffs = {"import": {"tariffCode": "E-1R-VAR-22-11-01-A", "productCode": "VAR-22-11-01", "deviceID": "meter-import", "mpan": "1300000000001"}}
    for domain, suffix in (("binary_sensor", "saving_session"), ("select", "saving_session_join"), ("sensor", "free_electricity")):
        my_predbat.set_state_wrapper(api.get_entity_name(domain, suffix), "off")
    return api


def _programme(report, kind):
    """The programme record of this kind in a report, or None."""
    return next((record for record in report.get("programmes", []) if record.get("kind") == kind), None)


def test_build_discovery_saving_session_programme(my_predbat):
    """An account that has joined the Saving Sessions campaign is a saving_session programme on its import meter."""
    api = _programmes_api(my_predbat, "A-SAVE0001")
    api.saving_sessions = {"account": {"hasJoinedCampaign": True, "joinedEvents": []}}
    programme = _programme(api.build_discovery(), "saving_session")
    expected = {
        "device_id": "octopus:saving_session:A-SAVE0001",
        "kind": "saving_session",
        "meter": "octopus:1300000000001",
        "account_ids": {"account": "A-SAVE0001"},
        "effects": ["rate_override"],
        "entities": {
            "octopus_saving_session": {"entity_id": api.get_entity_name("binary_sensor", "saving_session"), "domain": "binary_sensor", "access": "r"},
            "octopus_saving_session_join": {"entity_id": api.get_entity_name("select", "saving_session_join"), "domain": "select", "access": "rw"},
        },
    }
    if programme != expected:
        print(f"ERROR: expected {expected}, got {programme}")
        return 1
    print("PASS: a joined Saving Sessions campaign is a saving_session programme")
    return 0


def test_build_discovery_no_saving_programme_until_joined(my_predbat):
    """No Saving Sessions data, or a campaign not joined, gives no saving_session programme."""
    api = _programmes_api(my_predbat, "A-SAVE0002")
    for sessions in ({}, {"account": {"hasJoinedCampaign": False}}):
        api.saving_sessions = sessions
        if _programme(api.build_discovery(), "saving_session") is not None:
            print(f"ERROR: expected no saving_session programme for {sessions}")
            return 1
    print("PASS: no saving_session programme until the campaign is joined")
    return 0


def test_build_discovery_free_electricity_programme_once_events_seen(my_predbat):
    """Free Electricity has no enrolment flag: the programme appears once the account has had a session, and stays after it ends."""
    api = _programmes_api(my_predbat, "A-FREE0001")
    if _programme(api.build_discovery(), "free_electricity") is not None:
        print("ERROR: no Free Electricity session has been seen, so there should be no programme yet")
        return 1
    answers = {"free": {"customerFlexibilityCampaignEvents": {"edges": [{"node": {"code": "FREE-1", "startAt": "2026-11-02T12:00:00+00:00", "endAt": "2026-11-02T13:00:00+00:00"}}]}}}

    async def query(query, context, **kwargs):
        """Answer the flexibility queries: no saving events, the free electricity events in answers."""
        if context == "get-flexibility-free-electricity":
            return answers["free"]
        return None

    api.async_graphql_query = AsyncMock(side_effect=query)
    api.async_get_saving_sessions = AsyncMock(return_value={})
    asyncio.run(api.async_get_flexibility_events("A-FREE0001"))
    programme = _programme(api.build_discovery(), "free_electricity")
    expected = {
        "device_id": "octopus:free_electricity:A-FREE0001",
        "kind": "free_electricity",
        "meter": "octopus:1300000000001",
        "account_ids": {"account": "A-FREE0001"},
        "effects": ["rate_override"],
        "entities": {"octopus_free_electricity": {"entity_id": api.get_entity_name("sensor", "free_electricity"), "domain": "sensor", "access": "r"}},
    }
    if programme != expected:
        print(f"ERROR: expected {expected}, got {programme}")
        return 1
    answers["free"] = {"customerFlexibilityCampaignEvents": {"edges": []}}
    asyncio.run(api.async_get_flexibility_events("A-FREE0001"))
    if _programme(api.build_discovery(), "free_electricity") is None:
        print("ERROR: the programme should stay once a session has been seen, after the events clear")
        return 1
    print("PASS: a Free Electricity programme appears once a session is seen, and stays")
    return 0


def test_build_discovery_programmes_round_trip(my_predbat):
    """Through the real Coordinator: both programmes survive validation, each linked to the import meter's device_id."""
    from coordinator import Coordinator
    from mock_base import MockBase as SharedMockBase

    api = _programmes_api(my_predbat, "A-BOTH0001")
    api.saving_sessions = {"account": {"hasJoinedCampaign": True}}
    api.free_electricity_seen = True
    logs = []
    coordinator = Coordinator(SharedMockBase())
    coordinator.log = logs.append
    coordinator.report("octopus", api.build_discovery())
    catalogue = coordinator.catalogue()
    warnings = [line for line in logs if line.startswith("Warn")]
    meter_id = next(record for record in catalogue["meters"] if record["direction"] == "import")["device_id"]
    kinds = sorted(record["kind"] for record in catalogue["programmes"])
    if warnings or kinds != ["free_electricity", "saving_session"] or any(record["meter"] != meter_id for record in catalogue["programmes"]):
        print(f"ERROR: warnings {warnings}, kinds {kinds}, programmes {catalogue['programmes']}, import meter {meter_id}")
        return 1
    print("PASS: both programmes round-trip, linked to the import meter")
    return 0


def _stub_run_dependencies(api):
    """
    Replace every network-facing async call OctopusAPI.run() makes with a harmless no-op.

    Lets a test drive a real run() cycle - exercising the actual gating/ordering the Finding 2 fix
    relies on, not just calling refresh_discovery() directly - without touching the network
    or overwriting the tariffs/intelligent_devices state the test set up directly.
    automatic_config(), build_discovery(), report_discovery() and refresh_discovery() are
    deliberately left real (or individually overridden by the caller), since exercising those is
    the whole point of the tests that use this.
    """

    async def _async_none(*args, **kwargs):
        """Stand in for an async call whose real return value these tests do not depend on."""
        return None

    async def _async_false(*args, **kwargs):
        """Stand in for an async call whose real return value these tests do not depend on."""
        return False

    api.load_octopus_cache = _async_none
    api.process_commands = _async_false
    api.async_get_account = _async_false
    api.async_find_tariffs = _async_none
    api.async_get_flexibility_events = _async_none
    api.get_saving_session_data = lambda: None
    api.fetch_tariffs = _async_none
    api.async_update_intelligent_devices = _async_none
    api.async_intelligent_update_sensor = _async_none
    api.save_octopus_cache = _async_none


def test_car_slots_rewired_when_owner_changes(my_predbat):
    """
    Issue #5402: the Ohme component claims the car slots when it takes the Intelligent slots itself,
    and gives the claim up again once it finds Octopus Intelligent is driving the car and not the
    charger. The device set has not moved when that happens, so run() has to re-wire the slots on the
    change of owner alone - otherwise they are left pointing at nothing until the next restart.
    """
    print("\n**** Running Octopus car slot owner change test ****")
    failed = 0
    original_args = dict(my_predbat.args)
    original_owner = getattr(my_predbat, "car_slot_owner", None)

    api = _make_discovery_api(my_predbat, "owner-change")
    device_id = "smart-flex-vehicle-7001"
    api.intelligent_devices = {device_id: {"suspended": False, "is_charger": False, "provider": "BMW"}}
    api.tariffs = {"import": {"tariffCode": "E-1R-INTELLI-VAR-22-10-14-A", "productCode": "INTELLI-VAR-22-10-14", "deviceID": "meter-1"}}
    _publish_car_entities(my_predbat, api, device_id)
    _stub_run_dependencies(api)
    api.report_discovery = lambda report: None
    own_entity = api.get_entity_name("binary_sensor", "intelligent_dispatch", index=api.device_id_to_index_suffix(device_id))

    # Ohme holds the car slots on the first cycle. The claim covers the ready time and charge limit:
    # the dispatch sensor is still wired, as the record of the completed dispatches (#5413)
    my_predbat.car_slot_owner = "ohme"
    my_predbat.args["octopus_intelligent_slot"] = "binary_sensor.predbat_ohme_slot_active"
    my_predbat.args["octopus_ready_time"] = "select.predbat_ohme_target_time"
    my_predbat.args["octopus_charge_limit"] = "number.predbat_ohme_target_percent"
    asyncio.run(api.run(seconds=0, first=True))
    if my_predbat.args.get("octopus_intelligent_slot") != [own_entity]:
        print(f"ERROR: expected the dispatch sensor wired while claimed, got {my_predbat.args.get('octopus_intelligent_slot')}")
        failed += 1
    if my_predbat.args.get("octopus_ready_time") != "select.predbat_ohme_target_time" or my_predbat.args.get("octopus_charge_limit") != "number.predbat_ohme_target_percent":
        print(f"ERROR: expected the Ohme ready time and charge limit left alone while claimed, got {my_predbat.args.get('octopus_ready_time')} {my_predbat.args.get('octopus_charge_limit')}")
        failed += 1

    # Ohme lets go and clears its wiring. Nothing about the devices has changed...
    my_predbat.car_slot_owner = None
    my_predbat.args["octopus_intelligent_slot"] = []
    # ...and a cycle that does not refresh the sensors does not wire entities it may not have published
    asyncio.run(api.run(seconds=60, first=False))
    if my_predbat.args.get("octopus_intelligent_slot") != []:
        print(f"ERROR: expected no re-wire off a sensor refresh, got {my_predbat.args.get('octopus_intelligent_slot')}")
        failed += 1
    # The next sensor refresh wires the car's own dispatch entity
    api.sensor_updated_at = None
    asyncio.run(api.run(seconds=120, first=False))
    if my_predbat.args.get("octopus_intelligent_slot") != [own_entity]:
        print(f"ERROR: expected the car slots wired to {own_entity} once released, got {my_predbat.args.get('octopus_intelligent_slot')}")
        failed += 1

    # And with the owner settled it is not done again: the user's later change is left alone
    my_predbat.args["octopus_intelligent_slot"] = ["binary_sensor.set_by_hand"]
    api.sensor_updated_at = None
    asyncio.run(api.run(seconds=240, first=False))
    if my_predbat.args.get("octopus_intelligent_slot") != ["binary_sensor.set_by_hand"]:
        print(f"ERROR: expected no repeat re-wire with the owner unchanged, got {my_predbat.args.get('octopus_intelligent_slot')}")
        failed += 1

    my_predbat.args = original_args
    my_predbat.car_slot_owner = original_owner
    if failed == 0:
        print("PASS: the car slots were re-wired when their owner changed")
    return failed


def test_car_slots_not_taken_without_a_device_to_wire(my_predbat):
    """
    PR #5405 review: the Ohme component also gives up its claim on the car slots when there are no
    dispatches to be had from anyone - the Intelligent device suspended, or the tariff no longer
    Intelligent - and then wires them to the charger's own schedule. The Octopus component must
    not clear or overwrite that: it has nothing to wire them to. It still clears wiring of its own
    when its last device goes (issue #4648).
    """
    print("\n**** Running Octopus car slots left alone test ****")
    failed = 0
    original_args = dict(my_predbat.args)
    original_owner = getattr(my_predbat, "car_slot_owner", None)
    ohme_entity = "binary_sensor.predbat_ohme_slot_active"
    iog_tariff = {"import": {"tariffCode": "E-1R-INTELLI-VAR-22-10-14-A", "productCode": "INTELLI-VAR-22-10-14", "deviceID": "meter-1"}}
    cosy_tariff = {"import": {"tariffCode": "E-1R-COSY-22-12-08-A", "productCode": "COSY-22-12-08", "deviceID": "meter-1"}}
    device_id = "smart-flex-charger-8001"

    def make_api(account_id, tariffs, suspended):
        """An OctopusAPI with one Ohme Intelligent device, started while the Ohme component holds the car slots"""
        api = _make_discovery_api(my_predbat, account_id)
        api.intelligent_devices = {device_id: {"suspended": suspended, "is_charger": True, "provider": "Ohme"}}
        api.tariffs = tariffs
        _publish_car_entities(my_predbat, api, device_id)
        _stub_run_dependencies(api)
        api.report_discovery = lambda report: None
        my_predbat.car_slot_owner = "ohme"
        my_predbat.args["octopus_intelligent_slot"] = ohme_entity
        asyncio.run(api.run(seconds=0, first=True))
        return api

    def release_and_run(api, cycles=2):
        """The Ohme component lets go, taking the slots for its own schedule, then sensor refreshes follow"""
        my_predbat.car_slot_owner = None
        my_predbat.args["octopus_intelligent_slot"] = ohme_entity
        for cycle in range(cycles):
            api.sensor_updated_at = None
            asyncio.run(api.run(seconds=120 * (cycle + 1), first=False))

    # The Ohme is suspended in the Octopus app: Ohme releases the slots and uses its own schedule.
    # Two refreshes, as the owner and the device set are noticed one at a time
    api = make_api("left-alone-suspended", iog_tariff, suspended=False)
    api.intelligent_devices[device_id]["suspended"] = True
    release_and_run(api)
    if my_predbat.args.get("octopus_intelligent_slot") != ohme_entity:
        print(f"ERROR: expected the Ohme schedule wiring kept with every device suspended, got {my_predbat.args.get('octopus_intelligent_slot')}")
        failed += 1

    # Off the Intelligent tariff: the device is still cached as live, as it is not refreshed off
    # Intelligent, but its dispatch entities are stale and must not replace the Ohme schedule
    api = make_api("left-alone-tariff", iog_tariff, suspended=False)
    api.tariffs = cosy_tariff
    release_and_run(api)
    if my_predbat.args.get("octopus_intelligent_slot") != ohme_entity:
        print(f"ERROR: expected the Ohme schedule wiring kept off an Intelligent tariff, got {my_predbat.args.get('octopus_intelligent_slot')}")
        failed += 1

    # Started with only a suspended device and someone else's wiring in place: not cleared either
    api = make_api("left-alone-start", iog_tariff, suspended=True)
    release_and_run(api, cycles=1)
    my_predbat.args["octopus_intelligent_slot"] = ohme_entity
    api.automatic_config(api.tariffs)
    if my_predbat.args.get("octopus_intelligent_slot") != ohme_entity:
        print(f"ERROR: expected wiring that is not Octopus's own left alone, got {my_predbat.args.get('octopus_intelligent_slot')}")
        failed += 1

    # Wiring Octopus made itself is still cleared when its last device is suspended (#4648)
    my_predbat.car_slot_owner = None
    my_predbat.args["octopus_intelligent_slot"] = []
    api = _make_discovery_api(my_predbat, "left-alone-own")
    api.intelligent_devices = {device_id: {"suspended": False, "is_charger": True, "provider": "Ohme"}}
    api.tariffs = iog_tariff
    _publish_car_entities(my_predbat, api, device_id)
    _stub_run_dependencies(api)
    api.report_discovery = lambda report: None
    asyncio.run(api.run(seconds=0, first=True))
    own_entity = api.get_entity_name("binary_sensor", "intelligent_dispatch", index=api.device_id_to_index_suffix(device_id))
    if my_predbat.args.get("octopus_intelligent_slot") != [own_entity]:
        print(f"ERROR: expected Octopus to wire its own device, got {my_predbat.args.get('octopus_intelligent_slot')}")
        failed += 1
    api.intelligent_devices[device_id]["suspended"] = True
    api.sensor_updated_at = None
    asyncio.run(api.run(seconds=120, first=False))
    if my_predbat.args.get("octopus_intelligent_slot") != []:
        print(f"ERROR: expected Octopus's own wiring cleared once its device is suspended, got {my_predbat.args.get('octopus_intelligent_slot')}")
        failed += 1

    my_predbat.args = original_args
    my_predbat.car_slot_owner = original_owner
    if failed == 0:
        print("PASS: the car slots were left alone with no device to wire them to")
    return failed


def test_discovery_report_retried_via_unconditional_run_call_after_first_cycle_failure(my_predbat):
    """
    Task 7 review, Finding 2: a build_discovery() failure on the very first run() cycle is retried
    on a later, unchanging cycle - not lost for the life of the process.

    Reproduces the reviewer's "stable installation" scenario: one unchanging active device, one
    unchanging tariff, self.automatic left True. automatic_config() is stubbed to a no-op that only
    mirrors its one relevant side effect (settling self.intelligent_config_devices to the active
    device set, exactly as the real method does at its own end) - not because exercising the real
    automatic_config() would be wrong, but because it also calls set_arg() against global,
    non-account-scoped apps.yaml keys (octopus_saving_session_join and friends) that would leak
    into and corrupt whichever OTHER test in the suite runs next against the same shared
    my_predbat fixture; that side effect is irrelevant to what this test is proving. With
    self.intelligent_config_devices settled and self.sensor_updated_at genuinely advanced by the
    first cycle, NONE of automatic_config()'s own three call sites (see run()'s comment) fire again
    on the second cycle: "first" is only ever true once, the device set has not changed, and
    async_find_tariffs() is stubbed to a no-op so its own internal call site cannot fire either.
    Only run()'s unconditional call, added outside "if self.automatic:" at the end of the method,
    can retry this.
    """
    api = _make_discovery_api(my_predbat, "discovery-run-retry")
    device_id = "smart-charge-6001"
    api.intelligent_devices = {device_id: {"suspended": False}}
    api.tariffs = {"import": {"tariffCode": "E-1R-VAR-22-11-01-A", "productCode": "VAR-22-11-01", "deviceID": "meter-1"}}
    _publish_car_entities(my_predbat, api, device_id)
    _stub_run_dependencies(api)
    api.automatic_config = lambda tariffs: setattr(api, "intelligent_config_devices", api.get_active_intelligent_device_ids())

    real_build_discovery = api.build_discovery
    api.build_discovery = MagicMock(side_effect=Exception("boom"))
    reports = []
    api.report_discovery = lambda report: reports.append(report)

    result1 = asyncio.run(api.run(seconds=0, first=True))

    failed = 0
    if result1 is not True:
        print("ERROR: run() should still succeed on a cycle where only the discovery report fails")
        failed += 1
    if reports:
        print(f"ERROR: no report should have succeeded on the failing first cycle, got {len(reports)}")
        failed += 1
    if api._discovery_report is not None:
        print("ERROR: a failed report must not be marked as reported")
        failed += 1

    # The bug is fixed. The second cycle is not "first", the device set and tariff are unchanged,
    # and sensor_due will be False (sensor_updated_at was just stamped, seconds ago) - so every
    # automatic_config()-adjacent call site is unreachable here. Only the unconditional call retries.
    api.build_discovery = real_build_discovery
    result2 = asyncio.run(api.run(seconds=600, first=False))

    if result2 is not True:
        print("ERROR: run() should succeed on the retried cycle")
        failed += 1
    if len(reports) != 1:
        print(f"ERROR: expected exactly one successful report after the retry, got {len(reports)}")
        failed += 1
    if api._discovery_report is None:
        print("ERROR: the marker should have advanced once the retried report succeeded")
        failed += 1
    if failed == 0:
        print("PASS: a first-cycle build_discovery() failure is retried on a later, unchanging cycle via run()'s unconditional call")
    return failed


def test_discovery_report_produced_when_automatic_is_false(my_predbat):
    """
    Task 7 review, Finding 2: an installation running octopus_automatic: false - precisely the
    manually-configured installation the catalogue most wants to describe - still gets a discovery
    report, even though every automatic_config() call site (and therefore its own adjacent
    refresh_discovery() call) is gated on self.automatic and so never runs at all.
    self.tariffs/self.mpan/the intelligent-device data/the published entities are all populated
    regardless of that flag - self.automatic is referenced nowhere else in this file.
    """
    api = _make_discovery_api(my_predbat, "discovery-automatic-false", automatic=False)
    device_id = "smart-charge-6002"
    api.intelligent_devices = {device_id: {"suspended": False}}
    api.tariffs = {"import": {"tariffCode": "E-1R-VAR-22-11-01-A", "productCode": "VAR-22-11-01", "deviceID": "meter-1"}}
    _publish_car_entities(my_predbat, api, device_id)
    _stub_run_dependencies(api)
    automatic_config_calls = []
    api.automatic_config = lambda tariffs: automatic_config_calls.append(tariffs)
    reports = []
    api.report_discovery = lambda report: reports.append(report)

    result = asyncio.run(api.run(seconds=0, first=True))

    failed = 0
    if result is not True:
        print("ERROR: run() should succeed")
        failed += 1
    if automatic_config_calls:
        print("ERROR: automatic_config() must not run when self.automatic is False")
        failed += 1
    if len(reports) != 1:
        print(f"ERROR: expected exactly one discovery report even with automatic=False, got {len(reports)}")
        failed += 1
    elif reports[0].get("automatic") is not False:
        print(f"ERROR: the report should record automatic=False, got {reports[0].get('automatic')}")
        failed += 1
    if api._discovery_report is None:
        print("ERROR: the marker should have advanced once the report succeeded")
        failed += 1
    if failed == 0:
        print("PASS: run() reports to the discovery catalogue even when self.automatic is False")
    return failed


def test_catalogue_value_picks_between_conflicting_entries(my_predbat):
    """
    catalogue_value() returns a make and model's value as a float, and lets the caller choose when the
    catalogue's matching entries disagree.

    The Octopus catalogue lists some makes and models more than once with different values - myenergi's
    "zappi (all models)" at both 7.400 and 22.000 kW - and the device record only gives the make and model
    to match on (issue #5438). Taking the last match planned a 7.4 kW zappi at 22 kW. The values arrive
    from GraphQL as strings; missing, non-numeric, non-finite and non-positive ones are ignored.
    """
    print("\n*** Test: catalogue_value() picks deliberately between conflicting catalogue entries ***")
    from octopus import catalogue_value

    chargers = [
        {"make": "Myenergi", "models": [{"model": "zappi (all models)", "powerInKw": "7.400"}, {"model": "zappi (all models)", "powerInKw": "22.000"}]},
        {"make": "Wallbox", "models": [{"model": "Pulsar", "powerInKw": "7.400"}, {"model": "Pulsar Plus", "powerInKw": "11.000"}]},
        # The same make listed twice, agreeing on the model's value
        {"make": "Andersen", "models": [{"model": "A2", "powerInKw": "7.000"}]},
        {"make": "Andersen", "models": [{"model": "A2", "powerInKw": "7.0"}, {"model": "A3", "powerInKw": "not a number"}, {"model": "A3", "powerInKw": None}]},
        # Unusable figures alongside a real one, which is the only one kept
        {"make": "Sample", "models": [{"model": "One", "powerInKw": v} for v in ("nan", "inf", "-7.4", "0", "7.400")] + [{"model": "One"}]},
        {"make": "Ohme", "models": None},
    ]
    cases = [
        ("ambiguous match, lowest", "Myenergi", "zappi (all models)", min, (7.4, [7.4, 22.0])),
        ("ambiguous match, highest", "Myenergi", "zappi (all models)", max, (22.0, [7.4, 22.0])),
        ("unique match, string converted", "Wallbox", "Pulsar", min, (7.4, [7.4])),
        ("duplicates that agree", "Andersen", "A2", max, (7.0, [7.0])),
        ("non-numeric and null values ignored", "Andersen", "A3", min, (None, [])),
        ("non-finite, negative, zero and missing values ignored", "Sample", "One", max, (7.4, [7.4])),
        ("no such model", "Wallbox", "Commander", min, (None, [])),
        ("no such make", "Unlisted", "Pulsar", min, (None, [])),
        ("make with no models", "Ohme", "Home Pro", min, (None, [])),
    ]
    failed = 0
    for name, make, model, pick, expected in cases:
        got = catalogue_value(chargers, make, model, "powerInKw", pick)
        if got != expected or (got[0] is not None and type(got[0]) is not float):
            print(f"ERROR: {name}: catalogue_value({make!r}, {model!r}, {pick.__name__}) = {got}, expected {expected}")
            failed += 1
    if catalogue_value(None, "Myenergi", "zappi (all models)", "powerInKw", min) != (None, []):
        print("ERROR: a missing catalogue list should give no value")
        failed += 1
    if not failed:
        print("PASS: catalogue_value() converts to float, ignores unusable values and lets the caller pick between conflicting ones")
    return failed


AMBIGUOUS_CATALOGUE = {
    "chargePointVariants": [
        {"make": "Myenergi", "models": [{"model": "zappi (all models)", "powerInKw": "7.400"}, {"model": "zappi (all models)", "powerInKw": "22.000"}]},
        {"make": "Wallbox", "models": [{"model": "Pulsar", "powerInKw": "7.400"}]},
        # Listed in the opposite order to the zappi, so neither first- nor last-match-wins gets every answer right
        {"make": "Andersen", "models": [{"model": "A2", "powerInKw": "22.000"}, {"model": "A2", "powerInKw": "7.000"}]},
    ],
    "electricVehicles": [
        {"make": "Kia", "models": [{"model": "EV6 GT", "batterySize": "74.00"}, {"model": "EV6 GT", "batterySize": "80.00"}, {"model": "EV6 GT", "batterySize": "77.40"}]},
        {"make": "Tesla", "models": [{"model": "Model 3", "batterySize": "75.00"}]},
    ],
}

AMBIGUOUS_CATALOGUE_DEVICES = [
    ("zappi", "SmartFlexChargePoint", "Myenergi", "zappi (all models)"),
    ("pulsar", "SmartFlexChargePoint", "Wallbox", "Pulsar"),
    ("andersen", "SmartFlexChargePoint", "Andersen", "A2"),
    ("ev6", "SmartFlexVehicle", "Kia", "EV6 GT"),
    ("model3", "SmartFlexVehicle", "Tesla", "Model 3"),
]


def _make_catalogue_api(my_predbat, account_id, devices):
    """
    An OctopusAPI whose GraphQL queries return the given LIVE devices (with no dispatches) and AMBIGUOUS_CATALOGUE,
    and whose log lines are collected in api.logged rather than printed.
    """
    device_data = {"devices": [{"deviceType": "ELECTRIC_VEHICLES", "status": {"current": "LIVE"}, "__typename": typename, "make": make, "model": model, "id": device_id} for device_id, typename, make, model in devices]}
    settings_data = {"devices": [{"id": device_id, "status": {"isSuspended": False}, "chargingPreferences": {}} for device_id, _, _, _ in devices]}

    async def mock_query(query, context, ignore_errors=False, returns_data=True):
        """Answer the device and settings queries; dispatches come back empty."""
        if "get-intelligent-devices" in context:
            return device_data
        if "get-intelligent-settings" in context:
            return settings_data
        if "get-intelligent-dispatches" in context:
            return {"flexPlannedDispatches": [], "completedDispatches": []}
        return None

    api = _make_discovery_api(my_predbat, account_id, automatic=False)
    api.get_intelligent_completed_dispatches = MagicMock(return_value=[])
    api.async_graphql_query = AsyncMock(side_effect=mock_query)
    api.async_get_vehicle_catalogue = AsyncMock(return_value=AMBIGUOUS_CATALOGUE)
    api.logged = []
    api.log = lambda message: api.logged.append(message)
    return api


async def test_intelligent_devices_ambiguous_catalogue(my_predbat):
    """
    A device whose make and model the catalogue gives conflicting values for gets the lowest charge point
    power or the largest battery size, with one warning however many polls; every value arrives as a number,
    which survives the coordinator's typed ratings container (before, the raw "22.000" string was dropped with
    "value does not fit the container's type").
    """
    from coordinator import Coordinator
    from mock_base import MockBase as SharedMockBase

    print("\n*** Test: an ambiguous catalogue entry gives the lowest power or largest battery, as a number ***")
    api = _make_catalogue_api(my_predbat, "ambiguous-catalogue", AMBIGUOUS_CATALOGUE_DEVICES)

    failed = 0

    def check(condition, message):
        """Record one failed assertion, printing its message, without aborting the remaining checks."""
        nonlocal failed
        if not condition:
            print("ERROR: " + message)
            failed += 1

    result = await api.async_get_intelligent_devices("ambiguous-catalogue", "zappi")
    result = await api.async_get_intelligent_devices("ambiguous-catalogue", "zappi")

    expected = {
        "zappi": ("charge_point_power_in_kw", 7.4),
        "pulsar": ("charge_point_power_in_kw", 7.4),
        "andersen": ("charge_point_power_in_kw", 7.0),
        "ev6": ("vehicle_battery_size_in_kwh", 80.0),
        "model3": ("vehicle_battery_size_in_kwh", 75.0),
    }
    for device_id, (field, value) in expected.items():
        got = result.get(device_id, {}).get(field, "missing")
        check(got == value and type(got) is float, "{} {} should be {!r}, got {!r}".format(device_id, field, value, got))

    warnings = [message for message in api.logged if "catalogue lists" in message]
    # One per ambiguous make and model - the two chargers share a message but not a make and model
    check(len(warnings) == 3, "expected one warning each for the zappi, the Andersen and the EV6 over two polls, got {}".format(warnings))
    check(any("Andersen 'A2'" in message and "the lowest, 7 kW" in message for message in warnings), "expected a warning for the Andersen A2 using 7 kW, got {}".format(warnings))
    zappi_warning = next((message for message in warnings if "zappi" in message), "")
    check(
        zappi_warning.startswith("Warn:") and "(7.4, 22 kW)" in zappi_warning and "the lowest, 7.4 kW" in zappi_warning and "input_number.predbat_car_charging_rate" in zappi_warning,
        "the zappi warning should list both powers, the one used and the setting to change: {!r}".format(zappi_warning),
    )
    # The setting is named with the entity prefix in use, which apps.yaml can change from "predbat"
    custom = _make_catalogue_api(my_predbat, "ambiguous-catalogue-prefix", [])
    custom.prefix = "house2"
    custom.log_catalogue_ambiguity(CATALOGUE_AMBIGUOUS_CHARGER, "Myenergi", "zappi (all models)", [7.4, 22.0], 7.4, "kW")
    check(
        len(custom.logged) == 1 and "input_number.house2_car_charging_rate" in custom.logged[0] and "predbat_car_charging_rate" not in custom.logged[0],
        "with prefix house2 the warning should name input_number.house2_car_charging_rate: {}".format(custom.logged),
    )
    ev6_warning = next((message for message in warnings if "EV6" in message), "")
    check(
        ev6_warning.startswith("Warn:") and "(74, 77.4, 80 kWh)" in ev6_warning and "the largest, 80 kWh" in ev6_warning and "car_charging_battery_size" in ev6_warning,
        "the EV6 warning should list all three sizes, the one used, and say car_charging_battery_size can't change it: {!r}".format(ev6_warning),
    )

    # Every value reaches the coordinator's ratings as a number, so none is dropped
    api.intelligent_devices = result
    for device_id in expected:
        _publish_car_entities(my_predbat, api, device_id)
    coordinator = Coordinator(SharedMockBase())
    coordinator.report("octopus", api.build_discovery())
    ratings = {record["device_id"]: record.get("ratings", {}) for record in coordinator.reports["octopus"]["cars"]}
    check(set(ratings) == {"octopus:" + device_id for device_id in expected}, "expected a car record for each device, got {}".format(sorted(ratings)))
    for device_id, rating, value in (("zappi", "charge_point_power_kw", 7.4), ("pulsar", "charge_point_power_kw", 7.4), ("andersen", "charge_point_power_kw", 7.0), ("ev6", "vehicle_battery_kwh", 80.0), ("model3", "vehicle_battery_kwh", 75.0)):
        got = ratings.get("octopus:" + device_id, {}).get(rating)
        check(got == value, "{}'s {} should survive the coordinator as {}, ratings {}".format(device_id, rating, value, ratings.get("octopus:" + device_id)))

    if not failed:
        print("PASS: ambiguous catalogue entries give the lowest power or largest battery, warned about once; all values are numbers")
    return failed


def test_ambiguous_charger_plans_at_configured_rate(my_predbat):
    """
    End to end for issue #5438: a zappi the catalogue lists at both 7.4 and 22 kW, published on the
    component's own intelligent_dispatch sensor and read by the real fetch_sensor_data_cars(), is planned
    at 7.4 kW - not 22 kW, as it was when the last catalogue match won. Octopus's figure only ever raises
    the configured rate: a lower one is raised to the catalogue's 7.4 kW, and a higher one still wins.
    """
    print("\n*** Test: a car on an ambiguously listed charger is planned at the configured rate ***")
    api = _make_catalogue_api(my_predbat, "ambiguous-charger-plan", [AMBIGUOUS_CATALOGUE_DEVICES[0]])
    result = asyncio.run(api.async_get_intelligent_devices("ambiguous-charger-plan", "zappi"))
    api.intelligent_devices = result
    asyncio.run(api.async_intelligent_update_sensor("ambiguous-charger-plan"))
    entity_id = api.get_entity_name("binary_sensor", "intelligent_dispatch", index=api.device_id_to_index_suffix("zappi"))

    saved_args = {key: my_predbat.args.get(key, None) for key in ("octopus_intelligent_slot", "car_charging_soc", "car_charging_limit", "car_charging_loss")}
    saved = {key: copy.deepcopy(getattr(my_predbat, key, None)) for key in CAR_STATE_KEYS}
    failed = 0
    try:
        for configured, expected in ((7.4, 7.4), (3.7, 7.4), (11.0, 11.0)):
            my_predbat.num_cars = 1
            my_predbat.car_charging_rate = [configured]
            my_predbat.car_charging_battery_size = [64.0]
            my_predbat.car_charging_limit = [64.0]
            my_predbat.car_charging_planned = [True]
            my_predbat.car_charging_now = [False]
            my_predbat.car_charging_manual_soc = [False]
            my_predbat.car_charging_exclusive = [False]
            my_predbat.car_charging_slots = [[]]
            my_predbat.octopus_intelligent_charging = True
            my_predbat.octopus_slots = [[]]
            my_predbat.args["octopus_intelligent_slot"] = [entity_id]
            my_predbat.args["car_charging_soc"] = [50.0]
            my_predbat.args["car_charging_limit"] = [100.0]
            my_predbat.args["car_charging_loss"] = 0.0
            my_predbat.fetch_sensor_data_cars()
            got = my_predbat.car_charging_rate[0]
            if got != expected:
                print(f"ERROR: with car_charging_rate {configured} and the catalogue's lowest 7.4 kW the car should be planned at {expected} kW, got {got}")
                failed += 1
    finally:
        for key, value in saved_args.items():
            if value is None:
                my_predbat.args.pop(key, None)
            else:
                my_predbat.args[key] = value
        for key, value in saved.items():
            setattr(my_predbat, key, value)
    if not failed:
        print("PASS: the car is planned at the higher of the configured rate and the catalogue's lowest, never its 22 kW")
    return failed


# The PredBat car state test_ambiguous_charger_plans_at_configured_rate() and fetch_sensor_data_cars() set,
# restored afterwards: every test in this module's wrapper shares one PredBat instance
CAR_STATE_KEYS = (
    "num_cars",
    "car_charging_rate",
    "car_charging_battery_size",
    "car_charging_limit",
    "car_charging_planned",
    "car_charging_now",
    "car_charging_manual_soc",
    "car_charging_exclusive",
    "car_charging_slots",
    "car_charging_soc",
    "car_charging_loss",
    "car_charging_limit_model",
    "car_charging_plan_time",
    "car_charging_soc_next",
    "dispatch_timeline_pending",
    "octopus_intelligent_charging",
    "octopus_slots",
)
