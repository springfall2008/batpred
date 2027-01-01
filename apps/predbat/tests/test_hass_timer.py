# -----------------------------------------------------------------------------
# Predbat Home Battery System
# Copyright Trefor Southwell 2026 - All Rights Reserved
# This application maybe used for personal use only and not for commercial use
# -----------------------------------------------------------------------------
# fmt off
# pylint: disable=consider-using-f-string
# pylint: disable=line-too-long

"""
Tests for hass.py's standalone-mode scheduler (run_every/timer_tick) across clock changes.

Covers #5770: due times were compared with the naive local wall clock, so when the clocks went back
the 5-minute plan loop and the 15-second loop both stalled for up to an hour.
"""

import contextlib
import io
import os
import tempfile
import threading
import time
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace
from unittest.mock import patch

import hass
from hass import Hass, check_modified
from tests.test_infra import run_async
from utils import next_aligned_run


def scheduled_runs(register, start, end):
    """Tick a scheduler every 30 seconds from start to end (UTC) - hass.py's main loop ticks every second, so a
    run here can be up to 30 seconds late - with a 5-minute task registered by register(hass, callback); return the
    moments it ran, with start and end either side."""
    hass = object.__new__(Hass)
    hass.run_list = []
    hass.log = lambda *args, **kwargs: None
    runs = []
    clock = {"now": None}

    def callback(_args):
        """Record when the task ran."""
        runs.append(clock["now"])

    register(hass, callback)
    now = start
    while now <= end:
        clock["now"] = now
        run_async(hass.timer_tick(now=now))
        now += timedelta(seconds=30)
    return [start] + runs + [end]


def check_every_five_minutes(moments, label):
    """Return 1 and print the gaps when the task did not run at least every 5 minutes from start to end."""
    gaps = [(later - earlier).total_seconds() for earlier, later in zip(moments, moments[1:])]
    if any(gap > 5 * 60 + 30 for gap in gaps):
        print("ERROR: {}: a 5-minute task should keep running every 5 minutes, ran at {} with gaps {}".format(label, [moment.strftime("%H:%M:%S") for moment in moments[1:-1]], gaps))
        return 1
    return 0


class _StandaloneMainStub:
    """Stands in for predbat.PredBat inside hass.main(): records the lifecycle calls main() makes
    and raises the fatal-error exit after fatal_after ticks."""

    instances = []
    restart_requested = False

    def __init__(self, *args, **kwargs):
        _StandaloneMainStub.instances.append(self)
        self.apps_file = "apps.yaml"
        self.fatal_error = False
        self.ticks = 0
        self.stop_calls = 0

    def initialize(self):
        """Record that main() initialised the engine."""

    async def timer_tick(self, now=None):
        """Count ticks and flip the fatal-error flag once the script says to."""
        self.ticks += 1
        if self.ticks >= 2:
            self.fatal_error = True

    async def stop_all(self):
        """Count the shutdown calls main() makes on its way out."""
        self.stop_calls += 1


class _StandaloneMainInitFailStub(_StandaloneMainStub):
    """The same stand-in, except initialisation raises - the engine-fails-to-start exit."""

    def initialize(self):
        raise ValueError("bad config")


def test_hass_standalone_main(my_predbat):
    """Exercise construction, initialisation and the standalone restart paths.

    main() is the standalone entry point - the dev hot-reload loop that watches the .py files and
    restarts Predbat when one changes or when the engine raises a fatal error. It runs here against
    a stub PredBat: what is under test is main()'s control flow (which exit it takes, and that it
    always stops the engine on the way out), not PredBat itself.
    """
    failed = False
    print("**** test_hass_standalone_main ****")
    fake_time = SimpleNamespace(time=lambda: 1000.0, sleep=lambda seconds: None)
    no_watch = lambda roots, apps_file: []  # noqa: E731 - a patch target, not a binding worth naming

    def exploding_constructor(*args, **kwargs):
        """Stand in for a PredBat that cannot be constructed at all."""
        raise ValueError("no config")

    # The fatal-error exit: the loop runs until the stub raises the flag, then stops and leaves.
    _StandaloneMainStub.instances.clear()
    buffer = io.StringIO()
    with patch("hass.predbat.PredBat", _StandaloneMainStub), patch("hass.collect_watch_files", no_watch), patch("hass.time", fake_time), contextlib.redirect_stdout(buffer):
        run_async(hass.main())
    if len(_StandaloneMainStub.instances) != 1:
        print("ERROR: main() constructed {} engines, expected 1".format(len(_StandaloneMainStub.instances)))
        failed = True
    elif _StandaloneMainStub.instances[0].ticks != 2 or _StandaloneMainStub.instances[0].stop_calls != 1:
        print("ERROR: the fatal-error exit did not tick twice and stop once: ticks={} stops={}".format(_StandaloneMainStub.instances[0].ticks, _StandaloneMainStub.instances[0].stop_calls))
        failed = True
    if "Stopping Predbat due to fatal error" not in buffer.getvalue():
        print("ERROR: the fatal-error exit was not announced: {!r}".format(buffer.getvalue()))
        failed = True

    # A web restart request stops the engine without waiting for a fatal error.
    _StandaloneMainStub.instances.clear()
    buffer = io.StringIO()
    with (
        patch("hass.predbat.PredBat", _StandaloneMainStub),
        patch.object(_StandaloneMainStub, "restart_requested", True),
        patch("hass.collect_watch_files", no_watch),
        patch("hass.time", fake_time),
        contextlib.redirect_stdout(buffer),
    ):
        run_async(hass.main())
    instance = _StandaloneMainStub.instances[0]
    assert instance.ticks == 1 and instance.stop_calls == 1 and not instance.fatal_error
    assert "Stopping Predbat due to restart request" in buffer.getvalue()

    # The file-change exit: the watcher sees a change on the first count and restarts.
    _StandaloneMainStub.instances.clear()
    buffer = io.StringIO()
    with patch("hass.predbat.PredBat", _StandaloneMainStub), patch("hass.collect_watch_files", no_watch), patch("hass.check_modified", lambda py_files, start_time: True), patch("hass.time", fake_time), contextlib.redirect_stdout(buffer):
        run_async(hass.main())
    if len(_StandaloneMainStub.instances) != 1 or _StandaloneMainStub.instances[0].ticks != 1 or _StandaloneMainStub.instances[0].stop_calls != 1:
        print("ERROR: the file-change exit did not tick once and stop once: instances={}".format([(s.ticks, s.stop_calls) for s in _StandaloneMainStub.instances]))
        failed = True
    if "Stopping Predbat due to file changes" not in buffer.getvalue():
        print("ERROR: the file-change exit was not announced: {!r}".format(buffer.getvalue()))
        failed = True
    assert _StandaloneMainStub.instances[0].restart_requested

    # A PredBat that cannot be constructed is reported, not raised.
    buffer = io.StringIO()
    with patch("hass.predbat.PredBat", exploding_constructor), patch("hass.collect_watch_files", no_watch), patch("hass.time", fake_time), contextlib.redirect_stdout(buffer):
        run_async(hass.main())
    if "Failed to construct predbat" not in buffer.getvalue():
        print("ERROR: a failed construction was not reported: {!r}".format(buffer.getvalue()))
        failed = True

    # An engine that fails to initialise is stopped and reported.
    _StandaloneMainStub.instances.clear()
    buffer = io.StringIO()
    with patch("hass.predbat.PredBat", _StandaloneMainInitFailStub), patch("hass.collect_watch_files", no_watch), patch("hass.time", fake_time), contextlib.redirect_stdout(buffer):
        run_async(hass.main())
    if "Failed to initialise predbat" not in buffer.getvalue():
        print("ERROR: a failed initialisation was not reported: {!r}".format(buffer.getvalue()))
        failed = True
    if len(_StandaloneMainStub.instances) != 1 or _StandaloneMainStub.instances[0].stop_calls != 1:
        print("ERROR: a failed initialisation did not stop the engine once: stops={}".format([s.stop_calls for s in _StandaloneMainStub.instances]))
        failed = True
    return failed


def test_hass_timer_task_failure(my_predbat):
    """A scheduled task that raises is logged and contained: the tick loop carries on and its
    siblings still run.

    The exception path is the whole of timer_tick's error handling - a task that blows up must not
    take the scheduler (or the other scheduled tasks) down with it, and its due time must still be
    worked forward so it does not fire every tick afterwards.
    """
    failed = False
    print("**** test_hass_timer_task_failure ****")
    hass = object.__new__(Hass)
    hass.run_list = []
    messages = []
    hass.log = lambda msg, quiet=True: messages.append(msg)

    def exploding(_args):
        raise ValueError("task exploded")

    healthy_runs = []

    def healthy(_args):
        healthy_runs.append(1)

    due = datetime(2026, 10, 25, 1, 0, tzinfo=timezone.utc)
    hass.run_every(exploding, due, 300)
    hass.run_every(healthy, due, 300)

    now = datetime(2026, 10, 25, 1, 1, tzinfo=timezone.utc)
    run_async(hass.timer_tick(now=now))

    if not any("timer_tick caught exception" in str(message) for message in messages):
        print("ERROR: the failing task's exception was not logged: {}".format(messages))
        failed = True
    if not healthy_runs:
        print("ERROR: a failing task stopped its sibling from running")
        failed = True
    for item in hass.run_list:
        if item["next_time"] <= now:
            print("ERROR: the due time was not worked forward past now: {}".format(item["next_time"]))
            failed = True
    return failed


def test_hass_stop_all(my_predbat):
    """stop_all logs the shutdown, terminates the engine, joins every task thread and closes the
    logfile - the standalone main() loop and the fatal-error path both rely on it returning with
    nothing left running."""
    failed = False
    print("**** test_hass_stop_all ****")
    hass = object.__new__(Hass)
    messages = []
    terminated = []
    hass.log = lambda msg, quiet=True: messages.append(msg)

    async def fake_terminate():
        terminated.append(True)

    hass.terminate = fake_terminate
    hass.threads = []
    with tempfile.TemporaryDirectory() as root:
        hass.logfile = open(os.path.join(root, "predbat.log"), "a")
        worker = threading.Thread(target=lambda: None)
        worker.start()
        hass.threads.append(worker)

        run_async(hass.stop_all())

        if messages != ["Stopping Predbat"]:
            print("ERROR: stop_all did not log the shutdown as expected: {}".format(messages))
            failed = True
        if terminated != [True]:
            print("ERROR: stop_all did not terminate the engine: {}".format(terminated))
            failed = True
        if worker.is_alive():
            print("ERROR: stop_all left a task thread running")
            failed = True
        if not hass.logfile.closed:
            print("ERROR: stop_all left the logfile open")
            failed = True
    return failed


def test_hass_timer(my_predbat):
    """A 5-minute task keeps its pace when the clocks go back and forward, its first run is worked out in aware time, and the file watcher is not fooled by the repeated hour."""
    print("**** test_hass_timer ****")
    failed = 0
    failed += test_hass_standalone_main(my_predbat)
    failed += test_hass_timer_task_failure(my_predbat)
    failed += test_hass_stop_all(my_predbat)
    if not hasattr(time, "tzset"):
        print("Skipping test_hass_timer: time.tzset is not available on this platform")
        return failed
    old_tz = os.environ.get("TZ")
    os.environ["TZ"] = "Europe/London"
    time.tzset()
    try:
        # Without the zone's rules tzset falls back to UTC silently, and every case below would pass proving nothing
        if datetime(2026, 7, 1, tzinfo=timezone.utc).astimezone().utcoffset() != timedelta(hours=1):
            print("ERROR: test_hass_timer needs the Europe/London time zone rules, which this host does not have")
            return 1

        # Autumn: started at 01:55 BST, the first run is due at 02:00 BST, which is 01:00 UTC - not 02:00 GMT
        first = next_aligned_run(300, now=datetime(2026, 10, 25, 0, 55, 10, tzinfo=timezone.utc).astimezone())
        if first != datetime(2026, 10, 25, 1, 0, tzinfo=timezone.utc):
            print("ERROR: the run after 01:55:10 BST should be due at 01:00 UTC, not {}".format(first.astimezone(timezone.utc)))
            failed += 1

        # Autumn: started at 01:31 BST, running on through the clocks going back at 01:00 UTC
        first = next_aligned_run(300, now=datetime(2026, 10, 25, 0, 31, tzinfo=timezone.utc).astimezone())
        runs = scheduled_runs(lambda hass, callback: hass.run_every(callback, first, 300), datetime(2026, 10, 25, 0, 31, tzinfo=timezone.utc), datetime(2026, 10, 25, 2, 0, tzinfo=timezone.utc))
        failed += check_every_five_minutes(runs, "clocks going back")

        # A naive due time, as the 15-second loop and older callers pass, is read as local time; here in the
        # repeated hour, where the earlier reading only makes it due sooner
        runs = scheduled_runs(lambda hass, callback: hass.run_every(callback, datetime(2026, 10, 25, 1, 35), 300), datetime(2026, 10, 25, 0, 31, tzinfo=timezone.utc), datetime(2026, 10, 25, 2, 0, tzinfo=timezone.utc))
        failed += check_every_five_minutes(runs, "naive due time in the repeated hour")

        # Spring: the clocks go forward at 01:00 UTC, from 01:00 GMT to 02:00 BST
        runs = scheduled_runs(lambda hass, callback: hass.run_every(callback, datetime(2026, 3, 29, 0, 55), 300), datetime(2026, 3, 29, 0, 50, tzinfo=timezone.utc), datetime(2026, 3, 29, 2, 0, tzinfo=timezone.utc))
        failed += check_every_five_minutes(runs, "clocks going forward")

        # A file written at 01:40 BST, before a restart at 01:15 GMT in the repeated hour, is older than the start
        with tempfile.NamedTemporaryFile() as handle:
            written = datetime(2026, 10, 25, 0, 40, tzinfo=timezone.utc).timestamp()
            os.utime(handle.name, (written, written))
            started = datetime(2026, 10, 25, 1, 15, tzinfo=timezone.utc).timestamp()
            if check_modified([handle.name], started):
                print("ERROR: a file written before the start should not count as modified across the clock change")
                failed += 1
            if not check_modified([handle.name], written - 1):
                print("ERROR: a file written after the start should count as modified")
                failed += 1
            # A watched file that has vanished (deleted or renamed mid-development) must count as
            # modified, or the hot-reload watcher would sit still instead of restarting.
            missing = os.path.join(os.path.dirname(handle.name), "never_existed.py")
            if not check_modified([missing], started):
                print("ERROR: a deleted watched file should count as modified")
                failed += 1
    finally:
        if old_tz is None:
            os.environ.pop("TZ", None)
        else:
            os.environ["TZ"] = old_tz
        time.tzset()
    return failed
