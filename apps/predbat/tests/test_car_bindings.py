# fmt: off
# pylint: disable=line-too-long
"""Unit tests for the discovery car bindings (car_bindings.py) - charger order and the car settings worked out from it."""

import itertools

from car_bindings import CAR_SETTINGS, car_map, desired_car_settings, desired_num_cars, hand_wired_entries, kept_settings, place_chargers

# The domain of the entity a test charger binds for each setting it has; car_charging_now is only given where a test asks
_ENTITIES = {
    "car_charging_planned": "binary_sensor.{}_connected",
    "car_charging_plugged": "binary_sensor.{}_plugged",
    "car_charging_energy": "sensor.{}_energy",
    "car_charging_power": "sensor.{}_power",
}


def _record(device_id, settings, serial=None, connection=None):
    """A charger record binding the given settings, its entity ids named by the device id before the colon."""
    name = device_id.split(":")[0]
    record = {"device_id": device_id, "entities": {setting: {"entity_id": _ENTITIES.get(setting, "sensor.{}_charging").format(name), "domain": "sensor", "access": "r"} for setting in settings}}
    if serial:
        record["hardware_ids"] = {"serial": serial}
    if connection:
        record["connection"] = connection
    return record


def _car(device_id, settings=tuple(_ENTITIES), **kwargs):
    """A charger that serves a car."""
    record = _record(device_id, settings, **kwargs)
    record["serves_cars"] = [device_id + ":car"]
    return record


def _energy(device_id, settings=("car_charging_energy", "car_charging_power")):
    """A charger with no car: energy and power only."""
    return _record(device_id, settings)


def _source(name, *records, **options):
    """A source as the coordinator hands one over."""
    source = {"name": name, "records": list(records), "keep_user_settings": frozenset(), "keep_resolved_user_settings": frozenset(), "first": False, "device_ids": None}
    source.update(options)
    return source


ONE_CAR = place_chargers([_source("wallbox", _car("wallbox:1"))])
TWO_CARS = place_chargers([_source("wallbox", _car("wallbox:1"), _car("wallbox:2"))])
NO_CARS = place_chargers([])


def _kept(sources, raw=None, resolved=None):
    """kept_settings() for the sources, with the desired settings worked out as the coordinator does."""
    placement = place_chargers(sources)
    resolved = resolved or {}
    return kept_settings(placement, sources, raw or {}, resolved, desired_car_settings(placement, resolved, 0))


def test_order():
    """Ohme (first) leads, then component name, then each source's own order - whatever order sources are given in."""
    sources = [_source("wallbox", _car("wallbox:2"), _car("wallbox:1")), _source("hypervolt", _car("hypervolt:9")), _source("ohme", _car("ohme:7"), first=True)]
    expected = {"ohme:7": 0, "hypervolt:9": 1, "wallbox:2": 2, "wallbox:1": 3}
    for order in itertools.permutations(sources):
        assert car_map(place_chargers(list(order))) == expected
    print("PASS: charger order")


def test_entities():
    """An entry binds the record's entity ids; car_charging_now is the record's own, else its power sensor."""
    entry = ONE_CAR["cars"][0]
    assert entry["source"] == "wallbox" and entry["device_id"] == "wallbox:1"
    assert set(entry["entities"]) == set(CAR_SETTINGS)
    assert entry["entities"]["car_charging_now"] == "sensor.wallbox_power"
    own = place_chargers([_source("gateway", _car("gateway:1", tuple(_ENTITIES) + ("car_charging_now",)))])
    assert own["cars"][0]["entities"]["car_charging_now"] == "sensor.gateway_charging"
    print("PASS: entry entities")


def test_same_serial_is_one_car():
    """The Hub (local) and GE Cloud (cloud) reporting one charger give one car, driven by the Hub."""
    placement = place_chargers([_source("gecloud", _car("gecloud:evc1234", serial="EVC1234", connection="cloud")), _source("gateway", _car("gateway:evc:evc1234", serial="evc1234", connection="local"))])
    assert [entry["device_id"] for entry in placement["cars"]] == ["gateway:evc:evc1234"]
    assert placement["standby"][0]["active_source"] == "gateway"
    assert placement["standby"][0]["device_id"] == "gecloud:evc1234"
    print("PASS: same serial is one car")


def test_connection_before_name():
    """A local source wins over a cloud one whatever their names, and a record saying neither ranks after both."""
    cloud = _source("alpha", _car("alpha:1", serial="SERIAL1", connection="cloud"))
    local = _source("zeta", _car("zeta:1", serial="SERIAL1", connection="local"))
    silent = _source("beta", _car("beta:1", serial="SERIAL1"))
    assert car_map(place_chargers([cloud, local, silent])) == {"zeta:1": 0}
    assert car_map(place_chargers([cloud, silent])) == {"alpha:1": 0}
    assert car_map(place_chargers([silent, _source("aardvark", _car("aardvark:1", serial="SERIAL1"))])) == {"aardvark:1": 0}
    print("PASS: connection decides which source drives")


def test_short_serial_not_matched():
    """A serial too short to identify a charger never joins two of them."""
    placement = place_chargers([_source("a", _car("a:1", serial="12345")), _source("b", _car("b:1", serial="12345"))])
    assert car_map(placement) == {"a:1": 0, "b:1": 1}
    assert placement["standby"] == []
    print("PASS: short serial not matched")


def test_missing_entity_waits():
    """A car charger missing a setting takes no number, and does not stand another source's charger by."""
    partial = _car("alpha:1", ("car_charging_planned", "car_charging_plugged", "car_charging_power"), serial="SERIAL1", connection="local")
    placement = place_chargers([_source("alpha", partial), _source("beta", _car("beta:1", serial="SERIAL1", connection="cloud"))])
    assert car_map(placement) == {"beta:1": 0}
    assert [entry["device_id"] for entry in placement["waiting"]] == ["alpha:1"]
    assert placement["standby"] == []
    print("PASS: missing entity waits")


def test_energy_only_after_cars():
    """A charger with no car takes no number; its energy and power follow the cars'."""
    sources = [_source("alphaess", _energy("alphaess:1")), _source("wallbox", _car("wallbox:1"))]
    placement = place_chargers(sources)
    assert car_map(placement) == {"wallbox:1": 0}
    assert [entry["device_id"] for entry in placement["energy_only"]] == ["alphaess:1"]
    desired = desired_car_settings(placement, {}, 0)
    assert desired["car_charging_energy"] == ["sensor.wallbox_energy", "sensor.alphaess_energy"]
    assert desired["car_charging_power"] == ["sensor.wallbox_power", "sensor.alphaess_power"]
    assert desired["car_charging_now"] == ["sensor.wallbox_power"]
    assert desired["car_charging_planned"] == ["binary_sensor.wallbox_connected"]
    print("PASS: energy only after cars")


def test_over_limit():
    """Predbat has eight cars: a ninth charger is left over."""
    placement = place_chargers([_source("wallbox", *[_car("wallbox:{}".format(n)) for n in range(9)])])
    assert len(placement["cars"]) == 8
    assert [entry["device_id"] for entry in placement["over_limit"]] == ["wallbox:8"]
    print("PASS: over limit")


def test_device_ids_filter():
    """A source naming device_ids places only those."""
    placement = place_chargers([_source("wallbox", _car("wallbox:1"), _car("wallbox:2"), device_ids=("wallbox:2",))])
    assert car_map(placement) == {"wallbox:2": 0}
    assert car_map(place_chargers([_source("wallbox", _car("wallbox:1"), device_ids=())])) == {}
    print("PASS: device_ids filter")


def test_num_cars_values():
    """Raised from None, 0, "1" and junk; never lowered; never past 8."""
    for live, expected in ((None, 2), (0, 2), ("1", 2), ("junk", 2), (2, None), (5, None), ("5.0", None), ([1], 2)):
        assert desired_num_cars(TWO_CARS, live) == expected, live
    assert desired_num_cars(NO_CARS, 0) is None
    assert desired_num_cars(place_chargers([_source("wallbox", *[_car("wallbox:{}".format(n)) for n in range(9)])]), 1) == 8
    print("PASS: num_cars values")


def test_hand_wired_car_kept():
    """num_cars 2 with one charger: the user's car 1 entries stay where they are there; at num_cars 1 they go, as today."""
    resolved = {"car_charging_planned": ["binary_sensor.old", "binary_sensor.car_1"], "car_charging_energy": "sensor.old"}
    desired = desired_car_settings(ONE_CAR, resolved, 2)
    assert desired["car_charging_planned"] == ["binary_sensor.wallbox_connected", "binary_sensor.car_1"]
    assert desired["car_charging_energy"] == ["sensor.wallbox_energy"]
    assert desired_car_settings(ONE_CAR, resolved, 1)["car_charging_planned"] == ["binary_sensor.wallbox_connected"]
    for junk in (None, "junk", []):
        assert desired_car_settings(ONE_CAR, resolved, junk)["car_charging_planned"] == ["binary_sensor.wallbox_connected"]
    assert desired_car_settings(ONE_CAR, resolved, "2")["car_charging_planned"] == ["binary_sensor.wallbox_connected", "binary_sensor.car_1"]
    print("PASS: hand-wired car kept")


def test_hand_wired_stops_at_a_blank():
    """Nothing after a blank entry is kept, as it would move to a lower number."""
    for blank in (None, ""):
        resolved = {"car_charging_planned": ["binary_sensor.old", blank, "binary_sensor.car_2"]}
        assert desired_car_settings(ONE_CAR, resolved, 3)["car_charging_planned"] == ["binary_sensor.wallbox_connected"]
    print("PASS: hand-wired stops at a blank")


def test_hand_wired_stops_at_a_charger_entity():
    """An entry a charger already binds ends the hand-wired cars, as going past it would move the later ones to a lower number."""
    resolved = {"car_charging_planned": ["binary_sensor.old", "binary_sensor.wallbox_connected", "binary_sensor.car_2"]}
    assert desired_car_settings(ONE_CAR, resolved, 3)["car_charging_planned"] == ["binary_sensor.wallbox_connected"]
    print("PASS: hand-wired stops at a charger entity")


def test_hand_wired_capped():
    """The cars in a list never go past eight, however large the user's num_cars."""
    entries = ["binary_sensor.car_{}".format(n) for n in range(12)]
    desired = desired_car_settings(ONE_CAR, {"car_charging_planned": entries}, 100)
    assert desired["car_charging_planned"] == ["binary_sensor.wallbox_connected"] + entries[1:8]
    print("PASS: hand-wired capped")


def test_two_chargers_all_lists():
    """Two chargers are in all five lists, each at its car's number."""
    placement = place_chargers([_source("wallbox", _car("wallbox:1")), _source("hypervolt", _car("hypervolt:1"))])
    assert desired_car_settings(placement, {}, 0) == {
        "car_charging_planned": ["binary_sensor.hypervolt_connected", "binary_sensor.wallbox_connected"],
        "car_charging_plugged": ["binary_sensor.hypervolt_plugged", "binary_sensor.wallbox_plugged"],
        "car_charging_now": ["sensor.hypervolt_power", "sensor.wallbox_power"],
        "car_charging_energy": ["sensor.hypervolt_energy", "sensor.wallbox_energy"],
        "car_charging_power": ["sensor.hypervolt_power", "sensor.wallbox_power"],
    }
    print("PASS: two chargers in all lists")


def test_hand_wired_before_energy_only():
    """A hand-wired car's energy sits at its own number, ahead of the chargers with no car."""
    placement = place_chargers([_source("wallbox", _car("wallbox:1")), _source("alphaess", _energy("alphaess:1"))])
    desired = desired_car_settings(placement, {"car_charging_energy": ["sensor.old", "sensor.car_1"]}, 2)
    assert desired["car_charging_energy"] == ["sensor.wallbox_energy", "sensor.car_1", "sensor.alphaess_energy"]
    print("PASS: hand-wired before energy only")


def test_no_chargers_no_settings():
    """With nothing placed nothing is written, and energy-only chargers alone follow the energy of the cars wired by hand."""
    resolved = {"car_charging_planned": ["binary_sensor.car_0"], "car_charging_energy": ["sensor.car_0", "sensor.car_1"]}
    assert desired_car_settings(NO_CARS, resolved, 2) == {}
    placement = place_chargers([_source("alphaess", _energy("alphaess:1"))])
    desired = desired_car_settings(placement, resolved, 2)
    assert desired == {"car_charging_energy": ["sensor.car_0", "sensor.car_1", "sensor.alphaess_energy"], "car_charging_power": ["sensor.alphaess_power"]}, desired
    assert hand_wired_entries(placement, desired) == [("car_charging_energy", 0, "sensor.car_0"), ("car_charging_energy", 1, "sensor.car_1")]
    # With no car in apps.yaml its energy entry is no car's, and is replaced
    assert desired_car_settings(placement, resolved, None)["car_charging_energy"] == ["sensor.alphaess_energy"]
    assert car_map(NO_CARS) == {}
    print("PASS: no chargers, no settings")


def test_kept_needs_every_source():
    """The user's value stays only when every charger binding the setting would keep it."""
    keeps = {"keep_user_settings": frozenset({"car_charging_now"})}
    raw = {"car_charging_now": ["sensor.mine"], "car_charging_planned": ["binary_sensor.mine"]}
    wallbox = _source("wallbox", _car("wallbox:1"), **keeps)
    assert _kept([wallbox, _source("gateway", _car("gateway:1"))], raw) == frozenset()
    assert _kept([wallbox, _source("hypervolt", _car("hypervolt:1"), **keeps)], raw) == {"car_charging_now"}
    assert _kept([wallbox], {}) == frozenset()
    assert _kept([wallbox], {"car_charging_now": "sensor.wallbox_power"}) == frozenset()
    # An energy-only charger does not bind car_charging_now, so it has no say in it
    assert _kept([wallbox, _source("alphaess", _energy("alphaess:1"))], raw) == {"car_charging_now"}
    print("PASS: kept needs every source")


def test_blank_is_the_users_by_the_apps_yaml_rule():
    """A blank the user wrote is kept by the apps.yaml rule; nothing written is not."""
    wallbox = _source("wallbox", _car("wallbox:1"), keep_user_settings=frozenset({"car_charging_now"}))
    for blank in ("", [], [None]):
        assert _kept([wallbox], {"car_charging_now": blank}) == {"car_charging_now"}, blank
    for raw in ({"car_charging_now": None}, {}):
        assert _kept([wallbox], raw) == frozenset(), raw
    print("PASS: a blank is the user's by the apps.yaml rule")


def test_ohme_energy_kept_leaves_power():
    """Ohme leaves its power reading out with its energy, so the two describe the same charger."""
    ohme = _source("ohme", _car("ohme:1"), keep_resolved_user_settings=frozenset({"car_charging_energy"}))
    assert _kept([ohme], resolved={"car_charging_energy": "sensor.zappi"}) == {"car_charging_energy", "car_charging_power"}
    for own in ("sensor.ohme_energy", ["sensor.ohme_energy"], None, "", [None]):
        assert _kept([ohme], resolved={"car_charging_energy": own}) == frozenset(), own
    assert _kept([ohme, _source("wallbox", _car("wallbox:1"))], resolved={"car_charging_energy": "sensor.zappi"}) == frozenset()
    print("PASS: Ohme energy kept leaves power")


def test_unmatched_pattern():
    """An unmatched re: pattern is the user's value by the apps.yaml rule, and no value by the resolved one."""
    setting = frozenset({"car_charging_energy"})
    raw = {"car_charging_energy": "re:x"}
    assert _kept([_source("wallbox", _car("wallbox:1"), keep_user_settings=setting)], raw) == {"car_charging_energy"}
    assert _kept([_source("ohme", _car("ohme:1"), keep_resolved_user_settings=setting)], raw) == frozenset()
    print("PASS: unmatched pattern")


def run_car_bindings_tests(my_predbat=None):
    """Run all car_bindings.py tests; returns 1 if any fails."""
    failures = 0
    for name, test in sorted(globals().items()):
        if name.startswith("test_") and callable(test):
            try:
                test()
            except AssertionError as error:
                print("FAIL: {}: {}".format(name, error))
                failures = 1
    return failures
