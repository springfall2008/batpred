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
The prometheus_client-absent contract: when the availability flag is off every
metric factory hands out a no-op, a whole registry reads back as zeros through
to_dict(), and both /metrics endpoints answer 503 instead of failing. The flag
is flipped with patch.object, never by reloading the module - a reload would
re-register the real metric names and break every later test with a duplicate
timeseries error.
"""

from unittest.mock import patch

import predbat_metrics
from predbat_metrics import _NoOpMetric, _counter, _gauge, _histogram, metrics_handler, metrics_json_handler, PredbatMetrics
from tests.test_infra import run_async


def test_predbat_metrics_noop(my_predbat=None):
    """With the availability flag off, factories no-op, to_dict() reads zeros and both handlers 503."""
    print("**** test_predbat_metrics_noop ****")

    original_available = predbat_metrics.PROMETHEUS_AVAILABLE

    with patch.object(predbat_metrics, "PROMETHEUS_AVAILABLE", False):
        # The factories hand out no-ops instead of registering real metrics
        assert isinstance(_gauge("test_noop_gauge", "doc"), _NoOpMetric)
        assert isinstance(_counter("test_noop_counter", "doc"), _NoOpMetric)
        assert isinstance(_histogram("test_noop_histogram", "doc"), _NoOpMetric)

        # A whole registry built without prometheus_client reads back as zeros and empties
        registry = PredbatMetrics()
        registry.battery_soc_percent.set(55)  # must silently no-op, not raise
        registry.api_requests_total.labels(service="x").inc()  # chained no-op, must not raise
        data = registry.to_dict()
        assert data["battery_soc_percent"] == 0
        assert data["up"] == {}
        assert data["errors_total"] == {}
        assert data["api_services"] == {}
        assert data["currency_symbol"] == "£"
        assert data["currency_code"] is None

        # Both exposition endpoints answer 503 rather than failing
        response = run_async(metrics_handler(None))
        assert response.status == 503
        assert "prometheus_client not installed" in response.text
        json_response = run_async(metrics_json_handler(None))
        assert json_response.status == 503
        assert "prometheus_client not installed" in json_response.text

    # The flag is restored untouched for every later test
    assert predbat_metrics.PROMETHEUS_AVAILABLE == original_available

    print("✓ Test passed: prometheus-absent contract no-ops, zeros and 503s")
    return False
