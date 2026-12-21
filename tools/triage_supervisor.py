#!/usr/bin/env python3
"""Keeps tools/triage_daemon.py running, and restarts it when main carries a new version of it.

Run this in place of the daemon, from the bot's dedicated clone, with the daemon's own arguments:

    python3 ~/predbat-triage-bot/batpred/tools/triage_supervisor.py [--ollama_review MODEL ...]

Every argument is passed through to the daemon unchanged.

The daemon checks main at the end of each poll cycle, once its flows are done. When
tools/triage_daemon.py there differs from the code it is running, it resets the clone to main
and exits with RESTART_EXIT_CODE, and this supervisor starts it again straight away on the new
code. The daemon does that only when it was started by this supervisor and is running from the
clone; run on its own, it just says a newer version is waiting.

Other exits:

- 0 (the daemon stopped itself): the supervisor stops too.
- Anything else (a crash): the daemon is started again after CRASH_DELAY_SECONDS, doubling on
  each crash in a row up to CRASH_DELAY_MAX_SECONDS. A run that lasted HEALTHY_RUN_SECONDS
  counts as healthy and resets the delay. Before each such restart the clone is reset to main
  (resync_clone()). The daemon is the only other thing that fetches, so without this a daemon
  that crashes on every start would never see the fix for it merge.
- Ctrl-C reaches both processes; the supervisor waits for the daemon to exit, then stops.
  SIGTERM (a LaunchAgent being unloaded) is passed on to the daemon the same way.

This file is not refreshed while it runs. Python reads the whole script at startup, so the
clone being reset under it changes nothing until it is restarted by hand. The daemon prints
a line when main has a different triage_supervisor.py from the one running, so a change here
is not missed. Deliberately small and standalone - it never imports the daemon - so that the
part of the bot that cannot update itself rarely needs to. Its only git use is resync_clone().
"""

import hashlib
import os
import signal
import subprocess
import sys
import time
from pathlib import Path

# Shared with triage_daemon.py, which cannot be imported here: test_triage_supervisor.py
# checks the two copies match.
RESTART_EXIT_CODE = 75
SUPERVISED_ENV = "TRIAGE_SUPERVISED"
SUPERVISOR_BLOB_ENV = "TRIAGE_SUPERVISOR_BLOB"

DAEMON_PATH = Path(__file__).resolve().parent / "triage_daemon.py"
CLONE_DIR = DAEMON_PATH.parent.parent
CRASH_DELAY_SECONDS = 60
CRASH_DELAY_MAX_SECONDS = 1800
HEALTHY_RUN_SECONDS = 600


def git_blob_id(data):
    """Return the id git gives a file with these bytes, so it can be compared with a commit's tree."""
    return hashlib.sha1(b"blob %d\0" % len(data) + data).hexdigest()


# Read once at startup: the code this process is actually running, whatever the file says later.
SUPERVISOR_BLOB = git_blob_id(Path(__file__).read_bytes())


def log(message):
    """Print one supervisor line, flushed so it interleaves correctly with the daemon's output."""
    print(f"[supervisor] {message}", flush=True)


def daemon_env():
    """Environment for the daemon: ours, plus the markers that let it restart itself and spot a stale supervisor."""
    env = dict(os.environ)
    env[SUPERVISED_ENV] = "1"
    env[SUPERVISOR_BLOB_ENV] = SUPERVISOR_BLOB
    return env


def resync_clone(run=subprocess.run):
    """Reset the clone to origin/main after a crash, so the relaunch runs whatever main now holds.

    The daemon's sync_repo() does the same and more before each flow, but only a daemon that is
    running can call it. Uncommitted work a crashed flow left behind is stashed first, as
    sync_repo() does, so it can still be looked at. Best effort: a failure is logged and the
    daemon is relaunched on the clone as it is.
    """
    git = ["git", "-C", str(CLONE_DIR)]
    steps = [
        git + ["fetch", "origin", "main"],
        git + ["stash", "push", "-m", f"triage-supervisor: left behind by a crashed daemon, set aside {time.strftime('%Y-%m-%d %H:%M:%S')}"],
        git + ["checkout", "-f", "main"],
        git + ["reset", "--hard", "origin/main"],
    ]
    for step in steps:
        try:
            result = run(step, capture_output=True, text=True, check=False)
        except OSError as exc:
            log(f"could not resync the clone ({exc}) - relaunching on it as it is")
            return False
        if result.returncode != 0:
            log(f"could not resync the clone: `{' '.join(step[3:5])}` failed ({result.stderr.strip()}) - relaunching on it as it is")
            return False
    return True


def next_crash_delay(delay, ran_for):
    """Return the wait before restarting after a crash, and the delay to use for the next one."""
    if ran_for >= HEALTHY_RUN_SECONDS:
        delay = CRASH_DELAY_SECONDS
    return delay, min(delay * 2, CRASH_DELAY_MAX_SECONDS)


def supervise(daemon_args, popen=subprocess.Popen, sleep=time.sleep, clock=time.monotonic, resync=resync_clone):
    """Run the daemon until it stops cleanly or is interrupted, and return the supervisor's exit status."""
    command = [sys.executable, str(DAEMON_PATH), *daemon_args]
    delay = CRASH_DELAY_SECONDS
    stopping = False
    child = None

    def forward_sigterm(signum, frame):
        """Stop the daemon and then ourselves, rather than leave it running orphaned."""
        nonlocal stopping
        stopping = True
        if child is not None and child.poll() is None:
            child.send_signal(signal.SIGTERM)
        else:
            # Between runs, in a crash back-off: sleep() would otherwise carry on for up to
            # CRASH_DELAY_MAX_SECONDS after the handler returns.
            log("stopped during a restart back-off")
            raise SystemExit(0)

    previous_handler = signal.signal(signal.SIGTERM, forward_sigterm)
    try:
        while True:
            started = clock()
            child = popen(command, env=daemon_env())
            try:
                returncode = child.wait()
            except KeyboardInterrupt:
                # The terminal sent Ctrl-C to the daemon too: let it finish its own shutdown.
                log("interrupted - waiting for the daemon to exit")
                child.wait()
                return 130
            if stopping:
                log(f"stopped (daemon exited with status {returncode})")
                return 0
            if returncode == 0:
                log("daemon exited cleanly - stopping")
                return 0
            if returncode == RESTART_EXIT_CODE:
                log("daemon updated itself from main - restarting it")
                delay = CRASH_DELAY_SECONDS
                continue
            wait, delay = next_crash_delay(delay, clock() - started)
            log(f"daemon exited with status {returncode} - restarting in {wait}s")
            try:
                sleep(wait)
            except KeyboardInterrupt:
                return 130
            resync()
    finally:
        signal.signal(signal.SIGTERM, previous_handler)


def main():
    """Supervise the daemon with this script's own arguments."""
    log(f"supervising {DAEMON_PATH} (supervisor {SUPERVISOR_BLOB[:8]})")
    raise SystemExit(supervise(sys.argv[1:]))


if __name__ == "__main__":
    main()
