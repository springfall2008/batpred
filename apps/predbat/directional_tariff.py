"""Explicit SaaS prices for one direction. The other side keeps its normal acquisition path."""

import math
import os

from http_sync import HttpError, http_post


def _price(value):
    """Zero and negative prices are meaningful. Null and non-finite prices are not."""
    if type(value) not in (int, float) or not math.isfinite(value):
        raise ValueError("Missing price")
    return value


def _prices(base, direction, route):
    """Accept only ordered, continuous, current intervals for this exact home and revision."""
    site = base.args.get("user_id")
    host = os.environ.get("SUPABASE_URL", "").rstrip("/")
    if not host or not site or route["instance_id"] != site:
        raise ValueError("Wrong home")
    response = http_post(
        host + "/functions/v1/tariff-prices",
        headers={"x-tariff-key": route["price_key"]},
        json={"instance_id": site, "direction": direction, "revision": route["revision"]},
        timeout=15,
    )
    if response.status_code in (403, 409):
        # A pending plan must not keep using a fallback from a removed
        # or replaced agreement after the new configuration has committed.
        raise PermissionError("The selected tariff has changed")
    if not response.ok:
        raise ValueError("Unavailable")
    data = response.json()
    if not isinstance(data, dict) or data.get("revision") != route["revision"] or data.get("direction") != direction:
        raise ValueError("Changed tariff")
    midnight = int(base.midnight_utc.timestamp())
    now = int(base.now_utc.timestamp())
    prices = {}
    last = None
    until = None
    for slot in data["slots"]:
        start, end = slot["start"], slot["end"]
        price = _price(slot["price"])
        if type(start) is not int or type(end) is not int or end <= start or (last is not None and last != start):
            raise ValueError("Incomplete prices")
        last = end
        if start <= now < end:
            until = end
        # Absolute times, including tomorrow's slots beyond minute 1439. Bound
        # open-ended single-rate contracts before expanding to minute prices.
        for minute in range(max(-1440, (start - midnight) // 60), min(4320, (end - midnight) // 60)):
            prices[minute] = price
    if not until or base.minutes_now not in prices:
        raise ValueError("Expired prices")
    return prices, until


def publish_source(base, direction, source, state, prices, route=None, until=None):
    """Report the selected base prices before downstream session and manual slot adjustments."""
    if not base.args.get("tariff_directions"):
        return
    attributes = {
        "friendly_name": "Predbat " + direction + " price source",
        "source": source,
        "observed": int(base.now_utc.timestamp()),
        "current": prices.get(base.minutes_now),
        "until": until,
        "revision": (route or {}).get("revision"),
    }
    base.dashboard_item("sensor." + base.prefix + "_price_source_" + direction, state=state, attributes=attributes)


def directional_prices(base, direction):
    """Return None only for an unselected direction. Never implicitly use the other supplier."""
    routes = base.args.get("tariff_directions")
    if not routes or direction not in routes:
        return None
    route = routes[direction]
    source = route["supplier"]
    if route["instance_id"] != base.args.get("user_id"):
        raise ValueError("Wrong home for tariff")
    if source == "fixed":
        rates = base.basic_rates([{"rate": _price(route["rate"])}], "rates_" + direction)
        publish_source(base, direction, source, "fixed", rates, route)
        return rates
    try:
        rates, until = _prices(base, direction, route)
    except PermissionError:
        publish_source(base, direction, source, "unavailable", {}, route)
        raise
    except (ValueError, HttpError, KeyError, TypeError, OverflowError):
        if direction == "export" and route.get("fallback") is not None:
            rates = base.basic_rates([{"rate": _price(route["fallback"])}], "rates_export")
            publish_source(base, direction, "fixed", "fallback", rates, route)
            return rates
        publish_source(base, direction, source, "unavailable", {}, route)
        raise ValueError("No current " + direction + " prices for the selected tariff") from None
    publish_source(base, direction, source, "live", rates, route, until)
    return rates
