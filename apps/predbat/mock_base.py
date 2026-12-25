# -----------------------------------------------------------------------------
# Predbat Home Battery System
# Copyright Trefor Southwell 2026 - All Rights Reserved
# This application maybe used for personal use only and not for commercial use
# -----------------------------------------------------------------------------
# fmt off
# pylint: disable=consider-using-f-string
# pylint: disable=line-too-long
# pylint: disable=attribute-defined-outside-init

"""Shared mock base object for standalone command-line runs of components.

Most component modules (fox, solis, octopus, teslemetry, ...) can be executed directly
from the command line to exercise their API against a live vendor endpoint. Those
harnesses need an object to pass as the ``base`` argument of ComponentBase. MockBase
provides the minimal PredBat base surface that ComponentBase and the components read:
a clock, an in-memory entity store, argument accessors and a logger.

It is deliberately concrete rather than abstract - modules instantiate it directly, and
the few needing extra state subclass it. ``components`` is None by default, so
``ComponentBase.storage`` resolves to None and the disk cache is skipped for a
standalone run. A harness whose component configures inverters through discovery gives
its base a CoordinatorHarness instead, which holds a real discovery Coordinator.
"""

import copy
from datetime import datetime
import json

from utils import normalise_currency_code


class MockHAInterface:
    """Minimal stand-in for the HA interface, used by the standalone CLI harnesses.

    ComponentBase.set_state_external forwards here so components can change Predbat's OWN config
    entities during auto-discovery (e.g. teslemetry turning inverter_hybrid off) - that is the only
    write path that also updates the matching CONFIG_ITEMS value. Without this the harnesses would
    crash on any component that auto-configures a Predbat setting.
    """

    async def set_state_external(self, entity_id, state, attributes=None):
        """Print an external state write instead of applying it."""
        if attributes is None:
            attributes = {}
        print(f"SET EXTERNAL: {entity_id} = {state}")


class MockBase:
    """Minimal stand-in for the PredBat base object, used by the standalone CLI harnesses."""

    def __init__(self, config_root="./temp_predbat", local_tz=None, **kwargs):
        """Initialise the mock with a clock, empty entity/arg stores and the full base attribute superset.

        Surplus keyword arguments are stored into self.args, with None values skipped so an
        unset optional argument stays absent rather than shadowing a caller's default.
        """
        self.local_tz = local_tz if local_tz is not None else datetime.now().astimezone().tzinfo
        self.now_utc = datetime.now(self.local_tz)
        self.now_utc_exact = self.now_utc
        self.midnight_utc = self.now_utc.replace(hour=0, minute=0, second=0, microsecond=0)
        self.minutes_now = self.now_utc.hour * 60 + self.now_utc.minute
        self.prefix = "predbat"
        self.entities = {}
        self.config_root = config_root
        self.plan_interval_minutes = 30
        self.fatal_error = False
        self.had_errors = False
        self.components = None
        self.num_cars = 0
        # As reset() leaves them: no car force-held off by a charger, and none a guest's (see car_charger_control.py)
        self.car_force_hold_until = {}
        self.car_charging_guest = {}
        # As reset() leaves it: no car plan published yet, which charger control waits for under discovery
        self.car_plan_published = None
        # As reset() leaves it: no Axle VPP event is forcing read only
        self.set_read_only_axle = False
        # As PredBat.__init__ leaves it: no cloud source has recorded a load reading time (see note_load_reading() in gecloud.py)
        self.load_reading_at = {}
        self.currency_symbols = "£p"
        self.currency_code = None
        self.arg_errors = {}
        self.args = {key: value for key, value in kwargs.items() if value is not None}
        # What the user wrote in apps.yaml, as PredBat keeps it before any component configures anything: the
        # discovery coordinator and set_arg_auto() decide by it
        self.args_from_apps_yaml = copy.deepcopy(self.args)
        self.apps_yaml_override_warned = set()
        self.apps_yaml_overridden = set()
        self.ha_interface = MockHAInterface()

    def get_currency_code(self):
        """As PredBat.get_currency_code() with no Home Assistant: the apps.yaml currency_code, or None"""
        self.currency_code = normalise_currency_code(self.args.get("currency_code"))
        return self.currency_code

    def log(self, message, quiet=True):
        """Print a timestamped log line.

        Accepts the real Hass.log's quiet keyword for signature compatibility with callers
        that pass it; the mock always prints regardless of its value.
        """
        print(f"[{datetime.now().strftime('%H:%M:%S')}] {message}")

    def get_state_wrapper(self, entity_id=None, default=None, attribute=None, refresh=False, required_unit=None, raw=False):
        """Return a stored entity state, one of its attributes, or the whole record when raw is set; every record with no entity id, as PredBat does."""
        if entity_id is None:
            return self.entities
        entity = self.entities.get(entity_id, {})
        if raw:
            return entity
        if attribute is not None:
            return entity.get("attributes", {}).get(attribute, default)
        return entity.get("state", default)

    def resolve_arg_re(self, arg, arg_value, state_keys):
        """Resolve re: patterns with PredBat's own method; returns (matched, value)."""
        # Imported here so the command-line runs that never resolve a pattern do not load it
        from userinterface import UserInterface

        return UserInterface.resolve_arg_re(self, arg, arg_value, state_keys)

    def set_state_wrapper(self, entity_id, state, attributes=None, app=None, required_unit=None):
        """Store an entity's state and attributes in memory.

        Accepts both app and required_unit because the component modules disagree on which
        one they pass, and ComponentBase.set_state_wrapper forwards required_unit.
        """
        self.entities[entity_id] = {"state": state, "attributes": attributes or {}}

    def dashboard_item(self, entity_id, state=None, attributes=None, app=None):
        """Print a published entity and store it.

        The options list is elided in a copy of the attributes, so the caller's dict - which
        is then stored verbatim - is never mutated.
        """
        print(f"ENTITY: {entity_id} = {state}")
        if attributes:
            print_attrs = dict(attributes)
            if "options" in print_attrs:
                print_attrs["options"] = "..."
            print(f"  Attributes: {json.dumps(print_attrs, indent=2, default=str)}")
        self.set_state_wrapper(entity_id, state, attributes)

    def get_arg(self, arg, default=None, indirect=True, combine=False, attribute=None, index=None, domain=None, can_override=True, required_unit=None):
        """Return a configured argument, falling back to the caller's default."""
        return self.args.get(arg, default)

    def set_arg(self, key, value, index=None):
        """Record an argument set by automatic_config, printing it with any referenced entity's state.

        Matches userinterface.py's Fetch.set_arg: a None value deletes the whole key rather than
        storing it (even with an index), so a later get_arg(key, default) falls back to the
        caller's default instead of returning None. With an index the list is padded with None
        and that entry written, as the discovery coordinator writes one inverter slot; otherwise
        the value replaces the key's.
        """
        if value is None:
            self.args.pop(key, None)
        elif index is not None:
            if key not in self.args:
                self.args[key] = []
            while len(self.args[key]) <= index:
                self.args[key].append(None)
            self.args[key][index] = value
        else:
            self.args[key] = value
        if isinstance(value, str) and "." in value:
            state = self.get_state_wrapper(value, default=None)
        elif isinstance(value, list):
            # Every entry's state, position for position: in a mixed fleet the first entity can
            # legitimately read 0 while a later one carries the value, e.g. PV on a battery-less
            # string inverter listed after the battery inverter (issue #5279)
            if any(isinstance(item, str) and "." in item for item in value):
                state = [self.get_state_wrapper(item, default=None) if isinstance(item, str) and "." in item else "n/a" for item in value]
            else:
                state = "n/a []"
        else:
            state = "n/a"
        print(f"Set arg {key}{'' if index is None else f'[{index}]'} = {value} (state={state})")

    def get_ha_config(self, name, default):
        """Return (None, default) - a standalone run has no Home Assistant config, so as PredBat does for a name it does not know."""
        return None, default

    def get_history_wrapper(self, entity_id, days=30, required=True, tracked=True):
        """Return None - a standalone run has no Home Assistant recorder, matching PredBat's no-interface path."""
        return None

    def octopus_smart_control_off(self, car_n, save=True):
        """Return False - a standalone run has no Octopus Smart Control switch to read, so it is never off."""
        return False

    def car_dispatch_list(self, entity_id, attribute):
        """Return the attribute when it is a list, else None - a standalone run has no camelCase spelling to fall back on."""
        value = self.get_state_wrapper(entity_id, attribute=attribute)
        return value if isinstance(value, list) else None

    def car_planned_slot_entity(self, car_n, slot):
        """Return None - a standalone run reads no octopus_intelligent_planned_slot sensor."""
        return None

    def call_notify(self, message):
        """Print a notification message."""
        print(f"NOTIFY: {message}")

    def record_status(self, message, debug="", had_errors=False, notify=False, extra=""):
        """Print a status record and track the error flag."""
        print(f"STATUS: {message}" + (f" ({debug})" if debug else ""))
        if had_errors:
            self.had_errors = True


class CoordinatorHarness:
    """Stand-in for components.Components in a command-line run: a real discovery Coordinator and the components registered with it.

    Built on a MockBase before any component is constructed - it becomes base.components and wraps
    base.log, which components copy at construction, so every line logged through the base is also kept
    in log_lines for the run's review. register() makes a component reachable through get_component(),
    which is how the coordinator finds the check_automatic_config() it calls after a configure pass.
    """

    def __init__(self, base, components=None):
        """Wrap base.log, build the real Coordinator on base and register this harness as base.components."""
        # Imported here so the many command-line runs that never use a coordinator do not load it
        from coordinator import Coordinator

        self.base = base
        self.log_lines = []
        real_log = base.log

        def log(message, *args, **kwargs):
            """Keep the line for the review, then log it as the base does."""
            self.log_lines.append(message)
            return real_log(message, *args, **kwargs)

        base.log = log
        base.components = self
        self.coordinator = Coordinator(base)
        self.components = dict(components or {})

    def register(self, name, component):
        """Make component reachable as name."""
        self.components[name] = component

    def get_all(self):
        """Every registered component name."""
        return sorted(self.components)

    def get_component(self, name):
        """The registered component, None when unknown."""
        return self.components.get(name)

    def is_active(self, name):
        """Whether the named component is registered."""
        return self.components.get(name) is not None

    def is_alive(self, name):
        """Same as is_active: a command-line run has no component threads."""
        return self.is_active(name)

    def load_error(self, name):
        """Never a load error: components are registered already built."""
        return None
