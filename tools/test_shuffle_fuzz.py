#!/usr/bin/env python3
"""Tests for how tools/shuffle_fuzz.py reads the order a unit_test.py run took, and which test failed, from its output."""

import unittest

from shuffle_fuzz import parse_run_order


class ParseRunOrderTests(unittest.TestCase):
    """parse_run_order() on the lines a serial unit_test.py run prints."""

    def test_bare_lines(self):
        """Lines with nothing in front of the "****", as a run printed before it had a progress column."""
        out = "**** Running: a - A (start 11:00:00) ****\n**** a: PASSED in 0.10s (end 11:00:00) ****\n**** Running: b - B (start 11:00:00) ****\n**** b: PASSED in 0.10s (end 11:00:01) ****\n"
        self.assertEqual(parse_run_order(out), (["a", "b"], None))

    def test_progress_column_in_front(self):
        """A serial run puts the time column and [N/M] in front: every test that finished is still seen to finish."""
        out = (
            " 0:00 ~0:03 left [1/2] **** Running: a - A (start 11:00:00) ****\n"
            "noise from a\n"
            " 0:01 ~0:02 left [1/2] **** Test a PASSED in 0.10s (end 11:00:00) ****\n"
            " 0:01 ~0:02 left [2/2] **** Running: b - B (start 11:00:00) ****\n"
            " 0:02 ~0:00 left [2/2] **** b: PASSED in 0.10s (end 11:00:01) ****\n"
        )
        self.assertEqual(parse_run_order(out), (["a", "b"], None))

    def test_crash_blames_the_test_that_was_running(self):
        """A test that raises prints no result line: the one started and never finished is the failure, not the first."""
        out = " 0:00 ~0:03 left [1/2] **** Running: a - A (start 11:00:00) ****\n 0:01 ~0:02 left [1/2] **** a: PASSED in 0.10s (end 11:00:00) ****\n 0:01 ~0:02 left [2/2] **** Running: b - B (start 11:00:00) ****\nTraceback (most recent call last):\n"
        self.assertEqual(parse_run_order(out), (["a", "b"], "b"))

    def test_failed_line(self):
        """A FAILED line names its test, with or without the column in front."""
        out = " 0:00 ~0:03 left [1/1] **** Running: a - A (start 11:00:00) ****\n 0:01 ~0:00 left [1/1] **** ERROR: Test a FAILED in 0.10s (end 11:00:00) ****\n"
        self.assertEqual(parse_run_order(out), (["a"], "a"))


if __name__ == "__main__":
    unittest.main()
