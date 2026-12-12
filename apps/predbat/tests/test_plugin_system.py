# -----------------------------------------------------------------------------
# Predbat Home Battery System
# Copyright Trefor Southwell 2026 - All Rights Reserved
# This application maybe used for personal use only and not for commercial use
# -----------------------------------------------------------------------------
# fmt: off
# pylint: disable=consider-using-f-string
# pylint: disable=line-too-long
# pylint: disable=attribute-defined-outside-init

"""Tests for the plugin system: discovery, loading strategies, and the hook bus.

Plugin files are written to a temporary directory and loaded by the real discovery
machinery, so these tests exercise importlib loading, all three discovery strategies
(class name ending in Plugin, the PREDBAT_PLUGIN marker attribute, and the
initialise_plugin function fallback), the failure containment at each stage, and
hook dispatch including shutdown.
"""

import contextlib
import os
import shutil
import tempfile

from plugin_system import PluginSystem, PredBatPlugin


class _FakeBase:
    """Minimal stand-in for the PredBat instance plugins are given: records log messages."""

    def __init__(self):
        """Initialise with an empty log."""
        self.log_messages = []

    def log(self, message):
        """Record a log message."""
        self.log_messages.append(str(message))


def _write(directory, filename, source):
    """Write a plugin source file into the discovery directory."""
    with open(os.path.join(directory, filename), "w") as handle:
        handle.write(source)


@contextlib.contextmanager
def _persistent_plugin_dir(name):
    """Yield a discovery directory that survives the run, one fixed path per name.

    The generated plugin files are real modules that coverage.py measures, and the
    coverage report needs their source to still exist when it reads the data file -
    a TemporaryDirectory would delete them and break `coverage json` for the whole
    run. The directory name is fixed, so repeated runs overwrite the same paths
    instead of accumulating; it is cleared on entry so a changed test version never
    leaves a stale plugin file behind for discovery to pick up.
    """
    directory = os.path.join(tempfile.gettempdir(), "predbat_plugin_system_fixtures", name)
    if os.path.isdir(directory):
        shutil.rmtree(directory)
    os.makedirs(directory)
    yield directory


# The plugin files below are deliberately self-contained: no imports of the predbat
# package, so each one is just its own module namespace for the discovery strategies.

NAMEBASED_PLUGIN = '''"""Test plugin: discovered by its class name ending in Plugin."""


class NameBasedPlugin:
    """Plugin found by the name-based strategy."""

    def __init__(self, base):
        self.base = base
        base.log("NameBasedPlugin initialised")

    def register_hooks(self, plugin_system):
        plugin_system.register_hook("on_update", self.on_update)

    def on_update(self):
        self.base.log("NameBasedPlugin on_update")

    def shutdown(self):
        self.base.log("NameBasedPlugin shutdown")
'''

ATTRIBUTE_PLUGIN = '''"""Test plugin: discovered by the PREDBAT_PLUGIN marker attribute."""


class Widget:
    """Plugin found by the attribute-based strategy; its name says nothing."""

    PREDBAT_PLUGIN = True

    def __init__(self, base):
        self.base = base
        base.log("Widget initialised")
'''

FUNCTION_PLUGIN = '''"""Test plugin: discovered by the initialise_plugin function fallback."""


class FunctionProvided:
    """Returned by initialise_plugin(); not discoverable by name or marker."""

    def __init__(self, base):
        self.base = base
        base.log("FunctionProvided initialised")


def initialize_plugin(base):
    """The final fallback strategy: a module-level factory function."""
    base.log("initialize_plugin called")
    return FunctionProvided(base)
'''

BROKEN_PLUGIN = '''"""Test plugin: the module itself raises on import."""
raise RuntimeError("plugin import exploded")
'''

INITFAIL_PLUGIN = '''"""Test plugin: the class name matches but initialisation raises."""


class InitFailPlugin:
    """Its __init__ raises, so discovery logs the failure and loads nothing."""

    def __init__(self, base):
        raise RuntimeError("init exploded")
'''

HOOKFAIL_PLUGIN = '''"""Test plugin: loads fine but its register_hooks raises."""


class HookFailPlugin:
    """The plugin is still loaded when hook registration fails."""

    def __init__(self, base):
        self.base = base

    def register_hooks(self, plugin_system):
        raise RuntimeError("hook registration exploded")
'''

GOODBYE_PLUGIN = '''"""Test plugin: shuts down cleanly and hooks on_shutdown."""


class GoodbyePlugin:
    """Plugin with a shutdown method and an on_shutdown hook."""

    def __init__(self, base):
        self.base = base

    def register_hooks(self, plugin_system):
        plugin_system.register_hook("on_shutdown", self.on_shutdown)

    def on_shutdown(self):
        self.base.log("GoodbyePlugin on_shutdown hook")

    def shutdown(self):
        self.base.log("GoodbyePlugin shutdown")
'''

QUIET_PLUGIN = '''"""Test plugin: has no shutdown method at all."""


class QuietPlugin:
    """shutdown_plugins skips a plugin without a shutdown method."""

    def __init__(self, base):
        self.base = base
'''

ANGRY_PLUGIN = '''"""Test plugin: its shutdown raises, which must be contained."""


class AngryPlugin:
    """Plugin whose shutdown method fails."""

    def __init__(self, base):
        self.base = base

    def shutdown(self):
        raise RuntimeError("shutdown exploded")
'''

NOT_A_PLUGIN = '''"""Not a plugin: the filename does not end in _plugin.py, so discovery ignores it."""

VALUE = 1
'''

MARKERFAIL_PLUGIN = '''"""Test plugin: the marker-marked class fails to initialise."""


class Marker:
    """PREDBAT_PLUGIN is true but its __init__ raises, so discovery contains the failure."""

    PREDBAT_PLUGIN = True

    def __init__(self, base):
        raise RuntimeError("marker init exploded")
'''

FUNCFAIL_PLUGIN = '''"""Test plugin: the initialise_plugin function raises."""


def initialize_plugin(base):
    """The factory raises, which discovery must contain."""
    raise RuntimeError("factory exploded")
'''


def _test_init_state(my_predbat):
    """PluginSystem starts with no plugins and the four lifecycle hook lists."""
    base = _FakeBase()
    ps = PluginSystem(base)
    if ps.plugins != {}:
        print("ERROR: plugins should start empty, got {}".format(ps.plugins))
        return True
    if set(ps.hooks) != {"on_init", "on_update", "on_shutdown", "on_web_start"}:
        print("ERROR: unexpected default hooks {}".format(ps.hooks))
        return True
    if any(ps.hooks[name] for name in ps.hooks):
        print("ERROR: default hooks should hold no callbacks")
        return True
    if ps.log is not base.log and ps.log != base.log:
        print("ERROR: the plugin system should log through the base")
        return True
    return False


def _test_register_hook(my_predbat):
    """register_hook appends to a known hook and creates an unknown one, logging each."""
    base = _FakeBase()
    ps = PluginSystem(base)

    def named_callback():
        """A named callback, so the registration log can name it."""

    ps.register_hook("on_update", named_callback)
    ps.register_hook("on_custom", named_callback)
    if ps.hooks["on_update"] != [named_callback]:
        print("ERROR: the callback was not registered on the known hook, got {}".format(ps.hooks["on_update"]))
        return True
    if ps.hooks.get("on_custom") != [named_callback]:
        print("ERROR: an unknown hook should get its own list, got {}".format(ps.hooks.get("on_custom")))
        return True
    if not any("Registered hook: on_update -> named_callback" in message for message in base.log_messages):
        print("ERROR: expected a registration log line, got {}".format(base.log_messages))
        return True
    return False


def _test_call_hooks(my_predbat):
    """call_hooks dispatches args/kwargs to every callback, contains a raising one, and ignores unknown hooks."""
    base = _FakeBase()
    ps = PluginSystem(base)
    received = []

    def good(first, second=None):
        """Records what it was called with."""
        received.append((first, second))

    def bad(first, second=None):
        """Always raises, to exercise the containment."""
        raise RuntimeError("hook exploded")

    ps.register_hook("on_update", good)
    ps.register_hook("on_update", bad)
    ps.call_hooks("on_update", 1, second=2)
    if received != [(1, 2)]:
        print("ERROR: the good callback should have received (1, 2), got {}".format(received))
        return True
    errors = [message for message in base.log_messages if "Error calling hook on_update callback bad" in message]
    if len(errors) != 1:
        print("ERROR: the raising callback should be contained and logged once, got {}".format(base.log_messages))
        return True
    ps.call_hooks("on_never_registered")
    if received != [(1, 2)]:
        print("ERROR: an unknown hook should call nothing, got {}".format(received))
        return True
    return False


def _test_discover_strategies(my_predbat):
    """discover_plugins loads every _plugin.py file by its preferred strategy and ignores other files."""
    base = _FakeBase()
    ps = PluginSystem(base)
    with _persistent_plugin_dir("discover_strategies") as plugin_dir:
        _write(plugin_dir, "namebased_plugin.py", NAMEBASED_PLUGIN)
        _write(plugin_dir, "attribute_plugin.py", ATTRIBUTE_PLUGIN)
        _write(plugin_dir, "function_plugin.py", FUNCTION_PLUGIN)
        _write(plugin_dir, "notes.py", NOT_A_PLUGIN)
        ps.discover_plugins([plugin_dir])
    errors = []
    if set(ps.plugins) != {"namebased_plugin", "attribute_plugin", "function_plugin"}:
        errors.append("expected the three plugins to load, got {}".format(sorted(ps.plugins)))
    if set(ps.list_plugins()) != {"namebased_plugin", "attribute_plugin", "function_plugin"}:
        errors.append("list_plugins() should name the loaded plugins, got {}".format(ps.list_plugins()))
    if ps.get_plugin("namebased_plugin") is None or type(ps.get_plugin("namebased_plugin")).__name__ != "NameBasedPlugin":
        errors.append("get_plugin() should return the name-based plugin")
    if ps.get_plugin("attribute_plugin") is None or type(ps.get_plugin("attribute_plugin")).__name__ != "Widget":
        errors.append("get_plugin() should return the attribute-marked plugin")
    if ps.get_plugin("function_plugin") is None or type(ps.get_plugin("function_plugin")).__name__ != "FunctionProvided":
        errors.append("get_plugin() should return the function-provided plugin")
    if ps.get_plugin("notes") is not None:
        errors.append("a file that is not a *_plugin.py must not load")
    # The name-based plugin's register_hooks ran during discovery, so its hook fires
    ps.call_hooks("on_update")
    if not any("NameBasedPlugin on_update" in message for message in base.log_messages):
        errors.append("the plugin's registered hook should fire, got {}".format(base.log_messages))
    # Each strategy logged its own discovery line
    for expected in [
        "Initialising plugin class (name-based): NameBasedPlugin",
        "Initialising plugin class (attribute-based): Widget",
        "Calling initialise_plugin function in function_plugin",
        "Successfully loaded plugin: namebased_plugin",
        "Successfully loaded plugin: attribute_plugin",
        "Successfully loaded plugin: function_plugin",
        "Plugin discovery complete. Loaded 3 plugins.",
    ]:
        if not any(expected in message for message in base.log_messages):
            errors.append("expected {!r} in the log, got {}".format(expected, base.log_messages))
    if errors:
        for error in errors:
            print("ERROR: {}".format(error))
        return True
    return False


def _test_discover_log_lines(my_predbat):
    """The discovery scan logs each directory it scans and the plugins it loaded."""
    base = _FakeBase()
    ps = PluginSystem(base)
    with _persistent_plugin_dir("discover_log_lines") as plugin_dir:
        _write(plugin_dir, "namebased_plugin.py", NAMEBASED_PLUGIN)
        ps.discover_plugins([plugin_dir])
    errors = []
    for expected in ["Scanning for plugins in:", "Successfully loaded plugin: namebased_plugin", "Plugin discovery complete. Loaded 1 plugins."]:
        if not any(expected in message for message in base.log_messages):
            errors.append("expected {!r} in the log, got {}".format(expected, base.log_messages))
    if errors:
        for error in errors:
            print("ERROR: {}".format(error))
        return True
    return False


def _test_discover_broken_plugin(my_predbat):
    """A plugin whose module raises on import is contained by discovery."""
    base = _FakeBase()
    ps = PluginSystem(base)
    with _persistent_plugin_dir("discover_broken_plugin") as plugin_dir:
        _write(plugin_dir, "broken_plugin.py", BROKEN_PLUGIN)
        ps.discover_plugins([plugin_dir])
    errors = []
    if ps.plugins != {}:
        errors.append("a broken plugin must not load, got {}".format(ps.plugins))
    if not any("Failed to load plugin broken_plugin: plugin import exploded" in message for message in base.log_messages):
        errors.append("expected a load-failure log, got {}".format(base.log_messages))
    if not any("Plugin discovery complete. Loaded 0 plugins." in message for message in base.log_messages):
        errors.append("expected the discovery summary, got {}".format(base.log_messages))
    if errors:
        for error in errors:
            print("ERROR: {}".format(error))
        return True
    return False


def _test_discover_init_failure(my_predbat):
    """A plugin class that raises in __init__ is logged and skipped; nothing is loaded."""
    base = _FakeBase()
    ps = PluginSystem(base)
    with _persistent_plugin_dir("discover_init_failure") as plugin_dir:
        _write(plugin_dir, "initfail_plugin.py", INITFAIL_PLUGIN)
        ps.discover_plugins([plugin_dir])
    errors = []
    if ps.plugins != {}:
        errors.append("a plugin that fails to initialise must not load, got {}".format(ps.plugins))
    if not any("Failed to initialise plugin class InitFailPlugin: init exploded" in message for message in base.log_messages):
        errors.append("expected an init-failure log, got {}".format(base.log_messages))
    if not any("No plugin class or initialisation function found in initfail_plugin" in message for message in base.log_messages):
        errors.append("expected the not-found log, got {}".format(base.log_messages))
    if errors:
        for error in errors:
            print("ERROR: {}".format(error))
        return True
    return False


def _test_discover_second_stage_failures(my_predbat):
    """Failures in the later discovery strategies are contained the same way: a marker-marked class
    that raises in __init__, and an initialise_plugin function that raises."""
    base = _FakeBase()
    ps = PluginSystem(base)
    with _persistent_plugin_dir("discover_second_stage_failures") as plugin_dir:
        _write(plugin_dir, "markerfail_plugin.py", MARKERFAIL_PLUGIN)
        _write(plugin_dir, "funcfail_plugin.py", FUNCFAIL_PLUGIN)
        ps.discover_plugins([plugin_dir])
    errors = []
    if ps.plugins != {}:
        errors.append("neither failing plugin should load, got {}".format(ps.plugins))
    if not any("Failed to initialise plugin class Marker: marker init exploded" in message for message in base.log_messages):
        errors.append("expected an attribute-strategy failure log, got {}".format(base.log_messages))
    if not any("Failed to call initialise_plugin in funcfail_plugin: factory exploded" in message for message in base.log_messages):
        errors.append("expected a factory failure log, got {}".format(base.log_messages))
    if sum(1 for message in base.log_messages if "No plugin class or initialisation function found" in message) != 2:
        errors.append("both plugins should log the not-found line, got {}".format(base.log_messages))
    # The discovery count tallies files whose module imported without raising, not instances loaded:
    # both failures are contained inside load_plugin(), so the summary counts two processed files
    if not any("Plugin discovery complete. Loaded 2 plugins." in message for message in base.log_messages):
        errors.append("expected the discovery summary, got {}".format(base.log_messages))
    if errors:
        for error in errors:
            print("ERROR: {}".format(error))
        return True
    return False


def _test_discover_missing_dir(my_predbat):
    """A plugin directory that doesn't exist is skipped without error."""
    base = _FakeBase()
    ps = PluginSystem(base)
    with _persistent_plugin_dir("discover_missing_dir") as temp_dir:
        ps.discover_plugins([os.path.join(temp_dir, "no_such_dir")])
    errors = []
    if ps.plugins != {}:
        errors.append("nothing should load from a missing directory, got {}".format(ps.plugins))
    if any("Scanning for plugins in:" in message for message in base.log_messages):
        errors.append("a missing directory should not be scanned, got {}".format(base.log_messages))
    if not any("Plugin discovery complete. Loaded 0 plugins." in message for message in base.log_messages):
        errors.append("expected the discovery summary, got {}".format(base.log_messages))
    if errors:
        for error in errors:
            print("ERROR: {}".format(error))
        return True
    return False


def _test_discover_default_dirs(my_predbat):
    """discover_plugins() with no arguments scans the default locations without error."""
    base = _FakeBase()
    ps = PluginSystem(base)
    ps.discover_plugins()
    if not any("Plugin discovery complete" in message for message in base.log_messages):
        print("ERROR: expected a discovery summary, got {}".format(base.log_messages))
        return True
    return False


def _test_load_plugin_missing_file(my_predbat):
    """load_plugin for a file that doesn't exist returns without loading anything."""
    base = _FakeBase()
    ps = PluginSystem(base)
    with _persistent_plugin_dir("load_plugin_missing_file") as plugin_dir:
        result = ps.load_plugin(plugin_dir, "no_such_plugin")
    errors = []
    if result is not None:
        errors.append("load_plugin() should return nothing for a missing file, got {}".format(result))
    if ps.plugins != {}:
        errors.append("nothing should load, got {}".format(ps.plugins))
    if errors:
        for error in errors:
            print("ERROR: {}".format(error))
        return True
    return False


def _test_load_plugin_hook_failure(my_predbat):
    """A plugin whose register_hooks raises is still loaded; the failure is contained."""
    base = _FakeBase()
    ps = PluginSystem(base)
    with _persistent_plugin_dir("load_plugin_hook_failure") as plugin_dir:
        _write(plugin_dir, "hookfail_plugin.py", HOOKFAIL_PLUGIN)
        ps.load_plugin(plugin_dir, "hookfail_plugin")
    errors = []
    if set(ps.plugins) != {"hookfail_plugin"}:
        errors.append("the plugin should still be loaded, got {}".format(ps.plugins))
    if not any("Failed to register hooks for plugin hookfail_plugin: hook registration exploded" in message for message in base.log_messages):
        errors.append("expected a hook-registration failure log, got {}".format(base.log_messages))
    if not any("Successfully loaded plugin: hookfail_plugin" in message for message in base.log_messages):
        errors.append("expected the success log, got {}".format(base.log_messages))
    if errors:
        for error in errors:
            print("ERROR: {}".format(error))
        return True
    return False


def _test_shutdown_plugins(my_predbat):
    """shutdown_plugins fires the on_shutdown hooks first, then each plugin's shutdown, containing failures."""
    base = _FakeBase()
    ps = PluginSystem(base)
    with _persistent_plugin_dir("shutdown_plugins") as plugin_dir:
        _write(plugin_dir, "goodbye_plugin.py", GOODBYE_PLUGIN)
        _write(plugin_dir, "quiet_plugin.py", QUIET_PLUGIN)
        _write(plugin_dir, "angry_plugin.py", ANGRY_PLUGIN)
        ps.discover_plugins([plugin_dir])
        if set(ps.plugins) != {"goodbye_plugin", "quiet_plugin", "angry_plugin"}:
            print("ERROR: expected three plugins loaded, got {}".format(sorted(ps.plugins)))
            return True
        ps.shutdown_plugins()
    messages = base.log_messages
    errors = []
    if not any("GoodbyePlugin on_shutdown hook" in message for message in messages):
        errors.append("the on_shutdown hook should fire, got {}".format(messages))
    if not any("GoodbyePlugin shutdown" in message for message in messages):
        errors.append("the plugin's shutdown should run, got {}".format(messages))
    hook_order = [index for index, message in enumerate(messages) if "GoodbyePlugin on_shutdown hook" in message]
    shutdown_order = [index for index, message in enumerate(messages) if "GoodbyePlugin shutdown" in message]
    if hook_order and shutdown_order and hook_order[0] > shutdown_order[0]:
        errors.append("the on_shutdown hook should fire before the plugin shutdown, got {}".format(messages))
    if not any("Shutdown plugin: goodbye_plugin" in message for message in messages):
        errors.append("expected a shutdown log for goodbye_plugin, got {}".format(messages))
    if not any("Error shutting down plugin angry_plugin: shutdown exploded" in message for message in messages):
        errors.append("expected a contained shutdown error, got {}".format(messages))
    if any("Shutdown plugin: quiet_plugin" in message or "Error shutting down plugin quiet_plugin" in message for message in messages):
        errors.append("a plugin without a shutdown method should be skipped silently, got {}".format(messages))
    if errors:
        for error in errors:
            print("ERROR: {}".format(error))
        return True
    return False


def _test_predbat_plugin_base(my_predbat):
    """The optional base class initialises, and its no-op hooks don't raise."""
    base = _FakeBase()
    plugin = PredBatPlugin(base)
    errors = []
    if plugin.base is not base:
        errors.append("the base should be kept")
    if plugin.log != base.log:
        errors.append("the logger should be the base's")
    if not PredBatPlugin.PREDBAT_PLUGIN:
        errors.append("the marker attribute should be true")
    ps = PluginSystem(base)
    plugin.register_hooks(ps)
    if any(ps.hooks[name] for name in ps.hooks):
        errors.append("the base class registers no hooks, got {}".format(ps.hooks))
    if plugin.shutdown() is not None:
        errors.append("the base class shutdown should do nothing")
    if errors:
        for error in errors:
            print("ERROR: {}".format(error))
        return True
    return False


_SUBTESTS = [
    ("init_state", _test_init_state),
    ("register_hook", _test_register_hook),
    ("call_hooks", _test_call_hooks),
    ("discover_strategies", _test_discover_strategies),
    ("discover_log_lines", _test_discover_log_lines),
    ("discover_broken_plugin", _test_discover_broken_plugin),
    ("discover_init_failure", _test_discover_init_failure),
    ("discover_second_stage_failures", _test_discover_second_stage_failures),
    ("discover_missing_dir", _test_discover_missing_dir),
    ("discover_default_dirs", _test_discover_default_dirs),
    ("load_plugin_missing_file", _test_load_plugin_missing_file),
    ("load_plugin_hook_failure", _test_load_plugin_hook_failure),
    ("shutdown_plugins", _test_shutdown_plugins),
    ("predbat_plugin_base", _test_predbat_plugin_base),
]


def test_plugin_system(my_predbat=None):
    """Run all plugin system tests."""
    print("**** Running plugin system tests ****")
    failed = False
    for name, fn in _SUBTESTS:
        result = fn(my_predbat)
        if result:
            print("  FAIL: {}".format(name))
            failed = True
        else:
            print("  PASS: {}".format(name))
    return failed
