# -----------------------------------------------------------------------------
# Predbat Home Battery System
# Copyright Trefor Southwell 2026 - All Rights Reserved
# This application maybe used for personal use only and not for commercial use
# -----------------------------------------------------------------------------
# fmt off
# pylint: disable=consider-using-f-string
# pylint: disable=line-too-long
# pylint: disable=attribute-defined-outside-init
"""Tests for the user interface layer: HA event dispatch, config loading and settings save/restore.

The fixture never connects to a live Home Assistant, so self.components is None and the version
config item never gets a "value" key - both are stood in for here, the way test_agent_tools.py
stands components in for its own tests. Every mutation of shared CONFIG_ITEMS state (item values,
defaults, options) is snapshotted before a test and restored in its finally block so the suite
stays order independent (#5079), and every file a test creates under coverage/ is removed the
same way.
"""

import io
import json
import os
from unittest.mock import patch

import yaml

from components import Components
from predbat import THIS_VERSION
from tests.test_infra import run_async
from userinterface import DEBUG_YAML_LOADER, DebugYamlDumper


def _save_restore_snapshot():
    """List the files currently in the save/restore directory so a test can clean up after itself."""
    save_dir = "./predbat_save"
    if not os.path.exists(save_dir):
        return set()
    return set(os.listdir(save_dir))


def _save_restore_cleanup(before):
    """Delete any file a test created in the save/restore directory."""
    save_dir = "./predbat_save"
    if not os.path.exists(save_dir):
        return
    for name in os.listdir(save_dir):
        if name not in before:
            os.remove(os.path.join(save_dir, name))


def _item_snapshot(item):
    """Capture the value key state of a config item dict so a test can put it back exactly."""
    return ("value" in item, item.get("value", None))


def _item_restore(item, snapshot):
    """Put a config item dict's value key back the way it was found."""
    had_key, value = snapshot
    if had_key:
        item["value"] = value
    else:
        item.pop("value", None)


class _ExplodingCoordinator:
    """A discovery coordinator whose catalogue() raises, standing in for a broken component."""

    def catalogue(self):
        """Always raise, the way a component with a failing discovery backend would."""
        raise RuntimeError("task6 exploding catalogue")


class _ExplodingComponents:
    """Minimal components stand-in exposing only a coordinator attribute."""

    def __init__(self):
        """Wire up the exploding coordinator."""
        self.coordinator = _ExplodingCoordinator()


def test_notify_and_arg_helpers(my_predbat):
    """async_call_notify() fan-out, set_arg() deletion and the resolve_arg() combine failure path."""
    failed = False
    try:
        run_async(my_predbat.async_call_notify("task6 notify test"))

        my_predbat.set_arg("task6_tmp_arg", "x")
        my_predbat.set_arg("task6_tmp_arg", None)
        if "task6_tmp_arg" in my_predbat.args:
            print("ERROR: set_arg(arg, None) did not delete the argument")
            failed = True

        # Combining a list of values that cannot be summed falls back to 0 and records the failure
        combined = my_predbat.resolve_arg("task6_zzz", ["abc"], default=0, combine=True)
        if combined != 0:
            print("ERROR: resolve_arg combine of an unparseable list returned {!r}".format(combined))
            failed = True
    except Exception as e:
        print("ERROR: notify/arg helpers raised {}: {}".format(type(e).__name__, e))
        failed = True
    return failed


def test_get_arg_api_overrides(my_predbat):
    """get_arg() manual API override paths: float, int and bool conversion, list extension and indexing."""
    failed = False
    original_manual_api = my_predbat.manual_api
    try:
        # A float base converts the override; an unparseable one falls back to the default
        my_predbat.manual_api = ["battery_rate_max=abc"]
        my_predbat.get_arg("battery_rate_max", default=[1.5])

        # An int base parses a numeric override, and rejects an unparseable one
        my_predbat.manual_api = ["battery_rate_max=7.9"]
        value = my_predbat.get_arg("battery_rate_max", default=[5])
        if value != [7]:
            print("ERROR: int conversion of override 7.9 returned {!r}".format(value))
            failed = True
        my_predbat.manual_api = ["battery_rate_max=abc"]
        my_predbat.get_arg("battery_rate_max", default=[5])

        # A bool base converts the on/off words
        my_predbat.manual_api = ["battery_rate_max=on"]
        value = my_predbat.get_arg("battery_rate_max", default=[True])
        if value != [True]:
            print("ERROR: bool override 'on' returned {!r}".format(value))
            failed = True
        my_predbat.manual_api = ["battery_rate_max=off"]
        value = my_predbat.get_arg("battery_rate_max", default=[True])
        if value != [False]:
            print("ERROR: bool override 'off' returned {!r}".format(value))
            failed = True

        # An indexed override extends a shorter list up to the requested index
        my_predbat.manual_api = ["battery_rate_max(2)=5"]
        value = my_predbat.get_arg("battery_rate_max", default=[1.5])
        if value != [1.5, [1.5], "5"]:
            print("ERROR: extended override list returned {!r}".format(value))
            failed = True

        # An index beyond the value logs a warning and yields None; a bare flag override parses as
        # a dict value that cannot convert, which falls back to the default
        my_predbat.get_arg("battery_rate_max", default=[1.5], index=99)
        my_predbat.manual_api = ["battery_rate_max?foo"]
        my_predbat.get_arg("battery_rate_max", default=[1.5])

        # A single_value_ok arg broadcasts an index-less override to every index
        my_predbat.manual_api = ["inverter_battery_rate_min=5"]
        my_predbat.get_arg("inverter_battery_rate_min", default=10, index=0)
    except Exception as e:
        print("ERROR: get_arg overrides raised {}: {}".format(type(e).__name__, e))
        failed = True
    finally:
        my_predbat.manual_api = original_manual_api
    return failed


def test_save_restore_settings_yaml(my_predbat):
    """The settings save/restore family: update_save_restore_list, saving, and all three restore paths."""
    failed = False
    before = _save_restore_snapshot()
    version_item = my_predbat.config_index["version"]
    expert_item = my_predbat.config_index["expert_mode"]
    saverestore_item = my_predbat.config_index["saverestore"]
    version_snapshot = _item_snapshot(version_item)
    expert_snapshot = _item_snapshot(expert_item)
    saverestore_options = list(saverestore_item.get("options", []))
    try:
        # The version item is synthesised after release discovery in a live system; in the fixture
        # it never gets a "value" key, and async_restore_settings_yaml() indexes item["value"]
        # directly, so stand one in for the duration of the test.
        version_item["value"] = False
        # Make one item differ from its default so the restore-to-defaults loop exercises the
        # expose branch as well as the skip.
        expert_item["value"] = True

        run_async(my_predbat.async_update_save_restore_list())
        run_async(my_predbat.async_save_settings_yaml("task6_round_trip.yaml"))
        run_async(my_predbat.async_save_settings_yaml())
        run_async(my_predbat.async_restore_settings_yaml(None))
        run_async(my_predbat.async_restore_settings_yaml("task6_round_trip.yaml"))
        run_async(my_predbat.async_restore_settings_yaml("previous.yaml"))
        # A named restore of a file that does not exist skips the restore body silently
        run_async(my_predbat.async_restore_settings_yaml("task6_no_such_file.yaml"))
    except Exception as e:
        print("ERROR: save/restore settings raised {}: {}".format(type(e).__name__, e))
        failed = True
    finally:
        _save_restore_cleanup(before)
        _item_restore(version_item, version_snapshot)
        _item_restore(expert_item, expert_snapshot)
        saverestore_item["options"] = saverestore_options
    return failed


def test_select_event_dispatch(my_predbat):
    """select_event() dispatch: the update, saverestore, manual and api entity branches."""
    failed = False
    before = _save_restore_snapshot()
    original_components = my_predbat.components
    version_item = my_predbat.config_index["version"]
    version_snapshot = _item_snapshot(version_item)
    charge_snapshot = _item_snapshot(my_predbat.config_index["manual_charge"])
    charge_options = list(my_predbat.config_index["manual_charge"].get("options", []))
    api_snapshot = _item_snapshot(my_predbat.config_index["manual_api"])
    api_options = list(my_predbat.config_index["manual_api"].get("options", []))
    try:
        # select_event() awaits self.components.select_event(); the fixture leaves it None
        my_predbat.components = Components(my_predbat)
        version_item["value"] = False

        # The update branch: requesting the version we already run early-returns without downloading
        run_async(my_predbat.select_event("event", {"service_data": {"entity_id": [my_predbat.config_index["update"]["entity"]], "option": THIS_VERSION}}, {}))

        saverestore_entity = my_predbat.config_index["saverestore"]["entity"]
        run_async(my_predbat.select_event("event", {"service_data": {"entity_id": [saverestore_entity], "option": "save current"}}, {}))
        run_async(my_predbat.select_event("event", {"service_data": {"entity_id": [saverestore_entity], "option": "restore default"}}, {}))

        # Restore from the file just saved, by naming it as the option
        saved_files = sorted(set(os.listdir("./predbat_save")) - before)
        if saved_files:
            run_async(my_predbat.select_event("event", {"service_data": {"entity_id": [saverestore_entity], "option": saved_files[0]}}, {}))
        else:
            print("ERROR: save current produced no settings file")
            failed = True

        # The manual and api branches route through the async executor wrappers
        run_async(my_predbat.select_event("event", {"service_data": {"entity_id": [my_predbat.config_index["manual_charge"]["entity"]], "option": "off"}}, {}))
        run_async(my_predbat.select_event("event", {"service_data": {"entity_id": [my_predbat.config_index["manual_api"]["entity"]], "option": "off"}}, {}))
    except Exception as e:
        print("ERROR: select_event dispatch raised {}: {}".format(type(e).__name__, e))
        failed = True
    finally:
        _save_restore_cleanup(before)
        my_predbat.components = original_components
        _item_restore(version_item, version_snapshot)
        _item_restore(my_predbat.config_index["manual_charge"], charge_snapshot)
        my_predbat.config_index["manual_charge"]["options"] = charge_options
        _item_restore(my_predbat.config_index["manual_api"], api_snapshot)
        my_predbat.config_index["manual_api"]["options"] = api_options
    return failed


def test_switch_watch_update_events(my_predbat):
    """switch_event() toggle branch, watch_event(), trigger_watch_list() and update_event() with no data."""
    failed = False
    original_components = my_predbat.components
    original_watch_list = my_predbat.watch_list
    auto_update_item = my_predbat.config_index["auto_update"]
    auto_snapshot = _item_snapshot(auto_update_item)
    try:
        my_predbat.components = Components(my_predbat)
        run_async(my_predbat.switch_event("event", {"service": "toggle", "service_data": {"entity_id": [auto_update_item["entity"]]}}, {}))
        if auto_update_item.get("value", None) is not True:
            print("ERROR: switch toggle did not flip auto_update to True, got {!r}".format(auto_update_item.get("value", None)))
            failed = True

        my_predbat.watch_list = ["sensor.task6_watch"]
        run_async(my_predbat.trigger_watch_list("sensor.task6_watch", None, "old", "new"))
        run_async(my_predbat.watch_event("sensor.task6_watch", None, "old", "new", {}))

        # An update event with no data returns without touching the version entity
        run_async(my_predbat.update_event("event", None, {}))
        run_async(my_predbat.update_event("event", {}, {}))
    except Exception as e:
        print("ERROR: switch/watch/update events raised {}: {}".format(type(e).__name__, e))
        failed = True
    finally:
        my_predbat.components = original_components
        my_predbat.watch_list = original_watch_list
        _item_restore(auto_update_item, auto_snapshot)
    return failed


def test_manual_select_paths(my_predbat):
    """manual_select() guard and rate-override paths, driven through per-test fake rate items."""
    failed = False
    fake_names = ["task6_import_rates", "task6_export_rates", "task6_load_rates", "task6_rate_unknown"]
    charge_item = my_predbat.config_index["manual_charge"]
    charge_snapshot = _item_snapshot(charge_item)
    charge_options = list(charge_item.get("options", []))
    try:
        # Fake manual-rate items, injected into the instance config index only: the import one starts
        # holding a rate so the replacement path has something to clear, and the unrecognised one
        # falls through every name check to the warning branch.
        my_predbat.config_index["task6_import_rates"] = {"name": "task6_import_rates", "type": "select", "friendly_name": "Task6 Import", "options": [], "value": "+Mon 00:30=5.0", "manual_rate": True}
        for name in fake_names[1:]:
            my_predbat.config_index[name] = {"name": name, "type": "select", "friendly_name": "Task6", "options": [], "value": "", "manual_rate": True}

        # Unknown item, null value and a "+" value all return early
        my_predbat.manual_select("task6_no_such_item", "off")
        my_predbat.manual_select("task6_import_rates", "")
        my_predbat.manual_select("task6_import_rates", "+Mon 00:30=5.0")

        # A bracketed rate clears the override for the same slot, and an unparseable rate value
        # falls back to the default rate
        my_predbat.manual_select("task6_import_rates", "[Mon 00:30=5.0]")
        my_predbat.manual_select("task6_import_rates", "Mon 00:30=abc")

        # The import/export/load name branches, and the unrecognised-rate warning
        my_predbat.manual_select("task6_export_rates", "off")
        my_predbat.manual_select("task6_load_rates", "off")
        my_predbat.manual_select("task6_rate_unknown", "off")

        # A real manual item with a falsy value takes the empty-values path
        my_predbat.manual_select("manual_charge", "off")

        # The read-only decoders return empty for an unknown item
        if my_predbat.manual_rates("task6_no_such_item") != {}:
            print("ERROR: manual_rates of an unknown item did not return {}")
            failed = True
        if my_predbat.manual_times("task6_no_such_item") != []:
            print("ERROR: manual_times of an unknown item did not return []")
            failed = True
    except Exception as e:
        print("ERROR: manual_select paths raised {}: {}".format(type(e).__name__, e))
        failed = True
    finally:
        for name in fake_names:
            my_predbat.config_index.pop(name, None)
        _item_restore(charge_item, charge_snapshot)
        charge_item["options"] = charge_options
    return failed


def test_api_select_paths(my_predbat):
    """api_select() guards and the dict_list dedupe branch of api_select_update()."""
    failed = False
    api_item = my_predbat.config_index["manual_api"]
    api_snapshot = _item_snapshot(api_item)
    api_options = list(api_item.get("options", []))
    try:
        # Unknown item, a "+" value and a falsy stored value all take their early paths
        my_predbat.api_select("task6_no_such_api", "off")
        my_predbat.api_select("manual_api", "+rates_import_override")
        my_predbat.api_select("manual_api", "off")

        # A dict_list command only dedupes against an exact repeat, not by name (#4405)
        my_predbat.api_select_update("manual_api", new_value="+rates_import_override,rates_import_override")
    except Exception as e:
        print("ERROR: api_select paths raised {}: {}".format(type(e).__name__, e))
        failed = True
    finally:
        _item_restore(api_item, api_snapshot)
        api_item["options"] = api_options
    return failed


def test_load_config_json_paths(my_predbat):
    """load_current_config()/save_current_config(): the db_primary skip, corrupt JSON and old-name mapping."""
    failed = False
    oldname_item = None
    for item in my_predbat.CONFIG_ITEMS:
        if item.get("oldname", "") == "metric_min_improvement_discharge":
            oldname_item = item
            break
    oldname_snapshot = _item_snapshot(oldname_item) if oldname_item else None
    config_path = "./predbat_config.json"
    had_config = os.path.exists(config_path)
    original_config = None
    if had_config:
        with open(config_path, "r") as file:
            original_config = file.read()
    try:
        # A db-primary engine neither loads nor saves the JSON file
        my_predbat.ha_interface.db_primary = True
        my_predbat.load_current_config()
        my_predbat.save_current_config()
        my_predbat.ha_interface.db_primary = False

        # Corrupt JSON warns and returns
        with open(config_path, "w") as file:
            file.write("{not valid json")
        my_predbat.load_current_config()

        # An old-name setting maps onto the renamed item
        with open(config_path, "w") as file:
            json.dump({"metric_min_improvement_discharge": 5}, file)
        my_predbat.load_current_config()
        if oldname_item is not None and oldname_item.get("value", None) != 5:
            print("ERROR: old-name mapping did not set the renamed item's value, got {!r}".format(oldname_item.get("value", None)))
            failed = True

        # load_config=True runs the JSON load as part of the normal config refresh
        my_predbat.load_user_config(load_config=True)
    except Exception as e:
        print("ERROR: load config JSON paths raised {}: {}".format(type(e).__name__, e))
        failed = True
    finally:
        if oldname_item is not None and oldname_snapshot is not None:
            _item_restore(oldname_item, oldname_snapshot)
        if had_config:
            with open(config_path, "w") as file:
                file.write(original_config)
        elif os.path.exists(config_path):
            os.remove(config_path)
    return failed


def test_load_long_list_from_db(my_predbat):
    """load_user_config(): with db_primary, a list too long for Home Assistant comes back from the database, unless Home Assistant has a later one."""
    failed = False
    name = "load_forecast_delta_api"
    entity = "select.predbat_" + name
    item = my_predbat.config_index[name]
    snapshot, options = _item_snapshot(item), item["options"]
    ha_interface = my_predbat.ha_interface
    ha_item = ha_interface.dummy_items.get(entity)
    loads = ["load{}?start_time=17:00&duration=6&energy=1&_requested_start=2026-12-31T17:00:00".format(number) for number in range(4)]
    short, long = "+" + loads[0], "+" + ",".join(loads)
    noon, one, two = "2026-12-31T12:00:00+00:00", "2026-12-31T13:00:00.000000Z", "2026-12-31T14:00:00+00:00"

    def saved(*rows):
        """The database's history of the list, oldest first."""
        return [[{"state": state, "attributes": {}, "last_updated": when} for state, when in rows]]

    # Each is a name, db_primary, ha_key, what Home Assistant has, what the database has and the list expected
    cases = [
        ("Home Assistant refused the last one", True, "key", (short, noon), saved((short, noon), (long, one)), long),
        ("Home Assistant has none", True, "key", None, saved((long, one)), long),
        ("Home Assistant has a later one", True, "key", (short, two), saved((long, one)), short),
        ("the last one fits, so Home Assistant's is used as ever", True, "key", (short, noon), saved((long, noon), ("+" + loads[1], one)), short),
        ("the database has none", True, "key", (short, noon), [[]], short),
        ("the database could not be read", True, "key", (short, noon), None, short),
        ("the settings file is in use", False, "key", (short, noon), saved((long, one)), short),
        ("there is no Home Assistant", True, None, (short, noon), saved((long, one)), short),
    ]
    try:
        for label, db_primary, ha_key, ha_state, history, expected in cases:
            ha_interface.db_primary, ha_interface.ha_key = db_primary, ha_key
            ha_interface.dummy_items.pop(entity, None)
            if ha_state:
                ha_interface.dummy_items[entity] = {"state": ha_state[0], "last_changed": ha_state[1]}
            item["value"] = None
            with patch.object(my_predbat, "get_history_wrapper", side_effect=lambda entity_id, **kwargs: history if entity_id == entity else None):
                my_predbat.load_user_config()
            if item["value"] != expected:
                print("ERROR: {}: expected {} loads, got {}".format(label, expected.count("?"), item["value"]))
                failed = True
    finally:
        ha_interface.db_primary = False
        del ha_interface.ha_key
        ha_interface.dummy_items.pop(entity, None)
        if ha_item is not None:
            ha_interface.dummy_items[entity] = ha_item
        _item_restore(item, snapshot)
        item["options"] = options
    return failed


def test_load_user_config_variants(my_predbat):
    """load_user_config(): the switch string conversion, the input_number float failure and service registration."""
    failed = False
    auto_update_item = my_predbat.config_index["auto_update"]
    import_value_item = my_predbat.config_index["manual_import_value"]
    auto_snapshot = _item_snapshot(auto_update_item)
    import_snapshot = _item_snapshot(import_value_item)
    original_watch_list = my_predbat.watch_list
    try:
        # A switch item holding the string "off" converts to False on load
        auto_update_item["value"] = "off"
        my_predbat.load_user_config()
        if auto_update_item.get("value", None) is not False:
            print("ERROR: switch 'off' did not convert to False, got {!r}".format(auto_update_item.get("value", None)))
            failed = True

        # An input_number holding an unparseable value falls back to None (and then to the default)
        import_value_item["value"] = "abc"
        my_predbat.load_user_config()

        # Registering services reads the watch list and fires the event registrations
        my_predbat.ha_interface.websocket_active = True
        my_predbat.load_user_config(register=True)
    except Exception as e:
        print("ERROR: load_user_config variants raised {}: {}".format(type(e).__name__, e))
        failed = True
    finally:
        _item_restore(auto_update_item, auto_snapshot)
        _item_restore(import_value_item, import_snapshot)
        my_predbat.watch_list = original_watch_list
        if hasattr(my_predbat.ha_interface, "websocket_active"):
            del my_predbat.ha_interface.websocket_active
    return failed


def test_new_install_mode_default(my_predbat):
    """A genuinely new install defaults the mode item to the Monitor option (load_user_config 1705)."""
    failed = False
    mode_item = my_predbat.config_index["mode"]
    mode_snapshot = mode_item.get("default", None)
    original_history_wrapper = None
    had_status = "predbat.status" in my_predbat.ha_interface.dummy_items
    saved_status = my_predbat.ha_interface.dummy_items.get("predbat.status", None)
    try:
        # A new install needs all three signals at once: no live status, no history, and no
        # predbat_config.json. The fixture's TestHAInterface answers every entity from generic
        # history, so stand in an empty history for the duration of the load. The status entity
        # may also already hold a recorded warning from an earlier test in this runner (the
        # bad-value warnings record_status() under had_errors=True), so clear it too.
        my_predbat.ha_interface.dummy_items.pop("predbat.status", None)
        original_history_wrapper = my_predbat.get_history_wrapper
        my_predbat.get_history_wrapper = lambda **kwargs: []
        config_path = "./predbat_config.json"
        if os.path.exists(config_path):
            os.remove(config_path)

        my_predbat.load_user_config()
        if mode_item.get("default", None) == mode_snapshot:
            print("ERROR: new install did not change the mode default from {!r}".format(mode_snapshot))
            failed = True
    except Exception as e:
        print("ERROR: new install mode default raised {}: {}".format(type(e).__name__, e))
        failed = True
    finally:
        if original_history_wrapper is not None:
            del my_predbat.get_history_wrapper
        # load_user_config() re-saved predbat_config.json on the way out, which is the state a
        # later startup would find; the mode default and the status entity go back the way they
        # were found.
        mode_item["default"] = mode_snapshot
        if had_status:
            my_predbat.ha_interface.dummy_items["predbat.status"] = saved_status
        else:
            my_predbat.ha_interface.dummy_items.pop("predbat.status", None)
    return failed


def test_config_resolution(my_predbat):
    """resolve_arg_re() dict branch, auto_config(final=True) disabling, expose_config_min() and the enable condition."""
    failed = False
    original_args = dict(my_predbat.args)
    original_unmatched = getattr(my_predbat, "unmatched_args", None)
    import_value_item = my_predbat.config_index["manual_import_value"]
    import_min = import_value_item.get("min", None)
    try:
        # A dict arg whose entry fails to match keeps the function's initial matched=True (only a
        # scalar re: value flips it) and the unmatched entry is replaced with None
        matched, resolved = my_predbat.resolve_arg_re("task6_arg", {"a": "re:^zzz$"}, ["sensor.task6_other"])
        if not matched or resolved.get("a", None) is not None:
            print("ERROR: resolve_arg_re dict branch returned {!r} (matched {!r})".format(resolved, matched))
            failed = True

        # auto_config(final=True) disables an unmatched re: arg and records it as unmatched
        my_predbat.args["task6_re_arg"] = "re:^zzz$"
        my_predbat.auto_config(final=True)
        if "task6_re_arg" in my_predbat.args:
            print("ERROR: auto_config(final=True) did not remove the unmatched arg")
            failed = True
        if my_predbat.unmatched_args.get("task6_re_arg", None) is None:
            print("ERROR: auto_config(final=True) did not record the unmatched arg")
            failed = True

        # expose_config_min() ignores a non-input_number item, and normalises a whole-valued float
        # floor to an int
        my_predbat.expose_config_min("task6_no_such_item", 5)
        my_predbat.expose_config_min("manual_import_value", 3.0)
        if import_value_item.get("min", None) != 3:
            print("ERROR: expose_config_min did not raise the min to 3, got {!r}".format(import_value_item.get("min", None)))
            failed = True

        # An enable condition that raises evaluates to disabled
        enabled = my_predbat.user_config_item_enabled({"name": "task6_enabled", "enable": "expert_mode", "enable_condition": "1/0"})
        if enabled is not False:
            print("ERROR: enable condition 1/0 did not evaluate to False, got {!r}".format(enabled))
            failed = True
    except Exception as e:
        print("ERROR: config resolution raised {}: {}".format(type(e).__name__, e))
        failed = True
    finally:
        my_predbat.args.clear()
        my_predbat.args.update(original_args)
        if original_unmatched is not None:
            my_predbat.unmatched_args = original_unmatched
        import_value_item["min"] = import_min
        import_value_item.pop("declared_min", None)
    return failed


def test_debug_yaml_handling(my_predbat):
    """The debug dump readers: numpy tag errors, the anchor fallback, schema warnings and the entity list."""
    failed = False
    original_components = my_predbat.components
    try:
        # A numpy dtype tagged with a non-string arg, and a scalar tagged with bad args, both raise
        # a ConstructorError rather than loading
        for text in ["bad: !!python/object/apply:numpy.dtype\n  args: [1, 2]\n", "bad: !!python/object/apply:numpy._core.multiarray.scalar\n  args: [1, 2]\n"]:
            try:
                yaml.load(text, Loader=DEBUG_YAML_LOADER)
                print("ERROR: crafted numpy tag loaded without raising: {!r}".format(text))
                failed = True
            except yaml.constructor.ConstructorError:
                pass

        # A DebugYamlDumper without a shared anchor counter falls back to the plain PyYAML numbering
        shared = {"a": [1, 2]}
        buffer = io.StringIO()
        yaml.dump({"x": shared, "y": shared}, buffer, Dumper=DebugYamlDumper)
        if "&id001" not in buffer.getvalue():
            print("ERROR: plain DebugYamlDumper did not number anchors")
            failed = True

        # A missing debug file warns and returns; a newer-schema file warns but replays
        my_predbat.read_debug_yaml("./task6_no_such_debug_file.yaml")
        with open("./task6_debug_test.yaml", "w") as file:
            file.write("debug_schema_version: 99\nCONFIG_ITEMS: []\n")
        my_predbat.read_debug_yaml("./task6_debug_test.yaml")

        # A discovery catalogue that raises degrades the debug dump to no discovery section
        my_predbat.components = _ExplodingComponents()
        text = my_predbat.create_debug_yaml(write_file=False)
        if not text:
            print("ERROR: create_debug_yaml returned no text with an exploding catalogue")
            failed = True

        # The dashboard entity list writes out
        my_predbat.create_entity_list()
        if not os.path.exists("./predbat_dashboard.yaml"):
            print("ERROR: create_entity_list did not write the dashboard file")
            failed = True
    except Exception as e:
        print("ERROR: debug yaml handling raised {}: {}".format(type(e).__name__, e))
        failed = True
    finally:
        my_predbat.components = original_components
        # create_entity_list() writes ./predbat_dashboard.yaml into the cwd; every file a test creates
        # under coverage/ is removed the same way (the module docstring's promise).
        for path in ("./task6_debug_test.yaml", "./predbat_dashboard.yaml"):
            if os.path.exists(path):
                os.remove(path)
    return failed


def run_userinterface_tests(my_predbat):
    """Run every user interface test, returning True if any of them failed."""
    failed = False
    failed |= test_notify_and_arg_helpers(my_predbat)
    failed |= test_get_arg_api_overrides(my_predbat)
    failed |= test_save_restore_settings_yaml(my_predbat)
    failed |= test_select_event_dispatch(my_predbat)
    failed |= test_switch_watch_update_events(my_predbat)
    failed |= test_manual_select_paths(my_predbat)
    failed |= test_api_select_paths(my_predbat)
    failed |= test_load_config_json_paths(my_predbat)
    failed |= test_load_long_list_from_db(my_predbat)
    failed |= test_load_user_config_variants(my_predbat)
    failed |= test_new_install_mode_default(my_predbat)
    failed |= test_config_resolution(my_predbat)
    failed |= test_debug_yaml_handling(my_predbat)
    failed |= test_debug_enable_needs_expert_mode(my_predbat)
    return failed


def test_debug_enable_needs_expert_mode(my_predbat):
    """debug_enable is an expert-mode item: with expert mode Off it is hidden and reads as Off even if
    the switch is On, and with expert mode On the switch's value is honoured."""
    failed = False
    expert_item = my_predbat.config_index["expert_mode"]
    debug_item = my_predbat.config_index["debug_enable"]
    saved = (expert_item.get("value"), debug_item.get("value"))
    try:
        debug_item["value"] = True
        expert_item["value"] = False
        if my_predbat.user_config_item_enabled(debug_item):
            print("ERROR: debug_enable should be hidden while expert mode is Off")
            failed = True
        if my_predbat.get_arg("debug_enable") is not False:
            print("ERROR: debug_enable should read False while expert mode is Off, got {}".format(my_predbat.get_arg("debug_enable")))
            failed = True
        expert_item["value"] = True
        if not my_predbat.user_config_item_enabled(debug_item):
            print("ERROR: debug_enable should be shown while expert mode is On")
            failed = True
        if my_predbat.get_arg("debug_enable") is not True:
            print("ERROR: debug_enable should read its switch value True while expert mode is On, got {}".format(my_predbat.get_arg("debug_enable")))
            failed = True
    finally:
        expert_item["value"], debug_item["value"] = saved
    return failed
