# -----------------------------------------------------------------------------
# Predbat Home Battery System
# Copyright Trefor Southwell 2026 - All Rights Reserved
# This application maybe used for personal use only and not for commercial use
# -----------------------------------------------------------------------------
# fmt off
# pylint: disable=consider-using-f-string
# pylint: disable=line-too-long

"""
Tests for unit_test.py --jobs (tests/run_parallel.py): workers take the next test from one queue as they finish
the last, each test runs once, a failed worker stops while the others finish the queue, its log and a command to
repeat its run are printed, workers run in directories of their own with their share of the BLAS threads, and the
timings files. A small python script that speaks the worker protocol stands in for unit_test.py --worker, and one
real worker runs a single cheap test, so nothing here runs the suite again.
"""

import os
import re
import shutil
import subprocess
import sys
import tempfile
import time

from tests.run_parallel import (
    AUTO_JOBS,
    BLAS_THREAD_VARIABLES,
    Progress,
    combine_worker_coverage,
    format_duration,
    gate_worker_coverage,
    is_progress_line,
    resolve_jobs,
    usable_cpus,
    load_timings,
    make_worker_dir,
    merge_timings,
    repeat_command,
    progress_line,
    run_workers,
    tracked_entries,
    worker_commands,
    worker_coverage_files,
    worker_environment,
    worker_timings_paths,
    write_timings,
)

# Stands in for unit_test.py --worker: runs each test named on stdin, failing those named bad*, sleeping on slow*,
# and writing output.html where it runs on any name with "write" in it
FAKE_WORKER = """
import sys, time
for line in sys.stdin:
    name = line.strip()
    print('**** Running: ' + name + ' ****')
    print('noise from ' + name)
    print('**** A heading the test prints itself ****')
    if name.startswith('slow'):
        time.sleep(0.6)
    if 'write' in name:
        open('output.html', 'w').write(name)
    ok = not name.startswith('bad')
    print('**** ' + name + (': PASSED in 0.01s ****' if ok else ': FAILED in 0.01s ****'))
    print('**** Worker finished: ' + name + (' passed' if ok else ' failed') + ' ****', flush=True)
    if not ok:
        sys.exit(1)
"""


def test_run_parallel(my_predbat):
    """Check the --jobs queue, console output, failure handling, worker directories, environment and timings files."""
    print("**** Running --jobs worker tests ****")
    failed = False

    def check(label, got, expected):
        """Print and record one comparison."""
        nonlocal failed
        if got != expected:
            print("ERROR: {} - expected {}, got {}".format(label, expected, got))
            failed = True
        else:
            print("Test: {} OK".format(label))

    fake = [sys.executable, "-c", FAKE_WORKER]
    log_dir = tempfile.mkdtemp(prefix="predbat_test_run_parallel_")
    try:
        check(
            "worker_commands starts each worker with --worker and its own timings file",
            worker_commands("unit_test.py", 2, log_dir, ["--plot"])[1],
            [sys.executable, "unit_test.py", "--worker", "--timings-out", os.path.join(log_dir, "timings_2.json"), "--plot"],
        )
        check(
            "worker_timings_paths finds each worker's timings file",
            worker_timings_paths(worker_commands("unit_test.py", 2, log_dir, ["--plot"])),
            [os.path.join(log_dir, "timings_1.json"), os.path.join(log_dir, "timings_2.json")],
        )
        check(
            "worker_commands with coverage runs each worker under coverage run --parallel-mode into its own data file",
            worker_commands("unit_test.py", 2, log_dir, ["--plot"], coverage=True)[1],
            [sys.executable, "-m", "coverage", "run", "--parallel-mode", "--data-file", os.path.join(log_dir, "coverage_2"), "unit_test.py", "--worker", "--timings-out", os.path.join(log_dir, "timings_2.json"), "--plot"],
        )
        check(
            "worker_timings_paths still finds each worker's timings file with coverage",
            worker_timings_paths(worker_commands("unit_test.py", 2, log_dir, coverage=True)),
            [os.path.join(log_dir, "timings_1.json"), os.path.join(log_dir, "timings_2.json")],
        )

        # PREDBAT_COVERAGE: each worker measures itself into log_dir, and the runner combines them and gates on
        # the floor. A tiny module measured the way a worker measures itself stands in for the real run
        covered = os.path.join(log_dir, "covered.py")
        with open(covered, "w") as handle:
            handle.write("def used():\n    return 1\n\ndef unused():\n    return 2\n\nused()\n")
        subprocess.run([sys.executable, "-m", "coverage", "run", "--parallel-mode", "--data-file", os.path.join(log_dir, "coverage_1"), covered], check=True, capture_output=True, text=True)
        os.makedirs(os.path.join(log_dir, "coverage_dir"))
        with open(os.path.join(log_dir, "timings_1.json"), "w") as handle:
            handle.write("{}")
        check(
            "worker_coverage_files finds only the workers' parallel-mode data files",
            worker_coverage_files(log_dir),
            [os.path.join(log_dir, path) for path in sorted(os.listdir(log_dir)) if path.startswith("coverage_1.")],
        )
        os.makedirs(os.path.join(log_dir, "nothing"))
        check("worker_coverage_files of an empty directory is empty", worker_coverage_files(os.path.join(log_dir, "nothing")), [])
        combined = os.path.join(log_dir, "combined")
        check("combine_worker_coverage combines the workers' files", combine_worker_coverage(log_dir, combined), True)
        check("combine_worker_coverage with no data files is False", combine_worker_coverage(os.path.join(log_dir, "nothing"), os.path.join(log_dir, "none")), False)
        report = subprocess.run([sys.executable, "-m", "coverage", "report", "--data-file", combined, "--include", covered], capture_output=True, text=True)
        check("the combined data holds what the worker measured", (report.returncode, "covered.py" in report.stdout), (0, True))

        def fake_checker(code):
            """A checker script that exits with code, standing in for tools/check_module_coverage.py."""
            path = os.path.join(log_dir, "checker_{}.py".format(code))
            with open(path, "w") as handle:
                handle.write("import sys\nsys.exit({})\n".format(code))
            return path

        def measure():
            """Measure covered.py the way a worker measures itself; combine deletes the file, so re-measure per gate."""
            subprocess.run([sys.executable, "-m", "coverage", "run", "--parallel-mode", "--data-file", os.path.join(log_dir, "coverage_1"), covered], check=True, capture_output=True, text=True)

        measure()
        check("gate_worker_coverage passes a checker's clean exit through", gate_worker_coverage(log_dir, os.path.join(log_dir, "gated"), fake_checker(0)), 0)
        measure()
        check("gate_worker_coverage passes a checker's violation exit through", gate_worker_coverage(log_dir, os.path.join(log_dir, "gated"), fake_checker(1)), 1)
        check("gate_worker_coverage with no data to gate on fails loudly", gate_worker_coverage(os.path.join(log_dir, "nothing"), os.path.join(log_dir, "gated"), fake_checker(0)), 1)

        # Both runners put the progress column and [N/M] in front of a line in the same way
        check("progress_line puts the time column and [N/M] in front", progress_line(" 0:19 ~3:56 left", 71, 525, "**** str2time: PASSED in 0.00s ****\n"), " 0:19 ~3:56 left [71/525] **** str2time: PASSED in 0.00s ****")

        # Every test runs once, between the workers, and only the runner's own lines reach the console
        lines = []
        names = ["t{}".format(number) for number in range(1, 9)]
        results, never_run = run_workers([fake, fake, fake], names, os.path.join(log_dir, "all"), out=lines.append)
        check("run_workers runs every test once between the workers", sorted(sum((ran for _, _, _, _, ran in results), [])), sorted(names))
        check("run_workers reports each worker passing", [returncode for _, returncode, _, _, _ in results], [0, 0, 0])
        check("run_workers hands out every test", never_run, [])
        check("a worker's progress lines reach the console, tagged with the worker", any(line.endswith(" [1/3] **** {}: PASSED in 0.01s ****".format(results[0][4][0])) for line in lines), True)
        check("each progress line starts with the time so far and the time left", all(re.match(r"^ *[0-9]+:[0-9]{2} ~[0-9]+:[0-9]{2} left \[[0-9]/3\] \*\*\*\* ", line) for line in lines), True)
        check("a worker's other output stays in its log", any("noise" in line or "heading" in line or "Worker finished" in line for line in lines), False)
        with open(results[0][3]) as log:
            check("a worker's log holds all its output", "noise from {}".format(results[0][4][0]) in log.read(), True)

        # A worker busy with a long test takes no more, while the other works through the rest of the queue
        results, _ = run_workers([fake, fake], ["slow", "q1", "q2", "q3"], os.path.join(log_dir, "queue"), out=lines.append)
        by_first = {ran[0]: (ran, elapsed) for _, _, elapsed, _, ran in results}
        check("the worker on the long test runs only that one", by_first["slow"][0], ["slow"])
        check("the other worker takes the rest of the queue as it frees up", by_first["q1"][0], ["q1", "q2", "q3"])
        check("each worker is timed to when it finished", by_first["q1"][1] < by_first["slow"][1] - 0.3, True)

        # One worker: a failure stops it, the rest are never run, and its log and how to repeat its run are printed
        lines = []
        results, never_run = run_workers([fake], ["ok1", "bad", "ok2", "ok3"], os.path.join(log_dir, "fail"), out=lines.append)
        check("a failed worker reports its exit code", results[0][1], 1)
        check("a failed worker is given no more tests", results[0][4], ["ok1", "bad"])
        check("the tests no worker was left to run are returned", never_run, ["ok2", "ok3"])
        check("a failed worker is reported", any(line.startswith("**** Worker 1/1 FAILED (exit code 1)") for line in lines), True)
        check("a failed worker's whole log is printed", "noise from bad" in lines, True)
        check("the command to repeat a failed worker's run is printed last", lines[-1], "**** To repeat worker 1/1's run, with the same tests in the same order in one process: ./run_all --test ok1 --test bad ****")
        check("repeat_command names the tests in order", repeat_command(["b", "a"]), "./run_all --test b --test a")

        # Two workers: when one fails, the other finishes the queue
        results, never_run = run_workers([fake, fake], ["bad", "x1", "x2", "x3"], os.path.join(log_dir, "carry_on"), out=lines.append)
        check("the other workers finish the queue after one fails", (sorted(sum((ran for _, _, _, _, ran in results), [])), never_run), (["bad", "x1", "x2", "x3"], []))
        check("only the worker that failed reports it", sorted(returncode for _, returncode, _, _, _ in results), [0, 1])

        # Each worker gets a directory laid out like the repository: links to the other top-level entries, and its own
        # run directory linking only what git tracks there, so a file a test writes stays out of the real one
        repo = os.path.join(log_dir, "repo")
        for path in ("apps/predbat/code.py", "coverage/tracked.txt", "coverage/cases/case.yaml", "coverage/output.html"):
            os.makedirs(os.path.dirname(os.path.join(repo, path)), exist_ok=True)
            with open(os.path.join(repo, path), "w") as handle:
                handle.write(path)
        run_dir = os.path.join(repo, "coverage")
        subprocess.run(["git", "init", "-q"], cwd=repo, check=True)
        subprocess.run(["git", "add", "apps/predbat/code.py", "coverage/tracked.txt", "coverage/cases/case.yaml"], cwd=repo, check=True)
        check("tracked_entries lists what git tracks in the run directory", tracked_entries(run_dir), ["cases", "tracked.txt"])
        worker_run_dir = make_worker_dir(run_dir, os.path.join(log_dir, "layout"))
        check("make_worker_dir returns the worker's own run directory", worker_run_dir, os.path.join(log_dir, "layout", "coverage"))
        check("make_worker_dir links the tracked entries only", sorted(os.listdir(worker_run_dir)), ["cases", "tracked.txt"])
        with open(os.path.join(worker_run_dir, "cases", "case.yaml")) as handle:
            check("a tracked directory reads through its link", handle.read(), "coverage/cases/case.yaml")
        with open(os.path.join(worker_run_dir, "..", "apps", "predbat", "code.py")) as handle:
            check("../apps resolves from the worker's run directory", handle.read(), "apps/predbat/code.py")
        check("the worker's run directory is a real directory, not a link", os.path.islink(worker_run_dir), False)

        # What a worker writes lands in its own directory, removed once it passes and kept when it fails
        run_root = os.path.join(log_dir, "run")
        results, _ = run_workers([fake, fake], ["bad_write", "ok_write"], run_root, out=lines.append, run_dir=run_dir)
        failed_index = [index for index, returncode, _, _, _ in results if returncode != 0]
        passed_index = [index for index, returncode, _, _, _ in results if returncode == 0]
        with open(os.path.join(run_dir, "output.html")) as handle:
            check("a worker's writes leave the real run directory alone", handle.read(), "coverage/output.html")
        check("a passing worker's directory is removed", [os.path.exists(os.path.join(run_root, "worker_{}".format(index))) for index in passed_index], [False])
        check("a failed worker's directory is kept with what it wrote", [os.path.exists(os.path.join(run_root, "worker_{}".format(index), "coverage", "output.html")) for index in failed_index], [True])

        # --jobs auto (./run_all's default): parallel for the whole suite, one process when it must stay serial
        check("--jobs auto runs AUTO_JOBS workers on a big machine", resolve_jobs("auto", 16), AUTO_JOBS)
        check("--jobs auto runs no more workers than cores", resolve_jobs("auto", 2), 2)
        check("--jobs auto on one core runs serially", resolve_jobs("auto", 1), 1)
        check("--jobs auto runs serially when the run has to stay in one process", resolve_jobs("auto", 16, "--test"), 1)
        check("--jobs N is taken as given, whatever the machine or the run", (resolve_jobs("3", 16, "--test"), resolve_jobs(8, 2)), (3, 8))
        check("--jobs 0 runs serially", resolve_jobs("0", 16), 1)
        check("--jobs that is neither a number nor auto is refused", resolve_jobs("lots", 16), None)

        # Each worker gets its share of the cores for BLAS threads, unless the caller already chose a number
        env = worker_environment({"PATH": "/bin"}, 4, 16)
        check("worker_environment splits the cores between the workers", [env[name] for name in BLAS_THREAD_VARIABLES], ["4"] * len(BLAS_THREAD_VARIABLES))
        check("worker_environment keeps the rest of the environment and unbuffers output", (env["PATH"], env["PYTHONUNBUFFERED"]), ("/bin", "1"))
        check("worker_environment gives each worker at least one thread", worker_environment({}, 4, 2)["OPENBLAS_NUM_THREADS"], "1")
        check("worker_environment rounds a worker's share down", worker_environment({}, 3, 4)["OPENBLAS_NUM_THREADS"], "1")
        check("usable_cpus is never more than the quota", usable_cpus(1), 1)
        check("usable_cpus is at least 1", usable_cpus(0), 1)
        if hasattr(os, "sched_getaffinity"):
            check("usable_cpus is no more than the cores this process may run on", usable_cpus(10000), len(os.sched_getaffinity(0)))
        check("worker_environment leaves a thread count the caller set", worker_environment({"OPENBLAS_NUM_THREADS": "2"}, 4, 16)["OPENBLAS_NUM_THREADS"], "2")
        shown = []
        env_worker = [sys.executable, "-c", "import os, sys; sys.stdin.read(); print('**** Running: ' + os.environ['OPENBLAS_NUM_THREADS'])"]
        # Without the BLAS variables, as this test may itself be running in a --jobs worker that has them set
        unset = {name: value for name, value in os.environ.items() if name not in BLAS_THREAD_VARIABLES}
        run_workers([env_worker], [], os.path.join(log_dir, "env"), out=shown.append, env=worker_environment(unset, 4, 8))
        check("run_workers runs the workers in the environment it is given", [line.split(" left ", 1)[-1] for line in shown], ["[1/1] **** Running: 2"])

        # The time left: the table's times for the tests still to finish, scaled by how the finished ones compared
        now = [100.0]
        progress = Progress(["b", "a", "c"], {"a": 10, "b": 30}, 2, clock=lambda: now[0])
        check("Progress expects a test the table doesn't list to take the mean time", progress.expected["c"], 20.0)
        check("Progress starts from the table's times shared between the workers", (progress.remaining(), progress.column()), (30.0, " 0:00 ~0:30 left"))
        progress.started("b")
        progress.started("a")
        now[0] = 105.0
        check("Progress counts down the running tests", progress.remaining(), 25.0)
        now[0] = 120.0
        progress.finished("a", 20.0)
        check("Progress scales by how long the finished tests took against the table", progress.scale(), 2.0)
        check("Progress scales the running and queued tests", progress.remaining(), 40.0)
        progress.worker_stopped()
        check("Progress shares what is left between the workers still going", progress.remaining(), 80.0)
        progress.started("c")
        progress.finished("b")
        check("Progress times a test without a reported time from when it started", progress.scale(), (20.0 + 20.0) / (10.0 + 30.0))
        now[0] = 200.0
        check("Progress never goes below nothing left for a test running over", progress.remaining(), 0.0)
        progress.finished("c", 80.0)
        check("Progress leaves a test the table doesn't list out of the scale", progress.scale(), 1.0)
        check("Progress has nothing left once every test has finished", (progress.remaining(), progress.column()), (0.0, " 1:40 ~0:00 left"))
        clock = [0.0]
        progress = Progress(["x", "y"], {"x": 4, "y": 4}, 1, clock=lambda: clock[0])
        progress.started("x", since=0.0)
        clock[0] = 10.0
        progress.finished("x", 8.0)
        check("Progress adds the time each test cost beyond what it reported, once per test left", (progress.scale(), progress.overhead(), progress.remaining()), (2.0, 2.0, 10.0))
        check("Progress without a timings table expects each test to take a second", Progress(["x", "y"], None, 1, clock=lambda: 0.0).remaining(), 2.0)
        check("format_duration shows minutes and seconds", (format_duration(5), format_duration(65.4), format_duration(3725), format_duration(-3)), ("0:05", "1:05", "62:05", "0:00"))

        # The lines unit_test.py prints for each test and at the end of a run, against headings tests print themselves
        for line in (
            "**** Running: car_cancel - Car charging cancel (start 18:29:37) ****",
            "**** Skipping: perf (slow) ****",
            "**** car_cancel: PASSED in 6.10s (end 18:29:43) ****",
            "**** Test car_cancel PASSED in 6.10s (end 18:29:43) ****",
            "**** car_cancel: FAILED in 6.10s (end 18:29:43) ****",
            "**** ERROR: Test car_cancel tried to reach the network: example.com - stub the call instead ****",
            "**** ERROR: Some tests failed (total time: 50.00s) ****",
            "**** All tests passed (total time: 50.00s) ****",
        ):
            check("is_progress_line: {}".format(line), is_progress_line(line), True)
        for line in ("**** Testing an old debug yaml carrying numpy values ****", "**** Running test selection tests ****", "Test: thing OK", "**** Worker finished: x passed ****"):
            check("is_progress_line: not {}".format(line), is_progress_line(line), False)

        # A real worker: unit_test.py --worker runs the test named on stdin and asks for the next
        script = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "unit_test.py")
        timings_path = os.path.join(log_dir, "real_timings.json")
        real = subprocess.run([sys.executable, script, "--worker", "--timings-out", timings_path], input="select_tests\n", capture_output=True, text=True, timeout=120)
        check("unit_test.py --worker runs the test it is sent and exits cleanly", real.returncode, 0)
        check("unit_test.py --worker reports the test finished", "**** Worker finished: select_tests passed ****" in real.stdout.splitlines(), True)
        check("unit_test.py --worker writes the test's run time", list(load_timings(timings_path)), ["select_tests"])

        # --jobs prints each line as it goes, even into a pipe as on CI. Buffered, nothing would show until the run
        # ended, so its first line would arrive together with its last rather than while its workers start and run
        # It also merges the workers' run times into --timings-out, as refreshing test_timings.json does
        jobs_timings = os.path.join(log_dir, "jobs_timings.json")
        # Without PREDBAT_COVERAGE: this nested run checks only progress printing, and a one-test run can't
        # meet the coverage floor the flag gates on
        nested_env = {name: value for name, value in os.environ.items() if name != "PREDBAT_COVERAGE"}
        with subprocess.Popen([sys.executable, script, "--jobs", "2", "--test", "select_tests", "--timings-out", jobs_timings], stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True, env=nested_env) as live:
            arrivals = [(time.time(), line) for line in live.stdout]
            returncode = live.wait()
        first_at = next((at for at, line in arrivals if "Running 1 test(s) in 2 workers" in line), None)
        last_at = arrivals[-1][0] if arrivals else None
        check("--jobs ends with all tests passed", (returncode, bool(arrivals) and "**** All tests passed in 2 workers" in arrivals[-1][1]), (0, True))
        check("--jobs prints its progress while it runs, not all at the end", first_at is not None and last_at - first_at > 0.3, True)
        check("--jobs --timings-out merges the run times the workers wrote", list(load_timings(jobs_timings)), ["select_tests"])

        # PREDBAT_COVERAGE through unit_test.py itself, not just its helpers: a one-test run can't meet the
        # floor, so the gate must fail it - proving the worker data file, combine, checker and exit code are
        # wired together, and that a later edit can't silently drop the check
        gated = subprocess.run([sys.executable, script, "--jobs", "2", "--test", "select_tests"], capture_output=True, text=True, timeout=120, env=dict(nested_env, PREDBAT_COVERAGE="1"))
        check("PREDBAT_COVERAGE gates a run whose tests can't meet the floor", gated.returncode != 0, True)
        check("PREDBAT_COVERAGE says the coverage floor was not met", "**** ERROR: coverage floor not met ****" in gated.stdout.splitlines(), True)

        # --timings-out: each worker writes its own file and --jobs merges them
        first, second, merged = (os.path.join(log_dir, name) for name in ("first.json", "second.json", "merged.json"))
        write_timings({"b": 2.04, "a": 1.0}, first)
        write_timings({"c": 3.0}, second)
        merge_timings([first, second, os.path.join(log_dir, "missing.json")], merged)
        check("merge_timings combines the workers' files and skips a missing one", load_timings(merged), {"a": 1.0, "b": 2.0, "c": 3.0})
        with open(merged) as handle:
            check("timings files are sorted by name, one test per line", handle.read(), '{\n "a": 1.0,\n "b": 2.0,\n "c": 3.0\n}\n')
        check("load_timings of a missing file is empty", load_timings(os.path.join(log_dir, "missing.json")), {})
        with open(os.path.join(log_dir, "bad.json"), "w") as handle:
            handle.write("[1, 2")
        check("load_timings of a broken file is empty", load_timings(os.path.join(log_dir, "bad.json")), {})
        with open(os.path.join(log_dir, "list.json"), "w") as handle:
            handle.write("[1, 2]")
        check("load_timings of a file that isn't an object is empty", load_timings(os.path.join(log_dir, "list.json")), {})
    finally:
        shutil.rmtree(log_dir, ignore_errors=True)

    if failed:
        print("ERROR: test_run_parallel FAILED")
    else:
        print("test_run_parallel PASSED")
    return failed
