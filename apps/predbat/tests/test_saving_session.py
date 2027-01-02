# -----------------------------------------------------------------------------
# Predbat Home Battery System
# Copyright Trefor Southwell 2026 - All Rights Reserved
# This application maybe used for personal use only and not for commercial use
# -----------------------------------------------------------------------------
# fmt off
# pylint: disable=consider-using-f-string
# pylint: disable=line-too-long
# pylint: disable=attribute-defined-outside-init
import os
import re
import yaml
import json
from datetime import timedelta, datetime
from unittest.mock import patch
from ha import run_async
from octopus import OctopusAPI
from utils import str2time


def test_saving_session(my_predbat):
    """
    Test the octopus saving session
    """
    print("Test saving session")
    ha = my_predbat.ha_interface
    failed = False
    date_last_year = (my_predbat.midnight_utc - timedelta(days=365)).strftime("%Y-%m-%d")
    date_yesterday = (my_predbat.midnight_utc - timedelta(days=1)).strftime("%Y-%m-%d")
    date_before_yesterday = (my_predbat.midnight_utc - timedelta(days=2)).strftime("%Y-%m-%d")
    # The harness runs on the timezone in apps.yaml (Europe/London), not the machine's. Reading the
    # wall clock here gives a different date whenever the two are on opposite sides of midnight, and
    # load_free_slot() measures the slot against midnight_utc - so the slot lands before "today"
    # started and is dropped. Take the date from the clock the code under test is using.
    date_today = my_predbat.midnight_utc.strftime("%Y-%m-%d")
    tz_offset = int(my_predbat.midnight_utc.tzinfo.utcoffset(my_predbat.midnight_utc).total_seconds() / 3600)
    tz_offset = f"{tz_offset:02d}"
    session_binary = f"""

state: off
current_joined_event_start: '{date_today}T16:30:00+{tz_offset}:00'
current_joined_event_end: '{date_today}T17:30:00+{tz_offset}:00'
current_joined_event_duration_in_minutes: 60
next_joined_event_start: null
next_joined_event_end: null
next_joined_event_duration_in_minutes: null
icon: mdi:leaf
friendly_name: Octoplus Saving Session (A-4DD6C5EE)
""".format(date_last_year=date_last_year, date_yesterday=date_yesterday, date_today=date_today, date_before_yesterday=date_before_yesterday, tz_offset=tz_offset)

    session_sensor = f"""
state: '2025-01-23T12:10:11.108+{tz_offset}:00'
event_types: octopus_energy_all_octoplus_saving_sessions
event_type: octopus_energy_all_octoplus_saving_sessions
account_id: A-4DD6C5EE
available_events:
    - id: 1336
      start: '{date_today}T18:30:00+{tz_offset}:00'
      end: '{date_today}T19:30:00+{tz_offset}:00'
      duration_in_minutes: 60
      rewarded_octopoints: null
      octopoints_per_kwh: 500
      code: 987654
joined_events:
    - id: 1327
      start: '{date_last_year}T17:00:00+{tz_offset}:00'
      end: '{date_last_year}T18:00:00+{tz_offset}:00'
      duration_in_minutes: 60
      rewarded_octopoints: 936
      octopoints_per_kwh: 576
    - id: 1334
      start: '{date_yesterday}T17:30:00+{tz_offset}:00'
      end: '{date_yesterday}T18:30:00+{tz_offset}:00'
      duration_in_minutes: 60
      rewarded_octopoints: null
      octopoints_per_kwh: 192
    - id: 1335
      start: '{date_today}T16:30:00+{tz_offset}:00'
      end: '{date_today}T17:30:00+{tz_offset}:00'
      duration_in_minutes: 60
      rewarded_octopoints: null
      octopoints_per_kwh: 448
    - id: 1336
      start: '{date_before_yesterday}T23:30:00+{tz_offset}:00'
      end: '{date_yesterday}T10:30:00+{tz_offset}:00'
      duration_in_minutes: 60
      rewarded_octopoints: null
      octopoints_per_kwh: 448
friendly_name: Octoplus Saving Session Events (A-12345678)
""".format(date_last_year=date_last_year, date_yesterday=date_yesterday, date_today=date_today, tz_offset=tz_offset)
    ha.dummy_items["binary_sensor.octopus_energy_a_12345678_octoplus_saving_sessions"] = yaml.safe_load(session_binary)
    ha.dummy_items["event.octopus_energy_a_12345678_octoplus_saving_session_event"] = yaml.safe_load(session_sensor)
    ha.dummy_items["sensor.octopus_free_session"] = {}
    my_predbat.args["octopus_saving_session"] = "event.octopus_energy_a_12345678_octoplus_saving_session_event"
    my_predbat.args["octopus_free_session"] = "sensor.octopus_free_session"
    if "octopus_free_url" in my_predbat.args:
        del my_predbat.args["octopus_free_url"]
    my_predbat.args["octopus_saving_session_octopoints_per_penny"] = 10

    ha.service_store_enable = True
    octopus_free_slots, octopus_saving_slots = my_predbat.fetch_octopus_sessions()
    service_result = ha.get_service_store()
    ha.service_store_enable = False

    expected_saving = [
        {"start": "{}T17:30:00+{}:00".format(date_yesterday, tz_offset), "end": "{}T18:30:00+{}:00".format(date_yesterday, tz_offset), "rate": 19.2, "state": False, "event_type": None},
        {"start": "{}T16:30:00+{}:00".format(date_today, tz_offset), "end": "{}T17:30:00+{}:00".format(date_today, tz_offset), "rate": 44.8, "state": False, "event_type": None},
        {"start": "{}T23:30:00+{}:00".format(date_before_yesterday, tz_offset), "end": "{}T10:30:00+{}:00".format(date_yesterday, tz_offset), "rate": 44.8, "state": False, "event_type": None},
    ]

    # Example format Sat 25/01
    date_today_service = my_predbat.midnight_utc.strftime("%a %d/%m")
    expected_service = [
        ["octopus_energy/join_octoplus_power_down_session_event", {"event_code": 987654, "entity_id": "event.octopus_energy_a_12345678_octoplus_saving_session_event"}],
        ["notify/notify", {"message": "Predbat: Joined Octopus saving event {} 18:30-19:30, 50.0 p/kWh".format(date_today_service)}],
    ]

    if json.dumps(octopus_saving_slots) != json.dumps(expected_saving):
        print("ERROR: Expecting saving slots should be {} got {}".format(expected_saving, octopus_saving_slots))
        failed = 1
    if json.dumps(service_result) != json.dumps(expected_service):
        print("ERROR: Expecting service store should be {} got {}".format(expected_service, service_result))
        failed = 1
    if octopus_free_slots:
        print("ERROR: Expecting no free slots")
        failed = 1
    # Every joined session is kept for the History view's billing comparison, last year's included, which the planner drops
    if [event.get("id") for event in my_predbat.octopus_saving_joined_events] != [1327, 1334, 1335, 1336]:
        print("ERROR: Expecting every joined session kept for History, got {}".format(my_predbat.octopus_saving_joined_events))
        failed = 1
    # An entity HA doesn't have for a moment (after a restart, before the integration loads) leaves the list as it was rather than emptying it
    kept = ha.dummy_items.pop("event.octopus_energy_a_12345678_octoplus_saving_session_event")
    my_predbat.fetch_octopus_sessions()
    ha.dummy_items["event.octopus_energy_a_12345678_octoplus_saving_session_event"] = kept
    if [event.get("id") for event in my_predbat.octopus_saving_joined_events] != [1327, 1334, 1335, 1336]:
        print("ERROR: Expecting the joined sessions kept while the entity has no attributes, got {}".format(my_predbat.octopus_saving_joined_events))
        failed = 1
    # ... and handed to it priced as the planner prices them (here 10 Octopoints a penny)
    billing_entity = "sensor." + my_predbat.prefix + "_billing"
    my_predbat.dashboard_item(billing_entity, state=0.0, attributes={"slots": {"import": {"2026-11-09T17:00:00Z": {"kwh": 0.0, "cost": 0.0, "standing": 0.0, "buckets": {}}}}})
    try:
        history_sessions = (my_predbat.history_billing() or {}).get("saving_events")
    finally:
        my_predbat.dashboard_item(billing_entity, state=None, attributes={})
    if [(event["id"], event["pence_per_kwh"]) for event in history_sessions or []] != [(1327, 57.6), (1334, 19.2), (1335, 44.8), (1336, 44.8)]:
        print("ERROR: Expecting the History billing to carry the joined sessions at their p/kWh, got {}".format(history_sessions))
        failed = 1

    rate_import_replicated = {}
    my_predbat.rate_import = {n: 0 for n in range(-24 * 60, 48 * 60)}
    my_predbat.load_saving_slot(expected_saving, my_predbat.rate_import, export=False, rate_replicate=rate_import_replicated)
    price_ranges = [[(17.5 - 24) * 60, (18.5 - 24) * 60, 19.2], [(16.5) * 60, (17.5) * 60, 44.8], [-24 * 60, (10.5 - 24) * 60, 44.8]]
    for minute in range(-24 * 60, 48 * 60):
        rate = my_predbat.rate_import[minute]
        in_range = False
        for price_range in price_ranges:
            if minute >= price_range[0] and minute < price_range[1]:
                if rate != price_range[2]:
                    print("ERROR: Load Octopus Saving - minute {} Expecting rate to be {} got {}".format(minute, price_range[2], rate))
                    failed = 1
                    break
                in_range = True
        if not in_range:
            if rate != 0:
                print("ERROR: Load Octopus Saving - minute {} Expecting rate to be 0 got {}".format(minute, rate))
                failed = 1
                break

    return failed


def test_saving_session_null_octopoints(my_predbat):
    """
    Test the octopus saving session with null octopoints_per_kwh
    This tests the fix for GitHub issue #3079
    """
    print("Test saving session with null octopoints_per_kwh (issue #3079)")
    ha = my_predbat.ha_interface
    failed = False
    tz_offset = int(my_predbat.midnight_utc.tzinfo.utcoffset(my_predbat.midnight_utc).total_seconds() / 3600)
    tz_offset = f"{tz_offset:02d}"

    # Simulate data from a user who is no longer enrolled in saving sessions
    # All octopoints_per_kwh values are null, which previously caused TypeError
    session_sensor = f"""
state: '2025-01-23T12:10:11.108+{tz_offset}:00'
event_types: octopus_energy_all_octoplus_saving_sessions
event_type: octopus_energy_all_octoplus_saving_sessions
account_id: A-4DD6C5EE
available_events: []
joined_events:
    - id: 1342
      start: '2025-03-03T18:00:00+00:00'
      end: '2025-03-03T19:00:00+00:00'
      duration_in_minutes: 60
      rewarded_octopoints: 296
      octopoints_per_kwh: null
      code: null
    - id: 1343
      start: '2025-03-04T18:00:00+00:00'
      end: '2025-03-04T19:00:00+00:00'
      duration_in_minutes: 60
      rewarded_octopoints: 16
      octopoints_per_kwh: null
      code: null
    - id: 1344
      start: '2025-03-05T18:00:00+00:00'
      end: '2025-03-05T19:00:00+00:00'
      duration_in_minutes: 60
      rewarded_octopoints: 64
      octopoints_per_kwh: null
      code: null
friendly_name: Octopus Intelligent Saving Sessions
"""

    session_binary = f"""
state: off
current_joined_event_start: null
current_joined_event_end: null
current_joined_event_duration_in_minutes: null
next_joined_event_start: null
next_joined_event_end: null
next_joined_event_duration_in_minutes: null
icon: mdi:currency-usd
friendly_name: Octopus Intelligent Saving Sessions
"""

    ha.dummy_items["binary_sensor.octopus_energy_a_12345678_octoplus_saving_sessions"] = yaml.safe_load(session_binary)
    ha.dummy_items["event.octopus_energy_a_12345678_octoplus_saving_session_event"] = yaml.safe_load(session_sensor)
    ha.dummy_items["sensor.octopus_free_session"] = {}
    my_predbat.args["octopus_saving_session"] = "event.octopus_energy_a_12345678_octoplus_saving_session_event"
    my_predbat.args["octopus_free_session"] = "sensor.octopus_free_session"
    if "octopus_free_url" in my_predbat.args:
        del my_predbat.args["octopus_free_url"]
    my_predbat.args["octopus_saving_session_octopoints_per_penny"] = 8

    # This should not raise TypeError anymore
    try:
        octopus_free_slots, octopus_saving_slots = my_predbat.fetch_octopus_sessions()
    except TypeError as e:
        print(f"ERROR: TypeError raised when handling null octopoints_per_kwh: {e}")
        failed = True
        return failed

    # All events with null octopoints_per_kwh should be ignored
    if octopus_saving_slots:
        print(f"ERROR: Expected no saving slots (null octopoints_per_kwh should be ignored), got {octopus_saving_slots}")
        failed = True

    if octopus_free_slots:
        print("ERROR: Expecting no free slots")
        failed = True

    print("PASS: Null octopoints_per_kwh handled correctly - no TypeError raised, events ignored")
    return failed


def test_octopus_free_session_null_code(my_predbat):
    """
    Test that octopus_free_session accepts booked/auto-joined events published with code: null
    (e.g. Weekend Happy Hours) - issue #4835. Only "available to join" events carry a code, so
    gating on it dropped genuine, already-booked free periods.
    """
    print("Test octopus_free_session with code: null (issue #4835)")
    ha = my_predbat.ha_interface
    failed = False

    free_session_events = """
events:
    - id: 5798
      code: null
      start: '2026-08-30T12:00:00+01:00'
      end: '2026-08-30T13:00:00+01:00'
      duration_in_minutes: 60
    - id: 5800
      code: 'OCTOPLUS-99999'
      start: '2026-08-30T14:00:00+01:00'
      end: '2026-08-30T15:00:00+01:00'
      duration_in_minutes: 60
"""
    ha.dummy_items["event.octopus_energy_a_12345678_octoplus_free_electricity_session_events"] = yaml.safe_load(free_session_events)
    my_predbat.args["octopus_free_session"] = "event.octopus_energy_a_12345678_octoplus_free_electricity_session_events"
    if "octopus_saving_session" in my_predbat.args:
        del my_predbat.args["octopus_saving_session"]
    if "octopus_free_url" in my_predbat.args:
        del my_predbat.args["octopus_free_url"]
    if "octopus_free_electricity" in my_predbat.args:
        del my_predbat.args["octopus_free_electricity"]

    octopus_free_slots, octopus_saving_slots = my_predbat.fetch_octopus_sessions()

    expected_free = [
        {"start": "2026-08-30T12:00:00+01:00", "end": "2026-08-30T13:00:00+01:00", "rate": 0},
        {"start": "2026-08-30T14:00:00+01:00", "end": "2026-08-30T15:00:00+01:00", "rate": 0},
    ]
    if octopus_free_slots != expected_free:
        print("ERROR: Expected free slots {} got {}".format(expected_free, octopus_free_slots))
        failed = True

    if not failed:
        print("PASS: code: null free-session event is accepted, same as one with a real code")
    return failed


def test_kraken_flextras_free_electricity(my_predbat):
    """
    EDF Flextras booked hours published by the Kraken component (events with +0000 offsets on a
    free_electricity sensor wired to octopus_free_electricity) are priced at 0p by the same path
    as Octopus free electricity sessions.
    """
    print("Test Kraken Flextras free hours reach the import rates at 0p")
    from kraken import KrakenAPI
    from utils import str2time

    ha = my_predbat.ha_interface
    failed = False
    saved_args = {key: my_predbat.args[key] for key in ("octopus_free_session", "octopus_saving_session", "octopus_free_url", "octopus_free_electricity") if key in my_predbat.args}
    for key in saved_args:
        del my_predbat.args[key]

    # 10:00-12:00 UK time today, booked as two back-to-back hours
    today_local = my_predbat.midnight_utc.astimezone(my_predbat.local_tz).strftime("%Y-%m-%d")
    screen = {
        "components": [
            {
                "type": "BOOKED_HOURS_LIST",
                "props": {"items": [{"rawTimeSlots": [{"date": today_local, "startTime": "10:00", "endTime": "11:00"}, {"date": today_local, "startTime": "11:00", "endTime": "12:00"}]}]},
            }
        ]
    }
    sessions = KrakenAPI.parse_flextras_booked_hours(screen)
    entity = "sensor.predbat_kraken_a_test_free_electricity"
    ha.dummy_items[entity] = {"events": [{"start": s["start"], "end": s["end"], "code": "flextras", "rate": 0} for s in sessions]}
    my_predbat.args["octopus_free_electricity"] = entity

    try:
        octopus_free_slots, _ = my_predbat.fetch_octopus_sessions()
        if octopus_free_slots != [{"start": sessions[0]["start"], "end": sessions[0]["end"], "rate": 0}]:
            print("ERROR: Expected one free slot from {} got {}".format(sessions, octopus_free_slots))
            failed = True

        rate_import = {n: 20.0 for n in range(-24 * 60, 48 * 60)}
        my_predbat.load_free_slot(octopus_free_slots, rate_import, export=False, rate_replicate={})
        start_minutes = int((str2time(sessions[0]["start"]) - my_predbat.midnight_utc).total_seconds() / 60)
        if rate_import[start_minutes] != 0 or rate_import[start_minutes + 119] != 0:
            print("ERROR: Expected 0p across the booked hours, got {} / {}".format(rate_import[start_minutes], rate_import[start_minutes + 119]))
            failed = True
        if rate_import[start_minutes - 1] != 20.0 or rate_import[start_minutes + 120] != 20.0:
            print("ERROR: Expected the normal rate either side of the booked hours")
            failed = True
    finally:
        del my_predbat.args["octopus_free_electricity"]
        del ha.dummy_items[entity]
        my_predbat.args.update(saved_args)

    if not failed:
        print("PASS: Flextras booked hours priced at 0p")
    return failed


def test_saving_session_notify_config(my_predbat):
    """
    Test that set_event_notify configuration controls Octopus saving session notifications
    """
    print("Test saving session notification configuration")
    ha = my_predbat.ha_interface
    failed = False
    # The harness runs on the timezone in apps.yaml (Europe/London), not the machine's. Reading the
    # wall clock here gives a different date whenever the two are on opposite sides of midnight, and
    # load_free_slot() measures the slot against midnight_utc - so the slot lands before "today"
    # started and is dropped. Take the date from the clock the code under test is using.
    date_today = my_predbat.midnight_utc.strftime("%Y-%m-%d")
    tz_offset = int(my_predbat.midnight_utc.tzinfo.utcoffset(my_predbat.midnight_utc).total_seconds() / 3600)
    tz_offset = f"{tz_offset:02d}"

    session_binary = f"""
state: off
current_joined_event_start: null
current_joined_event_end: null
current_joined_event_duration_in_minutes: null
next_joined_event_start: null
next_joined_event_end: null
next_joined_event_duration_in_minutes: null
icon: mdi:leaf
friendly_name: Octoplus Saving Session
"""

    session_sensor = f"""
state: '2025-01-23T12:10:11.108+{tz_offset}:00'
event_types: octopus_energy_all_octoplus_saving_sessions
event_type: octopus_energy_all_octoplus_saving_sessions
account_id: A-4DD6C5EE
available_events:
    - id: 9999
      start: '{date_today}T18:30:00+{tz_offset}:00'
      end: '{date_today}T19:30:00+{tz_offset}:00'
      duration_in_minutes: 60
      rewarded_octopoints: null
      octopoints_per_kwh: 500
      code: TEST123
joined_events: []
friendly_name: Octoplus Saving Session Events
"""

    # Test 1: Notifications enabled (default)
    print("  Test 1: Notifications enabled (set_event_notify not set, should default to True)")
    ha.dummy_items.clear()
    ha.dummy_items["binary_sensor.octopus_energy_test_octoplus_saving_sessions"] = yaml.safe_load(session_binary)
    ha.dummy_items["event.octopus_energy_test_octoplus_saving_session_event"] = yaml.safe_load(session_sensor)
    ha.dummy_items["sensor.octopus_free_session"] = {}
    my_predbat.args["octopus_saving_session"] = "event.octopus_energy_test_octoplus_saving_session_event"
    my_predbat.args["octopus_free_session"] = "sensor.octopus_free_session"
    if "octopus_free_url" in my_predbat.args:
        del my_predbat.args["octopus_free_url"]
    my_predbat.args["octopus_saving_session_octopoints_per_penny"] = 10
    # Don't set set_event_notify - should default to True
    if "set_event_notify" in my_predbat.args:
        del my_predbat.args["set_event_notify"]
    # Reset the last joined try timer so it will attempt to join
    my_predbat.octopus_last_joined_try = None

    ha.service_store_enable = True
    ha.service_store = []
    octopus_free_slots, octopus_saving_slots = my_predbat.fetch_octopus_sessions()
    service_result = ha.get_service_store()
    ha.service_store_enable = False

    # Should have notification service call
    notify_calls = [svc for svc in service_result if svc[0] == "notify/notify"]
    if len(notify_calls) != 1:
        print(f"ERROR: Expected 1 notification call with default set_event_notify, got {len(notify_calls)}")
        print(f"  Service calls: {service_result}")
        failed = True
    else:
        print("  PASS: Notification sent when set_event_notify defaults to True")

    # Test 2: Notifications explicitly enabled
    print("  Test 2: Notifications explicitly enabled (set_event_notify=True)")
    ha.dummy_items.clear()
    ha.dummy_items["binary_sensor.octopus_energy_test_octoplus_saving_sessions"] = yaml.safe_load(session_binary)
    ha.dummy_items["event.octopus_energy_test_octoplus_saving_session_event"] = yaml.safe_load(session_sensor)
    ha.dummy_items["sensor.octopus_free_session"] = {}
    my_predbat.args["set_event_notify"] = True
    # Reset the last joined try timer so it will attempt to join
    my_predbat.octopus_last_joined_try = None

    ha.service_store_enable = True
    ha.service_store = []
    octopus_free_slots, octopus_saving_slots = my_predbat.fetch_octopus_sessions()
    service_result = ha.get_service_store()
    ha.service_store_enable = False

    # Should have notification service call
    notify_calls = [svc for svc in service_result if svc[0] == "notify/notify"]
    if len(notify_calls) != 1:
        print(f"ERROR: Expected 1 notification call with set_event_notify=True, got {len(notify_calls)}")
        print(f"  Service calls: {service_result}")
        failed = True
    else:
        print("  PASS: Notification sent when set_event_notify=True")

    # Test 3: Notifications disabled
    print("  Test 3: Notifications disabled (set_event_notify=False)")
    ha.dummy_items.clear()
    ha.dummy_items["binary_sensor.octopus_energy_test_octoplus_saving_sessions"] = yaml.safe_load(session_binary)
    ha.dummy_items["event.octopus_energy_test_octoplus_saving_session_event"] = yaml.safe_load(session_sensor)
    ha.dummy_items["sensor.octopus_free_session"] = {}
    # Update config_index to set the value to False
    my_predbat.expose_config("set_event_notify", False, quiet=True)
    # Reset the last joined try timer so it will attempt to join
    my_predbat.octopus_last_joined_try = None

    ha.service_store_enable = True
    ha.service_store = []
    octopus_free_slots, octopus_saving_slots = my_predbat.fetch_octopus_sessions()
    service_result = ha.get_service_store()
    ha.service_store_enable = False

    # Should NOT have notification service call
    notify_calls = [svc for svc in service_result if svc[0] == "notify/notify"]
    if len(notify_calls) != 0:
        print(f"ERROR: Expected 0 notification calls with set_event_notify=False, got {len(notify_calls)}")
        print(f"  Service calls: {service_result}")
        failed = True
    else:
        print("  PASS: Notification blocked when set_event_notify=False")

    # Verify that the saving session was still joined (only notification blocked, not the join)
    join_calls = [svc for svc in service_result if "join" in svc[0]]
    if len(join_calls) != 1:
        print(f"ERROR: Expected 1 join service call even with notifications disabled, got {len(join_calls)}")
        failed = True
    else:
        print("  PASS: Saving session still joined when notifications disabled")

    if not failed:
        print("PASS: All notification configuration tests passed")

    return failed


def test_saving_session_axle_conflict(my_predbat):
    """
    Test that an available Octopus saving session is not auto-joined when it overlaps an Axle VPP session
    Covers GitHub issue #4120
    """
    print("Test saving session Axle conflict avoidance (issue #4120)")
    ha = my_predbat.ha_interface
    failed = False
    # The harness runs on the timezone in apps.yaml (Europe/London), not the machine's. Reading the
    # wall clock here gives a different date whenever the two are on opposite sides of midnight, and
    # load_free_slot() measures the slot against midnight_utc - so the slot lands before "today"
    # started and is dropped. Take the date from the clock the code under test is using.
    date_today = my_predbat.midnight_utc.strftime("%Y-%m-%d")
    tz_offset = int(my_predbat.midnight_utc.tzinfo.utcoffset(my_predbat.midnight_utc).total_seconds() / 3600)
    tz_offset = f"{tz_offset:02d}"

    session_binary = f"""
state: off
current_joined_event_start: null
current_joined_event_end: null
current_joined_event_duration_in_minutes: null
next_joined_event_start: null
next_joined_event_end: null
next_joined_event_duration_in_minutes: null
icon: mdi:leaf
friendly_name: Octoplus Saving Session
"""

    # A single available saving session 18:30-19:30
    session_sensor = f"""
state: '2025-01-23T12:10:11.108+{tz_offset}:00'
event_types: octopus_energy_all_octoplus_saving_sessions
event_type: octopus_energy_all_octoplus_saving_sessions
account_id: A-4DD6C5EE
available_events:
    - id: 9999
      start: '{date_today}T18:30:00+{tz_offset}:00'
      end: '{date_today}T19:30:00+{tz_offset}:00'
      duration_in_minutes: 60
      rewarded_octopoints: null
      octopoints_per_kwh: 500
      code: TEST123
joined_events: []
friendly_name: Octoplus Saving Session Events
"""

    def setup_items():
        ha.dummy_items.clear()
        ha.dummy_items["binary_sensor.octopus_energy_test_octoplus_saving_sessions"] = yaml.safe_load(session_binary)
        ha.dummy_items["event.octopus_energy_test_octoplus_saving_session_event"] = yaml.safe_load(session_sensor)
        ha.dummy_items["sensor.octopus_free_session"] = {}
        my_predbat.args["octopus_saving_session"] = "event.octopus_energy_test_octoplus_saving_session_event"
        my_predbat.args["octopus_free_session"] = "sensor.octopus_free_session"
        if "octopus_free_url" in my_predbat.args:
            del my_predbat.args["octopus_free_url"]
        my_predbat.args["octopus_saving_session_octopoints_per_penny"] = 10
        # Reset throttle so a join is attempted
        my_predbat.octopus_last_joined_try = None

    # Test 1: Overlapping Axle session (Axle 19:00-20:00 overlaps saving 18:30-19:30) -> no join
    print("  Test 1: Overlapping Axle session blocks the join")
    setup_items()
    axle_overlap = [
        {
            "start_time": f"{date_today}T19:00:00+{tz_offset}:00",
            "end_time": f"{date_today}T20:00:00+{tz_offset}:00",
            "import_export": "export",
            "pence_per_kwh": 50,
        }
    ]
    ha.service_store_enable = True
    ha.service_store = []
    my_predbat.fetch_octopus_sessions(axle_overlap)
    service_result = ha.get_service_store()
    ha.service_store_enable = False

    join_calls = [svc for svc in service_result if "join" in svc[0]]
    if join_calls:
        print(f"ERROR: Expected no join when overlapping an Axle session, got {join_calls}")
        failed = True
    else:
        print("  PASS: Join skipped when saving session overlaps an Axle session")

    # Test 2: Non-overlapping Axle session (Axle 12:00-13:00) -> join proceeds
    print("  Test 2: Non-overlapping Axle session allows the join")
    setup_items()
    axle_clear = [
        {
            "start_time": f"{date_today}T12:00:00+{tz_offset}:00",
            "end_time": f"{date_today}T13:00:00+{tz_offset}:00",
            "import_export": "export",
            "pence_per_kwh": 50,
        }
    ]
    ha.service_store_enable = True
    ha.service_store = []
    my_predbat.fetch_octopus_sessions(axle_clear)
    service_result = ha.get_service_store()
    ha.service_store_enable = False

    join_calls = [svc for svc in service_result if "join" in svc[0]]
    if len(join_calls) != 1:
        print(f"ERROR: Expected 1 join when Axle session does not overlap, got {len(join_calls)}: {service_result}")
        failed = True
    else:
        print("  PASS: Join proceeds when no Axle session overlaps")

    # Test 3: No Axle sessions at all -> join proceeds (backwards compatible default)
    print("  Test 3: No Axle sessions allows the join")
    setup_items()
    ha.service_store_enable = True
    ha.service_store = []
    my_predbat.fetch_octopus_sessions()
    service_result = ha.get_service_store()
    ha.service_store_enable = False

    join_calls = [svc for svc in service_result if "join" in svc[0]]
    if len(join_calls) != 1:
        print(f"ERROR: Expected 1 join when no Axle sessions provided, got {len(join_calls)}: {service_result}")
        failed = True
    else:
        print("  PASS: Join proceeds when no Axle sessions are provided")

    if not failed:
        print("PASS: All Axle conflict avoidance tests passed")

    # Restore default throttle state so we do not leak it to other tests
    my_predbat.octopus_last_joined_try = None

    return failed


def test_saving_session_zero_rate_skip(my_predbat):
    """
    Test that an available Octopus saving event with a zero (or negative) octopoints_per_kwh is not
    auto-joined, while a positive-rate event still is, and a null-rate event still falls back to the
    default rate unaffected. Covers GitHub issue #4593.

    The Octopus integration currently puts national Power Up (free electricity) events into the Power
    Down available_events set at 0 p/kWh (#4548 point 5), so without this guard every one of those gets
    join-attempted and rejected.
    """
    print("Test saving session zero reward rate is skipped (issue #4593)")
    ha = my_predbat.ha_interface
    failed = False
    # The harness runs on the timezone in apps.yaml (Europe/London), not the machine's. Reading the
    # wall clock here gives a different date whenever the two are on opposite sides of midnight, and
    # load_free_slot() measures the slot against midnight_utc - so the slot lands before "today"
    # started and is dropped. Take the date from the clock the code under test is using.
    date_today = my_predbat.midnight_utc.strftime("%Y-%m-%d")
    tz_offset = int(my_predbat.midnight_utc.tzinfo.utcoffset(my_predbat.midnight_utc).total_seconds() / 3600)
    tz_offset = f"{tz_offset:02d}"

    session_binary = """
state: off
current_joined_event_start: null
current_joined_event_end: null
current_joined_event_duration_in_minutes: null
next_joined_event_start: null
next_joined_event_end: null
next_joined_event_duration_in_minutes: null
icon: mdi:leaf
friendly_name: Octoplus Saving Session
"""

    def setup_items(octopoints_per_kwh_yaml):
        session_sensor = f"""
state: '2025-01-23T12:10:11.108+{tz_offset}:00'
event_types: octopus_energy_all_octoplus_saving_sessions
event_type: octopus_energy_all_octoplus_saving_sessions
account_id: A-4DD6C5EE
available_events:
    - id: 9999
      start: '{date_today}T18:30:00+{tz_offset}:00'
      end: '{date_today}T19:30:00+{tz_offset}:00'
      duration_in_minutes: 60
      rewarded_octopoints: null
      octopoints_per_kwh: {octopoints_per_kwh_yaml}
      code: TEST123
joined_events: []
friendly_name: Octoplus Saving Session Events
"""
        ha.dummy_items.clear()
        ha.dummy_items["binary_sensor.octopus_energy_test_octoplus_saving_sessions"] = yaml.safe_load(session_binary)
        ha.dummy_items["event.octopus_energy_test_octoplus_saving_session_event"] = yaml.safe_load(session_sensor)
        ha.dummy_items["sensor.octopus_free_session"] = {}
        my_predbat.args["octopus_saving_session"] = "event.octopus_energy_test_octoplus_saving_session_event"
        my_predbat.args["octopus_free_session"] = "sensor.octopus_free_session"
        if "octopus_free_url" in my_predbat.args:
            del my_predbat.args["octopus_free_url"]
        my_predbat.args["octopus_saving_session_octopoints_per_penny"] = 10
        # Reset throttle so a join is attempted
        my_predbat.octopus_last_joined_try = None

    # Test 1: octopoints_per_kwh: 0 -> no join attempted
    print("  Test 1: Zero reward rate blocks the join")
    setup_items("0")
    ha.service_store_enable = True
    ha.service_store = []
    my_predbat.fetch_octopus_sessions()
    service_result = ha.get_service_store()
    ha.service_store_enable = False

    join_calls = [svc for svc in service_result if "join" in svc[0]]
    if join_calls:
        print(f"ERROR: Expected no join for a zero reward rate event, got {join_calls}")
        failed = True
    else:
        print("  PASS: Join skipped for a zero reward rate event")

    # Test 2: octopoints_per_kwh: -10 -> no join attempted (defensive, matches saving_rate > 0 elsewhere)
    print("  Test 2: Negative reward rate blocks the join")
    setup_items("-10")
    ha.service_store_enable = True
    ha.service_store = []
    my_predbat.fetch_octopus_sessions()
    service_result = ha.get_service_store()
    ha.service_store_enable = False

    join_calls = [svc for svc in service_result if "join" in svc[0]]
    if join_calls:
        print(f"ERROR: Expected no join for a negative reward rate event, got {join_calls}")
        failed = True
    else:
        print("  PASS: Join skipped for a negative reward rate event")

    # Test 3: octopoints_per_kwh: 500 -> join proceeds (unaffected)
    print("  Test 3: Positive reward rate still allows the join")
    setup_items("500")
    ha.service_store_enable = True
    ha.service_store = []
    my_predbat.fetch_octopus_sessions()
    service_result = ha.get_service_store()
    ha.service_store_enable = False

    join_calls = [svc for svc in service_result if "join" in svc[0]]
    if len(join_calls) != 1:
        print(f"ERROR: Expected 1 join for a positive reward rate event, got {len(join_calls)}: {service_result}")
        failed = True
    else:
        print("  PASS: Join proceeds for a positive reward rate event")

    # Test 4: octopoints_per_kwh: null -> join proceeds using the default rate (unaffected)
    print("  Test 4: Null reward rate still allows the join (falls back to default rate)")
    setup_items("null")
    ha.service_store_enable = True
    ha.service_store = []
    my_predbat.fetch_octopus_sessions()
    service_result = ha.get_service_store()
    ha.service_store_enable = False

    join_calls = [svc for svc in service_result if "join" in svc[0]]
    if len(join_calls) != 1:
        print(f"ERROR: Expected 1 join for a null reward rate event (default rate applies), got {len(join_calls)}: {service_result}")
        failed = True
    else:
        print("  PASS: Join proceeds for a null reward rate event")

    if not failed:
        print("PASS: All zero reward rate tests passed")

    # Restore default throttle state so we do not leak it to other tests
    my_predbat.octopus_last_joined_try = None

    return failed


def test_saving_session_min_octopoints_threshold(my_predbat):
    """
    Test that octopus_saving_session_min_octopoints_per_kwh gates the auto-join at a user-configured
    reward level, not just the fixed >0 check covered by test_saving_session_zero_rate_skip. Covers
    GitHub issue #4595 (gcoan's review of #4593): a user may want to also skip genuine but low-value
    Power Down sessions, not just the integration's mis-categorised zero-reward Power Up events.
    """
    print("Test saving session minimum octopoints threshold (issue #4595)")
    ha = my_predbat.ha_interface
    failed = False
    # The harness runs on the timezone in apps.yaml (Europe/London), not the machine's. Reading the
    # wall clock here gives a different date whenever the two are on opposite sides of midnight, and
    # load_free_slot() measures the slot against midnight_utc - so the slot lands before "today"
    # started and is dropped. Take the date from the clock the code under test is using.
    date_today = my_predbat.midnight_utc.strftime("%Y-%m-%d")
    tz_offset = int(my_predbat.midnight_utc.tzinfo.utcoffset(my_predbat.midnight_utc).total_seconds() / 3600)
    tz_offset = f"{tz_offset:02d}"

    session_binary = """
state: off
current_joined_event_start: null
current_joined_event_end: null
current_joined_event_duration_in_minutes: null
next_joined_event_start: null
next_joined_event_end: null
next_joined_event_duration_in_minutes: null
icon: mdi:leaf
friendly_name: Octoplus Saving Session
"""

    def setup_items(octopoints_per_kwh_yaml, min_threshold=None):
        session_sensor = f"""
state: '2025-01-23T12:10:11.108+{tz_offset}:00'
event_types: octopus_energy_all_octoplus_saving_sessions
event_type: octopus_energy_all_octoplus_saving_sessions
account_id: A-4DD6C5EE
available_events:
    - id: 9999
      start: '{date_today}T18:30:00+{tz_offset}:00'
      end: '{date_today}T19:30:00+{tz_offset}:00'
      duration_in_minutes: 60
      rewarded_octopoints: null
      octopoints_per_kwh: {octopoints_per_kwh_yaml}
      code: TEST123
joined_events: []
friendly_name: Octoplus Saving Session Events
"""
        ha.dummy_items.clear()
        ha.dummy_items["binary_sensor.octopus_energy_test_octoplus_saving_sessions"] = yaml.safe_load(session_binary)
        ha.dummy_items["event.octopus_energy_test_octoplus_saving_session_event"] = yaml.safe_load(session_sensor)
        ha.dummy_items["sensor.octopus_free_session"] = {}
        my_predbat.args["octopus_saving_session"] = "event.octopus_energy_test_octoplus_saving_session_event"
        my_predbat.args["octopus_free_session"] = "sensor.octopus_free_session"
        if "octopus_free_url" in my_predbat.args:
            del my_predbat.args["octopus_free_url"]
        my_predbat.args["octopus_saving_session_octopoints_per_penny"] = 10
        if min_threshold is None:
            my_predbat.args.pop("octopus_saving_session_min_octopoints_per_kwh", None)
        else:
            my_predbat.args["octopus_saving_session_min_octopoints_per_kwh"] = min_threshold
        # Reset throttle so a join is attempted
        my_predbat.octopus_last_joined_try = None

    # Test 1: no threshold configured, moderate reward -> join proceeds (default threshold is 0)
    print("  Test 1: Default threshold (unset, i.e. 0) still allows a moderate reward")
    setup_items("50")
    ha.service_store_enable = True
    ha.service_store = []
    my_predbat.fetch_octopus_sessions()
    service_result = ha.get_service_store()
    ha.service_store_enable = False

    join_calls = [svc for svc in service_result if "join" in svc[0]]
    if len(join_calls) != 1:
        print(f"ERROR: Expected 1 join with the default threshold, got {len(join_calls)}: {service_result}")
        failed = True
    else:
        print("  PASS: Join proceeds with the default threshold")

    # Test 2: threshold raised above the event's reward -> join is skipped
    print("  Test 2: A threshold above the event's reward blocks the join")
    setup_items("50", min_threshold=100)
    ha.service_store_enable = True
    ha.service_store = []
    my_predbat.fetch_octopus_sessions()
    service_result = ha.get_service_store()
    ha.service_store_enable = False

    join_calls = [svc for svc in service_result if "join" in svc[0]]
    if join_calls:
        print(f"ERROR: Expected no join when the reward does not exceed the configured threshold, got {join_calls}")
        failed = True
    else:
        print("  PASS: Join skipped when the reward does not exceed the configured threshold")

    # Test 3: threshold raised but the event's reward still exceeds it -> join proceeds
    print("  Test 3: A reward that still exceeds a raised threshold still joins")
    setup_items("500", min_threshold=100)
    ha.service_store_enable = True
    ha.service_store = []
    my_predbat.fetch_octopus_sessions()
    service_result = ha.get_service_store()
    ha.service_store_enable = False

    join_calls = [svc for svc in service_result if "join" in svc[0]]
    if len(join_calls) != 1:
        print(f"ERROR: Expected 1 join when the reward exceeds the configured threshold, got {len(join_calls)}: {service_result}")
        failed = True
    else:
        print("  PASS: Join proceeds when the reward exceeds the configured threshold")

    # Test 4: reward exactly equal to the threshold -> join is skipped (exceeds, not meets)
    print("  Test 4: A reward exactly equal to the threshold does not exceed it, so is skipped")
    setup_items("100", min_threshold=100)
    ha.service_store_enable = True
    ha.service_store = []
    my_predbat.fetch_octopus_sessions()
    service_result = ha.get_service_store()
    ha.service_store_enable = False

    join_calls = [svc for svc in service_result if "join" in svc[0]]
    if join_calls:
        print(f"ERROR: Expected no join when the reward exactly equals the configured threshold, got {join_calls}")
        failed = True
    else:
        print("  PASS: Join skipped when the reward exactly equals the configured threshold")

    if not failed:
        print("PASS: All minimum octopoints threshold tests passed")

    # Restore default throttle/config state so we do not leak it to other tests
    my_predbat.octopus_last_joined_try = None
    my_predbat.args.pop("octopus_saving_session_min_octopoints_per_kwh", None)

    return failed


def test_saving_session_join_service_fallback(my_predbat):
    """
    Test that auto-join tries the current Bottle Cap Dave join service
    (join_octoplus_power_down_session_event) first, falling back to the deprecated
    join_octoplus_saving_session_event only when the current one is unavailable (e.g. an
    integration version that predates the Power Down rename). Covers GitHub issue #4548 point 3.
    """
    print("Test saving session join service fallback (issue #4548 point 3)")
    ha = my_predbat.ha_interface
    failed = False
    # The harness runs on the timezone in apps.yaml (Europe/London), not the machine's. Reading the
    # wall clock here gives a different date whenever the two are on opposite sides of midnight, and
    # load_free_slot() measures the slot against midnight_utc - so the slot lands before "today"
    # started and is dropped. Take the date from the clock the code under test is using.
    date_today = my_predbat.midnight_utc.strftime("%Y-%m-%d")
    tz_offset = int(my_predbat.midnight_utc.tzinfo.utcoffset(my_predbat.midnight_utc).total_seconds() / 3600)
    tz_offset = f"{tz_offset:02d}"

    session_binary = """
state: off
current_joined_event_start: null
current_joined_event_end: null
current_joined_event_duration_in_minutes: null
next_joined_event_start: null
next_joined_event_end: null
next_joined_event_duration_in_minutes: null
icon: mdi:leaf
friendly_name: Octoplus Saving Session
"""

    session_sensor = f"""
state: '2025-01-23T12:10:11.108+{tz_offset}:00'
event_types: octopus_energy_all_octoplus_saving_sessions
event_type: octopus_energy_all_octoplus_saving_sessions
account_id: A-4DD6C5EE
available_events:
    - id: 9999
      start: '{date_today}T18:30:00+{tz_offset}:00'
      end: '{date_today}T19:30:00+{tz_offset}:00'
      duration_in_minutes: 60
      rewarded_octopoints: null
      octopoints_per_kwh: 500
      code: TEST123
joined_events: []
friendly_name: Octoplus Saving Session Events
"""

    def setup_items():
        ha.dummy_items.clear()
        ha.dummy_items["binary_sensor.octopus_energy_test_octoplus_saving_sessions"] = yaml.safe_load(session_binary)
        ha.dummy_items["event.octopus_energy_test_octoplus_saving_session_event"] = yaml.safe_load(session_sensor)
        ha.dummy_items["sensor.octopus_free_session"] = {}
        my_predbat.args["octopus_saving_session"] = "event.octopus_energy_test_octoplus_saving_session_event"
        my_predbat.args["octopus_free_session"] = "sensor.octopus_free_session"
        if "octopus_free_url" in my_predbat.args:
            del my_predbat.args["octopus_free_url"]
        my_predbat.args["octopus_saving_session_octopoints_per_penny"] = 10
        # No octopus_saving_session_join configured, so this exercises the Bottle Cap Dave service
        # branch, not the select-entity branch (Octopus Energy Direct or similar)
        if "octopus_saving_session_join" in my_predbat.args:
            del my_predbat.args["octopus_saving_session_join"]
        my_predbat.octopus_last_joined_try = None
        my_predbat.octopus_join_service_power_down = None

    # Test 1: current service available -> used directly, no fallback
    print("  Test 1: Current service used when available")
    setup_items()
    ha.service_store_fail = set()
    ha.service_store_enable = True
    ha.service_store = []
    try:
        my_predbat.fetch_octopus_sessions()
        service_result = ha.get_service_store()
    finally:
        # TestHAInterface is a shared singleton across the whole test run - an exception mid-test
        # must not leak service_store_enable/service_store_fail into unrelated later tests.
        ha.service_store_enable = False
        ha.service_store_fail = set()

    services_called = [svc[0] for svc in service_result]
    if "octopus_energy/join_octoplus_power_down_session_event" not in services_called:
        print(f"ERROR: Expected the current service to be called, got {services_called}")
        failed = True
    elif "octopus_energy/join_octoplus_saving_session_event" in services_called:
        print(f"ERROR: Deprecated service should not be called when the current one succeeds, got {services_called}")
        failed = True
    else:
        print("  PASS: Current service called, no fallback")

    # Test 2: current service unavailable (older integration) -> falls back to the deprecated one
    print("  Test 2: Falls back to deprecated service when the current one is unavailable")
    setup_items()
    ha.service_store_fail = {"octopus_energy/join_octoplus_power_down_session_event"}
    ha.service_store_enable = True
    ha.service_store = []
    try:
        my_predbat.fetch_octopus_sessions()
        service_result = ha.get_service_store()
    finally:
        ha.service_store_enable = False
        ha.service_store_fail = set()

    services_called = [svc[0] for svc in service_result]
    if "octopus_energy/join_octoplus_saving_session_event" not in services_called:
        print(f"ERROR: Expected fallback to the deprecated service, got {services_called}")
        failed = True
    else:
        print("  PASS: Fell back to the deprecated service")

    # Test 3: once the current service is confirmed to work, a later join doesn't re-probe it - it's
    # called directly and no fallback is attempted even if the mock would otherwise report failure
    print("  Test 3: A confirmed-working current service is cached, not re-probed")
    setup_items()
    ha.service_store_fail = set()
    ha.service_store_enable = True
    ha.service_store = []
    try:
        my_predbat.fetch_octopus_sessions()
    finally:
        ha.service_store_enable = False
    if my_predbat.octopus_join_service_power_down is not True:
        print(f"ERROR: Expected octopus_join_service_power_down to be cached True after a successful join, got {my_predbat.octopus_join_service_power_down}")
        failed = True

    # Re-arm the same available event without resetting the cache, and make the mock report the
    # current service as failing - if the cache is respected, it's still the only one called.
    ha.dummy_items["event.octopus_energy_test_octoplus_saving_session_event"] = yaml.safe_load(session_sensor)
    my_predbat.octopus_last_joined_try = None
    ha.service_store_fail = {"octopus_energy/join_octoplus_power_down_session_event"}
    ha.service_store_enable = True
    ha.service_store = []
    try:
        my_predbat.fetch_octopus_sessions()
        service_result = ha.get_service_store()
    finally:
        ha.service_store_enable = False
        ha.service_store_fail = set()

    services_called = [svc[0] for svc in service_result]
    if "octopus_energy/join_octoplus_power_down_session_event" not in services_called:
        print(f"ERROR: Expected the cached current service to still be called to perform the join, got {services_called}")
        failed = True
    elif "octopus_energy/join_octoplus_saving_session_event" in services_called:
        print(f"ERROR: Expected no fallback/re-probe once the current service is cached as working, got {services_called}")
        failed = True
    else:
        print("  PASS: Cached current service used directly, no re-probe or fallback")

    if not failed:
        print("PASS: All join service fallback tests passed")

    my_predbat.octopus_last_joined_try = None
    my_predbat.octopus_join_service_power_down = None

    return failed


def test_trigger_callback_success_signal(my_predbat):
    """
    Test that UserInterface.trigger_callback() itself returns a real True/False success signal,
    not just the TestHAInterface mock used by test_saving_session_join_service_fallback.

    trigger_callback() is the production code HAInterface.call_service()'s loopback branch (used
    whenever websocket_active is False - standalone/Predbat.com/Docker installs with no linked HA,
    or transiently during a reconnect) delegates to. Before this fix it had no return statement at
    all, so it always returned None regardless of success - meaning octopus.py's
    `if not self.call_service_wrapper(...)` join-fallback logic would treat every loopback service
    call as "unavailable" and always fire the deprecated fallback service too, on every single join,
    indefinitely. This test exercises the real function directly so a regression here can't hide
    behind the mock the way it did before (issue raised in #4601 review).
    """
    print("Test trigger_callback returns a real success signal")
    failed = False

    result = run_async(my_predbat.trigger_callback({"domain": "switch", "service": "turn_on", "service_data": {}}))
    if result is not True:
        print(f"ERROR: Expected True for a matching EVENT_LISTEN_LIST entry, got {result}")
        failed = True
    else:
        print("  PASS: Matching listener returns True")

    result = run_async(my_predbat.trigger_callback({"domain": "octopus_energy", "service": "join_octoplus_power_down_session_event", "service_data": {}}))
    if result:
        print(f"ERROR: Expected a falsy result for a service with no matching listener (e.g. a third-party integration service loopback can't simulate), got {result}")
        failed = True
    else:
        print("  PASS: Unmatched service returns a falsy result")

    if not failed:
        print("PASS: All trigger_callback success signal tests passed")

    return failed


def test_saving_session_auto_join_toggle(my_predbat):
    """
    Test that the octopus_saving_auto_join switch controls whether available saving sessions are auto-joined
    Covers GitHub issue #4120
    """
    print("Test saving session auto-join toggle (issue #4120)")
    ha = my_predbat.ha_interface
    failed = False
    # The harness runs on the timezone in apps.yaml (Europe/London), not the machine's. Reading the
    # wall clock here gives a different date whenever the two are on opposite sides of midnight, and
    # load_free_slot() measures the slot against midnight_utc - so the slot lands before "today"
    # started and is dropped. Take the date from the clock the code under test is using.
    date_today = my_predbat.midnight_utc.strftime("%Y-%m-%d")
    tz_offset = int(my_predbat.midnight_utc.tzinfo.utcoffset(my_predbat.midnight_utc).total_seconds() / 3600)
    tz_offset = f"{tz_offset:02d}"

    # Use a fixed time reference before event to allow testing of pre-event lead hours.
    original_now_utc = my_predbat.now_utc
    now = datetime.fromisoformat(f"{date_today}T15:45:00+{tz_offset}:00")
    my_predbat.now_utc = now

    session_binary = f"""
state: off
current_joined_event_start: null
current_joined_event_end: null
current_joined_event_duration_in_minutes: null
next_joined_event_start: null
next_joined_event_end: null
next_joined_event_duration_in_minutes: null
icon: mdi:leaf
friendly_name: Octoplus Saving Session
"""

    session_sensor = f"""
state: '2025-01-23T12:10:11.108+{tz_offset}:00'
event_types: octopus_energy_all_octoplus_saving_sessions
event_type: octopus_energy_all_octoplus_saving_sessions
account_id: A-4DD6C5EE
available_events:
    - id: 9999
      start: '{date_today}T18:30:00+{tz_offset}:00'
      end: '{date_today}T19:30:00+{tz_offset}:00'
      duration_in_minutes: 60
      rewarded_octopoints: null
      octopoints_per_kwh: 500
      code: TEST123
joined_events: []
friendly_name: Octoplus Saving Session Events
"""

    def setup_items():
        ha.dummy_items.clear()
        ha.dummy_items["binary_sensor.octopus_energy_test_octoplus_saving_sessions"] = yaml.safe_load(session_binary)
        ha.dummy_items["event.octopus_energy_test_octoplus_saving_session_event"] = yaml.safe_load(session_sensor)
        ha.dummy_items["sensor.octopus_free_session"] = {}
        my_predbat.args["octopus_saving_session"] = "event.octopus_energy_test_octoplus_saving_session_event"
        my_predbat.args["octopus_free_session"] = "sensor.octopus_free_session"
        if "octopus_free_url" in my_predbat.args:
            del my_predbat.args["octopus_free_url"]
        my_predbat.args["octopus_saving_session_octopoints_per_penny"] = 10
        # Reset throttle so a join is attempted
        my_predbat.octopus_last_joined_try = None

    # Test 1: auto-join disabled -> no join
    print("  Test 1: octopus_saving_auto_join=False blocks the join")
    setup_items()
    my_predbat.expose_config("octopus_saving_auto_join", False, quiet=True)
    ha.service_store_enable = True
    ha.service_store = []
    my_predbat.fetch_octopus_sessions()
    service_result = ha.get_service_store()
    ha.service_store_enable = False

    join_calls = [svc for svc in service_result if "join" in svc[0]]
    if join_calls:
        print(f"ERROR: Expected no join when auto-join disabled, got {join_calls}")
        failed = True
    else:
        print("  PASS: Join skipped when octopus_saving_auto_join is False")

    # Test 2: auto-join enabled, lead-hours unset default -> join proceeds
    print("  Test 2: octopus_saving_auto_join=True allows the join")
    setup_items()
    my_predbat.expose_config("octopus_saving_auto_join", True, quiet=True)
    ha.service_store_enable = True
    ha.service_store = []
    my_predbat.fetch_octopus_sessions()
    service_result = ha.get_service_store()
    ha.service_store_enable = False

    join_calls = [svc for svc in service_result if "join" in svc[0]]
    if len(join_calls) != 1:
        print(f"ERROR: Expected 1 join when auto-join enabled, got {len(join_calls)}: {service_result}")
        failed = True
    else:
        print("  PASS: Join proceeds when octopus_saving_auto_join is True")

    # Test 3: auto-join disabled, event within configured lead hours -> no join
    print("  Test 3: octopus_saving_auto_join=False blocks the join despite time before event < octopus_saving_auto_join_lead_hours.")
    setup_items()
    my_predbat.expose_config("octopus_saving_auto_join", False, quiet=True)
    my_predbat.expose_config("octopus_saving_auto_join_lead_hours", 3, quiet=True)
    ha.service_store_enable = True
    ha.service_store = []
    my_predbat.fetch_octopus_sessions()
    service_result = ha.get_service_store()
    ha.service_store_enable = False

    join_calls = [svc for svc in service_result if "join" in svc[0]]
    if join_calls:
        print(f"ERROR: Expected no join when auto-join disabled, got {join_calls}")
        failed = True
    else:
        print("  PASS: Join skipped when octopus_saving_auto_join is False")

    # Test 4: auto-join enabled, lead hours set to 0 (immediate) -> join proceeds
    print("  Test 4: octopus_saving_auto_join=True with octopus_saving_auto_join_lead_hours=0 allows the join")
    setup_items()
    my_predbat.expose_config("octopus_saving_auto_join", True, quiet=True)
    my_predbat.expose_config("octopus_saving_auto_join_lead_hours", 0, quiet=True)
    ha.service_store_enable = True
    ha.service_store = []
    my_predbat.fetch_octopus_sessions()
    service_result = ha.get_service_store()
    ha.service_store_enable = False

    join_calls = [svc for svc in service_result if "join" in svc[0]]
    if len(join_calls) != 1:
        print(f"ERROR: Expected 1 join when immediate auto-join enabled, got {len(join_calls)}: {service_result}")
        failed = True
    else:
        print("  PASS: Join proceeds when octopus_saving_auto_join is True")

    # Test 5: auto-join enabled, event outside configured lead hours -> no join
    print("  Test 5: octopus_saving_auto_join=True with time before event > octopus_saving_auto_join_lead_hours skips the join")
    setup_items()
    my_predbat.expose_config("octopus_saving_auto_join", True, quiet=True)
    my_predbat.expose_config("octopus_saving_auto_join_lead_hours", 2, quiet=True)
    ha.service_store_enable = True
    ha.service_store = []
    my_predbat.fetch_octopus_sessions()
    service_result = ha.get_service_store()
    ha.service_store_enable = False

    join_calls = [svc for svc in service_result if "join" in svc[0]]
    if join_calls:
        print(f"ERROR: Expected no join when auto-join enabled time before event > octopus_saving_auto_join_lead_hours, got {join_calls}")
        failed = True
    else:
        print("  PASS: Join skipped when octopus_saving_auto_join is True and time before event > octopus_saving_auto_join_lead_hours")

    # Test 6: auto-join enabled, event within configured lead hours  -> join proceeds
    print("  Test 6: octopus_saving_auto_join=True with time before event < octopus_saving_auto_join_lead_hours allows the join")
    setup_items()
    my_predbat.expose_config("octopus_saving_auto_join", True, quiet=True)
    my_predbat.expose_config("octopus_saving_auto_join_lead_hours", 3, quiet=True)
    ha.service_store_enable = True
    ha.service_store = []
    my_predbat.fetch_octopus_sessions()
    service_result = ha.get_service_store()
    ha.service_store_enable = False

    join_calls = [svc for svc in service_result if "join" in svc[0]]
    if len(join_calls) != 1:
        print(f"ERROR: Expected 1 join when immediate auto-join enabled and time before event < octopus_saving_auto_join_lead_hours, got {len(join_calls)}: {service_result}")
        failed = True
    else:
        print("  PASS: Join proceeds when octopus_saving_auto_join is True and time before event < octopus_saving_auto_join_lead_hours")

    # Restore default state so we do not leak it to other tests
    my_predbat.expose_config("octopus_saving_auto_join", True, quiet=True)
    my_predbat.expose_config("octopus_saving_auto_join_lead_hours", 0, quiet=True)
    my_predbat.now_utc = original_now_utc
    my_predbat.octopus_last_joined_try = None

    return failed


def test_saving_session_custom_entity_no_rewrite_match(my_predbat):
    """
    Test that available_events is read from the configured entity even when its name
    does not match the binary_sensor -> event rewrite pattern (no '_sessions' substring),
    and no rewritten entity exists at all.
    Covers GitHub issue #4573
    """
    print("Test saving session with custom entity name that does not match the rewrite pattern (issue #4573)")
    ha = my_predbat.ha_interface
    failed = False
    # The harness runs on the timezone in apps.yaml (Europe/London), not the machine's. Reading the
    # wall clock here gives a different date whenever the two are on opposite sides of midnight, and
    # load_free_slot() measures the slot against midnight_utc - so the slot lands before "today"
    # started and is dropped. Take the date from the clock the code under test is using.
    date_today = my_predbat.midnight_utc.strftime("%Y-%m-%d")
    tz_offset = int(my_predbat.midnight_utc.tzinfo.utcoffset(my_predbat.midnight_utc).total_seconds() / 3600)
    tz_offset = f"{tz_offset:02d}"

    # Custom entity name bridging a saving session event. It has no '_sessions' substring
    # so the legacy binary_sensor -> event rewrite would point at a non-existent entity if
    # it were ever applied. joined_events is empty (nothing joined yet) but available_events
    # is populated - this is exactly the state auto-join needs to act on.
    session_binary = f"""
state: off
available_events:
    - id: 9999
      start: '{date_today}T18:00:00+{tz_offset}:00'
      end: '{date_today}T19:00:00+{tz_offset}:00'
      duration_in_minutes: 60
      rewarded_octopoints: null
      octopoints_per_kwh: 505
      code: EVENT_TEST
joined_events: []
friendly_name: Predbat Octopus Power Down For Predbat
"""

    saved_args = my_predbat.args.copy()
    try:
        ha.dummy_items.clear()
        ha.dummy_items["binary_sensor.predbat_octopus_power_down_for_predbat"] = yaml.safe_load(session_binary)
        ha.dummy_items["sensor.octopus_free_session"] = {}
        my_predbat.args["octopus_saving_session"] = "binary_sensor.predbat_octopus_power_down_for_predbat"
        my_predbat.args["octopus_free_session"] = "sensor.octopus_free_session"
        if "octopus_free_url" in my_predbat.args:
            del my_predbat.args["octopus_free_url"]
        if "octopus_saving_session_join" in my_predbat.args:
            del my_predbat.args["octopus_saving_session_join"]
        my_predbat.args["octopus_saving_session_octopoints_per_penny"] = 10
        # Reset throttle so a join is attempted
        my_predbat.octopus_last_joined_try = None

        ha.service_store_enable = True
        ha.service_store = []
        my_predbat.fetch_octopus_sessions()
        service_result = ha.get_service_store()
        ha.service_store_enable = False

        join_calls = [svc for svc in service_result if "join" in svc[0]]
        if len(join_calls) != 1:
            print(f"ERROR: Expected 1 join call reading available_events from the configured entity, got {len(join_calls)}: {service_result}")
            failed = True
        elif join_calls[0][1].get("entity_id") != "binary_sensor.predbat_octopus_power_down_for_predbat":
            print(f"ERROR: Expected join call to use the configured entity, got {join_calls[0][1]}")
            failed = True
        else:
            print("  PASS: available_events read from the configured entity despite no rewrite match")

        if not failed:
            print("PASS: Custom entity name (no rewrite match) auto-join test passed")
    finally:
        my_predbat.args = saved_args
        # Restore default throttle state so we do not leak it to other tests
        my_predbat.octopus_last_joined_try = None

    return failed


def test_saving_session_select_entity_join_defers_notify(my_predbat):
    """
    Test that the select-entity join path (octopus_saving_session_join, used by Octopus Energy
    Direct or similar) writes the select entity but sends no "joined" notification itself - the
    real join happens asynchronously on a later cycle (OctopusAPI's own select_event() ->
    process_commands() -> async_join_saving_session_events()), so notifying at write time would
    claim success before the join has even been attempted. Covers GitHub issue #4593.
    """
    print("Test select-entity join defers the joined notification (issue #4593)")
    ha = my_predbat.ha_interface
    failed = False
    # The harness runs on the timezone in apps.yaml (Europe/London), not the machine's. Reading the
    # wall clock here gives a different date whenever the two are on opposite sides of midnight, and
    # load_free_slot() measures the slot against midnight_utc - so the slot lands before "today"
    # started and is dropped. Take the date from the clock the code under test is using.
    date_today = my_predbat.midnight_utc.strftime("%Y-%m-%d")
    tz_offset = int(my_predbat.midnight_utc.tzinfo.utcoffset(my_predbat.midnight_utc).total_seconds() / 3600)
    tz_offset = f"{tz_offset:02d}"

    session_sensor = f"""
state: '2025-01-23T12:10:11.108+{tz_offset}:00'
account_id: A-4DD6C5EE
available_events:
    - id: 9999
      start: '{date_today}T18:30:00+{tz_offset}:00'
      end: '{date_today}T19:30:00+{tz_offset}:00'
      duration_in_minutes: 60
      rewarded_octopoints: null
      octopoints_per_kwh: 500
      code: TEST123
joined_events: []
friendly_name: Octoplus Saving Session Events
"""

    saved_args = my_predbat.args.copy()
    try:
        ha.dummy_items.clear()
        ha.dummy_items["event.octopus_energy_test_octoplus_saving_session_event"] = yaml.safe_load(session_sensor)
        ha.dummy_items["sensor.octopus_free_session"] = {}
        ha.dummy_items["select.predbat_saving_session_join"] = {"state": "", "attributes": {"options": []}}
        my_predbat.args["octopus_saving_session"] = "event.octopus_energy_test_octoplus_saving_session_event"
        my_predbat.args["octopus_saving_session_join"] = "select.predbat_saving_session_join"
        my_predbat.args["octopus_free_session"] = "sensor.octopus_free_session"
        if "octopus_free_url" in my_predbat.args:
            del my_predbat.args["octopus_free_url"]
        my_predbat.args["octopus_saving_session_octopoints_per_penny"] = 10
        my_predbat.octopus_last_joined_try = None

        ha.service_store_enable = True
        ha.service_store = []
        my_predbat.fetch_octopus_sessions()
        service_result = ha.get_service_store()
        ha.service_store_enable = False

        select_calls = [svc for svc in service_result if svc[0] == "select/select_option"]
        notify_calls = [svc for svc in service_result if svc[0] == "notify/notify"]
        if len(select_calls) != 1:
            print(f"ERROR: Expected 1 select_option call to queue the join, got {len(select_calls)}: {service_result}")
            failed = True
        elif select_calls[0][1].get("entity_id") != "select.predbat_saving_session_join" or select_calls[0][1].get("option") != "TEST123":
            print(f"ERROR: select_option call had unexpected args: {select_calls[0][1]}")
            failed = True
        elif notify_calls:
            print(f"ERROR: Expected no notification from the select-entity path (deferred to the real join), got {notify_calls}")
            failed = True
        else:
            print("PASS: select_option queued the join with no premature notification")
    finally:
        my_predbat.args = saved_args
        my_predbat.octopus_last_joined_try = None

    return failed


def test_saving_session_default_rate(my_predbat):
    """
    Test that saving sessions with no octopoints_per_kwh use the default rate
    from octopus_saving_session_rate config (flexibility API migration)
    """
    print("Test saving session default rate injection")
    ha = my_predbat.ha_interface
    failed = False
    # The harness runs on the timezone in apps.yaml (Europe/London), not the machine's. Reading the
    # wall clock here gives a different date whenever the two are on opposite sides of midnight, and
    # load_free_slot() measures the slot against midnight_utc - so the slot lands before "today"
    # started and is dropped. Take the date from the clock the code under test is using.
    date_today = my_predbat.midnight_utc.strftime("%Y-%m-%d")
    tz_offset = int(my_predbat.midnight_utc.tzinfo.utcoffset(my_predbat.midnight_utc).total_seconds() / 3600)
    tz_offset = f"{tz_offset:02d}"

    # Simulate new API format: joined events with no octopoints data
    session_binary = f"""
state: off
current_joined_event_start: '{date_today}T17:00:00+{tz_offset}:00'
current_joined_event_end: '{date_today}T18:00:00+{tz_offset}:00'
current_joined_event_duration_in_minutes: 60
next_joined_event_start: null
next_joined_event_end: null
next_joined_event_duration_in_minutes: null
icon: mdi:leaf
friendly_name: Octoplus Saving Session (A-TEST1234)
"""

    # Events with null octopoints_per_kwh — simulating new flexibility API
    # which does not return rewardPerKwhInOctoPoints
    session_sensor = f"""
state: '2026-03-23T12:00:00+{tz_offset}:00'
event_types: octopus_energy_all_octoplus_saving_sessions
event_type: octopus_energy_all_octoplus_saving_sessions
account_id: A-TEST1234
available_events: []
joined_events:
    - id: 2001
      start: '{date_today}T17:00:00+{tz_offset}:00'
      end: '{date_today}T18:00:00+{tz_offset}:00'
      duration_in_minutes: 60
      rewarded_octopoints: null
      octopoints_per_kwh: null
      code: FLEX-2001
friendly_name: Octoplus Saving Session Events
"""

    ha.dummy_items["binary_sensor.octopus_energy_a_test1234_octoplus_saving_sessions"] = yaml.safe_load(session_binary)
    ha.dummy_items["event.octopus_energy_a_test1234_octoplus_saving_session_event"] = yaml.safe_load(session_sensor)
    ha.dummy_items["sensor.octopus_free_session"] = {}
    my_predbat.args["octopus_saving_session"] = "event.octopus_energy_a_test1234_octoplus_saving_session_event"
    my_predbat.args["octopus_free_session"] = "sensor.octopus_free_session"
    if "octopus_free_url" in my_predbat.args:
        del my_predbat.args["octopus_free_url"]
    my_predbat.args["octopus_saving_session_octopoints_per_penny"] = 8
    my_predbat.args["octopus_saving_session_rate"] = 100  # 100 p/kWh default

    ha.service_store_enable = True
    ha.service_store = []
    octopus_free_slots, octopus_saving_slots = my_predbat.fetch_octopus_sessions()
    ha.service_store_enable = False

    # Should have saving slots with default rate injected
    # octopus_saving_session_rate=100 p/kWh used as fallback when octopoints_per_kwh is null
    if not octopus_saving_slots:
        print("ERROR: Expected saving slots with default rate, got none")
        failed = True
    else:
        slot = octopus_saving_slots[0]
        expected_rate = 100.0  # default_rate_pence (100) * octopoints_per_penny (8) / octopoints_per_penny (8) = 100 p/kWh
        if slot.get("rate") != expected_rate:
            print(f"ERROR: Expected default rate {expected_rate}, got {slot.get('rate')}")
            failed = True
        else:
            print(f"PASS: Default rate correctly injected for null octopoints: {expected_rate} p/kWh")

    return failed


def test_saving_session_malformed_first_joined_event(my_predbat):
    """
    A malformed joined event must not abort the cycle's rate parsing: the generic joined-event
    branch's except handler formats the raw start/end values, so a bad event FIRST in the joined
    list is logged and skipped while the good events after it still produce their slots.
    """
    print("Test malformed-first joined event is logged and skipped, not fatal")
    failed = False
    ha = my_predbat.ha_interface
    date_today = my_predbat.midnight_utc.strftime("%Y-%m-%d")
    tz_offset = int(my_predbat.midnight_utc.tzinfo.utcoffset(my_predbat.midnight_utc).total_seconds() / 3600)
    tz_offset = f"{tz_offset:02d}"
    my_predbat.args["octopus_saving_session_octopoints_per_penny"] = 10
    # The fixture apps.yaml points octopus_free_url at the live page - remove it so no test reaches the network
    for key in ("octopus_free_url", "octopus_free_electricity", "octopus_free_session", "octopus_saving_session"):
        my_predbat.args.pop(key, None)

    joined_start = "{}T17:00:00+{}:00".format(date_today, tz_offset)
    joined_end = "{}T18:00:00+{}:00".format(date_today, tz_offset)
    good_event = {"start": joined_start, "end": joined_end, "octopoints_per_kwh": 500}
    bad_event = {"start": "not-a-time", "end": "nope", "octopoints_per_kwh": 300}

    ha.dummy_items.clear()
    event_entity = "event.octopus_energy_a_12345678_octoplus_saving_session_event"
    # The bad event is FIRST in the joined list on purpose: the except handler must log the raw
    # values and carry on, not raise UnboundLocalError from try-bound names that were never bound
    ha.dummy_items[event_entity] = {"state": "off", "joined_events": [bad_event, good_event], "available_events": []}
    my_predbat.args["octopus_saving_session"] = event_entity
    octopus_free_slots, octopus_saving_slots = my_predbat.fetch_octopus_sessions()
    expected_slot = {"start": joined_start, "end": joined_end, "rate": 50.0, "state": False, "event_type": None}
    if octopus_saving_slots != [expected_slot]:
        print("ERROR: expecting the good slot {} to survive the malformed first event, got {}".format([expected_slot], octopus_saving_slots))
        failed = True
    if octopus_free_slots:
        print("ERROR: no free session is configured, got {}".format(octopus_free_slots))
        failed = True
    if my_predbat.octopus_saving_joined_events != [bad_event, good_event]:
        print("ERROR: the joined events should be kept whole, got {}".format(my_predbat.octopus_saving_joined_events))
        failed = True

    return failed


def test_saving_session_entity_regex_power_rename(my_predbat):
    """
    Test that the octopus_saving_session/octopus_free_session apps.yaml 're:' patterns
    match both the deprecated saving-session/free-electricity entity names and the
    replacement Power Down/Power Up entity names introduced by Octopus integration
    v19.0.0, and that each pattern does not cross-match the other event type.
    Covers GitHub issue #4548 point 2.
    """
    print("Test octopus_saving_session/octopus_free_session entity regex Power Down/Up rename (issue #4548 point 2)")
    failed = False

    saving_pattern = "re:(event.octopus_energy([0-9a-z_]+|)_(saving_session_events?|power_down_events))"
    free_pattern = "re:(event.octopus_energy_([0-9a-z_]+|)_octoplus_(free_electricity_session_events|power_up_events))"

    cases = [
        # (arg, pattern, state_keys, expected_match, description)
        ("octopus_saving_session", saving_pattern, ["event.octopus_energy_a4dd6c5ee_octoplus_saving_session_events"], "event.octopus_energy_a4dd6c5ee_octoplus_saving_session_events", "deprecated saving-session entity"),
        ("octopus_saving_session", saving_pattern, ["event.octopus_energy_a4dd6c5ee_octoplus_power_down_events"], "event.octopus_energy_a4dd6c5ee_octoplus_power_down_events", "new Power Down entity"),
        ("octopus_saving_session", saving_pattern, ["event.octopus_energy_a4dd6c5ee_octoplus_power_up_events"], None, "Power Up entity must not match the saving-session/Power Down pattern"),
        ("octopus_free_session", free_pattern, ["event.octopus_energy_a4dd6c5ee_octoplus_free_electricity_session_events"], "event.octopus_energy_a4dd6c5ee_octoplus_free_electricity_session_events", "deprecated free-electricity entity"),
        ("octopus_free_session", free_pattern, ["event.octopus_energy_a4dd6c5ee_octoplus_power_up_events"], "event.octopus_energy_a4dd6c5ee_octoplus_power_up_events", "new Power Up entity"),
        ("octopus_free_session", free_pattern, ["event.octopus_energy_a4dd6c5ee_octoplus_power_down_events"], None, "Power Down entity must not match the free-session/Power Up pattern"),
    ]

    for arg, pattern, state_keys, expected, description in cases:
        matched, resolved = my_predbat.resolve_arg_re(arg, pattern, state_keys)
        if expected is None:
            if matched:
                print(f"ERROR: {description} - expected no match, got {resolved}")
                failed = True
            else:
                print(f"PASS: {description} correctly did not match")
        else:
            if not matched or resolved != expected:
                print(f"ERROR: {description} - expected {expected}, got matched={matched} resolved={resolved}")
                failed = True
            else:
                print(f"PASS: {description} resolved to {resolved}")

    return failed


def test_templates_ship_octopus_free_session(my_predbat):
    """
    Test that every apps.yaml template that ships an octopus_saving_session entry also ships an
    octopus_free_session entry, and that both patterns match the event entity under its old name and under
    the name Octopus Energy integration v19.0.0 gave it (the old names are kept only until January 2027).
    Without it Octopus free electricity / Power Up events never get their 0p rate in the plan, and Power Down
    events are neither joined nor planned for.
    Covers GitHub issue #5912 (the Tesla templates had the saving-session block but not this one) and #7022.
    """
    print("Test apps.yaml templates ship octopus_free_session alongside octopus_saving_session (issue #5912)")
    failed = False

    templates_dir = os.path.join(os.path.dirname(os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))), "templates")
    saving_line = re.compile(r"^\s+octopus_saving_session:\s*'([^']*)'", re.MULTILINE)
    free_line = re.compile(r"^\s+octopus_free_session:\s*'([^']*)'", re.MULTILINE)
    free_entities = ["event.octopus_energy_a4dd6c5ee_octoplus_free_electricity_session_events", "event.octopus_energy_a4dd6c5ee_octoplus_power_up_events"]
    saving_entities = ["event.octopus_energy_a4dd6c5ee_octoplus_saving_session_events", "event.octopus_energy_a4dd6c5ee_octoplus_power_down_events"]
    power_down_entity = saving_entities[1]

    checked = 0
    for name in sorted(os.listdir(templates_dir)):
        if not name.endswith(".yaml"):
            continue
        with open(os.path.join(templates_dir, name), encoding="utf-8") as handle:
            text = handle.read()
        saving_match = saving_line.search(text)
        if not saving_match:
            continue
        checked += 1
        saving_pattern = saving_match.group(1)
        for entity in saving_entities:
            if not my_predbat.resolve_arg_re("octopus_saving_session", saving_pattern, [entity])[0]:
                print(f"ERROR: {name} octopus_saving_session pattern {saving_pattern} does not match {entity}")
                failed = True
        match = free_line.search(text)
        if not match:
            print(f"ERROR: {name} ships octopus_saving_session but not octopus_free_session")
            failed = True
            continue
        pattern = match.group(1)
        for entity in free_entities:
            if not my_predbat.resolve_arg_re("octopus_free_session", pattern, [entity])[0]:
                print(f"ERROR: {name} octopus_free_session pattern {pattern} does not match {entity}")
                failed = True
        if my_predbat.resolve_arg_re("octopus_free_session", pattern, [power_down_entity])[0]:
            print(f"ERROR: {name} octopus_free_session pattern {pattern} cross-matches the Power Down entity")
            failed = True

    if checked < 10:
        print(f"ERROR: expected the templates to be found and checked, only saw {checked}")
        failed = True
    elif not failed:
        print(f"PASS: {checked} templates ship a working octopus_free_session alongside octopus_saving_session")

    return failed


def test_templates_do_not_watch_octopus_saving_session(my_predbat):
    """
    Test that no shipped template, the example apps.yaml or the watch list docs put octopus_saving_session or
    car_charging_soc in watch_list.
    Predbat reads both on every update cycle, so watching them only forces out-of-phase replans - and a car SoC
    from a cloud integration changes while the car is out driving.
    Covers GitHub issue #6106 (givenergy_ems.yaml shipped both entries live, every other template as a commented example).
    """
    print("Test apps.yaml templates and docs do not watch octopus_saving_session or car_charging_soc (issue #6106)")
    failed = False

    repo_dir = os.path.dirname(os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))))
    templates_dir = os.path.join(repo_dir, "templates")
    watch_entry = re.compile(r"^\s*(#\s*)?-\s*['\"]?(\{octopus_saving_session\}|\+\[car_charging_soc\])['\"]?(?:\s+#.*)?\s*$", re.MULTILINE)

    # The check itself: finds live and commented watch_list entries, leaves the sensor regex and car config that Predbat does read
    for sample, expected in [
        ("  watch_list:\n    - '{octopus_saving_session}'\n", True),
        ("  #  - '{octopus_saving_session}'\n", True),
        ("  #  - '{octopus_saving_session}'  # example only\n", True),
        ("  octopus_saving_session: 're:(event.octopus_energy_saving_session_events)'\n", False),
        ("  watch_list:\n    - '+[car_charging_soc]'\n", True),
        ('  #   - "+[car_charging_soc]"\n', True),
        ("  car_charging_soc:\n    - 'sensor.myenergi_my_car_soc'\n", False),
    ]:
        if bool(watch_entry.search(sample)) != expected:
            print(f"ERROR: watch entry pattern gave {not expected} for {sample!r}")
            failed = True

    paths = [os.path.join(templates_dir, name) for name in sorted(os.listdir(templates_dir)) if name.endswith(".yaml")]
    docs_dir = os.path.join(repo_dir, "docs")
    paths += [os.path.join(repo_dir, "apps", "predbat", "config", "apps.yaml")]
    paths += [os.path.join(docs_dir, name) for name in sorted(os.listdir(docs_dir)) if name.startswith("apps-yaml") and name.endswith(".md")]
    for path in paths:
        with open(path, encoding="utf-8") as handle:
            text = handle.read()
        for match in watch_entry.finditer(text):
            print(f"ERROR: {os.path.relpath(path, repo_dir)} lists {match.group(2)} in watch_list")
            failed = True

    if len(paths) < 12:
        print(f"ERROR: expected the templates to be found and checked, only saw {len(paths)} files")
        failed = True
    elif not failed:
        print(f"PASS: none of {len(paths)} files list octopus_saving_session or car_charging_soc in watch_list")

    return failed


def test_saving_session_zero_octopoints_joined_is_free_slot(my_predbat):
    """
    Test that the free/saving split is driven by eventType, not by the reward value.
    Covers GitHub issue #4851.

    Octopus publishes Power Up and Power Down through the same savingSessions feed and tells them
    apart with eventType: TURN_DOWN (reduce, rewarded), WEEKEND_HAPPY_HOUR (earned free import hour,
    reward 0), TURN_UP (increase, rewarded). Only WEEKEND_HAPPY_HOUR is free.

    The reward value cannot stand in for the type: a TURN_DOWN reporting 0 would be zeroed on IMPORT,
    making Predbat grid-charge through a session where the user is meant to be reducing import.
    """
    print("Test joined session free/saving split keys on eventType (issue #4851)")
    ha = my_predbat.ha_interface
    failed = False
    # The harness runs on the timezone in apps.yaml (Europe/London), not the machine's. Reading the
    # wall clock here gives a different date whenever the two are on opposite sides of midnight, and
    # load_free_slot() measures the slot against midnight_utc - so the slot lands before "today"
    # started and is dropped. Take the date from the clock the code under test is using.
    date_today = my_predbat.midnight_utc.strftime("%Y-%m-%d")
    tz_offset = int(my_predbat.midnight_utc.tzinfo.utcoffset(my_predbat.midnight_utc).total_seconds() / 3600)
    tz_offset = f"{tz_offset:02d}"

    session_binary = """
state: off
current_joined_event_start: null
current_joined_event_end: null
current_joined_event_duration_in_minutes: null
next_joined_event_start: null
next_joined_event_end: null
next_joined_event_duration_in_minutes: null
icon: mdi:leaf
friendly_name: Octoplus Saving Session
"""

    def run(joined_yaml):
        session_sensor = f"""
state: '2025-01-23T12:10:11.108+{tz_offset}:00'
event_types: octopus_energy_all_octoplus_saving_sessions
event_type: octopus_energy_all_octoplus_saving_sessions
account_id: A-4DD6C5EE
available_events: []
joined_events:
{joined_yaml}
friendly_name: Octoplus Saving Session Events
"""
        ha.dummy_items.clear()
        ha.dummy_items["binary_sensor.octopus_energy_test_octoplus_saving_sessions"] = yaml.safe_load(session_binary)
        ha.dummy_items["event.octopus_energy_test_octoplus_saving_session_event"] = yaml.safe_load(session_sensor)
        ha.dummy_items["sensor.octopus_free_session"] = {}
        my_predbat.args["octopus_saving_session"] = "event.octopus_energy_test_octoplus_saving_session_event"
        my_predbat.args["octopus_free_session"] = "sensor.octopus_free_session"
        if "octopus_free_url" in my_predbat.args:
            del my_predbat.args["octopus_free_url"]
        my_predbat.args["octopus_saving_session_octopoints_per_penny"] = 10
        return my_predbat.fetch_octopus_sessions()

    happy_hour = f"""    - id: 5797
      start: '{date_today}T11:00:00+{tz_offset}:00'
      end: '{date_today}T12:00:00+{tz_offset}:00'
      duration_in_minutes: 60
      rewarded_octopoints: null
      octopoints_per_kwh: 0
      event_type: WEEKEND_HAPPY_HOUR"""
    turn_down_rewarded = f"""    - id: 5798
      start: '{date_today}T17:00:00+{tz_offset}:00'
      end: '{date_today}T18:00:00+{tz_offset}:00'
      duration_in_minutes: 60
      rewarded_octopoints: null
      octopoints_per_kwh: 500
      event_type: TURN_DOWN"""

    # Test 1: a joined Happy Hour becomes a free slot; a rewarded TURN_DOWN alongside it stays a
    # saving slot. Both arrive in the same joined_events list.
    print("  Test 1: WEEKEND_HAPPY_HOUR is free, TURN_DOWN is a saving slot")
    octopus_free_slots, octopus_saving_slots = run(happy_hour + "\n" + turn_down_rewarded)

    expected_free = [{"start": "{}T11:00:00+{}:00".format(date_today, tz_offset), "end": "{}T12:00:00+{}:00".format(date_today, tz_offset), "rate": 0}]
    expected_saving = [{"start": "{}T17:00:00+{}:00".format(date_today, tz_offset), "end": "{}T18:00:00+{}:00".format(date_today, tz_offset), "rate": 50.0, "state": False, "event_type": "TURN_DOWN"}]
    if json.dumps(octopus_free_slots) != json.dumps(expected_free):
        print("ERROR: Expecting free slots {} got {}".format(expected_free, octopus_free_slots))
        failed = 1
    if json.dumps(octopus_saving_slots) != json.dumps(expected_saving):
        print("ERROR: Expecting saving slots {} got {}".format(expected_saving, octopus_saving_slots))
        failed = 1

    # The free slot must zero the import rate for exactly its hour and nothing else
    rate_import_replicated = {}
    my_predbat.rate_import = {n: 30.0 for n in range(-24 * 60, 48 * 60)}
    my_predbat.load_free_slot(octopus_free_slots, my_predbat.rate_import, export=False, rate_replicate=rate_import_replicated)
    zeroed = sorted(minute for minute in range(-24 * 60, 48 * 60) if my_predbat.rate_import[minute] == 0)
    others = [minute for minute in range(-24 * 60, 48 * 60) if my_predbat.rate_import[minute] not in (0, 30.0)]
    if len(zeroed) != 60:
        print("ERROR: Free slot - expecting 60 minutes at rate 0, got {}".format(len(zeroed)))
        failed = 1
    elif zeroed != list(range(zeroed[0], zeroed[0] + 60)):
        print("ERROR: Free slot - expecting one contiguous hour, got a gap in {}".format(zeroed))
        failed = 1
    elif others:
        print("ERROR: Free slot - minutes outside the session were changed: {}".format(others[:5]))
        failed = 1
    elif rate_import_replicated.get(zeroed[0]) != "saving":
        print("ERROR: Free slot - expecting the replicate reason to be marked, got {}".format(rate_import_replicated.get(zeroed[0])))
        failed = 1

    # Test 2: a TURN_DOWN reporting 0 must NOT be treated as free. This is the case the reward value
    # alone cannot distinguish, and getting it wrong makes Predbat import at full price believing it
    # is free, through a session where it should be reducing import.
    print("  Test 2: A TURN_DOWN reporting zero reward is not free")
    zero_turn_down = happy_hour.replace("event_type: WEEKEND_HAPPY_HOUR", "event_type: TURN_DOWN")
    octopus_free_slots, _ = run(zero_turn_down)
    if octopus_free_slots:
        print("ERROR: A zero-reward TURN_DOWN must not become a free slot, got {}".format(octopus_free_slots))
        failed = 1

    # Test 3: TURN_UP is a rewarded increase event, not free import
    print("  Test 3: TURN_UP is not free")
    turn_up = turn_down_rewarded.replace("event_type: TURN_DOWN", "event_type: TURN_UP")
    octopus_free_slots, octopus_saving_slots = run(turn_up)
    if octopus_free_slots:
        print("ERROR: TURN_UP must not become a free slot, got {}".format(octopus_free_slots))
        failed = 1
    expected_turn_up = [{"start": "{}T17:00:00+{}:00".format(date_today, tz_offset), "end": "{}T18:00:00+{}:00".format(date_today, tz_offset), "rate": 50.0, "state": False, "event_type": "TURN_UP"}]
    if json.dumps(octopus_saving_slots) != json.dumps(expected_turn_up):
        print("ERROR: Expecting TURN_UP saving slots {} got {}".format(expected_turn_up, octopus_saving_slots))
        failed = 1

    # Test 3b: a TURN_UP is priced the opposite way to a TURN_DOWN (#6470) - the reward comes off import
    # (here taking it below zero, as the 50p reward is bigger than the 30p tariff) and off export, and
    # load_scaling_saving (which assumes the household cuts usage) is not applied. A TURN_DOWN over the
    # same hour, priced alongside it, still adds the reward and still applies the load scaling.
    print("  Test 3b: TURN_UP subtracts the reward from import and export, TURN_DOWN adds it")
    saved_scaling = (my_predbat.load_scaling_saving, my_predbat.load_scaling_dynamic)
    try:
        my_predbat.load_scaling_saving = 0.7
        for event_type, sign, scaled in (("TURN_UP", -1, False), ("TURN_DOWN", 1, True)):
            slots = [dict(expected_turn_up[0], event_type=event_type)]
            import_rates = {n: 30.0 for n in range(-24 * 60, 48 * 60)}
            export_rates = {n: 15.0 for n in range(-24 * 60, 48 * 60)}
            my_predbat.load_scaling_dynamic = {}
            import_replicated = {}
            my_predbat.load_saving_slot(slots, import_rates, export=False, rate_replicate=import_replicated)
            my_predbat.load_saving_slot(slots, export_rates, export=True, rate_replicate={})
            session = [minute for minute in import_rates if import_rates[minute] != 30.0]
            if len(session) != 60 or session != list(range(session[0], session[0] + 60)):
                print("ERROR: {} - expecting one contiguous hour of changed import rates, got {} minutes".format(event_type, len(session)))
                failed = 1
                continue
            minute = session[0]
            if import_rates[minute] != 30.0 + sign * 50.0 or export_rates[minute] != 15.0 + sign * 50.0:
                print("ERROR: {} - expecting import {} and export {}, got {} and {}".format(event_type, 30.0 + sign * 50.0, 15.0 + sign * 50.0, import_rates[minute], export_rates[minute]))
                failed = 1
            if [m for m in export_rates if export_rates[m] != 15.0] != session:
                print("ERROR: {} - export rates changed outside the session hour".format(event_type))
                failed = 1
            if import_replicated.get(minute) != "saving":
                print("ERROR: {} - expecting the session minutes to be tagged saving, got {}".format(event_type, import_replicated.get(minute)))
                failed = 1
            if (minute in my_predbat.load_scaling_dynamic) != scaled:
                print("ERROR: {} - load_scaling_saving applied {} expected {}".format(event_type, minute in my_predbat.load_scaling_dynamic, scaled))
                failed = 1
    finally:
        my_predbat.load_scaling_saving, my_predbat.load_scaling_dynamic = saved_scaling

    # Test 4: no eventType at all (older API, or a feed that does not carry it) - fall through to the
    # existing behaviour rather than guessing from the reward
    print("  Test 4: A missing eventType does not create a free slot")
    no_type = happy_hour.replace("\n      event_type: WEEKEND_HAPPY_HOUR", "")
    octopus_free_slots, _ = run(no_type)
    if octopus_free_slots:
        print("ERROR: A missing eventType must not become a free slot, got {}".format(octopus_free_slots))
        failed = 1

    return failed


def test_saving_session_legacy_html_fallback(my_predbat):
    """
    Test the legacy HTML fallback for Octopus free sessions: when the configured octopus_free_url
    answers with something that is not JSON, download_octopus_free() falls back to
    download_octopus_free_legacy(), which scrapes the announcement lines and builds the free slots
    with create_free_session_simple(). Covers both functions end to end, plus their defensive
    branches: the empty-payload guard, the 12am adjustment, the unrecognised month and the
    out-of-range hour that drops a line instead of failing the whole fetch.
    """
    print("Test legacy HTML fallback for free sessions")
    failed = False
    now = my_predbat.now_utc
    # The legacy page announces sessions as "1-3pm, Monday 7th September"; the weekday name is
    # derived from the calendar so the fixture never hardcodes one.
    weekday = datetime(now.year, 9, 7).strftime("%A")
    legacy_html = "\n".join(
        [
            "",
            "Last Free Electricity Session: DOUBLE Session 1-3pm, {} 7th September".format(weekday),
            "Free Electricity: {} 7th September 10am-11am".format(weekday),
            # The pm adjustment turns the end hour 12 into 24:00 - the session build must fail and the
            # line be dropped rather than take the whole fetch down with it
            "Last Free Electricity Session: DOUBLE Session 10-12pm, {} 7th September".format(weekday),
        ]
    )
    saved_args = my_predbat.args.copy()
    try:
        with patch.object(my_predbat, "download_octopus_free_func", return_value=legacy_html):
            # The fixture apps.yaml points octopus_free_url at the live page - override it so the
            # patched downloader is the only source and no test reaches the network
            my_predbat.args["octopus_free_url"] = "https://octopus.energy/legacy-free-sessions"
            for key in ("octopus_free_session", "octopus_saving_session", "octopus_free_electricity"):
                my_predbat.args.pop(key, None)
            octopus_free_slots, octopus_saving_slots = my_predbat.fetch_octopus_sessions()
    finally:
        my_predbat.args = saved_args
    if len(octopus_free_slots) != 2:
        print("ERROR: The legacy fallback should keep the two parsable sessions and drop the out-of-range one, got {}".format(octopus_free_slots))
        failed = 1
    else:
        for slot, expected_hours in ((octopus_free_slots[0], (13, 15)), (octopus_free_slots[1], (10, 11))):
            start = str2time(slot["start"])
            end = str2time(slot["end"])
            # "1-3pm" is pm-adjusted to 13:00-15:00; "10am-11am" has no pm to adjust. Both build a
            # 7th September session in the harness timezone (Europe/London, BST in September).
            if start.hour != expected_hours[0] or end.hour != expected_hours[1] or start.month != 9 or start.day != 7:
                print("ERROR: Legacy session expected hours {}, got {}-{}".format(expected_hours, start, end))
                failed = 1
            if slot["rate"] != 0.0 or start.utcoffset() != timedelta(hours=1):
                print("ERROR: Legacy session should be rate 0.0 and BST (+01:00), got rate {} offset {}".format(slot["rate"], start.utcoffset()))
                failed = 1
    if octopus_saving_slots:
        print("ERROR: No saving session is configured, expecting none, got {}".format(octopus_saving_slots))
        failed = 1

    # The 12am adjustment: a 12-12am session is midnight-to-midnight (hour 0), not noon
    session = my_predbat.create_free_session_simple(12, 12, "am", 7, "September")
    if session is None:
        print("ERROR: The 12am adjustment should build a session, got None")
        failed = 1
    else:
        start = str2time(session["start"])
        end = str2time(session["end"])
        if start.hour != 0 or end.hour != 0 or start != end:
            print("ERROR: 12-12am should be midnight to midnight, got {}-{}".format(start, end))
            failed = 1

    # An unrecognised month name drops the session rather than raising
    if my_predbat.create_free_session_simple(10, 12, "pm", 7, "Smarch") is not None:
        print("ERROR: An unrecognised month should drop the session, got one")
        failed = 1

    # The empty-payload guard returns an empty list without parsing
    if my_predbat.download_octopus_free_legacy("") != []:
        print("ERROR: An empty payload should return an empty session list")
        failed = 1

    return failed


def test_saving_session_flexibility_api_payload(my_predbat):
    """
    Test the branches of OctopusAPI.get_saving_session_data() the joined-event happy path never
    reaches: an available event whose reward is null falls back to the configured default rate, a
    joined event with unparseable dates is skipped by the active-session check without losing the
    session, and the flexibility API's free-electricity events are published and active-checked
    the same way.
    """
    print("Test flexibility API payload branches")
    ha = my_predbat.ha_interface
    failed = False
    my_predbat.args["octopus_saving_session_octopoints_per_penny"] = 10
    my_predbat.args["octopus_saving_session_rate"] = 100
    api = OctopusAPI(my_predbat, key="test-key", account_id="test-account", automatic=False)
    # The active-session check compares against the component's own wall clock, so derive every
    # timestamp from it rather than the fixture clock; the hour of margin keeps the comparisons
    # stable while the clock advances between the capture and the check.
    now = api.now_utc_exact
    start_now = now.strftime("%Y-%m-%dT%H:%M:%S%z")
    start_active = (now - timedelta(hours=1)).strftime("%Y-%m-%dT%H:%M:%S%z")
    end_active = (now + timedelta(hours=1)).strftime("%Y-%m-%dT%H:%M:%S%z")
    end_future = (now + timedelta(days=5)).strftime("%Y-%m-%dT%H:%M:%S%z")
    api.saving_sessions = {
        "events": [
            # A null reward must fall back to the configured default (100 p/kWh x 10 octopoints/penny)
            {"id": "ev-null", "code": "CODE-NULL", "startAt": start_now, "endAt": end_future, "rewardPerKwhInOctoPoints": None, "eventType": "TURN_DOWN"},
        ],
        "account": {
            "hasJoinedCampaign": True,
            "joinedEvents": [
                # Unparseable dates: the active-session check must survive the TypeError, not lose the session
                {"eventId": "ev-bad", "startAt": "not-a-date", "endAt": "not-a-date"},
                {"eventId": "ev-active", "startAt": start_active, "endAt": end_active, "eventType": "TURN_DOWN"},
            ],
        },
    }
    api.free_electricity_events = [
        {"startAt": "not-a-date", "endAt": "not-a-date", "code": None},
        {"startAt": start_active, "endAt": end_active, "code": "FREE-ACTIVE"},
    ]
    available_events, joined_events = api.get_saving_session_data()
    expected_available = [{"start": start_now, "end": end_future, "octopoints_per_kwh": 1000, "code": "CODE-NULL", "id": "ev-null", "event_type": "TURN_DOWN"}]
    if available_events != expected_available:
        print("ERROR: A null reward should fall back to the configured default rate, got {}".format(available_events))
        failed = 1
    expected_joined = [
        {"start": "not-a-date", "end": "not-a-date", "octopoints_per_kwh": 1000, "id": "ev-bad", "code": None, "event_type": None},
        {"start": start_active, "end": end_active, "octopoints_per_kwh": 1000, "id": "ev-active", "code": None, "event_type": "TURN_DOWN"},
    ]
    if joined_events != expected_joined:
        print("ERROR: Expecting the joined events {}, got {}".format(expected_joined, joined_events))
        failed = 1
    # The unparseable joined event must not stop the active-session detection: the sensor is on
    saving_sensor = api.get_entity_name("binary_sensor", "saving_session")
    if ha.get_state(saving_sensor) != "on":
        print("ERROR: An active joined event should set the saving session sensor on, got {}".format(ha.get_state(saving_sensor)))
        failed = 1
    if ha.get_state(saving_sensor, attribute="joined_events") != expected_joined:
        print("ERROR: Published joined_events should be {}".format(expected_joined))
        failed = 1
    join_select = api.get_entity_name("select", "saving_session_join")
    if ha.get_state(join_select, attribute="options") != ["CODE-NULL"]:
        print("ERROR: The join selector should offer the available event's code, got {}".format(ha.get_state(join_select, attribute="options")))
        failed = 1
    # The free-electricity feed publishes both events and detects the active one the same way
    free_sensor = api.get_entity_name("sensor", "free_electricity")
    if ha.get_state(free_sensor) != "on":
        print("ERROR: An active free event should set the free electricity sensor on, got {}".format(ha.get_state(free_sensor)))
        failed = 1
    expected_free = [
        {"start": "not-a-date", "end": "not-a-date", "code": None, "rate": 0},
        {"start": start_active, "end": end_active, "code": "FREE-ACTIVE", "rate": 0},
    ]
    if ha.get_state(free_sensor, attribute="events") != expected_free:
        print("ERROR: Published free events should be {}".format(expected_free))
        failed = 1
    return failed


def test_saving_session_fetch_fallback_and_malformed(my_predbat):
    """
    Test the fetch_octopus_sessions() paths the mainline fixtures never reach: the free-session
    entity event starting within three days is logged with its decoded times, a configured legacy
    binary_sensor entity that carries neither attribute falls back to the rewritten event entity,
    and malformed joined times are skipped individually - a bad Weekend Happy Hour and a bad plain
    event are each dropped without losing the good session in the same list.
    """
    print("Test fetch fallback and malformed joined events")
    ha = my_predbat.ha_interface
    failed = False
    date_today = my_predbat.midnight_utc.strftime("%Y-%m-%d")
    tz_offset = int(my_predbat.midnight_utc.tzinfo.utcoffset(my_predbat.midnight_utc).total_seconds() / 3600)
    tz_offset = f"{tz_offset:02d}"
    date_tomorrow = (my_predbat.midnight_utc + timedelta(days=1)).strftime("%Y-%m-%d")
    my_predbat.args["octopus_saving_session_octopoints_per_penny"] = 10

    # Phase A: a free-session event starting within three days of the fixture clock is returned
    ha.dummy_items.clear()
    free_entity = "event.octopus_energy_a_12345678_octoplus_free_electricity_session_events"
    free_start = "{}T18:30:00+{}:00".format(date_tomorrow, tz_offset)
    free_end = "{}T19:30:00+{}:00".format(date_tomorrow, tz_offset)
    ha.dummy_items[free_entity] = {"events": [{"id": 5798, "code": None, "start": free_start, "end": free_end}]}
    # The fixture apps.yaml points octopus_free_url at the live page - remove it so no test reaches
    # the network
    for key in ("octopus_free_url", "octopus_saving_session", "octopus_free_electricity"):
        my_predbat.args.pop(key, None)
    my_predbat.args["octopus_free_session"] = free_entity
    octopus_free_slots, octopus_saving_slots = my_predbat.fetch_octopus_sessions()
    expected_free = [{"start": free_start, "end": free_end, "rate": 0}]
    if octopus_free_slots != expected_free:
        print("ERROR: Phase A - expecting the free slot {}, got {}".format(expected_free, octopus_free_slots))
        failed = 1
    if octopus_saving_slots:
        print("ERROR: Phase A - no saving session is configured, got {}".format(octopus_saving_slots))
        failed = 1

    # Phase B: the configured binary_sensor entity carries neither attribute - the fetch must adopt
    # the rewritten event entity's joined events instead of reporting nothing. The entity is absent from
    # the mock HA, so the test drives the absent-entity path that TestHAInterface maps to the caller's
    # default (_ATTRIBUTE_UNSET); a present-but-attribute-less entity would yield "" under the harness,
    # while in production both cases take the same fallback.
    ha.dummy_items.clear()
    legacy_entity = "binary_sensor.octopus_energy_a_12345678_octoplus_saving_sessions"
    fallback_entity = "event.octopus_energy_a_12345678_octoplus_saving_session_events"
    joined_start = "{}T17:00:00+{}:00".format(date_today, tz_offset)
    joined_end = "{}T18:00:00+{}:00".format(date_today, tz_offset)
    good_event = {"start": joined_start, "end": joined_end, "octopoints_per_kwh": 500}
    ha.dummy_items[fallback_entity] = {"state": "off", "joined_events": [good_event], "available_events": []}
    my_predbat.args.pop("octopus_free_session", None)
    my_predbat.args["octopus_saving_session"] = legacy_entity
    octopus_free_slots, octopus_saving_slots = my_predbat.fetch_octopus_sessions()
    expected_slot = {"start": joined_start, "end": joined_end, "rate": 50.0, "state": False, "event_type": None}
    if octopus_saving_slots != [expected_slot]:
        print("ERROR: Phase B - expecting the adopted slot {}, got {}".format([expected_slot], octopus_saving_slots))
        failed = 1
    if octopus_free_slots:
        print("ERROR: Phase B - no free session is configured, got {}".format(octopus_free_slots))
        failed = 1
    if my_predbat.octopus_saving_joined_events != [good_event]:
        print("ERROR: Phase B - the joined events should be kept for the History view, got {}".format(my_predbat.octopus_saving_joined_events))
        failed = 1

    # Phase C: malformed joined times are skipped individually - the good session in the same list
    # survives, and the bad ones are kept in the joined-events record
    ha.dummy_items.clear()
    event_entity = "event.octopus_energy_a_12345678_octoplus_saving_session_event"
    typed_good = dict(good_event, event_type="TURN_DOWN")
    bad_happy = {"start": "not-a-time", "end": "nope", "octopoints_per_kwh": None, "event_type": "WEEKEND_HAPPY_HOUR"}
    bad_plain = {"start": "not-a-time", "end": "nope", "octopoints_per_kwh": 300}
    # The list order is load-bearing: octopus.py's generic joined-event branch binds start_time/end_time
    # inside its try and its except handler references both, so a malformed event first would raise an
    # uncaught UnboundLocalError that propagates out of fetch_octopus_sessions, aborting the cycle's rate
    # fetch. The good event first masks that production bug (the fix is held for maintainer sign-off).
    # The entity state is seeded "on" so the trailing "if state:" log branch is covered here too.
    ha.dummy_items[event_entity] = {"state": "on", "joined_events": [typed_good, bad_happy, bad_plain], "available_events": []}
    my_predbat.args["octopus_saving_session"] = event_entity
    octopus_free_slots, octopus_saving_slots = my_predbat.fetch_octopus_sessions()
    expected_typed_slot = dict(expected_slot, event_type="TURN_DOWN", state=True)
    if octopus_saving_slots != [expected_typed_slot]:
        print("ERROR: Phase C - expecting the good slot {}, got {}".format([expected_typed_slot], octopus_saving_slots))
        failed = 1
    if octopus_free_slots:
        print("ERROR: Phase C - the malformed Happy Hour must not become a free slot, got {}".format(octopus_free_slots))
        failed = 1
    if my_predbat.octopus_saving_joined_events != [typed_good, bad_happy, bad_plain]:
        print("ERROR: Phase C - the joined events should be kept whole, got {}".format(my_predbat.octopus_saving_joined_events))
        failed = 1

    return failed


def test_saving_session_load_slot_injection(my_predbat):
    """
    Test load_saving_slot()'s defensive branches: the rate_replicate default when the caller passes
    None, unparseable session times (warned about and skipped), and the "currently in a saving
    session" assumption that prices a 30-minute slot spanning the fixture's now when a slot reports
    state but no usable times.
    """
    print("Test load_saving_slot injection branches")
    failed = False
    date_today = my_predbat.midnight_utc.strftime("%Y-%m-%d")
    tz_offset = int(my_predbat.midnight_utc.tzinfo.utcoffset(my_predbat.midnight_utc).total_seconds() / 3600)
    tz_offset = f"{tz_offset:02d}"
    all_minutes = range(-24 * 60, 48 * 60)

    # Phase 1: a valid TURN_DOWN slot is injected across its minutes; rate_replicate defaults to an
    # empty dict when the caller passes None, and the session minutes are tagged for load scaling
    rates = {minute: 30.0 for minute in all_minutes}
    slots = [{"start": "{}T17:00:00+{}:00".format(date_today, tz_offset), "end": "{}T18:00:00+{}:00".format(date_today, tz_offset), "rate": 50.0, "state": False, "event_type": "TURN_DOWN"}]
    my_predbat.load_saving_slot(slots, rates, export=False, rate_replicate=None)
    changed = [minute for minute in rates if rates[minute] != 30.0]
    if changed != list(range(1020, 1080)):
        print("ERROR: Phase 1 - expecting minutes 1020-1079 changed, got {} minutes".format(len(changed)))
        failed = 1
    elif rates[1020] != 80.0:
        print("ERROR: Phase 1 - expecting the session rate added to import, got {}".format(rates[1020]))
        failed = 1
    elif not all(minute in my_predbat.load_scaling_dynamic for minute in range(1020, 1080)):
        print("ERROR: Phase 1 - the session minutes should be tagged for load scaling")
        failed = 1

    # Phase 2: unparseable times are warned about and the slot skipped - nothing is injected
    rates = {minute: 30.0 for minute in all_minutes}
    slots = [{"start": "not-a-time", "end": "nope", "rate": 50.0, "state": False}]
    my_predbat.load_saving_slot(slots, rates, export=False, rate_replicate={})
    if any(value != 30.0 for value in rates.values()):
        print("ERROR: Phase 2 - unparseable times should not inject anything")
        failed = 1

    # Phase 3: a slot reporting state but with unparseable times assumes the current 30-minute slot
    rates = {minute: 30.0 for minute in all_minutes}
    slots = [{"start": "not-a-time", "end": "nope", "rate": 50.0, "state": True}]
    my_predbat.load_saving_slot(slots, rates, export=False, rate_replicate={})
    changed = [minute for minute in rates if rates[minute] != 30.0]
    if changed != list(range(my_predbat.minutes_now, my_predbat.minutes_now + 30)):
        print("ERROR: Phase 3 - expecting minutes {}-{} changed, got {} minutes".format(my_predbat.minutes_now, my_predbat.minutes_now + 29, len(changed)))
        failed = 1
    elif rates[my_predbat.minutes_now] != 80.0:
        print("ERROR: Phase 3 - expecting the session rate added to import, got {}".format(rates[my_predbat.minutes_now]))
        failed = 1

    return failed
