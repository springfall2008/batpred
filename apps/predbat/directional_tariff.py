"""Explicit SaaS prices for one direction. The other side keeps its normal acquisition path."""

from datetime import datetime, timezone
import hashlib
import json
import math
import os

from http_sync import HttpError, HttpTimeout, http_post, run_async

CACHE_SECONDS = 30 * 60


class PriceUnavailable(ValueError):
    """No safe price for this direction in the current cycle."""


class RejectedTariff(Exception):
    """The agreement cannot authorise either cached prices or its fallback."""


class Outage(Exception):
    """The service did not answer. Current prices may still apply."""


def _price(value):
    """Zero and negative prices are meaningful. Null and non-finite prices are not."""
    if type(value) not in (int, float) or not math.isfinite(value):
        raise PriceUnavailable("Missing price")
    return value


def _request(direction, route):
    """Retry a failed read once. Never retry an explicit rejection or log a response body."""
    url = os.environ["SUPABASE_URL"].rstrip("/") + "/functions/v1/tariff-prices"
    reason = "Service unavailable"
    uncertain = False
    for timeout in (15, 5):
        try:
            response = http_post(
                url,
                headers={"x-tariff-key": route["price_key"]},
                json={"instance_id": route["instance_id"], "direction": direction, "revision": route["revision"]},
                timeout=timeout,
            )
        except HttpError as error:
            reason = "Timeout" if isinstance(error, HttpTimeout) else "Connection failed"
            continue
        if response.status_code in (401, 403, 409):
            raise RejectedTariff("Tariff changed or access denied")
        if response.ok:
            body = response.json()
            if not isinstance(body, dict) or body.get("revision") != route["revision"] or body.get("direction") != direction:
                raise RejectedTariff("Tariff identity mismatch")
            return body["slots"]
        if response.status_code not in (408, 500, 502, 503, 504):
            raise RejectedTariff("Price request rejected")
        # Private supplier discovery also returns 503 when the agreement changed.
        if response.status_code == 503 and route["supplier"] in ("edf", "eon"):
            uncertain = True
    if uncertain:
        raise RejectedTariff("Agreement could not be verified")
    raise Outage(reason)


def _prices(base, slots):
    """Validate all intervals on every use, including after a restart or midnight."""
    midnight = int(base.midnight_utc.timestamp())
    now = int(base.now_utc.timestamp())
    prices = {}
    last = None
    until = None
    for slot in slots:
        start, end = slot["start"], slot["end"]
        price = _price(slot["price"])
        if type(start) is not int or type(end) is not int or end <= start or (last is not None and last != start):
            raise PriceUnavailable("Incomplete prices")
        last = end
        if start <= now < end:
            until = end
        for minute in range(max(-1440, (start - midnight) // 60), min(4320, (end - midnight) // 60)):
            prices[minute] = price
    if not until or base.minutes_now not in prices:
        raise PriceUnavailable("Expired prices")
    return prices, until


def _remember(base, direction, entry=None):
    """One record per side. Storage is optional and never gets the price key."""
    cache = base.__dict__.setdefault("_tariff_cache", {})
    if entry is None and direction in cache:
        return cache[direction]
    if entry is not None:
        cache[direction] = entry
    storage = base.components.get_component("storage") if getattr(base, "components", None) else None
    if storage:
        try:
            if entry is None:
                return run_async(storage.load("directional_tariff", direction))
            expiry = None if entry.get("blocked") else datetime.fromtimestamp(entry["received"] + CACHE_SECONDS, timezone.utc)
            if not run_async(storage.save("directional_tariff", direction, entry, format="json", expiry=expiry)):
                base.log("Warn: Could not save " + direction + " price cache")
        except Exception:
            base.log("Warn: Could not access " + direction + " price cache")
    return entry


def publish_source(base, direction, source, state, prices, route=None, until=None, reason=None, received=None):
    """Report the selected prices before downstream session and manual adjustments."""
    if not base.args.get("tariff_directions") or getattr(base, "_compare_prices", None) is not None:
        return
    revision = (route or {}).get("revision")
    if route:
        # Invalidate plans on both entry to and recovery from fallback.
        previous = base.__dict__.setdefault("_tariff_sources", {})
        selected = (revision, source, state == "fallback")
        if previous.get(direction) != selected or state == "unavailable":
            base.plan_valid = False
        previous[direction] = selected
    attributes = {
        "friendly_name": "Predbat " + direction + " price source",
        "source": source,
        "observed": int(base.now_utc.timestamp()),
        "current": prices.get(base.minutes_now),
        "until": until,
        "revision": revision,
    }
    if reason:
        message = "Warn: {} prices {} ({})".format(direction, state, reason)
        base.log(message)
        base.record_status(message=message, had_errors=True)
        attributes["reason"] = reason
    if received is not None:
        attributes["received"] = received
    base.dashboard_item("sensor." + base.prefix + "_price_source_" + direction, state=state, attributes=attributes)


def publish_native(base, direction, source, rates, live, configured):
    """The default zero export table is not a configured tariff."""
    if live:
        publish_source(base, direction, source, "live", rates)
    elif configured and rates:
        publish_source(base, direction, "rates_" + direction, "fallback" if source else "fixed", rates)
    else:
        publish_source(base, direction, source, "unavailable", {})


def _live(base, direction, route, identity):
    """Share a snapshot inside Compare only. Normal cycles recheck the agreement."""
    memo = getattr(base, "_compare_prices", None)
    if memo is not None and identity in memo:
        rates, until = memo[identity]
        return rates.copy(), until
    slots = _request(direction, route)
    rates, until = _prices(base, slots)
    clean = [{key: slot[key] for key in ("start", "end", "price")} for slot in slots]
    _remember(base, direction, {"identity": identity, "received": int(base.now_utc.timestamp()), "slots": clean})
    if memo is not None:
        memo[identity] = rates.copy(), until
    return rates, until


def _recover(base, direction, route, identity, failure):
    """Prefer valid slots after transport loss. Never reuse rejected or incomplete data."""
    reason = str(failure) if isinstance(failure, (Outage, PriceUnavailable)) else "Malformed prices"
    entry = _remember(base, direction)
    now = int(base.now_utc.timestamp())
    if isinstance(entry, dict) and entry.get("identity") == identity:
        if entry.get("blocked"):
            raise PriceUnavailable("Agreement requires verification")
        received = entry.get("received")
        if isinstance(failure, Outage) and type(received) is int and 0 <= now - received < CACHE_SECONDS:
            try:
                rates, until = _prices(base, entry["slots"])
            except (ValueError, KeyError, TypeError, OverflowError):
                pass
            else:
                if base.minutes_now + 5 in rates:
                    publish_source(base, direction, route["supplier"], "cached", rates, route, until, reason, received)
                    return rates
        _remember(base, direction, {"received": now})
    if direction == "export" and route.get("fallback") is not None:
        rates = base.basic_rates([{"rate": _price(route["fallback"])}], "rates_export")
        publish_source(base, direction, "fixed", "fallback", rates, route, reason=reason)
        return rates
    raise PriceUnavailable(reason)


def directional_prices(base, direction):
    """Return None only for an unselected direction. Never implicitly use the other supplier."""
    routes = base.args.get("tariff_directions")
    if not routes or direction not in routes:
        return None
    route = routes[direction] if isinstance(routes[direction], dict) else {}
    source = route.get("supplier")
    try:
        if not base.args.get("user_id") or route.get("instance_id") != base.args["user_id"]:
            raise PriceUnavailable("Wrong home")
        if source == "fixed":
            rates = base.basic_rates([{"rate": _price(route["rate"])}], "rates_" + direction)
            publish_source(base, direction, source, "fixed", rates, route)
            return rates
        fields = [os.environ.get("SUPABASE_URL"), direction, route["instance_id"], source, route.get("revision"), route.get("price_key")]
        if not all(fields):
            raise PriceUnavailable("Missing price configuration")
        identity = hashlib.sha256(json.dumps(fields).encode()).hexdigest()
        try:
            rates, until = _live(base, direction, route, identity)
        except RejectedTariff as error:
            _remember(base, direction, {"identity": identity, "blocked": True})
            raise PriceUnavailable(str(error)) from None
        except (Outage, ValueError, HttpError, KeyError, TypeError, OverflowError) as error:
            return _recover(base, direction, route, identity, error)
    except (ValueError, KeyError, TypeError, OverflowError) as error:
        reason = str(error) if isinstance(error, PriceUnavailable) else "Invalid price configuration"
        publish_source(base, direction, source, "unavailable", {}, route, reason=reason)
        raise PriceUnavailable(reason) from None
    publish_source(base, direction, source, "live", rates, route, until)
    return rates
