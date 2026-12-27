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
Test the money shown on the Metrics Dashboard and the Plan page.

- The Metrics Dashboard colours its Cost & Savings cards by sign rather than with fixed colours:
  a negative cost (the house earned money) used to show in red as if it were an error.
- Both pages format signed money with the one shared helper (web_money.MONEY_JS), which escapes
  the currency symbol.
- The PredBat savings card shows the battery-adjusted saving, as the Home Assistant sensor does.

The source checks always run. When node is installed, the money helpers are also executed.
"""

import json
import shutil
import subprocess

from predbat_metrics import metrics
from web_helper import get_plan_renderer_js
from web_money import MONEY_JS
from web_metrics_dashboard import get_metrics_dashboard_body


def _cost_block(body):
    """Return the JS source from the escaping and money helpers up to the end of mdRenderCost."""
    start = body.index("function escapeHtml(")
    end = body.index("document.getElementById('mdCostCards')", start)
    return body[start:end]


def test_metrics_dashboard_cost_colours(my_predbat):
    """Cost and saving cards must take their colour from the value's sign, and show the sign before the currency."""
    print("**** test_metrics_dashboard_cost_colours ****")
    failed = False
    body = get_metrics_dashboard_body("{}")
    try:
        block = _cost_block(body)
        helpers = block[: block.index("function mdRenderCost(")]
    except ValueError as error:
        print("ERROR: cost card code not found in the dashboard body: {}".format(error))
        return True

    for needle in ("cls: mdCostClass(d.cost_today)", "cls: mdCostClass(d.savings_today_actual)", "cls: mdSavingClass(d.savings_today_pvbat)", "cls: mdSavingClass(d.savings_today_predbat_adjusted)", "value: mdMoney(curr, d.savings_today_predbat_adjusted)"):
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

    script = (
        helpers
        + "\nconsole.log(JSON.stringify(["
        + "mdMoney('\\u00A3', -1775), mdMoney('\\u00A3', 126), mdMoney('\\u00A3', undefined),"
        + "mdCostClass(-1775), mdCostClass(126), mdCostClass(0), mdCostClass(undefined),"
        + "mdSavingClass(220), mdSavingClass(-50), mdSavingClass(0), mdSavingClass(undefined),"
        + "mdMoney('\\u00A3', -0.4), mdCostClass(-0.4), mdSavingClass(-0.3), mdSavingClass(0.3), mdMoney('\\u00A3', NaN),"
        + "mdMoney('\\u00A3', 2.5), mdMoney('\\u00A3', -2.5), mdMoney('\\u00A3', -0.5), mdCostClass(-0.5), mdMoney('\\u00A3', Infinity),"
        + "mdMoney('<b>&', -100), pbMoney('\\u00A3', null), pbMoneyText('<b>', -100)"
        + "]));"
    )
    result = subprocess.run([node, "-e", script], capture_output=True, encoding="utf-8", timeout=30, check=False)
    if result.returncode != 0:
        print("ERROR: node failed: {}".format(result.stderr))
        return True
    got = json.loads(result.stdout)
    expected = ["-£17.75", "£1.26", "—", "md-status-ok", "", "", "", "md-status-ok", "", "", "", "£0.00", "", "", "", "—", "£0.03", "-£0.03", "-£0.01", "md-status-ok", "—", "-&lt;b&gt;&amp;1.00", None, "-<b>1.00"]
    if got != expected:
        print("ERROR: money helpers returned {} expected {}".format(got, expected))
        failed = True
    return failed


def test_plan_page_uses_shared_money_helper(my_predbat):
    """The Plan page's total cost and billing strip must format money with the shared, escaping pbMoney helper."""
    print("**** test_plan_page_uses_shared_money_helper ****")
    failed = False
    renderer = get_plan_renderer_js()
    if MONEY_JS not in renderer:
        print("ERROR: plan renderer does not include the shared money helpers")
        failed = True
    for needle in ("pbMoney(jsonData.currency_symbols[0], (typeof totals.total_cost === 'number') ? totals.total_cost * 100 : null)", "pbMoney(major, "):
        if needle not in renderer:
            print("ERROR: plan renderer does not use {}".format(needle))
            failed = True
    for needle in (
        "pbMoney(jsonData.currency_symbols[0], (typeof row.total_cost === 'number') ? row.total_cost * 100 : null)",
        "pbMoneyText(jsonData.currency_symbols[0], Number(value) * 100)",
        "pbMinorUnits((typeof summary.diff === 'number') ? summary.diff * 100 : null)",
    ):
        if needle not in renderer:
            print("ERROR: plan renderer does not use {}".format(needle))
            failed = True
    for stale in ("Math.abs(totals.total_cost).toFixed(2)", "`-${major}${Math.abs(value).toFixed(2)}`", "row.total_cost.toFixed(2)", "${jsonData.currency_symbols[0]}${Number(value).toFixed(2)}", "summary.diff > 0.005"):
        if stale in renderer:
            print("ERROR: plan renderer still formats money itself: {}".format(stale))
            failed = True
    return failed


def test_metrics_publish_adjusted_predbat_saving(my_predbat):
    """_emit_snapshot_metrics() must publish the battery-adjusted PredBat saving beside the unadjusted one."""
    print("**** test_metrics_publish_adjusted_predbat_saving ****")
    failed = False
    saved = (my_predbat.savings_today_predbat, my_predbat.savings_today_predbat_adjusted)
    try:
        my_predbat.savings_today_predbat = -50.0
        my_predbat.savings_today_predbat_adjusted = 120.0
        my_predbat._emit_snapshot_metrics()
        data = metrics().to_dict()
        if data.get("savings_today_predbat") != -50.0 or data.get("savings_today_predbat_adjusted") != 120.0:
            print("ERROR: metrics published savings_today_predbat {} adjusted {}, expected -50.0 and 120.0".format(data.get("savings_today_predbat"), data.get("savings_today_predbat_adjusted")))
            failed = True
    finally:
        my_predbat.savings_today_predbat, my_predbat.savings_today_predbat_adjusted = saved
        # The gauges are process-global: put them back too so no later test sees these values
        my_predbat._emit_snapshot_metrics()
    return failed
