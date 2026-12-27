# fmt: off
# pylint: disable=line-too-long
"""Unit tests for the discovery bindings (bindings.py) - manual slot detection, the serial scan and building the bindings."""

import copy

from bindings import BINDING_SETTINGS, MAX_INVERTERS, WRITTEN_TUNING, build_bindings, desired_args, limit_messages, manual_slots, replay_bindings, slot_map, slot_serials
from gateway import GATEWAY_KEEP_USER_SETTINGS


def test_manual_slot_type_and_control():
    """A slot with an inverter_type and a control entity is manual."""
    assert manual_slots({"num_inverters": 1, "inverter_type": ["GE"], "charge_rate": ["number.a_charge_rate"]}) == [{"slot": 0, "origin": "manual", "inverter_type": "GE"}]
    print("PASS: manual slot with type and control")
    return 0


def test_manual_slot_type_only():
    """A typed slot with no control method is free."""
    assert manual_slots({"num_inverters": 1, "inverter_type": ["GE"]})[0]["origin"] == "free"
    print("PASS: typed slot without control is free")
    return 0


def test_manual_slot_control_only():
    """A slot with control entities but no type is a dead slot, reported as free with inverter_type None."""
    assert manual_slots({"num_inverters": 1, "charge_rate": ["number.a_charge_rate"]}) == [{"slot": 0, "origin": "free", "inverter_type": None}]
    print("PASS: control without type is free")
    return 0


def test_manual_slot_scalar_type():
    """A scalar inverter_type is inverter 0's only."""
    slots = manual_slots({"num_inverters": 2, "inverter_type": "GE", "charge_rate": ["number.a", "number.b"]})
    assert [s["origin"] for s in slots] == ["manual", "free"], slots
    print("PASS: scalar type is slot 0's only")
    return 0


def test_manual_slot_givtcp_rest():
    """A givtcp_rest entry is a control method."""
    assert manual_slots({"inverter_type": ["GE"], "givtcp_rest": ["http://h:6345"]})[0]["origin"] == "manual"
    print("PASS: givtcp_rest is a control method")
    return 0


def test_manual_slot_service_api():
    """A control service is not per inverter: it counts for every typed slot."""
    slots = manual_slots({"num_inverters": 2, "inverter_type": ["MINE", "MINE"], "charge_start_service": {"service": "x.y"}})
    assert [s["origin"] for s in slots] == ["manual", "manual"], slots
    print("PASS: control service counts for every typed slot")
    return 0


def test_manual_slot_needs_a_modify_binding():
    """Only a bound entity on a setting Predbat writes is a control method: a read-only binding or a literal on a modify setting leaves a typed slot free."""
    assert manual_slots({"inverter_type": ["GE"], "soc_percent": ["sensor.givtcp_soc"]})[0]["origin"] == "free"  # read-only setting
    assert manual_slots({"inverter_type": ["GE"], "charge_rate": [3000]})[0]["origin"] == "free"  # a literal, not an entity
    assert manual_slots({"inverter_type": ["GE"], "charge_rate": ["number.givtcp_charge_rate"]})[0]["origin"] == "manual"  # the same setting bound to an entity
    print("PASS: a control method needs an entity on a modify setting")
    return 0


def test_manual_slot_regex_binding():
    """A re: pattern on a modify setting is a control method (Review Focus 5)."""
    assert manual_slots({"inverter_type": ["GE"], "charge_rate": ["re:(number.givtcp_.*_charge_rate)"]})[0]["origin"] == "manual"
    print("PASS: re: binding is a control method")
    return 0


def test_slot_serials():
    """Serials are found case-insensitively in a slot's bound strings, and in ge_cloud_serial for slot 0 only."""
    apps = {"ge_cloud_serial": "CE1234G567"}
    args = {"charge_rate": ["number.ge_inverter_ce1234g567_battery_charge_power", "number.other"]}
    assert slot_serials(0, {}, args, ["ce1234g567"]) == ["ce1234g567"]  # case-insensitive entity match
    assert slot_serials(1, {}, args, ["ce1234g567"]) == []
    assert slot_serials(0, apps, {}, ["ce1234g567"]) == ["ce1234g567"]  # ge_cloud_serial from the snapshot, slot 0 only
    assert slot_serials(1, apps, {}, ["ce1234g567"]) == []
    assert slot_serials(0, {}, {"charge_rate": ["number.x_ab12_rate"]}, ["ab12"]) == []  # shorter than MIN_SERIAL_LENGTH
    print("PASS: slot serial scan")
    return 0


def test_slot_serials_skip_summed_settings():
    """A serial found only in a summed list is not matched: those lists are not indexed by slot."""
    args = {"charge_rate": ["number.a_charge_rate", "number.b_charge_rate"], "load_today": ["sensor.a_load_today", "sensor.ge_ce1234g567_load_today"]}
    assert slot_serials(1, {}, args, ["ce1234g567"]) == []  # compact list: index 1 may be another slot's entry or a user's extra
    assert slot_serials(0, {}, {"pv_power": ["sensor.ge_ce1234g567_pv_power"]}, ["ce1234g567"]) == []  # pv_power alone
    print("PASS: slot serial scan skips summed settings")
    return 0


def test_binding_settings_leave_tuning_alone():
    """No user tuning setting is owned by the bindings, so the coordinator never clears one.

    The ones a record may bind (WRITTEN_TUNING) are written where the user gives none, never cleared (test_replay_written_tuning_*).
    """
    tuning = {"inverter_battery_rate_min", "inverter_limit_charge", "inverter_limit_discharge", "inverter_limit_export", "inverter_limit_override", "battery_export_permitted", "soc_max_fallback", "inverter_reserve_max"}
    assert not tuning & BINDING_SETTINGS, sorted(tuning & BINDING_SETTINGS)
    assert "givtcp_rest" not in BINDING_SETTINGS and "inverter_mode" in BINDING_SETTINGS
    assert WRITTEN_TUNING <= tuning and not WRITTEN_TUNING & BINDING_SETTINGS, sorted(WRITTEN_TUNING)
    print("PASS: binding settings leave tuning alone")
    return 0


def _rec(serial, entities=None, inverter_type="GEC", serials=None):
    """A validated-shape GE Cloud inverter record for serial; inverter_type None makes it PV-only."""
    record = {"device_id": "gecloud:" + serial, "hardware_ids": {"serial": serial}}
    if inverter_type:
        record["inverter_type"] = inverter_type
    if serials:
        record["serials"] = list(serials)
    if entities:
        record["entities"] = entities
    return record


def _src(records, **options):
    """A source named gecloud carrying records, with the opt-in options given (defaults otherwise)."""
    return {
        "name": "gecloud",
        "records": records,
        "skip_settings": frozenset(options.get("skip_settings", ())),
        "keep_user_settings": frozenset(options.get("keep_user_settings", ())),
        "include_pv_only": options.get("include_pv_only", False),
        "reset_settings": frozenset(options.get("reset_settings", ())),
        "match_account_ids": options.get("match_account_ids", False),
        "match_own_entities": options.get("match_own_entities", False),
    }


def _account_src(records, **options):
    """A gecloud source of records that opts in to slot takeover by account id (match_account_ids), as SolaX and Enphase do."""
    return _src(records, match_account_ids=True, **options)


def _rw(entity_id):
    """A writable entity descriptor."""
    return {"entity_id": entity_id, "access": "rw"}


def _layout(bindings):
    """Each bindings entry as (origin, device_id, slot), in list order."""
    return [(entry["origin"], entry["device_id"], entry["slot"]) for entry in bindings["inverters"]]


def _manual_apps(*charge_rates, types=None):
    """An apps.yaml snapshot with one GE slot per charge_rate entity (types overrides the inverter_type list)."""
    return {"num_inverters": len(charge_rates), "inverter_type": list(types) if types is not None else ["GE"] * len(charge_rates), "charge_rate": list(charge_rates)}


def test_build_empty_install():
    """No apps.yaml at all: the record takes slot 0 with its entities and the source's options."""
    b, w = build_bindings({}, {}, [_src([_rec("ce1111g111", {"charge_rate": _rw("number.p_gecloud_ce1111g111_battery_charge_power")})], skip_settings={"load_today"}, keep_user_settings={"inverter_mode", "export_limit"})], {})
    assert [s["origin"] for s in b["inverters"]] == ["discovered"] and b["inverters"][0]["inverter_type"] == "GEC" and w == []
    assert _layout(b) == [("discovered", "gecloud:ce1111g111", 0)], _layout(b)
    assert b["inverters"][0] == {
        "slot": 0,
        "origin": "discovered",
        "source": "gecloud",
        "device_id": "gecloud:ce1111g111",
        "inverter_type": "GEC",
        "serials": ["ce1111g111"],
        "connection": None,
        "composition": None,
        "settings": {"charge_rate": _rw("number.p_gecloud_ce1111g111_battery_charge_power")},
        "skip_settings": ["load_today"],
        "keep_user_settings": ["export_limit", "inverter_mode"],
    }, b["inverters"][0]
    assert b["site"] == {"settings": {}, "extras": {}}, b["site"]
    print("PASS: build on an empty install")
    return 0


def test_build_nothing():
    """No apps.yaml, no sources and no previous bindings: an empty structure and no warnings."""
    b, w = build_bindings({}, {}, [], None)
    assert b == {"inverters": [], "site": {"settings": {}, "extras": {}}, "standby": []} and w == [], (b, w)
    assert slot_map(b) == {} and slot_map(None) == {} and slot_map({}) == {}
    print("PASS: build with nothing")
    return 0


def test_build_manual_plus_discovered():
    """A manual slot naming another inverter is left alone; the record takes slot 1."""
    apps = _manual_apps("number.givtcp_sa9999s999_charge_rate")
    args = copy.deepcopy(apps)
    sources = [_src([_rec("ce1111g111", {"charge_rate": _rw("number.ce1111g111_rate")})])]
    inputs = copy.deepcopy((apps, args, sources))
    b, w = build_bindings(apps, args, sources, None)
    assert (apps, args, sources) == inputs  # writes nothing
    b["inverters"][1]["settings"]["charge_rate"]["entity_id"] = "number.changed"
    assert sources[0]["records"][0]["entities"]["charge_rate"]["entity_id"] == "number.ce1111g111_rate"  # descriptors are copies
    b, w = build_bindings(apps, args, sources, None)
    assert _layout(b) == [("manual", None, 0), ("discovered", "gecloud:ce1111g111", 1)], _layout(b)
    assert b["inverters"][0] == {"slot": 0, "origin": "manual", "source": None, "device_id": None, "inverter_type": "GE", "serials": [], "settings": {"charge_rate": {"entity_id": "number.givtcp_sa9999s999_charge_rate"}}}, b["inverters"][0]
    assert w == [], w
    print("PASS: manual slot kept, record in slot 1")
    return 0


def test_build_takeover():
    """A manual slot naming the record's serial is taken over, with one warning."""
    apps = _manual_apps("number.givtcp_CE1111G111_charge_rate")
    b, w = build_bindings(apps, copy.deepcopy(apps), [_src([_rec("CE1111G111")])], None)
    assert _layout(b) == [("discovered", "gecloud:CE1111G111", 0)], _layout(b)
    assert b["inverters"][0]["serials"] == ["ce1111g111"] and b["inverters"][0]["inverter_type"] == "GEC"
    assert w == ["Inverter slot 0: gecloud inverter ce1111g111 is also configured manually in apps.yaml - discovery is taking over this slot"], w
    # The next pass keeps the slot and, the apps.yaml slot still being there, warns the same way
    again, w = build_bindings(apps, copy.deepcopy(apps), [_src([_rec("CE1111G111")])], b)
    assert again == b and w == ["Inverter slot 0: gecloud inverter ce1111g111 is also configured manually in apps.yaml - discovery is taking over this slot"], (again, w)
    print("PASS: takeover of a matching manual slot")
    return 0


def _account_rec(serial, account_id, entities=None):
    """A cloud record for serial whose account_ids name account_id (an Enphase site, a SolaX plant), its entities named by the account."""
    record = _rec(serial, entities or {"charge_rate": _rw("number.predbat_cloud_{}_charge_rate".format(account_id))})
    record["account_ids"] = {"site_id": account_id}
    return record


def test_build_takeover_by_account_id():
    """A manual slot naming a record's account id (and no serial) is taken over, warned as an account id, and stays so across passes."""
    apps = _manual_apps("number.predbat_cloud_4815162_charge_rate", types=["CloudType"])
    record = _account_rec("122530006866", "4815162")
    b, w = build_bindings(apps, copy.deepcopy(apps), [_account_src([record])], None)
    assert _layout(b) == [("discovered", "gecloud:122530006866", 0)], _layout(b)
    assert w == ["Inverter slot 0: gecloud account id 4815162 is also configured manually in apps.yaml - discovery is taking over this slot"], w
    results, args = _passes(apps, [_account_src([record])])
    for again, warnings, _ in results:
        assert _layout(again) == [("discovered", "gecloud:122530006866", 0)], _layout(again)
    assert args["num_inverters"] == 1 and args["inverter_type"] == ["GEC"], args
    print("PASS: takeover by account id")
    return 0


def test_build_account_id_shared_by_two_records_does_not_match():
    """An account id two records share names neither device, so the manual slot that names it is left alone."""
    apps = _manual_apps("number.predbat_cloud_4815162_charge_rate", types=["CloudType"])
    records = [_account_rec("aa1111aa11", "4815162", {"charge_rate": _rw("number.a_rate")}), _account_rec("bb2222bb22", "4815162", {"charge_rate": _rw("number.b_rate")})]
    b, w = build_bindings(apps, copy.deepcopy(apps), [_account_src(records)], None)
    assert _layout(b) == [("manual", None, 0), ("discovered", "gecloud:aa1111aa11", 1), ("discovered", "gecloud:bb2222bb22", 2)], _layout(b)
    assert not [line for line in w if "taking over" in line], w
    print("PASS: a shared account id does not match")
    return 0


def test_build_short_account_id_does_not_match():
    """An account id shorter than MIN_SERIAL_LENGTH is too likely to occur by chance and never matches."""
    apps = _manual_apps("number.predbat_cloud_12345_charge_rate", types=["CloudType"])
    b, w = build_bindings(apps, copy.deepcopy(apps), [_account_src([_account_rec("122530006866", "12345")])], None)
    assert _layout(b) == [("manual", None, 0), ("discovered", "gecloud:122530006866", 1)], _layout(b)
    print("PASS: a short account id does not match")
    return 0


def test_build_two_account_id_slots_one_device():
    """Two manual slots both name the device by its account id (a saved cloud copy twice): slot 0 is taken over, slot 1 cleared, naming the account id."""
    apps = _manual_apps("number.predbat_cloud_4815162_charge_rate", "number.predbat_cloud_4815162_charge_rate", types=["CloudType", "CloudType"])
    b, w = build_bindings(apps, copy.deepcopy(apps), [_account_src([_account_rec("122530006866", "4815162")])], None)
    assert _layout(b) == [("discovered", "gecloud:122530006866", 0)], _layout(b)
    assert w == [
        "Inverter slot 0: gecloud account id 4815162 is also configured manually in apps.yaml - discovery is taking over this slot",
        "Inverter slot 1: also names account id 4815162, already configured in slot 0 - clearing this slot",
    ], w
    print("PASS: two account id slots are one device")
    return 0


def test_build_account_id_inside_a_longer_number_does_not_match():
    """An account id must stand alone in an entity id: inside another device's longer number (a 10-digit serial) it names nothing.

    Without that, site 220712 took over a Sunsynk slot whose serial 2207120345 contains it, and then cleared the real slot.
    """
    apps = _manual_apps("number.ss_2207120345_charge_limit", "number.predbat_cloud_220712_charge_rate", types=["SunsynkHA", "CloudType"])
    b, w = build_bindings(apps, copy.deepcopy(apps), [_account_src([_account_rec("122530006866", "220712")])], None)
    assert _layout(b) == [("manual", None, 0), ("discovered", "gecloud:122530006866", 1)], _layout(b)
    assert w == ["Inverter slot 1: gecloud account id 220712 is also configured manually in apps.yaml - discovery is taking over this slot"], w
    print("PASS: an account id inside a longer number does not match")
    return 0


def test_build_account_id_and_serial_slots_one_device():
    """Two manual slots name the device, slot 0 by account id and slot 1 by serial: the lowest is taken over and the other cleared."""
    apps = _manual_apps("number.predbat_cloud_4815162_charge_rate", "number.local_122530006866_charge_rate", types=["CloudType", "Local"])
    b, w = build_bindings(apps, copy.deepcopy(apps), [_account_src([_account_rec("122530006866", "4815162")])], None)
    assert _layout(b) == [("discovered", "gecloud:122530006866", 0)], _layout(b)
    assert w == [
        "Inverter slot 0: gecloud account id 4815162 is also configured manually in apps.yaml - discovery is taking over this slot",
        "Inverter slot 1: also names 122530006866, already configured in slot 0 - clearing this slot",
    ], w
    print("PASS: account id and serial slots are one device")
    return 0


def test_build_account_id_needs_the_source_option():
    """A source that does not opt in to match_account_ids never takes a slot over by account id: the manual slot is kept and the device takes a slot of its own.

    A component's account_ids join slot matching only when it says its entities are named by them (SolaX plants, Enphase sites); a
    station id from a component whose entities carry the serial could otherwise take over an unrelated slot.
    """
    apps = _manual_apps("number.predbat_cloud_4815162_charge_rate", types=["CloudType"])
    record = _account_rec("122530006866", "4815162")
    b, w = build_bindings(apps, copy.deepcopy(apps), [_src([record])], None)
    assert _layout(b) == [("manual", None, 0), ("discovered", "gecloud:122530006866", 1)], _layout(b)
    assert not [line for line in w if "taking over" in line], w
    assert all("account_ids" not in entry for entry in b["inverters"]), b["inverters"]
    print("PASS: account-id takeover needs the source option")
    return 0


def _own_src(records, **options):
    """A gecloud source of records that opts in to slot takeover by its own entities (match_own_entities), as Teslemetry does."""
    return _src(records, match_own_entities=True, **options)


def _own_rec(serial, rate="number.predbat_tesla_charge_rate"):
    """A cloud record for serial whose entities carry no serial or account id (as Teslemetry's predbat_teslemetry_* do)."""
    return _rec(serial, {"charge_rate": _rw(rate), "soc_kw": {"entity_id": "sensor.predbat_tesla_soc_kw", "access": "r"}})


def test_build_takeover_by_own_entity():
    """A manual slot binding one of the record's own entities (and no serial) is taken over, warned with the entity, and stays so across passes."""
    apps = _manual_apps("number.predbat_tesla_charge_rate", types=["TESLA"])
    b, w = build_bindings(apps, copy.deepcopy(apps), [_own_src([_own_rec("gw1111g111")])], None)
    assert _layout(b) == [("discovered", "gecloud:gw1111g111", 0)], _layout(b)
    assert w == ["Inverter slot 0: gecloud inverter with entity number.predbat_tesla_charge_rate is also configured manually in apps.yaml - discovery is taking over this slot"], w
    assert b["inverters"][0]["own_entities"] == ["number.predbat_tesla_charge_rate", "sensor.predbat_tesla_soc_kw"], b["inverters"][0]
    results, args = _passes(apps, [_own_src([_own_rec("gw1111g111")])])
    for again, _, _ in results:
        assert _layout(again) == [("discovered", "gecloud:gw1111g111", 0)], _layout(again)
    assert args["num_inverters"] == 1 and args["inverter_type"] == ["GEC"], args
    print("PASS: takeover by own entity")
    return 0


def test_build_own_entity_needs_the_source_option():
    """A source that does not opt in to match_own_entities never takes a slot over by entity: the manual slot is kept and the device takes a slot of its own."""
    apps = _manual_apps("number.predbat_tesla_charge_rate", types=["TESLA"])
    b, w = build_bindings(apps, copy.deepcopy(apps), [_src([_own_rec("gw1111g111")])], None)
    assert _layout(b) == [("manual", None, 0), ("discovered", "gecloud:gw1111g111", 1)], _layout(b)
    assert not [line for line in w if "taking over" in line], w
    assert all("own_entities" not in entry for entry in b["inverters"]), b["inverters"]
    print("PASS: own-entity takeover needs the source option")
    return 0


def test_build_own_entity_must_be_the_whole_entry():
    """An own entity names the device only as a whole entry: a longer entity id that starts with it (another sensor) names nothing."""
    apps = _manual_apps("number.predbat_tesla_charge_rate_limit", types=["TESLA"])
    b, w = build_bindings(apps, copy.deepcopy(apps), [_own_src([_own_rec("gw1111g111")])], None)
    assert _layout(b) == [("manual", None, 0), ("discovered", "gecloud:gw1111g111", 1)], _layout(b)
    assert not [line for line in w if "taking over" in line], w
    print("PASS: an own entity must be the whole entry")
    return 0


def test_build_own_entity_shared_by_two_records_does_not_match():
    """An entity two records both bind names neither device, so the manual slot that binds it is left alone."""
    apps = _manual_apps("number.predbat_tesla_charge_rate", types=["TESLA"])
    records = [_own_rec("aa1111aa11"), _own_rec("bb2222bb22")]
    b, w = build_bindings(apps, copy.deepcopy(apps), [_own_src(records)], None)
    assert _layout(b)[0] == ("manual", None, 0), _layout(b)
    assert not [line for line in w if "taking over" in line], w
    print("PASS: a shared own entity does not match")
    return 0


def test_build_two_own_entity_slots_one_device():
    """Two manual slots both bind the record's own entities (a saved copy twice): slot 0 is taken over, slot 1 cleared, naming the entity."""
    apps = _manual_apps("number.predbat_tesla_charge_rate", "number.predbat_tesla_charge_rate", types=["TESLA", "TESLA"])
    b, w = build_bindings(apps, copy.deepcopy(apps), [_own_src([_own_rec("gw1111g111")])], None)
    assert _layout(b) == [("discovered", "gecloud:gw1111g111", 0)], _layout(b)
    assert w == [
        "Inverter slot 0: gecloud inverter with entity number.predbat_tesla_charge_rate is also configured manually in apps.yaml - discovery is taking over this slot",
        "Inverter slot 1: also names entity number.predbat_tesla_charge_rate, already configured in slot 0 - clearing this slot",
    ], w
    print("PASS: two own-entity slots are one device")
    return 0


def test_build_own_entity_leaves_other_slots_alone():
    """A manual slot of another make, binding none of the record's entities, keeps its place; the device takes the next slot."""
    apps = _manual_apps("number.givtcp_ce1111g111_charge_rate", types=["GE"])
    b, w = build_bindings(apps, copy.deepcopy(apps), [_own_src([_own_rec("gw1111g111")])], None)
    assert _layout(b) == [("manual", None, 0), ("discovered", "gecloud:gw1111g111", 1)], _layout(b)
    assert not [line for line in w if "taking over" in line], w
    print("PASS: own entities leave other slots alone")
    return 0


def test_build_gateway_two_manual_slots():
    """A gateway record claiming the batteries in manual slots 0 and 1 takes slot 0 and clears slot 1, and stays that way once replayed."""
    apps = _manual_apps("number.givtcp_ce1111g111_charge_rate", "number.givtcp_ce2222g222_charge_rate")
    warnings = [
        "Inverter slot 0: gecloud inverter ce1111g111 is also configured manually in apps.yaml - discovery is taking over this slot",
        "Inverter slot 1: also names ce2222g222, already configured in slot 0 - clearing this slot",
    ]
    # The gateway's own entities name only the gateway, so once replayed the live args at slots 0 and 1 hold no battery serial
    for gateway in ("gw1111g111", "gw001"):
        record = _rec(gateway, {"charge_rate": _rw("number.gecloud_{}_rate".format(gateway))}, serials=["ce1111g111", "ce2222g222"])
        results, args = _passes(apps, [_src([record])])
        b, w, written = results[0]
        assert _layout(b) == [("discovered", "gecloud:" + gateway, 0)], (gateway, _layout(b))
        assert b["inverters"][0]["serials"] == sorted(["ce1111g111", "ce2222g222", gateway]), b["inverters"][0]["serials"]
        assert w == warnings, (gateway, w)
        assert written and args["num_inverters"] == 1 and args["inverter_type"] == ["GEC"], (gateway, args)
        # Stable on the next passes: slot 0 still matches through the first pass's args, slot 1 is cleared again, nothing is written
        for again, w, written in results[1:]:
            assert again == b and w == warnings and written == [], (gateway, _layout(again), w, written)
        assert args["num_inverters"] == 1 and args["inverter_type"] == ["GEC"] and args["charge_rate"] == ["number.gecloud_{}_rate".format(gateway)], (gateway, args)
    print("PASS: gateway collapses two manual slots")
    return 0


def test_build_takeover_stable_after_replay():
    """A taken-over slot whose discovered entities name no serial stays taken over once replayed: the same bindings, the same warning and no writes."""
    apps = _manual_apps("number.givtcp_CE1111G111_charge_rate")
    apps["soc_percent"] = ["sensor.givtcp_ce1111g111_soc"]
    record = _rec("CE1111G111", {"charge_rate": _rw("number.gecloud_main_rate"), "soc_percent": _ro("sensor.gecloud_main_soc")})
    results, args = _passes(apps, [_src([record])])
    b, w, written = results[0]
    warning = ["Inverter slot 0: gecloud inverter ce1111g111 is also configured manually in apps.yaml - discovery is taking over this slot"]
    assert _layout(b) == [("discovered", "gecloud:CE1111G111", 0)] and w == warning and written, (_layout(b), w, written)
    for again, w, written in results[1:]:
        assert again == b and w == warning and written == [], (_layout(again), w, written)
    assert args["num_inverters"] == 1 and args["inverter_type"] == ["GEC"] and args["charge_rate"] == ["number.gecloud_main_rate"], args
    print("PASS: takeover stable after replay")
    return 0


def test_build_scans_the_given_baseline():
    """The serial scan reads scan_args when given and args otherwise; ge_cloud_serial still comes from the snapshot."""
    apps = _manual_apps("number.givtcp_ce1111g111_charge_rate")
    rewritten = dict(copy.deepcopy(apps), charge_rate=["number.gecloud_rate"])
    sources = [_src([_rec("ce1111g111")])]
    assert _layout(build_bindings(apps, rewritten, sources, None)[0])[0] == ("manual", None, 0)
    assert _layout(build_bindings(apps, rewritten, sources, None, scan_args=copy.deepcopy(apps))[0]) == [("discovered", "gecloud:ce1111g111", 0)]
    assert _layout(build_bindings(dict(apps, ge_cloud_serial="CE1111G111"), rewritten, sources, None, scan_args={})[0]) == [("discovered", "gecloud:ce1111g111", 0)]
    print("PASS: build scans the given baseline")
    return 0


def test_build_dead_slot_taken():
    """A control-only slot 0 (no inverter_type) is free: the record takes it without a warning."""
    apps = _manual_apps("number.givtcp_sa9999s999_charge_rate", types=[])
    b, w = build_bindings(apps, copy.deepcopy(apps), [_src([_rec("ce1111g111")])], None)
    assert _layout(b) == [("discovered", "gecloud:ce1111g111", 0)], _layout(b)
    assert w == [], w
    print("PASS: dead slot taken")
    return 0


def test_build_fifth_inverter():
    """With all four slots manual, a record that matches none of them is not configured."""
    apps = _manual_apps("number.a_charge_rate", "number.b_charge_rate", "number.c_charge_rate", "number.d_charge_rate")
    b, w = build_bindings(apps, copy.deepcopy(apps), [_src([_rec("ce1111g111")])], None)
    assert _layout(b) == [("manual", None, 0), ("manual", None, 1), ("manual", None, 2), ("manual", None, 3)], _layout(b)
    assert w == ["gecloud inverter gecloud:ce1111g111 cannot be configured - all {} inverter slots are in use".format(MAX_INVERTERS)], w
    print("PASS: fifth inverter not configured")
    return 0


def test_build_sticky():
    """A record already holding a slot keeps it whatever the report order; a new record takes the lowest free slot."""
    first, _ = build_bindings({}, {}, [_src([_rec("x11111"), _rec("b11111")])], None)
    assert slot_map(first) == {"gecloud:x11111": 0, "gecloud:b11111": 1}, slot_map(first)
    b, w = build_bindings({}, {}, [_src([_rec("b11111"), _rec("a11111")])], first)
    assert _layout(b) == [("discovered", "gecloud:a11111", 0), ("discovered", "gecloud:b11111", 1)], _layout(b)
    assert w == [], w
    print("PASS: sticky slots")
    return 0


def test_build_release():
    """A report that still drives an inverter but no longer has a record releases that record's slot."""
    first, _ = build_bindings({}, {}, [_src([_rec("a11111"), _rec("b11111")])], None)
    b, w = build_bindings({}, {}, [_src([_rec("a11111")])], first)
    assert _layout(b) == [("discovered", "gecloud:a11111", 0)], _layout(b)
    assert w == [], w
    print("PASS: slot released")
    return 0


def test_build_no_release_on_empty_report():
    """A report with no driven inverter keeps the source's slots exactly as they were, with a warning."""
    first, _ = build_bindings({}, {}, [_src([_rec("a11111", {"charge_rate": _rw("number.a_rate")})])], None)
    for records in ([], [_rec("pv1111", {"pv_power": {"entity_id": "sensor.pv_power", "access": "r"}}, inverter_type=None)]):
        b, w = build_bindings({}, {"charge_rate": ["number.something_else"]}, [_src(records)], first)
        assert _layout(b) == [("discovered", "gecloud:a11111", 0)], _layout(b)
        assert b["inverters"][0] == first["inverters"][0], b["inverters"][0]
        assert w == ["gecloud reported no inverter to configure - keeping its existing slots"], w
    print("PASS: no release on an empty report")
    return 0


def test_build_retained_absent_source():
    """A source absent from sources keeps its slots copied verbatim from previous, summed settings included, with no warning."""
    temp = {"entity_id": "sensor.a_temp_history", "access": "r"}
    entities = {"charge_rate": _rw("number.a_rate"), "pv_power": {"entity_id": "sensor.a_pv_power", "access": "r"}, "load_today": {"entity_id": "sensor.a_load_today", "access": "r"}, "battery_temperature_history": temp}
    first, _ = build_bindings({}, {}, [_src([_rec("a11111", entities), _rec("b11111")], skip_settings={"load_today"})], None)
    b, w = build_bindings({}, {"pv_power": ["sensor.other", "sensor.more"], "load_today": ["sensor.other_load"]}, [], first)
    assert _layout(b) == [("discovered", "gecloud:a11111", 0), ("discovered", "gecloud:b11111", 1)], _layout(b)
    assert b["inverters"] == first["inverters"], b["inverters"]
    assert b["site"]["settings"] == {"battery_temperature_history": temp}, b["site"]  # no fresh record to take it from: kept from previous
    assert b["inverters"][0]["settings"]["pv_power"] == {"entity_id": "sensor.a_pv_power", "access": "r"}
    assert b["inverters"][0] is not first["inverters"][0] and b["inverters"][0]["settings"] is not first["inverters"][0]["settings"]
    assert w == [], w
    print("PASS: absent source keeps its slots verbatim")
    return 0


def test_build_sticky_never_overrides_unrelated_manual():
    """A previous slot now held by a manual inverter sharing no serial is left alone: the record moves, with no takeover warning."""
    first, _ = build_bindings({}, {}, [_src([_rec("a11111", {"charge_rate": _rw("number.a_rate")})])], None)
    apps = _manual_apps("number.givtcp_sa9999s999_charge_rate")
    manual = {"slot": 0, "origin": "manual", "source": None, "device_id": None, "inverter_type": "GE", "serials": [], "settings": {"charge_rate": {"entity_id": "number.givtcp_sa9999s999_charge_rate"}}}
    # (a) the source reports the record again
    b, w = build_bindings(apps, copy.deepcopy(apps), [_src([_rec("a11111", {"charge_rate": _rw("number.a_rate")})])], first)
    assert _layout(b) == [("manual", None, 0), ("discovered", "gecloud:a11111", 1)], _layout(b)
    assert b["inverters"][0] == manual, b["inverters"][0]
    assert w == [], w
    # (b) the source is absent: the retained entry moves to the lowest free slot, otherwise unchanged
    b, w = build_bindings(apps, copy.deepcopy(apps), [], first)
    assert _layout(b) == [("manual", None, 0), ("discovered", "gecloud:a11111", 1)], _layout(b)
    assert b["inverters"][0] == manual and b["inverters"][1] == dict(first["inverters"][0], slot=1), b["inverters"]
    assert w == [], w
    # A retained entry with no slot left is dropped with the no-room warning
    apps = _manual_apps("number.a_charge_rate", "number.b_charge_rate", "number.c_charge_rate", "number.d_charge_rate")
    b, w = build_bindings(apps, copy.deepcopy(apps), [], first)
    assert _layout(b) == [("manual", None, 0), ("manual", None, 1), ("manual", None, 2), ("manual", None, 3)], _layout(b)
    assert w == ["gecloud inverter gecloud:a11111 cannot be configured - all {} inverter slots are in use".format(MAX_INVERTERS)], w
    print("PASS: sticky slot never overrides an unrelated manual inverter")
    return 0


def test_build_displaced_sticky_waits_for_kept_sticky():
    """Every previous placement that can keep its slot is placed before a displaced one looks for a free slot."""
    first, _ = build_bindings({}, {}, [_src([_rec("a11111"), _rec("b11111")])], None)
    assert slot_map(first) == {"gecloud:a11111": 0, "gecloud:b11111": 1}, slot_map(first)
    apps = _manual_apps("number.givtcp_sa9999s999_charge_rate")
    expected = [("manual", None, 0), ("discovered", "gecloud:b11111", 1), ("discovered", "gecloud:a11111", 2)]
    # Fresh path: the source reports both again
    b, w = build_bindings(apps, copy.deepcopy(apps), [_src([_rec("a11111"), _rec("b11111")])], first)
    assert _layout(b) == expected and w == [], (_layout(b), w)
    # Retained path: the source is absent
    b, w = build_bindings(apps, copy.deepcopy(apps), [], first)
    assert _layout(b) == expected and w == [], (_layout(b), w)
    assert b["inverters"][1] == first["inverters"][1] and b["inverters"][2] == dict(first["inverters"][0], slot=2), b["inverters"]
    print("PASS: displaced sticky entry waits for the kept ones")
    return 0


def test_build_duplicate_device_id():
    """Within one pass the first record with a device_id is placed and a later one with the same device_id is ignored."""
    b, w = build_bindings({}, {}, [_src([_rec("a11111", {"charge_rate": _rw("number.first")}), _rec("b11111"), _rec("a11111", {"charge_rate": _rw("number.second")})])], None)
    assert _layout(b) == [("discovered", "gecloud:a11111", 0), ("discovered", "gecloud:b11111", 1)], _layout(b)
    assert b["inverters"][0]["settings"] == {"charge_rate": _rw("number.first")}, b["inverters"][0]
    assert w == [], w
    print("PASS: duplicate device_id ignored")
    return 0


def test_build_hole_warns():
    """A free slot below a configured one, with nothing to fill it, is warned about."""
    apps = _manual_apps("number.a_charge_rate", "number.b_charge_rate", "number.c_charge_rate", types=["GE", "", "GE"])
    b, w = build_bindings(apps, copy.deepcopy(apps), [], None)
    assert _layout(b) == [("manual", None, 0), ("free", None, 1), ("manual", None, 2)], _layout(b)
    assert b["inverters"][1] == {"slot": 1, "origin": "free", "source": None, "device_id": None, "inverter_type": None, "serials": [], "settings": {}}, b["inverters"][1]
    assert w == ["Inverter slot 1 is empty below a configured inverter - it has no inverter_type and Predbat will stop on it"], w
    print("PASS: hole warned about")
    return 0


def test_build_site_setting():
    """battery_temperature_history comes from the lowest-numbered discovered slot and leaves the slots' settings."""
    temp_a = {"entity_id": "sensor.a_temp_history", "access": "r"}
    temp_b = {"entity_id": "sensor.b_temp_history", "access": "r"}
    rec_a = _rec("a11111", {"charge_rate": _rw("number.a_rate"), "battery_temperature_history": temp_a})
    rec_b = _rec("b11111", {"charge_rate": _rw("number.b_rate"), "battery_temperature_history": temp_b})
    b, w = build_bindings({}, {}, [_src([rec_a, rec_b])], None)
    assert _layout(b) == [("discovered", "gecloud:a11111", 0), ("discovered", "gecloud:b11111", 1)], _layout(b)
    assert b["site"]["settings"] == {"battery_temperature_history": temp_a}, b["site"]
    assert all("battery_temperature_history" not in entry["settings"] for entry in b["inverters"])
    assert w == [], w
    # The lowest slot wins, not the first record reported
    first, _ = build_bindings({}, {}, [_src([rec_b, rec_a])], None)
    b, w = build_bindings({}, {}, [_src([rec_a, rec_b])], first)
    assert _layout(b) == [("discovered", "gecloud:b11111", 0), ("discovered", "gecloud:a11111", 1)], _layout(b)
    assert b["site"]["settings"] == {"battery_temperature_history": temp_b}, b["site"]
    assert w == [], w
    print("PASS: site setting from the lowest slot")
    return 0


def test_build_pv_only():
    """A record with no inverter_type takes no slot; with include_pv_only its pv_power and pv_today go to site extras."""
    pv = _rec("pv1111", {"pv_power": {"entity_id": "sensor.pv1111_pv_power", "access": "r"}, "pv_today": {"entity_id": "sensor.pv1111_pv_today", "access": "r"}}, inverter_type=None)
    b, w = build_bindings({}, {}, [_src([_rec("a11111"), pv])], None)
    assert _layout(b) == [("discovered", "gecloud:a11111", 0)], _layout(b)
    assert b["site"]["extras"] == {}, b["site"]
    assert w == [], w
    b, w = build_bindings({}, {}, [_src([_rec("a11111"), pv], include_pv_only=True)], None)
    assert _layout(b) == [("discovered", "gecloud:a11111", 0)], _layout(b)
    assert b["site"]["extras"] == {"pv_power": ["sensor.pv1111_pv_power"], "pv_today": ["sensor.pv1111_pv_today"]}, b["site"]
    assert w == [], w
    print("PASS: PV-only records")
    return 0


def test_build_user_extras():
    """apps.yaml summed entries at or above num_inverters are the user's extras, ahead of PV-only entries."""
    apps = _manual_apps("number.givtcp_sa9999s999_charge_rate")
    apps["pv_power"] = ["sensor.manual_pv_power", "sensor.extra_pv_power"]
    pv = _rec("pv1111", {"pv_power": {"entity_id": "sensor.pv1111_pv_power", "access": "r"}}, inverter_type=None)
    b, w = build_bindings(apps, copy.deepcopy(apps), [_src([_rec("a11111"), pv], include_pv_only=True)], None)
    assert _layout(b) == [("manual", None, 0), ("discovered", "gecloud:a11111", 1)], _layout(b)
    assert b["site"]["extras"] == {"pv_power": ["sensor.extra_pv_power", "sensor.pv1111_pv_power"]}, b["site"]
    assert b["inverters"][0]["settings"]["pv_power"] == {"entity_id": "sensor.manual_pv_power"}
    assert w == [], w
    print("PASS: user extras ahead of PV-only")
    return 0


def test_build_summed_from_apps_yaml():
    """A manual slot's summed entry and the user's extras come from apps.yaml, not from a live list replay has rewritten."""
    apps = _manual_apps("number.givtcp_sa9999s999_charge_rate")
    apps["load_today"] = ["sensor.manual_load_today", "sensor.extra_load_today"]
    args = copy.deepcopy(apps)
    args["load_today"] = ["sensor.gecloud_load_today", "sensor.manual_load_today", "sensor.extra_load_today", "sensor.stray"]
    b, w = build_bindings(apps, args, [_src([_rec("a11111", {"load_today": {"entity_id": "sensor.gecloud_load_today", "access": "r"}})])], None)
    assert _layout(b) == [("manual", None, 0), ("discovered", "gecloud:a11111", 1)], _layout(b)
    assert b["inverters"][0]["settings"]["load_today"] == {"entity_id": "sensor.manual_load_today"}, b["inverters"][0]
    assert b["site"]["extras"] == {"load_today": ["sensor.extra_load_today"]}, b["site"]
    assert w == [], w
    # A taken-over slot contributes no summed entry from apps.yaml for its index (its unbound charge_rate is the user's
    # kept value); its extras still survive
    apps = _manual_apps("number.givtcp_a11111_charge_rate")
    apps["load_today"] = ["sensor.manual_load_today", "sensor.extra_load_today"]
    b, w = build_bindings(apps, copy.deepcopy(apps), [_src([_rec("a11111")])], None)
    assert _layout(b) == [("discovered", "gecloud:a11111", 0)], _layout(b)
    assert b["inverters"][0]["settings"] == {"charge_rate": {"entity_id": "number.givtcp_a11111_charge_rate", "user_fallback": True}}, b["inverters"][0]
    assert b["site"]["extras"] == {"load_today": ["sensor.extra_load_today"]}, b
    assert w == ["Inverter slot 0: gecloud inverter a11111 is also configured manually in apps.yaml - discovery is taking over this slot"], w
    print("PASS: summed settings read from apps.yaml")
    return 0


def test_build_manual_settings_shape():
    """A manual slot's settings: entity ids as entity_id, literals as value, no access, only binding settings."""
    apps = {"num_inverters": 1, "inverter_type": ["GE"], "charge_rate": ["number.a"], "reserve": [0], "givtcp_rest": ["http://h:6345"], "inverter_limit_charge": [3000]}
    b, w = build_bindings(apps, copy.deepcopy(apps), [], None)
    assert _layout(b) == [("manual", None, 0)], _layout(b)
    assert b["inverters"][0]["settings"] == {"charge_rate": {"entity_id": "number.a"}, "reserve": {"value": 0}}, b["inverters"][0]["settings"]
    assert w == [], w
    print("PASS: manual settings shape")
    return 0


def test_build_record_without_serial_or_entities():
    """A record with no hardware serial and no entities is still allocated, with empty serials and settings."""
    b, w = build_bindings({}, {}, [_src([{"device_id": "gecloud:bare", "inverter_type": "GEC"}])], None)
    assert _layout(b) == [("discovered", "gecloud:bare", 0)], _layout(b)
    assert b["inverters"][0]["serials"] == [] and b["inverters"][0]["settings"] == {}
    assert w == [], w
    print("PASS: record without serial or entities")
    return 0


class _ReadTracker(dict):
    """A dict that records every key read through [], get or in, to prove replay never looks at a key."""

    def __init__(self, *args, **kwargs):
        """Build the dict with nothing read yet."""
        super().__init__(*args, **kwargs)
        self.read = set()

    def __getitem__(self, key):
        """Record the key, then read it."""
        self.read.add(key)
        return super().__getitem__(key)

    def get(self, key, default=None):
        """Record the key, then read it."""
        self.read.add(key)
        return super().get(key, default)

    def __contains__(self, key):
        """Record the key, then test for it."""
        self.read.add(key)
        return super().__contains__(key)


def _apply(bindings, apps_yaml, args):
    """Replay bindings into args through a set_arg with PredBat.set_arg's semantics; return the (setting, index) pairs replay reported, checked against the calls made."""
    calls = []

    def set_arg(arg, value, index=None):
        """Record the call, refuse a per-entry None (PredBat.set_arg would delete the whole key), then apply it as PredBat.set_arg does."""
        assert not (value is None and index is not None), "set_arg({}, None, index={}) deletes the whole key".format(arg, index)
        calls.append((arg, index))
        if value is None:
            if arg in args:
                del args[arg]
        elif index is not None:
            if arg not in args:
                args[arg] = []
            while len(args[arg]) <= index:
                args[arg].append(None)
            args[arg][index] = value
        else:
            args[arg] = value

    written = replay_bindings(bindings, apps_yaml, args, set_arg)
    assert written == calls, (written, calls)
    return written


def _bind(apps, records, args=None, previous=None, **options):
    """Bindings for the snapshot apps and one gecloud source of records, with the live args (a copy of apps unless given)."""
    args = copy.deepcopy(apps) if args is None else args
    bindings, _ = build_bindings(apps, args, [_src(records, **options)], previous)
    return bindings, args


def _ro(entity_id):
    """A read-only entity descriptor."""
    return {"entity_id": entity_id, "access": "r"}


def _passes(apps, sources, count=3, args=None):
    """
    count coordinator-style passes: build, then replay into args, each pass building on the last pass's bindings.

    The serial scan reads a copy of args taken before the first pass, as the coordinator's baseline does. Returns
    ([(bindings, warnings, written)] one per pass, args as the last pass left them).
    """
    args = copy.deepcopy(apps) if args is None else args
    baseline = copy.deepcopy(args)
    previous = None
    results = []
    for _ in range(count):
        bindings, warnings = build_bindings(apps, args, sources, previous, scan_args=baseline)
        written = _apply(bindings, apps, args)
        results.append((copy.deepcopy(bindings), warnings, written))
        previous = bindings
    return results, args


def _phase_passes(apps, phases, args=None, extra=2):
    """
    One coordinator-style pass per entry of phases (a list of sources), then `extra` more with the last sources.

    Each pass builds on the last pass's bindings and replays into args; the serial scan reads a copy of args
    taken before the first pass, as the coordinator's baseline does. Returns ([(bindings, warnings, written)], args).
    """
    args = copy.deepcopy(apps) if args is None else args
    baseline = copy.deepcopy(args)
    previous = None
    results = []
    for sources in list(phases) + [phases[-1]] * extra:
        bindings, warnings = build_bindings(apps, args, sources, previous, scan_args=baseline)
        written = _apply(bindings, apps, args)
        results.append((copy.deepcopy(bindings), warnings, written))
        previous = bindings
    return results, args


def _moved(old, new, serial):
    """The warning a compacting move gives."""
    return "Inverter slot {} moved to slot {}: gecloud inverter gecloud:{} closes the gap left by a device that is no longer reported".format(old, new, serial)


def _full(serial):
    """A record binding a control, a per-slot sensor and a compact summed total for serial."""
    return _rec(serial, {"charge_rate": _rw("number.{}_rate".format(serial)), "soc_percent": _ro("sensor.{}_soc".format(serial)), "load_today": _ro("sensor.{}_load_today".format(serial))})


def _assert_settled(results, start, warnings_each=()):
    """Every pass from index start on wrote nothing and warned about nothing but warnings_each (a takeover warns on every pass)."""
    for bindings, warnings, written in results[start:]:
        assert written == [] and warnings == list(warnings_each), (warnings, written)


def _capped(serial):
    """A record for serial whose entities bind charge_rate and its charge power cap."""
    return _rec(serial, {"charge_rate": _rw("number.{}_rate".format(serial)), "inverter_limit_charge": _ro("sensor.{}_charge_max".format(serial))})


def test_replay_written_tuning_from_the_record():
    """A cap a record binds, with apps.yaml silent, is written from the record at its slot."""
    b, args = _bind({}, [_capped("a11111")])
    assert desired_args(b, {}, args)["inverter_limit_charge"] == ["sensor.a11111_charge_max"], desired_args(b, {}, args)
    _apply(b, {}, args)
    assert args["inverter_limit_charge"] == ["sensor.a11111_charge_max"], args
    print("PASS: replay written tuning from the record")
    return 0


def test_replay_written_tuning_user_wins():
    """A cap apps.yaml gives a slot is the slot's own value; a single value is inverter 0's; a slot the user leaves empty takes the record's."""
    for given in ([3000], 3000):
        apps = {"inverter_limit_charge": given}
        b, args = _bind(apps, [_capped("a11111")])
        _apply(b, apps, args)
        assert args["inverter_limit_charge"] == [3000], (given, args)
    apps = {"num_inverters": 2, "inverter_limit_charge": [3000]}
    b, args = _bind(apps, [_capped("a11111"), _capped("b11111")])
    _apply(b, apps, args)
    assert args["inverter_limit_charge"] == [3000, "sensor.b11111_charge_max"], args
    print("PASS: replay written tuning, user wins")
    return 0


def test_replay_written_tuning_left_alone_when_no_record_binds_it():
    """No record binds the cap: it is not decided, so apps.yaml's value survives. A manual slot beside a binding record keeps its live entry."""
    apps = {"inverter_limit_charge": [2500]}
    b, args = _bind(apps, [_rec("a11111", {"charge_rate": _rw("number.a_rate")})])
    assert "inverter_limit_charge" not in desired_args(b, apps, args), desired_args(b, apps, args)
    _apply(b, apps, args)
    assert args["inverter_limit_charge"] == [2500], args
    apps = dict(_manual_apps("number.givtcp_sa9999s999_charge_rate"), inverter_limit_charge=[2000])
    apps["num_inverters"] = 2
    b, args = _bind(apps, [_capped("a11111")])
    _apply(b, apps, args)
    assert [entry["origin"] for entry in b["inverters"]] == ["manual", "discovered"], b["inverters"]
    assert args["inverter_limit_charge"] == [2000, "sensor.a11111_charge_max"], args
    print("PASS: replay written tuning left alone when no record binds it")
    return 0


def test_replay_written_tuning_moves_with_its_inverter():
    """Compaction moves b11111 from slot 1 to slot 0, and its record's cap goes with it."""
    results, args = _phase_passes({}, [[_src([_capped("a11111"), _capped("b11111")])], [_src([_capped("b11111")])]])
    assert _layout(results[1][0]) == [("discovered", "gecloud:b11111", 0)], _layout(results[1][0])
    assert args["inverter_limit_charge"] == ["sensor.b11111_charge_max"], args
    print("PASS: replay written tuning moves with its inverter")
    return 0


def test_replay_written_tuning_user_list_survives_a_late_inverter():
    """A user's cap list outlives a pass with fewer slots: the inverter that joins a cycle late gets the user's entry, not nothing."""
    apps = {"inverter_limit_charge": [3000, 5000]}
    results, args = _phase_passes(apps, [[_src([_capped("a11111")])], [_src([_capped("a11111"), _capped("b11111")])]])
    assert args["inverter_limit_charge"] == [3000, 5000], args["inverter_limit_charge"]
    print("PASS: replay written tuning user list survives a late inverter")
    return 0

def _late_kept(apps, args=None):
    """Replay one inverter and then two, each binding charge_rate and keeping export_limit, into args: the args left."""
    records = [_rec(serial, {"charge_rate": _rw("number.{}_rate".format(serial)), "export_limit": _ro("sensor.{}_export".format(serial))}) for serial in ("a11111", "b11111")]
    keep = {"keep_user_settings": ("export_limit",)}
    _, args = _phase_passes(apps, [[_src(records[:1], **keep)], [_src(records, **keep)]], args=args)
    return args


def test_replay_kept_list_survives_a_late_inverter():
    """A kept list's entry for an inverter that joins a pass late is the user's, not nothing, once the first pass has shortened the live list."""
    own = ["sensor.a11111_export", "sensor.b11111_export"]
    cases = [
        ([2000, 1600], [2000, 1600]),
        ([0, 0], [0, 0]),
        ([None, 1600], [own[0], 1600]),
        ([2000], [2000, own[1]]),
        (["{cap_a}", "{cap_b}"], ["{cap_a}", "{cap_b}"]),
        # An unresolved pattern is never written into args: the late slot is left unset
        ([2000, "re:(sensor.b_cap)"], [2000, None]),
    ]
    for given, expected in cases:
        args = _late_kept({"export_limit": given})
        assert args["export_limit"] == expected, (given, args["export_limit"])
    print("PASS: replay kept list survives a late inverter")
    return 0


def test_replay_kept_resolved_pattern_stays_resolved():
    """A kept re: entry Predbat resolved before the first pass stays as resolved while the live list reaches it."""
    apps = {"export_limit": ["re:(sensor.a_cap)", "re:(sensor.b_cap)"]}
    record = _rec("a11111", {"charge_rate": _rw("number.a_rate"), "export_limit": _ro("sensor.a11111_export")})
    b, args = _bind(apps, [record], args={"export_limit": ["sensor.a_cap", "sensor.b_cap"]}, keep_user_settings=("export_limit",))
    _apply(b, apps, args)
    assert args["export_limit"] == ["sensor.a_cap"], args
    print("PASS: replay kept resolved pattern stays resolved")
    return 0


def test_replay_kept_sensor_and_invert_survive_a_late_inverter():
    """A kept power sensor and the user's flag for it both come back for an inverter that joins late: neither lost nor taken from its record."""
    records = [_rec(serial, {"charge_rate": _rw("number.{}_rate".format(serial)), "battery_power": dict(_ro("sensor.{}_power".format(serial)), invert=invert)}) for serial, invert in (("a11111", True), ("b11111", False))]
    keep = {"keep_user_settings": ("battery_power", "battery_power_invert")}
    for sensors, flags in ((["sensor.mine_a", "sensor.mine_b"], [False, True]), (["sensor.mine_a", "sensor.mine_b"], True)):
        apps = {"battery_power": sensors, "battery_power_invert": flags}
        _, args = _phase_passes(apps, [[_src(records[:1], **keep)], [_src(records, **keep)]])
        assert args["battery_power"] == sensors and args["battery_power_invert"] == flags, (flags, args["battery_power"], args["battery_power_invert"])
    print("PASS: replay kept sensor and invert survive a late inverter")
    return 0


def _unresolved_passes(apps, live, phases, keep):
    """Replay the phases' records, then the last again twice, into live with keep_user_settings keep: a copy of args after every pass."""
    args = copy.deepcopy(live)
    previous = None
    seen = []
    for records in list(phases) + [phases[-1]] * 2:
        bindings, _ = build_bindings(apps, args, [_src(records, keep_user_settings=keep)], previous, scan_args=copy.deepcopy(live))
        _apply(bindings, apps, args)
        seen.append(copy.deepcopy(args))
        previous = bindings
    return seen


def test_replay_kept_unresolved_pattern_stays_unset():
    """A kept re: entry that never resolved leaves its slot unset on every pass, and never on the entity of an inverter that left."""
    a, b, c = [_rec(serial, {"charge_rate": _rw("number.{}_rate".format(serial)), "export_limit": _ro("sensor.{}_export".format(serial))}) for serial in ("a11111", "b11111", "c11111")]
    apps = {"export_limit": [3000, "re:(sensor.nope)"]}
    for args in _unresolved_passes(apps, {"export_limit": [3000, None]}, [[a], [a, b]], ("export_limit",)):
        assert args["export_limit"] in ([3000], [3000, None]), args["export_limit"]
    seen = _unresolved_passes(apps, {"export_limit": [3000, None]}, [[a, b, c], [a, c]], ("export_limit",))
    for args in seen:
        assert args["export_limit"][:2] == [3000, None] and "sensor.b11111_export" not in args["export_limit"], args["export_limit"]
    assert seen[-1]["export_limit"] == [3000, None], seen[-1]["export_limit"]
    print("PASS: replay kept unresolved pattern stays unset")
    return 0


def test_replay_kept_unresolved_power_sensor_and_flag():
    """Under the Hub's options an unresolved power sensor stays unset and the user's flag, scalar or list, is as origin/main left it."""
    records = [_rec(serial, {"charge_rate": _rw("number.{}_rate".format(serial)), "battery_power": dict(_ro("sensor.{}_power".format(serial)), invert=True)}) for serial in ("a11111", "b11111")]
    sensors = ["sensor.u0", "re:(sensor.nope)"]
    for flags, expected in ((False, False), ([False, True], None)):
        live = {"battery_power": ["sensor.u0", None], "battery_power_invert": flags}
        args = _unresolved_passes({"battery_power": sensors, "battery_power_invert": flags}, live, [records[:1], records], GATEWAY_KEEP_USER_SETTINGS)[-1]
        assert args["battery_power"] == ["sensor.u0", None], (flags, args["battery_power"])
        flag = args["battery_power_invert"]
        assert (flag if not isinstance(flag, list) else flag[1]) is expected, (flags, flag)
    print("PASS: replay kept unresolved power sensor and flag")
    return 0


def test_compact_two_first_released():
    """Two discovered, slot 0 released: the device in slot 1 moves to slot 0, its whole configuration is rewritten and every list shortened."""
    results, args = _phase_passes({}, [[_src([_full("a11111"), _full("b11111")])], [_src([_full("b11111")])]])
    assert _layout(results[0][0]) == [("discovered", "gecloud:a11111", 0), ("discovered", "gecloud:b11111", 1)], _layout(results[0][0])
    bindings, warnings, written = results[1]
    assert _layout(bindings) == [("discovered", "gecloud:b11111", 0)], _layout(bindings)
    assert warnings == [_moved(1, 0, "b11111")], warnings
    assert all(index is None for _, index in written), written  # every list is shortened, so every write is a whole value
    assert args["num_inverters"] == 1 and args["inverter_type"] == ["GEC"], args
    assert args["charge_rate"] == ["number.b11111_rate"] and args["soc_percent"] == ["sensor.b11111_soc"], args
    assert args["load_today"] == ["sensor.b11111_load_today"] and args["pv_power"] == [0], args
    moved = results[1][0]["inverters"][0]
    assert moved == dict(results[0][0]["inverters"][1], slot=0), moved  # everything but slot is the entry it was
    _assert_settled(results, 2)
    print("PASS: compact two, first released")
    return 0


def test_compact_three_middle_released():
    """Three discovered, the middle one released: the top one moves down to slot 1."""
    results, args = _phase_passes({}, [[_src([_full("a11111"), _full("b11111"), _full("c11111")])], [_src([_full("a11111"), _full("c11111")])]])
    bindings, warnings, _ = results[1]
    assert _layout(bindings) == [("discovered", "gecloud:a11111", 0), ("discovered", "gecloud:c11111", 1)], _layout(bindings)
    assert warnings == [_moved(2, 1, "c11111")], warnings
    assert args["num_inverters"] == 2 and args["charge_rate"] == ["number.a11111_rate", "number.c11111_rate"], args
    assert args["load_today"] == ["sensor.a11111_load_today", "sensor.c11111_load_today"], args
    _assert_settled(results, 2)
    print("PASS: compact three, middle released")
    return 0


def test_compact_around_manual():
    """[discovered A, manual M, discovered B], A released: B moves to slot 0 and M stays at slot 1."""
    apps = _manual_apps("number.dead_rate", "number.m_rate", types=["", "GE"])
    results, args = _phase_passes(apps, [[_src([_full("a11111"), _full("b11111")])], [_src([_full("b11111")])]])
    assert _layout(results[0][0]) == [("discovered", "gecloud:a11111", 0), ("manual", None, 1), ("discovered", "gecloud:b11111", 2)], _layout(results[0][0])
    bindings, warnings, _ = results[1]
    assert _layout(bindings) == [("discovered", "gecloud:b11111", 0), ("manual", None, 1)], _layout(bindings)
    assert warnings == [_moved(2, 0, "b11111")], warnings
    assert args["num_inverters"] == 2 and args["inverter_type"] == ["GEC", "GE"] and args["charge_rate"] == ["number.b11111_rate", "number.m_rate"], args
    _assert_settled(results, 2)
    print("PASS: compact around a manual slot")
    return 0


def test_compact_takeover_pinned():
    """A takeover slot below a released device is not moved; a released device below a takeover slot leaves a hole, with nothing to move."""
    # Takeover at 0, released A at 1, B above it: B moves to 1, the takeover stays at 0
    apps = _manual_apps("number.givtcp_t11111_rate")
    results, args = _phase_passes(apps, [[_src([_full("t11111"), _full("a11111"), _full("b11111")])], [_src([_full("t11111"), _full("b11111")])]])
    assert _layout(results[0][0]) == [("discovered", "gecloud:t11111", 0), ("discovered", "gecloud:a11111", 1), ("discovered", "gecloud:b11111", 2)], _layout(results[0][0])
    takeover = "Inverter slot 0: gecloud inverter t11111 is also configured manually in apps.yaml - discovery is taking over this slot"
    bindings, warnings, _ = results[1]
    assert _layout(bindings) == [("discovered", "gecloud:t11111", 0), ("discovered", "gecloud:b11111", 1)], _layout(bindings)
    assert warnings == [takeover, _moved(2, 1, "b11111")], warnings
    _assert_settled(results, 2, [takeover])
    # Released A at 0, below a takeover of the manual slot 1: the takeover is pinned, so nothing moves and the hole is warned about
    apps = _manual_apps("number.dead_rate", "number.givtcp_t11111_rate", types=["", "GE"])
    results, args = _phase_passes(apps, [[_src([_full("a11111"), _full("t11111")])], [_src([_full("t11111")])]])
    assert _layout(results[0][0]) == [("discovered", "gecloud:a11111", 0), ("discovered", "gecloud:t11111", 1)], _layout(results[0][0])
    hole = "Inverter slot 0 is empty below a configured inverter - it has no inverter_type and Predbat will stop on it"
    takeover = "Inverter slot 1: gecloud inverter t11111 is also configured manually in apps.yaml - discovery is taking over this slot"
    for bindings, warnings, _ in results[1:]:
        assert _layout(bindings) == [("free", None, 0), ("discovered", "gecloud:t11111", 1)], _layout(bindings)
        assert warnings == [takeover, hole], warnings
    assert results[2][2] == [] and results[3][2] == [], results
    print("PASS: takeover slots are pinned")
    return 0


def test_compact_not_on_empty_or_absent_report():
    """A report with no driven inverter, or a source absent, keeps every slot it had: nothing is released, so nothing moves or is written."""
    empty = "gecloud reported no inverter to configure - keeping its existing slots"
    for sources, warnings_each in (([_src([])], [empty]), ([], [])):
        results, args = _phase_passes({}, [[_src([_full("a11111"), _full("b11111")])], sources])
        for bindings, warnings, _ in results[1:]:
            assert _layout(bindings) == [("discovered", "gecloud:a11111", 0), ("discovered", "gecloud:b11111", 1)], _layout(bindings)
            assert warnings == warnings_each, warnings
        _assert_settled(results, 1, warnings_each)
        assert args["charge_rate"] == ["number.a11111_rate", "number.b11111_rate"] and args["num_inverters"] == 2, args
    print("PASS: no compaction on an empty or absent report")
    return 0


def test_compact_residual_hole():
    """The user's dead apps.yaml slot below manual slots, taken by a device that is then released, stays free with the hole warning and no move."""
    apps = _manual_apps("number.dead_rate", "number.m_rate", "number.givtcp_t11111_rate", types=["", "GE", "GE"])
    results, args = _phase_passes(apps, [[_src([_full("a11111"), _full("t11111")])], [_src([_full("t11111")])]])
    assert _layout(results[0][0]) == [("discovered", "gecloud:a11111", 0), ("manual", None, 1), ("discovered", "gecloud:t11111", 2)], _layout(results[0][0])
    hole = "Inverter slot 0 is empty below a configured inverter - it has no inverter_type and Predbat will stop on it"
    takeover = "Inverter slot 2: gecloud inverter t11111 is also configured manually in apps.yaml - discovery is taking over this slot"
    for bindings, warnings, _ in results[1:]:
        assert _layout(bindings) == [("free", None, 0), ("manual", None, 1), ("discovered", "gecloud:t11111", 2)], _layout(bindings)
        assert warnings == [takeover, hole], warnings
    assert args["inverter_type"] == [None, "GE", "GEC"] and args["num_inverters"] == 3, args
    assert results[2][2] == [] and results[3][2] == [], results
    print("PASS: residual hole stays, warned")
    return 0


def test_replay_discovered_only():
    """Manual slot 0's entries are never written; discovered slot 1 gets inverter_type and each bound setting at index 1."""
    apps = _manual_apps("number.givtcp_sa9999s999_charge_rate")
    apps["soc_percent"] = ["sensor.givtcp_sa9999s999_soc"]
    b, args = _bind(apps, [_rec("a11111", {"charge_rate": _rw("number.a_rate"), "soc_percent": _ro("sensor.a_soc")})])
    assert _layout(b) == [("manual", None, 0), ("discovered", "gecloud:a11111", 1)], _layout(b)
    written = _apply(b, apps, args)
    assert written == [("battery_power_invert", 1), ("charge_rate", 1), ("grid_power_invert", 1), ("inverter_type", 1), ("load_power_invert", 1), ("num_inverters", None), ("pv_power", 1), ("soc_percent", 1)], written
    assert args == {
        "num_inverters": 2,
        "inverter_type": ["GE", "GEC"],
        "charge_rate": ["number.givtcp_sa9999s999_charge_rate", "number.a_rate"],
        "soc_percent": ["sensor.givtcp_sa9999s999_soc", "sensor.a_soc"],
        "pv_power": [None, 0],
        "battery_power_invert": [None, False],
        "grid_power_invert": [None, False],
        "load_power_invert": [None, False],
    }, args
    print("PASS: replay writes the discovered slot only")
    return 0


def test_replay_clears_unbound():
    """A reset setting the record does not bind, set in args at the discovered slot, is cleared; givtcp_rest is never touched."""
    apps = _manual_apps("number.givtcp_sa9999s999_charge_rate")
    args = copy.deepcopy(apps)
    args["battery_voltage"] = [None, "sensor.stale_voltage"]
    args["givtcp_rest"] = [None, "http://old:6345"]
    b, args = _bind(apps, [_rec("a11111", {"charge_rate": _rw("number.a_rate")})], args=args, reset_settings=("battery_voltage",))
    written = _apply(b, apps, args)
    # Every entry left is None, so each key goes in one whole-value delete
    assert written == [("battery_power_invert", 1), ("battery_voltage", None), ("charge_rate", 1), ("grid_power_invert", 1), ("inverter_type", 1), ("load_power_invert", 1), ("num_inverters", None), ("pv_power", 1)], written
    assert "battery_voltage" not in args and args["givtcp_rest"] == [None, "http://old:6345"], args
    assert args["charge_rate"] == ["number.givtcp_sa9999s999_charge_rate", "number.a_rate"], args
    print("PASS: replay clears what the record does not bind")
    return 0


def test_replay_clear_entry_whole_value():
    """Clearing one entry of a list that keeps a value elsewhere is one whole-value write of the full list, never set_arg(key, None, index)."""
    apps = _manual_apps("number.givtcp_sa9999s999_charge_rate")
    apps["battery_power"] = ["sensor.m_battery_power"]
    apps["givtcp_rest"] = ["http://m:6345"]
    args = copy.deepcopy(apps)
    args["battery_power"] = ["sensor.m_battery_power", "sensor.stale_battery_power"]
    args["givtcp_rest"] = ["http://m:6345", "http://old:6345"]
    b, args = _bind(apps, [_rec("a11111", {"charge_rate": _rw("number.a_rate")})], args=args, reset_settings=("battery_power",))
    written = _apply(b, apps, args)
    assert written == [("battery_power", None), ("battery_power_invert", 1), ("charge_rate", 1), ("grid_power_invert", 1), ("inverter_type", 1), ("load_power_invert", 1), ("num_inverters", None), ("pv_power", 1)], written
    assert args["battery_power"] == ["sensor.m_battery_power", None] and args["givtcp_rest"] == ["http://m:6345", "http://old:6345"], args
    print("PASS: one entry cleared by a whole-value write")
    return 0


def test_replay_shortens_long_list():
    """A live list longer than the slot count is shortened by one whole-value write."""
    args = {"charge_rate": ["number.old0", "number.old1", "number.old2"], "inverter_type": ["X", "Y"], "num_inverters": 2}
    b, args = _bind({}, [_rec("a11111", {"charge_rate": _rw("number.a_rate")})], args=args)
    written = _apply(b, {}, args)
    assert written == [("battery_power_invert", 0), ("charge_rate", None), ("grid_power_invert", 0), ("inverter_type", None), ("load_power_invert", 0), ("num_inverters", None), ("pv_power", 0)], written
    invert = {"battery_power_invert": [False], "grid_power_invert": [False], "load_power_invert": [False]}
    assert args == dict({"charge_rate": ["number.a_rate"], "inverter_type": ["GEC"], "num_inverters": 1, "pv_power": [0]}, **invert), args
    print("PASS: a long live list is shortened")
    return 0


def test_replay_trailing_unbound_slot_keeps_list_length():
    """The last slot's record binds no soc_max and apps.yaml gives none: the list still has an entry for every slot, None at the last.

    Index writes alone left it one short (["sensor.a_capacity"] for two inverters), so inverter 1 read past its end and
    logged "Out of range index" every cycle. A second pass writes nothing.
    """
    records = [_rec("a11111", {"charge_rate": _rw("number.a_rate"), "soc_max": _ro("sensor.a_capacity")}), _rec("b22222", {"charge_rate": _rw("number.b_rate")})]
    b, args = _bind({}, records, args={})
    _apply(b, {}, args)
    assert args["num_inverters"] == 2 and args["soc_max"] == ["sensor.a_capacity", None], args
    again, _ = build_bindings({}, args, [_src(records)], b)
    assert _apply(again, {}, args) == [], args
    print("PASS: a trailing unbound slot keeps the list as long as the slot count")
    return 0


def test_replay_tuning_untouched():
    """inverter_battery_rate_min at the discovered slot is neither read nor written."""
    apps = _manual_apps("number.givtcp_sa9999s999_charge_rate")
    apps["inverter_battery_rate_min"] = [100]
    args = _ReadTracker(copy.deepcopy(apps))
    args["inverter_battery_rate_min"] = [100, 200]
    b, args = _bind(apps, [_rec("a11111", {"charge_rate": _rw("number.a_rate")})], args=args)
    args.read = set()
    written = _apply(b, apps, args)
    assert "inverter_battery_rate_min" not in args.read, sorted(args.read)
    assert "inverter_battery_rate_min" not in [setting for setting, _ in written] and args["inverter_battery_rate_min"] == [100, 200], (written, args)
    print("PASS: tuning untouched")
    return 0


def test_replay_skip_setting():
    """A skipped setting is left alone when live args match apps.yaml, slot-indexed or compact."""
    apps = {"load_today": ["sensor.user_load_today", "sensor.user_extra_load_today"], "soc_percent": ["sensor.user_soc"]}
    record = _rec("a11111", {"charge_rate": _rw("number.a_rate"), "load_today": _ro("sensor.a_load_today"), "soc_percent": _ro("sensor.a_soc")})
    b, args = _bind(apps, [record], skip_settings={"load_today", "soc_percent"})
    assert _layout(b) == [("discovered", "gecloud:a11111", 0)], _layout(b)
    written = _apply(b, apps, args)
    assert written == [("battery_power_invert", 0), ("charge_rate", 0), ("grid_power_invert", 0), ("inverter_type", 0), ("load_power_invert", 0), ("num_inverters", None), ("pv_power", 0)], written
    assert args["load_today"] == apps["load_today"] and args["soc_percent"] == apps["soc_percent"], args
    print("PASS: skipped setting left as apps.yaml had it")
    return 0


def test_replay_skip_summed_whole_key():
    """
    A skipped summed setting is the user's for the whole key, as on main where GE Cloud never wrote it: never decided, never
    written, so args keep it exactly as they hold it whatever num_inverters says - no slot takes an apps.yaml entry by index
    and nothing is appended as extras, so no entry is counted twice. A manual slot or PV-only records do not change that.
    """
    records = [_full("a11111"), _full("b22222")]
    for apps in ({"load_today": ["sensor.a", "sensor.b"]}, {"num_inverters": 2, "load_today": ["sensor.a", "sensor.b"]}, {"load_today": "sensor.a"}):
        results, args = _passes(apps, [_src(records, skip_settings={"load_today"})])
        assert args["load_today"] == apps["load_today"] and type(args["load_today"]) is type(apps["load_today"]), (apps, args["load_today"])
        assert "load_today" not in desired_args(results[0][0], apps, args), apps
        for _, _, written in results:
            assert "load_today" not in [setting for setting, _ in written], (apps, written)
        assert args["num_inverters"] == 2 and args["charge_rate"] == ["number.a11111_rate", "number.b22222_rate"], (apps, args)
        _assert_settled(results, 1)
    # Absent from apps.yaml it stays absent: the records' own load_today entities are not written either
    results, args = _passes({}, [_src(records, skip_settings={"load_today"})])
    assert "load_today" not in args, args["load_today"]
    # A manual slot and PV-only records beside a skipped pv_today: the user's list is still left as it is
    apps = dict(_manual_apps("number.givtcp_sa9999s999_charge_rate"), pv_today=["sensor.manual_pv_today", "sensor.extra_pv_today"])
    pv = _rec("pv1111", {"pv_today": _ro("sensor.pv1111_pv_today"), "pv_power": _ro("sensor.pv1111_pv_power")}, inverter_type=None)
    records = [_rec("a11111", {"charge_rate": _rw("number.a11111_rate"), "pv_today": _ro("sensor.a11111_pv_today")}), pv]
    results, args = _passes(apps, [_src(records, skip_settings={"pv_today"}, include_pv_only=True)])
    assert args["pv_today"] == ["sensor.manual_pv_today", "sensor.extra_pv_today"], args["pv_today"]
    assert args["pv_power"] == [None, 0, "sensor.pv1111_pv_power"], args.get("pv_power")  # not skipped: built as before
    assert args["inverter_type"] == ["GE", "GEC"], args["inverter_type"]
    _assert_settled(results, 1)
    print("PASS: a skipped summed setting owns the whole key")
    return 0


def test_replay_keep_user_setting():
    """A kept setting with an apps.yaml value at the slot is not written; without one the binding is."""
    record = _rec("a11111", {"inverter_mode": _rw("select.a_mode")})
    apps = {"inverter_mode": ["select.user_mode"]}
    b, args = _bind(apps, [record], keep_user_settings={"inverter_mode"})
    written = _apply(b, apps, args)
    assert "inverter_mode" not in [setting for setting, _ in written] and args["inverter_mode"] == ["select.user_mode"], (written, args)
    b, args = _bind({}, [record], keep_user_settings={"inverter_mode"})
    written = _apply(b, {}, args)
    assert ("inverter_mode", 0) in written and args["inverter_mode"] == ["select.a_mode"], (written, args)
    print("PASS: kept user setting")
    return 0


def test_replay_keep_single_value_whole_key():
    """
    A kept setting apps.yaml gives as one value (3000, 0) is the user's for the whole key: on two discovered slots nothing is
    written to it on any pass and live args keep it as they are, as set_arg_auto(overwrite=False) kept the whole value. None in
    apps.yaml does not count, and a list keeps the per-slot rule.
    """
    records = [_rec(serial, {"export_limit": _ro("sensor.{}_export_limit".format(serial)), "charge_rate": _rw("number.{}_charge".format(serial))}) for serial in ("a11111", "b22222")]
    for value in (3000, 0):
        apps = {"export_limit": value}
        results, args = _passes(apps, [_src(records, keep_user_settings={"export_limit"})])
        for _, warnings, written in results:
            assert "export_limit" not in [setting for setting, _ in written], (value, written)
        assert args["export_limit"] == value and type(args["export_limit"]) is type(value), (value, args)
        assert results[1][2] == [] and results[2][2] == [], (value, results)  # idempotent
        assert args["charge_rate"] == ["number.a11111_charge", "number.b22222_charge"], args
        assert "export_limit" not in desired_args(results[-1][0], apps, args), value
    # None in apps.yaml is no value of the user's: the slots are bound from the records
    apps = {"export_limit": None}
    _, args = _passes(apps, [_src(records, keep_user_settings={"export_limit"})], args={})
    assert args["export_limit"] == ["sensor.a11111_export_limit", "sensor.b22222_export_limit"], args
    # A list is per slot: kept where it has an entry, bound where it has none
    apps = {"export_limit": [2000]}
    results, args = _passes(apps, [_src(records, keep_user_settings={"export_limit"})])
    assert args["export_limit"] == [2000, "sensor.b22222_export_limit"], args
    assert results[1][2] == [] and results[2][2] == [], results
    # Not kept at all, a single value is replaced as any other binding
    apps = {"export_limit": 3000}
    _, args = _passes(apps, [_src(records)])
    assert args["export_limit"] == ["sensor.a11111_export_limit", "sensor.b22222_export_limit"], args
    print("PASS: a single kept value owns the whole key")
    return 0


def test_replay_skip_keep_keep_live():
    """A skipped setting, or a kept non-summed one, keeps whatever live args hold, even when that differs from apps.yaml - a skipped summed one too, for its whole key."""
    apps = {"soc_percent": ["re:sensor.givtcp_(.+)_soc"], "inverter_mode": ["select.user_mode"], "load_today": ["sensor.user_load_today"]}
    args = {"soc_percent": ["sensor.givtcp_x_soc"], "inverter_mode": ["select.written_elsewhere"], "load_today": ["sensor.rewritten_load_today"]}
    record = _rec("a11111", {"soc_percent": _ro("sensor.a_soc"), "inverter_mode": _rw("select.a_mode"), "load_today": _ro("sensor.a_load_today"), "reserve": _rw("number.a_reserve")})
    b, args = _bind(apps, [record], args=args, skip_settings={"soc_percent", "load_today"}, keep_user_settings={"inverter_mode", "reserve"})
    written = _apply(b, apps, args)
    assert written == [("battery_power_invert", 0), ("grid_power_invert", 0), ("inverter_type", 0), ("load_power_invert", 0), ("num_inverters", None), ("pv_power", 0), ("reserve", 0)], written
    assert args["soc_percent"] == ["sensor.givtcp_x_soc"] and args["inverter_mode"] == ["select.written_elsewhere"], args  # left exactly as live had them
    assert args["reserve"] == ["number.a_reserve"], args  # kept, but apps.yaml has no value: written from the record
    assert args["load_today"] == ["sensor.rewritten_load_today"], args  # skipped summed: the whole key is never written
    assert desired_args(b, apps, args)["soc_percent"] == ["sensor.givtcp_x_soc"]
    print("PASS: skipped and kept settings keep live args")
    return 0


def test_replay_scalar_becomes_list():
    """A scalar per-inverter arg becomes a list with the scalar at index 0 (Review Focus 1)."""
    apps = {"num_inverters": 1, "inverter_type": "GE", "charge_rate": "number.a"}
    b, args = _bind(apps, [_rec("b11111", {"charge_rate": _rw("number.b")})])
    assert _layout(b) == [("manual", None, 0), ("discovered", "gecloud:b11111", 1)], _layout(b)
    written = _apply(b, apps, args)
    assert written == [("battery_power_invert", 1), ("charge_rate", None), ("grid_power_invert", 1), ("inverter_type", None), ("load_power_invert", 1), ("num_inverters", None), ("pv_power", 1)], written
    assert args["charge_rate"] == ["number.a", "number.b"] and args["inverter_type"] == ["GE", "GEC"], args
    print("PASS: scalar becomes a list")
    return 0


def test_replay_value_binding():
    """A value binding writes its literal."""
    b, args = _bind({}, [_rec("a11111", {"grid_power": {"value": 0, "access": "r"}})])
    written = _apply(b, {}, args)
    assert ("grid_power", 0) in written and args["grid_power"] == [0], (written, args)
    print("PASS: value binding")
    return 0


def test_replay_compact_settings():
    """A shared CT bound by one slot only gives a one-entry list with no None, whichever slot binds it."""
    b, args = _bind({}, [_rec("a11111", {"import_today": _ro("sensor.a_import_today")}), _rec("b11111")])
    written = _apply(b, {}, args)
    assert ("import_today", 0) in written and args["import_today"] == ["sensor.a_import_today"], (written, args)
    b, args = _bind({}, [_rec("a11111"), _rec("b11111", {"import_today": _ro("sensor.b_import_today")})])
    _apply(b, {}, args)
    assert args["import_today"] == ["sensor.b_import_today"], args
    print("PASS: compact settings")
    return 0


def test_replay_pv_power_indexed():
    """pv_power is indexed by slot, a discovered slot binding nothing gets 0, and the extras follow the last slot."""
    pv = _rec("pv1111", {"pv_power": _ro("sensor.pv1111_pv_power")}, inverter_type=None)
    b, args = _bind({}, [_rec("a11111"), _rec("b11111", {"pv_power": _ro("sensor.b_pv_power")}), pv], include_pv_only=True)
    written = _apply(b, {}, args)
    assert ("pv_power", 0) in written and args["pv_power"] == [0, "sensor.b_pv_power", "sensor.pv1111_pv_power"], (written, args)
    print("PASS: pv_power indexed by slot")
    return 0


def test_replay_manual_summed_entries():
    """A manual slot's summed entries are its own apps.yaml ones, never a fabricated 0; the discovered slot after it and the extras follow."""
    apps = _manual_apps("number.givtcp_sa9999s999_charge_rate")
    apps["load_today"] = ["sensor.m_load_today", "sensor.extra_load_today"]
    apps["pv_power"] = ["sensor.m_pv_power", "sensor.extra_pv_power"]
    record = _rec("a11111", {"load_today": _ro("sensor.a_load_today")})
    b, args = _bind(apps, [record])
    written = _apply(b, apps, args)
    assert [item for item in written if item[0] in ("load_today", "pv_power")] == [("load_today", 1), ("load_today", 2), ("pv_power", 1), ("pv_power", 2)], written
    assert args["load_today"] == ["sensor.m_load_today", "sensor.a_load_today", "sensor.extra_load_today"], args
    assert args["pv_power"] == ["sensor.m_pv_power", 0, "sensor.extra_pv_power"], args
    # A second pass: the live lists have been rewritten, the manual entries still come from apps.yaml
    again, _ = build_bindings(apps, args, [_src([record])], b)
    assert _apply(again, apps, args) == [], args
    # A manual slot with no pv_power of its own keeps None at its position; one with no load_today contributes nothing
    apps = _manual_apps("number.givtcp_sa9999s999_charge_rate")
    apps["pv_power"] = [None, "sensor.extra_pv_power"]
    b, args = _bind(apps, [record])
    _apply(b, apps, args)
    assert args["pv_power"] == [None, 0, "sensor.extra_pv_power"] and args["load_today"] == ["sensor.a_load_today"], args
    # A manual slot 1 behind a discovered slot 0: its compact entry moves to index 0, and the next pass still finds it
    apps = _manual_apps("number.dead_charge_rate", "number.givtcp_sa9999s999_charge_rate", types=["", "GE"])
    apps["load_today"] = ["sensor.dead_load_today", "sensor.m_load_today"]
    apps["pv_power"] = ["sensor.dead_pv_power", "sensor.m_pv_power"]
    b, args = _bind(apps, [_rec("a11111")])
    assert _layout(b) == [("discovered", "gecloud:a11111", 0), ("manual", None, 1)], _layout(b)
    written = _apply(b, apps, args)
    assert ("load_today", None) in written and ("pv_power", 0) in written, written
    assert args["load_today"] == ["sensor.m_load_today"] and args["pv_power"] == [0, "sensor.m_pv_power"], args
    again, _ = build_bindings(apps, args, [_src([_rec("a11111")])], b)
    assert _apply(again, apps, args) == [] and args["load_today"] == ["sensor.m_load_today"], args
    print("PASS: manual slot summed entries")
    return 0


def test_replay_hole_cleared():
    """A slot a gateway record cleared, below a manual one, has every binding setting and its inverter_type cleared."""
    apps = _manual_apps("number.givtcp_ce1111g111_charge_rate", "number.givtcp_ce2222g222_charge_rate", "number.givtcp_sa9999s999_charge_rate")
    b, args = _bind(apps, [_rec("gw1111g111", {"charge_rate": _rw("number.gw_rate")}, serials=["ce1111g111", "ce2222g222"])])
    assert _layout(b) == [("discovered", "gecloud:gw1111g111", 0), ("free", None, 1), ("manual", None, 2)], _layout(b)
    written = _apply(b, apps, args)
    # Lists whose later slots have no entry are written whole, so every list is as long as the slot count
    assert written == [("battery_power_invert", None), ("charge_rate", None), ("grid_power_invert", None), ("inverter_type", None), ("load_power_invert", None), ("pv_power", None)], written
    assert args["charge_rate"] == ["number.gw_rate", None, "number.givtcp_sa9999s999_charge_rate"] and args["inverter_type"] == ["GEC", None, "GE"], args
    assert args["pv_power"] == [0, None, None] and args["battery_power_invert"] == [False, None, None] and args["num_inverters"] == 3, args
    print("PASS: hole cleared")
    return 0


def test_replay_site_and_count():
    """battery_temperature_history is written as a scalar and num_inverters is the slot count; a change to the site setting alone writes only it."""
    rec_a = _rec("a11111", {"battery_temperature_history": _ro("sensor.a_temp_history")})
    b, args = _bind({}, [rec_a, _rec("b11111")])
    written = _apply(b, {}, args)
    assert ("battery_temperature_history", None) in written and ("num_inverters", None) in written, written
    assert args["battery_temperature_history"] == "sensor.a_temp_history" and args["num_inverters"] == 2, args
    rec_a = _rec("a11111", {"battery_temperature_history": _ro("sensor.a_temp_history_new")})
    again, _ = build_bindings({}, args, [_src([rec_a, _rec("b11111")])], b)
    assert _apply(again, {}, args) == [("battery_temperature_history", None)] and args["battery_temperature_history"] == "sensor.a_temp_history_new", args
    print("PASS: site setting and count")
    return 0


def test_replay_all_none_key_deleted():
    """A key whose every entry would be None (a reset setting the record does not bind) is deleted from args."""
    b, args = _bind({}, [_rec("a11111", {"charge_rate": _rw("number.a_rate")})], args={"battery_voltage": ["sensor.stale_voltage"]}, reset_settings=("battery_voltage",))
    written = _apply(b, {}, args)
    assert ("battery_voltage", None) in written and "battery_voltage" not in args, (written, args)
    print("PASS: all-None key deleted")
    return 0


def test_replay_idempotent():
    """A second replay of the same inputs writes nothing."""
    apps = _manual_apps("number.givtcp_sa9999s999_charge_rate")
    apps["load_today"] = ["sensor.m_load_today", "sensor.extra_load_today"]
    apps["pv_power"] = ["sensor.m_pv_power"]
    entities = {"charge_rate": _rw("number.a_rate"), "load_today": _ro("sensor.a_load_today"), "grid_power": {"value": 0, "access": "r"}, "battery_temperature_history": _ro("sensor.a_temp")}
    sources = [_src([_rec("a11111", entities), _rec("pv1111", {"pv_power": _ro("sensor.pv1111_pv_power")}, inverter_type=None)], include_pv_only=True)]
    args = copy.deepcopy(apps)
    args["charge_rate"] = "number.givtcp_sa9999s999_charge_rate"
    b, _ = build_bindings(apps, args, sources, None)
    assert _apply(b, apps, args) != []
    snapshot = copy.deepcopy(args)
    assert _apply(b, apps, args) == [] and args == snapshot, args
    again, _ = build_bindings(apps, args, sources, b)
    assert _apply(again, apps, args) == [] and args == snapshot, args
    print("PASS: replay idempotent")
    return 0


def test_replay_single_entry():
    """Changing one bound entity writes exactly that entry."""
    apps = _manual_apps("number.givtcp_sa9999s999_charge_rate")
    b, args = _bind(apps, [_rec("a11111", {"charge_rate": _rw("number.a_rate")})])
    _apply(b, apps, args)
    again, _ = build_bindings(apps, args, [_src([_rec("a11111", {"charge_rate": _rw("number.a_rate_new")})])], b)
    assert _apply(again, apps, args) == [("charge_rate", 1)], args
    assert args["charge_rate"] == ["number.givtcp_sa9999s999_charge_rate", "number.a_rate_new"], args
    print("PASS: single entry written")
    return 0


def test_replay_leaves_manual_change_alone():
    """A manual slot's non-summed entry changed from outside between passes is left as it now is, not repaired."""
    apps = _manual_apps("number.givtcp_sa9999s999_charge_rate")
    apps["soc_percent"] = ["sensor.givtcp_sa9999s999_soc"]
    record = _rec("a11111", {"charge_rate": _rw("number.a_rate"), "soc_percent": _ro("sensor.a_soc")})
    b, args = _bind(apps, [record])
    baseline = copy.deepcopy(args)
    _apply(b, apps, args)
    args["charge_rate"][0] = "number.changed_elsewhere"
    args["soc_percent"][0] = "sensor.changed_elsewhere"
    again, _ = build_bindings(apps, args, [_src([record])], b, scan_args=baseline)
    assert _layout(again) == [("manual", None, 0), ("discovered", "gecloud:a11111", 1)], _layout(again)
    assert _apply(again, apps, args) == [], args
    assert args["charge_rate"] == ["number.changed_elsewhere", "number.a_rate"] and args["soc_percent"] == ["sensor.changed_elsewhere", "sensor.a_soc"], args
    print("PASS: a manual slot's changed entry is left alone")
    return 0


def test_replay_repairs_overwrite():
    """An entry something else overwrote, or a key it deleted, is written back by the next replay."""
    b, args = _bind({}, [_rec("a11111", {"soc_percent": _ro("sensor.a_soc")})])
    _apply(b, {}, args)
    args["soc_percent"] = ["sensor.other_soc"]
    assert _apply(b, {}, args) == [("soc_percent", 0)] and args["soc_percent"] == ["sensor.a_soc"], args
    del args["soc_percent"]
    assert _apply(b, {}, args) == [("soc_percent", 0)] and args["soc_percent"] == ["sensor.a_soc"], args
    print("PASS: overwrite repaired")
    return 0


def test_replay_never_zero_inverters():
    """Bindings with no non-free slot write nothing at all."""
    b, _ = build_bindings({}, {}, [], None)
    args = {"num_inverters": 1, "charge_rate": ["number.x"]}
    assert _apply(b, {}, args) == [] and args == {"num_inverters": 1, "charge_rate": ["number.x"]}, args
    print("PASS: never zero inverters")
    return 0


def test_replay_nothing_discovered():
    """Bindings with no discovered slot - manual slots only, or none - decide nothing and write nothing."""
    apps = _manual_apps("number.a_charge_rate", "number.b_charge_rate")
    args = copy.deepcopy(apps)
    args["givtcp_rest"] = ["http://stale:6345"]
    b, _ = build_bindings(apps, args, [], None)
    assert _layout(b) == [("manual", None, 0), ("manual", None, 1)], _layout(b)
    assert desired_args(b, apps, args) == {} and desired_args(None, apps, args) == {}
    snapshot = copy.deepcopy(args)
    assert _apply(b, apps, args) == [] and args == snapshot, args
    print("PASS: nothing discovered, nothing written")
    return 0


def test_desired_args_shape():
    """desired_args gives the full value of every arg the bindings decide, None for a key that should be absent."""
    apps = _manual_apps("number.givtcp_sa9999s999_charge_rate")
    b, args = _bind(apps, [_rec("a11111", {"charge_rate": _rw("number.a_rate")})])
    desired = desired_args(b, apps, args)
    assert set(desired) == BINDING_SETTINGS | {"inverter_type", "num_inverters"}, sorted(set(desired) ^ (BINDING_SETTINGS | {"inverter_type", "num_inverters"}))
    assert desired["charge_rate"] == ["number.givtcp_sa9999s999_charge_rate", "number.a_rate"] and desired["num_inverters"] == 2 and desired["pv_power"] == [None, 0], desired
    assert desired["soc_percent"] is None and desired["load_today"] is None, desired
    assert args == apps, args  # pure
    print("PASS: desired_args shape")
    return 0


def test_replay_invert_from_descriptor():
    """A discovered slot whose grid_power descriptor is marked invert gets grid_power_invert True at its slot, battery and load False; a slot moved by compaction takes its flags with it."""
    apps = _manual_apps("number.givtcp_sa9999s999_charge_rate")
    entities = {"grid_power": {"entity_id": "sensor.a_grid_power", "access": "r", "invert": True}, "battery_power": _ro("sensor.a_battery_power"), "load_power": _ro("sensor.a_load_power")}
    b, args = _bind(apps, [_rec("a11111", entities)])
    written = _apply(b, apps, args)
    assert ("grid_power_invert", 1) in written and ("battery_power_invert", 1) in written and ("load_power_invert", 1) in written, written
    assert args["grid_power_invert"] == [None, True] and args["battery_power_invert"] == [None, False] and args["load_power_invert"] == [None, False], args
    desired = desired_args(b, apps, args)
    assert desired["grid_power_invert"] == [None, True], desired["grid_power_invert"]

    # Two discovered slots; the first is released, the second moves down to slot 0 and its invert flags move with it
    first = _rec("a11111", {"grid_power": _ro("sensor.a_grid_power")})
    second = _rec("b22222", {"grid_power": {"entity_id": "sensor.b_grid_power", "access": "r", "invert": True}})
    b, args = _bind({}, [first, second])
    _apply(b, {}, args)
    assert args["grid_power_invert"] == [False, True], args["grid_power_invert"]
    again, warnings = build_bindings({}, args, [_src([second])], b)
    assert _layout(again) == [("discovered", "gecloud:b22222", 0)], _layout(again)
    _apply(again, {}, args)
    assert args["grid_power_invert"] == [True] and args["battery_power_invert"] == [False] and args["load_power_invert"] == [False], args
    print("PASS: replay writes invert from the descriptor")
    return 0


def test_replay_invert_defaults_false():
    """No descriptor marked invert - grid_power bound without one, battery_power and load_power not bound at all: all three invert settings are written False at the slot."""
    b, args = _bind({}, [_rec("a11111", {"charge_rate": _rw("number.a_rate"), "grid_power": _ro("sensor.a_grid_power")})])
    written = _apply(b, {}, args)
    assert ("battery_power_invert", 0) in written and ("grid_power_invert", 0) in written and ("load_power_invert", 0) in written, written
    assert args["battery_power_invert"] == [False] and args["grid_power_invert"] == [False] and args["load_power_invert"] == [False], args
    print("PASS: replay writes invert False by default")
    return 0


def test_replay_invert_leaves_manual_slot():
    """[discovered, manual, discovered] (Review Focus 5): the manual slot's live invert entries are left as they are, and nothing is written at index 1."""
    apps = {"num_inverters": 2, "inverter_type": ["GE", "GE"], "charge_rate": [None, "number.givtcp_sa9999s999_charge_rate"]}
    args = copy.deepcopy(apps)
    args["grid_power_invert"] = [None, True]
    args["battery_power_invert"] = [None, True]
    first = _rec("a11111", {"grid_power": {"entity_id": "sensor.a_grid_power", "access": "r", "invert": True}})
    second = _rec("b22222", {"battery_power": _ro("sensor.b_battery_power")})
    b, args = _bind(apps, [first, second], args=args)
    assert _layout(b) == [("discovered", "gecloud:a11111", 0), ("manual", None, 1), ("discovered", "gecloud:b22222", 2)], _layout(b)
    written = _apply(b, apps, args)
    assert not [pair for pair in written if pair[0].endswith("_invert") and pair[1] in (1, None)], written
    assert args["grid_power_invert"] == [True, True, False], args["grid_power_invert"]
    assert args["battery_power_invert"] == [False, True, False], args["battery_power_invert"]
    assert args["load_power_invert"] == [False, None, False], args["load_power_invert"]
    print("PASS: replay leaves a manual slot's invert entries alone")
    return 0


def test_replay_invert_manual_scalar():
    """A scalar live invert value means every inverter: each manual slot keeps it, whatever its index, and a discovered slot takes its record's."""
    record = _rec("a11111", {"battery_power": _ro("sensor.a_battery_power")})
    apps = _manual_apps("number.m0_charge_rate", "number.m1_charge_rate")
    apps["battery_power_invert"] = True
    b, args = _bind(apps, [record])
    assert _layout(b) == [("manual", None, 0), ("manual", None, 1), ("discovered", "gecloud:a11111", 2)], _layout(b)
    _apply(b, apps, args)
    assert args["battery_power_invert"] == [True, True, False], args["battery_power_invert"]
    assert _apply(b, apps, args) == [], args

    apps = _manual_apps("number.m0_charge_rate")
    apps["battery_power_invert"] = True
    b, args = _bind(apps, [record])
    _apply(b, apps, args)
    assert args["battery_power_invert"] == [True, False], args["battery_power_invert"]
    print("PASS: a scalar invert value is kept at every manual slot")
    return 0


def test_replay_invert_follows_skipped_partner():
    """With grid_power skipped, or kept where apps.yaml gives the slot one, the live entity is the user's: grid_power_invert keeps its live entry, not the record's invert."""
    record = _rec("a11111", {"grid_power": {"entity_id": "sensor.a_grid_power", "access": "r", "invert": True}, "battery_power": {"entity_id": "sensor.a_battery_power", "access": "r", "invert": True}})
    apps = {"grid_power": ["sensor.user_grid_power"]}
    for options in ({"skip_settings": {"grid_power"}}, {"keep_user_settings": {"grid_power"}}):
        for live, expected in ((None, None), ([False], [False]), (False, [False])):
            args = copy.deepcopy(apps)
            if live is not None:
                args["grid_power_invert"] = live
            b, args = _bind(apps, [record], args=args, **options)
            _apply(b, apps, args)
            assert args.get("grid_power_invert") == expected and args["grid_power"] == ["sensor.user_grid_power"], (options, live, args)
            assert args["battery_power_invert"] == [True], (options, args)  # its partner is not skipped: the record's invert
    # Kept but apps.yaml gives the slot no grid_power: the record's entity is bound, so its invert is too
    b, args = _bind({}, [record], keep_user_settings={"grid_power"})
    _apply(b, {}, args)
    assert args["grid_power"] == ["sensor.a_grid_power"] and args["grid_power_invert"] == [True], args
    print("PASS: invert follows a skipped or kept partner")
    return 0


def _invert_warning(slot, setting, user, device_id, value):
    """The warning build_bindings gives when discovery replaces a user's apps.yaml invert value at a discovered slot."""
    return "Inverter slot {}: {} is {} in apps.yaml but gecloud inverter {} needs {} - discovery sets it; remove it from apps.yaml".format(slot, setting, user, device_id, value)


def test_build_invert_user_value_warns():
    """
    Discovery sets each invert setting on a discovered slot, and warns when that replaces the user's apps.yaml value for the slot: a
    scalar is every slot's, a list entry its own slot's. No warning where the user's value is what discovery writes, on a manual
    slot (it keeps its own), or where the setting the invert describes is skipped or kept (the user's entity keeps the user's invert).
    """
    entities = {"grid_power": _ro("sensor.a_grid_power"), "battery_power": _ro("sensor.a_battery_power"), "load_power": {"entity_id": "sensor.a_load_power", "access": "r", "invert": True}}
    record = _rec("a11111", entities)
    apps = {"grid_power_invert": True, "battery_power_invert": [True], "load_power_invert": [True]}
    results, args = _passes(apps, [_src([record])])
    expected = [_invert_warning(0, "battery_power_invert", True, "gecloud:a11111", False), _invert_warning(0, "grid_power_invert", True, "gecloud:a11111", False)]
    for _, warnings, _ in results:
        assert warnings == expected, warnings  # each pass gives them; the coordinator logs each text once
    assert args["grid_power_invert"] == [False] and args["battery_power_invert"] == [False] and args["load_power_invert"] == [True], args

    # The user's value matches what discovery writes: no warning
    _, warnings = build_bindings({"grid_power_invert": False, "battery_power_invert": [False], "load_power_invert": True}, {}, [_src([record])], None)
    assert warnings == [], warnings
    # The discovered slot is slot 1 and the list has no entry there; slot 0 is manual and keeps its own True
    apps = dict(_manual_apps("number.givtcp_sa9999s999_charge_rate"), grid_power_invert=[True])
    results, args = _passes(apps, [_src([record])])
    assert results[0][1] == [], results[0][1]
    assert args["grid_power_invert"] == [True, False], args["grid_power_invert"]
    # A list entry for the discovered slot itself does warn, at that slot
    apps = dict(_manual_apps("number.givtcp_sa9999s999_charge_rate"), grid_power_invert=[True, True])
    _, warnings = build_bindings(apps, copy.deepcopy(apps), [_src([record])], None)
    assert warnings == [_invert_warning(1, "grid_power_invert", True, "gecloud:a11111", False)], warnings
    # A single value beside a manual slot is that inverter's too: removing it would flip its sign, so the advice is a per-inverter list
    apps = dict(_manual_apps("number.givtcp_sa9999s999_charge_rate"), grid_power_invert=True)
    results, args = _passes(apps, [_src([record])])
    mixed = "Inverter slot 1: grid_power_invert is True in apps.yaml but gecloud inverter gecloud:a11111 needs False - discovery sets it; give grid_power_invert as a list with one entry per inverter to keep it for your other inverters"
    for _, warnings, _ in results:
        assert warnings == [mixed], warnings
    assert args["grid_power_invert"] == [True, False], args["grid_power_invert"]
    # grid_power skipped or kept with the user's entity: grid_power_invert is the user's, so no warning
    apps = {"grid_power": ["sensor.user_grid_power"], "grid_power_invert": True}
    for options in ({"skip_settings": {"grid_power"}}, {"keep_user_settings": {"grid_power"}}):
        _, warnings = build_bindings(apps, copy.deepcopy(apps), [_src([record], **options)], None)
        assert warnings == [], (options, warnings)
    print("PASS: a replaced user invert value warns")
    return 0


def test_replay_invert_idempotent():
    """A second replay of invert settings writes nothing."""
    apps = _manual_apps("number.givtcp_sa9999s999_charge_rate")
    record = _rec("a11111", {"load_power": {"entity_id": "sensor.a_load_power", "access": "r", "invert": True}})
    b, args = _bind(apps, [record])
    assert _apply(b, apps, args) != []
    snapshot = copy.deepcopy(args)
    assert _apply(b, apps, args) == [] and args == snapshot, args
    again, _ = build_bindings(apps, args, [_src([record])], b, scan_args=apps)
    assert _apply(again, apps, args) == [] and args == snapshot, args
    assert args["load_power_invert"] == [None, True], args
    print("PASS: replay of invert idempotent")
    return 0


def test_invert_not_scanned_for_serials():
    """The invert settings hold bools, which the serial scan skips: they never match a serial, and never stop an entity string matching."""
    args = {"grid_power_invert": [True, False], "battery_power_invert": [False, True], "load_power_invert": ["True", True]}
    assert slot_serials(0, {}, args, ["ce1234g567"]) == [] and slot_serials(1, {}, args, ["ce1234g567"]) == []
    args["charge_rate"] = ["number.ge_inverter_ce1234g567_battery_charge_power"]
    assert slot_serials(0, {}, args, ["ce1234g567"]) == ["ce1234g567"]
    # An invert setting is not a control method: a typed slot carrying only one stays free
    apps = {"inverter_type": ["GE"], "grid_power_invert": [True]}
    assert manual_slots(apps)[0]["origin"] == "free", manual_slots(apps)
    print("PASS: invert settings are not scanned for serials")
    return 0


def test_replay_never_writes_givtcp_rest():
    """A discovered record taking over a givtcp_rest slot leaves givtcp_rest exactly as args hold it."""
    apps_yaml = {"num_inverters": 1, "inverter_type": ["GE"], "givtcp_rest": ["http://h:6345"], "charge_rate": ["number.ab123456_charge_rate"]}
    args = copy.deepcopy(apps_yaml)
    record = {"device_id": "gecloud:AB123456", "inverter_type": "GEC", "connection": "cloud", "hardware_ids": {"serial": "AB123456"}, "entities": {"charge_rate": {"entity_id": "number.x"}}}
    bindings, _ = build_bindings(apps_yaml, args, [{"name": "gecloud", "records": [record]}], None)
    assert bindings["inverters"][0]["origin"] == "discovered", bindings["inverters"]
    written = _apply(bindings, apps_yaml, args)
    assert "givtcp_rest" not in [setting for setting, _ in written], written
    assert args["givtcp_rest"] == ["http://h:6345"], args
    print("PASS: replay never writes givtcp_rest")
    return 0


def _group_record(connection, device_id, serial, composition="direct", serials=None, entities=None):
    """A driven record for the grouping tests."""
    return {
        "device_id": device_id,
        "inverter_type": "GE",
        "connection": connection,
        "composition": composition,
        "hardware_ids": {"serial": serial} if serial else {},
        "serials": serials or [],
        "entities": entities or {"charge_rate": {"entity_id": "number.{}_charge_rate".format(device_id.replace(":", "_").replace("/", "_"))}},
    }


def _group_source(name, *records):
    """One opted-in source for the grouping tests."""
    return {"name": name, "records": list(records)}


def test_group_local_wins():
    """GivTCP and GE Cloud report one inverter (serial case differs): one slot, from givtcp; gecloud standby shadowing slot 0."""
    sources = [_group_source("gecloud", _group_record("cloud", "gecloud:AB123456", "AB123456")), _group_source("givtcp", _group_record("local", "givtcp:ab123456", "ab123456"))]
    bindings, _ = build_bindings({}, {}, sources, None)
    assert [(e["slot"], e["source"]) for e in bindings["inverters"]] == [(0, "givtcp")], bindings["inverters"]
    assert [(s["source"], s["active_source"], s["shadows"]) for s in bindings["standby"]] == [("gecloud", "givtcp", 0)], bindings["standby"]
    print("PASS: group - local wins")
    return 0


def test_group_ems_stays_with_cloud():
    """A direct record never stands in for an ems one: gecloud ems active, givtcp direct standby."""
    sources = [_group_source("gecloud", _group_record("cloud", "gecloud:AB123456", "AB123456", composition="ems")), _group_source("givtcp", _group_record("local", "givtcp:AB123456", "AB123456"))]
    bindings, _ = build_bindings({}, {}, sources, None)
    assert [e["source"] for e in bindings["inverters"]] == ["gecloud"], bindings["inverters"]
    assert bindings["standby"][0]["composition"] == "direct" and bindings["standby"][0]["active_composition"] == "ems", bindings["standby"]
    print("PASS: group - EMS stays with the cloud")
    return 0


def test_group_gateway_like_for_like():
    """GivTCP gateway (2 AIOs) and GE Cloud gateway: one slot from givtcp."""
    gw = ["AA111111", "BB222222"]
    sources = [_group_source("gecloud", _group_record("cloud", "gecloud:GW000001", "GW000001", composition="gateway", serials=gw)), _group_source("givtcp", _group_record("local", "givtcp:GW000001", "GW000001", composition="gateway", serials=gw))]
    bindings, _ = build_bindings({}, {}, sources, None)
    assert [e["source"] for e in bindings["inverters"]] == ["givtcp"], bindings["inverters"]
    print("PASS: group - gateway like for like")
    return 0


def test_group_gateway_beats_own_aio_endpoint():
    """Within one source: a GivTCP AIO endpoint behind a GivTCP gateway endpoint is standby."""
    gw = ["AA111111", "BB222222"]
    sources = [_group_source("givtcp", _group_record("local", "givtcp:GW000001", "GW000001", composition="gateway", serials=gw), _group_record("local", "givtcp:AA111111", "AA111111"))]
    bindings, _ = build_bindings({}, {}, sources, None)
    assert [e["device_id"] for e in bindings["inverters"]] == ["givtcp:GW000001"], bindings["inverters"]
    assert [s["device_id"] for s in bindings["standby"]] == ["givtcp:AA111111"], bindings["standby"]
    print("PASS: group - gateway beats its own AIO endpoint")
    return 0


def test_group_unrelated_records_untouched():
    """Records sharing no serial are placed exactly as before, in source then report order."""
    sources = [_group_source("gecloud", _group_record("cloud", "gecloud:CC333333", "CC333333")), _group_source("givtcp", _group_record("local", "givtcp:AB123456", "AB123456"))]
    bindings, _ = build_bindings({}, {}, sources, None)
    assert [e["device_id"] for e in bindings["inverters"]] == ["gecloud:CC333333", "givtcp:AB123456"] and bindings["standby"] == [], bindings
    print("PASS: group - unrelated records untouched")
    return 0


def test_group_late_local_keeps_slot():
    """GE Cloud placed alone first; GivTCP then reports the same serial: givtcp takes slot 0, no move warning."""
    first, _ = build_bindings({}, {}, [_group_source("gecloud", _group_record("cloud", "gecloud:AB123456", "AB123456"))], None)
    second, warnings = build_bindings({}, {}, [_group_source("gecloud", _group_record("cloud", "gecloud:AB123456", "AB123456")), _group_source("givtcp", _group_record("local", "givtcp:AB123456", "AB123456"))], first)
    assert [(e["slot"], e["source"]) for e in second["inverters"]] == [(0, "givtcp")], second["inverters"]
    assert not [w for w in warnings if "moved" in w], warnings
    print("PASS: group - late local source keeps the slot")
    return 0


def test_group_retained_entry_still_groups():
    """GivTCP active, then reports no driven record: its slot is retained and gecloud stays standby (no second slot)."""
    first, _ = build_bindings({}, {}, [_group_source("gecloud", _group_record("cloud", "gecloud:AB123456", "AB123456")), _group_source("givtcp", _group_record("local", "givtcp:AB123456", "AB123456"))], None)
    second, _ = build_bindings({}, {}, [_group_source("gecloud", _group_record("cloud", "gecloud:AB123456", "AB123456")), _group_source("givtcp")], first)
    assert [(e["slot"], e["source"]) for e in second["inverters"]] == [(0, "givtcp")], second["inverters"]
    assert [s["source"] for s in second["standby"]] == ["gecloud"], second["standby"]
    print("PASS: group - a retained entry still groups")
    return 0


def test_group_serial_arrives_joins_group():
    """A GivTCP record with no serial is placed alone; when its serial arrives it joins the group, keeps slot 0 and releases slot 1."""
    first, _ = build_bindings({}, {}, [_group_source("gecloud", _group_record("cloud", "gecloud:AB123456", "AB123456")), _group_source("givtcp", _group_record("local", "givtcp:http://h:6345", None))], None)
    assert [e["source"] for e in first["inverters"]] == ["gecloud", "givtcp"], first["inverters"]
    second, _ = build_bindings({}, {}, [_group_source("gecloud", _group_record("cloud", "gecloud:AB123456", "AB123456")), _group_source("givtcp", _group_record("local", "givtcp:AB123456", "AB123456"))], first)
    assert [(e["slot"], e["device_id"]) for e in second["inverters"]] == [(0, "givtcp:AB123456")], second["inverters"]
    print("PASS: group - serial arrives, record joins its group")
    return 0


def test_manual_slot_taken_over_by_url():
    """A template slot naming no serial is taken over by the GivTCP record at its givtcp_rest URL; num_inverters stays 1."""
    apps_yaml = {"num_inverters": 1, "inverter_type": ["GE"], "givtcp_rest": ["http://h:6345/ "], "charge_rate": ["number.givtcp_{geserial}_charge_rate"]}
    record = _group_record("local", "givtcp:AB123456", "AB123456")
    record["hardware_ids"]["rest_url"] = "http://h:6345"
    bindings, warnings = build_bindings(apps_yaml, copy.deepcopy(apps_yaml), [_group_source("givtcp", record)], None)
    assert [(e["slot"], e["origin"], e["source"]) for e in bindings["inverters"]] == [(0, "discovered", "givtcp")], bindings["inverters"]
    assert "Inverter slot 0: givtcp inverter at http://h:6345 is also configured manually in apps.yaml - discovery is taking over this slot" in warnings, warnings
    print("PASS: manual slot taken over by URL")
    return 0


def test_manual_slot_other_url_untouched():
    """A manual slot with a different URL and no shared serial is never changed."""
    apps_yaml = {"num_inverters": 1, "inverter_type": ["GE"], "givtcp_rest": ["http://other:6345"], "charge_rate": ["number.x_charge_rate"]}
    record = _group_record("local", "givtcp:AB123456", "AB123456")
    record["hardware_ids"]["rest_url"] = "http://h:6345"
    bindings, _ = build_bindings(apps_yaml, copy.deepcopy(apps_yaml), [_group_source("givtcp", record)], None)
    assert [(e["slot"], e["origin"]) for e in bindings["inverters"]] == [(0, "manual"), (1, "discovered")], bindings["inverters"]
    print("PASS: manual slot with another URL untouched")
    return 0


def test_manual_url_beats_serial_stickiness():
    """GE Cloud placed first beside a REST-only template slot; GivTCP then reports that inverter: it takes the template slot by URL, GE Cloud's slot is released, no slot is left empty."""
    apps_yaml = {"num_inverters": 1, "inverter_type": ["GE"], "givtcp_rest": ["http://h:6345"], "charge_rate": ["number.givtcp_{geserial}_charge_rate"]}
    givtcp = _group_record("local", "givtcp:AB123456", "AB123456")
    givtcp["hardware_ids"]["rest_url"] = "http://h:6345"
    gecloud = _group_record("cloud", "gecloud:AB123456", "AB123456")
    first, _ = build_bindings(apps_yaml, copy.deepcopy(apps_yaml), [_group_source("gecloud", gecloud)], None)
    assert [(e["slot"], e["origin"]) for e in first["inverters"]] == [(0, "manual"), (1, "discovered")], first["inverters"]
    second, warnings = build_bindings(apps_yaml, copy.deepcopy(apps_yaml), [_group_source("gecloud", gecloud), _group_source("givtcp", givtcp)], first)
    assert [(e["slot"], e["origin"], e["source"]) for e in second["inverters"]] == [(0, "discovered", "givtcp")], second["inverters"]
    assert not [w for w in warnings if "stop on it" in w], warnings

    two = {"num_inverters": 2, "inverter_type": ["GE", "GE"], "givtcp_rest": ["http://a:6345", "http://b:6345"]}
    records = []
    for serial, url in (("AA111111", "http://a:6345"), ("BB222222", "http://b:6345")):
        record = _group_record("local", "givtcp:" + serial, serial)
        record["hardware_ids"]["rest_url"] = url
        records.append(record)
    cloud = [_group_record("cloud", "gecloud:AA111111", "AA111111"), _group_record("cloud", "gecloud:BB222222", "BB222222")]
    first, _ = build_bindings(two, copy.deepcopy(two), [_group_source("gecloud", *cloud)], None)
    second, warnings = build_bindings(two, copy.deepcopy(two), [_group_source("gecloud", *cloud), _group_source("givtcp", *records)], first)
    assert [(e["slot"], e["source"], e["device_id"]) for e in second["inverters"]] == [(0, "givtcp", "givtcp:AA111111"), (1, "givtcp", "givtcp:BB222222")], second["inverters"]
    assert not [w for w in warnings if "stop on it" in w], warnings
    print("PASS: a manual URL match beats serial stickiness")
    return 0


def test_manual_duplicate_url_cleared_wording():
    """Two manual slots naming the same givtcp_rest URL: the second is cleared, its warning naming the inverter at that URL."""
    apps_yaml = {"num_inverters": 2, "inverter_type": ["GE", "GE"], "givtcp_rest": ["http://h:6345", "http://h:6345/"]}
    record = _group_record("local", "givtcp:AB123456", "AB123456")
    record["hardware_ids"]["rest_url"] = "http://h:6345"
    _, warnings = build_bindings(apps_yaml, copy.deepcopy(apps_yaml), [_group_source("givtcp", record)], None)
    assert "Inverter slot 1: also names the inverter at http://h:6345, already configured in slot 0 - clearing this slot" in warnings, warnings
    print("PASS: duplicate URL slot cleared with the right wording")
    return 0


def test_unbound_user_setting_kept_where_the_record_cannot_bind_it():
    """A setting the record does not bind keeps the user's own value at that slot; one it does bind takes the record's entity."""
    apps_yaml = {"num_inverters": 1, "inverter_type": ["GE"], "givtcp_rest": ["http://h:6345"], "charge_limit_enable": ["switch.mine_enable_charge_target"], "pause_mode": ["select.mine_pause"]}
    args = copy.deepcopy(apps_yaml)
    record = _group_record("local", "givtcp:AB123456", "AB123456", entities={"charge_rate": {"entity_id": "number.predbat_givtcp_0_charge_rate"}, "pause_mode": {"entity_id": "select.predbat_givtcp_0_pause_mode"}})
    record["hardware_ids"]["rest_url"] = "http://h:6345"
    bindings, _ = build_bindings(apps_yaml, args, [_group_source("givtcp", record)], None)
    desired = desired_args(bindings, apps_yaml, args)
    assert desired["charge_limit_enable"] == ["switch.mine_enable_charge_target"], desired.get("charge_limit_enable")
    assert desired["pause_mode"] == ["select.predbat_givtcp_0_pause_mode"], desired.get("pause_mode")
    print("PASS: an unbound setting keeps the user's value where the record cannot bind it")
    return 0


def test_unbound_user_setting_reads_the_baseline_not_live_args():
    """The kept value comes from the args as they were before discovery wrote anything, so a value replay wrote earlier is never kept as the user's."""
    apps_yaml = {"num_inverters": 1, "inverter_type": ["GE"], "givtcp_rest": ["http://h:6345"], "charge_limit_enable": ["switch.mine_enable_charge_target"]}
    baseline = copy.deepcopy(apps_yaml)
    live = dict(copy.deepcopy(apps_yaml), charge_limit_enable=["switch.predbat_givtcp_0_charge_limit_enable"])
    record = _group_record("local", "givtcp:AB123456", "AB123456")
    record["hardware_ids"]["rest_url"] = "http://h:6345"
    bindings, _ = build_bindings(apps_yaml, live, [_group_source("givtcp", record)], None, scan_args=baseline)
    assert desired_args(bindings, apps_yaml, live)["charge_limit_enable"] == ["switch.mine_enable_charge_target"]
    # A slot the user never configured has nothing to keep
    record2 = _group_record("local", "givtcp:CD654321", "CD654321")
    bindings, _ = build_bindings({}, {}, [_group_source("givtcp", record2)], None)
    assert desired_args(bindings, {}, {}).get("charge_limit_enable") is None
    print("PASS: the kept value reads the baseline")
    return 0


def _rec_extras(serial, entities, extras):
    """A GE Cloud-shaped driven record with extra_entities {setting: [entity_id, ...]} as read-only descriptors."""
    record = _rec(serial, entities)
    record["extra_entities"] = {setting: [_ro(entity_id) for entity_id in ids] for setting, ids in extras.items()}
    return record


def test_build_extra_entities_on_entry():
    """A record's extra_entities reach its slot entry as entity ids; a record without them adds no key."""
    record = _rec_extras("a11111", {"pv_today": _ro("sensor.a_pv_today")}, {"pv_today": ["sensor.a_feedin2"]})
    b, _ = build_bindings({}, {}, [_src([record, _rec("b11111")])], None)
    assert b["inverters"][0]["extra_entities"] == {"pv_today": ["sensor.a_feedin2"]}, b["inverters"][0]
    assert "extra_entities" not in b["inverters"][1], b["inverters"][1]
    print("PASS: extra_entities on the slot entry")
    return 0


def test_replay_extra_entities_order():
    """A summed list is the slot entries, then each slot's extras, then the user's extras, then PV-only devices."""
    apps = _manual_apps("number.givtcp_sa9999s999_charge_rate")
    apps["pv_today"] = ["sensor.m_pv_today", "sensor.extra_pv_today"]
    record = _rec_extras("a11111", {"pv_today": _ro("sensor.a_pv_today")}, {"pv_today": ["sensor.a_feedin2"]})
    pv = _rec("pv1111", {"pv_today": _ro("sensor.pv1111_pv_today")}, inverter_type=None)
    b, args = _bind(apps, [record, pv], include_pv_only=True)
    _apply(b, apps, args)
    assert args["pv_today"] == ["sensor.m_pv_today", "sensor.a_pv_today", "sensor.a_feedin2", "sensor.extra_pv_today", "sensor.pv1111_pv_today"], args["pv_today"]
    print("PASS: extra_entities order in a summed list")
    return 0


def test_replay_extra_entities_pv_power_after_slots():
    """pv_power stays indexed by slot: a slot's extras follow the last slot."""
    a = _rec_extras("a11111", {"pv_power": _ro("sensor.a_pv_power")}, {"pv_power": ["sensor.a_meterpower2"]})
    b11 = _rec("b11111", {"pv_power": _ro("sensor.b_pv_power")})
    b, args = _bind({}, [a, b11])
    _apply(b, {}, args)
    assert args["pv_power"] == ["sensor.a_pv_power", "sensor.b_pv_power", "sensor.a_meterpower2"], args["pv_power"]
    print("PASS: extra_entities follow pv_power's slots")
    return 0


def test_replay_extra_entities_deduplicated():
    """An extra the user already lists in apps.yaml is counted once."""
    apps = _manual_apps("number.givtcp_sa9999s999_charge_rate")
    apps["pv_today"] = ["sensor.m_pv_today", "sensor.a_feedin2"]
    record = _rec_extras("a11111", {"pv_today": _ro("sensor.a_pv_today")}, {"pv_today": ["sensor.a_feedin2"]})
    b, args = _bind(apps, [record])
    _apply(b, apps, args)
    assert args["pv_today"].count("sensor.a_feedin2") == 1, args["pv_today"]
    assert args["pv_today"] == ["sensor.m_pv_today", "sensor.a_pv_today", "sensor.a_feedin2"], args["pv_today"]
    print("PASS: extra_entities deduplicated")
    return 0


def test_replay_extra_entities_skipped():
    """A skipped summed setting is the user's whole key: no extras are added to it."""
    apps = {"pv_today": ["sensor.user_pv_today"], "pv_power": ["sensor.user_pv_power"]}
    record = _rec_extras("a11111", {"pv_today": _ro("sensor.a_pv_today"), "pv_power": _ro("sensor.a_pv_power")}, {"pv_today": ["sensor.a_feedin2"], "pv_power": ["sensor.a_meterpower2"]})
    b, args = _bind(apps, [record], skip_settings={"pv_today", "pv_power"})
    desired = desired_args(b, apps, args)
    assert "pv_today" not in desired and "pv_power" not in desired, desired
    _apply(b, apps, args)
    assert args["pv_today"] == ["sensor.user_pv_today"] and args["pv_power"] == ["sensor.user_pv_power"], args
    print("PASS: extra_entities not added to a skipped setting")
    return 0


def test_build_extra_entities_standby_and_retained():
    """A record on standby adds no extras; a retained entry keeps writing them."""
    cloud = _group_record("cloud", "gecloud:AB123456", "AB123456")
    cloud["extra_entities"] = {"pv_today": [_ro("sensor.cloud_feedin2")]}
    local = _group_record("local", "givtcp:ab123456", "ab123456")
    bindings, _ = build_bindings({}, {}, [_group_source("gecloud", cloud), _group_source("givtcp", local)], None)
    assert "sensor.cloud_feedin2" not in (desired_args(bindings, {}, {}).get("pv_today") or []), desired_args(bindings, {}, {})
    record = _rec_extras("a11111", {"pv_today": _ro("sensor.a_pv_today")}, {"pv_today": ["sensor.a_feedin2"]})
    first, _ = build_bindings({}, {}, [_src([record])], None)
    again, _ = build_bindings({}, {}, [], first)
    assert desired_args(again, {}, {})["pv_today"] == ["sensor.a_pv_today", "sensor.a_feedin2"], desired_args(again, {}, {})
    print("PASS: extra_entities skipped on standby, kept when retained")
    return 0


def test_build_pv_only_not_counted_twice():
    """A PV-only device's entity the user already lists as an extra is counted once."""
    apps = _manual_apps("number.givtcp_sa9999s999_charge_rate")
    apps["pv_today"] = ["sensor.m_pv_today", "sensor.pv1111_pv_today"]
    pv = _rec("pv1111", {"pv_today": _ro("sensor.pv1111_pv_today")}, inverter_type=None)
    b, w = build_bindings(apps, copy.deepcopy(apps), [_src([_rec("a11111"), pv], include_pv_only=True)], None)
    assert b["site"]["extras"] == {"pv_today": ["sensor.pv1111_pv_today"]}, b["site"]
    print("PASS: PV-only entity the user lists is counted once")
    return 0


def test_build_pv_only_source_does_not_warn():
    """A source whose only records are PV-only devices it counts is not warned about, unless it is losing slots it had."""
    pv = _rec("pv1111", {"pv_today": _ro("sensor.pv1111_pv_today")}, inverter_type=None)
    pv["device_id"] = "fox:pv1111"
    fox = {"name": "fox", "records": [pv], "skip_settings": frozenset(), "keep_user_settings": frozenset(), "include_pv_only": True}
    b, w = build_bindings({}, {}, [_src([_rec("a11111")]), fox], None)
    assert w == [], w
    assert b["site"]["extras"] == {"pv_today": ["sensor.pv1111_pv_today"]}, b["site"]
    battery = _rec("b11111")
    battery["device_id"] = "fox:b11111"
    first, _ = build_bindings({}, {}, [dict(fox, records=[battery, pv])], None)
    _, w = build_bindings({}, {}, [fox], first)
    assert w == ["fox reported no inverter to configure - keeping its existing slots"], w
    print("PASS: a PV-only source is not warned about")
    return 0


def test_build_unread_source_does_not_warn():
    """A source whose records carry no entities yet (its devices' detail not read) and that never had a slot is not warned about; an empty report still is."""
    unread = {"device_id": "fox:x11111", "hardware_ids": {"serial": "x11111"}}
    fox = {"name": "fox", "records": [unread], "skip_settings": frozenset(), "keep_user_settings": frozenset(), "include_pv_only": True}
    _, w = build_bindings({}, {}, [fox], None)
    assert w == [], w
    _, w = build_bindings({}, {}, [dict(fox, records=[])], None)
    assert w == ["fox reported no inverter to configure - keeping its existing slots"], w
    print("PASS: a source with nothing read yet is not warned about")
    return 0


def _fox_pv_source(**options):
    """A source named fox reporting one PV-only device and no inverter, counting PV-only devices unless options say otherwise."""
    pv = {"device_id": "fox:pv1111", "hardware_ids": {"serial": "pv1111"}, "entities": {"pv_today": _ro("sensor.fox_pv_today"), "pv_power": _ro("sensor.fox_pv_power")}}
    return {"name": "fox", "records": [pv], "skip_settings": frozenset(options.get("skip_settings", ())), "keep_user_settings": frozenset(), "include_pv_only": options.get("include_pv_only", True)}


def test_replay_pv_only_beside_hand_configured_inverters():
    """With every inverter configured by hand, a source's PV-only devices still join pv_today and pv_power; nothing else is decided."""
    apps = _manual_apps("number.givtcp_sa9999s999_charge_rate")
    apps["pv_today"] = ["sensor.m_pv_today"]
    apps["pv_power"] = ["sensor.m_pv_power"]
    bindings, args = _bind(apps, [])
    bindings, _ = build_bindings(apps, args, [_fox_pv_source()], None)
    desired = desired_args(bindings, apps, args)
    assert desired == {"pv_today": ["sensor.m_pv_today", "sensor.fox_pv_today"], "pv_power": ["sensor.m_pv_power", "sensor.fox_pv_power"]}, desired
    _apply(bindings, apps, args)
    assert args["pv_today"] == ["sensor.m_pv_today", "sensor.fox_pv_today"] and args["charge_rate"] == ["number.givtcp_sa9999s999_charge_rate"], args
    again, _ = build_bindings(apps, args, [_fox_pv_source()], bindings)
    assert _apply(again, apps, args) == [], "a second pass writes nothing"
    print("PASS: PV-only devices join hand-configured inverters' PV")
    return 0


def test_replay_pv_only_beside_hand_configured_inverters_skipped():
    """A source that skips pv_today and pv_power, or does not count PV-only devices, decides nothing beside hand-configured inverters."""
    apps = _manual_apps("number.givtcp_sa9999s999_charge_rate")
    apps["pv_today"] = ["sensor.m_pv_today"]
    for source in (_fox_pv_source(skip_settings={"pv_today", "pv_power"}), _fox_pv_source(include_pv_only=False)):
        bindings, _ = build_bindings(apps, copy.deepcopy(apps), [source], None)
        assert desired_args(bindings, apps, copy.deepcopy(apps)) == {}, (source, desired_args(bindings, apps, apps))
    print("PASS: skipped or uncounted PV-only devices decide nothing")
    return 0


def test_replay_unbound_single_value_is_inverter_zeros():
    """A setting no record binds keeps the user's value per slot through replay: a list entry at each slot, and a single value at slot 0, whose it is."""
    source = _src([_rec("a11111"), _rec("b11111")])
    apps = {"soc_max": 7.5, "battery_charge_today": ["sensor.a_charge", "sensor.b_charge"]}
    args = copy.deepcopy(apps)
    bindings, _ = build_bindings(apps, args, [source], None)
    desired = desired_args(bindings, apps, args)
    assert desired["soc_max"] == [7.5, None], desired.get("soc_max")
    assert desired["battery_charge_today"] == ["sensor.a_charge", "sensor.b_charge"], desired.get("battery_charge_today")
    _apply(bindings, apps, args)
    assert args["soc_max"] == [7.5, None], args["soc_max"]
    print("PASS: an unbound setting given as one value is inverter 0's")
    return 0


def _site_temp_source(**options):
    """One record binding charge_rate and the site setting battery_temperature_history (sensor.rec_temp)."""
    temp = {"entity_id": "sensor.rec_temp", "access": "r"}
    return _src([_rec("a11111", {"charge_rate": _rw("number.a_rate"), "battery_temperature_history": temp})], **options)


def test_kept_site_setting_yields_to_apps_yaml():
    """A site setting the source keeps, and apps.yaml gives a value, is not decided: args keep the user's value."""
    source = _site_temp_source(keep_user_settings=("battery_temperature_history",))
    apps = {"battery_temperature_history": "sensor.mine"}
    args = copy.deepcopy(apps)
    bindings, _ = build_bindings(apps, args, [source], None)
    desired = desired_args(bindings, apps, args)
    assert "battery_temperature_history" not in desired, desired.get("battery_temperature_history")
    _apply(bindings, apps, args)
    assert args["battery_temperature_history"] == "sensor.mine", args["battery_temperature_history"]
    print("PASS: a kept site setting yields to apps.yaml")
    return 0


def test_site_setting_written_when_not_kept():
    """A site setting the source does not keep is written from the record whatever apps.yaml gives."""
    source = _site_temp_source()
    apps = {"battery_temperature_history": "sensor.mine"}
    args = copy.deepcopy(apps)
    bindings, _ = build_bindings(apps, args, [source], None)
    assert desired_args(bindings, apps, args)["battery_temperature_history"] == "sensor.rec_temp"
    print("PASS: a site setting not kept is written from the record")
    return 0


def test_kept_site_setting_written_when_apps_yaml_has_none():
    """A kept site setting that apps.yaml does not give is written from the record."""
    source = _site_temp_source(keep_user_settings=("battery_temperature_history",))
    bindings, _ = build_bindings({}, {}, [source], None)
    assert desired_args(bindings, {}, {})["battery_temperature_history"] == "sensor.rec_temp"
    print("PASS: a kept site setting with no user value is written from the record")
    return 0


def test_unbound_setting_keeps_user_value_by_default():
    """With no source option, a per-inverter setting the record does not bind keeps the user's value: a list entry per slot, a single value at slot 0."""
    source = _src([_rec("a11111"), _rec("b11111")])
    apps = {"soc_kw": ["sensor.a_kwh", "sensor.b_kwh"], "battery_min_soc": 4}
    args = copy.deepcopy(apps)
    bindings, _ = build_bindings(apps, args, [source], None)
    desired = desired_args(bindings, apps, args)
    assert desired["soc_kw"] == ["sensor.a_kwh", "sensor.b_kwh"], desired.get("soc_kw")
    assert desired["battery_min_soc"] == [4, None], desired.get("battery_min_soc")
    # With no user value the setting stays unbound
    bindings, _ = build_bindings({}, {}, [source], None)
    assert desired_args(bindings, {}, {}).get("soc_kw") is None
    print("PASS: an unbound setting keeps the user's value by default")
    return 0


def test_unbound_power_sensor_keeps_its_invert():
    """A kept power sensor keeps the user's invert flag with it (scalar or list), and the user is not told to remove a flag that is right; with no flag it is False."""
    record = _rec("a11111", {"charge_rate": _rw("number.a_rate")})
    for invert in (True, [True]):
        apps = {"battery_power": ["sensor.my_battery_power"], "battery_power_invert": invert}
        args = copy.deepcopy(apps)
        bindings, warnings = build_bindings(apps, args, [_src([record])], None)
        desired = desired_args(bindings, apps, args)
        assert desired["battery_power"] == ["sensor.my_battery_power"], desired.get("battery_power")
        assert desired["battery_power_invert"] == [True], (invert, desired.get("battery_power_invert"))
        assert not [line for line in warnings if "battery_power_invert" in line], warnings
    apps = {"battery_power": ["sensor.my_battery_power"]}
    bindings, _ = build_bindings(apps, copy.deepcopy(apps), [_src([record])], None)
    assert desired_args(bindings, apps, copy.deepcopy(apps))["battery_power_invert"] == [False]
    print("PASS: a kept power sensor keeps its invert")
    return 0


def test_reset_setting_cleared_unless_the_record_binds_it():
    """A reset_settings member the record does not bind is cleared whatever apps.yaml holds; one the record binds takes the record's entity."""
    apps_yaml = {"num_inverters": 1, "inverter_type": ["GE"], "givtcp_rest": ["http://h:6345"], "charge_limit_enable": ["switch.mine"], "pause_mode": ["select.mine_pause"]}
    args = copy.deepcopy(apps_yaml)
    record = _group_record("local", "givtcp:AB123456", "AB123456", entities={"charge_rate": {"entity_id": "number.predbat_givtcp_0_charge_rate"}, "pause_mode": {"entity_id": "select.predbat_givtcp_0_pause_mode"}})
    record["hardware_ids"]["rest_url"] = "http://h:6345"
    source = dict(_group_source("givtcp", record), reset_settings=frozenset({"charge_limit_enable", "pause_mode"}))
    bindings, _ = build_bindings(apps_yaml, args, [source], None)
    desired = desired_args(bindings, apps_yaml, args)
    assert desired["charge_limit_enable"] is None, desired.get("charge_limit_enable")
    assert desired["pause_mode"] == ["select.predbat_givtcp_0_pause_mode"], desired.get("pause_mode")
    print("PASS: a reset setting is cleared unless the record binds it")
    return 0


def test_every_per_inverter_setting_kept_by_default():
    """Every per-inverter binding setting a record does not bind keeps the user's value by default, so a newly added BINDING_SETTINGS member is kept too."""
    from bindings import INVERT_SETTINGS, SITE_SETTINGS, SUMMED_SETTINGS, USER_VALUE_SETTINGS

    assert USER_VALUE_SETTINGS == BINDING_SETTINGS - set(INVERT_SETTINGS) - SITE_SETTINGS - set(SUMMED_SETTINGS) - {"inverter_type"}, sorted(USER_VALUE_SETTINGS)
    record = _rec("a11111")
    lost = []
    for setting in sorted(USER_VALUE_SETTINGS - set(record.get("entities") or {})):
        apps = {setting: ["sentinel.x"]}
        args = copy.deepcopy(apps)
        bindings, _ = build_bindings(apps, args, [_src([_rec("a11111")])], None)
        if desired_args(bindings, apps, args).get(setting) != ["sentinel.x"]:
            lost.append(setting)
    assert not lost, lost
    print("PASS: every per-inverter setting is kept by default")
    return 0


def _limited(serial, limit=45):
    """A record whose only binding is its inverter's own reserve limit, as a Hanchu record binds it."""
    entities = {} if limit is None else {"inverter_reserve_max": {"value": limit, "access": "r", "unit": "%"}}
    return dict(_rec(serial, entities, inverter_type="HANCHU"), device_id="hanchu:" + serial)


def _hanchu(*limits, **options):
    """A source named hanchu with one limited record per limit (h00000, h11111, ...)."""
    return dict(_src([_limited("h{}".format(str(index) * 5), limit) for index, limit in enumerate(limits)], **options), name="hanchu")


def _reserve_passes(apps_yaml, phases):
    """args["inverter_reserve_max"] after each phase from apps_yaml (a phase is a list of sources), each replayed twice to prove it settles."""
    args = copy.deepcopy(apps_yaml)
    bindings, results = None, []
    for sources in phases:
        bindings, _ = build_bindings(apps_yaml, args, sources, bindings)
        _apply(bindings, apps_yaml, args)
        entries = args.get("inverter_reserve_max")
        for entry in entries if isinstance(entries, list) else [entries]:
            assert int(entry) > 0, args  # validate_config() takes no blank entry
        assert replay_bindings(bindings, apps_yaml, args, lambda *call, **kwargs: None) == [], args
        results.append(copy.deepcopy(entries))
    return results


def test_reserve_limit_table():
    """Each row of the design's examples table, by its exact result.

    A list of two source lists is two passes: the Hanchu reports first, so it keeps slot 0 when the GE Cloud inverter follows.
    """
    cloud = _src([_rec("ce1111g111", {"charge_rate": _rw("number.ce_rate")})])
    manual = _manual_apps("number.givtcp_sa9999s999_charge_rate")
    rows = [
        ({}, [[_hanchu(45)]], [45]),
        ({"inverter_reserve_max": 98}, [[_hanchu(45)]], [45]),
        ({"inverter_reserve_max": 30}, [[_hanchu(45)]], [30]),
        ({}, [[_hanchu(45, 40)]], [45, 40]),
        ({"inverter_reserve_max": 98}, [[_hanchu(45)], [_hanchu(45), cloud]], [45, 98]),
        ({}, [[_hanchu(45)], [_hanchu(45), cloud]], [45, 100]),
        (dict(manual, inverter_reserve_max=98), [[_hanchu(45)]], [98, 45]),
        (dict(manual, inverter_reserve_max=[90, 30]), [[_hanchu(45)]], [90, 30]),
        ({"inverter_reserve_max": 98}, [[cloud]], 98),
    ]
    for apps, phases, expected in rows:
        results = _reserve_passes(apps, phases)
        assert results[-1] == expected, (apps, expected, results)
    print("PASS: reserve limit examples table")
    return 0


def test_reserve_limit_standby_does_not_count():
    """The only record with a limit is on standby behind a local endpoint of the same device: apps.yaml is untouched."""
    local = _src([_group_record("local", "givtcp:ce1111g111", "ce1111g111", entities={"charge_rate": _rw("number.local_rate")})])
    cloud = _group_record("cloud", "hanchu:ce1111g111", "ce1111g111", entities={"inverter_reserve_max": {"value": 45, "access": "r", "unit": "%"}})
    sources = [dict(local, name="givtcp"), _group_source("hanchu", cloud)]
    bindings, _ = build_bindings({}, {}, sources, None)
    assert [entry["device_id"] for entry in bindings["standby"]] == ["hanchu:ce1111g111"], bindings["standby"]
    assert _reserve_passes({"inverter_reserve_max": 98}, [sources]) == [98]
    print("PASS: a standby record's reserve limit does not count")
    return 0


def test_reserve_limit_rises():
    """The user's value is read from apps.yaml, not from the last pass's result, so an entry rises with the device's limit."""
    assert _reserve_passes({"inverter_reserve_max": 98}, [[_hanchu(40)], [_hanchu(45)]]) == [[40], [45]]
    print("PASS: reserve limit rises")
    return 0


def test_reserve_limit_not_a_number():
    """An apps.yaml value that is not a number cannot be compared: the device's limit is used, with one warning."""
    for given in ("lots", True, float("nan"), "nan"):
        apps = {"inverter_reserve_max": given}
        assert _reserve_passes(apps, [[_hanchu(45)]]) == [[45]], given
        bindings, _ = build_bindings(apps, dict(apps), [_hanchu(45)], None)
        warnings, infos = limit_messages(bindings, apps)
        assert warnings == ["Inverter slot 0: inverter_reserve_max in apps.yaml is {!r}, which is not a number - using the inverter's own limit 45".format(given)], warnings
        assert infos == [], infos
    print("PASS: reserve limit with a value that is not a number")
    return 0


def test_reserve_limit_retained_record():
    """The Hanchu source reports nothing while another source reports: its inverter keeps its limit."""
    cloud = _src([_rec("ce1111g111", {"charge_rate": _rw("number.ce_rate")})])
    results = _reserve_passes({"inverter_reserve_max": 98}, [[_hanchu(45)], [_hanchu(45), cloud], [_hanchu(), cloud]])
    assert results == [[45], [45, 98], [45, 98]], results
    print("PASS: reserve limit of a retained record")
    return 0


def test_reserve_limit_text_and_short_list():
    """Text that is a number compares as one, a lower value is kept as written, and a short list leaves later slots their own limit."""
    assert _reserve_passes({"inverter_reserve_max": "98"}, [[_hanchu(45)]]) == [[45]]
    assert _reserve_passes({"inverter_reserve_max": "30"}, [[_hanchu(45)]]) == [["30"]]
    assert _reserve_passes({"num_inverters": 2, "inverter_reserve_max": [30]}, [[_hanchu(45, 40)]]) == [[30, 40]]
    print("PASS: reserve limit with text and a short list")
    return 0


def test_reserve_limit_info_only_when_lowered():
    """The Info is for a user value the limit lowers: one equal to the limit, or below it, is silent."""
    for given in (45, 30):
        apps = {"inverter_reserve_max": given}
        bindings, _ = build_bindings(apps, dict(apps), [_hanchu(45)], None)
        assert limit_messages(bindings, apps) == ([], []), (given, limit_messages(bindings, apps))
    print("PASS: reserve limit is silent unless it lowers the user's value")
    return 0


def test_reserve_limit_not_cleared():
    """A record that stops binding a limit leaves the last value written."""
    assert _reserve_passes({}, [[_hanchu(45)], [_hanchu(None)]]) == [[45], [45]]
    print("PASS: reserve limit is not cleared")
    return 0


def test_reserve_limit_never_marks_a_slot_manual():
    """inverter_reserve_max alone in apps.yaml configures no inverter by hand, so the record takes slot 0."""
    bindings, _ = build_bindings({"inverter_reserve_max": [98]}, {"inverter_reserve_max": [98]}, [_hanchu(45)], None)
    assert _layout(bindings) == [("discovered", "hanchu:h00000", 0)], _layout(bindings)
    assert "inverter_reserve_max" not in BINDING_SETTINGS
    print("PASS: reserve limit never marks a slot manual")
    return 0


def test_bindings_all(my_predbat=None):
    """Run every bindings test, returning the number of failures."""
    failures = 0
    failures += test_reserve_limit_table()
    failures += test_reserve_limit_standby_does_not_count()
    failures += test_reserve_limit_rises()
    failures += test_reserve_limit_not_a_number()
    failures += test_reserve_limit_retained_record()
    failures += test_reserve_limit_text_and_short_list()
    failures += test_reserve_limit_not_cleared()
    failures += test_reserve_limit_info_only_when_lowered()
    failures += test_reserve_limit_never_marks_a_slot_manual()
    failures += test_manual_slot_type_and_control()
    failures += test_manual_slot_type_only()
    failures += test_manual_slot_control_only()
    failures += test_manual_slot_scalar_type()
    failures += test_manual_slot_givtcp_rest()
    failures += test_replay_never_writes_givtcp_rest()
    failures += test_group_local_wins()
    failures += test_group_ems_stays_with_cloud()
    failures += test_group_gateway_like_for_like()
    failures += test_group_gateway_beats_own_aio_endpoint()
    failures += test_group_unrelated_records_untouched()
    failures += test_group_late_local_keeps_slot()
    failures += test_group_retained_entry_still_groups()
    failures += test_group_serial_arrives_joins_group()
    failures += test_manual_slot_taken_over_by_url()
    failures += test_manual_slot_other_url_untouched()
    failures += test_manual_url_beats_serial_stickiness()
    failures += test_manual_duplicate_url_cleared_wording()
    failures += test_unbound_user_setting_kept_where_the_record_cannot_bind_it()
    failures += test_unbound_user_setting_reads_the_baseline_not_live_args()
    failures += test_manual_slot_service_api()
    failures += test_manual_slot_needs_a_modify_binding()
    failures += test_manual_slot_regex_binding()
    failures += test_slot_serials()
    failures += test_slot_serials_skip_summed_settings()
    failures += test_binding_settings_leave_tuning_alone()
    failures += test_build_empty_install()
    failures += test_build_nothing()
    failures += test_build_manual_plus_discovered()
    failures += test_build_takeover()
    failures += test_build_takeover_by_account_id()
    failures += test_build_account_id_shared_by_two_records_does_not_match()
    failures += test_build_short_account_id_does_not_match()
    failures += test_build_account_id_and_serial_slots_one_device()
    failures += test_build_account_id_needs_the_source_option()
    failures += test_build_account_id_inside_a_longer_number_does_not_match()
    failures += test_build_two_account_id_slots_one_device()
    failures += test_build_takeover_by_own_entity()
    failures += test_build_own_entity_needs_the_source_option()
    failures += test_build_own_entity_must_be_the_whole_entry()
    failures += test_build_own_entity_shared_by_two_records_does_not_match()
    failures += test_build_two_own_entity_slots_one_device()
    failures += test_build_own_entity_leaves_other_slots_alone()
    failures += test_build_gateway_two_manual_slots()
    failures += test_build_takeover_stable_after_replay()
    failures += test_build_scans_the_given_baseline()
    failures += test_build_dead_slot_taken()
    failures += test_build_fifth_inverter()
    failures += test_build_sticky()
    failures += test_build_release()
    failures += test_build_no_release_on_empty_report()
    failures += test_build_retained_absent_source()
    failures += test_build_sticky_never_overrides_unrelated_manual()
    failures += test_build_displaced_sticky_waits_for_kept_sticky()
    failures += test_build_duplicate_device_id()
    failures += test_build_hole_warns()
    failures += test_build_site_setting()
    failures += test_build_pv_only()
    failures += test_build_user_extras()
    failures += test_build_extra_entities_on_entry()
    failures += test_replay_extra_entities_order()
    failures += test_replay_extra_entities_pv_power_after_slots()
    failures += test_replay_extra_entities_deduplicated()
    failures += test_replay_extra_entities_skipped()
    failures += test_build_extra_entities_standby_and_retained()
    failures += test_build_pv_only_not_counted_twice()
    failures += test_build_pv_only_source_does_not_warn()
    failures += test_replay_unbound_single_value_is_inverter_zeros()
    failures += test_kept_site_setting_yields_to_apps_yaml()
    failures += test_site_setting_written_when_not_kept()
    failures += test_kept_site_setting_written_when_apps_yaml_has_none()
    failures += test_unbound_setting_keeps_user_value_by_default()
    failures += test_unbound_power_sensor_keeps_its_invert()
    failures += test_reset_setting_cleared_unless_the_record_binds_it()
    failures += test_every_per_inverter_setting_kept_by_default()
    failures += test_build_unread_source_does_not_warn()
    failures += test_replay_pv_only_beside_hand_configured_inverters()
    failures += test_replay_pv_only_beside_hand_configured_inverters_skipped()
    failures += test_build_summed_from_apps_yaml()
    failures += test_build_manual_settings_shape()
    failures += test_build_record_without_serial_or_entities()
    failures += test_compact_two_first_released()
    failures += test_compact_three_middle_released()
    failures += test_compact_around_manual()
    failures += test_compact_takeover_pinned()
    failures += test_compact_not_on_empty_or_absent_report()
    failures += test_compact_residual_hole()
    failures += test_replay_discovered_only()
    failures += test_replay_clears_unbound()
    failures += test_replay_clear_entry_whole_value()
    failures += test_replay_shortens_long_list()
    failures += test_replay_trailing_unbound_slot_keeps_list_length()
    failures += test_replay_tuning_untouched()
    failures += test_replay_written_tuning_from_the_record()
    failures += test_replay_written_tuning_user_wins()
    failures += test_replay_written_tuning_left_alone_when_no_record_binds_it()
    failures += test_replay_written_tuning_moves_with_its_inverter()
    failures += test_replay_written_tuning_user_list_survives_a_late_inverter()
    failures += test_replay_kept_list_survives_a_late_inverter()
    failures += test_replay_kept_resolved_pattern_stays_resolved()
    failures += test_replay_kept_sensor_and_invert_survive_a_late_inverter()
    failures += test_replay_kept_unresolved_pattern_stays_unset()
    failures += test_replay_kept_unresolved_power_sensor_and_flag()
    failures += test_replay_skip_setting()
    failures += test_replay_skip_summed_whole_key()
    failures += test_replay_keep_user_setting()
    failures += test_replay_keep_single_value_whole_key()
    failures += test_replay_skip_keep_keep_live()
    failures += test_replay_scalar_becomes_list()
    failures += test_replay_value_binding()
    failures += test_replay_compact_settings()
    failures += test_replay_pv_power_indexed()
    failures += test_replay_manual_summed_entries()
    failures += test_replay_hole_cleared()
    failures += test_replay_site_and_count()
    failures += test_replay_all_none_key_deleted()
    failures += test_replay_idempotent()
    failures += test_replay_single_entry()
    failures += test_replay_leaves_manual_change_alone()
    failures += test_replay_repairs_overwrite()
    failures += test_replay_never_zero_inverters()
    failures += test_replay_nothing_discovered()
    failures += test_desired_args_shape()
    failures += test_replay_invert_from_descriptor()
    failures += test_replay_invert_defaults_false()
    failures += test_replay_invert_leaves_manual_slot()
    failures += test_replay_invert_manual_scalar()
    failures += test_replay_invert_follows_skipped_partner()
    failures += test_build_invert_user_value_warns()
    failures += test_replay_invert_idempotent()
    failures += test_invert_not_scanned_for_serials()
    return failures
