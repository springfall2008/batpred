# -----------------------------------------------------------------------------
# Predbat Home Battery System
# Copyright Trefor Southwell 2026 - All Rights Reserved
# This application maybe used for personal use only and not for commercial use
# -----------------------------------------------------------------------------
# fmt off
# pylint: disable=consider-using-f-string
# pylint: disable=line-too-long
# pylint: disable=attribute-defined-outside-init


"""Abstract base class for all PredBat components.

Provides standardised lifecycle management (initialise, start, stop),
health monitoring with exponential backoff on startup failures, error
counting, and delegation to the main PredBat instance for HA operations.
All component types (HAInterface, WebInterface, SolarAPI, etc.) inherit
from this class.
"""

from abc import ABC, abstractmethod
from copy import deepcopy
from datetime import datetime, timezone

from utils import clock_change_minutes, minutes_since_midnight
import aiohttp
import asyncio
import math
import sys
import time
import traceback

# A component whose COMPONENT_LIST entry sets "align_minute" runs this many seconds past each
# wall-clock minute boundary, rather than every 60 seconds from whenever its process started. The
# margin makes sure a minute-resolution clock read inside run() has already moved on to the new minute.
ALIGN_MINUTE_OFFSET_SECONDS = 1

# Components typically come up in milliseconds, so the previous 1s poll spent nearly all of a
# start-up wait asleep after the component was already live. Polling ten times a second makes
# start-up feel immediate for no meaningful cost - one cheap flag check per tick. The wait is
# bounded by a monotonic deadline rather than by counting ticks, so `timeout` stays honest in
# seconds however often the flag is checked.
API_START_POLL_SECONDS = 0.1

# on_component_loop(): how often a caller waiting on a hand-over checks that the component's loop
# is still running, so a component stopped under it is noticed within about this many seconds.
COMPONENT_LOOP_HANDOVER_POLL = 1

# Factory new_http_session() calls in place of aiohttp.ClientSession, or None for the default.
# Set it with set_http_session_factory().
_http_session_factory = None


def set_http_session_factory(factory):
    """Install the process-wide factory that new_http_session() (and so ComponentBase.http_session()) uses.

    This is the fallback for every component in the process. A host running several PredBat
    instances in one process, or a test that needs two components to have separate sessions, sets
    base.http_session_factory instead: ComponentBase.http_session() prefers that over this global.

    The factory is called with the same keyword arguments as aiohttp.ClientSession and must return
    an object components can use as they use aiohttp.ClientSession: an async context manager with
    close() and a closed attribute, and request methods returning aiohttp-style response context
    managers (get(), post(), put(), patch(), delete(), request()), plus ws_connect() for the
    components that open a websocket (Hypervolt). A test fake needs whatever subset the component
    under test calls. The caller owns what it
    returns and closes it exactly as it closes its own session today, so a factory that shares one
    connection pool between components should hand out sessions that do not own the pool (for
    example aiohttp.ClientSession(connector=shared, connector_owner=False)). Tests can use it to
    give every component a fake session.

    Pass None to restore the default, a new aiohttp.ClientSession per call.
    """
    global _http_session_factory
    _http_session_factory = factory


def new_http_session(**kwargs):
    """Return a new HTTP session for the caller to own and close.

    By default this is aiohttp.ClientSession(**kwargs), looked up when called so that code patching
    aiohttp.ClientSession still takes effect. A factory installed with set_http_session_factory()
    is used instead when set. This is the process-wide path and ignores base.http_session_factory;
    components call self.http_session(), which honours that per-instance override first, and hand
    that bound method to the API clients they own.
    """
    factory = _http_session_factory
    if factory is None:
        return aiohttp.ClientSession(**kwargs)
    return factory(**kwargs)


def telemetry_number(value):
    """Return a finite numeric measurement, never a boolean or coerced missing default."""
    if isinstance(value, bool) or not isinstance(value, (int, float, str)):
        return None
    try:
        number = float(value)
        return number if math.isfinite(number) else None
    except (ValueError, TypeError, OverflowError):
        return None


def telemetry_time(value, unit="seconds"):
    """Decode an aware ISO time or an epoch measurement, returning None when unknown.

    unit is seconds, milliseconds or auto (milliseconds for epochs at least 10**11).
    This parses provenance only; freshness thresholds and clock-skew policy belong to hosts.
    """
    try:
        if isinstance(value, str) and not value.isdigit():
            stamp = datetime.fromisoformat(value[:-1] + "+00:00" if value.endswith("Z") else value)
            return stamp if stamp.utcoffset() is not None else None
        number = telemetry_number(value)
        if number is None or number <= 0:
            return None
        if unit == "milliseconds" or (unit == "auto" and number >= 10**11):
            number /= 1000
        return datetime.fromtimestamp(number, timezone.utc)
    except (ValueError, TypeError, OverflowError, OSError):
        return None


def observe_telemetry(component, build):
    """Run build() to report telemetry, only when the component has an observer, and never let it raise.

    build holds code that exists only to describe a response to the observer. The observer is read with
    getattr, so a plain stand-in without the attribute is skipped. A failure is logged per failure
    by type, as the vendor data or the observer may put secrets in the text, and the poll carries on.
    """
    if getattr(component, "telemetry_observer", None) is None:
        return
    try:
        build()
    except Exception as exc:
        component.log("Warn: Component telemetry observation failed ({})".format(type(exc).__name__))


def _base_override(component, name):
    """Return the per-instance override base.<name> of a component, or None when its base has none.

    A mock base answers every attribute lookup, so on a mock base only an attribute that was
    explicitly set on it counts; one it made up on the fly does not. A real base is read with a
    normal lookup, so a class attribute or property works. A plain function rather than a method
    so that test doubles borrowing ComponentBase.http_session without inheriting still work.

    unittest.mock is looked up in sys.modules rather than imported: a mock base can only exist once
    a test has imported it, and importing it in production costs about 6 MB of idle memory.
    """
    base = getattr(component, "base", None)
    if base is None:
        return None
    mock_module = sys.modules.get("unittest.mock")
    if mock_module is not None and isinstance(base, mock_module.NonCallableMock) and name not in vars(base):
        return None
    return getattr(base, name, None)


def writes(func):
    """Mark a component method as one that sends a write to the device or vendor.

    Only sets an attribute; the method itself is returned unchanged and behaves exactly as before.
    ComponentBase.write_methods() lists the marked methods, so tests and hosts can see which
    methods change device or account state without reading their code. Mark the method that issues
    the write (a control call, or an event handler that sends one), not the loop that calls it, and
    mark an override again: overriding a marked method without @writes unmarks it. The inverter,
    gateway and car charger components are marked; a component with no marked method may still
    write, so an empty listing is not proof that it sends none.
    """
    func.__predbat_writes__ = True
    return func


def note_apps_yaml_override(base, log, arg, value, overwrite):
    """ComponentBase.note_apps_yaml_override() for a caller that is not a component (the discovery coordinator): the same lines and once-per-key record."""
    raw_args = getattr(base, "args_from_apps_yaml", None) or {}
    raw_value = raw_args.get(arg)
    user_configured = raw_value is not None and raw_value != value
    overridden = getattr(base, "apps_yaml_overridden", None)
    if user_configured and overwrite and overridden is not None:
        overridden.add(arg)
    warned = getattr(base, "apps_yaml_override_warned", None)
    if user_configured and warned is not None and arg not in warned:
        warned.add(arg)
        if overwrite:
            # car_charging_energy once also listed other loads, so removing the entry can be the wrong advice:
            # Fetch's car_charging_energy_check() names each entry auto-discovery dropped, from apps_yaml_overridden (#6769)
            if arg != "car_charging_energy":
                log(f"Note: apps.yaml sets '{arg}: {raw_value}' but auto-discovery is using '{value}' instead - auto-discovery wins for this setting; remove the apps.yaml entry to avoid this message")
        else:
            log(f"Info: apps.yaml sets '{arg}: {raw_value}' - keeping your apps.yaml setting rather than auto-discovering '{value}'")
    return user_configured


class ComponentBase(ABC):
    """
    Base class for all Predbat components.

    This class defines a standard interface that all components should implement,
    providing consistent lifecycle management, health monitoring, and event handling.

    Components can inherit from this class to gain:
    - Standardized startup/shutdown interface
    - Health check and monitoring capabilities
    - Event handling framework
    - Common logging infrastructure

    Attributes:
        base: Reference to the main Predbat base object
        log: Logging function from the base object
        api_started: Flag indicating whether the component has successfully started
        api_stop: Flag to signal the component to stop
        last_success_timestamp: Timestamp of the last successful operation
        component_name: Registry key this component is filed under (e.g. "givtcp"), set by
            Components.initialize(); falls back to the class name for a component built outside
            the registry (the standalone CLI harnesses), so report_discovery() always has a name.
    """

    # Seconds inverter.py waits between writing a setting and reading it back. The component owns the
    # entities, so it owns this timing; INVERTER_DEF's write_and_poll_sleep is 2 for every cloud type and
    # 10 for the GivEnergy types (GivTCP and GE Cloud override it). See coordinator.inverter_definition().
    WRITE_AND_POLL_SLEEP = 2

    # How inverter.py retries a write that did not stick. None and False leave inverter.py's own
    # defaults in place; a component whose INVERTER_DEF row sets write_max_retry/write_backoff (only
    # GWMQTT) overrides these so its discovery record can rebuild the row.
    WRITE_MAX_RETRY = None
    WRITE_BACKOFF = False

    # Declared on the class, not only assigned in __init__, so they exist even on a component built
    # without it - the test harnesses construct components with Cls.__new__(Cls) to exercise one
    # method in isolation. refresh_discovery() must not be able to raise on such an instance: an
    # AttributeError escaping run() is exactly the degradation an observer is forbidden to cause.
    component_name = None
    _discovery_report = None

    @property
    def telemetry_observer(self):
        """Return the optional per-instance observer, ignoring attributes invented by mocks."""
        return _base_override(self, "component_telemetry_observer")

    def report_telemetry(self, device_id, values, *, source, sample_time=None, updated_fields=(), fallback=False):
        """Observe applied telemetry without changing component health or freshness policy.

        An optional synchronous base.component_telemetry_observer receives one detached dict.
        values uses component field names and units (vendor variables for Fox). updated_fields
        identifies fields accepted from this response, never fields held from an earlier response
        or defaults. Derived fields count only when all their inputs arrived in this response.
        held_fields is the remainder, including unknown placeholders. sample_time is an aware
        vendor datetime or None when unknown, never a timestamp inferred from changed values.
        received_at (UTC) and received_monotonic describe receipt in this process, not device
        freshness. Replays are reported too: value validation, ordering and age thresholds belong
        to the observer, since accepted vendor fields can also carry categorical states.
        No observer means no work. Its failure must not affect polling, publication or health.
        """
        try:
            observer = self.telemetry_observer
            if observer is None:
                return
            updated = set(updated_fields) & set(values)
            observer(
                {
                    "component": self.component_name or type(self).__name__,
                    "device_id": device_id,
                    "source": source,
                    "sample_time": sample_time,
                    "received_at": datetime.fromtimestamp(self.wall_time(), timezone.utc),
                    "received_monotonic": self.monotonic(),
                    "values": deepcopy(values),
                    "updated_fields": frozenset(updated),
                    "held_fields": frozenset(set(values) - updated),
                    "fallback": fallback,
                }
            )
        except Exception as exc:
            # Exception text may contain vendor data or credentials supplied by the observer.
            self.log("Warn: Component telemetry observer failed ({})".format(type(exc).__name__))

    def __init__(self, base, **kwargs):
        """
        Initialise the component base.

        Args:
            base: The main Predbat base object providing system-wide services
        """
        self.base = base
        self.log = base.log
        self.api_started = False
        self.api_stop = False
        self.last_success_timestamp = None
        self.local_tz = base.local_tz
        self.prefix = base.prefix
        self.args = base.args
        self.count_errors = 0
        self.run_timeout = 60 * 60  # Default run time in seconds, can be overridden by subclasses
        # Overridden with the registry key by Components.initialize() once this component is
        # constructed through the registry; a component built directly (the standalone CLI
        # harnesses) keeps this class-name fallback instead.
        self.component_name = self.__class__.__name__
        # Overridden from the registry entry's "align_minute" by Components.initialize(); see start().
        self.align_minute = False
        # The event loop start() is running on, or None before it has started; see on_component_loop().
        self.component_loop = None
        self.initialize(**kwargs)

    @abstractmethod
    def initialize(self, **kwargs):
        """
        Additional initialisation for subclasses.

        Subclasses can override this method to perform any additional setup
        required during initialisation.
        """
        pass

    def http_session(self, **kwargs):
        """Return a new HTTP session for this component to own and close.

        Takes the same keyword arguments as aiohttp.ClientSession (timeout, headers and so on) and,
        by default, returns aiohttp.ClientSession(**kwargs). The factory is chosen in this order:
        base.http_session_factory when the owning base has one set (a host running several PredBat
        instances in one process, or a test, uses this to give each instance its own sessions), then
        the process-wide factory from set_http_session_factory(), then aiohttp.ClientSession.
        """
        factory = _base_override(self, "http_session_factory")
        if factory is not None:
            return factory(**kwargs)
        return new_http_session(**kwargs)

    def mqtt_client(self, **kwargs):
        """Return a new MQTT client for this component to use as an async context manager.

        Takes the same keyword arguments as aiomqtt.Client (hostname, port, username, tls_context and
        so on) and, by default, returns aiomqtt.Client(**kwargs), looked up when called so that code
        patching aiomqtt.Client still takes effect. base.mqtt_client_factory is used instead when the
        owning base has one set (a host running several PredBat instances in one process, or a test,
        uses this to give each instance its own fake broker connection). aiomqtt is optional: without
        it and without a factory this raises ImportError.
        """
        factory = _base_override(self, "mqtt_client_factory")
        if factory is not None:
            return factory(**kwargs)
        try:
            import aiomqtt
        except ImportError as exc:
            raise ImportError("MQTT support requires the 'aiomqtt' package: pip install aiomqtt") from exc
        return aiomqtt.Client(**kwargs)

    def _clock(self):
        """Return base.component_clock when the owning base has one set, else None (an attribute a mock base only invents is ignored; one set explicitly is used)."""
        return _base_override(self, "component_clock")

    def monotonic(self):
        """Return a monotonic time in seconds, for measuring intervals that must not follow wall-clock jumps.

        Uses base.component_clock.monotonic() when the owning base has a clock set (an object with monotonic(),
        time() and an async sleep(seconds); a test uses a virtual one so no real waiting happens),
        else time.monotonic(), looked up when called.
        """
        clock = self._clock()
        if clock is not None:
            return clock.monotonic()
        return time.monotonic()

    def wall_time(self):
        """Return the wall-clock time as seconds since the epoch (a float), for timestamps.

        Uses base.component_clock.time() when the owning base has a clock set, else time.time(), looked up when called.
        """
        clock = self._clock()
        if clock is not None:
            return clock.time()
        return time.time()

    async def sleep(self, seconds):
        """Sleep for the given number of seconds.

        Awaits base.component_clock.sleep(seconds) when the owning base has a clock set, else asyncio.sleep(seconds),
        looked up when called so that code patching asyncio.sleep still takes effect.
        """
        clock = self._clock()
        if clock is not None:
            await clock.sleep(seconds)
        else:
            await asyncio.sleep(seconds)

    @classmethod
    def write_methods(cls):
        """Return the sorted names of this class's methods marked with @writes.

        An override is judged on its own: overriding a marked method without @writes unmarks it.
        Only marked methods are listed: an empty result means none are marked, not that the
        component never writes (see writes()).
        """
        names = []
        for name in dir(cls):
            if getattr(getattr(cls, name, None), "__predbat_writes__", False):
                names.append(name)
        return sorted(names)

    def dashboard_item(self, entity, state, attributes, app=None):
        """
        Create a dashboard item representation.
        """
        return self.base.dashboard_item(entity, state, attributes, app=app)

    def request_replan(self, reason):
        """
        Ask for the plan to be recomputed on the next 15 second tick, for a component whose data has just
        changed in a way the plan depends on - rather than waiting for the next scheduled cycle.

        Sets only update_pending, not plan_valid, so the recompute still weighs the current plan against the
        new one (metric_min_improvement_plan). Components call this rather than setting base.update_pending.
        """
        self.log("{}: {}, requesting a replan".format(self.component_name, reason))
        self.base.update_pending = True

    def get_ha_config(self, name, default):
        """
        Retrieve a Home Assistant configuration value from the base system.
        """
        return self.base.get_ha_config(name, default)

    def set_arg(self, arg, value):
        """
        Set a configuration argument in the base system.
        """
        return self.base.set_arg(arg, value)

    def expose_config(self, name, value, **kwargs):
        """
        Write a setting the user can change in Home Assistant, as PredBat.expose_config() does.

        get_arg() reads these from the UI before apps.yaml, so set_arg() would not change them.
        """
        return self.base.expose_config(name, value, **kwargs)

    def set_arg_auto(self, arg, value, overwrite=True):
        """
        Like set_arg(), but for auto-discovery code (typically automatic_config()) binding an
        apps.yaml key to an auto-discovered entity/value.

        With overwrite=True (the default) auto-discovery wins and replaces whatever the user set,
        which is what every caller did before this option existed. Silently discarding an explicit
        apps.yaml entry left no way to notice (issue #4494 follow-up discussion, PR #4500), so a
        one-time note per key is logged when that happens.

        With overwrite=False the user's own apps.yaml entry wins and is left exactly as written;
        auto-discovery still fills the key in when the user set nothing. Callers use this for keys
        whose recorder HISTORY Predbat reads rather than just their current state - repointing one
        of those at a sensor Predbat has only just created throws that history away, which for the
        daily energy totals the load model is built from means planning against no history at all
        until the days build back up.

        Either way the decision is per key, and neither message repeats for the same key.
        """
        user_configured = self.note_apps_yaml_override(arg, value, overwrite)
        if user_configured and not overwrite:
            # Deliberately not calling set_arg() at all - the user's own value is already in self.args
            return None
        return self.set_arg(arg, value)

    def note_apps_yaml_override(self, arg, value, overwrite):
        """
        Whether the user's apps.yaml sets arg to something other than the auto-discovered value, logging that once per key.

        The note set_arg_auto() gives: with overwrite, that auto-discovery wins; without, that the user's value is kept.
        For a caller that decides which value wins some other way (GE Cloud, whose kept settings the discovery coordinator
        keeps), so the user sees the same line and it shares set_arg_auto()'s once-per-key record. Writes nothing.
        """
        return note_apps_yaml_override(self.base, self.log, arg, value, overwrite)

    def apps_yaml_value(self, arg):
        """The raw value the user's apps.yaml gives arg - the snapshot set_arg_auto() decides by - or None.

        None when apps.yaml does not set it. Read only.
        """
        return self.base.args_from_apps_yaml.get(arg)

    def user_set_arg(self, other_args):
        """
        Return the first of other_args the user's own apps.yaml sets, or None.

        Read-only: it binds and logs nothing. It is the check set_arg_unless_user_set() applies, exposed so a component can
        describe what it would bind (for discovery) with exactly the same test, rather than repeating it.
        """
        raw_args = getattr(self.base, "args_from_apps_yaml", None) or {}
        for other in other_args:
            if raw_args.get(other) is not None:
                return other
        return None

    def user_fixed_arg(self, arg):
        """
        Return True if the user's own apps.yaml sets `arg` to a fixed value (a number, a sensor name), False if it is unset or a "re:" pattern.

        A "re:" pattern is auto-discovery, which is what the shipped templates use for settings such as metric_standing_charge, so it does not
        count as the user choosing a value and the component may still bind it. Read-only: it binds and logs nothing.
        """
        raw_value = (getattr(self.base, "args_from_apps_yaml", None) or {}).get(arg)
        if raw_value is None:
            return False
        return not (isinstance(raw_value, str) and raw_value.startswith("re:"))

    def set_arg_unless_user_set(self, arg, value, other_args):
        """
        Like set_arg(), for auto-discovery code binding `arg` when the user may have chosen a different apps.yaml key to
        supply the same thing from another source. set_arg_auto() only compares a key with itself, so it cannot see that.

        If the user's own apps.yaml sets any of other_args, `arg` is left alone, so the user's choice is not silently
        out-ranked by the auto-discovered one, and a note is logged once. Otherwise `arg` is bound exactly as set_arg() does.

        :param arg: The apps.yaml key to bind
        :param value: The auto-discovered value
        :param other_args: apps.yaml keys that, when the user has set one, mean `arg` must not be bound
        :return: True if `arg` was bound, False if it was left alone
        """
        user_arg = self.user_set_arg(other_args)
        if user_arg:
            raw_args = getattr(self.base, "args_from_apps_yaml", None) or {}
            warned = getattr(self.base, "apps_yaml_override_warned", None)
            warn_key = "unless_user_set:" + arg
            if warned is not None and warn_key not in warned:
                warned.add(warn_key)
                self.log(f"Info: apps.yaml sets '{user_arg}: {raw_args[user_arg]}' - keeping your apps.yaml setting rather than auto-discovering '{arg}: {value}'")
            return False
        self.set_arg(arg, value)
        return True

    def get_arg(self, arg, default=None, indirect=True, combine=False, attribute=None, index=None, domain=None, can_override=True, required_unit=None):
        """
        Retrieve a configuration argument from the base system.
        """
        return self.base.get_arg(arg, default=default, indirect=indirect, combine=combine, attribute=attribute, index=index, domain=domain, can_override=can_override, required_unit=required_unit)

    def car_rate_capped(self, car_n, rate):
        """
        Return rate (kW) limited to car car_n's own maximum charge rate (car_charging_max_rate), as Fetch caps it.
        """
        return self.base.car_rate_capped(car_n, rate)

    def car_arg_configured(self, arg, car_n, entity=False):
        """
        Whether apps.yaml sets arg for car car_n, as Fetch.car_arg_configured() decides - with entity, only when it
        names an entity rather than a fixed value.
        """
        return self.base.car_arg_configured(arg, car_n, entity=entity)

    def update_success_timestamp(self):
        """Update the last success timestamp to the current time"""
        self.last_success_timestamp = datetime.now(timezone.utc)

    def report_discovery(self, report):
        """Report what this component discovered to the discovery catalogue.

        Silently does nothing when there is no coordinator - the standalone CLI harnesses run a
        component against a MockBase with no registry at all.
        """
        components = getattr(self.base, "components", None)
        coordinator = getattr(components, "coordinator", None) if components else None
        if coordinator:
            coordinator.report(self.component_name or type(self).__name__, report)

    def _coordinator(self):
        """The discovery coordinator, or None when there is none: a standalone CLI harness runs a component against a MockBase with no registry."""
        components = self.base.components
        return components.coordinator if components else None

    def discovery_inverter_records(self, source):
        """A copy of the validated inverter records source last reported to discovery, in report order (see Coordinator.inverter_records()).

        [] when there is no coordinator (a standalone CLI harness with no CoordinatorHarness).
        """
        coordinator = self._coordinator()
        if not coordinator:
            return []
        return coordinator.inverter_records(source)

    def discovery_slot_map(self):
        """A copy of the coordinator's {device_id: slot} from its last automatic configuration pass (see Coordinator.slot_map).

        {} when there is no coordinator, as for discovery_inverter_records(), or before any pass has given a slot.
        """
        coordinator = self._coordinator()
        if not coordinator:
            return {}
        return dict(coordinator.slot_map)

    def discovery_standby(self):
        """This component's standby entries from the coordinator's last pass: records another source configures instead (see Coordinator.standby_records()).

        [] when there is no coordinator.
        """
        coordinator = self._coordinator()
        if not coordinator:
            return []
        return coordinator.standby_records(self.component_name)

    def allow_automatic_config(self, skip_settings=(), keep_user_settings=(), include_pv_only=False, reset_settings=(), match_account_ids=False, match_own_entities=False):
        """Ask the coordinator to configure this component's inverters; returns whether it will (see Coordinator.allow_automatic()).

        False when there is no coordinator - a standalone CLI harness with no CoordinatorHarness. On False nothing
        configures this component's inverters.
        """
        coordinator = self._coordinator()
        if not coordinator:
            return False
        return coordinator.allow_automatic(
            self.component_name, skip_settings=skip_settings, keep_user_settings=keep_user_settings, include_pv_only=include_pv_only, reset_settings=reset_settings, match_account_ids=match_account_ids, match_own_entities=match_own_entities
        )

    def allow_automatic_charger_config(self, **options):
        """Ask the coordinator to write this component's chargers into the car settings; returns whether it will (see Coordinator.allow_automatic_chargers()).

        False when there is no coordinator, as for allow_automatic_config().
        """
        coordinator = self._coordinator()
        if not coordinator:
            return False
        return coordinator.allow_automatic_chargers(self.component_name, **options)

    def discovery_charger_car(self, device_id):
        """(car, when given) for one of this component's chargers, or None when it has not been told (see Coordinator.charger_car())."""
        coordinator = self._coordinator()
        if not coordinator:
            return None
        return coordinator.charger_car(self.component_name, device_id)

    def discovery_car_pass_failed(self):
        """Whether the coordinator's last car pass was undone, so the car settings are not yet what they will be (see Coordinator.car_pass_failed())."""
        coordinator = self._coordinator()
        return bool(coordinator) and coordinator.car_pass_failed()

    def held_skip_settings(self):
        """The skip_settings the coordinator holds for this component, None when it has not opted in or there is no coordinator (see Coordinator.automatic_skip_settings()).

        The coordinator outlives the component, so after a restart a new instance finds the previous one's here.
        """
        coordinator = self._coordinator()
        if not coordinator:
            return None
        return coordinator.automatic_skip_settings(self.component_name)

    def refresh_discovery(self):
        """Rebuild this component's discovery report and file it if it has moved on.

        Call unconditionally once per run() cycle. A component opts in by defining
        build_discovery(), returning the report dict, or None when it has not discovered enough to
        describe yet (no serial, no account) - a component with no build_discovery() is a no-op.

        This is the whole reporting loop, so that a reporter only has to write the part that is
        actually its own. Four rules the reporters are otherwise each expected to remember are
        structural here instead:

        - The report is rebuilt and compared IN FULL on every call, never keyed on a hand-maintained
          snapshot of whatever build_discovery() happens to read. A key has to be kept in step with
          the build by hand, and when it drifts the symptom is a report frozen in its first,
          incomplete state for the life of the process - the endpoint that had not yet decoded its
          serial, the entity Home Assistant had not published yet. Comparing the built report cannot
          drift, and needs no completeness check either: a report that fills in later simply differs
          from the stored one and replaces it. Builds are dict work over data already in hand and
          run() is called about once a minute, so rebuilding to compare costs nothing measurable,
          and report() is still only reached when something actually moved.
        - The marker advances only after the report has been filed, and never on the failure path,
          so a transient failure is retried on the next cycle instead of being lost. This is why the
          call belongs OUTSIDE any one-shot "if first:" gate: "first" is a start()-local that flips
          to False forever the instant run() returns True, so a single failed cycle inside it can
          never be retried.
        - A car pass of the coordinator's that failed is run again by the next cycle of any component with
          chargers in it (Coordinator.retry_car_pass()), as an unchanged report would not bring another.
        - A failure is caught and logged here, never raised. An observer must not be able to degrade
          the health of the component it observes: an exception escaping run() withholds
          update_success_timestamp() and eventually pushes a healthy component toward unhealthy.
          Logged only, never non_fatal_error_occurred(): that sets base.had_errors, which makes
          update_pred() skip record_status() and suppress the run notification, so a purely
          observational side channel would be changing Predbat's user-visible status (see solis.py's
          own comment on the same trap).
        """
        build = getattr(self, "build_discovery", None)
        if build is None:
            return
        try:
            report = build()
            if report is None:
                return
            if report == self._discovery_report:
                coordinator = self._coordinator()
                if coordinator:
                    coordinator.retry_car_pass(self.component_name)
                return
            self.report_discovery(report)
            self._discovery_report = report
        except Exception as e:
            self.log("Warn: {}: failed to report discovery for the catalogue: {}".format(self.component_name or type(self).__name__, e))

    def discovery_entities(self, descriptors):
        """Keep only the entity descriptors Home Assistant has actually seen.

        `descriptors` maps a Predbat standard control name to its descriptor dict, each carrying at
        least an "entity_id". An entity spec describes what a component CAN publish, not what it HAS
        published on this install with this firmware - most reporters publish a good part of theirs
        conditionally - so the catalogue must never claim an entity exists that Home Assistant has
        never seen. Checking the state store is also what keeps this true across a restart
        mid-cycle, where a spec would still claim everything.
        """
        return {name: descriptor for name, descriptor in descriptors.items() if self.get_state_wrapper(descriptor["entity_id"]) is not None}

    @property
    def currency_symbols(self):
        """Get the currency symbols from the base system"""
        return self.base.currency_symbols

    @property
    def currency_code(self):
        """Get the ISO currency code the last plan cycle resolved, or None; never calls Home Assistant"""
        return self.base.currency_code

    @property
    def arg_errors(self):
        """Get the argument errors from the base system"""
        return self.base.arg_errors

    @property
    def marginal_time_offsets(self):
        """Get the marginal cost window offsets (minutes from now) used for the published matrix"""
        return self.base.marginal_time_offsets

    @property
    def now_utc(self):
        """Get the current time in UTC"""
        return self.base.now_utc

    @property
    def midnight_utc(self):
        """Get today's midnight time in UTC

        Derived from the base's now_utc rather than read from base.midnight_utc: calculate_yesterday()
        (output.py) rewinds the shared base.midnight_utc by a day for the duration of the savings
        calculation, and components run on their own threads, so a passthrough read can land on
        yesterday's midnight (GH#4804). now_utc is never faked by calculate_yesterday(), and always
        exists by the time a component does - initialize() calls update_time() before the components
        are constructed. The two agree outside the rewind: update_time() sets midnight_utc from now_utc.
        """
        return self.base.now_utc.replace(hour=0, minute=0, second=0, microsecond=0)

    @property
    def now_utc_exact(self):
        """Get the current time in the local timezone"""
        return datetime.now(self.local_tz)

    @property
    def minutes_now(self):
        """Get the current time in minutes since midnight

        Derived from the base's now_utc for the same reason as midnight_utc: calculate_yesterday()
        (output.py) fakes the shared base.minutes_now to 0 for the duration of the savings
        calculation, and a component reading it mid-rewind reads 0 - which, unlike a rewound date,
        looks like a perfectly legitimate "just after midnight" (GH#4804).

        This is the same calculation update_time() makes, through the same helper, so the value is
        identical to base.minutes_now outside that window.

        now_utc is snapshotted rather than read twice (once here, once through self.midnight_utc):
        update_time() runs on the main thread and can replace it between the two reads, which at a
        day boundary would subtract the new day's midnight from the old timestamp and return a
        negative minute.
        """
        now_utc = self.base.now_utc
        return minutes_since_midnight(now_utc, now_utc.replace(hour=0, minute=0, second=0, microsecond=0))

    def minutes_since_day_start(self):
        """Real minutes since the start of today, for reading history keyed by real minutes back from now; minutes_now on any day but a clock-change one (GH#5760)."""
        now_utc = self.base.now_utc
        return minutes_since_midnight(now_utc, now_utc.replace(hour=0, minute=0, second=0, microsecond=0)) - clock_change_minutes(now_utc, self.base.local_tz)

    def _window_controlled(self, flag):
        """
        Whether the base's window flag (set_charge_window or set_export_window) is on and Predbat is not read only

        Read from the base's attributes rather than the settings, as an Axle event forces read only through the attribute.
        fetch_config() creates the window flags, so until the first update they are absent and nothing is controlled.
        """
        return not getattr(self.base, "set_read_only", True) and bool(getattr(self.base, flag, False))

    @property
    def charge_window_controlled(self):
        """Whether Predbat is driving the charge window: a Control charge mode, and not read only"""
        return self._window_controlled("set_charge_window")

    @property
    def export_window_controlled(self):
        """Whether Predbat is driving the export window: the Control charge & discharge mode, and not read only"""
        return self._window_controlled("set_export_window")

    @property
    def plan_interval_minutes(self):
        """Get the plan interval in minutes"""
        return self.base.plan_interval_minutes

    @property
    def num_cars(self):
        """Get the number of cars configured in the system"""
        return self.base.num_cars

    @property
    def config_root(self):
        """Get the configuration root directory"""
        return self.base.config_root

    @property
    def storage(self):
        """Get the storage component for save/load operations"""
        if hasattr(self, "base") and hasattr(self.base, "components") and self.base.components:
            return self.base.components.get_component("storage")
        return None

    def get_error_count(self):
        """Get the number of errors that have occurred in this component"""
        return self.count_errors

    def is_calculating(self):
        """Return whether the component is currently performing a long-running calculation."""
        return False

    async def start(self):
        """
        Start the component's main operation loop.

        This method should:
        - Initialise any required resources
        - Set api_started to True when ready
        - Run the main processing loop until api_stop is True
        - Clean up resources before exiting

        After startup the loop runs every 60 seconds counted from process start, which is cheap
        and spreads components across the minute, but drifts later by each run()'s own duration.
        A component whose registry entry sets "align_minute" instead runs ALIGN_MINUTE_OFFSET_SECONDS
        past every wall-clock minute boundary, skipping any boundary a slow run() overran, and its
        run() is passed seconds in whole-minute steps so interval checks inside it keep their period.
        """
        self.component_loop = asyncio.get_running_loop()
        seconds = 0
        first = True
        next_retry = 0  # When to next attempt self.run() during startup backoff
        backoff_interval = 60  # Start with 60 seconds between attempts
        max_backoff = 128 * 60  # Maximum 128 minutes between attempts
        next_aligned_run = 0  # align_minute only: wall-clock time of the next run
        last_run_seconds = 0  # align_minute only: the seconds the last run() was given
        last_run_monotonic = time.monotonic()  # align_minute only: when the last run() started
        while not self.api_stop and not self.fatal_error:
            try:
                # Check if it's time to run
                should_run = False
                run_seconds = seconds
                if first:
                    # During startup, only run when we've reached the next retry time
                    if seconds >= next_retry:
                        should_run = True
                        backoff_interval = min(backoff_interval * 2, max_backoff)
                        next_retry = seconds + backoff_interval
                elif self.align_minute:
                    if time.time() >= next_aligned_run:
                        should_run = True
                        elapsed_minutes = max(1, int(round((time.monotonic() - last_run_monotonic) / 60.0)))
                        run_seconds = last_run_seconds + 60 * elapsed_minutes
                else:
                    # After startup, run every 60 seconds
                    if seconds % 60 == 0:
                        should_run = True

                if should_run:
                    last_run_seconds = run_seconds
                    last_run_monotonic = time.monotonic()
                    task = asyncio.ensure_future(self.run(run_seconds, first))
                    try:
                        run_result = await asyncio.wait_for(asyncio.shield(task), timeout=self.run_timeout)
                    except asyncio.TimeoutError:
                        stack = task.get_stack()
                        tb_lines = ["Traceback of timed-out run():"] + ['  File "{}", line {}, in {}'.format(frame.f_code.co_filename, frame.f_lineno, frame.f_code.co_name) for frame in stack]
                        self.log("Error: {}: run() exceeded {}s timeout:\n{}".format(self.__class__.__name__, self.run_timeout, "\n".join(tb_lines)))
                        task.cancel()
                        try:
                            await task
                        except (asyncio.CancelledError, Exception):
                            pass
                        run_result = False
                    if run_result:
                        if not self.api_started:
                            self.api_started = True
                            self.log(f"{self.__class__.__name__}: Started")
                        # Clear first flag once started. This must happen even when a
                        # component sets api_started itself from a background task (e.g.
                        # the gateway's MQTT loop): otherwise first stays True forever and
                        # start() keeps re-running the first=True startup path on backoff,
                        # never reaching the steady-state housekeeping run().
                        first = False
                    else:
                        self.count_errors += 1
                        self.non_fatal_error_occurred()
                        self.log("Warn: " + f"{self.__class__.__name__}: run() returned False")
            except Exception as e:
                self.log(f"Error: {self.__class__.__name__}: {e}")
                self.log("Error: " + traceback.format_exc())
                self.non_fatal_error_occurred()
                self.count_errors += 1

            seconds += 5
            if self.align_minute and not first:
                # Scheduled here rather than after run() so a run() that raised still moves it on.
                # Sleeping at most 5 seconds keeps a stop() as responsive as the default loop.
                now = time.time()
                if now >= next_aligned_run:
                    next_aligned_run = self.next_aligned_run_time(now)
                await asyncio.sleep(min(5, next_aligned_run - now))
            else:
                await asyncio.sleep(5)

        self.log(f"{self.__class__.__name__}: Finalizing...")
        await self.final()

        self.api_started = False
        self.log(f"{self.__class__.__name__}: Stopped")

    async def on_component_loop(self, coro, timeout, what="work", poll=COMPONENT_LOOP_HANDOVER_POLL):
        """Await coro on the component's own event loop, handing it over when called from another one.

        A component's start() runs on a thread and event loop of its own, but its entity events
        (select_event, number_event, switch_event) are awaited from whichever loop pressed them:
        Predbat's plan thread, Home Assistant's socket loop or the web interface. Anything bound to
        the component's loop - an aiohttp session, a lock, a task - only works there, so a handler
        that touches one wraps its work in this.

        Runs coro in place when already on the component's loop, or when that loop is not running
        (not started yet, or stopped). A handed-over coroutine is waited for for at most timeout
        seconds and its result or exception is returned to the caller; it is shielded, so giving up
        the wait returns False and leaves it running.

        Stopping or restarting the component ends that loop under a waiting caller, two ways. Its
        asyncio.run() cancels the coroutine in flight, which is logged and returns False here rather
        than escaping as a CancelledError - a cancellation of the caller itself is still re-raised.
        Or the loop stops before the coroutine starts, which would then never run, so the wait is
        taken in steps of poll seconds and abandoned as soon as the loop is no longer running.

        :param what: Names the work in the log lines above, for example "GivTCP write".
        """
        loop = self.component_loop
        if loop is None or loop is asyncio.get_running_loop() or loop.is_closed() or not loop.is_running():
            return await coro
        future = asyncio.wrap_future(asyncio.run_coroutine_threadsafe(coro, loop))
        deadline = time.monotonic() + timeout
        while True:
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                self.log("Warn: {} is still running on the component's loop after {}s; Predbat will stop waiting for it".format(what, timeout))
                return False
            try:
                return await asyncio.wait_for(asyncio.shield(future), timeout=min(poll, remaining))
            except asyncio.TimeoutError:
                # The work's own TimeoutError is the same class as wait_for's (Python 3.11+): once
                # the work has finished, that is its result, and it goes to the caller as such
                if future.done():
                    return future.result()
                if loop.is_closed() or not loop.is_running():
                    self.log("Info: the component's loop stopped before {} ran".format(what))
                    return False
            except asyncio.CancelledError:
                if not future.cancelled():
                    raise
                self.log("Info: {} was cancelled on the component's loop as the component stopped".format(what))
                return False

    @staticmethod
    def next_aligned_run_time(now):
        """Return the first wall-clock time after now that is ALIGN_MINUTE_OFFSET_SECONDS past a minute boundary."""
        return (math.floor((now - ALIGN_MINUTE_OFFSET_SECONDS) / 60) + 1) * 60 + ALIGN_MINUTE_OFFSET_SECONDS

    async def final(self):
        """
        Final cleanup before stopping.
        Subclasses can override this method to perform any necessary cleanup
        before the component stops.
        """
        pass

    async def stop(self):
        """
        Stop the component gracefully.

        This method:
        - Sets api_stop to True to signal the main loop to exit
        - Waits briefly to allow ongoing operations to complete
        - Releases any held resources as needed

        Subclasses may override this method if additional cleanup is required.
        """
        self.api_stop = True
        self.api_started = False
        # A charger component (CarChargerControl) stops telling the planner which cars it can hold off. Looked up rather
        # than declared here: a no-op on this class would come first in the charger components' MRO and hide the mixin's
        charger_control_stopped = getattr(self, "charger_control_stopped", None)
        if charger_control_stopped:
            charger_control_stopped()
        await asyncio.sleep(0.1)  # Allow time for the main loop to exit

    def non_fatal_error_occurred(self):
        """
        Notify the base system that a non-fatal error has occurred.

        This method increments the non_fatal_error_count in the base object,
        which can be used for monitoring and logging purposes.
        """
        self.base.had_errors = True

    def fatal_error_occurred(self):
        """
        Notify the base system that a fatal error has occurred.

        This method sets the fatal_error flag in the base object,
        which can trigger system-wide error handling procedures.
        """
        self.base.fatal_error = True

    @property
    def fatal_error(self):
        """
        Check if a fatal error has occurred in the base system.

        Returns:
            bool: True if a fatal error has occurred, False otherwise
        """
        return self.base.fatal_error

    def get_history_wrapper(self, entity_id, days=30, required=True, tracked=True):
        return self.base.get_history_wrapper(entity_id, days=days, required=required, tracked=tracked)

    def get_state_wrapper(self, entity_id=None, default=None, attribute=None, refresh=False, required_unit=None, raw=False):
        return self.base.get_state_wrapper(entity_id, default=default, attribute=attribute, refresh=refresh, required_unit=required_unit, raw=raw)

    def set_state_wrapper(self, entity_id, state, attributes=None, required_unit=None):
        if attributes is None:
            attributes = {}
        return self.base.set_state_wrapper(entity_id, state, attributes=attributes, required_unit=required_unit)

    async def set_state_external(self, entity_id, state, attributes=None):
        """Change one of Predbat's OWN entities as if a user had, updating its CONFIG_ITEMS value.

        Distinct from set_state_wrapper, which only writes the entity state: components use this when
        auto-discovery has to change a Predbat setting (e.g. teslemetry turning inverter_hybrid off
        for an AC-coupled Powerwall), where writing the state alone would move the displayed entity
        without changing the value the planner reads.
        """
        if attributes is None:
            attributes = {}
        return await self.base.ha_interface.set_state_external(entity_id, state, attributes=attributes)

    def call_notify(self, message):
        return self.base.call_notify(message)

    def call_service_wrapper(self, service, **kwargs):
        """Call a Home Assistant service through the base, e.g. call_service_wrapper("weather/get_forecasts", entity_id=..., return_response=True)."""
        return self.base.call_service_wrapper(service, **kwargs)

    def carbon_forecast_available(self):
        """True when the last completed fetch read a carbon forecast, False when it read none, None when carbon is disabled."""
        return bool(self.base.carbon_forecast_ready) if self.base.carbon_enable else None

    def wait_api_started(self, timeout=10 * 60):
        """
        Wait for the component to start.

        Args:
            timeout: Maximum time to wait in seconds (default: 10*60)

        Returns:
            bool: True if component started successfully, False if timeout
        """
        self.log(f"{self.__class__.__name__}: Waiting for API to start")
        deadline = time.monotonic() + timeout
        while not self.api_started and time.monotonic() < deadline:
            time.sleep(API_START_POLL_SECONDS)
        if not self.api_started:
            self.log(f"Warn: {self.__class__.__name__}: Failed to start")
            return False
        return True

    def is_alive(self):
        """
        Check if the component is alive and functioning.

        Default implementation checks if the component has started.
        Subclasses can override to add additional health checks.

        Returns:
            bool: True if component is alive and healthy, False otherwise
        """
        return self.api_started

    def health_message(self):
        """
        Return a short reason this component is unhealthy, or None when it has nothing to add.

        Surfaced next to the component name in the final run status, so a user reading
        "component errors: Solis" is told what actually went wrong.

        Returns:
            str: A short reason, or None
        """
        return None

    def last_updated_time(self):
        """
        Get the timestamp of the last successful operation.

        Returns:
            datetime: Timestamp of last successful operation, or None if never succeeded
        """
        return self.last_success_timestamp

    async def select_event(self, entity_id, value):
        """
        Handle select entity state changes from Home Assistant.

        Args:
            entity_id: The entity ID that changed
            value: The new selected value

        Default implementation does nothing. Override in subclasses that handle select events.
        """
        pass

    async def number_event(self, entity_id, value):
        """
        Handle number entity value changes from Home Assistant.

        Args:
            entity_id: The entity ID that changed
            value: The new numeric value

        Default implementation does nothing. Override in subclasses that handle number events.
        """
        pass

    async def switch_event(self, entity_id, service):
        """
        Handle switch entity service calls from Home Assistant.

        Args:
            entity_id: The entity ID being controlled
            service: The service being called (e.g., 'turn_on', 'turn_off')

        Default implementation does nothing. Override in subclasses that handle switch events.
        """
        pass
