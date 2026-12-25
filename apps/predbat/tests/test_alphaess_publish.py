# -----------------------------------------------------------------------------
# Predbat Home Battery System
# Copyright Trefor Southwell 2026 - All Rights Reserved
# This application maybe used for personal use only and not for commercial use
# -----------------------------------------------------------------------------
# Test AlphaESS publishing and configuration through discovery
# -----------------------------------------------------------------------------

"""Tests for AlphaESS sensor publishing, configuration through discovery and hybrid detection."""

import predbat  # noqa: F401  (import first - avoids circular import: config.py does `from predbat import THIS_VERSION`)
import copy
import types
from unittest.mock import AsyncMock, MagicMock, patch
from mock_base import CoordinatorHarness, MockBase
from userinterface import UserInterface
from tests.discovery_config_helpers import apply_legacy, assert_matches_legacy, attach_coordinator, checker_warnings, opt_in_only, site_lines
from alphaess_const import ALPHAESS_CACHE_STATIC
from tests.discovery_contract import validated_inverters
from tests.test_alphaess_api import MockAlphaESS, ESS_LIST_SAMPLE
from tests.test_infra import run_async as run_async_local


def _ready_client(automatic=True, ignore_pv=False):
    """Build a client with two discovered inverters and a full set of readings."""
    client = MockAlphaESS(automatic=automatic)
    client.automatic_ignore_pv = ignore_pv
    client.device_detail = {entry["sysSn"]: entry for entry in ESS_LIST_SAMPLE}
    client.device_list = [entry["sysSn"] for entry in ESS_LIST_SAMPLE]
    for sn in client.device_list:
        client.device_values[sn] = {"soc": 56.0, "battery_power": 1264.0, "grid_power": -11.0, "pv_power": 0.0, "load_power": 1275.0, "ev_power": 0.0}
        client.device_energy[sn] = {"import_today": 14.41, "export_today": 0.42, "pv_today": 10.6, "load_today": 19.49, "battery_charge_today": 12.2, "battery_discharge_today": 7.1, "grid_charge_today": 9.1}
    return client


def test_alphaess_publishes_every_monitoring_sensor():
    """Power, energy and ratings sensors all reach the dashboard under the expected names."""
    failed = False
    client = _ready_client()
    run_async_local(client.publish_data())
    sn = "AL70110230306xx".lower()
    for leaf in ("soc", "battery_power", "grid_power", "pv_power", "load_power", "import_today", "export_today", "pv_today", "load_today", "battery_capacity", "inverter_limit", "battery_rate_max"):
        entity = f"sensor.predbat_alphaess_{sn}_{leaf}"
        if entity not in client.published:
            print(f"ERROR: {entity} not published")
            failed = True
    energy = client.published.get(f"sensor.predbat_alphaess_{sn}_load_today", {})
    # Daily counters reset at midnight; the recorder needs these to keep them.
    if energy.get("attributes", {}).get("device_class") != "energy":
        print(f"ERROR: load_today device_class {energy.get('attributes')}")
        failed = True
    assert not failed, "test_alphaess_publishes_every_monitoring_sensor"


def test_alphaess_publish_data_tolerates_the_demoted_serial_shape():
    """A serial on the history fallback reports soc, pv_power, load_power, grid_power and
    a DERIVED battery_power (the history endpoint has no pbat field, so _apply_history_
    payload computes it from the power balance) - but genuinely has no ev_power at all,
    since the history endpoint carries no EV-charger field and the code deliberately omits
    it rather than fabricating a zero.

    This synthesises a values dict missing BOTH leaves (not just ev_power) to prove the
    generic mechanism - publish_data must use ``if leaf in values`` rather than direct
    indexing for any leaf that could be absent, or a demoted serial raises KeyError and
    kills the poll loop for every serial behind it - not merely that battery_power is
    absent in the real production shape, which it no longer is.
    """
    failed = False
    client = _ready_client()
    sn = client.device_list[0]
    client.device_values[sn] = {"soc": 61.0, "pv_power": 120.0, "load_power": 800.0, "grid_power": -50.0}
    try:
        run_async_local(client.publish_data())
    except Exception as e:
        print(f"ERROR: publish_data raised on the demoted-serial shape: {e}")
        failed = True
    sn_lower = sn.lower()
    for leaf in ("soc", "pv_power", "load_power", "grid_power"):
        entity = f"sensor.predbat_alphaess_{sn_lower}_{leaf}"
        if entity not in client.published:
            print(f"ERROR: {entity} not published from the demoted shape")
            failed = True
    for leaf in ("battery_power", "ev_power"):
        entity = f"sensor.predbat_alphaess_{sn_lower}_{leaf}"
        if entity in client.published:
            print(f"ERROR: {entity} should not be published - the demoted shape has no {leaf}")
            failed = True
    assert not failed, "test_alphaess_publish_data_tolerates_the_demoted_serial_shape"


def test_alphaess_legacy_bindings_force_the_invert_flags_off():
    """base.args is shared and NOT namespaced per inverter type.

    A Teslemetry or Fox install that legitimately inverts its own grid sensor leaves the
    flag set for every index; an AlphaESS inverter that never claims it inherits the flip,
    the already-correct sensor is negated a second time, and an export reads as an import.
    """
    failed = False
    client = _ready_client()
    client.base.args["grid_power_invert"] = True
    client.base.args["battery_power_invert"] = True
    apply_legacy(client)
    for flag in ("grid_power_invert", "battery_power_invert", "load_power_invert"):
        value = client.base.args.get(flag)
        if value != [False, False]:
            print(f"ERROR: {flag} = {value} should be [False, False]")
            failed = True
    assert not failed, "test_alphaess_legacy_bindings_force_the_invert_flags_off"


def test_alphaess_legacy_bindings_map_the_expected_args():
    """Every arg Predbat needs is bound, and inverter_type/num_inverters are set."""
    failed = False
    client = _ready_client()
    apply_legacy(client)
    args = client.base.args
    if args.get("inverter_type") != ["AlphaESSCloud", "AlphaESSCloud"]:
        print(f"ERROR: inverter_type {args.get('inverter_type')}")
        failed = True
    if args.get("num_inverters") != 2:
        print(f"ERROR: num_inverters {args.get('num_inverters')}")
        failed = True
    for arg in ("soc_percent", "battery_power", "grid_power", "load_power", "pv_power", "soc_max", "inverter_limit", "battery_rate_max", "load_today", "import_today", "export_today", "pv_today"):
        if arg not in args:
            print(f"ERROR: arg {arg} not mapped")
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
        if arg not in args:
            print(f"ERROR: control arg {arg} not mapped")
            failed = True
    assert not failed, "test_alphaess_legacy_bindings_map_the_expected_args"


def test_alphaess_export_limit_is_not_guessed():
    """poinv is the inverter rating, not the site's grid-connection limit.

    A G98/G99-capped site can sit far below it, and unlike battery_rate_max nothing
    measures and reports the error back, so guessing here would over-export silently.
    """
    failed = False
    client = _ready_client()
    apply_legacy(client)
    if "export_limit" in client.base.args:
        print("ERROR: export_limit should not be auto-mapped")
        failed = True
    if not any("export_limit" in message for message in client.log_messages):
        print(f"ERROR: no export_limit warning, got {client.log_messages}")
        failed = True
    assert not failed, "test_alphaess_export_limit_is_not_guessed"


def test_alphaess_battery_min_soc_is_not_mapped():
    """batUseCap is a field Predbat WRITES; reading it back as the floor would be circular."""
    failed = False
    client = _ready_client()
    apply_legacy(client)
    if "battery_min_soc" in client.base.args:
        print("ERROR: battery_min_soc must not be mapped from batUseCap")
        failed = True
    assert not failed, "test_alphaess_battery_min_soc_is_not_mapped"


def _hybrid_by_serial(client):
    """Each record's hybrid value by serial, or the string "absent" where the record leaves it out."""
    return {record["hardware_ids"]["serial"]: record.get("hybrid", "absent") for record in client.build_discovery()["inverters"]}


def test_alphaess_record_reports_hybrid_only_on_agreeing_evidence():
    """Each record's hybrid is not detect_ac_coupled(): False only when both signals agree on AC coupling.

    The two errors are NOT symmetric. hybrid=False on a real hybrid stops PV counting against
    inverter_limit, so Predbat plans past what the inverter passes and the surplus is clipped
    with targets silently missed. hybrid=True on an AC-coupled system merely under-uses the
    battery. So the record says False only when both signals agree, and says nothing when they
    disagree. AlphaESS no longer writes inverter_hybrid itself - discovery sets it from the
    records - so opting in must leave the switch alone in every case.
    """
    failed = False
    entity = "switch.predbat_inverter_hybrid"

    # Both signals agree on AC coupling: ppvDetail all null AND popv 0 while epv > 0.
    ac = _ready_client()
    for sn in ac.device_list:
        ac.device_detail[sn] = dict(ac.device_detail[sn], popv=0.0)
        ac.device_values[sn]["ppv_detail_all_null"] = True
        ac.device_energy[sn]["pv_today"] = 6.2
    if set(_hybrid_by_serial(ac).values()) != {False}:
        print(f"ERROR: agreeing AC evidence should report hybrid False on every record: {_hybrid_by_serial(ac)}")
        failed = True

    # A hybrid AT NIGHT reports ZEROS, not nulls. It must never be misread as AC-coupled.
    night = _ready_client()
    for sn in night.device_list:
        night.device_values[sn]["ppv_detail_all_null"] = False
        night.device_energy[sn]["pv_today"] = 0.0
    if set(_hybrid_by_serial(night).values()) != {True}:
        print(f"ERROR: a hybrid at night reports DC strings, so hybrid True: {_hybrid_by_serial(night)}")
        failed = True

    # Signals disagree: undecided, so the record says nothing either way.
    mixed = _ready_client()
    for sn in mixed.device_list:
        mixed.device_values[sn]["ppv_detail_all_null"] = True
        mixed.device_detail[sn] = dict(mixed.device_detail[sn], popv=9.0)
    if set(_hybrid_by_serial(mixed).values()) != {"absent"}:
        print(f"ERROR: disagreeing signals must leave hybrid out: {_hybrid_by_serial(mixed)}")
        failed = True

    # No telemetry yet (ppv_detail_all_null unknown): undecided too.
    unread = _ready_client()
    if set(_hybrid_by_serial(unread).values()) != {"absent"}:
        print(f"ERROR: with no string telemetry the record must leave hybrid out: {_hybrid_by_serial(unread)}")
        failed = True

    # One system each way: each record states its own verdict.
    fleet = _ready_client()
    first, second = fleet.device_list
    fleet.device_detail[first] = dict(fleet.device_detail[first], popv=0.0)
    fleet.device_values[first]["ppv_detail_all_null"] = True
    fleet.device_values[second]["ppv_detail_all_null"] = False
    if _hybrid_by_serial(fleet) != {first: False, second: True}:
        print(f"ERROR: each record reports its own system's verdict: {_hybrid_by_serial(fleet)}")
        failed = True

    for label, client in (("AC-coupled", ac), ("night", night), ("mixed", mixed), ("unread", unread), ("fleet", fleet)):
        run_async_local(client._after_opt_in())
        if entity in client.external_state:
            print(f"ERROR: {label}: _after_opt_in() wrote {entity}, which is discovery's to set: {client.external_state}")
            failed = True

    # Undecided: the advice to set the switch by hand on an AC-coupled retrofit is still given.
    if not any("inverter_hybrid" in message and "by hand" in message for message in mixed.log_messages):
        print(f"ERROR: no advisory log on an undecided verdict, got {mixed.log_messages}")
        failed = True
    # Never a claim that the switch is left alone: another system's record may decide it.
    for label, client in (("mixed", mixed), ("unread", unread)):
        if any("current value" in message for message in client.log_messages):
            print(f"ERROR: {label}: the log must not claim the switch is left at its current value: {client.log_messages}")
            failed = True

    # One decided and one undecided system: the undecided one is named, with no by-hand advice, since the other decides.
    partial = _ready_client()
    decided, pending = partial.device_list
    partial.device_values[decided]["ppv_detail_all_null"] = False
    partial.device_values[pending]["ppv_detail_all_null"] = True
    partial.device_detail[pending] = dict(partial.device_detail[pending], popv=9.0)
    run_async_local(partial.log_undecided_hybrid())
    undecided_lines = [message for message in partial.log_messages if "could not yet tell hybrid" in message]
    if len(undecided_lines) != 1 or pending not in undecided_lines[0] or decided in undecided_lines[0] or "by hand" in undecided_lines[0]:
        print(f"ERROR: a partly decided fleet should name only {pending}, without by-hand advice: {partial.log_messages}")
        failed = True
    assert not failed, "test_alphaess_record_reports_hybrid_only_on_agreeing_evidence"


def test_alphaess_record_holds_a_decided_hybrid_verdict():
    """Once decided, the record's hybrid survives readings that are undecided again, so the report is not re-filed.

    A live payload without ppvDetail, pv_today back at zero after midnight and a poll on the history
    path all leave detect_ac_coupled() undecided. Without the hold an AC-coupled system would read as
    a hybrid on the first (turning inverter_hybrid on until the next full payload) and drop its verdict
    on the second, re-filing the report and undoing a user's manual change twice a day.
    """
    failed = False
    ac_strings = {"soc": 50, "ppvDetail": {"ppv1": None, "ppv2": None, "ppv3": None, "ppv4": None}}
    dc_strings = {"soc": 50, "ppvDetail": {"ppv1": 0.0, "ppv2": 0.0, "ppv3": None, "ppv4": None}}

    client = _ready_client()
    first, second = client.device_list
    reports = []
    client.report_discovery = reports.append
    client.device_detail[first] = dict(client.device_detail[first], popv=0.0)
    client.device_detail[second] = dict(client.device_detail[second], popv=9.0)
    client._apply_live_payload(first, dict(ac_strings))
    # The second system never decides: strings null but a PV nameplate, so the two signals disagree
    client._apply_live_payload(second, dict(ac_strings))
    client.refresh_discovery()
    if _hybrid_by_serial(client) != {first: False, second: "absent"}:
        print(f"ERROR: expected the AC-coupled system decided and the other undecided, got {_hybrid_by_serial(client)}")
        failed = True

    steps = (
        ("a live payload without ppvDetail", lambda sn: client._apply_live_payload(sn, {"soc": 50})),
        ("pv_today reset to zero at midnight", lambda sn: (client._apply_live_payload(sn, dict(ac_strings)), client.device_energy[sn].update(pv_today=0.0))),
        ("a poll on the history path", lambda sn: client._apply_history_payload(sn, [{"cbat": 50}])),
    )
    for label, step in steps:
        for sn in (first, second):
            step(sn)
        if client.detect_ac_coupled(first) is not None:
            print(f"ERROR: {label}: the fixture must leave detect_ac_coupled() undecided, got {client.detect_ac_coupled(first)}")
            failed = True
        client.refresh_discovery()
        if _hybrid_by_serial(client) != {first: False, second: "absent"}:
            print(f"ERROR: {label}: the held verdict changed: {_hybrid_by_serial(client)}")
            failed = True
    if len(reports) != 1:
        print(f"ERROR: the report must be filed once and never re-filed across undecided readings, got {len(reports)} filings")
        failed = True

    # A decided reading still replaces the held one: DC strings seen later make it a hybrid
    client._apply_live_payload(first, dict(dc_strings))
    if _hybrid_by_serial(client)[first] is not True:
        print(f"ERROR: a later decided reading should replace the held verdict, got {_hybrid_by_serial(client)}")
        failed = True
    assert not failed, "test_alphaess_record_holds_a_decided_hybrid_verdict"


def test_alphaess_args_only_mapped_when_every_inverter_reports_them():
    """An arg pointing at a sensor that never appears is worse than an absent arg the
    user can fill in themselves. Opting in warns about the total, naming the inverter."""
    failed = False
    client = _ready_client()
    # One inverter is missing its load counter entirely.
    del client.device_energy["AL70110230302xx"]["load_today"]
    if "load_today" in client._legacy_bindings():
        print("ERROR: load_today mapped despite one inverter not reporting it")
        failed = True
    opt_in_only(client)
    run_async_local(client.configure_until_done())
    client.file_discovery_report()
    if not any("load_today" in message and "AL70110230302xx" in message for message in client.log_messages):
        print(f"ERROR: no warning naming load_today, got {client.log_messages}")
        failed = True
    assert not failed, "test_alphaess_args_only_mapped_when_every_inverter_reports_them"


def test_alphaess_ev_charger_detected_from_pev_detail():
    """A non-null ev*Power is the API's DOCUMENTED signal that a charger is fitted.

    pev itself reads 0 whether or not one exists, so only pevDetail discriminates. The
    verdict is sticky: pevDetail can legitimately be absent from a later response, and
    losing it would unmap car_charging_energy mid-session.
    """
    failed = False
    client = MockAlphaESS()
    client.device_list = ["AL70"]

    fitted = {"soc": 50.0, "pev": 0, "pevDetail": {"ev1Power": 0.0, "ev2Power": None, "ev3Power": None, "ev4Power": None}}
    client._apply_live_payload("AL70", fitted)
    if client._ev_present.get("AL70") is not True:
        print(f"ERROR: a non-null ev1Power should mean fitted, got {client._ev_present}")
        failed = True

    absent = MockAlphaESS()
    absent.device_list = ["AL70"]
    absent._apply_live_payload("AL70", {"soc": 50.0, "pev": 0, "pevDetail": {"ev1Power": None, "ev2Power": None, "ev3Power": None, "ev4Power": None}})
    if absent._ev_present.get("AL70") is not False:
        print(f"ERROR: all-null pevDetail should mean no charger, got {absent._ev_present}")
        failed = True

    # A later response with no pevDetail at all must not revoke a positive verdict.
    client._apply_live_payload("AL70", {"soc": 51.0, "pev": 0})
    if client._ev_present.get("AL70") is not True:
        print(f"ERROR: an absent pevDetail revoked the verdict: {client._ev_present}")
        failed = True

    # No pevDetail and no prior verdict leaves it UNKNOWN, not False.
    unknown = MockAlphaESS()
    unknown.device_list = ["AL70"]
    unknown._apply_live_payload("AL70", {"soc": 50.0, "pev": 0})
    if "AL70" in unknown._ev_present:
        print(f"ERROR: an absent pevDetail invented a verdict: {unknown._ev_present}")
        failed = True
    assert not failed, "test_alphaess_ev_charger_detected_from_pev_detail"


def _discovery_cycle(client):
    """The discovery calls of one run() cycle, in its order."""
    client.file_discovery_report()
    run_async_local(client.configure_until_done())
    client._update_chargers()


def _configure_through_discovery(client):
    """Put client on a MockBase with a real Coordinator and run one discovery cycle."""
    attach_coordinator(client, "alphaess")
    _discovery_cycle(client)


def test_alphaess_car_charging_energy_mapped_only_for_serials_with_a_charger():
    """On a system with no charger eChargingPile reads a permanent 0.0, which is
    indistinguishable from a charger that is simply never used - so the arg must not be
    mapped for it. Multiple charger-equipped serials map as a LIST, which
    minute_data_import_export sums."""
    failed = False
    client = _ready_client()
    for sn in client.device_list:
        client.device_energy[sn]["ev_energy_today"] = 4.2
    # Only the first inverter actually has a charger.
    client._ev_present = {client.device_list[0]: True, client.device_list[1]: False}
    _configure_through_discovery(client)
    mapped = client.base.args.get("car_charging_energy")
    expected = [f"sensor.predbat_alphaess_{client.device_list[0].lower()}_ev_energy_today"]
    if mapped != expected:
        print(f"ERROR: car_charging_energy {mapped} != {expected}")
        failed = True

    # Both charger-equipped -> both mapped, in device order.
    both = _ready_client()
    for sn in both.device_list:
        both.device_energy[sn]["ev_energy_today"] = 4.2
        both._ev_present[sn] = True
    _configure_through_discovery(both)
    mapped = both.base.args.get("car_charging_energy")
    if not isinstance(mapped, list) or len(mapped) != 2:
        print(f"ERROR: two chargers should map a two-entry list, got {mapped}")
        failed = True
    assert not failed, "test_alphaess_car_charging_energy_mapped_only_for_serials_with_a_charger"


def test_alphaess_car_charging_energy_unmapped_without_a_charger():
    """No charger anywhere means the arg stays unset - the same 'never point at a sensor
    that will not appear' rule the energy args already follow."""
    failed = False
    client = _ready_client()
    for sn in client.device_list:
        client._ev_present[sn] = False
        client.device_energy[sn]["ev_energy_today"] = 0.0
    _configure_through_discovery(client)
    if "car_charging_energy" in client.base.args:
        print(f"ERROR: car_charging_energy mapped with no charger: {client.base.args.get('car_charging_energy')}")
        failed = True
    if not any("no EV charger" in message for message in client.log_messages):
        print(f"ERROR: no explanatory log, got {client.log_messages}")
        failed = True
    assert not failed, "test_alphaess_car_charging_energy_unmapped_without_a_charger"


def test_alphaess_car_charging_power_mapped_for_serials_with_a_charger():
    """The live EV power sensor follows the same charger detection as the energy one.

    car_charging_power is display-only - it drives the web power flow diagram and the
    predbat.car_charging_power sensor - so it must cover exactly the serials that actually
    have a charger, never the permanent zero a charger-less system reports."""
    failed = False
    client = _ready_client()
    for sn in client.device_list:
        client.device_energy[sn]["ev_energy_today"] = 4.2
    client._ev_present = {client.device_list[0]: True, client.device_list[1]: False}
    _configure_through_discovery(client)
    mapped = client.base.args.get("car_charging_power")
    expected = [f"sensor.predbat_alphaess_{client.device_list[0].lower()}_ev_power"]
    if mapped != expected:
        print(f"ERROR: car_charging_power {mapped} != {expected}")
        failed = True

    no_charger = _ready_client()
    for sn in no_charger.device_list:
        no_charger._ev_present[sn] = False
        no_charger.device_energy[sn]["ev_energy_today"] = 0.0
    _configure_through_discovery(no_charger)
    if "car_charging_power" in no_charger.base.args:
        print(f"ERROR: car_charging_power mapped with no charger: {no_charger.base.args.get('car_charging_power')}")
        failed = True
    assert not failed, "test_alphaess_car_charging_power_mapped_for_serials_with_a_charger"


def test_alphaess_ev_sensors_are_published():
    """ev_power (W) and ev_energy_today (kWh) both reach the dashboard."""
    failed = False
    client = _ready_client()
    for sn in client.device_list:
        client.device_energy[sn]["ev_energy_today"] = 4.2
    run_async_local(client.publish_data())
    sn = client.device_list[0].lower()
    power = client.published.get(f"sensor.predbat_alphaess_{sn}_ev_power", {})
    energy = client.published.get(f"sensor.predbat_alphaess_{sn}_ev_energy_today", {})
    if power.get("attributes", {}).get("unit_of_measurement") != "W":
        print(f"ERROR: ev_power attributes {power.get('attributes')}")
        failed = True
    if energy.get("attributes", {}).get("device_class") != "energy" or energy.get("state") != 4.2:
        print(f"ERROR: ev_energy_today {energy}")
        failed = True
    assert not failed, "test_alphaess_ev_sensors_are_published"


# Automatic configuration through the discovery coordinator

SN_A, SN_B = (entry["sysSn"] for entry in ESS_LIST_SAMPLE)
TOTALS = ("load_today", "import_today", "export_today", "pv_today")
UNBOUND = (True, "Unbound the system from this AppID")


def test_alphaess_legacy_bindings():
    """The previous automatic configuration for two inverters: types, count, entity ids and no car settings."""
    client = _ready_client()
    for sn in client.device_list:
        client._ev_present[sn] = True
        client.device_energy[sn]["ev_energy_today"] = 4.2
    legacy = client._legacy_bindings()
    assert legacy["inverter_type"] == ["AlphaESSCloud", "AlphaESSCloud"] and legacy["num_inverters"] == 2, legacy
    assert legacy["soc_percent"] == [client._sensor_name(sn, "soc") for sn in (SN_A, SN_B)], legacy["soc_percent"]
    assert legacy["reserve"] == [client._control_name("number", sn, "battery_schedule_reserve") for sn in (SN_A, SN_B)], legacy["reserve"]
    # They come from the chargers' own records
    assert "car_charging_energy" not in legacy and "car_charging_power" not in legacy, sorted(legacy)
    assert MockAlphaESS()._legacy_bindings() == {}, "nothing with no inverter"
    return False


def test_alphaess_legacy_bindings_write_no_none():
    """Drift guard: the previous configuration never wrote None, so AlphaESS needs no reset_settings."""
    for serials in ((SN_A,), (SN_A, SN_B)):
        client = _ready_client()
        client.device_list = list(serials)
        legacy = client._legacy_bindings()
        assert legacy
        for setting, value in legacy.items():
            assert value is not None and None not in (value if isinstance(value, list) else [value]), (setting, value)
    return False


def test_alphaess_record_keeps_total_through_partial_poll():
    """A total an inverter has reported stays in its record when a later poll leaves the counters out."""
    client = _ready_client()
    client.build_discovery()
    client.device_energy[SN_A] = {}
    record = validated_inverters(client.build_discovery())[0]
    assert record["entities"]["load_today"]["entity_id"] == client._sensor_name(SN_A, "load_today"), record["entities"].get("load_today")
    return False


def _run_patches(client, serials=(SN_A, SN_B), energy=None, live=True):
    """Patch the network calls run() makes: discovery of serials, the live poll (failing unless live) and the totals in energy[serial]."""
    energy = {sn: TOTALS for sn in serials} if energy is None else energy

    async def fake_dev_list():
        """Discover the systems."""
        client.device_list = list(serials)
        client.device_detail = {entry["sysSn"]: entry for entry in ESS_LIST_SAMPLE if entry["sysSn"] in serials}
        return client.device_list

    async def fake_power():
        """A SoC reading for each system, or nothing when the poll fails."""
        if live:
            for sn in client.device_list:
                client.device_values[sn] = {"soc": 55.0}
        return live

    async def fake_energy(sn):
        """The totals in energy, or nothing for a system not named there."""
        if sn not in energy:
            return False
        client.device_energy[sn] = {total: 1.0 for total in energy[sn]}
        return True

    return patch.multiple(
        client,
        restore_state=AsyncMock(),
        get_device_list=fake_dev_list,
        refresh_config=AsyncMock(),
        refresh_power=fake_power,
        fetch_device_energy=fake_energy,
        publish_data=AsyncMock(),
        publish_schedule_settings_ha=AsyncMock(),
        get_schedule_settings_ha=AsyncMock(),
        _reconcile_control=AsyncMock(),
    )


def _poll(client, first=True, **patches):
    """One run() cycle that polls the energy counters again; returns what run() returned."""
    client._tier_refreshed.pop("energy", None)
    with _run_patches(client, **patches):
        return run_async_local(client.run(0 if first else 60, first))


def test_alphaess_run_does_not_opt_in_before_live_poll():
    """A first cycle whose live poll fails defers without opting in; a later good one opts in."""
    client = MockAlphaESS(automatic=True)
    opt_ins, _ = opt_in_only(client)
    assert _poll(client, live=False) is False
    assert opt_ins == [], opt_ins
    assert _poll(client) is True
    assert len(opt_ins) == 1, opt_ins
    return False


def test_alphaess_run_configures_through_discovery():
    """run() with automatic on configures args through the coordinator, making no set_arg call of its own."""
    client = MockAlphaESS(automatic=True)
    base, _ = attach_coordinator(client, "alphaess")
    client.set_arg = MagicMock()
    client.set_arg_auto = MagicMock()
    assert _poll(client) is True
    assert not client.set_arg.call_count and not client.set_arg_auto.call_count, (client.set_arg.call_args_list, client.set_arg_auto.call_args_list)
    assert base.args["inverter_type"] == ["AlphaESSCloud", "AlphaESSCloud"] and base.args["num_inverters"] == 2, base.args
    return False


def _site(serials=(SN_A, SN_B), apps_yaml=None, setup=None):
    """_ready_client() holding serials on a real Coordinator after one cycle of run()'s two calls: (base, client, harness). setup(client) runs before it."""
    client = _ready_client()
    client.device_list = list(serials)
    if setup:
        setup(client)
    base, harness = attach_coordinator(client, "alphaess", apps_yaml)
    client.file_discovery_report()
    run_async_local(client.configure_until_done())
    client.file_discovery_report()
    return base, client, harness


def test_accept_alphaess_one_inverter():
    """Through the real Coordinator: args equal the previous configuration for one inverter and the checker is quiet."""
    base, client, harness = _site((SN_A,))
    lines = site_lines(client, harness)
    assert_matches_legacy(base, client)
    assert checker_warnings(lines, "AlphaESS") == [], lines
    assert "AlphaESS: discovery configuration matches the previous automatic configuration" in lines, lines
    export_lines = [line for line in lines if "export_limit" in line]
    assert len(export_lines) == 1 and "as a list with one entry per inverter that adds up to the cap" in export_lines[0], lines
    return False


def test_accept_alphaess_two_inverters():
    """Two inverters configure as the previous automatic configuration did and the checker is quiet."""
    base, client, harness = _site()
    lines = site_lines(client, harness)
    assert_matches_legacy(base, client)
    assert checker_warnings(lines, "AlphaESS") == [], lines
    return False


def _old_config():
    """What the previous automatic configuration bound for both systems."""
    return _ready_client()._legacy_bindings()


def test_accept_alphaess_apps_yaml_holds_old_config():
    """An apps.yaml holding the previous configuration names each serial, so discovery takes both slots over."""
    base, client, harness = _site(apps_yaml=_old_config())
    lines = site_lines(client, harness)
    assert base.args["num_inverters"] == 2 and base.args["inverter_type"] == ["AlphaESSCloud", "AlphaESSCloud"], (base.args.get("num_inverters"), base.args.get("inverter_type"))
    assert len(base.args["load_today"]) == 2, base.args["load_today"]
    assert_matches_legacy(base, client)
    assert checker_warnings(lines, "AlphaESS") == [], lines
    assert not [line for line in lines if "configured by hand" in line], lines
    return False


def test_accept_alphaess_manual_slot_kept():
    """A hand-written GivTCP slot stays slot 0 and the two inverters take slots 1 and 2."""
    base, client, harness = _site(apps_yaml={"num_inverters": 1, "inverter_type": ["GE"], "charge_rate": ["number.givtcp_charge_rate"]})
    lines = site_lines(client, harness)
    assert base.args["inverter_type"] == ["GE", "AlphaESSCloud", "AlphaESSCloud"] and base.args["num_inverters"] == 3, base.args
    assert_matches_legacy(base, client, offset=1)
    assert checker_warnings(lines, "AlphaESS") == [], lines
    return False


def test_accept_alphaess_rating_falls_back_per_slot():
    """B reports no poinv: A's ratings are bound, B keeps the user's apps.yaml value at its slot and is named."""

    def no_poinv_for_b(client):
        """B reports no poinv."""
        client.device_detail[SN_B] = dict(client.device_detail[SN_B], poinv=0)

    base, client, harness = _site(apps_yaml={"inverter_limit": [5000, 3600]}, setup=no_poinv_for_b)
    lines = site_lines(client, harness)
    assert base.args["inverter_limit"] == [client._sensor_name(SN_A, "inverter_limit"), 3600], base.args.get("inverter_limit")
    for expected in (
        "Warn: AlphaESS no poinv reported by {}, set inverter_limit in apps.yaml for it, as a list with one entry per inverter".format(SN_B),
        "Warn: AlphaESS no battery rate available from {}, set battery_rate_max in apps.yaml for it, as a list with one entry per inverter".format(SN_B),
    ):
        assert lines.count(expected) == 1, lines
    assert not [line for line in lines if "soc_max" in line], lines
    assert checker_warnings(lines, "AlphaESS") == [], lines
    return False


def test_accept_alphaess_missing_capacity_names_the_inverter():
    """B reports no capacity: the soc_max line names it, and A's soc_max is still bound."""

    def no_capacity_for_b(client):
        """B reports no cobat."""
        client.device_detail[SN_B] = dict(client.device_detail[SN_B], cobat=0)

    base, client, harness = _site(apps_yaml={"soc_max": [10, 12]}, setup=no_capacity_for_b)
    lines = site_lines(client, harness)
    expected = "Warn: AlphaESS no battery capacity available for every inverter (missing from {}), set soc_max in apps.yaml for it, as a list with one entry per inverter".format(SN_B)
    assert lines.count(expected) == 1, lines
    assert base.args["soc_max"] == [client._sensor_name(SN_A, "battery_capacity"), 12], base.args.get("soc_max")
    return False


def test_accept_alphaess_record_wins_over_user_rating():
    """An apps.yaml soc_max is replaced by the inverter's own sensor, as the previous configuration did."""
    base, client, harness = _site((SN_A,), apps_yaml={"soc_max": [10]})
    lines = site_lines(client, harness)
    assert base.args["soc_max"] == [client._sensor_name(SN_A, "battery_capacity")], base.args.get("soc_max")
    assert checker_warnings(lines, "AlphaESS") == [], lines
    return False


def test_alphaess_car_settings_written_once():
    """With a charger the car settings are written on opting in, not again on the next cycle, and not at all with no coordinator, which is warned about once."""

    def with_charger():
        """A client whose first system has a charger."""
        client = _ready_client()
        client._ev_present = {SN_A: True}
        client.device_energy[SN_A]["ev_energy_today"] = 4.2
        return client

    client = with_charger()
    base, harness = attach_coordinator(client, "alphaess")
    writes = _record_car_writes(base)
    _discovery_cycle(client)
    assert writes == list(_car(client, SN_A).items()), writes
    lines = site_lines(client, harness)
    _discovery_cycle(client)
    assert writes == list(_car(client, SN_A).items()) and site_lines(client, harness) == lines, (writes, site_lines(client, harness)[len(lines) :])

    client = MockAlphaESS(automatic=True)
    client._ev_present = {SN_A: True}
    client.base = MockBase()
    for first in (True, False):
        assert _poll(client, first=first, energy=_energy(chargers=(SN_A,))) is True
    assert _car_args(client.base) == {} and not client.automatic_config_done, client.base.args
    assert client.log_messages.count("Warn: AlphaESS: automatic configuration needs the discovery coordinator, which is not available - no charger is configured") == 1, client.log_messages
    return False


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
        client = MockAlphaESS(automatic=True)
        client.base = base
        client.component_name = "alphaess"
        harness.register("alphaess", client)
        return client

    assert _poll(new_client()) is True
    before = {total: copy.deepcopy(base.args.get(total)) for total in TOTALS}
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
    assert {total: base.args.get(total) for total in TOTALS} == before, ({total: base.args.get(total) for total in TOTALS}, before)

    assert _poll(client, first=not client.automatic_config_done) is True
    for total in TOTALS:
        assert base.args.get(total) == [client._sensor_name(sn, total) for sn in (SN_A, SN_B)], (total, base.args.get(total))
    assert not [write for write in writes if write[0] in TOTALS and write[1] is None], writes
    assert checker_warnings(client.log_messages + harness.log_lines, "AlphaESS") == [], client.log_messages + harness.log_lines


def test_accept_alphaess_restart_with_a_failed_first_poll():
    """The first poll after a restart returns nothing, and no energy total is lost."""
    _restart({"live": False, "energy": {}})
    return False


def test_accept_alphaess_restart_missing_a_total():
    """One inverter leaves load_today out of the first poll after a restart, and it stays bound."""
    _restart({"energy": {SN_A: TOTALS, SN_B: tuple(total for total in TOTALS if total != "load_today")}})
    return False


def _unbind(client, sn):
    """Unbind sn as its switch does, then the report run() files on the next cycle."""
    with patch.object(client, "unbind_system", AsyncMock(return_value=UNBOUND)):
        run_async_local(client._handle_unbind_event(sn, "turn_on"))
    client.file_discovery_report()


def test_accept_alphaess_unbind_one_of_two():
    """An unbound system's slot is released while another remains."""
    base, client, _ = _site()
    assert base.args["num_inverters"] == 2, base.args
    _unbind(client, SN_A)
    assert base.args["num_inverters"] == 1 and base.args["inverter_type"] == ["AlphaESSCloud"], (base.args.get("num_inverters"), base.args.get("inverter_type"))
    assert base.args["load_today"] == [client._sensor_name(SN_B, "load_today")], base.args["load_today"]
    return False


def test_accept_alphaess_unbind_one_of_two_in_apps_yaml():
    """An unbound system apps.yaml itself configures keeps its slot, as hand-configured slots are kept, and the log says so."""
    base, client, _ = _site(apps_yaml=_old_config())
    _unbind(client, SN_A)
    assert base.args["num_inverters"] == 2, base.args["num_inverters"]
    assert base.args["reserve"][0] == client._control_name("number", SN_A, "battery_schedule_reserve"), base.args["reserve"]
    assert any("remove it there" in line for line in client.log_messages), client.log_messages
    return False


def test_accept_alphaess_unbind_the_only_system():
    """With no system left there is no report to file, so run() fails and args are left as they are."""
    base, client, _ = _site((SN_A,))
    before = copy.deepcopy(base.args)
    _unbind(client, SN_A)
    assert _poll(client, first=False, serials=()) is False
    assert base.args == before, (base.args, before)
    return False


def test_accept_alphaess_unbind_the_only_one_without_a_total():
    """A total only the unbound system was missing is bound for the one that remains."""

    def no_import_for_b(client):
        """B never reports import_today."""
        del client.device_energy[SN_B]["import_today"]

    base, client, _ = _site(setup=no_import_for_b)
    assert "import_today" not in base.args, base.args.get("import_today")
    _unbind(client, SN_B)
    assert base.args["import_today"] == [client._sensor_name(SN_A, "import_today")], base.args.get("import_today")
    return False


# The EV chargers, reported to discovery in step with the systems whose load is counted

CAR_SETTINGS = ("car_charging_energy", "car_charging_power")


def _energy(serials=(SN_A, SN_B), chargers=()):
    """The totals each of serials polls back, with the EV charger counter for those in chargers."""
    return {sn: TOTALS + (("ev_energy_today",) if sn in chargers else ()) for sn in serials}


def _car(client, *serials):
    """The car settings naming the chargers of serials."""
    return {"car_charging_energy": [client._sensor_name(sn, "ev_energy_today") for sn in serials], "car_charging_power": [client._sensor_name(sn, "ev_power") for sn in serials]}


def _car_args(base):
    """The car settings args hold, absent ones left out."""
    return {setting: base.args[setting] for setting in CAR_SETTINGS if setting in base.args}


def _record_car_writes(base):
    """Record every write of a car setting base receives from now on."""
    writes = []
    real_set_arg = base.set_arg

    def set_arg(key, value, index=None):
        """Record a car setting write, then make it."""
        if key in CAR_SETTINGS:
            writes.append((key, copy.deepcopy(value)))
        real_set_arg(key, value, index=index)

    base.set_arg = set_arg
    return writes


def _car_site(chargers, serials=(SN_A, SN_B), apps_yaml=None):
    """A client on a real Coordinator after one run() cycle, the systems in chargers having an EV charger: (base, client)."""
    client = MockAlphaESS(automatic=True)
    client._ev_present = {sn: sn in chargers for sn in serials}
    base, harness = attach_coordinator(client, "alphaess", apps_yaml)
    base.apps_yaml_overridden = set()
    # As at the end of Predbat's start up, from when the coordinator records which apps.yaml entries it replaces
    harness.coordinator.configure()
    assert _poll(client, serials=serials, energy=_energy(serials, chargers)) is True
    return base, client


def _unbind_and_run(client, sn, serials, chargers):
    """Unbind sn as its switch does, then one run() cycle discovering the serials that remain."""
    with patch.object(client, "unbind_system", AsyncMock(return_value=UNBOUND)):
        run_async_local(client._handle_unbind_event(sn, "turn_on"))
    client._tier_refreshed.pop("static", None)
    assert _poll(client, first=False, serials=serials, energy=_energy(serials, chargers)) is True


def _charger_ids(client):
    """The device_ids of the chargers in the report the coordinator holds."""
    return [record["device_id"] for record in client.base.components.coordinator.charger_records("alphaess")]


def test_alphaess_charger_records():
    """Each system with a charger is reported as one, with its energy and power and no car, whether or not automatic configuration is on."""
    for automatic in (True, False):
        client = _ready_client(automatic=automatic)
        client._ev_present = {SN_A: True, SN_B: False}
        for sn in client.device_list:
            client.device_energy[sn]["ev_energy_today"] = 4.2
        base, harness = attach_coordinator(client, "alphaess")
        _discovery_cycle(client)
        energy, power = (values[0] for values in _car(client, SN_A).values())
        assert harness.coordinator.charger_records("alphaess") == [
            {
                "device_id": "alphaess:evc:{}".format(SN_A),
                "connection": "cloud",
                "entities": {
                    "car_charging_energy": {"entity_id": energy, "access": "r", "domain": "sensor", "unit": "kWh"},
                    "car_charging_power": {"entity_id": power, "access": "r", "domain": "sensor", "unit": "W"},
                },
            }
        ], harness.coordinator.charger_records("alphaess")
        assert _car_args(base) == (_car(client, SN_A) if automatic else {}), _car_args(base)
        assert "num_cars" not in base.args, "a charger with no car raises nothing"
        told = client.discovery_charger_car("alphaess:evc:{}".format(SN_A))
        assert (told is not None and told[0] is None) if automatic else told is None, told
    return False


def test_alphaess_charger_follows_counted_load():
    """Unbinding a system takes its charger out in the same cycle as its load, and the next cycle does nothing."""
    base, client = _car_site((SN_A,))
    assert _car_args(base) == _car(client, SN_A), _car_args(base)
    _unbind_and_run(client, SN_A, (SN_B,), ())
    assert base.args["load_today"] == [client._sensor_name(SN_B, "load_today")], base.args["load_today"]
    assert _car_args(base) == {} and _charger_ids(client) == [], (_car_args(base), _charger_ids(client))

    base, client = _car_site((SN_A, SN_B))
    writes = _record_car_writes(base)
    _unbind_and_run(client, SN_A, (SN_B,), (SN_B,))
    assert writes == list(_car(client, SN_B).items()), "one change, with no list in between"
    assert base.args["load_today"] == [client._sensor_name(SN_B, "load_today")] and _charger_ids(client) == ["alphaess:evc:{}".format(SN_B)], _charger_ids(client)
    lines = len(base.components.log_lines)
    assert _poll(client, first=False, serials=(SN_B,), energy=_energy((SN_B,), (SN_B,))) is True
    assert len(writes) == 2 and base.components.log_lines[lines:] == [], (writes, base.components.log_lines[lines:])
    return False


def test_alphaess_car_settings_follow_the_remaining_charger():
    """With chargers on both, unbinding A leaves B's charger alone in the settings."""
    base, client = _car_site((SN_A, SN_B))
    assert _car_args(base) == _car(client, SN_A, SN_B), _car_args(base)
    _unbind_and_run(client, SN_A, (SN_B,), (SN_B,))
    assert _car_args(base) == _car(client, SN_B), _car_args(base)
    return False


def test_alphaess_last_charger_gone_restores_user_value():
    """With no charger left, the user's own apps.yaml entry comes back, and the log says so once."""
    base, client = _car_site((SN_A,), apps_yaml={"car_charging_energy": ["sensor.my_charger_energy"]})
    assert _car_args(base) == _car(client, SN_A), _car_args(base)
    assert "car_charging_energy" in base.apps_yaml_overridden, base.apps_yaml_overridden
    _unbind_and_run(client, SN_A, (SN_B,), ())
    assert _car_args(base) == {"car_charging_energy": ["sensor.my_charger_energy"]}, _car_args(base)
    assert "car_charging_energy" not in base.apps_yaml_overridden, base.apps_yaml_overridden
    assert len([line for line in base.components.log_lines if "back to what apps.yaml gives" in line]) == 1, base.components.log_lines
    return False


def test_alphaess_car_settings_resolve_the_apps_yaml_pattern():
    """An re: entry, as the shipped template has, comes back resolved; one that matches nothing is removed."""
    pattern = {"car_charging_energy": "re:(sensor.wallbox_portal_added_energy)", "car_charging_power": "re:(sensor.no_such_charger)"}
    base, client = _car_site((SN_A,), apps_yaml=pattern)
    base.set_state_wrapper("sensor.wallbox_portal_added_energy", 1.0)
    _unbind_and_run(client, SN_A, (SN_B,), ())
    assert _car_args(base) == {"car_charging_energy": "sensor.wallbox_portal_added_energy"}, _car_args(base)
    return False


def test_alphaess_car_settings_stay_ours_after_restoring_a_template():
    """A restored apps.yaml template is as the user wrote it, and a charger found later is mapped again."""
    base, client = _car_site((SN_A,), apps_yaml={"charger": "wallbox", "car_charging_energy": ["sensor.{charger}_energy"]})
    base.get_arg = types.MethodType(UserInterface.get_arg, base)
    base.resolve_arg = types.MethodType(UserInterface.resolve_arg, base)
    _unbind_and_run(client, SN_A, (SN_B,), ())
    assert _car_args(base) == {"car_charging_energy": ["sensor.{charger}_energy"]}, _car_args(base)
    assert base.get_arg("car_charging_energy", indirect=False) == ["sensor.wallbox_energy"], base.get_arg("car_charging_energy", indirect=False)
    client._ev_present[SN_B] = True
    assert _poll(client, first=False, serials=(SN_B,), energy=_energy((SN_B,), (SN_B,))) is True
    assert _car_args(base) == _car(client, SN_B), _car_args(base)
    return False


def test_alphaess_car_settings_keep_a_system_whose_load_apps_yaml_counts():
    """An unbound system apps.yaml configures keeps its load sensor in load_today, so it keeps its charger in the settings."""
    single = _ready_client()
    single.device_list = [SN_A]
    base, client = _car_site((SN_A,), apps_yaml=single._legacy_bindings())
    _unbind_and_run(client, SN_A, (SN_B,), ())
    assert client._sensor_name(SN_A, "load_today") in base.args["load_today"], base.args["load_today"]
    assert _car_args(base) == _car(client, SN_A), _car_args(base)
    return False


def test_alphaess_car_settings_keep_a_system_whose_templated_load_apps_yaml_counts():
    """A load_today entry written as a template still names the unbound system's load sensor, so its charger is kept."""
    load_sensor = _ready_client()._sensor_name(SN_A, "load_today")
    single = _ready_client()
    single.device_list = [SN_A]
    apps_yaml = dict(single._legacy_bindings(), house_load=load_sensor, load_today=["{house_load}"])
    base, client = _car_site((SN_A,), apps_yaml=apps_yaml)
    base.get_arg = types.MethodType(UserInterface.get_arg, base)
    base.resolve_arg = types.MethodType(UserInterface.resolve_arg, base)
    _unbind_and_run(client, SN_A, (SN_B,), ())
    assert "{house_load}" in base.args["load_today"], base.args["load_today"]
    # A get_arg that raises files no report, which the check below alone would pass
    assert load_sensor in base.get_arg("load_today", indirect=False), base.get_arg("load_today", indirect=False)
    assert _car_args(base) == _car(client, SN_A), _car_args(base)
    return False


def test_alphaess_car_settings_arrive_with_a_late_energy_poll():
    """A charger whose first energy poll fails is bound once the counter arrives, and is never reported as missing."""
    client = MockAlphaESS(automatic=True)
    client._ev_present = {SN_A: True, SN_B: False}
    base, _ = attach_coordinator(client, "alphaess")
    assert _poll(client, energy={}) is True
    assert _car_args(base) == {}, _car_args(base)
    assert not [line for line in client.log_messages if "no EV charger" in line], client.log_messages
    assert _poll(client, first=False, energy=_energy(chargers=(SN_A,))) is True
    assert _car_args(base) == _car(client, SN_A), _car_args(base)
    return False


def test_alphaess_car_settings_add_a_system_found_later():
    """A system with a charger found after opting in is added to the settings."""
    base, client = _car_site((), serials=(SN_A,))
    assert _car_args(base) == {}, _car_args(base)
    client._ev_present[SN_B] = True
    client._tier_refreshed.pop("static", None)
    assert _poll(client, first=False, energy=_energy(chargers=(SN_B,))) is True
    assert _car_args(base) == _car(client, SN_B), _car_args(base)
    return False


def test_alphaess_car_settings_unchanged_by_a_partial_poll():
    """A poll that leaves the charger counter, or everything, out writes nothing."""
    base, client = _car_site((SN_A,))
    writes = _record_car_writes(base)
    assert _poll(client, first=False, energy=_energy()) is True
    assert _poll(client, first=False, energy={}) is True
    assert writes == [] and _car_args(base) == _car(client, SN_A), (writes, _car_args(base))
    assert len([line for line in client.log_messages if "reports the EV charger" in line]) == 1, client.log_messages
    return False


def test_alphaess_car_settings_kept_over_a_restart():
    """A restarted component that has not yet seen its chargers leaves the previous instance's settings alone, an unbound system's whose load is counted included."""
    single = _ready_client()
    single.device_list = [SN_A]
    for unbound in (False, True):
        base, previous = _car_site((SN_A,), apps_yaml=single._legacy_bindings() if unbound else None)
        serials = (SN_A, SN_B)
        if unbound:
            _unbind_and_run(previous, SN_A, (SN_B,), ())
            serials = (SN_B,)
        writes = _record_car_writes(base)
        client = MockAlphaESS(automatic=True)
        client._ev_present = {SN_B: False} if unbound else {SN_A: True, SN_B: False}
        client.base = base
        client.component_name = "alphaess"
        base.components.register("alphaess", client)
        assert _poll(client, live=False, serials=serials, energy={}) is False
        assert _poll(client, serials=serials, energy={}) is True
        assert client.automatic_config_done, "the restarted component must have opted in"
        assert writes == [] and _car_args(base) == _car(previous, SN_A), (unbound, writes, _car_args(base))
    return False


def _restarted(base):
    """A new instance of the component on base's Coordinator, which has not seen a charger itself."""
    client = MockAlphaESS(automatic=True)
    client.base = base
    client.component_name = "alphaess"
    base.components.register("alphaess", client)
    return client


def test_alphaess_restart_drops_a_departed_system_before_the_first_poll():
    """A system that has left the account is out of car_charging_energy in the same cycle as out of load_today, though the first poll after a restart fails."""
    for remaining in ((SN_B,), ()):
        base, _ = _car_site((SN_A,) + remaining)
        client = _restarted(base)
        assert _poll(client, live=False, serials=(SN_B,), energy=_energy((SN_B,))) is False and not client.automatic_config_done
        assert base.args["load_today"] == [client._sensor_name(SN_B, "load_today")], base.args["load_today"]
        assert _car_args(base) == (_car(client, *remaining) if remaining else {}), (remaining, _car_args(base))
        assert not [line for line in client.log_messages if "EV charger" in line], client.log_messages

    # With no opt-in held there is nothing to bring up to date: a first start that fails still opts nothing in
    client = MockAlphaESS(automatic=True)
    base, harness = attach_coordinator(client, "alphaess")
    client._ev_present = {SN_A: True}
    client._update_chargers = MagicMock()
    assert _poll(client, live=False, energy=_energy(chargers=(SN_A,))) is False
    client._update_chargers.assert_not_called()
    assert harness.coordinator.chargers == {} and _car_args(base) == {}, _car_args(base)
    return False


def test_alphaess_restart_whose_first_report_fails_keeps_the_chargers():
    """A restarted component whose first report could not be built still knows the chargers the previous instance reported."""
    base, previous = _car_site((SN_A,))
    writes = _record_car_writes(base)
    client = _restarted(base)
    build, builds = client.build_discovery, []

    def build_discovery():
        """Fail the first time, before anything is read."""
        builds.append(None)
        if len(builds) == 1:
            raise ValueError("boom")
        return build()

    client.build_discovery = build_discovery
    assert _poll(client, live=False, energy={}) is False
    assert _poll(client, energy={}) is True
    assert len(builds) > 1 and writes == [] and _car_args(base) == _car(previous, SN_A), (writes, _car_args(base))
    return False


def test_alphaess_no_charger_line_logged_once():
    """The "found no EV charger" line waits for every system to answer and is then logged once."""
    client = MockAlphaESS(automatic=True)
    client._ev_present = {SN_A: False}
    attach_coordinator(client, "alphaess")

    def lines():
        """The "found no EV charger" lines so far."""
        return [line for line in client.log_messages if "no EV charger" in line]

    assert _poll(client) is True
    assert lines() == [], lines()
    client._ev_present[SN_B] = False
    assert _poll(client, first=False) is True
    assert _poll(client, first=False) is True
    assert len(lines()) == 1, lines()
    return False


def test_alphaess_car_settings_failure_does_not_stop_the_cycle():
    """A failure binding the car settings is logged and run() still completes; the next cycle retries."""
    base, client = _car_site((), serials=(SN_A,))
    client._ev_present[SN_A] = True
    real_set_arg = base.set_arg

    def set_arg(key, value, index=None):
        """Fail on a car setting."""
        if key in CAR_SETTINGS:
            raise ValueError("boom")
        real_set_arg(key, value, index=index)

    base.set_arg = set_arg
    assert _poll(client, first=False, serials=(SN_A,), energy=_energy((SN_A,), (SN_A,))) is True
    assert any("boom" in line for line in base.components.log_lines), base.components.log_lines
    base.set_arg = real_set_arg
    assert _poll(client, first=False, serials=(SN_A,), energy=_energy((SN_A,), (SN_A,))) is True
    assert _car_args(base) == _car(client, SN_A), _car_args(base)
    return False


def test_alphaess_car_settings_written_over_by_something_else():
    """The coordinator owns the car settings: a value something else has set is replaced when a system goes, by the chargers left or by apps.yaml's own."""
    for remaining in ((SN_B,), ()):
        base, client = _car_site((SN_A,) + remaining)
        base.set_arg("car_charging_energy", ["sensor.zappi_energy"])
        base.set_arg("car_charging_power", ["sensor.zappi_power"])
        _unbind_and_run(client, SN_A, (SN_B,), remaining)
        assert _car_args(base) == (_car(client, *remaining) if remaining else {}), (remaining, _car_args(base))
    return False


def test_alphaess_car_settings_retry_a_half_failed_write():
    """A write that fails on the second setting is finished later, whether the list still holds chargers or has emptied."""
    for stored in (False, True):
        for remaining in ((SN_B,), ()):
            base, client = _car_site((SN_A,) + remaining)
            real_set_arg = base.set_arg

            def set_arg(key, value, index=None, real=real_set_arg, stored=stored):
                """Fail on car_charging_power, before or after storing it."""
                if key == "car_charging_power":
                    if stored:
                        real(key, value, index=index)
                    raise ValueError("boom")
                real(key, value, index=index)

            base.set_arg = set_arg
            _unbind_and_run(client, SN_A, (SN_B,), remaining)
            base.set_arg = real_set_arg
            assert _poll(client, first=False, serials=(SN_B,), energy=_energy((SN_B,), remaining)) is True
            expected = _car(client, *remaining) if remaining else {}
            assert _car_args(base) == expected, (stored, remaining, _car_args(base))
            # Both are still ours, so a later change reaches both
            client._car_chargers_seen = set()
            client._ev_present = {}
            assert _poll(client, first=False, serials=(SN_B,), energy=_energy((SN_B,))) is True
            assert _car_args(base) == {}, (stored, remaining, _car_args(base))
    return False


def _failing_set_arg(base, setting):
    """Make base.set_arg fail on setting without storing it; returns the real one to put back."""
    real_set_arg = base.set_arg

    def set_arg(key, value, index=None):
        """Fail on setting."""
        if key == setting:
            raise ValueError("boom")
        real_set_arg(key, value, index=index)

    base.set_arg = set_arg
    return real_set_arg


def test_alphaess_car_settings_put_back_a_half_write_when_the_list_reverts():
    """A change that half fails is undone, and once it is reversed the settings are still the earlier list."""
    base, client = _car_site((SN_A,))
    real_set_arg = _failing_set_arg(base, "car_charging_power")
    client._ev_present[SN_B] = True
    assert _poll(client, first=False, energy=_energy(chargers=(SN_A, SN_B))) is True
    base.set_arg = real_set_arg
    assert _car_args(base) == _car(client, SN_A), _car_args(base)
    _unbind_and_run(client, SN_B, (SN_A,), (SN_A,))
    assert _car_args(base) == _car(client, SN_A), _car_args(base)
    return False


def test_alphaess_car_settings_never_take_back_what_was_not_written():
    """A change that failed leaves the user's own value, and so does the list then emptying."""
    base, client = _car_site((), serials=(SN_A,), apps_yaml={"car_charging_power": ["sensor.my_power"]})
    real_set_arg = _failing_set_arg(base, "car_charging_energy")
    client._ev_present[SN_A] = True
    assert _poll(client, first=False, serials=(SN_A,), energy=_energy((SN_A,), (SN_A,))) is True
    base.set_arg = real_set_arg
    client._car_chargers_seen = set()
    client._ev_present = {}
    assert _poll(client, first=False, serials=(SN_A,), energy=_energy((SN_A,))) is True
    assert _car_args(base) == {"car_charging_power": ["sensor.my_power"]}, _car_args(base)
    return False


def test_alphaess_unbind_log_line_follows_automatic():
    """With automatic off the unbind line does not say discovery drops the system."""
    for automatic in (True, False):
        client = _ready_client(automatic=automatic)
        with patch.object(client, "unbind_system", AsyncMock(return_value=UNBOUND)):
            run_async_local(client._handle_unbind_event(SN_A, "turn_on"))
        line = next(line for line in client.log_messages if UNBOUND[1] in line)
        assert ("discovery drops it from the plan" in line) is automatic, line
        assert ("remove it there" in line) is automatic, line
        assert automatic or "If apps.yaml configures it, remove it from apps.yaml." in line, line
    return False


def test_alphaess_unbind_saves_the_static_cache():
    """The saved system list no longer holds an unbound system, so an unclean restart does not bring it back."""
    client = _ready_client()
    saved = {}

    async def save_cache(name, data):
        """Keep what would be saved."""
        saved[name] = copy.deepcopy(data)

    client.save_cache = save_cache
    with patch.object(client, "unbind_system", AsyncMock(return_value=UNBOUND)):
        run_async_local(client._handle_unbind_event(SN_A, "turn_on"))
    assert saved.get(ALPHAESS_CACHE_STATIC, {}).get("device_list") == [SN_B], saved
    return False


def test_accept_alphaess_rebound_system():
    """An unbound system found again takes a slot back, with every total bound for both and the checker quiet."""
    client = MockAlphaESS(automatic=True)
    base, harness = attach_coordinator(client, "alphaess")
    assert _poll(client) is True
    _unbind_and_run(client, SN_A, (SN_B,), ())
    assert base.args["num_inverters"] == 1, base.args
    client._tier_refreshed.pop("static", None)
    assert _poll(client, first=False) is True
    assert base.args["num_inverters"] == 2 and base.args["inverter_type"] == ["AlphaESSCloud", "AlphaESSCloud"], (base.args.get("num_inverters"), base.args.get("inverter_type"))
    for total in TOTALS:
        assert sorted(base.args[total]) == sorted(client._sensor_name(sn, total) for sn in (SN_A, SN_B)), (total, base.args[total])
    assert checker_warnings(site_lines(client, harness), "AlphaESS") == [], site_lines(client, harness)
    return False


def run_alphaess_publish_tests(my_predbat):
    """Run all AlphaESS publish/config tests."""
    failed = False
    for name, fn in [
        ("legacy_bindings", test_alphaess_legacy_bindings),
        ("legacy_bindings_write_no_none", test_alphaess_legacy_bindings_write_no_none),
        ("record_keeps_total_through_partial_poll", test_alphaess_record_keeps_total_through_partial_poll),
        ("run_does_not_opt_in_before_live_poll", test_alphaess_run_does_not_opt_in_before_live_poll),
        ("run_configures_through_discovery", test_alphaess_run_configures_through_discovery),
        ("car_settings_written_once", test_alphaess_car_settings_written_once),
        ("charger_records", test_alphaess_charger_records),
        ("charger_follows_counted_load", test_alphaess_charger_follows_counted_load),
        ("car_settings_follow_the_remaining_charger", test_alphaess_car_settings_follow_the_remaining_charger),
        ("last_charger_gone_restores_user_value", test_alphaess_last_charger_gone_restores_user_value),
        ("car_settings_resolve_the_apps_yaml_pattern", test_alphaess_car_settings_resolve_the_apps_yaml_pattern),
        ("car_settings_stay_ours_after_restoring_a_template", test_alphaess_car_settings_stay_ours_after_restoring_a_template),
        ("car_settings_keep_a_system_whose_load_apps_yaml_counts", test_alphaess_car_settings_keep_a_system_whose_load_apps_yaml_counts),
        ("car_settings_keep_a_system_whose_templated_load_apps_yaml_counts", test_alphaess_car_settings_keep_a_system_whose_templated_load_apps_yaml_counts),
        ("car_settings_arrive_with_a_late_energy_poll", test_alphaess_car_settings_arrive_with_a_late_energy_poll),
        ("car_settings_add_a_system_found_later", test_alphaess_car_settings_add_a_system_found_later),
        ("car_settings_unchanged_by_a_partial_poll", test_alphaess_car_settings_unchanged_by_a_partial_poll),
        ("car_settings_kept_over_a_restart", test_alphaess_car_settings_kept_over_a_restart),
        ("restart_drops_a_departed_system", test_alphaess_restart_drops_a_departed_system_before_the_first_poll),
        ("restart_whose_first_report_fails", test_alphaess_restart_whose_first_report_fails_keeps_the_chargers),
        ("no_charger_line_logged_once", test_alphaess_no_charger_line_logged_once),
        ("car_settings_failure_does_not_stop_the_cycle", test_alphaess_car_settings_failure_does_not_stop_the_cycle),
        ("car_settings_written_over_by_something_else", test_alphaess_car_settings_written_over_by_something_else),
        ("car_settings_retry_a_half_failed_write", test_alphaess_car_settings_retry_a_half_failed_write),
        ("car_settings_put_back_a_half_write_when_the_list_reverts", test_alphaess_car_settings_put_back_a_half_write_when_the_list_reverts),
        ("car_settings_never_take_back_what_was_not_written", test_alphaess_car_settings_never_take_back_what_was_not_written),
        ("unbind_log_line_follows_automatic", test_alphaess_unbind_log_line_follows_automatic),
        ("unbind_saves_the_static_cache", test_alphaess_unbind_saves_the_static_cache),
        ("accept_rebound_system", test_accept_alphaess_rebound_system),
        ("accept_one_inverter", test_accept_alphaess_one_inverter),
        ("accept_two_inverters", test_accept_alphaess_two_inverters),
        ("accept_apps_yaml_holds_old_config", test_accept_alphaess_apps_yaml_holds_old_config),
        ("accept_manual_slot_kept", test_accept_alphaess_manual_slot_kept),
        ("accept_rating_falls_back_per_slot", test_accept_alphaess_rating_falls_back_per_slot),
        ("accept_missing_capacity_names_the_inverter", test_accept_alphaess_missing_capacity_names_the_inverter),
        ("accept_record_wins_over_user_rating", test_accept_alphaess_record_wins_over_user_rating),
        ("accept_restart_with_a_failed_first_poll", test_accept_alphaess_restart_with_a_failed_first_poll),
        ("accept_restart_missing_a_total", test_accept_alphaess_restart_missing_a_total),
        ("accept_unbind_one_of_two", test_accept_alphaess_unbind_one_of_two),
        ("accept_unbind_one_of_two_in_apps_yaml", test_accept_alphaess_unbind_one_of_two_in_apps_yaml),
        ("accept_unbind_the_only_system", test_accept_alphaess_unbind_the_only_system),
        ("accept_unbind_the_only_one_without_a_total", test_accept_alphaess_unbind_the_only_one_without_a_total),
        ("monitoring_sensors", test_alphaess_publishes_every_monitoring_sensor),
        ("publish_tolerates_demoted_shape", test_alphaess_publish_data_tolerates_the_demoted_serial_shape),
        ("invert_flags", test_alphaess_legacy_bindings_force_the_invert_flags_off),
        ("automatic_args", test_alphaess_legacy_bindings_map_the_expected_args),
        ("export_limit_not_guessed", test_alphaess_export_limit_is_not_guessed),
        ("battery_min_soc_not_mapped", test_alphaess_battery_min_soc_is_not_mapped),
        ("hybrid_verdict", test_alphaess_record_reports_hybrid_only_on_agreeing_evidence),
        ("hybrid_verdict_held", test_alphaess_record_holds_a_decided_hybrid_verdict),
        ("map_only_when_all_report", test_alphaess_args_only_mapped_when_every_inverter_reports_them),
        ("ev_charger_detection", test_alphaess_ev_charger_detected_from_pev_detail),
        ("car_charging_energy_mapping", test_alphaess_car_charging_energy_mapped_only_for_serials_with_a_charger),
        ("car_charging_energy_unmapped", test_alphaess_car_charging_energy_unmapped_without_a_charger),
        ("car_charging_power_mapping", test_alphaess_car_charging_power_mapped_for_serials_with_a_charger),
        ("ev_sensors_published", test_alphaess_ev_sensors_are_published),
    ]:
        try:
            if fn():
                print(f"  FAILED: alphaess_publish.{name}")
                failed = True
        except Exception as e:
            print(f"  EXCEPTION in alphaess_publish.{name}: {e}")
            import traceback

            traceback.print_exc()
            failed = True
    return failed
