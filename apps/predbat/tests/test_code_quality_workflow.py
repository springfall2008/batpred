# -----------------------------------------------------------------------------
# Predbat Home Battery System
# Copyright Trefor Southwell 2026 - All Rights Reserved
# This application maybe used for personal use only and not for commercial use
# -----------------------------------------------------------------------------
# fmt off
# pylint: disable=consider-using-f-string
# pylint: disable=line-too-long
# pylint: disable=attribute-defined-outside-init

"""
Check which code quality workflow jobs run for each event, here and on a fork (issue #7105).

A fork inherits the workflow's nightly schedule, so every job has to skip a scheduled run there or
the fork's owner is emailed each time it fails. Each job's `if:` is evaluated as it appears in
.github/workflows/code-quality.yml.
"""

import os
import re

import yaml

REPO_ROOT = os.path.normpath(os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "..", ".."))
WORKFLOW = os.path.join(REPO_ROOT, ".github", "workflows", "code-quality.yml")
UPSTREAM = "springfall2008/batpred"
FORK = "contributor/batpred"

# The one form of comparison the job conditions use: a github.* value against a string or another github.* value
COMPARISON = re.compile(r"^(github(?:\.\w+)+)\s*(==|!=)\s*(?:'([^']*)'|(github(?:\.\w+)+))$")

# Event, repository, the PR's head repository, and the jobs that should run
EXPECTED_JOBS = [
    ("schedule", FORK, "", set()),
    ("schedule", UPSTREAM, "", {"pre-commit", "coverage-floor"}),
    ("pull_request", UPSTREAM, UPSTREAM, {"pre-commit", "kernel-binaries"}),
    ("pull_request", UPSTREAM, FORK, {"pre-commit"}),
    ("push", UPSTREAM, "", {"pre-commit"}),
    ("push", FORK, "", {"pre-commit"}),
    ("workflow_dispatch", UPSTREAM, "", {"pre-commit"}),
    ("workflow_dispatch", FORK, "", {"pre-commit"}),
]


def _compare(text, context):
    """Evaluate one comparison, refusing any syntax this test does not understand. A value the context lacks is empty."""
    match = COMPARISON.match(text.strip())
    if not match:
        raise ValueError("Unsupported syntax in a job condition: {}".format(text))
    name, operator, literal, other = match.groups()
    right = literal if other is None else context.get(other, "")
    return (context.get(name, "") == right) == (operator == "==")


def _evaluate(condition, context):
    """Evaluate a job's `if:`, comparisons joined by && and ||, with && binding more tightly as on GitHub."""
    return any(all(_compare(part, context) for part in group.split("&&")) for group in condition.split("||"))


def test_code_quality_workflow(my_predbat):
    """Check the nightly code quality run does nothing on a fork, and every other run is unaffected."""
    failed = False
    print("**** Running code quality workflow tests ****")

    with open(WORKFLOW, "r", encoding="utf-8") as handle:
        jobs = yaml.safe_load(handle)["jobs"]

    for event, repository, head_repository, expected in EXPECTED_JOBS:
        context = {"github.event_name": event, "github.repository": repository, "github.event.pull_request.head.repo.full_name": head_repository}
        running = {name for name, job in jobs.items() if "if" not in job or _evaluate(job["if"], context)}
        if running != expected:
            print("ERROR: {} on {} (PR head '{}') should run {}, but runs {}".format(event, repository, head_repository, sorted(expected), sorted(running)))
            failed = True

    if failed:
        print("ERROR: test_code_quality_workflow FAILED")
    else:
        print("test_code_quality_workflow PASSED")
    return failed
