# -----------------------------------------------------------------------------
# Predbat Home Battery System
# Copyright Trefor Southwell 2026 - All Rights Reserved
# This application maybe used for personal use only and not for commercial use
# -----------------------------------------------------------------------------
# fmt off
# pylint: disable=line-too-long

"""Signed money formatting shared by the web pages.

MONEY_JS is included in the script of the Plan page (web_helper.get_plan_renderer_js) and of the Metrics
dashboard (web_metrics_dashboard.get_metrics_dashboard_body), so both show money the same way. It lives in
its own module because web_helper is loaded lazily and the Metrics dashboard is not.

Amounts are passed in minor units (pence); pass pounds * 100.
"""

MONEY_JS = r"""
// Whole minor units (pence) as shown on screen, halves rounded away from zero for both signs, so the sign and
// any colour match the figure displayed: -0.4p is "0.00", never "-0.00". Null for anything that is not a finite number.
function pbMinorUnits(value) { return (typeof value === 'number' && isFinite(value)) ? Math.sign(value) * Math.round(Math.abs(value)) : null; }
// Escape text for innerHTML.
function pbEscapeHtml(text) { return String(text).replace(/[&<>"']/g, function (c) { return {'&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;'}[c]; }); }
// Signed money to 2dp as plain text, the sign before the currency symbol: "-$1.23", not "$-1.23". Null for a non-number.
function pbMoneyText(symbol, minor) {
  var p = pbMinorUnits(minor);
  if (p === null) return null;
  return (p < 0 ? '-' : '') + symbol + (Math.abs(p) / 100).toFixed(2);
}
// The same, HTML-escaped for innerHTML.
function pbMoney(symbol, minor) {
  var text = pbMoneyText(symbol, minor);
  return text === null ? null : pbEscapeHtml(text);
}
"""
