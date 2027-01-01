"""Standalone mode wrapper for running PredBat outside AppDaemon.

Provides the Hass class that emulates the AppDaemon interface for standalone
execution, including YAML configuration loading, secret management, log
rotation, scheduled callback execution, and file change detection for
development hot-reload.

Despite the "outside AppDaemon" framing (legacy naming, kept for history), this
IS the class predbat.PredBat actually inherits from in every currently
supported install path - the Predbat app/addon and Docker both run this
standalone-style loader, not a real appdaemon package. The genuinely
AppDaemon-hosted install method has been retired (docs/install.md); there is
no appdaemon dependency anywhere in this repo, and no conditional import
branches to a different hass module. So Hass.log() below - and the write-time
secret redaction in it (GH#4770) - is not a partial mitigation that misses an
AppDaemon-hosted population still running elsewhere: there is no such
population left to miss. Flagging this explicitly because the class/module
docstrings alone would lead a reviewer to (reasonably) suspect the opposite.
"""

import yaml
import sys
import asyncio
import os
import subprocess

from log_secrets import LogRedaction
from utils import redact_log_line


def write_git_version_marker():
    """
    Best-effort: when running from a git checkout - directly, or via the symlinked
    .py files that coverage/standalone_ha sets up for a live-HA dev run - record the
    commit as git_version.txt next to this file (predbat.py resolves its own __file__
    to the same directory) so predbat.py can show it instead of just the release tag.
    Runs before predbat is imported, since that's when predbat.py reads the marker.
    Silently does nothing if git isn't available or this isn't a checkout.
    """
    this_dir = os.path.dirname(os.path.abspath(__file__))
    repo_dir = os.path.dirname(os.path.realpath(__file__))
    try:
        commit = subprocess.check_output(["git", "-C", repo_dir, "rev-parse", "--short", "HEAD"], stderr=subprocess.DEVNULL).decode().strip()
        dirty = bool(subprocess.check_output(["git", "-C", repo_dir, "status", "--porcelain"], stderr=subprocess.DEVNULL).decode().strip())
        with open(os.path.join(this_dir, "git_version.txt"), "w") as f:
            f.write(commit + ("-dirty" if dirty else ""))
    except Exception:
        pass


write_git_version_marker()

import predbat
from utils import describe_apps_yaml_error, load_apps_yaml, load_secrets, predbat_log_count, predbat_log_name, rotate_predbat_logs
import time
from datetime import datetime, timedelta, timezone
from multiprocessing import set_start_method
import functools
import threading
import traceback


def check_modified(py_files, start_time):
    """
    Check if .py file was changed since we started

    start_time is a time.time() timestamp, compared with each file's mtime as it is: a naive local time would
    repeat an hour when the clocks go back, and a file written before a restart in that hour would look newer (#5770)
    """

    # Check the last modified timestamp of each .py file
    for file_path in py_files:
        if os.path.exists(file_path):
            if os.path.getmtime(file_path) > start_time:
                print("File {} was modified".format(file_path))
                return True
        else:
            print("File {} does not exist".format(file_path))
            return True
    return False


def resolve_apps_yaml_path(apps_file=None):
    """
    Resolve the one real apps.yaml path this instance is actually configured to use, using the
    same PREDBAT_APPS_FILE resolution applied when the config itself is loaded.

    Pass the instance's own apps_file (Hass.apps_file) so the answer is per instance; with no
    argument it falls back to the process environment.
    """
    return os.path.abspath(apps_file or os.getenv("PREDBAT_APPS_FILE", "apps.yaml"))


def collect_watch_files(roots, apps_file_path):
    """
    Build the list of files to watch for changes: every .py file under the given root
    directories, plus the one real apps.yaml file this instance is actually configured to use.

    Deliberately does NOT match a file just because it happens to be named "apps.yaml" -
    tools that write their own scratch apps.yaml-shaped files elsewhere under the same tree
    (e.g. the Annual prediction tool's isolated headless work directory, see annual.py's
    write_minimal_apps_yaml()) would otherwise be indistinguishable from the real config file,
    forcing an unwanted restart of the live instance whenever they run (#4397, #4396).
    """
    apps_file_path = os.path.abspath(apps_file_path)
    py_files = []
    seen_files = set()
    for root_dir in roots:
        for root, _dirs, files in os.walk(root_dir):
            for file in files:
                if file.startswith("."):
                    continue
                full_path = os.path.abspath(os.path.join(root, file))
                if full_path in seen_files:
                    continue
                if file.endswith(".py") or full_path == apps_file_path:
                    py_files.append(full_path)
                    seen_files.add(full_path)

    # The real configured apps.yaml might not live under any of the walked roots at all
    # (e.g. PREDBAT_APPS_FILE pointing somewhere the roots don't reach) - always include it
    # explicitly if it exists, rather than silently dropping config-change watching entirely
    # just because the walk never happened to encounter it (Copilot review on #4401).
    if apps_file_path not in seen_files and os.path.exists(apps_file_path):
        py_files.append(apps_file_path)
        seen_files.add(apps_file_path)

    return py_files


async def main():
    print("**** Starting Standalone Predbat ****")
    start_time = time.time()

    try:
        p_han = predbat.PredBat()
    except Exception as e:
        print("Error: Failed to construct predbat {}".format(e))
        print(traceback.format_exc())
        return

    try:
        p_han.initialize()
    except Exception as e:
        print("Error: Failed to initialise predbat {}".format(e))
        print(traceback.format_exc())
        await p_han.stop_all()
        return

    #
    #   Adding additional root to monitor
    #

    # List of root directories to search
    # HA changed terminology from 'addons' to 'apps' in HA 2026.2 with 'addon_configs' becoming 'app_configs' but retained
    # the old directory names for transition
    #
    # At present have not changed Predbat directory call in order to not break installations that are still using an older HA supervisor
    # Propose in Feb 2027 that Predbat be changed to use the new directory call
    roots = [".", "/addon"]

    # Find all .py files in the directory hierarchy, plus the one real apps.yaml this
    # instance is actually configured to use (not any file that merely happens to share
    # that name elsewhere in the tree - see #4397/#4396)
    py_files = collect_watch_files(roots, resolve_apps_yaml_path(p_han.apps_file))

    print("Watching {} for changes".format(py_files))

    # Runtime loop
    count = 0
    while True:
        time.sleep(1)
        await p_han.timer_tick()
        if p_han.fatal_error:
            print("Stopping Predbat due to fatal error....")
        elif p_han.restart_requested:
            print("Stopping Predbat due to restart request....")
        elif (count % 5 == 0) and check_modified(py_files, start_time):
            p_han.restart_requested = True
            print("Stopping Predbat due to file changes....")
        else:
            count += 1
            continue
        await p_han.stop_all()
        break


if __name__ == "__main__":
    set_start_method("fork")
    asyncio.run(main())
    sys.exit(0)


class Hass(LogRedaction):
    """Standalone mode wrapper emulating the AppDaemon interface.

    Enables PredBat to run outside Home Assistant/AppDaemon with YAML
    config loading, secret management, log rotation, scheduled callbacks,
    and file change detection for development hot-reload.

    log()'s credential-redaction cache lives in LogRedaction (log_secrets.py) rather
    than here, so it carries its own state and needs nothing from this __init__
    (GH#5169).
    """

    def log(self, msg, quiet=True):
        """
        Log a message to the logfile
        """
        # Redacted here, at the point the line is written, not at serve/download time: some users
        # copy predbat.log directly off a Samba share exposing the addon's config directory,
        # bypassing every HTTP/MCP endpoint a download-time scrub could sit behind (GH#4770).
        msg = redact_log_line(str(msg), self._log_secret_pattern())
        message = "{}: {}\n".format(datetime.now(), msg)
        self.logfile.write(message)
        self.logfile.flush()
        msg_lower = msg.lower()
        if not quiet or msg_lower.startswith("error") or msg_lower.startswith("warn") or msg_lower.startswith("info"):
            print(message, end="")

        # Total logfiles to keep including the live one, so max_logs rotated copies.
        max_logs = predbat_log_count(self.args) - 1

        log_size = self.logfile.tell()
        if log_size > 10000000 and threading.current_thread() is threading.main_thread():
            # Only rotate from the main thread to avoid race conditions with
            # component threads that also call log().
            rotate_predbat_logs(max_logs)

            self.logfile.close()
            os.rename("predbat.log", predbat_log_name(1))
            self.logfile = open("predbat.log", "w")

    async def run_in_executor(self, callback, *args):
        """
        Run a blocking function in a worker thread and await its result without blocking the event loop.

        The function used to be submitted inside a `with ThreadPoolExecutor()` block, whose exit waits for
        the worker synchronously, so the calling event loop froze for the whole call. On the HA web socket
        loop that deadlocked any callback that itself made a web socket service call (the upgrade and
        save/restore notifications, #3460). An exception is logged and None returned, as callers never
        relied on one being raised (the old version dropped it silently).
        """
        loop = asyncio.get_running_loop()
        # Kept on the loop itself so it lives exactly as long as the loop: an asyncio.Lock holds a
        # reference to its loop, so a module-level dict keyed by loop would keep closed loops alive.
        lock = getattr(loop, "predbat_executor_lock", None)
        if lock is None:
            lock = loop.predbat_executor_lock = asyncio.Lock()
        # One call at a time per event loop, as when each call blocked its loop: two web page
        # selections must not interleave their read-modify-write of the same setting. Per loop, not
        # global, because a standalone loopback service call re-enters on a fresh loop in the worker.
        # The lock is released when the worker finishes, not when the awaiting task does, so a caller
        # cancelled mid-call (a web client disconnecting) cannot let the next call overlap its worker.
        await lock.acquire()
        try:
            future = loop.run_in_executor(None, functools.partial(callback, *args))
        except BaseException:
            lock.release()
            raise
        future.add_done_callback(lambda done: (lock.release(), done.cancelled() or done.exception()))
        try:
            return await asyncio.shield(future)
        except Exception as e:
            self.log("Error: {} raised an exception: {}".format(getattr(callback, "__name__", callback), e))
            self.log("Error: " + traceback.format_exc())
            return None

    async def task_waiter_async(self, task):
        """
        Waits for a task to complete async
        """
        await task

    def task_waiter(self, task):
        """
        Waits for a task to complete
        """
        asyncio.run(self.task_waiter_async(task))

    def create_task(self, task, name="TaskCreate"):
        """
        Creates a new thread to run the task in
        """
        self.log("Creating task: {}".format(task), quiet=False)
        t1 = threading.Thread(name=name, target=self.task_waiter, args=[task])
        t1.start()
        self.threads.append(t1)
        return t1

    async def stop_all(self):
        """
        Stop Predbat
        """
        self.log("Stopping Predbat", quiet=False)
        await self.terminate()

        for t in self.threads:
            t.join(5 * 60)
        self.logfile.close()

    def __init__(self, apps_file=None, secrets_file=None):
        """
        Start Predbat

        apps_file / secrets_file override $PREDBAT_APPS_FILE / $PREDBAT_SECRETS_FILE for this
        instance only. The environment is read once, here, and the values kept on the instance,
        so several engines in one process can each load their own configuration.
        """
        self.apps_file = apps_file if apps_file is not None else os.getenv("PREDBAT_APPS_FILE", "apps.yaml")
        self.secrets_file = secrets_file if secrets_file is not None else os.getenv("PREDBAT_SECRETS_FILE")
        self.args = {}
        self.run_list = []
        self.threads = []
        self.fatal_error = False
        self.hass_api_version = 2

        self.logfile = open("predbat.log", "a")

        # Load apps.yaml (resolving !secret) through the shared loader
        try:
            self.args, self.secrets = load_apps_yaml(apps_file=self.apps_file, log=self.log, secrets_file=self.secrets_file)
        except (yaml.YAMLError, KeyError, OSError) as exc:
            # Logged rather than printed so the reason reaches predbat.log, not only the add-on
            # console - the process exits before the web interface starts, so a bare print left
            # predbat.log showing nothing but the restart loop (GH#5530). The secret names let
            # the message repeat a mistyped reference without echoing an unknown tag that might
            # be a pasted credential.
            secret_names = load_secrets(log=lambda message, **kwargs: None, secrets_file=self.secrets_file).keys()
            self.log(describe_apps_yaml_error(exc, apps_file=self.apps_file, secret_names=secret_names), quiet=False)
            sys.exit(1)

        # Both args and secrets have just been populated, so the redaction pattern built from them
        # (GH#4770) is stale - drop it so the next log() call rebuilds from the loaded config.
        self._invalidate_log_secret_pattern()

    def run_every(self, callback, next_time, run_every, **kwargs):
        """
        Run a function every x seconds
        """
        self.run_list.append({"callback": callback, "next_time": next_time, "run_every": run_every, "kwargs": kwargs})
        return True

    async def timer_tick(self, now=None):
        """
        Timer tick function, executes tasks at the correct time

        Due times are kept in UTC: the local wall clock repeats an hour when the clocks go back, and a due time
        compared with it would then stall every task for up to an hour (#5770). A naive due time, as some callers
        pass, is read as the host's local time once and kept in UTC from then on; now likewise.
        """
        now = (now or datetime.now(timezone.utc)).astimezone(timezone.utc)
        for item in self.run_list:
            item["next_time"] = item["next_time"].astimezone(timezone.utc)
            if now > item["next_time"]:
                try:
                    item["callback"](None)
                except Exception as e:
                    self.log("Error: timer_tick caught exception: {}".format(e), quiet=False)
                    print(traceback.format_exc())
                while now > item["next_time"]:
                    run_every = timedelta(seconds=item["run_every"])
                    item["next_time"] += run_every
