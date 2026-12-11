#!/usr/bin/env python3
"""Tests for the per-module coverage floor checker (tools/check_module_coverage.py).

The CLI tests build a real coverage data file by running `coverage run` over a
throwaway apps/predbat tree, so they need the coverage package importable by
this interpreter: run them with an interpreter that has it - the coverage venv
(coverage/venv/bin/python, or after `source coverage/setup.csh`) or via the
pre-commit hook, which declares coverage as an additional dependency.
"""

import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

import check_module_coverage

TOOL = Path(__file__).resolve().parent / "check_module_coverage.py"

# The throwaway tree the CLI tests measure: two exempt protobuf stand-ins and a
# unit_test.py sitting under the floor (they must never be reported), a partially
# covered module (the one violation), a fully covered one, and a tests/ helper
# under the floor (out of scope by directory). Values are '''-quoted so the
# module docstrings inside them need no escaping.
TREE = {
    "driver.py": '''\
"""Drive the synthetic modules so the coverage run measures them."""

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent / "apps"))

import predbat.enphase_livestream_pb2  # noqa: E402
import predbat.gateway_status_pb2  # noqa: E402
import predbat.ok  # noqa: E402
import predbat.under  # noqa: E402
import predbat.unit_test  # noqa: E402
from predbat.tests import helper  # noqa: E402


def main():
    """Execute the covered paths of the synthetic modules."""
    predbat.under.covered_fn()
    predbat.ok.everything()


if __name__ == "__main__":
    main()
''',
    "apps/predbat/under.py": '''\
"""Partially covered: the driver calls only one of the two functions."""


def covered_fn():
    """Executed by the driver."""
    return 1


def uncovered_fn():
    """Never called, so its body never runs."""
    return 2
''',
    "apps/predbat/ok.py": '''\
"""Fully covered by the driver."""


def everything():
    """Called by the driver."""
    return 1
''',
    "apps/predbat/gateway_status_pb2.py": '''\
"""Generated protobuf stand-in: exempt from the floor, and below it."""


def unused_message():
    """Never called, so this exempt module stays under the floor."""
    return 1
''',
    "apps/predbat/enphase_livestream_pb2.py": '''\
"""Generated protobuf stand-in: exempt from the floor, and below it."""


def unused_message():
    """Never called, so this exempt module stays under the floor."""
    return 1
''',
    "apps/predbat/unit_test.py": '''\
"""Stands in for the real unit_test.py, which the floor never measures."""


def never_called():
    """Never called."""
    return 1
''',
    "apps/predbat/tests/helper.py": '''\
"""Stands in for a tests/ helper, which the floor never measures."""


def never_called():
    """Never called."""
    return 1
''',
}


class CoverageFloorCheckerTests(unittest.TestCase):
    """Check the floor checker's evaluation, scoping and CLI against a synthetic data file."""

    @classmethod
    def setUpClass(cls):
        """Build the throwaway tree and measure it with coverage run."""
        cls.tmp = tempfile.TemporaryDirectory()
        root = Path(cls.tmp.name)
        for name, source in TREE.items():
            path = root / name
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(source)
        result = subprocess.run([sys.executable, "-m", "coverage", "run", "driver.py"], cwd=root, capture_output=True, text=True)
        if result.returncode != 0:
            raise AssertionError("coverage run failed:\n" + result.stdout + result.stderr)
        cls.data_file = root / ".coverage"
        # An out-of-scope data file: a driver that imports nothing under apps/predbat, so the
        # floor measures nothing and the CLI must fail loudly (exit 2) rather than pass silently
        cls.empty_tree = tempfile.TemporaryDirectory()
        empty_root = Path(cls.empty_tree.name)
        (empty_root / "driver.py").write_text('"""A driver the floor never measures."""\n\nprint("no in-scope imports")\n')
        result = subprocess.run([sys.executable, "-m", "coverage", "run", "driver.py"], cwd=empty_root, capture_output=True, text=True)
        if result.returncode != 0:
            raise AssertionError("coverage run failed:\n" + result.stdout + result.stderr)
        cls.empty_data_file = empty_root / ".coverage"

    @classmethod
    def tearDownClass(cls):
        """Remove the throwaway trees."""
        cls.tmp.cleanup()
        cls.empty_tree.cleanup()

    def test_evaluate_flags_under_floor(self):
        """A module just below the floor is flagged; one exactly at it is not."""
        stats = {
            "alpha.py": (50, 100),
            "boundary_low.py": (899, 1000),
            "boundary_exact.py": (900, 1000),
            "full.py": (100, 100),
            "zeta.py": (10, 100),
        }
        self.assertEqual(check_module_coverage.evaluate(stats, 90), ["alpha.py", "boundary_low.py", "zeta.py"])

    def test_evaluate_ignores_exempt(self):
        """The exempt protobuf files sit below the floor but produce no violation."""
        stats = check_module_coverage.collect_stats(self.data_file)
        self.assertNotIn("gateway_status_pb2.py", stats)
        self.assertNotIn("enphase_livestream_pb2.py", stats)
        # The pipeline does flag the in-scope module below the floor, so the exempt
        # files' absence is the exemption, not a dead pipeline
        self.assertIn("under.py", stats)
        self.assertEqual(check_module_coverage.evaluate(stats, 90), ["under.py"])

    def test_cli_on_synthetic_coverage(self):
        """The CLI exits 1 with one line per violation, and honours --data-file, --json and --floor."""
        # The default data file is .coverage in the working directory
        result = subprocess.run([sys.executable, str(TOOL)], cwd=self.tmp.name, capture_output=True, text=True)
        self.assertEqual(result.returncode, 1, result.stdout + result.stderr)
        self.assertEqual(len(result.stdout.strip().splitlines()), 1, result.stdout)
        # Pointing --data-file at the same file gives the same single violation line
        result = subprocess.run([sys.executable, str(TOOL), "--data-file", str(self.data_file)], capture_output=True, text=True)
        self.assertEqual(result.returncode, 1, result.stdout + result.stderr)
        lines = result.stdout.strip().splitlines()
        self.assertEqual(len(lines), 1, result.stdout)
        self.assertRegex(lines[0], r"^under\.py \d+/\d+ \d+\.\d\d%$")
        # --json prints the violations as one JSON object
        result = subprocess.run([sys.executable, str(TOOL), "--data-file", str(self.data_file), "--json"], capture_output=True, text=True)
        self.assertEqual(result.returncode, 1, result.stdout + result.stderr)
        payload = json.loads(result.stdout)
        self.assertEqual(payload["floor"], 90)
        self.assertEqual([violation["name"] for violation in payload["violations"]], ["under.py"])
        # A floor below the module's coverage leaves nothing to report
        result = subprocess.run([sys.executable, str(TOOL), "--data-file", str(self.data_file), "--floor", "50"], capture_output=True, text=True)
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertEqual(result.stdout, "")

    def test_cli_exits_2_when_nothing_is_in_scope(self):
        """A data file recording no measured modules fails loudly instead of passing silently."""
        result = subprocess.run([sys.executable, str(TOOL), "--data-file", str(self.empty_data_file)], capture_output=True, text=True)
        self.assertEqual(result.returncode, 2, result.stdout + result.stderr)
        self.assertIn("no apps/predbat modules", result.stderr)
        # A missing data file also exits 2, as the module docstring documents
        result = subprocess.run([sys.executable, str(TOOL), "--data-file", "/nonexistent/task6/.coverage"], capture_output=True, text=True)
        self.assertEqual(result.returncode, 2, result.stdout + result.stderr)


if __name__ == "__main__":
    unittest.main()
