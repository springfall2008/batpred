# -----------------------------------------------------------------------------
# Predbat Home Battery System
# Copyright Trefor Southwell 2026 - All Rights Reserved
# This application maybe used for personal use only and not for commercial use
# -----------------------------------------------------------------------------
# fmt off
# pylint: disable=consider-using-f-string
# pylint: disable=line-too-long
# pylint: disable=attribute-defined-outside-init

"""Structural tests for the plan table's sticky header row (#6444).

The header must stay in view while the half-hour rows scroll. Like test_plan_totals_js.py this asserts on the
CSS and JS source (there is no JS engine in this suite): the selector itself is checked, so a no-op rule cannot pass.
"""

import re

from web_helper import get_plan_css, get_plan_renderer_js


def _css_rule(css, selector):
    """Return the body of the first CSS rule whose selector list is exactly selector, or None."""
    match = re.search(r"(?:^|[}\s])" + re.escape(selector) + r"\s*\{([^}]*)\}", css)
    return match.group(1) if match else None


def test_plan_sticky_header(my_predbat):
    """The plan table is tagged, its header cells are sticky below the menu bar, and the offset is measured."""
    failed = False
    print("**** Testing the plan table sticky header (#6444) ****")
    plan_css = get_plan_css()
    renderer_js = get_plan_renderer_js()

    # The renderer must tag the table so the rule does not reach every other table on the page
    if "let html = '<table class=\"plan-table\">';" not in renderer_js:
        print('  ERROR: renderPlanTable() should open its table with class="plan-table"')
        failed = True

    rule = _css_rule(plan_css, ".plan-table th")
    if rule is None:
        print("  ERROR: get_plan_css() has no '.plan-table th' rule")
        return True

    if not re.search(r"position:\s*sticky\s*;", rule):
        print("  ERROR: '.plan-table th' should be position: sticky, got {!r}".format(rule))
        failed = True

    # top: 0 would slide the header under the position: fixed menu bar, where it is invisible
    top_match = re.search(r"top:\s*([^;]+);", rule)
    if not top_match or top_match.group(1).strip() != "var(--plan-sticky-top, 65px)":
        print("  ERROR: '.plan-table th' should use top: var(--plan-sticky-top, 65px) to clear the fixed menu bar, got {!r}".format(top_match.group(1) if top_match else None))
        failed = True

    # Above the row cells (z-index 1), below the menu bar (1000) and an open override dropdown's cell (2000)
    z_match = re.search(r"z-index:\s*(\d+)\s*;", rule)
    if not z_match:
        print("  ERROR: '.plan-table th' needs a z-index to sit above the scrolling rows")
        failed = True
    else:
        z_index = int(z_match.group(1))
        if not 1 < z_index < 1000:
            print("  ERROR: '.plan-table th' z-index {} should be above the row cells (1) and below the menu bar (1000) and open dropdowns (2000)".format(z_index))
            failed = True

    # The offset is measured from the menu bar rather than assumed
    if "function updatePlanStickyTop()" not in plan_css:
        print("  ERROR: get_plan_css() should define updatePlanStickyTop() to measure the menu bar")
        failed = True
    else:
        body_start = plan_css.index("function updatePlanStickyTop()")
        body = plan_css[body_start : plan_css.index("}", body_start)]
        if "document.querySelector('.menu-bar')" not in body or "setProperty('--plan-sticky-top'" not in body:
            print("  ERROR: updatePlanStickyTop() should set --plan-sticky-top from the .menu-bar height, got {!r}".format(body))
            failed = True
    if "window.addEventListener('resize', updatePlanStickyTop);" not in plan_css:
        print("  ERROR: the sticky header offset should be re-measured on resize, when the menu bar can change height")
        failed = True

    return failed
