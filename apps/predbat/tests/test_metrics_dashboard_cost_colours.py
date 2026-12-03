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
Test that the Metrics Dashboard colours its Cost & Savings cards by sign rather than with fixed
colours: a negative cost (the house earned money) used to show in red as if it were an error.

The source checks always run. When node is installed, the money helpers are also executed.
"""

import json
import shutil
import subprocess

from web_metrics_dashboard import get_metrics_dashboard_body


def _cost_block(body):
    """Return the JS source from the money helpers up to the end of mdRenderCost."""
    start = body.index("function mdPence(")
    end = body.index("document.getElementById('mdCostCards')", start)
    return body[start:end]


def test_metrics_dashboard_cost_colours(my_predbat):
    """Cost and saving cards must take their colour from the value's sign, and show the sign before the currency."""
    print("**** test_metrics_dashboard_cost_colours ****")
    failed = False
    body = get_metrics_dashboard_body("{}")
    block = _cost_block(body)

    for needle in ("cls: mdCostClass(d.cost_today)", "cls: mdCostClass(d.savings_today_actual)", "cls: mdSavingClass(d.savings_today_pvbat)", "cls: mdSavingClass(d.savings_today_predbat)"):
        if needle not in block:
            print("ERROR: cost cards missing {}".format(needle))
            failed = True
    for stale in ("cls: 'md-status-err'}", "cls: 'md-status-ok'}"):
        if stale in block:
            print("ERROR: cost cards still use a fixed colour: {}".format(stale))
            failed = True

    node = shutil.which("node")
    if not node:
        print("node not installed: skipping execution of the money helpers")
        return failed

    helpers = body[body.index("function mdFmt(") : body.index("\n", body.index("function mdFmt("))] + "\n" + block[: block.index("function mdRenderCost(")]
    script = (
        helpers
        + "\nconsole.log(JSON.stringify(["
        + "mdMoney('\\u00A3', -1775), mdMoney('\\u00A3', 126), mdMoney('\\u00A3', undefined),"
        + "mdCostClass(-1775), mdCostClass(126), mdCostClass(0), mdCostClass(undefined),"
        + "mdSavingClass(220), mdSavingClass(-50), mdSavingClass(0), mdSavingClass(undefined),"
        + "mdMoney('\\u00A3', -0.4), mdCostClass(-0.4), mdSavingClass(-0.3), mdSavingClass(0.3), mdMoney('\\u00A3', NaN)"
        + "]));"
    )
    result = subprocess.run([node, "-e", script], capture_output=True, encoding="utf-8", timeout=30, check=False)
    if result.returncode != 0:
        print("ERROR: node failed: {}".format(result.stderr))
        return True
    got = json.loads(result.stdout)
    expected = ["-£17.75", "£1.26", "£—", "md-status-ok", "", "", "", "md-status-ok", "md-status-warn", "", "", "£0.00", "", "", "", "£—"]
    if got != expected:
        print("ERROR: money helpers returned {} expected {}".format(got, expected))
        failed = True
    return failed
