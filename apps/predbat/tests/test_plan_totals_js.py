# -----------------------------------------------------------------------------
# Predbat Home Battery System
# Copyright Trefor Southwell 2026 - All Rights Reserved
# This application maybe used for personal use only and not for commercial use
# -----------------------------------------------------------------------------
# fmt off
# pylint: disable=consider-using-f-string
# pylint: disable=line-too-long
# pylint: disable=attribute-defined-outside-init

"""Structural tests for the plan card's summary (totals) row in get_plan_renderer_js().

The plan JSON carries the total cost as a float, so a total such as 3.20 arrives as 3.2 and must be formatted to two
decimal places in the browser (#5785). The formatting is done by the shared pbMoney helper (web_money.MONEY_JS),
whose behaviour test_metrics_dashboard_cost_colours.py runs in node. Like test_plan_staleness_js.py, this asserts on
the JS source.
"""

from web_helper import get_plan_renderer_js
from web_money import MONEY_JS


def test_plan_totals_js(my_predbat):
    """The summary row's total cost is formatted to 2dp, for both signs, by the shared pbMoney helper."""
    failed = False
    print("**** Testing the plan card summary row total cost formatting JS ****")
    renderer_js = get_plan_renderer_js()

    start = renderer_js.index("const totalCostStr =")
    expression = renderer_js[start : renderer_js.index(";", start)]
    if "pbMoney(jsonData.currency_symbols[0], (typeof totals.total_cost === 'number') ? totals.total_cost * 100 : null)" not in expression:
        print("  ERROR: the summary total cost should be formatted with the shared pbMoney helper, got {!r}".format(expression))
        failed = True
    if MONEY_JS not in renderer_js or "(Math.abs(p) / 100).toFixed(2)" not in MONEY_JS:
        print("  ERROR: the plan renderer should include the shared pbMoney helper, which formats to 2dp")
        failed = True
    if "${totals.total_cost}" in expression:
        print("  ERROR: the summary total cost is still interpolated without 2dp formatting")
        failed = True
    return failed
