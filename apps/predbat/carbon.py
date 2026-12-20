# -----------------------------------------------------------------------------
# Predbat Home Battery System
# Copyright Trefor Southwell 2026 - All Rights Reserved
# This application maybe used for personal use only and not for commercial use
# -----------------------------------------------------------------------------
# UK Carbon Intensity library
# -----------------------------------------------------------------------------

# https://api.carbonintensity.org.uk/regional/intensity/{date}}/fw48h/postcode/{postcode}

"""
{"data":{"regionid":11,"dnoregion":"WPD South West","shortname":"South West England","postcode":"BS16","data":[{"from":"2025-10-22T23:30Z","to":"2025-10-23T00:00Z","intensity":{"forecast":162,"index":"moderate"},"generationmix":[{"fuel":"biomass","perc":0.4},{"fuel":"coal","perc":0},{"fuel":"imports","perc":44.2},{"fuel":"gas","perc":32.9},{"fuel":"nuclear","perc":1},{"fuel":"other","perc":0},{"fuel":"hydro","perc":0.1},{"fuel":"solar","perc":0},{"fuel":"wind","perc":21.3}]},{"from":"2025-10-23T00:00Z","to":"2025-10-23T00:30Z","intensity":{"forecast":164,"index":"moderate"},"generationmix":[{"fuel":"biomass","perc":0.2},{"fuel":"coal","perc":0},{"fuel":"imports","perc":44.1},{"fuel":"gas","perc":33.5},{"fuel":"nuclear","perc":0.9},{"fuel":"other","perc":0},{"fuel":"hydro","perc":0.1},{"fuel":"solar","perc":0},{"fuel":"wind","perc":21.2}]},{"from":"2025-10-23T00:30Z","to":"2025-10-23T01:00Z","intensity":{"forecast":165,"index":"moderate"},"generationmix":[{"fuel":"biomass","perc":0},{"fuel":"coal","perc":0},{"fuel":"imports","perc":43.5},{"fuel":"gas","perc":33.8},{"fuel":"nuclear","perc":0.8},{"fuel":"other","perc":0},{"fuel":"hydro","perc":0.1},{"fuel":"solar","perc":0},{"fuel":"wind","perc":21.7}]},{"from":"2025-10-23T01:00Z","to":"2025-10-23T01:30Z","intensity":{"forecast":161,"index":"moderate"},"generationmix":[{"fuel":"biomass","perc":0.1},{"fuel":"coal","perc":0},{"fuel":"imports","perc":42.5},{"fuel":"gas","perc":32.9},{"fuel":"nuclear","perc":1},{"fuel":"other","perc":0},{"fuel":"hydro","perc":0.1},{"fuel":"solar","perc":0},{"fuel":"wind","perc":23.5}]},{"from":"2025-10-23T01:30Z","to":"2025-10-23T02:00Z","intensity":{"forecast":157,"index":"moderate"},"generationmix":[{"fuel":"biomass","perc":0.1},{"fuel":"coal","perc":0},{"fuel":"imports","perc":40.8},{"fuel":"gas","perc":32.2},{"fuel":"nuclear","perc":1.1},{"fuel":"other","perc":0},{"fuel":"hydro","perc":0.1},{"fuel":"solar","perc":0},{"fuel":"wind","perc":25.7}]},{"from":"2025-10-23T02:00Z","to":"2025-10-23T02:30Z","intensity":{"forecast":143,"index":"moderate"},"generationmix":[{"fuel":"biomass","perc":1},{"fuel":"coal","perc":0},{"fuel":"imports","perc":35.6},{"fuel":"gas","perc":30.3},{"fuel":"nuclear","perc":1.2},{"fuel":"other","perc":0},{"fuel":"hydro","perc":0.1},{"fuel":"solar","perc":0},{"fuel":"wind","perc":31.8}]},{"from":"2025-10-23T02:30Z","to":"2025-10-23T03:00Z","intensity":{"forecast":134,"index":"moderate"},"generationmix":[{"fuel":"biomass","perc":0.3},{"fuel":"coal","perc":0},{"fuel":"imports","perc":39.4},{"fuel":"gas","perc":26.9},{"fuel":"nuclear","perc":1.1},{"fuel":"other","perc":0},{"fuel":"hydro","perc":0.1},{"fuel":"solar","perc":0},{"fuel":"wind","perc":32.2}]},{"from":"2025-10-23T03:00Z","to":"2025-10-23T03:30Z","intensity":{"forecast":137,"index":"moderate"},"generationmix":[{"fuel":"biomass","perc":0.3},{"fuel":"coal","perc":0},{"fuel":"imports","perc":39.3},{"fuel":"gas","perc":27.6},{"fuel":"nuclear","perc":1.1},{"fuel":"other","perc":0},{"fuel":"hydro","perc":0.1},{"fuel":"solar","perc":0},{"fuel":"wind","perc":31.7}]},{"from":"2025-10-23T03:30Z","to":"2025-10-23T04:00Z","intensity":{"forecast":143,"index":"moderate"},"generationmix":[{"fuel":"biomass","perc":0.5},{"fuel":"coal","perc":0},{"fuel":"imports","perc":37.8},{"fuel":"gas","perc":29.2},{"fuel":"nuclear","perc":1.1},{"fuel":"other","perc":0},{"fuel":"hydro","perc":0.1},{"fuel":"solar","perc":0},{"fuel":"wind","perc":31.4}]},{"from":"2025-10-23T04:00Z","to":"2025-10-23T04:30Z","intensity":{"forecast":137,"index":"moderate"},"generationmix":[{"fuel":"biomass","perc":0.5},{"fuel":"coal","perc":0},{"fuel":"imports","perc":36.9},{"fuel":"gas","perc":28},{"fuel":"nuclear","perc":1},{"fuel":"other","perc":0},
"""

TIME_FORMAT_CARBON = "%Y-%m-%dT%H:%MZ"

from datetime import datetime, timezone, timedelta
from utils import strptime_aware
import asyncio
import sys
import aiohttp
from const import TIME_FORMAT_HA, CARBON_FETCH_SHORT_HOURS, CARBON_UNHEALTHY_AFTER_SECONDS, CARBON_RETRY_MAX_POLLS
from component_base import ComponentBase
from mock_base import MockBase as SharedMockBase
from predbat_metrics import record_api_call


class CarbonAPI(ComponentBase):
    """Carbon intensity client."""

    def initialize(self, postcode, automatic):
        """Initialise the CarbonAPI component"""
        self.postcode = postcode
        self.automatic = automatic
        self.last_fetch_error = None
        self.failing_since = None
        self.failure_streak = 0
        self.polls_to_skip = 0
        self.published_slot = None
        self.failures_total = 0
        self.last_updated_timestamp = None
        self.carbon_data_points = []

    async def fetch_carbon_data(self):
        """
        Fetch the latest carbon data, update only if data is at least 4 hours old
        """
        last_updated = self.last_updated_timestamp
        if last_updated is not None and datetime.now(timezone.utc) - last_updated < timedelta(hours=4) and any(strptime_aware(point["to"], TIME_FORMAT_HA) > datetime.now(timezone.utc) for point in self.carbon_data_points):
            self.update_success_timestamp()
            return True

        self.log("Carbon API: Fetching latest carbon data for postcode {}".format(self.postcode))

        # The API takes an ISO8601 YYYY-MM-DDThh:mmZ datetime and returns the 48 hours following it,
        # which is the entire forecast horizon it publishes, so one request from now covers everything
        # available. It has to be built in UTC - a local date is a day out between midnight and 01:00
        # under BST. Asking from a date further ahead than the horizon just returns an empty body.
        # Asked from the start of the current half-hour, so the slot covering now is included however the API rounds.
        date_from = self.current_slot(datetime.now(timezone.utc)).strftime(TIME_FORMAT_CARBON)
        postcode = self.postcode

        # Shorten postcode, remove anything after the space as we just need the stem
        if " " in postcode:
            postcode = postcode.split(" ")[0]

        collected_data = []
        # Kept local until the fetch ends: health_message() reads last_fetch_error from Predbat's thread, and a failure
        # streak must not show no error while the next attempt is in flight
        fetch_error = None

        url = f"https://api.carbonintensity.org.uk/regional/intensity/{date_from}/fw48h/postcode/{postcode}"
        timeout = aiohttp.ClientTimeout(total=30, connect=10, sock_read=20)
        try:
            async with self.http_session(timeout=timeout) as session:
                async with session.get(url) as response:
                    if response.status == 200:
                        try:
                            data = await response.json()
                            if data:
                                data_points = data.get("data", {}).get("data", [])
                                if data_points:
                                    for point in data_points:
                                        try:
                                            # Use TIME_FORMAT_CARBON to parse time strings; a malformed point (null intensity, not a dict) is skipped below
                                            intensity = point.get("intensity", {}).get("forecast", None)
                                            from_time = datetime.strptime(point.get("from", None), TIME_FORMAT_CARBON).replace(tzinfo=timezone.utc)
                                            to_time = datetime.strptime(point.get("to", None), TIME_FORMAT_CARBON).replace(tzinfo=timezone.utc)
                                        except Exception:
                                            from_time = None
                                            to_time = None
                                            intensity = None
                                        if from_time and to_time and to_time > from_time and isinstance(intensity, (int, float)) and not isinstance(intensity, bool) and 0 <= intensity < float("inf"):
                                            # Store using string of TIME_FORMAT_HA
                                            collected_data.append({"from": from_time.strftime(TIME_FORMAT_HA), "to": to_time.strftime(TIME_FORMAT_HA), "intensity": intensity})
                                        else:
                                            self.log("Warn: Carbon API: Skipping invalid carbon forecast point {}".format(point))
                                else:
                                    self.log("Warn: Carbon API: No data points found in response for postcode {} and date {}".format(postcode, date_from))
                            else:  # Carbon API returns 200 but no data if the postcode or date can't be found
                                self.log("Error: Carbon API: No carbon data returned for postcode {} and date {}".format(postcode, date_from))
                        except (asyncio.TimeoutError, aiohttp.ClientConnectionError, aiohttp.ClientPayloadError):
                            # A body that stalls or drops is a connection failure; a non-JSON body (ContentTypeError) falls through as a decode error
                            raise
                        except Exception as e:
                            collected_data = []
                            fetch_error = f"{type(e).__name__}: {e!r}"
                            self.log(f"Warn: Carbon API: Failed to parse JSON response: {fetch_error}")
                            record_api_call("carbon", False, "decode_error")
                    else:
                        fetch_error = f"HTTP {response.status}"
                        self.log(f"Warn: Carbon API: Failed to fetch data, API status code {response.status}")
                        record_api_call("carbon", False, "server_error")
        except Exception as e:
            fetch_error = f"{type(e).__name__}: {e!r}"
            self.log(f"Warn: Carbon API: Request failed: {fetch_error}; total timeout={timeout.total}s, connect={timeout.connect}s, read={timeout.sock_read}s; URL={url}")
            record_api_call("carbon", False, "connection_error")
        if collected_data:
            # failing_since first: health_message() reads the error before the start time, so it never pairs a start with no error
            self.failing_since = None
            self.last_fetch_error = None
            self.failure_streak = 0
            self.polls_to_skip = 0
            record_api_call("carbon")
            self.update_success_timestamp()
            self.last_updated_timestamp = self.last_updated_time()
            self.carbon_data_points = collected_data
            self.publish_carbon_data()
            self.log("Carbon API: Successfully fetched {} data points".format(len(collected_data)))
            # Warn here, once per fetch, when the API itself published short - the plan's per-cycle replication
            # can't tell that apart from the forecast simply ageing between polls
            last_to = max(strptime_aware(point["to"], TIME_FORMAT_HA) for point in collected_data)
            hours_ahead = (last_to - datetime.now(timezone.utc)).total_seconds() / 3600.0
            if hours_ahead < CARBON_FETCH_SHORT_HOURS:
                self.log("Warn: Carbon API: Forecast for postcode {} only reaches {:.1f} hours ahead, short of the 48 hours the API normally publishes - the rest of the plan will repeat the previous day".format(postcode, hours_ahead))

            return True
        if fetch_error is None:
            record_api_call("carbon", False, "decode_error")
        self.failures_total += 1
        self.last_fetch_error = fetch_error or "No usable forecast returned (see Carbon API log)"
        if self.failing_since is None:
            self.failing_since = datetime.now(timezone.utc)
        # Back off while the API keeps failing (#6857): retry after 15, 30, 60, then every 120 minutes, until a success resets it
        # Capped where the gap stops growing (2 ** 3 = CARBON_RETRY_MAX_POLLS), so a months-long outage doesn't grow it for ever
        self.failure_streak = min(self.failure_streak + 1, CARBON_RETRY_MAX_POLLS.bit_length())
        self.polls_to_skip = min(2 ** (self.failure_streak - 1), CARBON_RETRY_MAX_POLLS) - 1
        self.log("Warn: Carbon API: Refresh failed; retaining previous forecast from {}, next attempt in {} minutes".format(self.last_updated_timestamp, (self.polls_to_skip + 1) * 15))
        return False

    def has_current_forecast(self):
        """Return True when a held forecast point covers the current time."""
        now = datetime.now(timezone.utc)
        return any(strptime_aware(point["from"], TIME_FORMAT_HA) <= now < strptime_aware(point["to"], TIME_FORMAT_HA) for point in self.carbon_data_points)

    @staticmethod
    def refresh_failing_too_long(failing_since):
        """
        Return True when refreshes have failed continuously for CARBON_UNHEALTHY_AFTER_SECONDS since failing_since.

        Callers pass one read of self.failing_since: is_alive() and health_message() run on Predbat's thread while a
        successful fetch clears it on this component's, so reading it twice could see a start time and then None.
        """
        return failing_since is not None and (datetime.now(timezone.utc) - failing_since).total_seconds() >= CARBON_UNHEALTHY_AFTER_SECONDS

    def is_alive(self):
        """
        Healthy while a current forecast is held, so a short API outage only shows in the log and refresh_error.

        Unhealthy once the held forecast no longer covers now, or refreshes have failed for an hour.
        """
        return self.api_started and self.has_current_forecast() and not self.refresh_failing_too_long(self.failing_since)

    def health_message(self):
        """Explain a long-running refresh failure or a missing current forecast in the run status."""
        # One read of each, the error first: fetch_carbon_data() on the component's thread sets the error before a streak's
        # start time and clears the start time before the error, so a start time read here always has its error
        last_fetch_error = self.last_fetch_error
        failing_since = self.failing_since
        if self.refresh_failing_too_long(failing_since):
            # A fixed start time rather than a running duration, so the status text (and its notification) only changes when the error does
            return "Refresh failing since {}: {}".format(failing_since.astimezone(self.local_tz).strftime("%a %H:%M"), last_fetch_error)
        if not self.has_current_forecast():
            return last_fetch_error or "No current carbon forecast"
        return None

    @staticmethod
    def current_slot(now_utc):
        """Return the start of the half-hour forecast slot holding now_utc."""
        return now_utc.replace(minute=now_utc.minute - now_utc.minute % 30, second=0, microsecond=0)

    def publish_carbon_data(self):
        """
        Publish the latest carbon data to the system
        """
        value_now = "unknown"
        now_utc = datetime.now(timezone.utc)
        self.published_slot = self.current_slot(now_utc)
        for point in self.carbon_data_points:
            from_time = strptime_aware(point["from"], TIME_FORMAT_HA)
            to_time = strptime_aware(point["to"], TIME_FORMAT_HA)
            if now_utc >= from_time and now_utc < to_time:
                value_now = point["intensity"]

        forecast = self.carbon_data_points if any(strptime_aware(point["to"], TIME_FORMAT_HA) > now_utc for point in self.carbon_data_points) else []
        self.dashboard_item(
            "sensor." + self.prefix + "_carbon_intensity",
            state=value_now,
            app="carbon",
            attributes={"unit_of_measurement": "gCO2/kWh", "friendly_name": "Carbon Intensity", "forecast": forecast, "last_updated": self.last_updated_timestamp.isoformat() if self.last_updated_timestamp else None, "refresh_error": self.last_fetch_error},
        )

    def build_discovery(self):
        """
        Describe the carbon intensity forecast service for the discovery catalogue.

        One forecasts record of kind "carbon" for the postcode district fetch_carbon_data() queries (the
        stem before the space - the Carbon Intensity API's regional lookup), covering the 48 hours the API
        publishes from now at its 30-minute resolution. Its binding is the intensity sensor
        automatic_config() wires to carbon_intensity, once Home Assistant has seen it. The postcode
        district is published readable, as identifiers and location are.

        Returns None without a postcode, since there is then nothing to query.
        """
        if not self.postcode:
            return None
        district = str(self.postcode).split(" ")[0]
        record = {
            "device_id": "carbon:{}".format(district),
            "kind": "carbon",
            "info": {"vendor": "Carbon Intensity API", "postcode_district": district},
            "coverage": {"horizon_hours": 48, "resolution_minutes": 30},
        }
        entities = self.discovery_entities({"carbon_intensity": {"entity_id": "sensor." + self.prefix + "_carbon_intensity", "domain": "sensor", "access": "r", "unit": "gCO2/kWh"}})
        if entities:
            record["entities"] = entities
        return {"automatic": self.automatic, "forecasts": [record]}

    async def automatic_config(self):
        """
        Automatic configuration based on carbon data
        """
        self.set_arg("carbon_intensity", "sensor." + self.prefix + "_carbon_intensity")

    async def run(self, seconds, first):
        """
        Main run loop
        """
        success = True
        poll = first or (seconds % (15 * 60) == 0)  # Existing startup backoff, then a 15 minute poll
        if poll and not first and self.polls_to_skip > 0:
            # Backing off after failed refreshes, so this poll is skipped
            self.polls_to_skip -= 1
            poll = False
        if poll:
            success = await self.fetch_carbon_data()
            if not success:
                # A successful fetch has already published; a failed one publishes its refresh_error
                self.publish_carbon_data()
        elif self.published_slot != self.current_slot(datetime.now(timezone.utc)) or self.get_state_wrapper("sensor." + self.prefix + "_carbon_intensity") is None:
            # The current value only changes at a half-hour boundary, so don't rewrite the whole forecast every minute,
            # but do republish a sensor Home Assistant has lost: it doesn't keep these states over a restart (#6756)
            self.publish_carbon_data()
        if self.is_alive():
            # Liveness follows is_alive(), so the registry's 60-minute heartbeat check doesn't end the grace period early
            self.update_success_timestamp()

        if first and self.automatic:
            await self.automatic_config()

        # Filed every cycle, after any fetch and publish. refresh_discovery() owns the compare/retry/guard
        # loop and never raises.
        self.refresh_discovery()

        # A failed refresh is reported through is_alive() / health_message() as a component error, as solcast does,
        # rather than by failing the run: that would set had_errors and hide the component error for the cycle, and a
        # failed first fetch would hold Predbat's startup in wait_api_started()
        return True


class MockBase(SharedMockBase):  # pragma: no cover
    """Mock base for the Carbon command-line harness, with its own cache root."""

    def __init__(self):
        """Initialise the shared mock with the Carbon cache root."""
        super().__init__(config_root="./temp_carbon")

    def dashboard_item(self, entity_id, state=None, attributes=None, app=None):
        """Publish an entity, summarising the forecast rather than dumping every half hour slot."""
        if attributes and "forecast" in attributes:
            attributes = dict(attributes)
            attributes["forecast"] = "... {} points".format(len(attributes["forecast"]))
        super().dashboard_item(entity_id, state=state, attributes=attributes, app=app)


async def test_carbon_api(postcode, show_slots=False):  # pragma: no cover
    """
    Test the Carbon Intensity API against a real postcode and run one fetch cycle.

    Reports how far ahead the forecast actually reaches, which is the thing most likely to be
    wrong - the API publishes at most 48 hours and often far less when the upstream forecast is
    late, and the shortfall is otherwise invisible until the plan silently scores the uncovered
    minutes as zero carbon.
    """
    print(f"Testing Carbon Intensity API for postcode {postcode}")

    mock_base = MockBase()

    carbon_api = CarbonAPI(mock_base, postcode=postcode, automatic=True)
    await carbon_api.run(0, True)

    points = carbon_api.carbon_data_points
    print("\nCollected {} data point(s), failures {}".format(len(points), carbon_api.failures_total))

    if not points:
        print("ERROR: No carbon data returned - check the postcode is a real UK one, and that the API is up")
        await carbon_api.final()
        return 1

    now_utc = datetime.now(timezone.utc)
    first_from = strptime_aware(points[0]["from"], TIME_FORMAT_HA)
    last_to = strptime_aware(points[-1]["to"], TIME_FORMAT_HA)
    hours_ahead = (last_to - now_utc).total_seconds() / 3600.0

    print("Covers {} -> {}".format(first_from.strftime("%Y-%m-%d %H:%M %Z"), last_to.strftime("%Y-%m-%d %H:%M %Z")))
    print("Forward coverage from now: {:.1f} hours".format(hours_ahead))

    intensities = [point["intensity"] for point in points]
    print("Intensity gCO2/kWh: min {}, max {}, average {:.0f}".format(min(intensities), max(intensities), sum(intensities) / len(intensities)))
    print("Published sensor state: {}".format(mock_base.get_state_wrapper("sensor.predbat_carbon_intensity")))

    if hours_ahead < 48:
        print("\nWarn: the API is publishing only {:.1f} hours ahead, short of the 48 hours it can supply.".format(hours_ahead))
        print("      Predbat fills the rest with carbon_replicate() (fetch.py), repeating the previous day.")

    if show_slots:
        print("\nForecast slots:")
        for point in points:
            slot_from = strptime_aware(point["from"], TIME_FORMAT_HA)
            marker = " <- now" if slot_from <= now_utc < strptime_aware(point["to"], TIME_FORMAT_HA) else ""
            print("  {}  {:>4} gCO2/kWh{}".format(slot_from.strftime("%Y-%m-%d %H:%M"), point["intensity"], marker))

    await carbon_api.final()
    print("\nTest completed")
    return 0


def main():  # pragma: no cover
    """
    Main function for command line execution to test the Carbon Intensity API.
    """
    import argparse

    parser = argparse.ArgumentParser(description="Test Carbon Intensity API")
    parser.add_argument("--postcode", required=True, help="Outward postcode to fetch carbon intensity for (e.g. BS16)")
    parser.add_argument("--slots", action="store_true", help="Print every half hour forecast slot as well as the summary")

    args = parser.parse_args()

    return asyncio.run(test_carbon_api(args.postcode, show_slots=args.slots))


if __name__ == "__main__":
    sys.exit(main())
