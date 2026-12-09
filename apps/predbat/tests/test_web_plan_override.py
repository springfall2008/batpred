# -----------------------------------------------------------------------------
# Predbat Home Battery System
# Copyright Trefor Southwell 2026 - All Rights Reserved
# This application maybe used for personal use only and not for commercial use
# -----------------------------------------------------------------------------
# fmt off
# pylint: disable=consider-using-f-string
# pylint: disable=line-too-long
# pylint: disable=attribute-defined-outside-init

"""Tests for /plan_override (WebInterface.html_plan_override, web.py).

Clicking a slot in the web plan sets a manual override through async_manual_select, which only
updates the manual selector and does not ask for a new plan. The endpoint must request the re-plan
itself, or the override is ignored until the next scheduled plan (calculate_plan_every).
"""

import asyncio
import json

from web import WebInterface


class FakePostRequest:
    """A minimal aiohttp-request stand-in exposing only the form data the handler reads."""

    def __init__(self, form):
        """Store the form data the handler will read."""
        self.form = form

    async def post(self):
        """Return the form data, as aiohttp's request.post() does."""
        return self.form


def _plan_override(my_predbat, action, time_str):
    """POST /plan_override and return (status, decoded JSON)."""
    w = WebInterface.__new__(WebInterface)
    w.base = my_predbat
    w.log = my_predbat.log
    response = asyncio.run(w.html_plan_override(FakePostRequest({"time": time_str, "action": action})))
    return response.status, json.loads(response.text)


def test_plan_override_requests_replan(my_predbat):
    """Each plan override action asks for a new plan straight away."""
    print("**** test_plan_override_requests_replan ****")
    failed = False
    slot = (my_predbat.now_utc).strftime("%a %H:%M")
    for action in ["Manual Charge", "Manual Export", "Manual Demand", "Manual Freeze Charge", "Manual Freeze Export", "Clear"]:
        my_predbat.update_pending = False
        my_predbat.plan_valid = True
        status, data = _plan_override(my_predbat, action, slot)
        if status != 200 or not data.get("success"):
            print(f"  ERROR: {action}: expected success, got {status} {data!r}")
            failed = True
            continue
        if not my_predbat.update_pending or my_predbat.plan_valid:
            print(f"  ERROR: {action}: expected update_pending True and plan_valid False, got {my_predbat.update_pending} / {my_predbat.plan_valid}")
            failed = True
    # Leave no override behind for the tests that follow
    _plan_override(my_predbat, "Clear", slot)
    if not failed:
        print("PASS: every plan override requests a re-plan")
    return failed


def test_plan_override_rejected_does_not_replan(my_predbat):
    """A rejected request (unknown action) leaves the plan alone."""
    print("**** test_plan_override_rejected_does_not_replan ****")
    my_predbat.update_pending = False
    my_predbat.plan_valid = True
    status, _ = _plan_override(my_predbat, "Not An Action", (my_predbat.now_utc).strftime("%a %H:%M"))
    if status != 400 or my_predbat.update_pending or not my_predbat.plan_valid:
        print(f"  ERROR: expected 400 and no re-plan, got {status} update_pending {my_predbat.update_pending} plan_valid {my_predbat.plan_valid}")
        return True
    print("PASS: a rejected override does not request a re-plan")
    return False


def run_web_plan_override_tests(my_predbat):
    """Run every /plan_override test."""
    failed = False
    failed |= test_plan_override_requests_replan(my_predbat)
    failed |= test_plan_override_rejected_does_not_replan(my_predbat)
    return failed
