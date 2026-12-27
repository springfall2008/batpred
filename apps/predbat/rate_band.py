# -----------------------------------------------------------------------------
# Predbat Home Battery System
# Copyright Trefor Southwell 2026 - All Rights Reserved
# This application maybe used for personal use only and not for commercial use
# -----------------------------------------------------------------------------
# fmt: off
# pylint: disable=consider-using-f-string
# pylint: disable=line-too-long
"""Price ranges (a low and a high price) that a rate source gives alongside its prices.

A rate source may forecast a range around each price: AgilePredict gives agile_low / agile_high next to
agile_pred, and a rate sensor's slots may carry low / high keys next to their price. Each source builds a
RateBand for its minutes. Each minute's range is held with the price the source gave for that minute.

The rates then go through replication, the forecast fill, dispatch slots, saving sessions and overrides.
reconcile() keeps a minute's range only where the final rate is still the price the range came with, so
none of those steps needs to know about ranges, and a range never sits on a price it was not given for.

A provider does not publish what coverage its range has and Predbat cannot check it, so a range is the
provider's own low and high forecast, not a percentile.
"""

from utils import minute_data

# Slot keys holding a slot's low and high price, next to its price and in the same units
RATE_BAND_LOW_KEY = "low"
RATE_BAND_HIGH_KEY = "high"

# A final rate this close to the price a range came with is taken as that price
RATE_BAND_MATCH_TOLERANCE = 1e-6

# The replicated tag rate_replicate gives a minute filled from the forecast, which is where a forecast's range applies
RATE_BAND_FORECAST_TAG = "future"


def _band_slots(slots, band_key, rate_key):
    """
    Copy the slots with rate_key set to the slot's band_key value, so the band turns into minutes exactly as
    the price does. A slot without a usable band_key value keeps its own price.

    :param slots: list of rate slots
    :param band_key: RATE_BAND_LOW_KEY or RATE_BAND_HIGH_KEY
    :param rate_key: the slot's price key
    """
    result = []
    for slot in slots:
        if isinstance(slot, dict) and rate_key in slot:
            value = slot.get(band_key, None)
            if value is not None and not isinstance(value, bool):
                try:
                    slot = dict(slot)
                    slot[rate_key] = float(value)
                except (TypeError, ValueError):
                    pass
        result.append(slot)
    return result


class RateBand:
    """
    The low and high price of each minute that a rate source gave a range for, held with the price it gave
    for that minute: minute -> (price, low, high).
    """

    __slots__ = ("points",)

    def __init__(self, points=None):
        """Hold minute -> (price, low, high)."""
        self.points = points if points is not None else {}

    def __len__(self):
        """The number of minutes with a range."""
        return len(self.points)

    @classmethod
    def from_minutes(cls, prices, low, high):
        """
        Build a band from per-minute prices and their per-minute low and high

        A minute missing from low or high takes its price for that end. A minute whose low and high are both
        its price has no range and is left out.

        :param prices: minute -> price, as the source gave it
        :param low: minute -> low price
        :param high: minute -> high price
        """
        points = {}
        for minute, price in prices.items():
            price_low = low.get(minute, price)
            price_high = high.get(minute, price)
            if price_low == price and price_high == price:
                continue
            points[minute] = (price, min(price_low, price_high), max(price_low, price_high))
        return cls(points)

    @classmethod
    def from_slots(cls, slots, days, midnight_utc, rate_key, from_key, to_key, scale, low_key=RATE_BAND_LOW_KEY, high_key=RATE_BAND_HIGH_KEY):
        """
        Build a band from rate slots carrying low_key / high_key next to their price

        The low and high prices go through minute_data with the same keys and scale as the price, so they
        line up with the rates read from the same slots minute for minute.

        :return: the band, empty when no slot carries a range
        """
        if not any(isinstance(slot, dict) and (low_key in slot or high_key in slot) for slot in slots or []):
            return cls()
        prices, _ = minute_data(slots, days, midnight_utc, rate_key, from_key, backwards=False, to_key=to_key, scale=scale)
        low, _ = minute_data(_band_slots(slots, low_key, rate_key), days, midnight_utc, rate_key, from_key, backwards=False, to_key=to_key, scale=scale)
        high, _ = minute_data(_band_slots(slots, high_key, rate_key), days, midnight_utc, rate_key, from_key, backwards=False, to_key=to_key, scale=scale)
        return cls.from_minutes(prices, low, high)

    def merge(self, other):
        """
        Add the minutes of other that this band has no range for, so the first source to give a minute's
        price also gives its range, as with the rates themselves

        :return: self
        """
        for minute, point in other.points.items():
            self.points.setdefault(minute, point)
        return self

    def without(self, minutes):
        """
        Return a copy of this band without the given minutes: the minutes another source's price takes
        precedence over this one's

        :param minutes: a collection of minutes supporting 'in'
        """
        return RateBand({minute: point for minute, point in self.points.items() if minute not in minutes})

    def reconcile(self, rates, replicated=None):
        """
        Return the range of each minute whose final rate is still the price its range came with

        A minute whose rate was replaced (copied from another day, a dispatch slot, a saving session, an
        override) no longer has the price the range was forecast around, so it has no range. A minute that
        fetch tagged as replaced by anything but the forecast fill has no range either, even when the new
        price happens to equal the old one.

        :param rates: the final minute -> rate
        :param replicated: minute -> how fetch filled or replaced that minute's rate (rate_import_replicated /
            rate_export_replicated); a minute the source priced itself has no entry
        :return: minute -> (low, high)
        """
        if replicated is None:
            replicated = {}
        result = {}
        for minute, (price, price_low, price_high) in self.points.items():
            if replicated.get(minute, RATE_BAND_FORECAST_TAG) != RATE_BAND_FORECAST_TAG:
                continue
            rate = rates.get(minute, None)
            if rate is not None and abs(rate - price) < RATE_BAND_MATCH_TOLERANCE:
                result[minute] = (price_low, price_high)
        return result
