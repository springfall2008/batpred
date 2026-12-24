# -----------------------------------------------------------------------------
# Predbat Home Battery System
# Copyright Trefor Southwell 2026 - All Rights Reserved
# This application maybe used for personal use only and not for commercial use
# -----------------------------------------------------------------------------
"""
BLAS environment tests: OpenBLAS's spin timeout and the BLAS thread limit

OpenBLAS (NumPy's BLAS on Linux) keeps its worker threads busy-waiting after every matrix product, and
starts one per core. predbat.py sets OPENBLAS_THREAD_TIMEOUT so they sleep almost at once, and the
*_NUM_THREADS variables so there are fewer of them. The BLAS reads both only when it is loaded, so they
must be in place before anything imports NumPy. Each case runs in a fresh interpreter, since this test
process has long since loaded NumPy.
"""

import os
import subprocess
import sys
from unittest.mock import patch

import utils
from utils import BLAS_THREAD_VARIABLES, default_blas_threads

PROBE = "import os, sys; import predbat; print(os.environ.get('OPENBLAS_THREAD_TIMEOUT')); print('numpy' in sys.modules)"
THREADS_PROBE = "import os; import predbat; from utils import BLAS_THREAD_VARIABLES; print(' '.join(os.environ.get(name, 'unset') for name in BLAS_THREAD_VARIABLES))"
# The --jobs runner must share out the cores by the caller's environment, not by the limit importing predbat set. With
# one worker on 16 cores that is 16 threads, which the limit never reaches
WORKER_PROBE = "import unit_test; print(unit_test.worker_environment(unit_test.CALLER_ENVIRONMENT, 1, 16)['OPENBLAS_NUM_THREADS'])"
WARNING = "NumPy was loaded before predbat.py set OPENBLAS_THREAD_TIMEOUT"


def _run_probe(probe, preset=None, **environment):
    """Run probe in a fresh interpreter in apps/predbat and return its stdout.

    OPENBLAS_THREAD_TIMEOUT is unset unless preset gives one, and the BLAS thread variables unless environment does.
    """
    env = {key: value for key, value in os.environ.items() if key != "OPENBLAS_THREAD_TIMEOUT" and key not in BLAS_THREAD_VARIABLES}
    env.update(environment)
    if preset is not None:
        env["OPENBLAS_THREAD_TIMEOUT"] = preset
    folder = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    result = subprocess.run([sys.executable, "-c", probe], cwd=folder, env=env, capture_output=True, text=True, timeout=120)
    if result.returncode != 0:
        raise RuntimeError("importing predbat failed: " + result.stderr[-2000:])
    return result.stdout


def _import_predbat(preset=None):
    """Import predbat in a fresh interpreter; return (OPENBLAS_THREAD_TIMEOUT afterwards, whether NumPy was imported, stdout)."""
    stdout = _run_probe(PROBE, preset)
    lines = stdout.strip().splitlines()
    return lines[-2], lines[-1] == "True", stdout


def _threads_after(environ, cpus):
    """Return environ's BLAS thread counts, in BLAS_THREAD_VARIABLES order, after default_blas_threads() on a machine with cpus usable CPUs."""
    environ = dict(environ)
    with patch.object(utils, "available_cpu_count", return_value=cpus):
        default_blas_threads(environ)
    return [environ[name] for name in BLAS_THREAD_VARIABLES]


def _check_thread_limit():
    """The BLAS threads default to half the usable CPUs, 1 to 4, and a value the user set is kept; return the number of failures."""
    failed = 0
    count = len(BLAS_THREAD_VARIABLES)
    for environ, cpus, expected in (
        ({}, 1, ["1"] * count),
        ({}, 2, ["1"] * count),
        ({}, 3, ["1"] * count),
        ({}, 4, ["2"] * count),
        ({}, 8, ["4"] * count),
        ({}, 16, ["4"] * count),
        # A library's own variable is kept and the rest still get the default
        ({"OPENBLAS_NUM_THREADS": "12"}, 16, ["12", "4", "4", "4"]),
        # OpenBLAS prefers its own variable to OMP_NUM_THREADS, so a default there would override the user's number
        ({"OMP_NUM_THREADS": "1"}, 16, ["1"] * count),
        ({"OMP_NUM_THREADS": "1", "OPENBLAS_NUM_THREADS": "6"}, 16, ["6", "1", "1", "1"]),
    ):
        threads = _threads_after(environ, cpus)
        if threads != expected:
            print("ERROR: with {} CPUs and {} set the BLAS threads are {}, expected {}".format(cpus, environ, threads, expected))
            failed += 1

    # And importing predbat applies it, in time for NumPy (test_openblas_env checks NumPy isn't loaded by then)
    expected = " ".join(_threads_after({}, utils.available_cpu_count()))
    threads = _run_probe(THREADS_PROBE).strip().splitlines()[-1]
    if threads != expected:
        print("ERROR: importing predbat left the BLAS thread variables as '{}', expected '{}'".format(threads, expected))
        failed += 1
    threads = _run_probe(THREADS_PROBE, OPENBLAS_NUM_THREADS="7").strip().splitlines()[-1]
    if threads.split()[0] != "7":
        print("ERROR: a user's OPENBLAS_NUM_THREADS=7 became {}".format(threads.split()[0]))
        failed += 1
    threads = _run_probe(WORKER_PROBE).strip().splitlines()[-1]
    if threads != "16":
        print("ERROR: a --jobs worker with 16 cores to itself was given {} BLAS thread(s)".format(threads))
        failed += 1
    return failed


def test_openblas_env(my_predbat=None):
    """Importing predbat sets the OpenBLAS spin timeout and BLAS thread limit before NumPy loads, and keeps values the user set"""
    print("\n=== Testing OPENBLAS_THREAD_TIMEOUT and the BLAS thread limit are set before NumPy loads ===")
    failed = 0
    value, numpy_loaded, stdout = _import_predbat()
    if value != "4":
        print("ERROR: OPENBLAS_THREAD_TIMEOUT is {} after importing predbat, expected 4".format(value))
        failed += 1
    if numpy_loaded:
        print("ERROR: importing predbat imported NumPy, so OpenBLAS loads before the timeout can apply to it")
        failed += 1
    if WARNING in stdout:
        print("ERROR: importing predbat first still warned that NumPy was loaded too early")
        failed += 1
    value, _, _ = _import_predbat(preset="10")
    if value != "10":
        print("ERROR: a user's OPENBLAS_THREAD_TIMEOUT=10 became {}".format(value))
        failed += 1
    # NumPy loaded first: the setting cannot apply, and predbat must say so - unless the user set it, which still applies
    if WARNING not in _run_probe("import numpy; import predbat"):
        print("ERROR: importing predbat after NumPy did not warn that OPENBLAS_THREAD_TIMEOUT will not apply")
        failed += 1
    if WARNING in _run_probe("import numpy; import predbat", preset="10"):
        print("ERROR: warned although the user's OPENBLAS_THREAD_TIMEOUT was in place before NumPy loaded")
        failed += 1
    failed += _check_thread_limit()
    if not failed:
        print("✓ predbat sets OPENBLAS_THREAD_TIMEOUT=4 and the BLAS thread limit before NumPy loads, keeps values already set, and warns when NumPy came first")
    return failed
