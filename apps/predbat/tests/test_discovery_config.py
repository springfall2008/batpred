"""Tests for discovery_config.DiscoveryConfigMixin, with a small fake component and the real discovery Coordinator."""

import copy
import traceback

from bindings import COMPACT_SETTINGS
from component_base import ComponentBase
from coordinator import inverter_record
from discovery_config import DiscoveryConfigMixin
from mock_base import MockBase
from tests.discovery_config_helpers import apply_legacy, assert_matches_legacy, attach_coordinator, checker_warnings, opt_in_only, site_lines
from tests.test_infra import run_async

A, B = "FAKE000111", "FAKE000222"


class FakeCloud(DiscoveryConfigMixin, ComponentBase):
    """A minimal cloud inverter component: each serial has a state of charge, a reserve and the energy totals in device_energy."""

    DISCOVERY_NAME = "FakeCloud"
    DISCOVERY_PREFIX = "fake"
    DISCOVERY_INVERTER_TYPES = ("FakeCloud",)

    def initialize(self, serials=(A, B), automatic=True, automatic_ignore_pv=False):
        """Hold what a real component would have polled, and keep every line logged."""
        self.log_messages = []
        self.log = self.log_messages.append
        self.device_list = list(serials)
        self.device_energy = {sn: {total: 1.0 for total in COMPACT_SETTINGS} for sn in serials}
        self.automatic = automatic
        self.automatic_ignore_pv = automatic_ignore_pv
        self.after_opt_in_calls = 0

    async def run(self, seconds, first):
        """Nothing to poll."""
        return True

    async def _after_opt_in(self):
        """Count the calls."""
        self.after_opt_in_calls += 1

    def entity(self, sn, leaf):
        """The entity id this component publishes for one inverter."""
        return "sensor.predbat_fake_{}_{}".format(sn.lower(), leaf)

    def build_discovery(self):
        """One record per serial, binding the totals every inverter reports."""
        totals = self.complete_energy_totals()
        inverters = []
        for sn in self.device_list:
            entities = {leaf: {"entity_id": self.entity(sn, leaf), "access": "r"} for leaf in ["soc_percent", "pv_power"] + totals}
            entities["reserve"] = {"entity_id": self.entity(sn, "reserve"), "access": "rw", "domain": "number", "unit": "%"}
            inverters.append(inverter_record("fake:{}".format(sn), inverter_type="FakeCloud", connection="cloud", composition="direct", hardware_ids={"serial": sn}, entities=entities))
        return {"automatic": self.automatic, "inverters": inverters}

    def _legacy_bindings(self, log=None):
        """What an automatic_config() writing args itself would have bound."""
        if not self.device_list:
            return {}
        totals = self.complete_energy_totals()
        if log:
            for total in COMPACT_SETTINGS:
                if total not in totals:
                    log("Warn: FakeCloud not every inverter reports {}, it must be set manually in apps.yaml".format(total))
        bindings = {"inverter_type": ["FakeCloud" for _ in self.device_list], "num_inverters": len(self.device_list)}
        for setting in ["soc_percent", "reserve", "pv_power"] + totals:
            if self.automatic_ignore_pv and setting in ("pv_power", "pv_today"):
                continue
            bindings[setting] = [self.entity(sn, setting) for sn in self.device_list]
        return bindings


class UserImportCloud(FakeCloud):
    """A component that leaves import_today to the user when apps.yaml names it."""

    def user_energy_totals(self):
        """import_today is the user's as a whole."""
        return ("import_today",)


class ExtraCheckCloud(FakeCloud):
    """A component with a check of its own."""

    def _check_extra(self, warnings, slots):
        """Warn once, naming the slots it was given."""
        self._warn_check(warnings, "Warn: FakeCloud: discovery extra check of {}".format(sorted(slots.items())))


def cycle(component):
    """What run() does each cycle: file the report, then configure until opted in."""
    component.file_discovery_report()
    run_async(component.configure_until_done())


def site(serials=(A, B), apps_yaml=None, ignore_pv=False, automatic=True, cls=FakeCloud, setup=None):
    """A fake component on a real Coordinator after one cycle: (base, component, harness). setup(component) runs before it."""
    component = cls(MockBase(), serials=serials, automatic=automatic, automatic_ignore_pv=ignore_pv)
    if setup:
        setup(component)
    base, harness = attach_coordinator(component, "fake", apps_yaml)
    cycle(component)
    return base, component, harness


def incomplete_warnings(lines):
    """The mixin's Warn lines for a total not every inverter reports."""
    return [line for line in lines if line.startswith("Warn: FakeCloud: not every inverter reports")]


def test_mixin_matches_legacy():
    """Two inverters configure as the previous automatic configuration did, with the checker saying they match."""
    base, component, harness = site()
    lines = site_lines(component, harness)
    assert_matches_legacy(base, component)
    assert not checker_warnings(lines, "FakeCloud"), lines
    assert lines.count("FakeCloud: discovery configuration matches the previous automatic configuration") == 1, lines
    other_base, other, _ = site(automatic=False)
    apply_legacy(other)
    assert other_base.args == {key: value for key, value in base.args.items() if key in other_base.args}, (other_base.args, base.args)


def test_mixin_totals_kept_once_seen():
    """A total an inverter has reported stays bound when a later poll leaves it out."""
    base, component, _ = site()
    before = copy.deepcopy(base.args["load_today"])
    del component.device_energy[B]["load_today"]
    assert "load_today" in component.complete_energy_totals()
    component.file_discovery_report()
    assert base.args["load_today"] == before, base.args.get("load_today")


def test_mixin_totals_all_or_none():
    """A total one inverter has never reported is skipped."""
    component = FakeCloud(MockBase())
    del component.device_energy[B]["load_today"]
    assert "load_today" not in component.complete_energy_totals()
    assert component._automatic_options() == {"skip_settings": ("load_today",)}, component._automatic_options()
    component.device_list = []
    assert component.complete_energy_totals() == []


def test_mixin_total_arrives_later():
    """A total reported a cycle late keeps the user's value until then, is never cleared, and is bound once it arrives."""
    component = FakeCloud(MockBase())
    del component.device_energy[B]["load_today"]
    base, harness = attach_coordinator(component, "fake", {"load_today": ["sensor.user_load"]})
    writes = record_writes(base)
    cycle(component)
    cycle(component)
    assert base.args["load_today"] == ["sensor.user_load"], base.args.get("load_today")
    lines = site_lines(component, harness)
    assert len(incomplete_warnings(lines)) == 1, lines
    assert incomplete_warnings(lines)[0] == "Warn: FakeCloud: not every inverter reports load_today (missing from {}), so it is not configured from discovery - set it in apps.yaml if it never arrives".format(B), lines

    # A state of charge sensor renamed in the same cycle makes the report write before the skip is lifted: the checker stays quiet
    component.device_energy[B]["load_today"] = 1.0
    real_entity = component.entity
    component.entity = lambda sn, leaf: real_entity(sn, leaf) + ("_2" if leaf == "soc_percent" else "")
    checked_skips = []
    real_check = component.check_automatic_config

    def check(slots):
        """Note what the checker is told to skip, then check."""
        checked_skips.append(component.automatic_options_sent["skip_settings"])
        return real_check(slots)

    component.check_automatic_config = check
    component.file_discovery_report()
    # The pass that binds the total is checked with it no longer skipped
    assert checked_skips == [("load_today",), ()], checked_skips
    assert base.args["load_today"] == [component.entity(A, "load_today"), component.entity(B, "load_today")], base.args.get("load_today")
    assert ("load_today", None) not in writes, writes
    assert not checker_warnings(site_lines(component, harness), "FakeCloud"), site_lines(component, harness)


def test_mixin_inverter_joins_without_a_total():
    """A new inverter without a total leaves the others' bound, with one Warn naming it, and is added once it reports."""
    base, component, harness = site(serials=(A,))
    component.device_list = [A, B]
    component.device_energy[B] = {total: 1.0 for total in COMPACT_SETTINGS if total != "load_today"}
    component.file_discovery_report()
    component.file_discovery_report()
    assert base.args["num_inverters"] == 2, base.args.get("num_inverters")
    assert base.args["load_today"] == [component.entity(A, "load_today")], base.args.get("load_today")
    lines = site_lines(component, harness)
    assert len([line for line in lines if "missing from {}".format(B) in line and line.startswith("Warn: FakeCloud: not every")]) == 1, lines
    component.device_energy[B]["load_today"] = 1.0
    component.file_discovery_report()
    assert base.args["load_today"] == [component.entity(A, "load_today"), component.entity(B, "load_today")], base.args.get("load_today")


def test_mixin_ignore_pv():
    """automatic_ignore_pv leaves pv_today and pv_power to the user, quietly."""
    apps_yaml = {"pv_today": ["sensor.user_pv"], "pv_power": ["sensor.user_pv_power"]}
    base, component, harness = site(apps_yaml=apps_yaml, ignore_pv=True, setup=lambda c: c.device_energy[B].pop("pv_today"))
    component.file_discovery_report()
    lines = site_lines(component, harness)
    assert base.args["pv_today"] == ["sensor.user_pv"] and base.args["pv_power"] == ["sensor.user_pv_power"], (base.args.get("pv_today"), base.args.get("pv_power"))
    assert not checker_warnings(lines, "FakeCloud") and not incomplete_warnings(lines), lines


def test_mixin_user_total_is_whole():
    """A total the component leaves to the user keeps the whole apps.yaml value, with no incomplete-total Warn though one inverter does not report it."""
    base, component, harness = site(apps_yaml={"import_today": ["sensor.meter"]}, cls=UserImportCloud, setup=lambda c: c.device_energy[B].pop("import_today"))
    component.file_discovery_report()
    lines = site_lines(component, harness)
    assert base.args["import_today"] == ["sensor.meter"], base.args.get("import_today")
    for total in ("load_today", "export_today", "pv_today"):
        assert base.args[total] == [component.entity(A, total), component.entity(B, total)], (total, base.args.get(total))
    assert not incomplete_warnings(lines), lines
    assert not checker_warnings(lines, "FakeCloud"), lines


def test_mixin_user_total_info_line():
    """Where the previous configuration would have bound the user's total, the checker says it is kept, once."""
    base, component, harness = site(apps_yaml={"import_today": ["sensor.meter"]}, cls=UserImportCloud)
    component.file_discovery_report()
    lines = site_lines(component, harness)
    assert base.args["import_today"] == ["sensor.meter"], base.args.get("import_today")
    assert lines.count("Info: FakeCloud: import_today keeps your apps.yaml value, as the previous automatic configuration did") == 1, lines
    assert not checker_warnings(lines, "FakeCloud"), lines


def record_writes(base):
    """Wrap base.set_arg to keep a copy of every (key, value) written, returning the list."""
    writes = []
    real_set_arg = base.set_arg

    def set_arg(key, value, index=None):
        """Record the write, then make it."""
        writes.append((key, copy.deepcopy(value)))
        real_set_arg(key, value, index=index)

    base.set_arg = set_arg
    return writes


def fail_build():
    """A build_discovery() that fails."""
    raise RuntimeError("build failed")


def total_arrives_in_an_unfiled_cycle(build, opted_in=True):
    """B's load_today arrives in a cycle whose report is not filed (build stands in for build_discovery()), then a good cycle follows."""
    component = FakeCloud(MockBase())
    del component.device_energy[B]["load_today"]
    base, _ = attach_coordinator(component, "fake", {"load_today": ["sensor.user_load"]})
    writes = record_writes(base)
    if opted_in:
        cycle(component)
    else:
        component.file_discovery_report()
    component.device_energy[B]["load_today"] = 1.0
    real_build = component.build_discovery
    component.build_discovery = build
    cycle(component)
    assert component.automatic_config_done
    assert base.args["load_today"] == ["sensor.user_load"], base.args.get("load_today")
    component.build_discovery = real_build
    cycle(component)
    assert base.args["load_today"] == [component.entity(A, "load_today"), component.entity(B, "load_today")], base.args.get("load_today")
    assert ("load_today", None) not in writes, writes


def test_mixin_total_waits_for_a_filed_report():
    """A skip is lifted only once the report the coordinator holds binds the total, so the user's value is never cleared."""
    for build in (fail_build, lambda: None):
        total_arrives_in_an_unfiled_cycle(build)
        total_arrives_in_an_unfiled_cycle(build, opted_in=False)


def test_mixin_opts_in_once():
    """Once opted in, run() asks no more."""
    component = FakeCloud(MockBase())
    opt_ins, refreshes = opt_in_only(component)
    run_async(component.configure_until_done())
    run_async(component.configure_until_done())
    assert opt_ins == [{"skip_settings": ()}], opt_ins
    assert len(refreshes) == 1 and component.after_opt_in_calls == 1, (refreshes, component.after_opt_in_calls)


def test_mixin_asks_until_opted_in():
    """Refused, it asks again each cycle, with one Warn."""
    component = FakeCloud(MockBase())
    refused, _ = opt_in_only(component, answer=False)
    run_async(component.configure_until_done())
    run_async(component.configure_until_done())
    assert not component.automatic_config_done and component.after_opt_in_calls == 0
    accepted, _ = opt_in_only(component)
    run_async(component.configure_until_done())
    assert len(refused) + len(accepted) == 3 and component.automatic_config_done and component.after_opt_in_calls == 1, (refused, accepted)
    unavailable = "Warn: FakeCloud: automatic configuration needs the discovery coordinator, which is not available - no inverter is configured"
    assert component.log_messages.count(unavailable) == 1, component.log_messages


def test_mixin_automatic_off():
    """With automatic off, or nothing to drive, nothing is written."""
    base, component, harness = site(automatic=False)
    assert harness.coordinator.inverter_records("fake"), "the report is filed all the same"
    assert base.args == {}, base.args
    base, component, harness = site(serials=())
    assert base.args == {} and not component.automatic_config_done, base.args


def test_mixin_automatic_config_never_raises():
    """A failure while opting in is logged, not raised."""
    component = FakeCloud(MockBase())

    def broken(**kwargs):
        """Fail as a broken coordinator would."""
        raise RuntimeError("boom")

    component.allow_automatic_config = broken
    assert run_async(component.automatic_config()) is False
    assert run_async(component.automatic_config()) is False
    assert len([line for line in component.log_messages if "boom" in line]) == 1, component.log_messages


def test_mixin_legacy_logging_failure():
    """The previous configuration's lines failing to log stops nothing."""
    component = FakeCloud(MockBase())
    _, refreshes = opt_in_only(component)

    def broken(log=None):
        """Fail."""
        raise RuntimeError("boom")

    component._legacy_bindings = broken
    run_async(component.configure_until_done())
    run_async(component.configure_until_done())
    assert component.automatic_config_done and len(refreshes) == 1 and component.after_opt_in_calls == 1, (refreshes, component.after_opt_in_calls)
    assert len([line for line in component.log_messages if "boom" in line]) == 1, component.log_messages


def test_mixin_after_opt_in_is_retried():
    """A failure in _after_opt_in() is asked again next cycle, repeating no log line."""
    component = FakeCloud(MockBase())
    del component.device_energy[B]["load_today"]
    attach_coordinator(component, "fake")
    calls = []

    async def after_opt_in():
        """Fail twice, then succeed."""
        calls.append(1)
        if len(calls) < 3:
            raise RuntimeError("boom")

    component._after_opt_in = after_opt_in
    cycle(component)
    assert not component.automatic_config_done
    cycle(component)
    assert not component.automatic_config_done
    cycle(component)
    cycle(component)
    assert component.automatic_config_done and len(calls) == 3, calls
    assert len(component.log_messages) == len(set(component.log_messages)), component.log_messages
    assert len([line for line in component.log_messages if "boom" in line]) == 1, component.log_messages


def test_mixin_report_never_raises():
    """A failure working out the options is logged once, not raised."""
    base, component, _ = site()
    before = copy.deepcopy(base.args)
    component.device_energy[B] = None
    component.file_discovery_report()
    component.file_discovery_report()
    assert base.args == before, base.args
    assert len([line for line in component.log_messages if line.startswith("Warn: FakeCloud: could not update")]) == 1, component.log_messages


def test_mixin_report_failure_clears_no_total():
    """With the options failing, a report that stops binding a total (an inverter joining without it) does not clear it."""
    base, component, _ = site(serials=(A,))
    writes = record_writes(base)

    def broken():
        """Fail."""
        raise RuntimeError("boom")

    component.user_energy_totals = broken
    component.device_list = [A, B]
    component.device_energy[B] = {total: 1.0 for total in COMPACT_SETTINGS if total != "load_today"}
    component.file_discovery_report()
    assert base.args["num_inverters"] == 2, "the report is still filed"
    assert base.args["load_today"] == [component.entity(A, "load_today")], base.args.get("load_today")
    assert ("load_today", None) not in writes, writes

    # With the coordinator not taking the all-skipped options either, the report is held back
    base, component, _ = site(serials=(A,))
    before = copy.deepcopy(base.args)

    def refuse(**kwargs):
        """Fail as a broken coordinator would."""
        raise RuntimeError("boom")

    component.allow_automatic_config = refuse
    component.device_list = [A, B]
    component.device_energy[B] = {total: 1.0 for total in COMPACT_SETTINGS if total != "load_today"}
    component.file_discovery_report()
    assert base.args == before, base.args


def test_mixin_device_order_change():
    """A change in the order of device_list moves no inverter."""
    base, component, harness = site()
    before = copy.deepcopy(base.args)
    component.device_list.reverse()
    component.file_discovery_report()
    assert base.args == before, (base.args, before)
    component.check_automatic_config([])
    assert not checker_warnings(site_lines(component, harness), "FakeCloud"), site_lines(component, harness)


def test_mixin_manual_slot_kept():
    """A hand-written GivTCP slot stays slot 0 and the two inverters take slots 1 and 2."""
    apps_yaml = {"num_inverters": 1, "inverter_type": ["GE"], "charge_rate": ["number.givtcp_charge_rate"]}
    base, component, harness = site(apps_yaml=apps_yaml)
    lines = site_lines(component, harness)
    assert base.args["inverter_type"] == ["GE", "FakeCloud", "FakeCloud"] and base.args["num_inverters"] == 3, base.args
    assert base.args["charge_rate"][0] == "number.givtcp_charge_rate", base.args.get("charge_rate")
    assert_matches_legacy(base, component, offset=1)
    assert not checker_warnings(lines, "FakeCloud") and not [line for line in lines if "configured by hand" in line], lines


def test_mixin_own_type_hand_slot_warns():
    """A hand slot of the component's own type that no record took is one Warn naming it."""
    apps_yaml = {"num_inverters": 1, "inverter_type": ["FakeCloud"], "charge_rate": ["number.hand_charge_rate"]}
    base, component, harness = site(serials=(A,), apps_yaml=apps_yaml)
    lines = site_lines(component, harness)
    assert base.args["inverter_type"] == ["FakeCloud", "FakeCloud"], base.args.get("inverter_type")
    expected = "Warn: FakeCloud: inverter slot 0 is configured by hand as FakeCloud beside the FakeCloud inverter(s) discovery configures - if it is the same inverter, remove that slot from apps.yaml, or it is counted and driven twice"
    assert lines.count(expected) == 1, lines


def test_mixin_checker_warns_on_difference():
    """A setting changed after configuring is one Warn naming it at the slot."""
    base, component, _ = site(serials=(A,))
    base.args["reserve"][0] = "number.someone_else"
    warnings = component.check_automatic_config([])
    assert len(warnings) == 1 and "reserve[0]" in warnings[0], warnings
    component.check_automatic_config([])
    assert len(checker_warnings(component.log_messages, "FakeCloud")) == 1, component.log_messages


def test_mixin_checker_leaves_out_a_limited_setting():
    """A device's own limit is not compared: the coordinator takes the lower of it and the user's value, per inverter."""
    base, component, _ = site()
    previous = component._legacy_bindings
    component._legacy_bindings = lambda log=None: dict(previous(log), inverter_reserve_max=40)
    base.args["inverter_reserve_max"] = [45, 40]
    assert component.check_automatic_config([]) == [], component.log_messages


def test_mixin_checker_inverter_without_a_slot():
    """An inverter discovery could give no slot is one Warn naming it, and the component's own check sees the others' slots."""
    serials = tuple("FAKE00000{}".format(index) for index in range(5))
    _, component, harness = site(serials=serials, cls=ExtraCheckCloud)
    lines = site_lines(component, harness)
    assert lines.count("Warn: FakeCloud: discovery gave inverter {} no slot, the previous automatic configuration would configure it".format(serials[4])) == 1, lines
    assert "Warn: FakeCloud: discovery extra check of {}".format([(sn, slot) for slot, sn in enumerate(serials[:4])]) in lines, lines


def test_mixin_checker_never_raises():
    """A failure inside the checker is one Info line and []."""
    component = FakeCloud(MockBase())

    def broken(log=None):
        """Fail."""
        raise RuntimeError("boom")

    component._legacy_bindings = broken
    assert component.check_automatic_config([]) == [] and component.check_automatic_config([]) == []
    assert len([line for line in component.log_messages if line.startswith("Info: FakeCloud: could not compare")]) == 1, component.log_messages


def restarted(base, harness, old):
    """A new instance of old's class on the same Coordinator, not yet run, as Components.restart() builds one: (component, recorded writes).

    It holds what old held; the caller changes what its first poll brought back.
    """
    component = type(old)(base, serials=tuple(old.device_list), automatic=old.automatic, automatic_ignore_pv=old.automatic_ignore_pv)
    component.component_name = "fake"
    harness.register("fake", component)
    return component, record_writes(base)


def energy_totals(base):
    """A copy of the energy totals args hold."""
    return copy.deepcopy({total: base.args.get(total) for total in COMPACT_SETTINGS})


def assert_totals_untouched(base, before, writes):
    """args hold the totals as before, and none was written as None on the way (a clear followed by a rebind)."""
    assert energy_totals(base) == before, (energy_totals(base), before)
    assert not [write for write in writes if write[0] in COMPACT_SETTINGS and write[1] is None], writes


def assert_totals_bound(base, component):
    """Every total is bound to every inverter's own sensor, and the checker has no Warn."""
    for total in COMPACT_SETTINGS:
        assert base.args.get(total) == [component.entity(sn, total) for sn in component.device_list], (total, base.args.get(total))
    assert not checker_warnings(component.log_messages, "FakeCloud"), component.log_messages


def test_mixin_restart_with_nothing_reported():
    """A restarted component whose first poll brings no totals leaves them all bound, then binds them again once it polls."""
    base, old, harness = site()
    before = energy_totals(base)
    component, writes = restarted(base, harness, old)
    component.device_energy = {}
    cycle(component)
    assert_totals_untouched(base, before, writes)
    component.device_energy = {sn: {total: 1.0 for total in COMPACT_SETTINGS} for sn in component.device_list}
    cycle(component)
    assert_totals_untouched(base, before, writes)
    assert_totals_bound(base, component)


def test_mixin_restart_missing_a_total():
    """A restarted component whose first poll leaves one total of one inverter out keeps it bound."""
    base, old, harness = site()
    before = energy_totals(base)
    component, writes = restarted(base, harness, old)
    del component.device_energy[B]["load_today"]
    cycle(component)
    assert_totals_untouched(base, before, writes)
    component.device_energy[B]["load_today"] = 1.0
    cycle(component)
    assert_totals_untouched(base, before, writes)
    assert_totals_bound(base, component)


def test_mixin_restart_keeps_the_users_total():
    """The user's own total, never bound before the restart, keeps its value until a report after it binds every inverter."""
    base, old, harness = site(apps_yaml={"load_today": ["sensor.user_load"]}, setup=lambda c: c.device_energy[B].pop("load_today"))
    before = energy_totals(base)
    assert before["load_today"] == ["sensor.user_load"], before
    component, writes = restarted(base, harness, old)
    del component.device_energy[B]["load_today"]
    cycle(component)
    assert_totals_untouched(base, before, writes)
    component.device_energy[B]["load_today"] = 1.0
    cycle(component)
    assert ("load_today", None) not in writes, writes
    assert_totals_bound(base, component)


def test_mixin_restart_with_a_failed_build():
    """A skip the coordinator holds stays while the new instance has filed no report, even once its poll is complete."""
    base, old, harness = site(apps_yaml={"load_today": ["sensor.user_load"]}, setup=lambda c: c.device_energy[B].pop("load_today"))
    before = energy_totals(base)
    component, writes = restarted(base, harness, old)
    real_build = component.build_discovery
    component.build_discovery = fail_build
    cycle(component)
    cycle(component)
    assert_totals_untouched(base, before, writes)
    component.build_discovery = real_build
    cycle(component)
    assert ("load_today", None) not in writes, writes
    assert_totals_bound(base, component)


def test_mixin_restart_opts_in_again():
    """The new instance opts in itself: _after_opt_in() is awaited once, and its lines are logged."""
    base, old, harness = site()
    component, _ = restarted(base, harness, old)
    assert not component.automatic_config_done
    cycle(component)
    cycle(component)
    assert component.automatic_config_done and component.after_opt_in_calls == 1, component.after_opt_in_calls
    assert component.log_messages.count("FakeCloud: discovery configures the inverters from this component's report") == 1, component.log_messages


def test_mixin_restart_without_reading_the_coordinator():
    """A coordinator that cannot say what it holds raises nothing into run(), and no report is filed over it."""
    base, old, harness = site()
    before = energy_totals(base)
    component, writes = restarted(base, harness, old)
    component.device_energy = {}

    def broken():
        """Fail as a broken coordinator would."""
        raise RuntimeError("boom")

    component.held_skip_settings = broken
    component.file_discovery_report()
    component.file_discovery_report()
    assert_totals_untouched(base, before, writes)
    assert len([line for line in component.log_messages if "boom" in line]) == 1, component.log_messages


def run_discovery_config_tests(my_predbat):
    """Run all shared automatic configuration tests."""
    failed = False
    for test in (
        test_mixin_matches_legacy,
        test_mixin_totals_kept_once_seen,
        test_mixin_totals_all_or_none,
        test_mixin_total_arrives_later,
        test_mixin_inverter_joins_without_a_total,
        test_mixin_ignore_pv,
        test_mixin_user_total_is_whole,
        test_mixin_total_waits_for_a_filed_report,
        test_mixin_user_total_info_line,
        test_mixin_opts_in_once,
        test_mixin_asks_until_opted_in,
        test_mixin_automatic_off,
        test_mixin_automatic_config_never_raises,
        test_mixin_legacy_logging_failure,
        test_mixin_after_opt_in_is_retried,
        test_mixin_report_never_raises,
        test_mixin_report_failure_clears_no_total,
        test_mixin_device_order_change,
        test_mixin_manual_slot_kept,
        test_mixin_own_type_hand_slot_warns,
        test_mixin_checker_warns_on_difference,
        test_mixin_checker_leaves_out_a_limited_setting,
        test_mixin_checker_inverter_without_a_slot,
        test_mixin_checker_never_raises,
        test_mixin_restart_with_nothing_reported,
        test_mixin_restart_missing_a_total,
        test_mixin_restart_keeps_the_users_total,
        test_mixin_restart_with_a_failed_build,
        test_mixin_restart_opts_in_again,
        test_mixin_restart_without_reading_the_coordinator,
    ):
        try:
            test()
        except Exception as e:
            print("  EXCEPTION in {}: {}".format(test.__name__, e))
            traceback.print_exc()
            failed = True
    return failed
