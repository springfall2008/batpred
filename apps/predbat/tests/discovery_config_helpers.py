"""Helpers for testing a component that configures its inverters through discovery_config.DiscoveryConfigMixin.

Each component's mock keeps its own lines in log_messages; the coordinator's are kept by CoordinatorHarness.
"""

import copy

from bindings import INVERT_SETTINGS, SUMMED_SETTINGS, slot_value
from mock_base import CoordinatorHarness, MockBase
from tests.test_discovery_automatic import _summed_ids


def attach_coordinator(component, name, apps_yaml=None):
    """Move component onto a MockBase with a real Coordinator, registered as name; apps_yaml is the snapshot and the starting args. Returns (base, harness)."""
    base = MockBase()
    harness = CoordinatorHarness(base)
    base.args_from_apps_yaml = copy.deepcopy(apps_yaml or {})
    base.args.update(copy.deepcopy(apps_yaml or {}))
    base.apps_yaml_override_warned = set()
    component.base = base
    component.component_name = name
    harness.register(name, component)
    return base, harness


def opt_in_only(component, answer=True):
    """Replace component's coordinator calls (not its setters) with recorders: (opt-in keyword dicts, refresh count list)."""
    opt_ins, refreshes = [], []

    def allow(**kwargs):
        """Record one opt-in and answer as the coordinator would."""
        opt_ins.append(kwargs)
        return answer

    component.allow_automatic_config = allow
    component.held_skip_settings = lambda: None  # Nothing held from a previous instance
    component.refresh_discovery = lambda: refreshes.append(1)
    return opt_ins, refreshes


def apply_legacy(component, keep=()):
    """Write component._legacy_bindings() as its previous automatic_config() did (set_arg_auto, overwrite=False for the names in keep), logging its lines; return the bindings."""
    bindings = component._legacy_bindings(log=component.log)
    for setting, value in bindings.items():
        component.set_arg_auto(setting, value, overwrite=setting not in keep)
    return bindings


def site_lines(component, harness):
    """Every line the site logged: the coordinator's and the component's."""
    return list(harness.log_lines) + list(component.log_messages)


def checker_warnings(lines, name):
    """The checker's Warn lines about differences, for the component whose DISCOVERY_NAME is name."""
    return [line for line in lines if line.startswith("Warn: {}: discovery".format(name))]


def assert_matches_legacy(base, component, offset=0):
    """Every key the previous automatic configuration bound has the same value in args, the component's slots from offset (after the slots configured by hand).

    inverter_reserve_max is left out: discovery applies its own rule to it.
    """
    legacy = component._legacy_bindings()
    assert legacy, "the previous automatic configuration bound nothing"
    count = legacy["num_inverters"]
    for setting, value in legacy.items():
        if setting == "inverter_reserve_max":
            continue
        live = base.args.get(setting)
        if setting in SUMMED_SETTINGS:
            assert _summed_ids(live) == _summed_ids(value), (setting, live, value)
        elif setting == "num_inverters":
            assert live == value + offset, (setting, live, value)
        elif setting == "inverter_type":
            assert list(live)[offset:] == value, (setting, live, value)
        elif setting in INVERT_SETTINGS:
            assert [str(entry).lower() == "true" for entry in value] == [str(slot_value(live, offset + index)).lower() == "true" for index in range(count)], (setting, live, value)
        else:
            assert [slot_value(live, offset + index) for index in range(count)] == value, (setting, live, value)
