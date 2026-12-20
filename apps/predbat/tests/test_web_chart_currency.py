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
Test that the Rates chart's per-series legend names (WebInterface.get_chart, web.py) use the
configured currency's minor unit rather than a hardcoded "p/kWh" - see issue #4153, where a
user configured for NZ dollars/cents saw "p/kWh" (pence) in the chart legend regardless.
"""

import re
from datetime import timedelta

from web import WebInterface
from ha import HAInterface


def _make_web(my_predbat):
    """
    Build a minimal WebInterface bound to my_predbat, bypassing ComponentBase.__init__ (which
    would stand up the real aiohttp app). currency_symbols/now_utc/minutes_now/etc are all
    read-only properties on ComponentBase that delegate to self.base, so nothing else needs
    setting here for get_chart() to run.
    """
    w = WebInterface.__new__(WebInterface)
    w.base = my_predbat
    w.log = my_predbat.log
    w.prefix = my_predbat.prefix
    return w


def test_rates_chart_series_names_use_currency_symbol(my_predbat):
    """
    Calls the real WebInterface.get_chart("Rates") and checks the rendered series names,
    rather than re-testing the formatting logic in isolation - a prior version of this test
    only duplicated the format string inline, so it would still pass even if web.py regressed
    back to a hardcoded "p/kWh" (Copilot review on PR #4288).

    get_chart() gates on soc_kw_best being populated (dashboard_values) and reads the Hourly/
    Today series from get_history_wrapper() - both are stubbed directly rather than trying to
    reproduce realistic HA history formatting, since only the currency-dependent series *names*
    are under test here, not the underlying rate data.
    """
    print("**** test_rates_chart_series_names_use_currency_symbol ****")

    original_currency_symbols = my_predbat.currency_symbols
    original_dashboard_values = getattr(my_predbat, "dashboard_values", None)

    try:
        w = _make_web(my_predbat)
        my_predbat.dashboard_values = {
            my_predbat.prefix + ".soc_kw_best": {"attributes": {"results": {"2026-01-01T00:00:00+00:00": 5.0}}},
            my_predbat.prefix + ".rates": {"attributes": {"results": {"2026-01-01T00:00:00+00:00": 10.0}}},
        }
        fake_history = [
            [
                {"state": 10.5, "last_updated": "2026-01-01T00:00:00+00:00"},
                {"state": 12.3, "last_updated": "2026-01-01T00:30:00+00:00"},
            ]
        ]
        w.get_history_wrapper = lambda *a, **kw: fake_history

        for currency_symbols, expected_minor in [("£p", "p"), ("$c", "c"), ("€c", "c")]:
            my_predbat.currency_symbols = currency_symbols

            result = w.get_chart("Rates")
            series_names = re.findall(r"name: '([^']*)'", result)

            expected_hourly = "Hourly {}/kWh".format(expected_minor)
            expected_today = "Today {}/kWh".format(expected_minor)

            assert expected_hourly in series_names, f"Expected series '{expected_hourly}' in {series_names} for currency_symbols={currency_symbols}"
            assert expected_today in series_names, f"Expected series '{expected_today}' in {series_names} for currency_symbols={currency_symbols}"
            if expected_minor != "p":
                assert not any("p/kWh" in name for name in series_names), f"Series names should not be hardcoded to pence for currency_symbols={currency_symbols}, got {series_names}"

        print("✓ Rates chart series names correctly follow currency_symbols[1] (£p, $c, €c all verified against the real get_chart() output)")
        print("✓ Test passed")
        return False
    finally:
        my_predbat.currency_symbols = original_currency_symbols
        if original_dashboard_values is None:
            if hasattr(my_predbat, "dashboard_values"):
                del my_predbat.dashboard_values
        else:
            my_predbat.dashboard_values = original_dashboard_values


def test_pv_chart_forecast_history_is_uncalibrated(my_predbat):
    """
    The PV chart's "Forecast History" series must plot the uncalibrated forecast sensor.

    It used to plot the h0 sensor's state, which is the calibrated forecast while calibration is on,
    so "Forecast History" and "Forecast History CL" drew the same line. The two sensors are served
    different values here - 3.0 kW uncalibrated, 1.5 kW calibrated (h0's state and nowCL) - so each
    series says outright which sensor it came from.

    render_chart is captured rather than the rendered HTML parsed: what is under test is which
    history get_chart() hands each series, not how the chart library formats it.
    """
    print("**** test_pv_chart_forecast_history_is_uncalibrated ****")

    original_dashboard_values = getattr(my_predbat, "dashboard_values", None)

    try:
        w = _make_web(my_predbat)
        stamp = (my_predbat.midnight_utc + timedelta(hours=1)).isoformat()
        # get_chart() returns before drawing anything unless soc_kw_best has results
        my_predbat.dashboard_values = {my_predbat.prefix + ".soc_kw_best": {"attributes": {"results": {stamp: 5.0}}}}
        uncalibrated_entity = "sensor." + my_predbat.prefix + "_pv_forecast_h0_uncalibrated"
        h0_entity = "sensor." + my_predbat.prefix + "_pv_forecast_h0"
        histories = {
            uncalibrated_entity: [[{"last_updated": stamp, "state": "3.0", "attributes": {}}]],
            h0_entity: [[{"last_updated": stamp, "state": "1.5", "attributes": {"now": 3.0, "nowCL": 1.5}}]],
        }
        w.get_history_wrapper = lambda entity_id, *a, **kw: histories.get(entity_id, [])

        captured = {}

        def capture(series_data, *args, **kwargs):
            """Record each series' data by name instead of rendering it."""
            captured.update({series["name"]: series["data"] for series in series_data})
            return ""

        w.render_chart = capture
        w.get_chart("PV")

        forecast = list(captured.get("Forecast History", {}).values())
        forecast_cl = list(captured.get("Forecast History CL", {}).values())
        assert forecast and all(abs(value - 3.0) < 0.001 for value in forecast), f"Forecast History should plot {uncalibrated_entity} (3.0 kW), got {forecast}"
        assert forecast_cl and all(abs(value - 1.5) < 0.001 for value in forecast_cl), f"Forecast History CL should plot h0's nowCL (1.5 kW), got {forecast_cl}"

        print("✓ PV chart plots the uncalibrated sensor as Forecast History and h0's nowCL as Forecast History CL")
        print("✓ Test passed")
        return False
    finally:
        if original_dashboard_values is None:
            if hasattr(my_predbat, "dashboard_values"):
                del my_predbat.dashboard_values
        else:
            my_predbat.dashboard_values = original_dashboard_values


def test_currency_code(my_predbat):
    """
    The ISO currency code the web UI formats money with: apps.yaml currency_code wins, then Home
    Assistant's own currency, and anything that is not a three-letter code is ignored so the UI keeps
    the plain symbols. The modern cost chart carries it, and Home Assistant's /api/config is read once.
    """
    print("**** test_currency_code ****")

    original_code = my_predbat.args.get("currency_code")
    ha_currency = {"value": None}
    my_predbat.ha_interface.get_currency = lambda: ha_currency["value"]
    failed = False
    try:
        my_predbat.args.pop("currency_code", None)
        if my_predbat.get_currency_code() is not None:
            print("ERROR: expected no currency code when neither apps.yaml nor Home Assistant sets one")
            failed = True

        ha_currency["value"] = "EUR"
        if my_predbat.get_currency_code() != "EUR":
            print("ERROR: expected Home Assistant's currency EUR, got {}".format(my_predbat.get_currency_code()))
            failed = True

        my_predbat.args["currency_code"] = " sek "
        if my_predbat.get_currency_code() != "SEK":
            print("ERROR: expected apps.yaml currency_code to win as SEK, got {}".format(my_predbat.get_currency_code()))
            failed = True

        my_predbat.args["currency_code"] = "pounds"
        ha_currency["value"] = "EUR"
        original_log = my_predbat.log
        logged = []
        my_predbat.log = logged.append
        try:
            first = my_predbat.get_currency_code()
            my_predbat.get_currency_code()
        finally:
            my_predbat.log = original_log
        if first != "EUR":
            print("ERROR: expected an invalid currency_code to fall back to Home Assistant's EUR, got {}".format(first))
            failed = True
        warnings = [line for line in logged if "currency_code pounds" in line and "ignoring it" in line]
        if len(warnings) != 1:
            print("ERROR: expected one warning for an invalid currency_code over two plan cycles, got {}".format(logged))
            failed = True

        ha_currency["value"] = None
        if my_predbat.get_currency_code() is not None:
            print("ERROR: expected an invalid currency_code with no Home Assistant currency to give none, got {}".format(my_predbat.get_currency_code()))
            failed = True

        my_predbat.args["currency_code"] = "GBP"
        my_predbat.get_currency_code()
        data = _make_web(my_predbat).get_cost_chart_data()
        if data.get("currency_code") != "GBP":
            print("ERROR: expected the cost chart to carry currency_code GBP, got {}".format(data.get("currency_code")))
            failed = True

        # Web handlers read the code the plan cycle saved and never call Home Assistant, which can block
        my_predbat.args.pop("currency_code", None)

        def blocking_get_currency():
            raise AssertionError("web handler called Home Assistant")

        my_predbat.ha_interface.get_currency = blocking_get_currency
        if _make_web(my_predbat).currency_code != "GBP":
            print("ERROR: expected the web interface to read the saved currency code without calling Home Assistant")
            failed = True
    finally:
        if original_code is None:
            my_predbat.args.pop("currency_code", None)
        else:
            my_predbat.args["currency_code"] = original_code
        del my_predbat.ha_interface.get_currency
        my_predbat.get_currency_code()

    # HAInterface.get_currency reads /api/config once and survives a failed read
    ha = HAInterface.__new__(HAInterface)
    ha.ha_key = "key"
    ha.currency = None
    ha.currency_read = False
    ha.currency_retry_after = None
    ha.log = my_predbat.log
    calls = []

    def api_call(path, **kwargs):
        calls.append(path)
        return {"currency": "NOK", "state": "RUNNING"}

    ha.api_call = api_call
    if ha.get_currency() != "NOK" or ha.get_currency() != "NOK" or calls != ["/api/config"]:
        print("ERROR: expected Home Assistant's currency NOK read once, got calls {}".format(calls))
        failed = True

    def api_call_fails(path, **kwargs):
        raise ValueError("boom")

    ha.currency = None
    ha.currency_read = False
    ha.api_call = api_call_fails
    if ha.get_currency() is not None:
        print("ERROR: expected no currency when /api/config fails")
        failed = True

    # A failed read (api_call returns None when Home Assistant is down) is retried once the back-off passes
    ha.api_call = lambda path, **kwargs: None
    ha.currency_retry_after = None
    ha.get_currency()
    ha.api_call = api_call
    if ha.get_currency() is not None:
        print("ERROR: expected no retry inside the back-off window")
        failed = True
    ha.currency_retry_after = 0
    if ha.get_currency() != "NOK":
        print("ERROR: expected Home Assistant's currency NOK once the read is retried")
        failed = True

    return failed
