# -----------------------------------------------------------------------------
# Predbat Home Battery System
# Copyright Trefor Southwell 2026 - All Rights Reserved
# This application maybe used for personal use only and not for commercial use
# -----------------------------------------------------------------------------
# fmt: off
# pylint: disable=consider-using-f-string
# pylint: disable=line-too-long

"""Tests for the Annual tab's subprocess job control."""

import asyncio
import os
import sys
import time
from types import SimpleNamespace
from unittest.mock import patch

from annual_job import AnnualJob

STUB = os.path.join(os.path.dirname(__file__), "annual_stub.py")


def stub_command(mode):
    """Return the argv for the stub child in the given mode."""
    return [sys.executable, STUB, mode]


async def run_to_completion(job, mode, timeout=20):
    """Start the stub in the given mode and wait for the job to leave 'running'."""
    started = await job.start(stub_command(mode))
    waited = 0.0
    while job.state == "running" and waited < timeout:
        await asyncio.sleep(0.02)
        waited += 0.02
    return started


def test_annual_job(my_predbat):
    """Verify progress parsing, completion, failure, cancellation and refusal to double-run."""
    failed = False
    print("**** Testing annual_job ****")
    messages = []

    print("Test: a successful run parses progress and returns the results document")
    job = AnnualJob(log=messages.append)
    started = asyncio.run(run_to_completion(job, "ok"))
    if not started:
        print("  ERROR: start() should return True for a fresh job")
        failed = True
    if job.state != "complete":
        print("  ERROR: expected state 'complete', got {} ({})".format(job.state, job.status().get("error")))
        failed = True
    if job.status().get("completed") != 3 or job.status().get("total") != 3:
        print("  ERROR: final progress should be 3/3, got {}".format(job.status()))
        failed = True
    if (job.results or {}).get("year") != 2025:
        print("  ERROR: the results document should be parsed from stdout, got {}".format(job.results))
        failed = True
    elapsed_first = job.status().get("elapsed")
    # elapsed is int()-truncated to whole seconds, so a clock moved on by less than a
    # second could land inside the same truncated second and pass this assertion even
    # if the freeze were removed and elapsed kept advancing with wall time. Moving
    # annual_job's clock five seconds on guarantees a still-advancing elapsed is
    # caught deterministically, without sleeping for it. Only annual_job's reference
    # to the time module is replaced, so nothing else in the process sees the jump.
    later = time.time() + 5
    with patch("annual_job.time", SimpleNamespace(time=lambda: later)):
        elapsed_second = job.status().get("elapsed")
    if elapsed_first != elapsed_second:
        print("  ERROR: elapsed should freeze once a run is complete, got {} then {}".format(elapsed_first, elapsed_second))
        failed = True

    print("Test: a malformed progress line does not crash the parser")
    job = AnnualJob(log=messages.append)
    asyncio.run(run_to_completion(job, "garbage_progress"))
    if job.state != "complete":
        print("  ERROR: a garbage progress line should not fail the run, got {}".format(job.state))
        failed = True
    # The proof that the parser recovered is the line *after* the garbage one
    # being applied - completed/total went from 0/0 to 1/1. Asserting on the
    # terminal message instead would test message policy, not the parser, and
    # a correct implementation is free to replace the last progress message
    # with a generic "Complete" once the run finishes.
    if job.status().get("completed") != 1 or job.status().get("total") != 1:
        print("  ERROR: parsing should recover after a bad line, got {}".format(job.status()))
        failed = True

    print("Test: a non-zero exit is reported as failed, with the child's stderr kept")
    job = AnnualJob(log=messages.append)
    asyncio.run(run_to_completion(job, "fail"))
    if job.state != "failed":
        print("  ERROR: expected state 'failed', got {}".format(job.state))
        failed = True
    error_text = job.status().get("error") or ""
    if "something went wrong" not in error_text:
        print("  ERROR: the child's stderr should be reported, got {!r}".format(error_text))
        failed = True
    if "exited with code 3" not in error_text:
        print("  ERROR: the exit code should be reported precisely, got {!r}".format(error_text))
        failed = True

    print("Test: unparseable stdout is reported as failed rather than a silent empty result")
    job = AnnualJob(log=messages.append)
    asyncio.run(run_to_completion(job, "bad_output"))
    if job.state != "failed":
        print("  ERROR: unparseable output should fail the run, got {}".format(job.state))
        failed = True
    if job.results is not None:
        print("  ERROR: no results should be exposed after a parse failure, got {}".format(job.results))
        failed = True

    print("Test: valid JSON that is not an object is reported as failed, not a silent empty result")
    job = AnnualJob(log=messages.append)
    asyncio.run(run_to_completion(job, "null_output"))
    if job.state != "failed":
        print("  ERROR: a non-object results document should fail the run, got {}".format(job.state))
        failed = True
    if job.results is not None:
        print("  ERROR: no results should be exposed after a non-object parse, got {}".format(job.results))
        failed = True

    print("Test: streams bigger than a pipe buffer on both stdout and stderr do not deadlock")
    job = AnnualJob(log=messages.append)
    asyncio.run(run_to_completion(job, "big_streams", timeout=30))
    if job.state != "complete":
        print("  ERROR: a large-output run should still complete, got {} ({})".format(job.state, job.status().get("error")))
        failed = True
    if (job.results or {}).get("year") != 2025:
        print("  ERROR: the large results document should still be parsed, got keys {}".format(list((job.results or {}).keys())))
        failed = True

    print("Test: a second start while running is refused, and cancel stops and reaps the child")

    async def double_start_then_cancel():
        """Start a hanging child, try to start another, then cancel."""
        job = AnnualJob(log=messages.append)
        first = await job.start(stub_command("hang"))
        await asyncio.sleep(0.5)
        second = await job.start(stub_command("hang"))
        cancelled = await job.cancel()
        waited = 0.0
        while job.state == "running" and waited < 10:
            await asyncio.sleep(0.1)
            waited += 0.1
        return first, second, cancelled, job

    first, second, cancelled, job = asyncio.run(double_start_then_cancel())
    if not first:
        print("  ERROR: the first start should succeed")
        failed = True
    if second:
        print("  ERROR: a second start while running must be refused")
        failed = True
    if not cancelled:
        print("  ERROR: cancel should report that it acted")
        failed = True
    if job.state != "cancelled":
        print("  ERROR: expected state 'cancelled', got {}".format(job.state))
        failed = True
    # Proof that the child was actually reaped, not just that the state string
    # was set: `state` is assigned synchronously before terminate() is even
    # called, so checking `state` alone would pass even if cancel() never
    # touched the process.
    if job._process is None or job._process.returncode is None:
        print("  ERROR: cancel should have reaped the child, but returncode is {}".format(job._process and job._process.returncode))
        failed = True

    print("Test: a run started immediately after cancelling is not clobbered by the old supervisor")

    async def cancel_then_restart_immediately():
        """Cancel a hanging child, then start a fresh run before the old supervisor has drained its pipes."""
        job = AnnualJob(log=messages.append)
        await job.start(stub_command("hang"))
        await asyncio.sleep(0.2)
        await job.cancel()
        # No delay here: the old supervisor task is still scheduled to run and
        # may not have observed the cancellation yet - that overlap is exactly
        # what let a stale supervisor stamp its state over a new run.
        started = await job.start(stub_command("ok"))
        waited = 0.0
        while job.state == "running" and waited < 20:
            await asyncio.sleep(0.1)
            waited += 0.1
        return started, job

    restart_started, restart_job = asyncio.run(cancel_then_restart_immediately())
    if not restart_started:
        print("  ERROR: starting again immediately after cancel should succeed")
        failed = True
    if restart_job.state != "complete":
        print("  ERROR: the new run should complete cleanly, got {} ({})".format(restart_job.state, restart_job.status().get("error")))
        failed = True
    if (restart_job.results or {}).get("year") != 2025:
        print("  ERROR: the new run's results must not be clobbered by the superseded supervisor, got {}".format(restart_job.results))
        failed = True

    print("Test: cancelling an already-cancelled job is a no-op that reports nothing to act on")
    second_cancel = asyncio.run(job.cancel())
    if second_cancel:
        print("  ERROR: cancelling a job that is not running should return False, got {}".format(second_cancel))
        failed = True

    print("Test: cancelling an idle job reports nothing to act on")
    idle_job = AnnualJob(log=messages.append)
    idle_cancel = asyncio.run(idle_job.cancel())
    if idle_cancel:
        print("  ERROR: cancelling an idle job should return False, got {}".format(idle_cancel))
        failed = True

    print("Test: a bad command is a start failure, not a silent no-op")

    async def failed_start():
        """Try to start a command that cannot be executed at all."""
        job = AnnualJob(log=messages.append)
        started = await job.start(["/nonexistent/predbat-annual-stub-does-not-exist"])
        return job, started

    bad_job, bad_started = asyncio.run(failed_start())
    if bad_started:
        print("  ERROR: starting a non-existent command should return False")
        failed = True
    if bad_job.state != "failed":
        print("  ERROR: a start failure should leave the job in state 'failed', got {}".format(bad_job.state))
        failed = True
    if not any("Could not start the annual run" in message for message in messages):
        print("  ERROR: a start failure should be logged, got {}".format(messages))
        failed = True

    print("Test: a fresh job reports idle with no results")
    job = AnnualJob(log=messages.append)
    if job.state != "idle" or job.results is not None:
        print("  ERROR: a fresh job should be idle with no results, got {} / {}".format(job.state, job.results))
        failed = True
    if job.status().get("elapsed") != 0:
        print("  ERROR: an idle job should report zero elapsed, got {}".format(job.status()))
        failed = True

    print("Test: a job that has already completed can be started again")
    reused_job = AnnualJob(log=messages.append)
    asyncio.run(run_to_completion(reused_job, "ok"))
    if reused_job.state != "complete":
        print("  ERROR: the first run on the reused job should complete, got {}".format(reused_job.state))
        failed = True
    second_started = asyncio.run(run_to_completion(reused_job, "ok"))
    if not second_started:
        print("  ERROR: starting again after completion should succeed")
        failed = True
    if reused_job.state != "complete":
        print("  ERROR: the second run should also complete, got {}".format(reused_job.state))
        failed = True

    print("Test: an oversized progress line terminates and reaps the child")

    async def oversized_progress():
        """A broken child stream must not leave an unowned process running."""
        job = AnnualJob(log=messages.append)
        command = [sys.executable, "-c", "import sys,time,signal;signal.signal(signal.SIGTERM,signal.SIG_IGN);sys.stderr.write('x'*70000+'\\n');sys.stderr.flush();time.sleep(10)"]
        assert await job.start(command)
        process = job._process
        try:
            await asyncio.wait_for(job._task, timeout=8)
            assert job.state == "failed"
            assert process.returncode is not None
            assert await job.start(stub_command("ok"))
            await asyncio.wait_for(job._task, timeout=8)
            assert job.state == "complete"
        finally:
            if process.returncode is None:
                process.kill()
                await process.wait()
            await job.cancel()

    # A short grace still drives terminate -> timeout -> kill, without spending the real 5 s.
    with patch("annual_job.CANCEL_GRACE_SECONDS", 0.05):
        asyncio.run(oversized_progress())

    return failed


class FakeProcess:
    """Stand-in for asyncio.subprocess.Process whose terminate/kill/wait behaviour a test controls."""

    def __init__(self, terminate_error=None, kill_error=None, hangs=True):
        """Configure which calls raise and whether wait() blocks until killed."""
        self.terminate_error = terminate_error
        self.kill_error = kill_error
        self.hangs = hangs
        self.terminate_calls = 0
        self.kill_calls = 0
        self.wait_calls = 0
        self.returncode = None
        self.killed = False

    def terminate(self):
        """Record the call and raise the configured error, if any."""
        self.terminate_calls += 1
        if self.terminate_error is not None:
            raise self.terminate_error

    def kill(self):
        """Record the call, raise the configured error, or mark the process killed."""
        self.kill_calls += 1
        if self.kill_error is not None:
            raise self.kill_error
        self.killed = True

    async def wait(self):
        """Block while the process is meant to hang, otherwise report the post-kill exit code."""
        self.wait_calls += 1
        if self.killed or not self.hangs:
            self.returncode = -9
            return -9
        await asyncio.sleep(30)
        self.returncode = -9
        return -9


class FakeStream:
    """Stand-in for the child's stderr pipe, handing out canned lines then EOF."""

    def __init__(self, lines):
        """Take the lines readline() should return, in order, before EOF."""
        self._lines = list(lines)

    async def readline(self):
        """Return the next canned line, or empty bytes once they run out."""
        if self._lines:
            return self._lines.pop(0)
        return b""


def test_annual_job_error_paths(my_predbat):
    """Verify the cancel, supervisor-callback and progress-reading error branches."""
    failed = False
    print("**** Testing annual_job error paths ****")
    messages = []

    print("Test: cancel() tolerates the child having died before terminate() lands")
    job = AnnualJob(log=messages.append)
    job.state = "running"
    process = FakeProcess(terminate_error=ProcessLookupError("no such process"))
    job._process = process
    cancelled = asyncio.run(job.cancel())
    if not cancelled:
        print("  ERROR: cancel() should report it acted even when the child was already gone")
        failed = True
    if job.state != "cancelled":
        print("  ERROR: expected state 'cancelled', got {}".format(job.state))
        failed = True
    if process.terminate_calls != 1:
        print("  ERROR: terminate should have been attempted once, got {}".format(process.terminate_calls))
        failed = True

    print("Test: cancel() kills a child that ignores the termination request, then reaps it")

    async def kill_after_grace():
        """Cancel a process whose wait() outlasts the grace period."""
        job = AnnualJob(log=messages.append)
        job.state = "running"
        process = FakeProcess(hangs=True)
        job._process = process
        with patch("annual_job.CANCEL_GRACE_SECONDS", 0.05):
            cancelled = await job.cancel()
        return cancelled, process

    cancelled, process = asyncio.run(kill_after_grace())
    if not cancelled:
        print("  ERROR: cancel() should report it acted")
        failed = True
    if process.kill_calls != 1:
        print("  ERROR: an unresponsive child must be killed once, got {} kill calls".format(process.kill_calls))
        failed = True
    if process.wait_calls != 2:
        print("  ERROR: the killed child must be reaped (wait called twice), got {} wait calls".format(process.wait_calls))
        failed = True
    if process.returncode != -9:
        print("  ERROR: the reaped child should report exit code -9, got {}".format(process.returncode))
        failed = True
    if not any("killing it" in message for message in messages):
        print("  ERROR: the kill should be logged, got {}".format(messages))
        failed = True

    print("Test: cancel() survives the kill raising ProcessLookupError too")

    async def kill_races_death():
        """Cancel a process that dies between the grace timeout and the kill."""
        job = AnnualJob(log=messages.append)
        job.state = "running"
        process = FakeProcess(hangs=True, kill_error=ProcessLookupError("already gone"))
        job._process = process
        with patch("annual_job.CANCEL_GRACE_SECONDS", 0.05):
            cancelled = await job.cancel()
        return cancelled, process

    cancelled, process = asyncio.run(kill_races_death())
    if not cancelled:
        print("  ERROR: cancel() should still report it acted when the kill races the child's death")
        failed = True
    if process.kill_calls != 1:
        print("  ERROR: the kill should have been attempted once, got {}".format(process.kill_calls))
        failed = True

    print("Test: the supervisor done-callback is silent for a cancelled task")
    task_messages = []

    async def cancelled_task():
        """Run _on_task_done against a genuinely cancelled task."""
        job = AnnualJob(log=task_messages.append)
        task = asyncio.ensure_future(asyncio.sleep(30))
        task.cancel()
        try:
            await task
        except asyncio.CancelledError:
            pass
        job._on_task_done(task)
        return job

    asyncio.run(cancelled_task())
    if task_messages:
        print("  ERROR: a cancelled supervisor task must not be logged as unexpected, got {}".format(task_messages))
        failed = True

    print("Test: the supervisor done-callback logs a task that ended by raising")

    async def failing_task():
        """Run _on_task_done against a task whose coroutine raised."""
        job = AnnualJob(log=messages.append)

        async def boom():
            """Raise immediately, standing in for an unexpected supervisor crash."""
            raise RuntimeError("supervisor exploded")

        task = asyncio.ensure_future(boom())
        try:
            await task
        except RuntimeError:
            pass
        job._on_task_done(task)
        return job

    asyncio.run(failing_task())
    if not any("supervisor task ended unexpectedly" in message for message in messages):
        print("  ERROR: an escaping supervisor exception must be logged, got {}".format(messages))
        failed = True

    print("Test: a stale-generation progress stream is drained without touching the newer run's progress")

    async def stale_stream():
        """Feed _read_progress lines from an old generation into a job that has moved on."""
        job = AnnualJob(log=messages.append)
        job._generation = 5
        stream = FakeStream([b'{"completed": 2, "total": 3, "message": "old"}\n', b"\n", b"not json\n"])
        await job._read_progress(4, stream)
        return job, stream

    stale_job, stale_stream_obj = asyncio.run(stale_stream())
    if stale_job.completed != 0 or stale_job.total != 0:
        print("  ERROR: stale-generation progress must not overwrite the current run, got {}/{}".format(stale_job.completed, stale_job.total))
        failed = True
    if stale_stream_obj._lines:
        print("  ERROR: stale lines must still be consumed so the pipe drains, {} left".format(len(stale_stream_obj._lines)))
        failed = True
    if stale_job._stderr_tail:
        print("  ERROR: stale lines must not enter the error tail, got {}".format(stale_job._stderr_tail))
        failed = True

    print("Test: blank stderr lines are skipped while real progress lines still apply")

    async def blank_lines():
        """Feed _read_progress a stream mixing blank lines with valid progress records."""
        job = AnnualJob(log=messages.append)
        stream = FakeStream([b"\n", b"   \n", b'{"completed": 1, "total": 2, "message": "working"}\n', b"plain warning\n"])
        await job._read_progress(job._generation, stream)
        return job

    blank_job = asyncio.run(blank_lines())
    if blank_job.completed != 1 or blank_job.total != 2:
        print("  ERROR: the valid progress line should have been applied, got {}/{}".format(blank_job.completed, blank_job.total))
        failed = True
    # Every non-blank line reaches the tail before the JSON parse is attempted, so the
    # progress record is kept too; what must NOT be there is any blank line.
    if any(not line.strip() for line in blank_job._stderr_tail):
        print("  ERROR: blank lines must be skipped, tail got {}".format(blank_job._stderr_tail))
        failed = True
    if "plain warning" not in blank_job._stderr_tail:
        print("  ERROR: the plain warning line should reach the tail, got {}".format(blank_job._stderr_tail))
        failed = True

    print("Test: _supervise turns a stream read failure into a failed state, but ignores it once superseded")

    async def exploding_read():
        """Raise as the supervisor tries to read the results stream."""
        raise RuntimeError("pipe broken")

    class ExplodingProcess:
        """Stands in for a child whose stdout pipe raises mid-read."""

        def __init__(self):
            """Build a process whose stdout.read() always raises."""
            self.stdout = SimpleNamespace(read=exploding_read)
            self.stderr = FakeStream([])
            self.returncode = None

        def terminate(self):
            """Stop the child, as the supervisor now does when a read fails."""
            self.returncode = -15

        def kill(self):
            """Kill the child."""
            self.returncode = -9

        async def wait(self):
            """Reap the stopped child."""
            return self.returncode

    async def supervise_exception():
        """Run _supervise against the exploding process, once current and once stale."""
        job = AnnualJob(log=messages.append)
        await job._supervise(job._generation, ExplodingProcess())
        current_state = job.state
        current_error = job.error

        stale_job = AnnualJob(log=messages.append)
        stale_job._generation = 9
        await stale_job._supervise(8, ExplodingProcess())
        return current_state, current_error, stale_job

    current_state, current_error, stale_job = asyncio.run(supervise_exception())
    if current_state != "failed":
        print("  ERROR: a read failure should fail the current run, got {}".format(current_state))
        failed = True
    if current_error is None or "could not be read" not in current_error:
        print("  ERROR: the read failure should be recorded in the error, got {!r}".format(current_error))
        failed = True
    if stale_job.state != "idle":
        print("  ERROR: a superseded supervisor must not touch state, got {}".format(stale_job.state))
        failed = True

    print("Test: a child whose pipes never close still leaves the run failed, not stuck in running")

    class StuckProcess(ExplodingProcess):
        """A child that ignores terminate and kill, and whose pipes a descendant holds open."""

        def terminate(self):
            """Ignore the request, as a child stuck in the kernel would."""

        def kill(self):
            """Ignore the request too."""

        async def wait(self):
            """Never return."""
            await asyncio.sleep(3600)

    async def supervise_stuck():
        """Run _supervise against the stuck child with a short grace period."""
        job = AnnualJob(log=messages.append)
        job.state = "running"
        with patch("annual_job.CANCEL_GRACE_SECONDS", 0.05):
            await asyncio.wait_for(job._supervise(job._generation, StuckProcess()), timeout=5)
        return job

    stuck_job = asyncio.run(supervise_stuck())
    if stuck_job.state != "failed":
        print("  ERROR: a cleanup timeout must still settle the run as failed, got {}".format(stuck_job.state))
        failed = True

    print("Test: a cancel() during the supervisor's cleanup is not overwritten with failed")

    async def supervise_cancelled_in_cleanup():
        """Run _supervise against a child that is cancelled while it is being reaped."""
        job = AnnualJob(log=messages.append)
        job.state = "running"

        class CancelledProcess(ExplodingProcess):
            """A child the user cancels while the supervisor waits for it."""

            async def wait(self):
                """Settle the run as cancel() does, then reap."""
                job.state = "cancelled"
                return self.returncode

        await job._supervise(job._generation, CancelledProcess())
        return job

    cancelled_job = asyncio.run(supervise_cancelled_in_cleanup())
    if cancelled_job.state != "cancelled":
        print("  ERROR: a cancel during cleanup must stay cancelled, got {}".format(cancelled_job.state))
        failed = True

    return failed
