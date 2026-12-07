#!/usr/bin/env python3
"""Tests for tools/saving_baseline_backfill.py, the saving session baseline history backfill (#2090)."""

import io
import json
import os
import random
import sys
import tempfile
import unittest
from contextlib import redirect_stdout
from datetime import date, datetime, timedelta

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import saving_baseline_backfill as backfill  # noqa: E402

CSV_HEADER = "Consumption (kwh), Estimated Cost Inc. Tax (p) if applicable, Standing Charge Inc. Tax (p) if applicable, Start, End\n"


def write_csv(path, rows):
    """Write an Octopus-style meter CSV from (start ISO, kWh) rows."""
    with open(path, "w", encoding="utf-8") as handle:
        handle.write(CSV_HEADER)
        for start, kwh in rows:
            end = (datetime.fromisoformat(start) + timedelta(minutes=30)).isoformat()
            handle.write("{:.18f}, 0.1, 0.95, {}, {}\n".format(kwh, start, end))


class TestReading(unittest.TestCase):
    """Reading the Octopus CSVs and the session list."""

    def test_csv_uses_uk_clock_time(self):
        """A BST start time (+01:00) is filed under its UK clock half hour, not its UTC one."""
        with tempfile.TemporaryDirectory() as tmp:
            path = os.path.join(tmp, "import.csv")
            write_csv(path, [("2026-10-20T17:00:00+01:00", 0.5), ("2026-11-20T17:30:00+00:00", 0.25)])
            readings = backfill.read_meter_csv(path)
        self.assertEqual(readings, {("2026-10-20", 34): 0.5, ("2026-11-20", 35): 0.25})

    def test_csv_columns_found_by_name(self):
        """The Consumption and Start columns are found by name, in any order."""
        with tempfile.TemporaryDirectory() as tmp:
            path = os.path.join(tmp, "import.csv")
            with open(path, "w", encoding="utf-8") as handle:
                handle.write("Start, End, Consumption (kwh)\n2026-11-20T00:00:00+00:00, 2026-11-20T00:30:00+00:00, 1.5\n")
            self.assertEqual(backfill.read_meter_csv(path), {("2026-11-20", 0): 1.5})

    def test_csv_wrong_file(self):
        """A file without the expected columns is rejected with a clear message."""
        with tempfile.TemporaryDirectory() as tmp:
            path = os.path.join(tmp, "wrong.csv")
            with open(path, "w", encoding="utf-8") as handle:
                handle.write("time,value\n1,2\n")
            with self.assertRaises(ValueError):
                backfill.read_meter_csv(path)

    def test_sessions_from_integration_attributes(self):
        """The Power Down events sensor attributes give their start dates; end lines are ignored."""
        text = (
            "event_type: octopus_energy_all_octoplus_power_down_sessions\n"
            "joined_events:\n"
            "  - id: 8887\n"
            "    start: '2026-11-24T17:00:00+00:00'\n"
            "    end: '2026-11-25T00:30:00+00:00'\n"
            "  - id: 7517\n"
            "    start: '2026-10-19T18:00:00+01:00'\n"
            "    end: '2026-10-19T19:00:00+01:00'\n"
        )
        with tempfile.TemporaryDirectory() as tmp:
            path = os.path.join(tmp, "sessions.txt")
            with open(path, "w", encoding="utf-8") as handle:
                handle.write(text)
            self.assertEqual(backfill.read_session_starts(path), {"2026-11-24", "2026-10-19"})

    def test_sessions_plain_list(self):
        """A plain list of start times, one per line, works too."""
        with tempfile.TemporaryDirectory() as tmp:
            path = os.path.join(tmp, "sessions.txt")
            with open(path, "w", encoding="utf-8") as handle:
                handle.write("2026-12-01T17:00:00+00:00\n\n2026-12-02T17:00:00Z\n")
            self.assertEqual(backfill.read_session_starts(path), {"2026-12-01", "2026-12-02"})


class TestMerge(unittest.TestCase):
    """Merging meter data into the store."""

    def test_keeps_recorded_and_fills_gaps(self):
        """Half hours Predbat recorded are kept; missing half hours and days are filled with import minus export."""
        store = {"version": 1, "net": {"2026-11-20": [None] * 46 + [5.0, 4.4]}, "session_days": {}, "axle_events": {}}
        imports = {("2026-11-20", 34): 0.2, ("2026-11-20", 46): 9.0, ("2026-11-19", 34): 0.1}
        exports = {("2026-11-20", 34): 3.0, ("2026-11-20", 46): 0.0, ("2026-11-19", 34): 2.5}
        days, filled, comparison = backfill.merge_meter_data(store, imports, exports)
        self.assertEqual(days, {"2026-11-19"})
        self.assertEqual(filled, 2)
        self.assertEqual(store["net"]["2026-11-20"][34], -2.8)
        self.assertEqual(store["net"]["2026-11-20"][46], 5.0)
        self.assertEqual(store["net"]["2026-11-19"][34], -2.4)
        self.assertEqual(comparison, [(5.0, 9.0)])

    def test_half_hour_missing_from_export_is_skipped(self):
        """With an export file, a half hour it doesn't cover is left empty rather than guessed."""
        store = backfill.load_store("/nonexistent/store.json")
        backfill.merge_meter_data(store, {("2026-11-20", 34): 0.2}, {("2026-11-20", 35): 1.0})
        self.assertEqual(store["net"], {})

    def test_no_export_file(self):
        """Without an export file, export is taken as zero."""
        store = backfill.load_store("/nonexistent/store.json")
        backfill.merge_meter_data(store, {("2026-11-20", 34): 0.2}, {})
        self.assertEqual(store["net"]["2026-11-20"][34], 0.2)


class TestBaseline(unittest.TestCase):
    """The baseline calculation, which must match Predbat's."""

    def make_store(self, start, days, value_for):
        """A store with every half hour of each day filled by value_for(day)."""
        store = {"version": 1, "net": {}, "session_days": {}, "axle_events": {}}
        for offset in range(days):
            day = start - timedelta(days=offset)
            store["net"][day.isoformat()] = [value_for(day)] * 48
        return store

    def test_weekday_uses_ten_recent_eligible_days(self):
        """Weekdays: the mean of the 10 most recent eligible weekdays, skipping weekends and session days."""
        session_day = date(2026, 12, 8)  # Tuesday
        store = self.make_store(session_day - timedelta(days=1), 30, lambda day: -float(day.day))
        store["session_days"]["2026-12-07"] = {"announced": True, "joined": True}
        baseline, days = backfill.baseline_for(store, session_day, 34, 2)
        self.assertEqual(len(days), 10)
        self.assertNotIn("2026-12-07", days)
        self.assertTrue(all(not backfill.is_non_working_day(date.fromisoformat(day)) for day in days))
        expected = round(sum(-float(date.fromisoformat(day).day) for day in days) / 10, 4)
        self.assertEqual(baseline, [expected, expected])

    def test_weekday_needs_five_days(self):
        """Fewer than 5 eligible weekdays gives no baseline."""
        session_day = date(2026, 12, 8)
        store = self.make_store(session_day - timedelta(days=1), 6, lambda day: -1.0)
        baseline, days = backfill.baseline_for(store, session_day, 34, 2)
        self.assertIsNone(baseline)
        self.assertEqual(len(days), 4)

    def test_weekend_middle_two_of_four(self):
        """Weekends: the mean of the middle two of the 4 most recent eligible weekend days."""
        session_day = date(2026, 12, 12)  # Saturday
        values = {date(2026, 12, 6): -1.0, date(2026, 12, 5): -2.0, date(2026, 11, 29): -3.0, date(2026, 11, 28): -10.0}
        store = self.make_store(session_day - timedelta(days=1), 20, lambda day: values.get(day, 0.0))
        baseline, days = backfill.baseline_for(store, session_day, 34, 1)
        self.assertEqual(days, ["2026-12-06", "2026-12-05", "2026-11-29", "2026-11-28"])
        self.assertEqual(baseline, [-2.5])

    def test_short_notice_axle_day_excluded(self):
        """A short-notice Axle day Predbat recorded is left out, as Predbat does."""
        session_day = date(2026, 12, 8)
        store = self.make_store(session_day - timedelta(days=1), 30, lambda day: -1.0)
        store["axle_events"]["2026-12-04T15:00:00+0000"] = {"date": "2026-12-04", "first_seen": "2026-12-04T10:00:00+00:00", "short_notice": True}
        _, days = backfill.baseline_for(store, session_day, 34, 2)
        self.assertNotIn("2026-12-04", days)

    def test_bank_holidays(self):
        """England and Wales bank holidays, including substitute days."""
        self.assertIn(date(2026, 12, 28), backfill.uk_bank_holidays(2026))  # Boxing Day on a Saturday
        self.assertIn(date(2027, 3, 26), backfill.uk_bank_holidays(2027))  # Good Friday
        self.assertTrue(backfill.is_non_working_day(date(2026, 8, 31)))

    def test_matches_predbat(self):
        """On random data the tool's baseline matches Predbat's own SavingBaseline.baseline_for()."""
        predbat_dir = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "apps", "predbat")
        sys.path.insert(0, predbat_dir)
        try:
            from saving_baseline import SavingBaseline
        except ImportError as error:  # pragma: no cover - Predbat's dependencies not installed
            self.skipTest("Predbat's modules aren't importable here: {}".format(error))
        finally:
            sys.path.remove(predbat_dir)
        rng = random.Random(2090)
        store = {"version": 1, "net": {}, "session_days": {}, "axle_events": {}}
        today = date(2026, 12, 8)
        for offset in range(1, 61):
            day = today - timedelta(days=offset)
            store["net"][day.isoformat()] = [round(rng.uniform(-4, 4), 4) if rng.random() > 0.05 else None for _ in range(48)]
            if rng.random() < 0.2:
                store["session_days"][day.isoformat()] = {"announced": True, "joined": True}
        predbat_store = SavingBaseline(json.loads(json.dumps(store)))
        for offset in range(0, 10):
            day = today + timedelta(days=offset)
            for first_index in (30, 33, 34, 46):
                ours, _ = backfill.baseline_for(store, day, first_index, 2)
                theirs, _ = predbat_store.baseline_for(datetime(day.year, day.month, day.day, first_index // 2, 30 * (first_index % 2)), 2)
                self.assertEqual(ours, theirs, "{} slot {}".format(day, first_index))


class TestMain(unittest.TestCase):
    """Running the tool end to end."""

    def test_backfill_writes_store_and_backup(self):
        """A run fills the store, backs up the original, and reports the baselines."""
        with tempfile.TemporaryDirectory() as tmp:
            import_csv, export_csv, store_path, sessions = (os.path.join(tmp, name) for name in ("import.csv", "export.csv", "store.json", "sessions.txt"))
            today = date.today()
            rows_import, rows_export = [], []
            for offset in range(1, 40):
                day = today - timedelta(days=offset)
                for index in range(48):
                    start = datetime(day.year, day.month, day.day, index // 2, 30 * (index % 2)).isoformat() + "+00:00"
                    rows_import.append((start, 0.5))
                    rows_export.append((start, 3.0 if index in (34, 35) else 0.0))
            write_csv(import_csv, rows_import)
            write_csv(export_csv, rows_export)
            session_day = today - timedelta(days=3)
            with open(sessions, "w", encoding="utf-8") as handle:
                handle.write("    start: '{}T17:00:00+00:00'\n".format(session_day.isoformat()))
            with open(store_path, "w", encoding="utf-8") as handle:
                json.dump({"version": 1, "net": {}, "session_days": {}, "axle_events": {}}, handle)
            output = io.StringIO()
            with redirect_stdout(output):
                status = backfill.main(["--import", import_csv, "--export", export_csv, "--store", store_path, "--sessions", sessions])
            self.assertEqual(status, 0, output.getvalue())
            with open(store_path, encoding="utf-8") as handle:
                store = json.load(handle)
            self.assertEqual(len(store["net"]), 39)
            self.assertEqual(store["net"][(today - timedelta(days=1)).isoformat()][34], -2.5)
            self.assertIn(session_day.isoformat(), store["session_days"])
            self.assertTrue(any(name.startswith("store.json.bak-") for name in os.listdir(tmp)))
            self.assertIn("Next weekday", output.getvalue())
            self.assertIn("[-2.5, -2.5]", output.getvalue())

    def test_dry_run_writes_nothing(self):
        """With --dry-run the store is left as it was and no backup is made."""
        with tempfile.TemporaryDirectory() as tmp:
            import_csv, store_path = os.path.join(tmp, "import.csv"), os.path.join(tmp, "store.json")
            write_csv(import_csv, [((date.today() - timedelta(days=1)).isoformat() + "T17:00:00+00:00", 0.5)])
            with open(store_path, "w", encoding="utf-8") as handle:
                handle.write('{"version": 1, "net": {}, "session_days": {}, "axle_events": {}}')
            with redirect_stdout(io.StringIO()):
                self.assertEqual(backfill.main(["--import", import_csv, "--store", store_path, "--dry-run"]), 0)
            with open(store_path, encoding="utf-8") as handle:
                self.assertEqual(json.load(handle)["net"], {})
            self.assertEqual(sorted(os.listdir(tmp)), ["import.csv", "store.json"])

    def test_bad_file_reports_error(self):
        """A missing input file gives an error message and a non-zero status rather than a traceback."""
        with redirect_stdout(io.StringIO()) as output:
            status = backfill.main(["--import", "/nonexistent.csv", "--store", "/nonexistent.json"])
        self.assertEqual(status, 1)
        self.assertIn("Error", output.getvalue())


if __name__ == "__main__":
    unittest.main()
