#!/usr/bin/env python3
"""List the apps/predbat modules that sit below the coverage floor.

The coverage campaign (docs/superpowers/specs/2026-12-05-module-coverage-floor-design.md)
drives every measured module of apps/predbat to at least 90% statement coverage. This tool
is its progress tracker and, once the enforcement task lands, main's nightly gate: it reads
a coverage.py data file, keeps the modules the floor measures, and reports the ones still
below the floor.

The floor measures the top-level *.py files of apps/predbat - not anything under tests/,
not unit_test.py, and not the two generated protobuf modules in EXEMPT_FILES (Task 1 keeps
those out of the HTML report via run_cov's --omit; the data file still records them).

The per-file (covered, total) statement counts come from `coverage json`, coverage.py's own
machine-readable report, so the numbers are exactly the ones the HTML report shows. That
needs the coverage package importable by this interpreter: run the tool with the coverage
venv (coverage/venv/bin/python, or after `source coverage/setup.csh`).

Usage:
    python3 tools/check_module_coverage.py [--data-file PATH] [--floor 90] [--json]

The data file defaults to .coverage in the working directory. Prints one violating module
per line (`name covered/total pct`), exiting 1 if any module is below the floor and 0
otherwise; --json prints {"violations": [...], "floor": N} instead of the lines. A missing,
unreadable or empty data file - one that records no measured modules - exits 2, so a stale
run or a wrong working directory fails loudly instead of passing silently.
"""

import argparse
import json
import subprocess
import sys
import tempfile
from pathlib import Path

# The generated protobuf modules the campaign does not measure.
EXEMPT_FILES = {"gateway_status_pb2.py", "enphase_livestream_pb2.py"}

# The campaign's floor, in percent.
DEFAULT_FLOOR = 90.0


def evaluate(stats, floor):
    """Return the sorted module names whose coverage is below the floor.

    `stats` maps a module filename to its (covered, total) statement counts; the caller
    removes the exemptions before calling. A module with no statements is never a
    violation - there is nothing left to cover.
    """
    violations = []
    for name, (covered, total) in stats.items():
        if total > 0 and covered / total < floor / 100.0:
            violations.append(name)
    return sorted(violations)


def in_floor_scope(filename):
    """Is this recorded path one of the floor's measured modules?

    The floor measures the top-level *.py files of apps/predbat: nothing under tests/,
    not unit_test.py, and not the generated protobuf modules in EXEMPT_FILES. Matching is
    on the path's shape, so absolute and relative recordings both work.
    """
    parts = Path(filename).parts
    if len(parts) < 3 or parts[-3] != "apps" or parts[-2] != "predbat":
        return False
    name = parts[-1]
    return name.endswith(".py") and name != "unit_test.py" and name not in EXEMPT_FILES


def collect_stats(data_file):
    """Return {module filename: (covered, total)} for the floor's modules.

    Reads `data_file` through `coverage json` - coverage.py's own report machinery - so
    the counts match the HTML report exactly, and keeps only the modules the floor
    measures (in_floor_scope). Raises if the data file cannot be read as coverage data.
    """
    with tempfile.TemporaryDirectory() as tmpdir:
        report = Path(tmpdir) / "coverage.json"
        result = subprocess.run([sys.executable, "-m", "coverage", "json", "--data-file", str(data_file), "-o", str(report)], capture_output=True, text=True)
        if result.returncode != 0:
            detail = (result.stdout + result.stderr).strip()
            raise RuntimeError(f"could not read coverage data from {data_file}: {detail or 'no output'}")
        payload = json.loads(report.read_text())
    stats = {}
    for filename, entry in payload["files"].items():
        if in_floor_scope(filename):
            summary = entry["summary"]
            stats[Path(filename).name] = (summary["covered_lines"], summary["num_statements"])
    return stats


def main(argv=None):
    """Run the checker, returning the process exit code: 1 with violations, 0 without, 2 when the data file cannot be read or records no measured modules."""
    parser = argparse.ArgumentParser(description="List the apps/predbat modules below the coverage floor.")
    parser.add_argument("--data-file", default=".coverage", help="coverage.py data file to read (default: .coverage in the working directory)")
    parser.add_argument("--floor", type=float, default=DEFAULT_FLOOR, help="coverage floor percentage (default: 90)")
    parser.add_argument("--json", action="store_true", help="print the violations as one JSON object")
    args = parser.parse_args(argv)

    try:
        stats = collect_stats(args.data_file)
    except (OSError, ValueError, RuntimeError) as err:
        print(f"check_module_coverage: {err}", file=sys.stderr)
        return 2

    if not stats:
        print("check_module_coverage: the coverage data file recorded no apps/predbat modules - wrong working directory, or a stale or empty data file", file=sys.stderr)
        return 2

    violations = evaluate(stats, args.floor)
    if args.json:
        rows = [{"name": name, "covered": stats[name][0], "total": stats[name][1], "pct": round(stats[name][0] / stats[name][1] * 100, 2)} for name in violations]
        print(json.dumps({"violations": rows, "floor": args.floor}))
    else:
        for name in violations:
            covered, total = stats[name]
            print(f"{name} {covered}/{total} {covered / total * 100:.2f}%")
    return 1 if violations else 0


if __name__ == "__main__":
    sys.exit(main())
