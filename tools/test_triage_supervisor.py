#!/usr/bin/env python3
"""Unit tests for tools/triage_supervisor.py.

Run directly with `python3 tools/test_triage_supervisor.py`. No daemon is started: supervise()
takes its process launcher, sleep and clock as arguments, and these tests pass fakes.
"""

import os
import signal
import subprocess
import sys
import tempfile
import unittest
import unittest.mock
from pathlib import Path

import triage_daemon
import triage_supervisor


class FakeChild:
    """A stand-in for subprocess.Popen whose wait() returns a scripted status, or raises."""

    def __init__(self, outcome, on_wait=None):
        """Remember what wait() should produce, and an optional hook to run first."""
        self.outcome = outcome
        self.on_wait = on_wait
        self.signals = []
        self.waits = 0

    def wait(self):
        """Return the scripted status, raising it instead when it is an exception."""
        self.waits += 1
        if self.on_wait and self.waits == 1:
            self.on_wait()
        if isinstance(self.outcome, BaseException) and self.waits == 1:
            raise self.outcome
        return 0 if isinstance(self.outcome, BaseException) else self.outcome

    def poll(self):
        """Report the child as still running until wait() has returned."""
        return None

    def send_signal(self, signum):
        """Record a forwarded signal."""
        self.signals.append(signum)


class Launcher:
    """Hands out FakeChild objects in order and records each launch's command and environment."""

    def __init__(self, *children):
        """Queue the children each launch will return."""
        self.children = list(children)
        self.launches = []

    def __call__(self, command, env):
        """Record the launch and return the next child."""
        self.launches.append((command, env))
        return self.children.pop(0)


class Clock:
    """A clock that advances by a fixed step on each reading, so every run has a known length."""

    def __init__(self, step):
        """Start at zero and advance `step` seconds per call."""
        self.now = 0
        self.step = step

    def __call__(self):
        """Return the time, then move it on."""
        value = self.now
        self.now += self.step
        return value


class SuperviseTests(unittest.TestCase):
    """supervise(): what each daemon exit leads to."""

    def run_supervisor(self, *children, step=1):
        """Supervise with fakes, returning (status, launcher, sleeps)."""
        launcher = Launcher(*children)
        sleeps = []
        self.resyncs = 0

        def resync():
            self.resyncs += 1

        status = triage_supervisor.supervise(["--ollama_review", "m"], popen=launcher, sleep=sleeps.append, clock=Clock(step), resync=resync)
        return status, launcher, sleeps

    def test_clean_exit_stops(self):
        """Status 0 means the daemon chose to stop, so the supervisor stops with it."""
        status, launcher, sleeps = self.run_supervisor(FakeChild(0))
        self.assertEqual(status, 0)
        self.assertEqual(len(launcher.launches), 1)
        self.assertEqual(sleeps, [])

    def test_restart_code_relaunches_immediately_with_the_same_arguments(self):
        """The self-update exit restarts at once, passing the arguments through each time."""
        status, launcher, sleeps = self.run_supervisor(FakeChild(triage_supervisor.RESTART_EXIT_CODE), FakeChild(0))
        self.assertEqual(status, 0)
        self.assertEqual(sleeps, [])
        self.assertEqual(len(launcher.launches), 2)
        for command, env in launcher.launches:
            self.assertEqual(command, [sys.executable, str(triage_supervisor.DAEMON_PATH), "--ollama_review", "m"])
            self.assertEqual(env[triage_supervisor.SUPERVISED_ENV], "1")
            self.assertEqual(env[triage_supervisor.SUPERVISOR_BLOB_ENV], triage_supervisor.SUPERVISOR_BLOB)

    def test_crashes_back_off_doubling_to_a_cap(self):
        """Quick crashes in a row wait longer each time, up to CRASH_DELAY_MAX_SECONDS."""
        crashes = [FakeChild(1) for _ in range(8)]
        status, _, sleeps = self.run_supervisor(*crashes, FakeChild(0))
        self.assertEqual(status, 0)
        self.assertEqual(sleeps, [60, 120, 240, 480, 960, 1800, 1800, 1800])
        self.assertEqual(self.resyncs, 8)

    def test_restart_and_clean_exit_do_not_resync(self):
        """Only a crash resyncs: a self-update exit has already synced, and a clean exit relaunches nothing."""
        self.run_supervisor(FakeChild(triage_supervisor.RESTART_EXIT_CODE), FakeChild(0))
        self.assertEqual(self.resyncs, 0)

    def test_a_long_run_resets_the_back_off(self):
        """A daemon that ran for a healthy while before crashing is restarted after the base delay."""
        status, _, sleeps = self.run_supervisor(FakeChild(1), FakeChild(1), FakeChild(0), step=triage_supervisor.HEALTHY_RUN_SECONDS)
        self.assertEqual(status, 0)
        self.assertEqual(sleeps, [60, 60])

    def test_ctrl_c_waits_for_the_daemon_then_stops(self):
        """Ctrl-C reaches both processes: the supervisor waits for the daemon and does not relaunch it."""
        child = FakeChild(KeyboardInterrupt())
        status, launcher, _ = self.run_supervisor(child)
        self.assertEqual(status, 130)
        self.assertEqual(child.waits, 2)
        self.assertEqual(len(launcher.launches), 1)

    def test_sigterm_is_forwarded_and_stops_the_loop(self):
        """SIGTERM is passed to a running daemon, and its exit then ends supervision instead of a restart."""
        child = FakeChild(-signal.SIGTERM, on_wait=lambda: os.kill(os.getpid(), signal.SIGTERM))
        status, launcher, _ = self.run_supervisor(child)
        self.assertEqual(status, 0)
        self.assertEqual(child.signals, [signal.SIGTERM])
        self.assertEqual(len(launcher.launches), 1)

    def test_sigterm_handler_is_restored(self):
        """supervise() leaves SIGTERM handled as it found it."""
        before = signal.getsignal(signal.SIGTERM)
        self.run_supervisor(FakeChild(0))
        self.assertIs(signal.getsignal(signal.SIGTERM), before)


class SharedConstantTests(unittest.TestCase):
    """The supervisor cannot import the daemon, so the values they share are checked here."""

    def test_constants_match_the_daemon(self):
        """Exit code and environment names must agree, or the daemon never restarts."""
        self.assertEqual(triage_supervisor.RESTART_EXIT_CODE, triage_daemon.RESTART_EXIT_CODE)
        self.assertEqual(triage_supervisor.SUPERVISED_ENV, triage_daemon.SUPERVISED_ENV)
        self.assertEqual(triage_supervisor.SUPERVISOR_BLOB_ENV, triage_daemon.SUPERVISOR_BLOB_ENV)

    def test_paths_match_the_daemon(self):
        """The file the supervisor launches, and its own, are the ones the daemon compares with main."""
        repo = Path(triage_supervisor.__file__).resolve().parent.parent
        self.assertEqual(triage_supervisor.DAEMON_PATH, repo / triage_daemon.DAEMON_RELPATH)
        self.assertTrue((repo / triage_daemon.SUPERVISOR_RELPATH).samefile(triage_supervisor.__file__))

    def test_supervisor_does_not_import_the_daemon(self):
        """Importing the daemon would tie the supervisor's process to code it cannot refresh."""
        source = Path(triage_supervisor.__file__).read_text()
        self.assertNotIn("import triage_daemon", source)

    def test_blob_id_matches_git(self):
        """SUPERVISOR_BLOB must be git's id for the file, which the daemon compares with main."""
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "sample.py"
            path.write_bytes(b"x = 1\n")
            expected = subprocess.run(["git", "hash-object", str(path)], capture_output=True, text=True, check=True).stdout.strip()
            self.assertEqual(triage_supervisor.git_blob_id(path.read_bytes()), expected)


class RealProcessTests(unittest.TestCase):
    """One end-to-end run with a real child process, standing in for the daemon."""

    def test_restart_then_clean_exit(self):
        """A script that asks for a restart once and then exits 0 is run twice, seeing the supervised marker each time."""
        with tempfile.TemporaryDirectory() as tmp:
            runs = Path(tmp) / "runs"
            script = Path(tmp) / "fake_daemon.py"
            script.write_text(
                "import os, sys\n"
                f"runs = {str(runs)!r}\n"
                "with open(runs, 'a') as handle:\n"
                f"    handle.write(os.environ.get({triage_supervisor.SUPERVISED_ENV!r}, '') + ' ' + ' '.join(sys.argv[1:]) + '\\n')\n"
                "count = len(open(runs).read().splitlines())\n"
                f"sys.exit({triage_supervisor.RESTART_EXIT_CODE} if count == 1 else 0)\n"
            )
            original = triage_supervisor.DAEMON_PATH
            triage_supervisor.DAEMON_PATH = script
            try:
                with unittest.mock.patch("builtins.print"):
                    status = triage_supervisor.supervise(["--flag"], sleep=lambda _: self.fail("slept"), resync=lambda: self.fail("synced the clone"))
            finally:
                triage_supervisor.DAEMON_PATH = original
            self.assertEqual(status, 0)
            self.assertEqual(runs.read_text().splitlines(), ["1 --flag", "1 --flag"])


class ResyncCloneTests(unittest.TestCase):
    """resync_clone(): reset the clone to main after a crash, so a merged fix is picked up."""

    def fake_git(self, fail_on=None):
        """Return a stand-in for subprocess.run that records each git step and fails the one containing `fail_on`."""
        calls = []

        def run(cmd, **kwargs):
            calls.append(cmd[3:])
            failed = fail_on is not None and fail_on in cmd
            return subprocess.CompletedProcess(cmd, 1 if failed else 0, "", "boom" if failed else "")

        return run, calls

    def test_fetches_sets_aside_and_resets_to_main(self):
        """The steps sync_repo() would take, in order, against the clone the daemon runs from."""
        run, calls = self.fake_git()
        with unittest.mock.patch("builtins.print"):
            self.assertTrue(triage_supervisor.resync_clone(run=run))
        self.assertEqual([c[0] for c in calls], ["fetch", "stash", "checkout", "reset"])
        self.assertEqual(calls[-1], ["reset", "--hard", "origin/main"])

    def test_a_failed_step_stops_and_reports(self):
        """A failed fetch leaves the clone alone rather than resetting it to a stale origin/main."""
        run, calls = self.fake_git(fail_on="fetch")
        with unittest.mock.patch("builtins.print") as mock_print:
            self.assertFalse(triage_supervisor.resync_clone(run=run))
        self.assertEqual(len(calls), 1)
        self.assertIn("could not resync", mock_print.call_args[0][0])

    def test_missing_git_is_reported(self):
        """No git binary is logged, not raised: the daemon is still relaunched."""

        def run(cmd, **kwargs):
            raise FileNotFoundError("git")

        with unittest.mock.patch("builtins.print"):
            self.assertFalse(triage_supervisor.resync_clone(run=run))

    def test_clone_dir_is_the_daemons_checkout(self):
        """The supervisor resyncs the checkout it launches the daemon from."""
        self.assertEqual(triage_supervisor.CLONE_DIR, triage_supervisor.DAEMON_PATH.parent.parent)


if __name__ == "__main__":
    unittest.main()
