# -----------------------------------------------------------------------------
# Predbat Home Battery System
# Copyright Trefor Southwell 2026 - All Rights Reserved
# This application maybe used for personal use only and not for commercial use
# -----------------------------------------------------------------------------
# fmt off
# pylint: disable=consider-using-f-string
# pylint: disable=line-too-long

"""
Run unit_test.py --jobs N: the selected tests shared out between N worker processes as they run.

Each worker is unit_test.py --worker. It reads a test name from its stdin, runs that test, prints a "Worker finished"
line, and waits for the next. The tests sit in one queue, longest first, and each worker is handed the next one as
soon as it finishes the last, so the workers end at about the same time however much one test is slowed by the
others running alongside it. A worker that fails a test stops there, as a serial run would; the others carry on
with the rest of the queue.

Each worker writes everything it prints to a log file of its own. Only the runner's own lines (each test's start,
pass or fail) are copied to the console as they happen, tagged with the worker, so a run that stalls still shows
which test is running. A worker that fails has its whole log printed at the end, with a command that runs the
same tests in the same order in one process, which is how to repeat a failure that depends on what ran before.

Each console line starts with the time so far and an estimate of the time left: the timings table's times for the
tests still to finish, scaled by how much faster or slower than the table the finished ones ran (see Progress).

The workers can't share a working directory: tests write fixed names there (predbat_config.json, which later
tests read back, plan_orig.html, ./temp_octopus and more), so workers running at once would read each other's
files or delete them mid-test. Each worker runs instead in a directory of its own laid out like the repository:
its own coverage/ holding links to the files git tracks in coverage/, and links to everything else at the top
of the repository, so relative paths such as cases/ and ../apps/predbat resolve as they do in coverage/ while
whatever a test writes stays in that worker's directory.

numpy's BLAS library sizes its thread pool to the whole machine, so N workers on an N-core runner would start
N times as many BLAS threads as there are cores, and tests that lean on numpy ran several times slower for it.
Each worker is given the cores divided by the number of workers instead (worker_environment()).
"""

import collections
import json
import os
import re
import shutil
import subprocess
import sys
import threading
import time

# Printed by unit_test.py --worker after each test, to ask for the next one
WORKER_FINISHED = re.compile(r"^\*\*\*\* Worker finished: (\S+) (passed|failed)")

# The lines unit_test.py prints for each test and at the end of a run. Tests print "****" headings of their own,
# which stay in the worker's log
PROGRESS_LINE = re.compile(r"^\*\*\*\* (Running: |Skipping: |ERROR|All tests passed)|^\*\*\*\* .*(PASSED|FAILED) in [0-9.]+s")

# The thread counts numpy's BLAS libraries read when they load: OpenBLAS (Linux and Windows wheels), OpenMP builds,
# MKL, and Accelerate's vecLib (macOS wheels)
BLAS_THREAD_VARIABLES = ("OPENBLAS_NUM_THREADS", "OMP_NUM_THREADS", "MKL_NUM_THREADS", "VECLIB_MAXIMUM_THREADS")


# The test a worker's "Running:" line starts, and the time its PASSED or FAILED line says it took
RUNNING_LINE = re.compile(r"^\*\*\*\* Running: (\S+)")
RESULT_TIME = re.compile(r"(?:PASSED|FAILED) in ([0-9.]+)s")


def progress_line(column, index, count, line):
    """Return line as the console shows it in a run: column (Progress.column(), the time so far and the time left) and
    [index/count] in front. --jobs counts its workers there, a serial run its tests.
    """
    return "{} [{}/{}] {}".format(column, index, count, line.rstrip())


def format_duration(seconds):
    """Return seconds as minutes:seconds, such as 1:05."""
    seconds = max(0, int(round(seconds)))
    return "{}:{:02d}".format(seconds // 60, seconds % 60)


class Progress:
    """How long a --jobs run has been going, and an estimate of how long it has left.

    Each test is expected to take its time in the timings table (a test the table doesn't list, the mean of those it
    does). As tests the table lists finish, the time they reported over the time it expected gives a scale for the rest: a
    machine running the tests at half the table's speed, or slowed by the workers competing for its cores, doubles
    the estimate for every test still to finish. Each test also costs a little the table doesn't hold, from the
    worker making it a fresh Predbat and asking for the next test, so the average of that is added once per test.
    What is left is the estimate for the tests not yet started plus what remains of each one running, shared between
    the workers still going, but never less than the running test furthest from finishing, as one test can't be split
    between workers.
    """

    def __init__(self, names, timings=None, workers=1, clock=time.time):
        """Expect names to run across workers, timed by clock, taking the times in timings (test name to seconds)."""
        timings = timings or {}
        known = [float(timings[name]) for name in names if name in timings]
        default = sum(known) / len(known) if known else 1.0
        self.expected = {name: float(timings.get(name, default)) for name in names}
        # Tests the table doesn't list, whose times say nothing about how the table compares with this run
        self.unlisted = {name for name in names if name not in timings}
        self.clock = clock
        self.start = clock()
        self.workers = max(1, int(workers))
        self.not_started = sum(self.expected.values())
        self.not_started_count = len(self.expected)
        self.running = {}
        self.done_expected = 0.0
        self.done_actual = 0.0
        self.done_overhead = 0.0
        self.done_count = 0
        self.lock = threading.Lock()

    def started(self, name, since=None):
        """Record that name has started, its worker having been asked to run it at since (by default, now)."""
        with self.lock:
            if name in self.expected and name not in self.running:
                self.not_started -= self.expected[name]
                self.not_started_count -= 1
                self.running[name] = self.clock() if since is None else since

    def finished(self, name, seconds=None):
        """Record that name has finished, reporting it took seconds (by default, all the time since it started)."""
        with self.lock:
            started = self.running.pop(name, None)
            if name not in self.expected:
                return
            if started is None:
                self.not_started -= self.expected[name]
                self.not_started_count -= 1
            wall = self.clock() - started if started is not None else None
            if seconds is None:
                seconds = wall if wall is not None else self.expected[name]
            if name not in self.unlisted:
                self.done_expected += self.expected[name]
                self.done_actual += float(seconds)
            self.done_overhead += max(0.0, wall - float(seconds)) if wall is not None else 0.0
            self.done_count += 1

    def worker_stopped(self):
        """Record that a worker has stopped, leaving the rest of the tests to fewer workers."""
        with self.lock:
            self.workers = max(1, self.workers - 1)

    def scale(self):
        """Return how much longer than the timings table the finished tests took (1 until some have)."""
        with self.lock:
            return self._scale()

    def overhead(self):
        """Return the average time each finished test cost beyond the time it reported (0 until some have)."""
        with self.lock:
            return self._overhead()

    def _scale(self):
        """scale(), with the lock held."""
        return self.done_actual / self.done_expected if self.done_expected > 0 and self.done_actual > 0 else 1.0

    def _overhead(self):
        """overhead(), with the lock held."""
        return self.done_overhead / self.done_count if self.done_count else 0.0

    def remaining(self):
        """Return the estimated seconds until the last test finishes."""
        with self.lock:
            scale = self._scale()
            overhead = self._overhead()
            now = self.clock()
            running_left = [max(0.0, self.expected[name] * scale + overhead - (now - started)) for name, started in self.running.items()]
            work = max(0.0, self.not_started) * scale + max(0, self.not_started_count) * overhead + sum(running_left)
            return max(max(running_left, default=0.0), work / self.workers)

    def column(self):
        """Return the time column for a progress line: time so far and estimated time left, such as " 0:45 ~1:10 left"."""
        return "{:>5} ~{} left".format(format_duration(self.clock() - self.start), format_duration(self.remaining()))


def is_progress_line(line):
    """Return True if line is one unit_test.py prints for each test or at the end of a run, so belongs on the console."""
    return bool(PROGRESS_LINE.match(line))


def worker_commands(script, count, log_dir, extra_args=(), coverage=False):
    """Return the command for each of count workers: script run with --worker, writing its run times to log_dir/timings_<i>.json.

    With coverage, each worker runs under coverage run --parallel-mode instead, its data file named after
    log_dir/coverage_<i>. Workers run in directories of their own, removed once they pass, so the data file has
    to land in log_dir, which outlives them; --parallel-mode keeps each worker's file apart for coverage combine.
    """
    commands = []
    for index in range(1, count + 1):
        worker = [script, "--worker", "--timings-out", os.path.join(log_dir, "timings_{}.json".format(index))] + list(extra_args)
        if coverage:
            commands.append([sys.executable, "-m", "coverage", "run", "--parallel-mode", "--data-file", os.path.join(log_dir, "coverage_{}".format(index))] + worker)
        else:
            commands.append([sys.executable] + worker)
    return commands


def worker_coverage_files(log_dir):
    """Return the parallel-mode coverage data files the workers in log_dir wrote, sorted by name.

    --parallel-mode names each file after its --data-file plus the host, pid and a random suffix, so every
    coverage_<i> base gets one file, and only regular files count.
    """
    return sorted(os.path.join(log_dir, name) for name in os.listdir(log_dir) if name.startswith("coverage_") and os.path.isfile(os.path.join(log_dir, name)))


def combine_worker_coverage(log_dir, data_file):
    """Combine the workers' parallel-mode coverage files in log_dir into data_file; False when there is nothing
    to combine or coverage combine fails."""
    files = worker_coverage_files(log_dir)
    if not files:
        return False
    return subprocess.run([sys.executable, "-m", "coverage", "combine", "--data-file", data_file] + files).returncode == 0


def gate_worker_coverage(log_dir, data_file, checker):
    """Combine the workers' coverage files in log_dir into data_file and run checker on it.

    Returns the checker's exit code - 0 when every measured module meets the floor, 1 when one sits below it,
    2 when the data can't be read - or 1 when there is no worker coverage data to gate on, so a run that forgot
    to measure fails loudly instead of passing silently.
    """
    if not combine_worker_coverage(log_dir, data_file):
        return 1
    return subprocess.run([sys.executable, checker, "--data-file", data_file]).returncode


def worker_timings_paths(commands):
    """Return the timings file each command from worker_commands() writes, the path after its --timings-out."""
    return [command[command.index("--timings-out") + 1] for command in commands if "--timings-out" in command]


def usable_cpus(quota_cpus):
    """Return how many cores the workers can share: quota_cpus (a cgroup quota, see utils.available_cpu_count()), or
    fewer when this process is pinned to fewer, as docker --cpuset-cpus and Kubernetes CPU sets do."""
    try:
        return max(1, min(int(quota_cpus), len(os.sched_getaffinity(0))))
    except (AttributeError, OSError):
        return max(1, int(quota_cpus))  # No affinity mask to read (macOS, Windows)


# How many workers --jobs auto runs at most. 4 is what the timings were measured with (CI passes --jobs 6
# explicitly); more workers each hold their own Predbat and numpy, for a smaller saving once the longest tests
# set the run time
AUTO_JOBS = 4


def resolve_jobs(jobs, cpus, serial_reason=None):
    """Return how many workers to run for --jobs jobs, an integer or "auto", on cpus usable cores.

    "auto" (which ./run_all passes) runs min(AUTO_JOBS, cpus) workers, unless serial_reason says the run must stay in
    one process: tests picked by name or keyword, whose whole output the developer wants to see, a --shuffle order
    that must repeat exactly, or the modes that don't run the test registry. Returns None for a value that is neither.
    """
    if str(jobs).strip().lower() == "auto":
        return 1 if serial_reason else max(1, min(AUTO_JOBS, int(cpus)))
    try:
        return max(1, int(jobs))
    except (TypeError, ValueError):
        return None


def worker_environment(environ, jobs, cpus):
    """Return the environment to run each of jobs workers in, on a machine with cpus usable cores.

    Each worker gets cpus // jobs BLAS threads (at least 1), unless environ already sets that variable, and unbuffered
    output so its lines arrive as they happen.
    """
    env = dict(environ, PYTHONUNBUFFERED="1")
    threads = str(max(1, int(cpus) // max(1, int(jobs))))
    for name in BLAS_THREAD_VARIABLES:
        env.setdefault(name, threads)
    return env


def tracked_entries(run_dir):
    """Return the names in run_dir that git tracks something under, or every name in run_dir when git can't say."""
    try:
        listing = subprocess.run(["git", "ls-files"], cwd=run_dir, capture_output=True, text=True, check=True).stdout
    except (OSError, subprocess.CalledProcessError):
        return sorted(os.listdir(run_dir))
    names = {path.split("/")[0] for path in listing.splitlines() if path}
    return sorted(name for name in names if os.path.exists(os.path.join(run_dir, name)))


def make_worker_dir(run_dir, worker_root):
    """Lay out worker_root like run_dir's parent and return the directory in it to run a worker from.

    Every entry of run_dir's parent except run_dir becomes a link, and run_dir becomes a real directory of links to
    the entries tracked_entries() lists. Files a test writes then land in worker_root rather than in run_dir.
    """
    run_dir = os.path.abspath(run_dir)
    parent = os.path.dirname(run_dir)
    os.makedirs(worker_root)
    for name in os.listdir(parent):
        if name != os.path.basename(run_dir):
            os.symlink(os.path.join(parent, name), os.path.join(worker_root, name))
    worker_run_dir = os.path.join(worker_root, os.path.basename(run_dir))
    os.makedirs(worker_run_dir)
    for name in tracked_entries(run_dir):
        os.symlink(os.path.join(run_dir, name), os.path.join(worker_run_dir, name))
    return worker_run_dir


def repeat_command(names):
    """Return the command that runs names, in that order, in one process: how to repeat a failed worker's run."""
    return "./run_all " + " ".join("--test {}".format(name) for name in names)


class _Queue:
    """The tests not yet handed to a worker, shared between the workers' threads."""

    def __init__(self, names):
        """Hold names in the order they are to be handed out."""
        self.names = collections.deque(names)
        self.lock = threading.Lock()

    def take(self):
        """Return the next test name, or None once every test has been handed out."""
        with self.lock:
            return self.names.popleft() if self.names else None

    def remaining(self):
        """Return the test names never handed out."""
        with self.lock:
            return list(self.names)


def _serve(index, count, process, queue, log_path, lock, out, ran, finished, progress):
    """Hand worker index tests from queue until it fails one or the queue runs out, logging all it prints.

    Its progress lines (is_progress_line()) also go to out, after the time column from progress, which is told as
    each test starts and finishes. ran[index] records the tests it was given, in order, and finished[index] the time
    it exited, as the workers are waited for in turn, not as they finish.
    """
    current = [None]
    # When the worker was asked for its next test, so the time it spends before the test's own clock starts counts
    # as that test's overhead. Not for its first, which waits for the worker to start up
    asked_at = [None]

    def hand_out():
        """Send the worker its next test, or close its stdin, which tells it to finish, when there is none."""
        name = queue.take()
        try:
            if name is None:
                process.stdin.close()
            else:
                asked_at[0] = time.time() if ran[index] else None
                ran[index].append(name)
                process.stdin.write(name + "\n")
                process.stdin.flush()
        except (BrokenPipeError, OSError, ValueError):
            pass  # The worker has already exited; its exit code and log say why

    hand_out()
    with open(log_path, "w") as log:
        for line in process.stdout:
            log.write(line)
            if is_progress_line(line):
                running = RUNNING_LINE.match(line)
                result = RESULT_TIME.search(line)
                if running:
                    current[0] = running.group(1)
                    progress.started(current[0], asked_at[0])
                elif result and current[0]:
                    progress.finished(current[0], float(result.group(1)))
                    current[0] = None
                with lock:
                    out(progress_line(progress.column(), index, count, line))
            match = WORKER_FINISHED.match(line)
            if match:
                if match.group(2) == "passed":
                    hand_out()
                else:
                    try:
                        process.stdin.close()
                    except (OSError, ValueError):
                        pass
    process.wait()
    finished[index] = time.time()
    if current[0]:
        progress.finished(current[0])  # Its test ended without a result line, as when the worker crashes
    progress.worker_stopped()


def run_workers(commands, names, log_dir, out=print, run_dir=None, env=None, timings=None):
    """Run the tests names across one worker per command, and return (results, tests never handed out).

    Each result is (index, return code, seconds, log path, tests it was given, in order). out is called with each line
    to show, each progress line led by the time so far and an estimate of the time left (see Progress), from the run
    times in timings; a failed worker's whole log and the command to repeat its run go to out once every worker has
    finished. With run_dir, each worker runs in a directory of its own made by make_worker_dir() under log_dir, which
    is removed afterwards if the worker passed and kept, with whatever its tests wrote, if it failed. env is the
    environment the workers run in (see worker_environment()); by default this process's, with unbuffered output.
    """
    os.makedirs(log_dir, exist_ok=True)
    env = env if env is not None else dict(os.environ, PYTHONUNBUFFERED="1")
    count = len(commands)
    queue = _Queue(names)
    lock = threading.Lock()
    ran = {index: [] for index in range(1, count + 1)}
    finished = {}
    progress = Progress(names, timings, count)
    start = time.time()
    running = []
    for index, command in enumerate(commands, start=1):
        log_path = os.path.join(log_dir, "worker_{}.log".format(index))
        cwd = make_worker_dir(run_dir, os.path.join(log_dir, "worker_{}".format(index))) if run_dir else None
        process = subprocess.Popen(command, stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True, errors="replace", env=env, cwd=cwd)
        thread = threading.Thread(target=_serve, args=(index, count, process, queue, log_path, lock, out, ran, finished, progress), daemon=True)
        thread.start()
        running.append((index, process, thread, log_path))

    results = []
    for index, process, thread, log_path in running:
        thread.join()
        results.append((index, process.returncode, finished.get(index, time.time()) - start, log_path, ran[index]))
        if run_dir and process.returncode == 0:
            shutil.rmtree(os.path.join(log_dir, "worker_{}".format(index)), ignore_errors=True)

    for index, returncode, _, log_path, worker_ran in results:
        if returncode != 0:
            out("**** Worker {}/{} FAILED (exit code {}) - its full output follows ({}) ****".format(index, count, returncode, log_path))
            with open(log_path, errors="replace") as log:
                for line in log:
                    out(line.rstrip("\n"))
            out("**** To repeat worker {}/{}'s run, with the same tests in the same order in one process: {} ****".format(index, count, repeat_command(worker_ran)))
    return results, queue.remaining()


def merge_timings(paths, output):
    """Write the run times in the timings files at paths that exist to output as one JSON object, sorted by name."""
    merged = {}
    for path in paths:
        if os.path.exists(path):
            with open(path) as handle:
                merged.update(json.load(handle))
    write_timings(merged, output)


def write_timings(timings, output):
    """Write timings (test name to seconds) to output as JSON, sorted by name and rounded to 0.1s."""
    with open(output, "w") as handle:
        json.dump({name: round(seconds, 1) for name, seconds in sorted(timings.items())}, handle, indent=1)
        handle.write("\n")


def load_timings(path):
    """Return the test run times saved at path, or an empty dict when it's missing or can't be read."""
    try:
        with open(path) as handle:
            timings = json.load(handle)
        return {str(name): float(seconds) for name, seconds in timings.items()}
    except (OSError, ValueError, AttributeError, TypeError):
        return {}
