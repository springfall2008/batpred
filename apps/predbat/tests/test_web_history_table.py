# -----------------------------------------------------------------------------
# Predbat Home Battery System
# Copyright Trefor Southwell 2026 - All Rights Reserved
# This application maybe used for personal use only and not for commercial use
# -----------------------------------------------------------------------------
# fmt off
# pylint: disable=consider-using-f-string
# pylint: disable=line-too-long
# pylint: disable=attribute-defined-outside-init
import asyncio
from datetime import datetime, timedelta, timezone

import pytz

from web import build_entity_history_table_data, history_row_shown, render_entity_history_rows, WebInterface


def make_history(records):
    """Wrap a list of raw HA history records in the [[...]] shape returned by get_history_with_now."""
    return [records]


def utc(hour, minute, day=23, month=7):
    """Build a UTC timestamp on 2026-<month>-<day>."""
    return datetime(2026, month, day, hour, minute, 0, tzinfo=timezone.utc)


def record(when, state, attributes=None):
    """Build one HA history record stamped at the given time."""
    item = {"last_updated": when.strftime("%Y-%m-%dT%H:%M:%S%z"), "state": state}
    if attributes is not None:
        item["attributes"] = attributes
    return item


def find_row(rows, when):
    """Return the 30-minute row headed by the given instant, or None."""
    for row in rows:
        if row["time"] == when:
            return row
    return None


def find_detail(row, when):
    """Return the 5-minute detail slot of a row at the given instant, or None."""
    for detail in row["details"]:
        if detail["time"] == when:
            return detail
    return None


def run_web_history_table_tests(my_predbat):
    """Unit tests for the /entity history table: build_entity_history_table_data() and its rendering."""
    failed = 0
    print("**** Running web history table tests ****")
    status = [{"entity_id": "sensor.status", "attribute": None}]

    # -------------------------------------------------------------------------
    # A row used to report the last sample taken inside its window, so a single momentary reading
    # stood for the whole half hour - the /entity table showed a GivEnergy Cloud inverter "Lost" for
    # hours off one blip. The value must be the state at the row's time, and the blip shows as blue.
    print("Test: a momentary blip does not become a row's value, and the row it falls in is marked changed-and-reverted")
    records = []
    stamp = utc(20, 0)
    while stamp < utc(23, 0):
        records.append(record(stamp, "Normal"))
        stamp += timedelta(minutes=5)
    records.append(record(utc(21, 57), "Lost"))
    rows = build_entity_history_table_data(status, {"sensor.status": make_history(records)})
    reported_lost = [row["time"].strftime("%H:%M") for row in rows if row["cells"][0][0] == "Lost"]
    if reported_lost:
        print(f"  ERROR: the sensor read Normal at every 30-min mark but these rows report 'Lost': {reported_lost}")
        failed += 1
    # 21:57 is first visible at the 22:00 slot, the newest slot of the half hour the 22:00 row heads
    row = find_row(rows, utc(22, 0))
    if not row or row["cells"][0] != ("Normal", "reverted"):
        print(f"  ERROR: expected the 22:00 row to read Normal marked reverted, got {row['cells'] if row else None}")
        failed += 1
    for other in rows:
        if other["time"] != utc(22, 0) and other["cells"][0][1]:
            print(f"  ERROR: only the 22:00 row saw the blip, but {other['time'].strftime('%H:%M')} is marked {other['cells'][0][1]}")
            failed += 1

    # -------------------------------------------------------------------------
    print("Test: a change that sticks is pink in the row it happened in, and the expanded slot shows where")
    records = [record(utc(10, 0), "A"), record(utc(10, 10), "A"), record(utc(10, 40), "B"), record(utc(11, 50), "B")]
    rows = build_entity_history_table_data(status, {"sensor.status": make_history(records)})
    row_1100 = find_row(rows, utc(11, 0))
    if not row_1100 or row_1100["cells"][0] != ("B", "changed"):
        print(f"  ERROR: the 11:00 row should read B (its value at 11:00) and be marked changed, got {row_1100['cells'] if row_1100 else None}")
        failed += 1
    else:
        details = {detail["time"].strftime("%H:%M"): detail["cells"][0] for detail in row_1100["details"]}
        expected = {"10:55": ("B", None), "10:50": ("B", None), "10:45": ("B", None), "10:40": ("B", "changed"), "10:35": ("A", None)}
        if details != expected:
            print(f"  ERROR: expected the 11:00 row to expand to {expected}, got {details}")
            failed += 1
    row_1030 = find_row(rows, utc(10, 30))
    if not row_1030 or row_1030["cells"][0] != ("A", None):
        print(f"  ERROR: the change happened in the 11:00 row, so the 10:30 row should read A unmarked, got {row_1030['cells'] if row_1030 else None}")
        failed += 1

    # -------------------------------------------------------------------------
    # The table used to head each row with the oldest slot of its half hour and list the newer slots
    # beneath it, so an expanded row read 17:30, 17:55, 17:50 ... and the newest value sat hidden.
    print("Test: expanded, the table reads newest to oldest from top to bottom")
    flat = []
    for row in rows:
        flat.append(row["time"])
        flat.extend(detail["time"] for detail in row["details"])
    if flat != sorted(flat, reverse=True) or len(set(flat)) != len(flat):
        print(f"  ERROR: expected strictly newest-first times, got {[when.strftime('%H:%M') for when in flat]}")
        failed += 1
    for row in rows:
        if any(detail["time"] >= row["time"] or detail["time"] <= row["time"] - timedelta(minutes=30) for detail in row["details"]):
            print(f"  ERROR: the {row['time'].strftime('%H:%M')} row should expand only to the slots of the half hour leading up to it")
            failed += 1

    # -------------------------------------------------------------------------
    print("Test: a change that reverts inside a row is blue, and its slots show both changes")
    records = [record(utc(10, 0), "A"), record(utc(10, 37), "B"), record(utc(10, 48), "A"), record(utc(11, 20), "A")]
    rows = build_entity_history_table_data(status, {"sensor.status": make_history(records)})
    row_1100 = find_row(rows, utc(11, 0))
    if not row_1100 or row_1100["cells"][0] != ("A", "reverted"):
        print(f"  ERROR: expected the 11:00 row to read A marked reverted, got {row_1100['cells'] if row_1100 else None}")
        failed += 1
    else:
        changed_slots = {detail["time"].strftime("%H:%M"): detail["cells"][0] for detail in row_1100["details"] if detail["cells"][0][1]}
        if changed_slots != {"10:40": ("B", "changed"), "10:50": ("A", "changed")}:
            print(f"  ERROR: expected the 10:40 and 10:50 slots to show the change and the revert, got {changed_slots}")
            failed += 1

    # -------------------------------------------------------------------------
    print("Test: a change landing exactly on a row's time is reported by that row itself")
    records = [record(utc(10, 0), "A"), record(utc(10, 30), "B"), record(utc(11, 10), "B")]
    rows = build_entity_history_table_data(status, {"sensor.status": make_history(records)})
    if find_row(rows, utc(10, 30))["cells"][0] != ("B", "changed"):
        print(f"  ERROR: expected the 10:30 row to read B marked changed, got {find_row(rows, utc(10, 30))['cells'][0]}")
        failed += 1
    if find_row(rows, utc(10, 0))["cells"][0] != ("A", None):
        print(f"  ERROR: expected the 10:00 row to read A unmarked, got {find_row(rows, utc(10, 0))['cells'][0]}")
        failed += 1

    # -------------------------------------------------------------------------
    # The newest record is normally the current state, stamped at the real time between two 5-minute
    # marks. Ending the table on the 5-minute mark before it left the current value off the table until
    # the next mark, up to 5 minutes late.
    print("Test: the top row is the newest record's own time, so the current value shows at once, and nothing reaches past it")
    records = [record(utc(20, 0), "1"), record(utc(21, 12), "2")]
    rows = build_entity_history_table_data(status, {"sensor.status": make_history(records)})
    if rows[0]["time"] != utc(21, 12) or rows[0]["cells"][0] != ("2", "changed"):
        print(f"  ERROR: the newest row should be 21:12 reading 2 marked changed, got {rows[0]['time']} {rows[0]['cells']}")
        failed += 1
    future = [detail["time"].strftime("%H:%M") for row in rows for detail in row["details"] if detail["time"] > utc(21, 12)]
    if future:
        print(f"  ERROR: detail slots after the newest record (21:12) should not exist, got {future}")
        failed += 1
    if [(detail["time"], detail["cells"][0]) for detail in rows[0]["details"]] != [(utc(21, 10), ("1", None)), (utc(21, 5), ("1", None))]:
        print(f"  ERROR: expected the 21:12 row to expand to 21:10 and 21:05 reading 1, got {[(detail['time'].strftime('%H:%M'), detail['cells'][0]) for detail in rows[0]['details']]}")
        failed += 1
    if len(rows) < 2 or rows[1]["time"] != utc(21, 0):
        print(f"  ERROR: the row beneath the newest should be 21:00, got {[row['time'].strftime('%H:%M') for row in rows]}")
        failed += 1

    # -------------------------------------------------------------------------
    print("Test: every 30-min row exists and reads the state at its own time")
    selections = [{"entity_id": "predbat.status", "attribute": None}]
    transitions = [
        (utc(22, 0, day=1, month=10), "Exporting"),
        (utc(23, 10, day=1, month=10), "Charging"),
        (utc(4, 35, day=2, month=10), "Demand"),
        (utc(13, 35, day=2, month=10), "Freeze exporting"),
    ]
    rows = build_entity_history_table_data(selections, {"predbat.status": make_history([record(when, state) for when, state in transitions])})

    def actual_state(when):
        """Return the state the entity really held at the given time."""
        held = "-"
        for changed_at, state in transitions:
            if changed_at <= when:
                held = state
        return held

    times = [row["time"] for row in rows]
    expected_times = [utc(13, 35, day=2, month=10)] + [utc(13, 30, day=2, month=10) - timedelta(minutes=30 * index) for index in range(len(times) - 1)]
    if times != expected_times or times[-1] != utc(22, 0, day=1, month=10):
        print(f"  ERROR: expected the newest slot 13:35, then a continuous run of rows from 13:30 back to 22:00, got {[when.strftime('%d %H:%M') for when in times]}")
        failed += 1
    wrong = [f"{row['time'].strftime('%d %H:%M')} reads {row['cells'][0][0]} but was {actual_state(row['time'])}" for row in rows if row["cells"][0][0] != actual_state(row["time"])]
    for row in rows:
        for detail in row["details"]:
            if detail["cells"][0][0] != actual_state(detail["time"]):
                wrong.append(f"{detail['time'].strftime('%d %H:%M')} reads {detail['cells'][0][0]} but was {actual_state(detail['time'])}")
    if wrong:
        print(f"  ERROR: {len(wrong)} cells do not match the time on their left, e.g. {wrong[0]}")
        failed += 1
    marked = {row["time"].strftime("%d %H:%M"): row["cells"][0][1] for row in rows if row["cells"][0][1]}
    if marked != {"01 23:30": "changed", "02 05:00": "changed", "02 13:35": "changed"}:
        print(f"  ERROR: expected exactly the rows each change happened in to be marked, got {marked}")
        failed += 1

    # -------------------------------------------------------------------------
    print("Test: an entity's first value appearing is not a change")
    selections = [{"entity_id": "sensor.a", "attribute": None}, {"entity_id": "sensor.b", "attribute": None}]
    fetch = {
        "sensor.a": make_history([record(utc(10, 0), "A1"), record(utc(11, 0), "A1")]),
        "sensor.b": make_history([record(utc(10, 30), "B1")]),
    }
    rows = build_entity_history_table_data(selections, fetch)
    cells = {row["time"].strftime("%H:%M"): row["cells"] for row in rows}
    if cells.get("10:00") != [("A1", None), ("-", None)] or cells.get("10:30") != [("A1", None), ("B1", None)]:
        print(f"  ERROR: expected 10:00 [A1, -] and 10:30 [A1, B1] with nothing marked, got {cells}")
        failed += 1

    # -------------------------------------------------------------------------
    print("Test: two columns for the same entity_id stay consistent with each other")
    selections = [{"entity_id": "sensor.x", "attribute": None}, {"entity_id": "sensor.x", "attribute": "other"}]
    records = [record(utc(10, minute), str(minute + 4), {"other": "o{}".format(minute)}) for minute in range(1, 5)]
    records.append(record(utc(10, 30), "8", {"other": "o4"}))
    rows = build_entity_history_table_data(selections, {"sensor.x": make_history(records)})
    detail = find_detail(find_row(rows, utc(10, 30)), utc(10, 5))
    if detail["cells"] != [("8", "changed"), ("o4", "changed")]:
        print(f"  ERROR: expected the 10:05 slot to read ['8', 'o4'] both changed, got {detail['cells']}")
        failed += 1

    # -------------------------------------------------------------------------
    # get_history_with_now() used to append the current state with no attributes, and a missing
    # attribute was shown as "None", so every attribute column read "None" from now on.
    print("Test: a record carrying no attributes at all says nothing about an attribute column")
    selections = [{"entity_id": "sensor.x", "attribute": "soc"}]
    records = [record(utc(10, 0), "on", {"soc": 50}), record(utc(10, 20), "on", {"soc": 60}), record(utc(10, 40), "on")]
    rows = build_entity_history_table_data(selections, {"sensor.x": make_history(records)})
    shown = [row["cells"][0][0] for row in rows] + [detail["cells"][0][0] for row in rows for detail in row["details"]]
    if "None" in shown:
        print(f"  ERROR: the attributes-less 10:40 record turned the soc column into 'None': {shown}")
        failed += 1
    row_1040 = find_row(rows, utc(10, 40))
    if not row_1040 or row_1040["cells"][0] != (60, None):
        print(f"  ERROR: expected the newest (10:40) row to hold soc 60 unmarked, got {row_1040['cells'] if row_1040 else None}")
        failed += 1

    # -------------------------------------------------------------------------
    print("Test: records with a missing or unparseable last_updated are skipped and a missing state renders as 'None'")
    fetch = {"sensor.status": make_history([{"state": "no-timestamp"}, {"last_updated": "not-a-timestamp", "state": "unparseable"}, record(utc(12, 0), None)])}
    rows = build_entity_history_table_data(status, fetch)
    if len(rows) != 1 or rows[0]["cells"][0][0] != "None":
        print(f"  ERROR: expected one 12:00 row reading 'None', got {[(row['time'], row['cells']) for row in rows]}")
        failed += 1

    # -------------------------------------------------------------------------
    print("Test: history between two 5-minute marks is one row holding its value, not '-'")
    rows = build_entity_history_table_data(status, {"sensor.status": make_history([record(utc(12, 1), "A"), record(utc(12, 3), "B")])})
    if [(row["time"], row["cells"], row["details"]) for row in rows] != [(utc(12, 3), [("B", "changed")], [])]:
        print(f"  ERROR: expected one 12:03 row reading B marked changed with no slots, got {[(row['time'], row['cells'], row['details']) for row in rows]}")
        failed += 1

    # -------------------------------------------------------------------------
    # HA/DB history is UTC; the table was shown in UTC too, an hour adrift of local time during BST.
    print("Test: rows are laid out and shown in the local timezone")
    london = pytz.timezone("Europe/London")
    records = [record(utc(20, 10), "A"), record(utc(20, 50), "B"), record(utc(21, 20), "B")]
    rows = build_entity_history_table_data(status, {"sensor.status": make_history(records)}, local_tz=london)
    labels = [row["time"].strftime("%H:%M%z") for row in rows]
    if labels != ["22:20+0100", "22:00+0100", "21:30+0100"]:
        print(f"  ERROR: expected rows 22:20, 22:00, 21:30 BST, got {labels}")
        failed += 1
    # Nepal is UTC+05:45, so its half hours do not fall on UTC half hours
    kathmandu = pytz.timezone("Asia/Kathmandu")
    rows = build_entity_history_table_data(status, {"sensor.status": make_history(records)}, local_tz=kathmandu)
    labels = [row["time"].strftime("%H:%M") for row in rows]
    if len(labels) < 2 or any(not label.endswith((":00", ":30")) for label in labels[1:]):
        print(f"  ERROR: every row below the newest should end on a local half hour, got {labels}")
        failed += 1

    # -------------------------------------------------------------------------
    print("Test: rendering colours changed cells pink, reverted cells blue, and hides pure duplicate rows")
    records = [record(utc(8, 0), "A"), record(utc(10, 37), "B"), record(utc(10, 48), "A"), record(utc(12, 40), "C"), record(utc(14, 10), "C")]
    rows = build_entity_history_table_data(status, {"sensor.status": make_history(records)})
    html = render_entity_history_rows(rows, 1)
    if '<td class="reverted-cell">A</td>' not in html or '<td class="changed-cell">B</td>' not in html:
        print("  ERROR: expected the 11:00 row blue and its 10:40 slot pink")
        failed += 1
    # 14:10 is the newest, 13:00 changed to C, 11:00 changed and back, 08:00 the oldest
    shown = [row["time"].strftime("%H:%M") for index, row in enumerate(rows) if history_row_shown(rows, index)]
    if shown != ["14:10", "13:00", "11:00", "08:00"]:
        print(f"  ERROR: expected rows 14:10, 13:00, 11:00 and 08:00 to be shown, got {shown}")
        failed += 1
    rendered_rows = html.count('class="history-row"')
    if rendered_rows != len(shown):
        print(f"  ERROR: the table should render exactly the {len(shown)} shown rows, got {rendered_rows}")
        failed += 1
    if "2 unchanged slots hidden" not in html.split("14:10", 1)[-1].split("13:00", 1)[0]:
        print("  ERROR: expected the 14:00 and 13:30 duplicates to be folded into '2 unchanged slots hidden' between 14:10 and 13:00")
        failed += 1
    if "3 unchanged slots hidden" not in html.split("13:00", 1)[-1].split("11:00", 1)[0]:
        print("  ERROR: expected the 11:30-12:30 rows to be folded into '3 unchanged slots hidden' between 13:00 and 11:00")
        failed += 1

    # -------------------------------------------------------------------------
    # A row whose value differs from the row before it is not a duplicate, even when nothing changed
    # inside its own half hour - hiding it made "N unchanged slots" hold a value the row beneath them
    # never showed, and the CSV, with no detail rows, lost the new value altogether.
    print("Test: only pure duplicates are hidden, so every hidden row holds the values of the row beneath it")
    selections = [{"entity_id": "predbat.status", "attribute": None}]
    rows = build_entity_history_table_data(selections, {"predbat.status": make_history([record(when, state) for when, state in transitions])})
    shown = [index for index in range(len(rows)) if history_row_shown(rows, index)]
    if shown[0] != 0 or shown[-1] != len(rows) - 1:
        print("  ERROR: the newest and the oldest rows must always be shown")
        failed += 1
    misreported = []
    for index, row in enumerate(rows):
        if index in shown:
            continue
        beneath = next(rows[older] for older in shown if older > index)
        if [value for value, _ in row["cells"]] != [value for value, _ in beneath["cells"]]:
            misreported.append("{} reads {} but is hidden above {} reading {}".format(row["time"].strftime("%d %H:%M"), row["cells"][0][0], beneath["time"].strftime("%d %H:%M"), beneath["cells"][0][0]))
    if misreported:
        print(f"  ERROR: {len(misreported)} hidden rows differ from the row beneath them, e.g. {misreported[0]}")
        failed += 1
    shown_values = [(rows[index]["time"].strftime("%d %H:%M"), rows[index]["cells"][0][0]) for index in shown]
    expected_values = [("02 13:35", "Freeze exporting"), ("02 05:00", "Demand"), ("01 23:30", "Charging"), ("01 22:00", "Exporting")]
    if shown_values != expected_values:
        print(f"  ERROR: expected the shown rows {expected_values}, got {shown_values}")
        failed += 1

    # -------------------------------------------------------------------------
    print("Test: get_history_with_now() stamps the current state at the real time and keeps its attributes")
    web = WebInterface(my_predbat, web_port=5053)
    wrapper_calls = []
    web.get_history_wrapper = lambda entity_id, days, required=False, tracked=False, recorder_check=True: wrapper_calls.append(recorder_check) or [[record(utc(10, 0), "on", {"soc": 50})]]
    web.get_state_wrapper = lambda entity_id=None, attribute=None, raw=False: {"state": "off", "attributes": {"soc": 70}} if raw else ("off" if attribute is None else 70)
    history = asyncio.run(web.get_history_with_now("sensor.x", 1))
    if wrapper_calls != [False]:
        print(f"  ERROR: the entity page's history read should pass recorder_check=False (#6288), got {wrapper_calls}")
        failed += 1
    latest = history[0][-1]
    if latest.get("state") != "off" or latest.get("attributes", {}).get("soc") != 70:
        print(f"  ERROR: expected the appended record to carry state 'off' and soc 70, got {latest}")
        failed += 1
    elif abs((datetime.strptime(latest["last_updated"], "%Y-%m-%dT%H:%M:%S%z") - web.now_utc_exact).total_seconds()) > 60:
        print(f"  ERROR: expected the appended record stamped at the real time, got {latest['last_updated']}")
        failed += 1
    wrapper_calls = []
    web.get_history_wrapper = lambda entity_id, days, required=False, tracked=False, recorder_check=True: wrapper_calls.append(recorder_check) or [[record(utc(10, 0), "on", {"soc": 50})]]
    web.get_attributes_html("sensor.x", from_db=True)
    if wrapper_calls != [False]:
        print(f"  ERROR: the entity page's attributes read should pass recorder_check=False (#6288), got {wrapper_calls}")
        failed += 1
    web.get_history_wrapper = lambda entity_id, days, required=False, tracked=False, recorder_check=True: []
    history = asyncio.run(web.get_history_with_now("sensor.x", 1, attribute="soc"))
    if not history or len(history[0]) != 2 or history[0][0].get("attributes", {}).get("soc") != 70:
        print(f"  ERROR: with no history an attribute should be seeded at the start of the window, got {history}")
        failed += 1

    return failed
