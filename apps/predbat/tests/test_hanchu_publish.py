# -----------------------------------------------------------------------------
# Predbat Home Battery System
# Copyright Trefor Southwell 2026 - All Rights Reserved
# This application maybe used for personal use only and not for commercial use
# -----------------------------------------------------------------------------
# Test Hanchu ESS cloud publishing, automatic configuration and discovery
# -----------------------------------------------------------------------------

"""Tests for what the Hanchu component publishes, binds and reports to the catalogue."""

import predbat  # noqa: F401  (import first - avoids circular import: config.py does `from predbat import THIS_VERSION`)
import copy
from unittest.mock import AsyncMock, MagicMock, patch
from bindings import COMPACT_SETTINGS
from config import INVERTER_DEF
from coordinator import CAPABILITY_KEYS, OPTIONAL_CAPABILITY_DEFAULTS
from hanchu import HANCHU_CAPABILITIES
from hanchu_const import HANCHU_KEY_CHARGE_END, HANCHU_KEY_CHARGE_POWER, HANCHU_KEY_CHARGE_START, HANCHU_KEY_DISCHARGE_SOC
from mock_base import CoordinatorHarness, MockBase
from tests.discovery_config_helpers import apply_legacy, assert_matches_legacy, attach_coordinator, checker_warnings, opt_in_only, site_lines
from tests.discovery_contract import assert_definition_complete, assert_record_agrees, assert_record_binds_nothing_extra, validated_inverters
from tests.test_hanchu_api import MockHanchu, STATISTICS_SAMPLE, STATUS_SAMPLE
from tests.test_infra import run_async as run_async_local

SN = "HC240100001"
SN2 = "HC240100002"


def populated(automatic=True, automatic_ignore_pv=False):
    """Return a MockHanchu holding one fully polled device, as run() would after a good cycle."""
    client = MockHanchu(automatic=automatic, automatic_ignore_pv=automatic_ignore_pv)
    client.device_list = [SN]
    client._apply_status_payload(SN, STATUS_SAMPLE)
    client.device_energy[SN] = {
        "load_today": STATISTICS_SAMPLE["load"],
        "import_today": STATISTICS_SAMPLE["gridImport"],
        "export_today": STATISTICS_SAMPLE["gridExport"],
        "pv_today": STATISTICS_SAMPLE["pv"],
        "battery_charge_today": STATISTICS_SAMPLE["batCharge"],
        "battery_discharge_today": STATISTICS_SAMPLE["batDisCharge"],
    }
    client.device_settings[SN] = {"WORK_MODE_CMB": "3", HANCHU_KEY_CHARGE_START.format(1): 5400, HANCHU_KEY_CHARGE_END.format(1): 16200}
    return client


def test_hanchu_publish_data_emits_the_sensors_automatic_config_binds():
    """Every sensor the arg bindings point at must actually be published."""
    failed = False
    client = populated()
    run_async_local(client.publish_data())
    for leaf, state in (("soc", 62.0), ("battery_power", -2400.0), ("grid_power", -1500.0), ("pv_power", 3100.0), ("load_power", 900.0)):
        entity = client._sensor_name(SN, leaf)
        if entity not in client.published:
            print(f"ERROR: {entity} was not published")
            failed = True
        elif client.published[entity]["state"] != state:
            print(f"ERROR: {entity} = {client.published[entity]['state']} != {state}")
            failed = True
    for leaf in ("load_today", "import_today", "export_today", "pv_today"):
        entity = client._sensor_name(SN, leaf)
        if entity not in client.published:
            print(f"ERROR: {entity} was not published")
            failed = True
        elif client.published[entity]["attributes"].get("unit_of_measurement") != "kWh":
            print(f"ERROR: {entity} is not published in kWh")
            failed = True
    # Ratings.
    if client.published.get(client._sensor_name(SN, "battery_capacity"), {}).get("state") != 10.24:
        print("ERROR: the battery capacity rating was not published")
        failed = True
    for leaf in ("battery_rate_max", "inverter_limit"):
        if client._sensor_name(SN, leaf) not in client.published:
            print(f"ERROR: {leaf} was not published")
            failed = True
    # The work mode is the correctness of the whole schedule, so a tester has to be able to see it,
    # decoded and with the raw value alongside.
    work_mode = client.published.get(client._sensor_name(SN, "work_mode"))
    if not work_mode or work_mode["state"] != "User-defined" or work_mode["attributes"].get("raw") != "3":
        print(f"ERROR: the work mode sensor is {work_mode}")
        failed = True
    assert not failed, "test_hanchu_publish_data_emits_the_sensors_automatic_config_binds"


def test_hanchu_ratings_are_published_only_when_derivable():
    """An arg pointing at a sensor that never appears is worse than an absent arg."""
    failed = False
    client = MockHanchu()
    client.device_list = [SN]
    # A status payload with no capacity field at all.
    client._apply_status_payload(SN, {"batSoc": 0.5, "loadPwr": 500})
    run_async_local(client.publish_data())
    if client._sensor_name(SN, "battery_capacity") in client.published:
        print("ERROR: a capacity sensor was published although the device reported none")
        failed = True
    if client._sensor_name(SN, "station_id") in client.published:
        print("ERROR: a station sensor was published although the device reported none")
        failed = True
    # And the sensors that ARE derivable still appear, so this is not passing for the wrong reason.
    if client._sensor_name(SN, "soc") not in client.published:
        print("ERROR: the SoC sensor should still be published")
        failed = True
    assert not failed, "test_hanchu_ratings_are_published_only_when_derivable"


def test_hanchu_device_slots_are_published_as_readable_times():
    """The slot table as the DEVICE holds it, in HH:MM:SS with the raw seconds alongside.

    This is the diagnostic that separates "the window was never written" from "the window was
    written and the inverter ignored it" - the exact failure the inferred work mode would cause.
    """
    failed = False
    client = populated()
    run_async_local(client.publish_data())
    start = client.published.get(client._sensor_name(SN, "device_charge_slot_1_start"))
    if not start or start["state"] != "01:30:00" or start["attributes"].get("raw") != 5400:
        print(f"ERROR: the device charge slot 1 start sensor is {start}")
        failed = True
    end = client.published.get(client._sensor_name(SN, "device_charge_slot_1_end"))
    if not end or end["state"] != "04:30:00":
        print(f"ERROR: the device charge slot 1 end sensor is {end}")
        failed = True
    # A slot the device did not report is skipped, not published as zero - publishing zero would
    # claim it is disabled when the truth is that it was not read.
    if client._sensor_name(SN, "device_charge_slot_2_start") in client.published:
        print("ERROR: an unreported slot was published as though it were disabled")
        failed = True
    assert not failed, "test_hanchu_device_slots_are_published_as_readable_times"


def test_hanchu_schedule_controls_advertise_the_narrow_soc_ranges():
    """The min/max on the published numbers tell the user what this hardware will actually take."""
    failed = False
    client = populated()
    run_async_local(client.publish_schedule_settings_ha(SN))
    charge_soc = client.published.get(client._control_name("number", SN, "battery_schedule_charge_soc"))
    if not charge_soc or (charge_soc["attributes"].get("min"), charge_soc["attributes"].get("max")) != (20, 100):
        print(f"ERROR: the charge SoC control advertises {charge_soc['attributes'] if charge_soc else None}")
        failed = True
    for leaf in ("battery_schedule_export_soc", "battery_schedule_reserve"):
        control = client.published.get(client._control_name("number", SN, leaf))
        if not control or (control["attributes"].get("min"), control["attributes"].get("max")) != (5, 45):
            print(f"ERROR: {leaf} advertises {control['attributes'] if control else None}, expected 5-45")
            failed = True
    # The time entities must be HH:MM:SS, or inverter.py replaces them with its own dummies and the
    # window never reaches the component.
    for leaf in ("battery_schedule_charge_start_time", "battery_schedule_export_end_time"):
        control = client.published.get(client._control_name("select", SN, leaf))
        if not control or len(str(control["state"]).split(":")) != 3:
            print(f"ERROR: {leaf} published {control['state'] if control else None}, not HH:MM:SS")
            failed = True
    # A menu-supplied range wins over the default here too.
    client.device_ranges[SN] = {HANCHU_KEY_CHARGE_POWER: (0, 7000)}
    run_async_local(client.publish_schedule_settings_ha(SN))
    power = client.published.get(client._control_name("number", SN, "battery_schedule_charge_power"))
    if not power or power["attributes"].get("max") != 7000:
        print(f"ERROR: the charge power control did not follow the menu range: {power['attributes'] if power else None}")
        failed = True
    assert not failed, "test_hanchu_schedule_controls_advertise_the_narrow_soc_ranges"


def test_hanchu_automatic_config_binds_the_expected_args():
    """The previous automatic configuration registers the inverter type and points every arg at a published entity."""
    failed = False
    client = populated()
    run_async_local(client.publish_data())
    run_async_local(client.publish_schedule_settings_ha(SN))
    apply_legacy(client, keep=COMPACT_SETTINGS)
    args = client.base.args
    if args.get("inverter_type") != ["HanchuCloud"] or args.get("num_inverters") != 1:
        print(f"ERROR: inverter registration {args.get('inverter_type')} {args.get('num_inverters')}")
        failed = True
    # Every bound entity must be one that has actually been published, or Predbat points at nothing.
    for arg in ("soc_percent", "battery_power", "grid_power", "load_power", "pv_power", "load_today", "import_today", "export_today", "pv_today", "soc_max", "battery_rate_max", "inverter_limit"):
        value = args.get(arg)
        if not value:
            print(f"ERROR: arg {arg} was not bound")
            failed = True
            continue
        if value[0] not in client.published:
            print(f"ERROR: arg {arg} points at {value[0]}, which was never published")
            failed = True
    for arg in (
        "reserve",
        "charge_start_time",
        "charge_end_time",
        "charge_limit",
        "charge_rate",
        "scheduled_charge_enable",
        "discharge_start_time",
        "discharge_end_time",
        "discharge_target_soc",
        "discharge_rate",
        "scheduled_discharge_enable",
        "schedule_write_button",
    ):
        value = args.get(arg)
        if not value or value[0] not in client.published:
            print(f"ERROR: control arg {arg} = {value}, which was never published")
            failed = True
    # The sign flags must be claimed, not inherited: base.args is shared and not namespaced per
    # inverter type, so a component that inverts its own grid sensor would otherwise leave that key
    # set for this one too and an export would read as an import.
    for flag in ("grid_power_invert", "battery_power_invert", "load_power_invert"):
        if args.get(flag) != [False]:
            print(f"ERROR: {flag} = {args.get(flag)}, should be claimed as [False]")
            failed = True
    # export_limit is deliberately never bound - the API reports no grid connection cap.
    if "export_limit" in args:
        print("ERROR: export_limit must not be auto-bound; the API reports no export limit")
        failed = True
    assert not failed, "test_hanchu_automatic_config_binds_the_expected_args"


def test_hanchu_automatic_config_caps_the_reserve_at_the_device_floor():
    """inverter_reserve_max is the discharge floor's ceiling, so Predbat never plans a reserve hold it cannot write.

    DSCHG_BAT_SOC_LMT accepts only 5-45%. Without the cap Predbat assumes 100, decides a Hold
    Charging at 80% can be held on the reserve, writes 81 - clamped to 45 - and the battery drains
    to 45% before re-charging from the grid. It is a single value because inverter.py reads it
    without an index; with several devices the lowest ceiling governs.
    """
    failed = False
    client = populated()
    legacy = client._legacy_bindings()
    if legacy.get("inverter_reserve_max") != 45:
        print(f"ERROR: inverter_reserve_max {legacy.get('inverter_reserve_max')}, expected the default ceiling 45")
        failed = True
    client = populated()
    client.device_list = [SN, "HC240100002"]
    client._apply_status_payload("HC240100002", STATUS_SAMPLE)
    client.device_energy["HC240100002"] = dict(client.device_energy[SN])
    client.device_ranges["HC240100002"] = {HANCHU_KEY_DISCHARGE_SOC: (5, 40)}
    legacy = client._legacy_bindings()
    if legacy.get("inverter_reserve_max") != 40:
        print(f"ERROR: inverter_reserve_max {legacy.get('inverter_reserve_max')}, expected the lower device ceiling 40")
        failed = True
    assert not failed, "test_hanchu_automatic_config_caps_the_reserve_at_the_device_floor"


def test_hanchu_automatic_ignore_pv_skips_the_pv_args():
    """The opt-out is the user's choice, not a fact about the device."""
    failed = False
    client = populated(automatic_ignore_pv=True)
    run_async_local(client.publish_data())
    run_async_local(client.publish_schedule_settings_ha(SN))
    apply_legacy(client, keep=COMPACT_SETTINGS)
    for arg in ("pv_power", "pv_today"):
        if arg in client.base.args:
            print(f"ERROR: {arg} was bound despite hanchu_automatic_ignore_pv")
            failed = True
    if "soc_percent" not in client.base.args:
        print("ERROR: the PV opt-out must not stop the other args being bound")
        failed = True
    assert not failed, "test_hanchu_automatic_ignore_pv_skips_the_pv_args"


def test_hanchu_energy_args_keep_the_users_own_sensors():
    """An apps.yaml entry for one of the day's energy totals wins over automatic configuration, per key.

    These four are the keys automatic_config claims whose recorder HISTORY Predbat reads. The case
    that needs it: an EV charger wired outside the Hanchu grid meter, so Hanchu's import_today
    misses the car and the user points the key at their smart meter. Everything else automatic_config
    claims is read as a current value, so it keeps overwriting as before.
    """
    failed = False
    client = populated()
    own_import = ["sensor.octopus_energy_electricity_meter_current_accumulative_consumption"]
    client.base.args_from_apps_yaml = {"import_today": own_import, "soc_percent": ["sensor.users_own_soc"]}
    client.base.args["import_today"] = list(own_import)
    client.base.args["soc_percent"] = ["sensor.users_own_soc"]
    run_async_local(client.publish_data())
    run_async_local(client.publish_schedule_settings_ha(SN))
    apply_legacy(client, keep=COMPACT_SETTINGS)
    args = client.base.args
    if args.get("import_today") != own_import:
        print(f"ERROR: the user's own import_today was replaced by {args.get('import_today')}")
        failed = True
    # Per key: the three the user did not name are still auto-configured.
    for arg in ("load_today", "export_today", "pv_today"):
        value = args.get(arg)
        if not value or value[0] not in client.published:
            print(f"ERROR: {arg} should still be auto-configured, got {value}")
            failed = True
    # A key read as a current value still overwrites, as before.
    if args.get("soc_percent") == ["sensor.users_own_soc"]:
        print("ERROR: soc_percent is not a history key and should still be auto-configured")
        failed = True
    # The Hanchu sensor is still published; only the apps.yaml pointing is left alone.
    if not any(entity.endswith("_import_today") for entity in client.published):
        print("ERROR: the Hanchu import_today sensor should still be published")
        failed = True
    assert not failed, "test_hanchu_energy_args_keep_the_users_own_sensors"


def test_hanchu_energy_args_need_every_device_to_report():
    """Binding an arg for only some inverters would silently under-report the whole site."""

    def no_counters_for_second(client):
        """The second device reports no energy counters at all."""
        del client.device_energy[SN2]

    base, client, harness = _site(setup=no_counters_for_second)
    lines = site_lines(client, harness)
    for total in COMPACT_SETTINGS:
        assert total not in base.args and total not in client._legacy_bindings(), (total, base.args.get(total))
        expected = "Warn: Hanchu: not every inverter reports {} (missing from {}), so it is not configured from discovery - set it in apps.yaml if it never arrives".format(total, SN2)
        assert lines.count(expected) == 1, lines


def test_hanchu_capabilities_match_the_inverter_def_row():
    """The discovery record rebuilds the INVERTER_DEF row, so the two must agree exactly."""
    failed = False
    row = INVERTER_DEF["HanchuCloud"]
    for key in CAPABILITY_KEYS:
        # support_feedin_first is absent from the row on purpose, and inverter.py defaults it to
        # False, which is what the capability set must therefore claim.
        expected = row.get(key, False)
        if HANCHU_CAPABILITIES.get(key) != expected:
            print(f"ERROR: capability {key} = {HANCHU_CAPABILITIES.get(key)} != INVERTER_DEF's {expected}")
            failed = True
    # An optional capability (one inverter.py defaults when a row leaves it out) must agree too, when stated.
    for key, default in OPTIONAL_CAPABILITY_DEFAULTS.items():
        expected = row.get(key, default)
        if HANCHU_CAPABILITIES.get(key, default) != expected:
            print(f"ERROR: optional capability {key} = {HANCHU_CAPABILITIES.get(key, default)} != INVERTER_DEF's {expected}")
            failed = True
    extra = set(HANCHU_CAPABILITIES) - set(CAPABILITY_KEYS) - set(OPTIONAL_CAPABILITY_DEFAULTS)
    if extra:
        print(f"ERROR: HANCHU_CAPABILITIES carries keys the catalogue does not know: {sorted(extra)}")
        failed = True
    assert not failed, "test_hanchu_capabilities_match_the_inverter_def_row"


def test_hanchu_discovery_record_is_complete_and_agrees_with_automatic_config():
    """The record must rebuild its INVERTER_DEF row and describe exactly what automatic_config binds."""
    failed = False
    client = populated()
    run_async_local(client.publish_data())
    run_async_local(client.publish_schedule_settings_ha(SN))
    captured = client._legacy_bindings()
    report = client.build_discovery()
    if report is None:
        print("ERROR: build_discovery returned None for a fully polled device")
        assert False, "test_hanchu_discovery_record_is_complete_and_agrees_with_automatic_config"
    if report.get("automatic") is not True:
        print(f"ERROR: the report's automatic flag is {report.get('automatic')}")
        failed = True
    records = validated_inverters(report)
    if len(records) != 1:
        print(f"ERROR: expected one inverter record, got {len(records)}")
        assert False, "test_hanchu_discovery_record_is_complete_and_agrees_with_automatic_config"
    record = records[0]
    if record.get("device_id") != "hanchu:{}".format(SN):
        print(f"ERROR: device_id {record.get('device_id')}")
        failed = True
    if record.get("hardware_ids", {}).get("serial") != SN:
        print(f"ERROR: hardware_ids {record.get('hardware_ids')}")
        failed = True
    if record.get("account_ids", {}).get("station") != "ST-9001":
        print(f"ERROR: account_ids {record.get('account_ids')}")
        failed = True
    if sorted(record.get("functions") or []) != ["battery", "solar"]:
        print(f"ERROR: functions {record.get('functions')}")
        failed = True
    ratings = record.get("ratings") or {}
    if ratings.get("soc_max") != 10.24:
        print(f"ERROR: soc_max rating {ratings.get('soc_max')}")
        failed = True
    # The record alone has to rebuild the INVERTER_DEF row, or the completeness test proves nothing.
    assert_definition_complete(record, INVERTER_DEF["HanchuCloud"]["write_and_poll_sleep"])
    assert_record_agrees(record, captured)
    assert_record_binds_nothing_extra(record, captured)
    assert not failed, "test_hanchu_discovery_record_is_complete_and_agrees_with_automatic_config"


def test_hanchu_discovery_returns_none_before_discovery():
    """refresh_discovery treats None as 'nothing to report, ask again next cycle'."""
    failed = False
    client = MockHanchu()
    if client.build_discovery() is not None:
        print("ERROR: build_discovery should be None with no devices discovered")
        failed = True
    # A device with no telemetry yet claims battery only, never solar - "solar" is claimed on
    # observed PV, not on a nameplate this API never gives.
    client.device_list = [SN]
    record = (client.build_discovery() or {}).get("inverters", [{}])[0]
    if record.get("functions") != ["battery"]:
        print(f"ERROR: functions before any PV was seen = {record.get('functions')}")
        failed = True
    assert not failed, "test_hanchu_discovery_returns_none_before_discovery"


def test_hanchu_discovery_record_names_a_known_model():
    """A devModel in HANCHU_MODELS is reported as info.model; an unknown one reports no name (batpred#5664)."""
    failed = False
    client = MockHanchu()
    client.device_list = [SN]
    record = (client.build_discovery() or {}).get("inverters", [{}])[0]
    if "info" in record:
        print(f"ERROR: no model has been seen, so no info should be reported: {record.get('info')}")
        failed = True
    client._apply_model(SN, 5)
    record = (client.build_discovery() or {}).get("inverters", [{}])[0]
    if (record.get("info") or {}).get("model") != "HESS-HY-S-6.0K":
        print(f"ERROR: devModel 5 should be reported as HESS-HY-S-6.0K: {record.get('info')}")
        failed = True
    if (record.get("ratings") or {}).get("inverter_limit") != 6000.0:
        print(f"ERROR: the record's inverter_limit should be the model's 6000 W: {record.get('ratings')}")
        failed = True
    client._apply_model(SN, 99)
    record = (client.build_discovery() or {}).get("inverters", [{}])[0]
    if "info" in record:
        print(f"ERROR: an unknown devModel should report no model name: {record.get('info')}")
        failed = True
    assert not failed, "test_hanchu_discovery_record_names_a_known_model"


def test_hanchu_discovery_record_reports_hybrid_from_the_ac_coupled_field():
    """hybrid is False when bypMeterSwitch says AC coupled (1), True when it is present with any other value, absent when not sent.

    The value is kept from the status poll, so a later poll that leaves the field out does not take the verdict back.
    Hanchu never writes inverter_hybrid itself: discovery sets it from the record.
    """
    failed = False
    cases = [
        ("AC-coupled", 1, False),
        ("AC-coupled as a string", "1", False),
        ("AC-coupled as a float", 1.0, False),
        ("present but empty", "", True),
        ("DC-coupled", 0, True),
        ("DC-coupled as a string", "0", True),
        ("not sent", None, "absent"),
    ]
    for label, value, expected in cases:
        client = MockHanchu(automatic=True)
        client.device_list = [SN]
        payload = dict(STATUS_SAMPLE)
        if value is not None:
            payload["bypMeterSwitch"] = value
        client._apply_status_payload(SN, payload)
        record = validated_inverters(client.build_discovery())[0]
        actual = record.get("hybrid", "absent")
        if actual != expected or (expected != "absent" and not isinstance(actual, bool)):
            print(f"ERROR: {label}: bypMeterSwitch {value!r} should give hybrid {expected!r}, got {actual!r}")
            failed = True
        # A later poll without the field keeps what was learnt
        client._apply_status_payload(SN, dict(STATUS_SAMPLE))
        again = client.build_discovery()["inverters"][0].get("hybrid", "absent")
        if again != expected:
            print(f"ERROR: {label}: a poll without bypMeterSwitch changed hybrid from {expected!r} to {again!r}")
            failed = True
        written = {}

        async def capture_external(entity_id, state, attributes=None, written=written):
            """Record a write to one of Predbat's own config entities."""
            written[entity_id] = state

        client.set_state_external = capture_external
        opt_in_only(client)
        run_async_local(client.automatic_config())
        if "switch.predbat_inverter_hybrid" in written:
            print(f"ERROR: {label}: Hanchu wrote inverter_hybrid, which is discovery's to set")
            failed = True
    assert not failed, "test_hanchu_discovery_record_reports_hybrid_from_the_ac_coupled_field"


# Automatic configuration through the discovery coordinator


def _fleet(serials=(SN, SN2), automatic=True, automatic_ignore_pv=False):
    """A MockHanchu holding serials, each fully polled."""
    client = MockHanchu(automatic=automatic, automatic_ignore_pv=automatic_ignore_pv)
    client.device_list = list(serials)
    for sn in serials:
        client._apply_status_payload(sn, STATUS_SAMPLE)
        client.device_energy[sn] = {total: 1.0 for total in COMPACT_SETTINGS}
    return client


def _site(serials=(SN, SN2), apps_yaml=None, setup=None, automatic_ignore_pv=False):
    """_fleet() on a real Coordinator after one cycle of run()'s two calls: (base, client, harness). setup(client) runs before it."""
    client = _fleet(serials, automatic_ignore_pv=automatic_ignore_pv)
    if setup:
        setup(client)
    base, harness = attach_coordinator(client, "hanchu", apps_yaml)
    client.file_discovery_report()
    run_async_local(client.configure_until_done())
    client.file_discovery_report()
    return base, client, harness


def _floors(*ceilings):
    """A setup giving each device in turn the discharge floor range 5 to its ceiling."""

    def setup(client):
        """Set the ranges."""
        for sn, ceiling in zip(client.device_list, ceilings):
            client.device_ranges[sn] = {HANCHU_KEY_DISCHARGE_SOC: (5, ceiling)}

    return setup


def _run_patches(client, serials=(SN, SN2), energy=None, live=True):
    """Patch the network calls run() makes: discovery of serials, the live poll (failing unless live) and the totals in energy[serial]."""
    energy = {sn: COMPACT_SETTINGS for sn in serials} if energy is None else energy

    async def fake_static():
        """Discover the devices."""
        client.device_list = list(serials)

    async def fake_power():
        """A live reading for each device, or nothing when the poll fails."""
        if live:
            for sn in client.device_list:
                client._apply_status_payload(sn, STATUS_SAMPLE)
        return live

    async def fake_energy():
        """The totals in energy, or nothing for a device not named there."""
        for sn, totals in energy.items():
            client.device_energy[sn] = {total: 1.0 for total in totals}
        return bool(energy)

    return patch.multiple(
        client,
        restore_state=AsyncMock(),
        ensure_token=AsyncMock(return_value=True),
        refresh_static=fake_static,
        refresh_config=AsyncMock(),
        refresh_power=fake_power,
        refresh_energy=fake_energy,
        publish_data=AsyncMock(),
        publish_schedule_settings_ha=AsyncMock(),
        get_schedule_settings_ha=AsyncMock(),
        _reconcile_control=AsyncMock(),
    )


def _poll(client, first=True, **patches):
    """One run() cycle that polls every tier again; returns what run() returned."""
    client._tier_refreshed.clear()
    with _run_patches(client, **patches):
        return run_async_local(client.run(0 if first else 60, first))


def test_hanchu_legacy_bindings():
    """The previous automatic configuration for two inverters: types, count, invert flags and lower-case serials in entity ids."""
    client = _fleet()
    legacy = client._legacy_bindings()
    assert legacy["inverter_type"] == ["HanchuCloud", "HanchuCloud"] and legacy["num_inverters"] == 2, legacy
    for flag in ("grid_power_invert", "battery_power_invert", "load_power_invert"):
        assert legacy[flag] == [False, False], (flag, legacy[flag])
    assert legacy["soc_percent"] == ["sensor.predbat_hanchu_hc240100001_soc", "sensor.predbat_hanchu_hc240100002_soc"], legacy["soc_percent"]
    assert legacy["reserve"] == [client._control_name("number", sn, "battery_schedule_reserve") for sn in (SN, SN2)], legacy["reserve"]
    assert MockHanchu()._legacy_bindings() == {}, "nothing with no inverter"


def test_hanchu_legacy_bindings_write_no_none():
    """Drift guard: the previous configuration never wrote None, so Hanchu needs no reset_settings."""
    for serials in ((SN,), (SN, SN2)):
        legacy = _fleet(serials)._legacy_bindings()
        assert legacy
        for setting, value in legacy.items():
            assert value is not None and None not in (value if isinstance(value, list) else [value]), (setting, value)


def test_hanchu_record_keeps_total_through_partial_poll():
    """A total an inverter has reported stays in its record when a later poll leaves the counters out."""
    client = _fleet()
    client.build_discovery()
    client.device_energy[SN] = {}
    record = validated_inverters(client.build_discovery())[0]
    for total in COMPACT_SETTINGS:
        assert record["entities"][total]["entity_id"] == client._sensor_name(SN, total), (total, record["entities"].get(total))


def test_hanchu_record_binds_a_total_only_when_every_inverter_reports_it():
    """A total one inverter has never reported is in no record, and both records bind it once it arrives."""
    client = _fleet()
    del client.device_energy[SN2]["load_today"]
    records = validated_inverters(client.build_discovery())
    assert not [record for record in records if "load_today" in record["entities"]], records
    client.device_energy[SN2]["load_today"] = 1.0
    records = validated_inverters(client.build_discovery())
    assert all("load_today" in record["entities"] for record in records), records


def test_hanchu_record_binds_its_own_reserve_limit():
    """Each record carries its own device's discharge floor ceiling, as the entity's value and the rating."""
    client = _fleet()
    _floors(45, 40)(client)
    records = validated_inverters(client.build_discovery())
    assert [record["entities"]["inverter_reserve_max"]["value"] for record in records] == [45, 40], records
    assert [record["ratings"]["inverter_reserve_max"] for record in records] == [45, 40], records


def test_hanchu_run_configures_through_discovery():
    """run() with automatic on configures args through the coordinator, making no set_arg call of its own."""
    client = MockHanchu(automatic=True)
    base, _ = attach_coordinator(client, "hanchu")
    client.set_arg = MagicMock()
    client.set_arg_auto = MagicMock()
    assert _poll(client) is True
    assert not client.set_arg.call_count and not client.set_arg_auto.call_count, (client.set_arg.call_args_list, client.set_arg_auto.call_args_list)
    assert base.args["inverter_type"] == ["HanchuCloud", "HanchuCloud"] and base.args["num_inverters"] == 2, base.args


def test_accept_hanchu_one_inverter():
    """Through the real Coordinator: args equal the previous configuration for one inverter and the checker is quiet."""
    base, client, harness = _site((SN,))
    lines = site_lines(client, harness)
    assert_matches_legacy(base, client)
    assert base.args["inverter_reserve_max"] == [45], base.args.get("inverter_reserve_max")
    assert checker_warnings(lines, "Hanchu") == [], lines
    assert "Hanchu: discovery configuration matches the previous automatic configuration" in lines, lines
    export_lines = [line for line in lines if "export_limit" in line]
    assert len(export_lines) == 1 and "as a list with one entry per inverter that adds up to the cap" in export_lines[0], lines


def test_accept_hanchu_two_inverters():
    """Two inverters configure as the previous automatic configuration did and the checker is quiet."""
    base, client, harness = _site()
    lines = site_lines(client, harness)
    assert_matches_legacy(base, client)
    assert checker_warnings(lines, "Hanchu") == [], lines


def test_accept_hanchu_apps_yaml_holds_old_config():
    """An apps.yaml holding the previous configuration names each serial, so discovery takes both slots over."""
    base, client, harness = _site(apps_yaml=_fleet()._legacy_bindings())
    lines = site_lines(client, harness)
    assert base.args["num_inverters"] == 2 and base.args["inverter_type"] == ["HanchuCloud", "HanchuCloud"], (base.args.get("num_inverters"), base.args.get("inverter_type"))
    assert len(base.args["load_today"]) == 2, base.args["load_today"]
    assert_matches_legacy(base, client)
    assert checker_warnings(lines, "Hanchu") == [], lines
    assert not [line for line in lines if "configured by hand" in line], lines


def test_accept_hanchu_manual_slot_kept():
    """A hand-written GivTCP slot stays slot 0 and the two inverters take slots 1 and 2."""
    base, client, harness = _site(apps_yaml={"num_inverters": 1, "inverter_type": ["GE"], "charge_rate": ["number.givtcp_charge_rate"]})
    lines = site_lines(client, harness)
    assert base.args["inverter_type"] == ["GE", "HanchuCloud", "HanchuCloud"] and base.args["num_inverters"] == 3, base.args
    assert_matches_legacy(base, client, offset=1)
    assert checker_warnings(lines, "Hanchu") == [], lines


def test_accept_hanchu_rating_falls_back_per_slot():
    """B reports no capacity: A's soc_max is bound, B keeps the user's apps.yaml value at its slot and is named."""

    def no_capacity_for_b(client):
        """B reports no capacity."""
        client.device_detail[SN2].pop("capacity_kwh")

    base, client, harness = _site(apps_yaml={"soc_max": [10, 12]}, setup=no_capacity_for_b)
    lines = site_lines(client, harness)
    assert base.args["soc_max"] == [client._sensor_name(SN, "battery_capacity"), 12], base.args.get("soc_max")
    expected = "Warn: Hanchu no battery capacity reported by {}, set soc_max in apps.yaml for it, as a list with one entry per inverter".format(SN2)
    assert lines.count(expected) == 1, lines
    assert checker_warnings(lines, "Hanchu") == [], lines


def test_accept_hanchu_record_wins_over_user_rating():
    """An apps.yaml soc_max is replaced by the inverter's own sensor, as the previous configuration did."""
    base, client, harness = _site((SN,), apps_yaml={"soc_max": [10]})
    lines = site_lines(client, harness)
    assert base.args["soc_max"] == [client._sensor_name(SN, "battery_capacity")], base.args.get("soc_max")
    assert checker_warnings(lines, "Hanchu") == [], lines


def test_accept_hanchu_ignore_pv():
    """automatic_ignore_pv leaves pv_power and pv_today as apps.yaml has them."""
    base, client, harness = _site(apps_yaml={"pv_today": ["sensor.my_pv"]}, automatic_ignore_pv=True)
    lines = site_lines(client, harness)
    assert base.args["pv_today"] == ["sensor.my_pv"] and "pv_power" not in base.args, (base.args.get("pv_today"), base.args.get("pv_power"))
    assert checker_warnings(lines, "Hanchu") == [], lines


def test_accept_hanchu_reserve_limit():
    """Each inverter gets the lower of its own limit and the user's value, with a quiet checker."""
    for serials, apps_yaml, ceilings, expected in (
        ((SN,), {"inverter_reserve_max": 98}, (45,), [45]),
        ((SN,), {"inverter_reserve_max": 30}, (45,), [30]),
        ((SN, SN2), None, (45, 40), [45, 40]),
    ):
        base, client, harness = _site(serials, apps_yaml=apps_yaml, setup=_floors(*ceilings))
        lines = site_lines(client, harness)
        assert base.args["inverter_reserve_max"] == expected, (apps_yaml, base.args.get("inverter_reserve_max"))
        assert checker_warnings(lines, "Hanchu") == [], lines


def test_accept_hanchu_beside_hand_configured():
    """A hand-written GivTCP slot keeps the user's reserve maximum and the Hanchu gets its own limit."""
    apps_yaml = {"num_inverters": 1, "inverter_type": ["GE"], "charge_rate": ["number.givtcp_charge_rate"], "inverter_reserve_max": 98}
    base, client, harness = _site((SN,), apps_yaml=apps_yaml)
    lines = site_lines(client, harness)
    assert base.args["inverter_reserve_max"] == [98, 45], base.args.get("inverter_reserve_max")
    assert checker_warnings(lines, "Hanchu") == [], lines


def test_accept_hanchu_user_total_is_whole():
    """A total apps.yaml names is the user's for the whole site: no inverter's counter is added to it."""
    base, client, harness = _site(apps_yaml={"import_today": ["sensor.meter"]})
    lines = site_lines(client, harness)
    assert base.args["import_today"] == ["sensor.meter"], base.args["import_today"]
    assert base.args["load_today"] == [client._sensor_name(sn, "load_today") for sn in (SN, SN2)], base.args["load_today"]
    assert lines.count("Info: Hanchu: import_today keeps your apps.yaml value, as the previous automatic configuration did") == 1, lines
    assert checker_warnings(lines, "Hanchu") == [] and not [line for line in lines if "not every inverter reports" in line], lines


def _restart(first_poll):
    """Configure two inverters, then restart: a new client on the same Coordinator whose first poll is first_poll (_run_patches keywords).

    The totals must be untouched by that cycle and, after a complete poll, bound for both inverters with the checker quiet.
    """
    base = MockBase()
    harness = CoordinatorHarness(base)
    base.args_from_apps_yaml = {}
    base.apps_yaml_override_warned = set()

    def new_client():
        """A new component on the same Coordinator."""
        client = MockHanchu(automatic=True)
        client.base = base
        client.component_name = "hanchu"
        harness.register("hanchu", client)
        return client

    assert _poll(new_client()) is True
    before = {total: copy.deepcopy(base.args.get(total)) for total in COMPACT_SETTINGS}
    assert all(len(value or []) == 2 for value in before.values()), before

    writes = []
    real_set_arg = base.set_arg

    def set_arg(key, value, index=None):
        """Record the write, then make it."""
        writes.append((key, copy.deepcopy(value)))
        real_set_arg(key, value, index=index)

    base.set_arg = set_arg
    client = new_client()
    _poll(client, **first_poll)
    assert {total: base.args.get(total) for total in COMPACT_SETTINGS} == before, ({total: base.args.get(total) for total in COMPACT_SETTINGS}, before)

    assert _poll(client, first=not client.automatic_config_done) is True
    for total in COMPACT_SETTINGS:
        assert base.args.get(total) == [client._sensor_name(sn, total) for sn in (SN, SN2)], (total, base.args.get(total))
    assert not [write for write in writes if write[0] in COMPACT_SETTINGS and write[1] is None], writes
    assert checker_warnings(client.log_messages + harness.log_lines, "Hanchu") == [], client.log_messages + harness.log_lines


def test_accept_hanchu_restart_with_a_failed_first_poll():
    """The first poll after a restart returns nothing, and no energy total is lost."""
    _restart({"live": False, "energy": {}})


def test_accept_hanchu_restart_missing_a_total():
    """One inverter leaves load_today out of the first poll after a restart, and it stays bound."""
    _restart({"energy": {SN: COMPACT_SETTINGS, SN2: tuple(total for total in COMPACT_SETTINGS if total != "load_today")}})


def test_hanchu_checker_warns_on_reserve_limit():
    """A reserve maximum above what the inverter can hold, or missing, is one Warn naming it."""
    for value in ([98], None):
        base, client, _ = _site((SN,))
        base.args["inverter_reserve_max"] = value
        warnings = client.check_automatic_config([])
        assert len(warnings) == 1 and warnings[0].startswith("Warn: Hanchu: discovery") and "inverter_reserve_max[0]" in warnings[0], (value, warnings)


def run_hanchu_publish_tests(my_predbat):
    """Run all Hanchu publish, automatic_config and discovery tests."""
    failed = False
    for name, fn in [
        ("publish_data", test_hanchu_publish_data_emits_the_sensors_automatic_config_binds),
        ("ratings_conditional", test_hanchu_ratings_are_published_only_when_derivable),
        ("device_slots", test_hanchu_device_slots_are_published_as_readable_times),
        ("control_ranges", test_hanchu_schedule_controls_advertise_the_narrow_soc_ranges),
        ("automatic_config", test_hanchu_automatic_config_binds_the_expected_args),
        ("reserve_max", test_hanchu_automatic_config_caps_the_reserve_at_the_device_floor),
        ("ignore_pv", test_hanchu_automatic_ignore_pv_skips_the_pv_args),
        ("energy_user_wins", test_hanchu_energy_args_keep_the_users_own_sensors),
        ("energy_all_or_nothing", test_hanchu_energy_args_need_every_device_to_report),
        ("capabilities", test_hanchu_capabilities_match_the_inverter_def_row),
        ("discovery_record", test_hanchu_discovery_record_is_complete_and_agrees_with_automatic_config),
        ("discovery_none", test_hanchu_discovery_returns_none_before_discovery),
        ("discovery_model", test_hanchu_discovery_record_names_a_known_model),
        ("discovery_hybrid", test_hanchu_discovery_record_reports_hybrid_from_the_ac_coupled_field),
        ("hanchu_legacy_bindings", test_hanchu_legacy_bindings),
        ("hanchu_legacy_bindings_write_no_none", test_hanchu_legacy_bindings_write_no_none),
        ("hanchu_record_keeps_total_through_partial_poll", test_hanchu_record_keeps_total_through_partial_poll),
        ("hanchu_record_binds_a_total_only_when_every_inverter_reports_it", test_hanchu_record_binds_a_total_only_when_every_inverter_reports_it),
        ("hanchu_record_binds_its_own_reserve_limit", test_hanchu_record_binds_its_own_reserve_limit),
        ("hanchu_run_configures_through_discovery", test_hanchu_run_configures_through_discovery),
        ("accept_hanchu_one_inverter", test_accept_hanchu_one_inverter),
        ("accept_hanchu_two_inverters", test_accept_hanchu_two_inverters),
        ("accept_hanchu_apps_yaml_holds_old_config", test_accept_hanchu_apps_yaml_holds_old_config),
        ("accept_hanchu_manual_slot_kept", test_accept_hanchu_manual_slot_kept),
        ("accept_hanchu_rating_falls_back_per_slot", test_accept_hanchu_rating_falls_back_per_slot),
        ("accept_hanchu_record_wins_over_user_rating", test_accept_hanchu_record_wins_over_user_rating),
        ("accept_hanchu_ignore_pv", test_accept_hanchu_ignore_pv),
        ("accept_hanchu_reserve_limit", test_accept_hanchu_reserve_limit),
        ("accept_hanchu_beside_hand_configured", test_accept_hanchu_beside_hand_configured),
        ("accept_hanchu_user_total_is_whole", test_accept_hanchu_user_total_is_whole),
        ("accept_hanchu_restart_with_a_failed_first_poll", test_accept_hanchu_restart_with_a_failed_first_poll),
        ("accept_hanchu_restart_missing_a_total", test_accept_hanchu_restart_missing_a_total),
        ("hanchu_checker_warns_on_reserve_limit", test_hanchu_checker_warns_on_reserve_limit),
    ]:
        try:
            if fn():
                print(f"  FAILED: hanchu_publish.{name}")
                failed = True
        except Exception as e:
            print(f"  EXCEPTION in hanchu_publish.{name}: {e}")
            import traceback

            traceback.print_exc()
            failed = True
    return failed
