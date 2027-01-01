# -----------------------------------------------------------------------------
# Predbat Home Battery System
# Copyright Trefor Southwell 2026 - All Rights Reserved
# This application maybe used for personal use only and not for commercial use
# -----------------------------------------------------------------------------


"""Octopus Energy API integration.

Provides both REST and GraphQL API access to Octopus Energy for fetching
tariff rates, intelligent dispatch schedules, saving sessions, and account
data. Delegates caching to the StorageComponent with stale-while-revalidate
semantics for multi-pod deployments.
"""

import array
import asyncio
import math
from http_sync import http_get, HttpError, HttpJSONDecodeError
import re
from datetime import datetime, timedelta, timezone
from predbat_metrics import record_api_call
from const import (
    TIME_FORMAT,
    TIME_FORMAT_OCTOPUS,
    DISPATCH_SOURCE_CHARGER_SCHEDULE,
    OCTOPUS_MANUAL_DISPATCH_SOURCES,
    DISPATCH_SOURCE_CHARGING_UNLISTED,
    REPEAT_FULL_LOG_SECONDS,
    OCTOPUS_DISPATCH_HOLD_MINUTES,
    OCTOPUS_DISPATCH_TAIL_MINUTES,
    OCTOPUS_DISPATCH_WINDOW_HOLD_MINUTES,
    DISPATCH_BILLING_CHOICES,
    OCTOPUS_STATE_SMART_CONTROL_IN_PROGRESS,
    OCTOPUS_STATES_NOT_DISPATCHING,
    OCTOPUS_PLANNED_EMPTY_HOLD_MINUTES,
    PREDICT_STEP,
    PV_SCENARIO_PV10,
    PV_SCENARIO_PV90,
    DYNAMIC_LOAD_CAR_START_MINUTES,
    OCTOPUS_API_URL,
    OCTOPUS_BACKEND_API_URL,
)
from utils import (
    RepeatLogGate,
    str2time,
    minutes_to_time,
    dp1,
    dp2,
    dp4,
    minute_data,
    round_out_to_period,
    filter_payment_method,
    is_edge_block_body,
    is_entity_id,
    yaml_time_to_string,
    Backoff,
    parse_retry_after,
    TOKEN_MINT_BACKOFF_BASE_SECONDS,
    TOKEN_MINT_BACKOFF_MAX_SECONDS,
    TOKEN_MINT_RATE_LIMIT_BACKOFF_MAX_SECONDS,
    GRAPHQL_RATE_LIMIT_BACKOFF_BASE_SECONDS,
    GRAPHQL_RATE_LIMIT_BACKOFF_MAX_SECONDS,
    strptime_aware,
    rate_slot_keys,
    rate_sources_below_octopus,
    migrate_octopus_url,
)
from component_base import ComponentBase, new_http_session
from rate_band import RateBand
from billing import BillingReader, billing_slot_key, saving_session_rate
import copy
from saving_baseline import SAVING_BASELINE_MODULE, SAVING_BASELINE_NAME, SavingBaseline, assumed_session_value_pence, expected_reward_pence, predicted_session_net, session_credit_pence
from mock_base import MockBase as SharedMockBase
import aiohttp
import hashlib
import json
import os
import pytz
from ha import run_async

user_agent_value = "predbat-octopus-energy"
integration_context_header = "Ha-Integration-Context"

DATE_STR_FORMAT = "%Y-%m-%d"
DATE_TIME_STR_FORMAT = "%Y-%m-%dT%H:%M:%S%z"

# Sentinel distinguishing "attribute not present on the entity" from a genuinely empty list,
# since both would otherwise look the same (falsy) to callers.
_ATTRIBUTE_UNSET = object()

# Where the URL cache (rate series and free sessions per URL) is kept between restarts. JSON with each run of
# minutes held as a start and a list loads without building a YAML node per value, which took tens of MB at
# startup and left that memory with the process. Earlier versions wrote a YAML mapping with one line per minute
# under OCTOPUS_URL_CACHE_LEGACY_NAME. That file is read only when there is no JSON cache, which is the first
# start after upgrading, and is saved straight away as JSON. It stops loading 8 hours after the old version last
# saved it, and the storage cleanup then removes it.
# Planning saving sessions against their baselines (#2090): how often the second plan is made, and the plan state
# that second plan changes beyond what Compare already puts back. A switch between planning with and without the
# sessions priced in needs metric_min_improvement_plan in its favour, the margin any new plan must beat the old by
SAVING_PLAN_REEVALUATE_MINUTES = 30
# Two plans whose predicted net import in every session half hour is within this (kWh) behave the same in the sessions (#2090)
SAVING_PLAN_NET_TOLERANCE_KWH = 0.05
# Attribute names the sessions on predbat.octopus_event_baseline are published under, where they differ from the in-memory ones
SAVING_SESSION_PUBLISHED_NAMES = {"baseline": "baseline_kwh", "predicted_net": "predicted_net_kwh"}
# Rate tags (rate_import_replicated/rate_export_replicated) of a minute whose rate a rate override or manual rate replaced,
# so a saving session's rate is no longer in it; an incremental override ("increment") adds to it and leaves it in
SAVING_RATE_REPLACED_TAGS = ("user", "manual")
SAVING_PLAN_EXTRA_STATE = (
    "rate_import",
    "rate_export",
    "load_scaling_dynamic",
    "prediction",
    "predict_soc",
    "predict_soc_best",
    "predict_iboost_best",
    "predict_metric_best",
    "predict_carbon_best",
    "predict_clipped_best",
    "predict_car_hold_best",
    "car_charging_soc_next",
    "iboost_next",
    "iboost_running",
    "iboost_running_solar",
    "iboost_running_full",
    "import_kwh_time_best",
    "export_kwh_time_best",
    "pv_forecast_minute_step",
    "pv_forecast_minute10_step",
    "pv_forecast_minute90_step",
    "load_minutes_step",
    "load_minutes_step10",
    "load_minutes_step90",
    "metric_load_divergence",
    "metric_cloud_coverage",
    "plan_last_duration_seconds",
    "charge_keep_target",
    "car_cancel_keys",
)

OCTOPUS_URL_CACHE_MODULE = "octopus_free"
OCTOPUS_URL_CACHE_NAME = "url_cache_json"
OCTOPUS_URL_CACHE_LEGACY_NAME = "url_cache"


class PackedUrlCacheRates:
    """
    One cached run of minute -> rate held as a start minute and an array of doubles.

    A rate URL's data is around 10,000 consecutive minutes. As a dict that costs an int key, a float and a hash
    slot per minute (about 0.7 MB), held for the life of the process; this keeps 8 bytes a minute. The cache
    hands out to_dict(), a new dict for each read, so a caller can change what it gets without reaching the cache.
    """

    __slots__ = ("start", "rates")

    def __init__(self, start, rates):
        """Hold the rate for minute `start + index` in rates[index], an array of doubles."""
        self.start = start
        self.rates = rates

    def __len__(self):
        """Return the number of minutes held."""
        return len(self.rates)

    def __eq__(self, other):
        """Equal to another packed run with the same minutes and rates, or to the dict it stands for."""
        if isinstance(other, PackedUrlCacheRates):
            return self.start == other.start and self.rates == other.rates
        if isinstance(other, dict):
            return self.to_dict() == other
        return NotImplemented

    __hash__ = None

    def __repr__(self):
        """Show the start and length rather than every rate."""
        return "PackedUrlCacheRates(start={}, minutes={})".format(self.start, len(self.rates))

    def to_dict(self):
        """Return a new minute -> rate dict holding the same data, minutes ascending."""
        return dict(zip(range(self.start, self.start + len(self.rates)), self.rates))

    @classmethod
    def from_run(cls, start, rates):
        """Hold the list `rates` for the minutes from `start` packed when every rate is a float, else return the dict it stands for."""
        if rates and all(type(rate) is float for rate in rates):
            return cls(start, array.array("d", rates))
        return {start + index: rate for index, rate in enumerate(rates)}

    @classmethod
    def pack_copy(cls, data):
        """
        Return what the cache should hold for `data`, never `data` itself when it is a dict: packed when it is a
        run of consecutive int minutes (in any order) with float rates, otherwise a copy of the dict. Anything else
        (the free session list) is returned as it is.
        """
        if not isinstance(data, dict):
            return data
        if data and all(type(minute) is int for minute in data):
            start = min(data)
            end = max(data)
            # The keys are distinct ints, so as many keys as minutes in the span means none is missing. Downloaded
            # rates arrive newest half hour first (the Octopus API's order), so the run is read in ascending order.
            if end - start + 1 == len(data):
                rates = [data[minute] for minute in range(start, end + 1)]
                if all(type(rate) is float for rate in rates):
                    return cls(start, array.array("d", rates))
        return dict(data)

    @staticmethod
    def unpack(data):
        """Return cached data as the caller's own: a new dict for a packed run or a minute dict, anything else as it is."""
        if isinstance(data, PackedUrlCacheRates):
            return data.to_dict()
        if isinstance(data, dict):
            return dict(data)
        return data


def _encode_url_cache_data(data):
    """
    Encode one cache entry's data for JSON
    A minute -> rate dict that holds every minute from its first to its last becomes {"start", "rates"}, whatever
    order the minutes were added in, any other minute dict {"minutes": [[minute, rate], ...]}, and anything else
    (the free session list) {"value": data}. Downloaded rates arrive newest half hour first (the Octopus API's
    order), so the run is written in ascending order and reloads ascending, as the old YAML cache did.
    A packed run (PackedUrlCacheRates) is written as {"start", "rates"} without being unpacked.
    """
    if isinstance(data, PackedUrlCacheRates):
        return {"start": data.start, "rates": data.rates.tolist()}
    if isinstance(data, dict) and data and all(type(minute) is int for minute in data):
        start = min(data)
        end = max(data)
        # The keys are distinct ints, so as many keys as minutes in the span means none is missing
        if end - start + 1 == len(data):
            return {"start": start, "rates": [data[minute] for minute in range(start, end + 1)]}
        return {"minutes": [[minute, rate] for minute, rate in data.items()]}
    return {"value": data}


def _decode_url_cache_data(encoded, packed=False):
    """
    Decode what _encode_url_cache_data() produced, back to the dict or value it was made from
    With packed=True a run of float rates comes back as PackedUrlCacheRates, without building the dict first.
    """
    if "rates" in encoded:
        start = encoded["start"]
        if packed:
            return PackedUrlCacheRates.from_run(start, encoded["rates"])
        return {start + index: rate for index, rate in enumerate(encoded["rates"])}
    if "minutes" in encoded:
        return {minute: rate for minute, rate in encoded["minutes"]}
    return encoded["value"]


def encode_octopus_url_cache(cache):
    """
    Return the URL cache as JSON-ready data: the stamp and midnight_utc as ISO strings and the data compacted
    """
    encoded = {}
    for url, entry in cache.items():
        midnight_utc = entry.get("midnight_utc")
        encoded[url] = {
            "stamp": entry["stamp"].isoformat(),
            "midnight_utc": midnight_utc.isoformat() if midnight_utc is not None else None,
            "data": _encode_url_cache_data(entry.get("data")),
        }
    return encoded


def decode_octopus_url_cache(encoded, log=None, packed=False):
    """
    Rebuild the URL cache from encode_octopus_url_cache() output, skipping (and logging) any entry that cannot be read
    With packed=True each run of float rates is held as PackedUrlCacheRates, as the in-memory cache keeps it.
    """
    cache = {}
    for url, entry in encoded.items():
        try:
            midnight_utc = entry.get("midnight_utc")
            cache[url] = {
                "stamp": datetime.fromisoformat(entry["stamp"]),
                "midnight_utc": datetime.fromisoformat(midnight_utc) if midnight_utc is not None else None,
                "data": _decode_url_cache_data(entry["data"], packed=packed),
            }
        except (AttributeError, KeyError, TypeError, ValueError) as e:
            if log:
                log("Warn: Octopus: Skipping unreadable URL cache entry for {}: {}".format(url, e))
    return cache


def adopt_legacy_octopus_url_cache(legacy, log=None):
    """
    Return the in-memory URL cache for one loaded from the YAML file earlier versions wrote
    YAML already gives stamp and midnight_utc back as datetimes, so each entry keeps them and only its data is
    packed, as the JSON cache holds it. An entry without a datetime stamp, or whose midnight_utc is set but is not a
    datetime, is skipped (and logged).
    """
    cache = {}
    if not isinstance(legacy, dict):
        return cache
    for url, entry in legacy.items():
        midnight_utc = entry.get("midnight_utc") if isinstance(entry, dict) else None
        if not isinstance(entry, dict) or not isinstance(entry.get("stamp"), datetime) or (midnight_utc is not None and not isinstance(midnight_utc, datetime)):
            if log:
                log("Warn: Octopus: Skipping unreadable entry for {} in the old URL cache".format(url))
            continue
        cache[url] = {"stamp": entry["stamp"], "midnight_utc": midnight_utc, "data": PackedUrlCacheRates.pack_copy(entry.get("data"))}
    return cache


# Night-rate window definitions: start time, end time, whether the window crosses midnight.
# Keys: "eco7" (Economy 7), "go" (Octopus GO / generic day-night), "iog" (Intelligent GO TOU).
# "utc" says which clock the window is fixed to. Octopus documents the Economy 7 smart-meter window
# as a fixed 00:30-07:30 UTC period, so it falls at 01:30-08:30 local during BST. The GO and
# Intelligent GO windows are instead advertised as local wall-clock times and hold year-round.
# These are only a fallback: the meter's real schedule is read from the measurements TOU labels
# when those are available.
OCTOPUS_NIGHT_RATE_WINDOWS = {
    "eco7": {"start": (0, 30), "end": (7, 30), "cross_midnight": False, "utc": True},
    "go": {"start": (0, 30), "end": (5, 30), "cross_midnight": False, "utc": False},
    "iog": {"start": (23, 30), "end": (5, 30), "cross_midnight": True, "utc": False},
}

# The EV/charge-point catalogue is static reference data, so it is refreshed daily
CATALOGUE_FRESH_MINUTES = 24 * 60
CATALOGUE_STALE_MINUTES = 25 * 60
# Logged by log_catalogue_ambiguity() when the catalogue gives a make and model more than one value (issue #5438).
# A charge point's power only ever raises input_number.{prefix}_car_charging_rate (fetch.py), so that is what decides
# the rate; a vehicle's battery size from Octopus replaces car_charging_battery_size, so there is no setting to change.
# {prefix} is the entity prefix in use (apps.yaml prefix, "predbat" by default).
CATALOGUE_AMBIGUOUS_CHARGER = (
    "Octopus's catalogue lists charge point {device} at more than one power ({values} {unit}) and Predbat can't tell which yours is,"
    " so it uses the lowest, {value} {unit}, unless input_number.{prefix}_car_charging_rate (_1, _2 for further cars) is higher. Set that to your charger's rate"
)
CATALOGUE_AMBIGUOUS_VEHICLE = (
    "Octopus's catalogue lists vehicle {device} with more than one battery size ({values} {unit}) and Predbat can't tell which yours is,"
    " so it plans with the largest, {value} {unit}. A battery size from Octopus is used in place of car_charging_battery_size, so that setting can't change it"
)
OCTOPUS_SLOT_MAX_DEFAULT = 48  # 24 hours with 30-minute slots
OCTOPUS_SLOT_MAX_CAPPED = 12  # 6 hours with 30-minute slots
OCTOPUS_SLOT_MAX_MINUTES = 30  # octopus_slot_max is set in 30-minute slots, the cap itself is counted in dispatch minutes (#5510)
IO_RATE_TOLERANCE = 0.01  # A dispatch lowers a rate by pence; anything closer is rate_min_base's dp2 rounding against the unrounded tariff feed (#5392)
SMART_CONTROL_PENDING_SECONDS = 300  # How long a Smart Control change Octopus accepted is held against its polls - over two 2-minute device polls, not just the one straight after it
OCTOPUS_SLOT_MIN_MINUTES = 5  # Shorter dispatches are only low rate where the car was seen charging (dispatch_too_short())
OCTOPUS_CAP_LAG_MINUTES = 2 * PREDICT_STEP  # The minutes before a car charging reading (or no reading) count towards the daily cap too, and so do the latest ones (#6252)
OCTOPUS_CAP_BRIDGE_MINUTES = PREDICT_STEP  # Two "not charging" readings this close are one stretch of the record of the time no car charged in, across a plan cycle
OCTOPUS_CAP_KEEP_DAYS = 2  # That record is kept this long, past the start of the previous midday-to-midday period
# Why dispatch_off_peak_refusal() turns a dispatch down for the off-peak rate
OFF_PEAK_REFUSED_MANUAL = "manual"  # A bump charge or boost, billed at the normal rate
OFF_PEAK_REFUSED_CHARGER_SCHEDULE = "charger_schedule"  # The charger's own schedule, not an Octopus dispatch
OFF_PEAK_REFUSED_SHORT = "short"  # Too short to trust (dispatch_too_short())
OFF_PEAK_REFUSED_AWAY = "away"  # Still to come, and reported away from home
OFF_PEAK_REFUSED_NOT_CHARGED = "not_charged"  # Over, reported away, and Smart Control was not running a charge in it (#6364)
OCTOPUS_SMART_PERIOD_SECONDS = 30 * 60  # The Smart Control state is recorded per half hour, as Octopus lists completed dispatches (#6364)
OCTOPUS_SMART_BRIDGE_SECONDS = 10 * 60  # Two readings of it this close watched it all the time between them: longer than a plan run holds up the 15 second poll
OCTOPUS_SMART_UNSEEN_SECONDS = 2 * 60  # A dispatch the state was watched for all of bar this, one refresh of its sensor, was watched throughout
# The Smart Control states that say what the device was doing, so a reading of one counts as watching it. Any other
# (set-up, test charge, lost connection, or one Octopus adds later) is not recorded, so dispatches it covers are priced
# as before rather than refused
OCTOPUS_SMART_WATCHED_STATES = ("SMART_CONTROL_IN_PROGRESS", "SMART_CONTROL_CAPABLE", "SMART_CONTROL_NOT_AVAILABLE", "SMART_CONTROL_OFF", "BOOSTING")
OCTOPUS_SMART_STALE_SECONDS = 5 * 60  # The component's state read longer ago than this, two missed 2 minute polls, is one kept from before a failed query
OCTOPUS_SMART_KEEP_DAYS = 6  # That record is kept this long, longer than the 5 days completed dispatches are kept for

# Per-device settings read from the Octopus intelligent settings query. Kept as a list so a poll
# whose settings query fails can carry the previous values forward rather than dropping the device.
INTELLIGENT_DEVICE_SETTING_KEYS = ["suspended", "weekday_target_time", "weekday_target_soc", "weekend_target_time", "weekend_target_soc", "minimum_soc", "maximum_soc"]

# Discovery catalogue entity key -> (domain, get_entity_name() suffix, access) for a car record.
# Mirrors automatic_config()'s own octopus_intelligent_slot/octopus_ready_time/octopus_charge_limit
# wiring exactly (see build_discovery()), so a future change to that wiring is picked up here too
# rather than the catalogue drifting out of step with what apps.yaml actually points at.
OCTOPUS_CAR_ENTITY_SPEC = {
    "octopus_intelligent_slot": ("binary_sensor", "intelligent_dispatch", "r"),
    "octopus_intelligent_smart_control": ("switch", "intelligent_smart_charge", "rw"),
    "octopus_ready_time": ("select", "intelligent_target_time", "rw"),
    "octopus_charge_limit": ("number", "intelligent_target_soc", "rw"),
}

BASE_TIME = datetime.strptime("00:00", "%H:%M")
OPTIONS_TIME = [((BASE_TIME + timedelta(seconds=minute * 60)).strftime("%H:%M")) for minute in range(4 * 60, 11 * 60, 30)]


def is_active(now_utc, activeFrom, activeTo):
    if not activeFrom:
        return False
    if now_utc < activeFrom:
        return False
    if not activeTo:
        return True
    if now_utc > activeTo:
        return False
    return True


def catalogue_value(entries, make, model, field, pick):
    """
    Look up one make and model's value in an Octopus catalogue list (chargePointVariants or electricVehicles).

    The catalogue's names aren't unique: the same make and model can be listed more than once with
    different values - myenergi's "zappi (all models)" is there at both 7.4 and 22 kW - and the name is
    all a device record gives to match on (issue #5438). Taking whichever match came last planned a
    7.4 kW zappi at 22 kW. So when the matches disagree, pick chooses between them, deliberately rather
    than by catalogue order: min for a charge point's power (the most every variant can do), max for a
    vehicle's battery size (so the car's remaining charge is over- rather than under-estimated).

    GraphQL returns these figures as strings ("22.000"), so they are converted to float here. Entries
    whose value is missing, not a number, not finite, or not above zero are ignored.

    Args:
        entries (list): The catalogue list, each entry {"make": ..., "models": [{"model": ..., field: ...}]}
        make (str): The device's make
        model (str): The device's model
        field (str): The value to read from each matching model, e.g. "powerInKw" or "batterySize"
        pick (callable): Chooses one value from the list when the matches disagree, e.g. min or max

    Returns:
        tuple: (value, values) - value is the matches' value as a float (pick's choice when they
        disagree), or None if nothing usable matched; values is the sorted list of the distinct values
        the matches gave, so more than one means the catalogue was ambiguous.
    """
    values = set()
    for entry in entries or []:
        if entry.get("make", None) != make:
            continue
        for info in entry.get("models", None) or []:
            if info.get("model", None) != model:
                continue
            try:
                value = float(info.get(field, None))
            except (TypeError, ValueError):
                continue
            if math.isfinite(value) and value > 0:
                values.add(value)
    values = sorted(values)
    return (pick(values) if values else None), values


def parse_date(dt_str):
    """Convert a date string to a date object."""
    try:
        return datetime.strptime(dt_str, DATE_STR_FORMAT)
    except (ValueError, TypeError):
        return None


def parse_date_time(dt_str):
    """Convert a date string to a date object."""
    try:
        return strptime_aware(dt_str, DATE_TIME_STR_FORMAT)
    except (ValueError, TypeError):
        return None


# A generic "403 Forbidden" page is indistinguishable from a WAF page, so once edge blocks
# have persisted this long with no successful query in between, fall back to refreshing the
# token in case the credential really was revoked. Without this the component could never
# recover from a misclassification. Measured in time rather than a count of blocked requests:
# one poll sends several queries, so a count of five was reached within a couple of minutes.
EDGE_BLOCK_REFRESH_AFTER_SECONDS = 30 * 60
# Once the token mint has been refused this long without a break, report the component as
# failed. Public rate downloads keep succeeding through a mint block, so without this the
# component looked healthy while every authenticated call (dispatches, saving sessions) failed.
OCTOPUS_MINT_UNHEALTHY_AFTER_SECONDS = 60 * 60


api_token_query = """mutation {{
	obtainKrakenToken(input: {{ APIKey: "{api_key}" }}) {{
		token
	}}
}}"""

account_query = """query {{
  account(accountNumber: "{account_id}") {{
    electricityAgreements(active: true) {{
			meterPoint {{
				mpan
				meters(includeInactive: false) {{
          activeFrom
          activeTo
          makeAndType
					serialNumber
          makeAndType
          meterType
          smartExportElectricityMeter {{
						deviceId
            manufacturer
            model
            firmwareVersion
					}}
          smartImportElectricityMeter {{
						deviceId
            manufacturer
            model
            firmwareVersion
					}}
				}}
				agreements(includeInactive: true) {{
					validFrom
					validTo
          tariff {{
            ... on TariffType {{
              productCode
              tariffCode
            }}
          }}
				}}
			}}
    }}
    gasAgreements(active: true) {{
			meterPoint {{
				mprn
				meters(includeInactive: false) {{
          activeFrom
          activeTo
					serialNumber
          consumptionUnits
          modelName
          mechanism
          smartGasMeter {{
						deviceId
            manufacturer
            model
            firmwareVersion
					}}
				}}
				agreements(includeInactive: true) {{
					validFrom
					validTo
					tariff {{
						tariffCode
            productCode
					}}
				}}
			}}
    }}
  }}
}}"""

# The vehicle/charge-point catalogue is global reference data - identical for every
# account and effectively static - so it is queried separately from the per-account
# device list and cached, rather than being re-downloaded on every device poll.
intelligent_catalogue_query = """query {
  electricVehicles {
		make
		models {
			model
			batterySize
		}
	}
	chargePointVariants {
		make
		models {
			model
			powerInKw
		}
	}
}"""

intelligent_device_query = """query {{
  devices(accountNumber: "{account_id}") {{
		id
		deviceType
    status {{
      current
    }}
		__typename
		... on SmartFlexVehicle {{
			make
			model
		}}
		... on SmartFlexChargePoint {{
			make
			model
		}}
	}}
}}"""

intelligent_dispatches_query = """query {{
  devices(accountNumber: "{account_id}", deviceId: "{device_id}") {{
		id
    status {{
      currentState
    }}
  }}
  flexPlannedDispatches(deviceId:"{device_id}") {{
    start
    end
    type
    energyAddedKwh
  }}
	completedDispatches(accountNumber: "{account_id}") {{
		start
		end
    delta
    meta {{
			source
      location
		}}
	}}
}}"""

intelligent_settings_query = """query {{
  devices(accountNumber: "{account_id}", deviceId: "{device_id}") {{
		id
    status {{
      isSuspended
    }}
		... on SmartFlexVehicle {{
			chargingPreferences {{
				weekdayTargetTime
				weekdayTargetSoc
				weekendTargetTime
				weekendTargetSoc
				minimumSoc
				maximumSoc
			}}
		}}
		... on SmartFlexChargePoint {{
			chargingPreferences {{
				weekdayTargetTime
				weekdayTargetSoc
				weekendTargetTime
				weekendTargetSoc
				minimumSoc
				maximumSoc
			}}
		}}
	}}
}}"""

octoplus_saving_session_query = """query {{
	savingSessions {{
    events(includeDev: false) {{
			id
      code
			rewardPerKwhInOctoPoints
			startAt
			endAt
      devEvent
      eventType
      targetRegion {{
        regionId
      }}
		}}
		account(accountNumber: "{account_id}") {{
			hasJoinedCampaign
			joinedEvents {{
				eventId
				startAt
				endAt
        rewardGivenInOctoPoints
        eventType
			}}
      signedUpMeterPoint {{
        regionId
      }}
		}}
	}}
}}"""

octoplus_saving_session_join_mutation = """mutation {{
	joinSavingSessionsEvent(input: {{
		accountNumber: "{account_id}"
		eventCode: "{event_code}"
	}}) {{
		joinedEventCodes
	}}
}}
"""

flexibility_campaign_query = """query {{
  customerFlexibilityCampaignEvents(
    accountNumber: "{account_id}"
    supplyPointIdentifier: "{mpan}"
    campaignSlug: "{campaign_slug}"
    last: 50
  ) {{
    edges {{
      node {{
        code
        startAt
        endAt
      }}
    }}
    totalCount
    pageInfo {{
      hasNextPage
      endCursor
    }}
  }}
}}"""

intelligent_settings_mutation = """mutation {{
  setDevicePreferences(input: {{
    deviceId: "{device_id}"
    mode: CHARGE
    unit: PERCENTAGE
    schedules: [{schedules}]
  }}) {{
    id
  }}
}}"""

intelligent_smart_control_mutation = """mutation {{
  updateDeviceSmartControl(input: {{
    deviceId: "{device_id}"
    action: {action}
  }}) {{
    id
  }}
}}"""

intelligent_settings_mutation_schedule = """{{
    dayOfWeek: {day_of_week}
    time: "{target_time}"
    max: {target_percentage}
}}"""


def dispatch_slots_signature(octopus_slots, now_utc, include_energy=True):
    """
    Build a single change-detection signature value for Octopus Intelligent dispatch slots, grouped per car.

    Returns an opaque tuple intended only to be compared for equality against another signature - callers
    should not index into it. Per-car grouping is preserved inside so a slot moving between cars still
    registers as a change. Timestamps are normalised to the parsed instant so equivalent values in different
    formats (+0000 vs +00:00 vs Z) do not register as a change; an unparseable value falls back to its raw
    string (and never raises) so a genuine change is still detected without breaking the update cycle.

    An in-progress dispatch has its start advanced to now and its charge_in_kwh scaled to the remaining time
    on every component refresh (see async_get_intelligent_devices). Comparing the raw slots would therefore
    report a change on every poll throughout an active charging window. For a slot active at now_utc the
    signature keeps only the stable fields (window end, source, location); genuine changes - new/removed
    slots, a moved window end, a revised future slot, a future slot becoming active - still alter it.

    Shared by Octopus.octopus_slots_signature() (fetch's replan check) and OctopusAPI (its dispatch-change
    replan request), so the two agree on what counts as a change.

    include_energy=False compares a future slot's energy only as decode_octopus_slot() classifies it -
    unknown (None, sized from the slot duration), some energy, or none (no car slot) - rather than its
    exact kWh. OctopusAPI's replan request uses this so Octopus revising a future slot's energy does not
    replan on every 2 minute poll; fetch's check keeps the exact kWh, so the plan still picks the revised
    energy up on its next scheduled cycle.
    """

    def parse(value):
        """Parse a slot timestamp, or None if empty or unparseable."""
        if not value:
            return None
        try:
            return str2time(value)
        except (ValueError, TypeError):
            return None

    def energy(value):
        """The slot energy as compared - exact, or only as None / some / none when include_energy is off."""
        if include_energy or value is None:
            return value
        try:
            return abs(float(value)) > 0
        except (ValueError, TypeError):
            return False

    signature = []
    for car_slots in octopus_slots:
        car_signature = []
        for slot in car_slots:
            start = slot.get("start")
            end = slot.get("end")
            source = slot.get("source")
            location = slot.get("location")
            start_dt = parse(start)
            end_dt = parse(end)
            # Normalise to the parsed instant where possible, else keep the raw string
            start_key = start_dt if start_dt is not None else start
            end_key = end_dt if end_dt is not None else end
            in_progress = start_dt is not None and end_dt is not None and start_dt <= now_utc < end_dt
            if in_progress:
                # start / charge_in_kwh drift as time elapses - exclude them so only genuine changes count
                car_signature.append(("active", end_key, source, location))
            else:
                car_signature.append((start_key, end_key, energy(slot.get("charge_in_kwh", slot.get("kwh"))), source, location))
        signature.append(tuple(car_signature))
    return tuple(signature)


class OctopusEnergyApiClient:
    """Low-level async HTTP client for Octopus Energy REST and GraphQL APIs.

    Handles authentication, session management, rate fetching, intelligent
    dispatch queries, and saving session management.
    """

    def __init__(self, api_key, log, timeout_in_seconds=20, session_factory=None):
        if api_key is None:
            raise Exception("OctopusAPI: API KEY is not set")

        self.api_key = api_key
        self.log = log
        # Called for every HTTP session; the owning component passes its http_session
        self._session_factory = session_factory or new_http_session
        self.base_url = OCTOPUS_API_URL
        self.backend_url = OCTOPUS_BACKEND_API_URL

        self.default_headers = {"user-agent": f"{user_agent_value}/1.0"}
        self.timeout = aiohttp.ClientTimeout(total=None, sock_connect=timeout_in_seconds, sock_read=timeout_in_seconds)

        self.session = None
        self.saving_sessions_to_join = []

    async def async_close(self):
        if self.session is not None:
            await self.session.close()

    async def async_create_client_session(self):
        if self.session is not None:
            return self.session

        self.session = self._session_factory(headers=self.default_headers, skip_auto_headers=["User-Agent"])
        return self.session

    async def async_reset_client_session(self):
        """Close the session so the next request starts a fresh one, with no cookies or pooled connections."""
        session = self.session
        self.session = None
        if session is not None:
            await session.close()


def _slot_tou_label(node):
    """
    Return the time-of-use bucket label Octopus assigned to this slot, e.g. DAY_RATE or NIGHT_RATE.

    This is the API stating which register the slot bills against, rather than us inferring it from
    the cost, so it is available even for a slot with no consumption.
    """
    stats = (node.get("metaData") or {}).get("statistics") or []
    for stat in stats:
        if stat.get("type", None) == "TOU_BUCKET_COST" and stat.get("label", None):
            return stat["label"]
    return None


def _night_time_to_minutes(value):
    """
    Parse an "HH:MM" or "HH:MM:SS" time into minutes from midnight, or None if it is not valid.

    An hour of 24 is normalised to 0, matching how utils.time_string_to_stamp parses the same
    strings, so that octopus_night_times really does accept the format the rate bands document. A
    "24:00" end still closes out the day, since the caller pushes an end at or before the start
    into the following day.
    """
    if not value:
        return None
    # An unquoted time such as 23:30 arrives from apps.yaml as an integer
    parts = yaml_time_to_string(value).split(":")
    try:
        hour = int(parts[0])
        minute = int(parts[1]) if len(parts) > 1 else 0
    except (ValueError, IndexError):
        return None
    if hour < 0 or hour > 24 or minute < 0 or minute > 59:
        return None
    if hour == 24:
        hour = 0
    return hour * 60 + minute


def _windows_from_night_times(night_times, log=None):
    """
    Parse octopus_night_times entries into (start_minute, end_minute, is_utc) off-peak windows.

    Entries use the same start/end form as basic_rates, and may carry utc: true to be given in UTC
    rather than local wall-clock time. Returns an empty list when nothing usable is configured, so
    the caller falls through to the meter's own schedule.
    """
    windows = []
    for entry in night_times or []:
        if not isinstance(entry, dict):
            if log:
                log("Warn: OctopusAPI: octopus_night_times entry must be a dict with start/end, got {}".format(entry))
            continue
        start = _night_time_to_minutes(entry.get("start", None))
        end = _night_time_to_minutes(entry.get("end", None))
        if start is None or end is None:
            if log:
                log("Warn: OctopusAPI: Bad start/end in octopus_night_times entry {}".format(entry))
            continue
        if end <= start:
            end += 24 * 60
        windows.append((start, end, bool(entry.get("utc", False))))
    return sorted(windows)


def _off_peak_tou_label(labels):
    """
    Pick the off-peak bucket out of the TOU labels Octopus returned, by conventional naming.
    """
    for label in sorted(labels):
        upper = label.upper()
        if "NIGHT" in upper or "OFF_PEAK" in upper or "OFFPEAK" in upper:
            return label
    return None


def _merge_minute_windows(minutes):
    """
    Merge a sorted list of half-hour slot starts into contiguous (start, end) minute windows.

    A window running up to midnight is joined with one starting at midnight, so a schedule that
    straddles the day boundary comes back as a single window whose end exceeds 1440.
    """
    windows = []
    for minute in minutes:
        if windows and windows[-1][1] == minute:
            windows[-1][1] = minute + 30
        else:
            windows.append([minute, minute + 30])
    if len(windows) > 1 and windows[0][0] == 0 and windows[-1][1] == 1440:
        wrapped = [windows[-1][0], windows[0][1] + 1440]
        windows = windows[1:-1] + [wrapped]
    return sorted(tuple(window) for window in windows)


def _localise_wall_clock(local_tz, wall_clock):
    """
    Attach a zone to a naive wall-clock time, taking the offset in force at that time.

    For a pytz zone, a time in the repeated autumn hour takes its first occurrence and one in the
    skipped spring hour moves to the moment the clocks jump, so later wall-clock times never map
    to earlier instants and no interval can invert across a change. Any other tzinfo is attached
    as it stands.
    """
    if not hasattr(local_tz, "localize"):
        return wall_clock.replace(tzinfo=local_tz)
    while True:
        try:
            return local_tz.localize(wall_clock, is_dst=None)
        except pytz.exceptions.AmbiguousTimeError:
            return local_tz.localize(wall_clock, is_dst=True)
        except pytz.exceptions.NonExistentTimeError:
            wall_clock = wall_clock.replace(second=0, microsecond=0) + timedelta(minutes=1)


def _tou_samples_from_measurements(response_data):
    """
    Read the labelled half-hours out of a measurements response as (UTC start, TOU label) pairs.

    Returns them in time order, or None when the response carries no labels at all.
    """
    if not response_data:
        return None
    samples = []
    for prop in (response_data.get("account", {}) or {}).get("properties", []) or []:
        for edge in (prop.get("measurements", {}) or {}).get("edges", []) or []:
            node = edge.get("node", {}) or {}
            stamp = node.get("startAt", None)
            label = _slot_tou_label(node)
            if not stamp or not label:
                continue
            samples.append((str2time(stamp).astimezone(timezone.utc), label))
    # Order by time alone, so a half-hour the response repeats keeps the API's own order
    return sorted(samples, key=lambda sample: sample[0]) if samples else None


def _dominant_label(labels):
    """
    Pick the label voted most often from a time-ordered list.

    A slot's votes can tie on the local clock, where the changeover day adds or removes one. A tie
    goes to the label seen most recently - the meter's current schedule - so the result never
    depends on set ordering.
    """
    last_seen = {label: index for index, label in enumerate(labels)}
    return max(last_seen, key=lambda label: (labels.count(label), last_seen[label]))


def _tou_windows_from_samples(samples, local_tz=None):
    """
    Derive the meter's off-peak windows from labelled half-hour samples.

    Returns (start_minute, end_minute) offsets from UTC midnight, or from local midnight when
    local_tz is given, or None when there are no samples or only a single bucket, in which case
    there is nothing to distinguish an off-peak period and the caller should fall back to the
    hard-wired windows.

    The labels are stamped as UTC instants. A meter switching on local time moves by an hour in UTC
    across a clock change, so for such a meter each slot is placed by its own local wall-clock time
    rather than shifted afterwards by a single offset - a sample straddling the change would
    otherwise split its votes between two UTC positions, and today's offset would misplace the
    days sampled before the change.
    """
    if not samples:
        return None
    labels_by_slot = {}
    for start, label in samples:
        start = start.astimezone(local_tz or timezone.utc)
        labels_by_slot.setdefault(start.hour * 60 + start.minute, []).append(label)
    dominant = {slot: _dominant_label(values) for slot, values in labels_by_slot.items()}
    off_peak = _off_peak_tou_label(set(dominant.values()))
    if not off_peak or len(set(dominant.values())) < 2:
        return None
    return _merge_minute_windows(sorted(slot for slot, label in dominant.items() if label == off_peak))


def _tou_windows_from_measurements(response_data, local_tz=None):
    """Derive the meter's off-peak windows straight from a measurements response - see _tou_windows_from_samples."""
    return _tou_windows_from_samples(_tou_samples_from_measurements(response_data), local_tz=local_tz)


class OctopusAPI(ComponentBase):
    """Octopus Energy integration component.

    Manages tariff discovery, rate caching, intelligent device tracking,
    saving sessions, and account data via both REST and GraphQL APIs.
    Publishes rate sensors and handles Octopus-specific features.
    """

    def initialize(self, key, account_id, automatic):
        """Initialise the Octopus API component"""
        self.api_key = key
        self.api = OctopusEnergyApiClient(key, self.log, session_factory=self.http_session)
        self.account_id = account_id
        # What Octopus actually billed, half-hour by half-hour, published as sensor.predbat_billing
        self.billing = BillingReader(self, "octopus_user", "billing")
        self.graphql_token = None
        self.graphql_expiration = None
        self.consecutive_edge_blocks = 0
        # When the current run of edge blocks began, in UTC - see EDGE_BLOCK_REFRESH_AFTER_SECONDS
        self.edge_block_started_at = None
        # Running while the token mint itself is edge blocked or rate limited - see async_refresh_token
        self.token_mint_backoff = Backoff(TOKEN_MINT_BACKOFF_BASE_SECONDS, TOKEN_MINT_BACKOFF_MAX_SECONDS)
        # Running while GraphQL queries are paused after a rate limit - see async_graphql_query
        self.graphql_backoff = Backoff(GRAPHQL_RATE_LIMIT_BACKOFF_BASE_SECONDS, GRAPHQL_RATE_LIMIT_BACKOFF_MAX_SECONDS)
        # Set by async_read_response() when a response is a rate limit (KT-CT-1199 or HTTP 429), so the caller backs off
        self.last_read_rate_limited = False
        self.account_data = {}
        self.tariffs = {}
        self.saving_sessions = {}
        self.saving_sessions_to_join = []
        self.intelligent_devices = {}
        # Set by async_get_intelligent_devices() when the devices list failed and the known devices were
        # refreshed from the cache instead, so async_update_intelligent_devices() prunes nothing that poll
        self.intelligent_device_list_failed = False
        # Per device, when Octopus first answered an empty planned list while a smart charge was in progress -
        # the last known plan is kept through those for OCTOPUS_PLANNED_EMPTY_HOLD_MINUTES (see planned_dispatches_for_state())
        self.intelligent_planned_empty_since = {}
        # (message, make, model) the catalogue gave conflicting values for and that have been logged, so the
        # warning is given once rather than on every device poll (see catalogue_value())
        self.catalogue_ambiguity_logged = set()
        # Signature of the dispatches last published, so a poll that changes them can request a replan
        self.intelligent_dispatch_signature = None
        # Active device IDs automatic_config() last wired the car slots to - None until it has run.
        # run() compares this against the live set so a device appearing, disappearing or being
        # suspended re-wires the slots without waiting for a restart (issue #4648).
        self.intelligent_config_devices = None
        # Who held the car slots when automatic_config() last ran, so run() re-wires them when that changes
        self.intelligent_config_owner = None
        # The slot entities automatic_config() last wired the car slots to, so it only ever clears wiring
        # that is still its own - None until it has wired any
        self.intelligent_config_slots = None
        self.tariff_fetched_at = None
        self.device_fetched_at = None
        self.sensor_updated_at = None
        self.automatic = automatic
        # The tariff keys automatic_config() last ran with; None until it has run (GH#5994)
        self.automatic_config_tariff_keys = None
        self.commands = []
        self.smart_control_pending = {}  # device_id -> (suspended, expiry) for a Smart Control change Octopus accepted but may not yet report
        self.mpan = None
        self.tou_samples = None
        self.tou_windows_day = None
        self.free_electricity_events = []
        # Whether this process has seen a Free Electricity session for the account - the only evidence of
        # enrolment there is, since the campaign has no joined flag. Kept once set, so the discovery programme
        # outlives the session; not persisted, as the events themselves are not (build_discovery()).
        self.free_electricity_seen = False

        # API request metrics for monitoring
        self.requests_total = 0
        self.failures_total = 0
        # Repeated GraphQL requests and responses, and skipped Happy Hours, are logged briefly between full logs
        self.log_gate = RepeatLogGate(REPEAT_FULL_LOG_SECONDS)

        # In-memory cache for product info (keyed by product_code) to avoid repeated API calls
        self._product_info_cache = {}

        self.log("OctopusAPI: Initialised with account ID {}".format(self.account_id))

    async def select_event(self, entity_id, value):
        suffix = self.get_entity_suffix(entity_id)
        device_id = self.suffix_to_device_id(suffix)
        if entity_id == self.get_entity_name("select", "intelligent_target_time", index=suffix) and device_id:
            self.commands.append({"command": "set_intelligent_target_time", "value": value, "device_id": device_id})
        elif entity_id == self.get_entity_name("select", "saving_session_join"):
            self.commands.append({"command": "join_saving_session_event", "event_code": value})

    def get_entity_suffix(self, entity_id):
        """
        Extract the index suffix from an entity ID
        """
        if "_" in entity_id:
            return entity_id.split("_")[-1]
        else:
            return ""

    async def number_event(self, entity_id, value):
        suffix = self.get_entity_suffix(entity_id)
        device_id = self.suffix_to_device_id(suffix)
        if entity_id == self.get_entity_name("number", "intelligent_target_soc", index=suffix) and device_id:
            # Set the target soc
            try:
                value = int(value)
            except ValueError:
                self.log("Error: OctopusAPI: Invalid value for intelligent target soc: {}".format(value))
                return
            self.commands.append({"command": "set_intelligent_target_percentage", "value": value, "device_id": device_id})

    async def switch_event(self, entity_id, service):
        """
        Handle a turn on/off/toggle of an Intelligent Smart Control switch by queueing the command that sends it to
        Octopus. The switch shows the change once Octopus has accepted it, as the target time and SoC do, so it
        never shows a state Octopus does not have. Only the latest change per device is kept in the queue.
        """
        suffix = self.get_entity_suffix(entity_id)
        device_id = self.suffix_to_device_id(suffix)
        if not device_id or self.device_id_to_index_suffix(device_id) != suffix or entity_id != self.get_entity_name("switch", "intelligent_smart_charge", index=suffix):
            return
        device = self.intelligent_devices.get(device_id)
        if not device:
            return
        queued = [command for command in self.commands if self.is_smart_control_command(command, device_id)]
        if service == "turn_on":
            enabled = True
        elif service == "turn_off":
            enabled = False
        elif service == "toggle":
            # Toggle from the change already asked for, if there is one, so two toggles cancel out
            enabled = not queued[-1]["value"] if queued else bool(device.get("suspended"))
        else:
            return
        self.commands = [command for command in self.commands if not self.is_smart_control_command(command, device_id)]
        self.commands.append({"command": "set_intelligent_smart_control", "value": enabled, "device_id": device_id})

    @staticmethod
    def is_smart_control_command(command, device_id):
        """
        Whether a queued command sets Smart Control for device_id.
        """
        return command.get("command") == "set_intelligent_smart_control" and command.get("device_id") == device_id

    def apply_smart_control_pending(self, device_id, device):
        """
        Hold a Smart Control change Octopus has just accepted against its polls for SMART_CONTROL_PENDING_SECONDS,
        as Octopus can go on reporting the old state for a while, and the switch would otherwise flip back.

        The hold runs its full time even once a poll agrees: a poll whose settings query failed reuses the state
        already on show, so agreeing is no sign Octopus has caught up.
        """
        pending = self.smart_control_pending.get(device_id)
        if not pending:
            return
        suspended, expiry = pending
        if datetime.now() >= expiry:
            self.smart_control_pending.pop(device_id, None)
        else:
            device["suspended"] = suspended

    def publish_smart_control_switch(self, device_id, device):
        """
        Publish the Smart Control switch of an Intelligent device, on while the device is not suspended. It is
        published for suspended devices too, so that Smart Control can be turned back on.
        """
        self.dashboard_item(
            self.get_entity_name("switch", "intelligent_smart_charge", index=self.device_id_to_index_suffix(device_id)),
            "off" if device.get("suspended") else "on",
            attributes={"friendly_name": "Octopus Intelligent Smart Control ({})".format(device.get("model") or self.device_id_to_index_suffix(device_id)), "icon": "mdi:ev-station"},
            app="octopus",
        )

    def is_alive(self):
        """Report unhealthy once the token mint has been refused for a while, however much cached or public data is still arriving."""
        return bool(self.api_started and self.account_data) and not self.token_mint_failing()

    def token_mint_failing(self):
        """Return True when the token mint has been refused continuously for OCTOPUS_MINT_UNHEALTHY_AFTER_SECONDS."""
        started_at = self.token_mint_backoff.started_at
        return started_at is not None and (datetime.now(timezone.utc) - started_at).total_seconds() >= OCTOPUS_MINT_UNHEALTHY_AFTER_SECONDS

    def health_message(self):
        """Say why Octopus is unhealthy, so the run status names the refused sign-in rather than just the component."""
        if not self.token_mint_failing():
            return None
        hours = (datetime.now(timezone.utc) - self.token_mint_backoff.started_at).total_seconds() / 3600
        return "sign-in {} by Octopus for {:.0f}h, retrying automatically".format("rate limited" if self.token_mint_backoff.reason == "rate limited" else "blocked", hours)

    def _data_age_minutes(self, fetched_at):
        """Return how many minutes ago fetched_at was, or 9999 if not set."""
        if fetched_at is None:
            return 9999
        return (datetime.now() - fetched_at).total_seconds() / 60

    async def run(self, seconds, first):
        """
        Main run loop
        """
        if first:
            # Load cached data (restores tariff_fetched_at / device_fetched_at timestamps)
            await self.load_octopus_cache()
            await self.billing.load()
            self.log("OctopusAPI: Started")

        # Process any queued commands
        refresh = False
        if not first and (await self.process_commands(self.account_id)):
            # Commands processed - will trigger refresh on next cycle
            refresh = True

        # On first run, use the stored fetch timestamps to decide what is stale so that fast
        # restarts skip re-fetching data that was already retrieved recently.  None means the
        # data was never fetched (no cache), so treat as stale.  Sensor data is always pushed
        # on startup so HA entities are populated immediately.

        tariff_due = self._data_age_minutes(self.tariff_fetched_at) >= 30
        device_due = refresh or self._data_age_minutes(self.device_fetched_at) >= 10
        sensor_due = first or refresh or self._data_age_minutes(self.sensor_updated_at) >= 2

        if tariff_due:
            # 30-minute API refresh for account and tariff discovery
            if await self.async_get_account(self.account_id):
                self.tariff_fetched_at = datetime.now()

        tariffs_changed = False
        if tariff_due or first:
            # Rebuild tariff structure from account_data (no API call, needed after cache load)
            tariff_keys_before = set(self.tariffs)
            await self.async_find_tariffs()
            tariffs_changed = set(self.tariffs) != tariff_keys_before

        if device_due:
            # 10-minute API refresh for saving sessions
            self.saving_sessions = await self.async_get_flexibility_events(self.account_id)
            self.get_saving_session_data()
            self.device_fetched_at = datetime.now()

        if device_due or first or tariffs_changed:
            # Download rate data into tariff structure (uses storage cache, needed after cache load). Also on a cycle that
            # found new tariffs, so their rates are there as soon as they are wired - e.g. the first successful account fetch
            # after a failed one at startup, which would otherwise wait for the next device refresh (GH#5994)
            await self.fetch_tariffs(self.tariffs)

        if sensor_due:
            # 2-minute refresh of intelligent dispatches and the dispatch sensor so new slots are
            # picked up quickly. Stamp before fetching so the fetch/publish duration can't slip
            # the cadence past the next run
            self.sensor_updated_at = datetime.now()
            await self.async_update_intelligent_devices(self.account_id)
            await self.async_intelligent_update_sensor(self.account_id)

        await self.async_update_billing(first)

        if tariff_due or device_due:
            # Don't save cache every 2 minutes, if we lose it then we re-fresh it anyhow
            await self.save_octopus_cache()

        # Wire the discovered entities into args. This has to come after the sensor refresh above,
        # and only on a cycle that actually ran it: automatic_config() points octopus_intelligent_slot
        # at each device's dispatch entity, so that entity must already have been published or the
        # next fetch cycle reads an entity that does not exist yet. Gating on sensor_due costs
        # nothing - the device set can only move on a cycle that re-polled it.
        if self.automatic:
            active_devices = self.get_active_intelligent_device_ids()
            if first:
                self.automatic_config(self.tariffs)
                self.refresh_discovery()
            elif sensor_due and active_devices != self.intelligent_config_devices:
                # The set of live, non-suspended Intelligent devices has moved - a second EV
                # registered on the account, one deregistered, or the customer suspended one in
                # favour of another. Left alone, the car slots keep watching the old device's
                # dispatch sensor and Predbat never sees the live IOG window (issue #4648).
                self.log("OctopusAPI: Live intelligent devices changed from {} to {}, reconfiguring car slots".format(self.intelligent_config_devices, active_devices))
                self.automatic_config(self.tariffs)
                self.refresh_discovery()
            elif sensor_due and getattr(self.base, "car_slot_owner", None) != self.intelligent_config_owner:
                slot_owner = getattr(self.base, "car_slot_owner", None)
                if self.car_slots_released_to_us(slot_owner, active_devices):
                    # Another component has given the car slots up - the Ohme component does once it
                    # finds Octopus Intelligent is driving the car and not the charger (#5402). The
                    # device set has not moved, so nothing else would wire them
                    self.log("OctopusAPI: Car slots released by the {} component, reconfiguring car slots".format(self.intelligent_config_owner))
                    self.automatic_config(self.tariffs)
                    self.refresh_discovery()
                else:
                    # Taken by another component, or given up with nothing here to wire them to: note
                    # the owner and leave the wiring to whoever has it
                    self.intelligent_config_owner = slot_owner

        # Unconditional and outside the "if self.automatic:" block above (unlike the two calls
        # inside it, which exist only to refresh the report in the SAME cycle a wiring change
        # happens): those three call sites beside automatic_config() cover a stable installation's
        # ongoing life, but every one of them is reachable only from a narrow, one-off condition
        # ("first", an intelligent-device-set change, a tariff-structure change) or is itself
        # gated on self.automatic. For a stable installation - one EV, an unchanging tariff - none
        # of those conditions is ever true again after startup, so a build_discovery() failure on
        # that very first call would otherwise never be retried for the life of the process, and
        # an installation running octopus_automatic: false would never be reported on at all - even
        # though self.tariffs, self.mpan, the intelligent-device data and the entities this reports
        # against are all populated regardless of that flag (self.automatic gates only
        # automatic_config()'s own apps.yaml wiring, referenced nowhere else in this file). Placed
        # here, at the end of every cycle, sensor_due has always already been true at least once
        # this cycle by the time this runs (guaranteed on the first cycle, since sensor_due = first
        # or ...), so entity publication has already happened before this executes. The extra call
        # is a cheap no-op once the rebuilt report matches the last one filed; an empty or partial
        # snapshot taken too early self-corrects once real tariff/device data lands, because that
        # changes the report - see ComponentBase.refresh_discovery().
        self.refresh_discovery()

        return True

    async def async_update_billing(self, first):
        """Read the half-hourly billing for the modelled import/export MPANs when due, and publish sensor.predbat_billing.

        Only the MPANs Predbat takes its rates from are read, so another meter on the account can't
        inflate the bill or hide a day. The first run publishes the restored cache without reading anything.
        """
        import_mpan = (self.tariffs.get("import") or {}).get("mpan")
        if not import_mpan:
            return
        now_utc = datetime.now(timezone.utc)
        self.billing.random_delay = self.get_arg("plan_random_delay", 0) > 0
        # Weekend Happy Hours are billed at the full rate and refunded later as an account credit
        self.billing.credits_account = self.account_id
        self.billing.credit_events = self.billing_credit_events()
        # The first run only publishes what was cached, keeping a restart free of API calls; the read follows a cycle later
        if not first and self.billing.due(now_utc):
            export_mpan = (self.tariffs.get("export") or {}).get("mpan")
            mpans = {"import": (self.account_id, import_mpan), "export": (self.account_id, export_mpan) if export_mpan else None}
            await self.billing.read(self.async_graphql_query, mpans, now_utc, "octopus", app="octopus")
        elif first:
            self.billing.publish("octopus", now_utc, app="octopus")

    def billing_credit_events(self):
        """The joined Weekend Happy Hours, as {"start", "end"} UTC slot keys, whose billed import Octopus refunds later as a credit.

        A joined event's own eventType is used, falling back to the events list's, as get_saving_session_data() does.
        """
        event_type = {event.get("id"): event.get("eventType") for event in (self.saving_sessions or {}).get("events", []) or [] if event}
        spans = []
        for event in ((self.saving_sessions or {}).get("account", {}) or {}).get("joinedEvents", []) or []:
            if not event or (event.get("eventType") or event_type.get(event.get("eventId"))) != "WEEKEND_HAPPY_HOUR":
                continue
            start = billing_slot_key(event.get("startAt"))
            end = billing_slot_key(event.get("endAt"))
            if start and end and start < end:
                spans.append({"start": start, "end": end})
        return spans

    async def final(self):
        """
        Final cleanup before stopping
        """
        self.billing.stop()
        await self.api.async_close()

    async def process_commands(self, account_id):
        """
        Process queued commands
        """
        commands = self.commands[:]
        self.commands = []
        done_command = False
        for command in commands:
            command_name = command.get("command", "")
            if command_name == "set_intelligent_target_percentage":
                value = command.get("value", None)
                device_id = command.get("device_id", None)
                await self.async_set_intelligent_target_schedule(account_id, target_percentage=int(value), device_id=device_id)
                done_command = True
            elif command_name == "set_intelligent_target_time":
                value = command.get("value", None)
                device_id = command.get("device_id", None)
                await self.async_set_intelligent_target_schedule(account_id, target_time=value, device_id=device_id)
                done_command = True
            elif command_name == "set_intelligent_smart_control":
                # A newer change for the same device, made while this batch was being sent, replaces this one
                if not any(self.is_smart_control_command(queued, command.get("device_id", None)) for queued in self.commands):
                    await self.async_set_intelligent_smart_control(command.get("device_id", None), command.get("value", True))
                done_command = True
            elif command_name == "join_saving_session_event":
                event_code = command.get("event_code", None)
                await self.async_join_saving_session_events(self.account_id, event_code)
                done_command = True
        return done_command

    def get_tariff_cache_key(self, tariff_data):
        """
        Generate cache key for a tariff based on product_code and tariff_code
        Returns: filename safe string like "AGILE-FLEX-22-11-25_E-1R-AGILE-FLEX-22-11-25-C"
        """
        product_code = tariff_data.get("productCode", "unknown")
        tariff_code = tariff_data.get("tariffCode", "unknown")
        # Sanitize for filesystem safety
        key = f"{product_code}_{tariff_code}".replace("/", "_").replace("\\", "_")
        return key

    def decode_kraken_token_expiry(self, token):
        """
        Extract expiration timestamp from Kraken JWT token without verification.
        Returns datetime object if successful, None otherwise.
        """
        import base64

        if not token:
            return None

        try:
            parts = token.split(".")
            if len(parts) != 3:
                return None

            # Decode payload (add padding if needed)
            payload = parts[1] + "=" * (4 - len(parts[1]) % 4)
            payload_decoded = json.loads(base64.urlsafe_b64decode(payload))

            if "exp" in payload_decoded:
                return datetime.fromtimestamp(payload_decoded["exp"])
            return None
        except Exception as e:
            self.log(f"Warn: OctopusAPI: Failed to decode Kraken token expiry: {e}")
            return None

    async def load_octopus_cache(self):
        """Load the octopus user cache via the storage component, normalising missing fields."""
        data = await self.storage.load("octopus_user", "account") if self.storage else None
        if data:
            self.account_data = data.get("account_data", {})
            self.saving_sessions = data.get("saving_sessions", {})
            self.intelligent_devices = data.get("intelligent_devices", {})
            self.graphql_token = data.get("kraken_token")
            self.tariff_fetched_at = data.get("tariff_fetched_at")
            self.device_fetched_at = data.get("device_fetched_at")
            self.update_success_timestamp()

        self.tariffs = {}
        if self.account_data is None:
            self.account_data = {}
        if self.saving_sessions is None:
            self.saving_sessions = {}
        if not isinstance(self.intelligent_devices, dict):
            self.intelligent_devices = {}

    async def save_octopus_cache(self):
        """Save the octopus user cache (account data, tokens, sessions, devices) via the storage component."""
        octopus_cache = {
            "account_data": self.account_data,
            "saving_sessions": self.saving_sessions,
            "intelligent_devices": self.intelligent_devices,
            "kraken_token": self.graphql_token,
            "tariff_fetched_at": self.tariff_fetched_at,
            "device_fetched_at": self.device_fetched_at,
        }
        if self.storage:
            await self.storage.save("octopus_user", "account", octopus_cache, format="yaml", expiry=datetime.now(timezone.utc) + timedelta(days=7))

    def get_tariff(self, tariff_type):
        if tariff_type in self.tariffs:
            return self.tariffs[tariff_type]
        return None

    async def async_find_tariffs(self):
        """
        Find the tariffs for the account
        """
        self.log("OctopusAPI: Find tariffs account data {}".format(self.account_data))
        if not self.account_data:
            return self.tariffs

        now = datetime.now()

        tariffs = {}
        gas = self.account_data.get("account", {}).get("gasAgreements", [])
        electric = self.account_data.get("account", {}).get("electricityAgreements", [])
        for agreement in electric + gas:
            meterpoint = agreement.get("meterPoint", {})
            meters = meterpoint.get("meters", [])
            agreements = meterpoint.get("agreements", [])
            isActiveMeter = False
            isImport = False
            isExport = False
            isGas = False
            deviceID_import = None
            deviceID_export = None
            deviceID_gas = None
            for meter in meters:
                activeFrom = parse_date(meter.get("activeFrom", None))
                activeTo = parse_date(meter.get("activeTo", None))
                isActiveMeter = is_active(now, activeFrom, activeTo)
                if isActiveMeter:
                    if meter.get("smartImportElectricityMeter", None):
                        isImport = True
                        deviceID_import = meter.get("smartImportElectricityMeter", {}).get("deviceId", None)
                        self.log("OctopusAPI: Found active import meter with device ID {}".format(deviceID_import))
                        if not self.mpan:
                            self.mpan = meterpoint.get("mpan")
                            if self.mpan:
                                self.log("OctopusAPI: Found MPAN {}".format(self.mpan[:4] + "..." + self.mpan[-4:] if len(self.mpan) > 8 else self.mpan))
                    if meter.get("smartExportElectricityMeter", None):
                        isExport = True
                        deviceID_export = meter.get("smartExportElectricityMeter", {}).get("deviceId", None)
                        self.log("OctopusAPI: Found active export meter with device ID {}".format(deviceID_export))
                    if meter.get("smartGasMeter", None):
                        isGas = True
                        deviceID_gas = meter.get("smartGasMeter", {}).get("deviceId", None)
                        self.log("OctopusAPI: Found active gas meter with device ID {}".format(deviceID_gas))
                    break
            isActiveAgreement = False
            tariffCode = None
            productCode = None
            for this_agreement in agreements:
                tariff = this_agreement.get("tariff", {})
                validFrom = parse_date_time(this_agreement.get("validFrom", None))
                validTo = parse_date_time(this_agreement.get("validTo", None))
                isActiveAgreement = is_active(self.now_utc_exact, validFrom, validTo)
                if isActiveAgreement:
                    tariffCode = tariff.get("tariffCode", None)
                    productCode = tariff.get("productCode", None)
                    break
            isExportTariffCode = bool(tariffCode) and ("OUTGOING" in tariffCode or "EXPORT" in tariffCode)
            # An export agreement goes live as soon as the customer signs up, but Octopus can take a while to
            # attach the physical meter to the new export MPAN, so the meterPoint arrives with meters: [] (GH#5595).
            # Rates come from the public products API, so the tariff is usable without a device ID. Import and gas
            # meterPoints with no meters are still skipped - there an empty list more likely means a closed supply.
            isUnmeteredExport = not meters and isActiveAgreement and isExportTariffCode
            if isUnmeteredExport:
                isExport = True
                export_mpan = meterpoint.get("mpan") or ""
                self.log(
                    "Warn: OctopusAPI: Export agreement {} on MPAN {} has no meter attached yet - using the tariff rates, but Octopus may not be metering/paying export until the meter is linked".format(
                        tariffCode, export_mpan[:4] + "..." + export_mpan[-4:] if len(export_mpan) > 8 else export_mpan
                    )
                )
            if (isActiveMeter or isUnmeteredExport) and isActiveAgreement:
                if not isImport and not isExport and not isGas:
                    if isExportTariffCode:
                        isExport = True
                        deviceID_export = None
                        self.log("OctopusAPI: No export meter found but tariff code indicates export, treating as export tariff with device ID None")
                # Each agreement carries its own supply point: an export agreement is a SEPARATE
                # meterPoint with a different MPAN from the import one, and self.mpan only ever
                # holds the import MPAN (set above, first active import meter wins). Recorded per
                # direction so build_discovery() can give each meter record its own identity rather
                # than publishing the import MPAN as the export meter's - which also gave the two
                # records the same device_id. None for gas: a gas meterPoint is keyed by MPRN.
                agreement_mpan = meterpoint.get("mpan")
                if isImport:
                    self.log("OctopusAPI: Adding import tariff with code {} product {} device ID {}".format(tariffCode, productCode, deviceID_import))
                    tariffs["import"] = {"tariffCode": tariffCode, "productCode": productCode, "deviceID": deviceID_import, "mpan": agreement_mpan}
                    tariffs["import"]["data"] = self.tariffs.get("import", {}).get("data", None)
                    tariffs["import"]["standing"] = self.tariffs.get("import", {}).get("standing", None)
                if isExport:
                    self.log("OctopusAPI: Adding export tariff with code {} product {} device ID {}".format(tariffCode, productCode, deviceID_export))
                    tariffs["export"] = {"tariffCode": tariffCode, "productCode": productCode, "deviceID": deviceID_export, "mpan": agreement_mpan}
                    tariffs["export"]["data"] = self.tariffs.get("export", {}).get("data", None)
                    tariffs["export"]["standing"] = self.tariffs.get("export", {}).get("standing", None)
                if isGas:
                    self.log("OctopusAPI: Adding gas tariff with code {} product {} device ID {}".format(tariffCode, productCode, deviceID_gas))
                    tariffs["gas"] = {"tariffCode": tariffCode, "productCode": productCode, "deviceID": deviceID_gas}
                    tariffs["gas"]["data"] = self.tariffs.get("gas", {}).get("data", None)
                    tariffs["gas"]["standing"] = self.tariffs.get("gas", {}).get("standing", None)
        self.tariffs = tariffs

        # Re-run automatic config if the tariff structure has changed (e.g. an export agreement became active) since
        # automatic_config() last ran. Comparing with the tariffs it was given, not the previous fetch, also wires the rates
        # when the first account fetch failed: the first-cycle configure then ran with no tariffs, and the later empty ->
        # populated change must still reconfigure, or every plan fails with "Import rates are all zero" until a restart
        # (GH#5994). Until it has run at all - on a healthy boot the first fetch comes before run()'s first-cycle configure -
        # there is nothing to compare with, and that configure follows anyway.
        new_tariff_keys = set(self.tariffs.keys())
        configured_keys = self.automatic_config_tariff_keys
        if self.automatic and configured_keys is not None and new_tariff_keys != configured_keys:
            self.log("OctopusAPI: Tariff structure changed from {} to {}, reconfiguring".format(configured_keys, new_tariff_keys))
            self.automatic_config(self.tariffs)
            self.refresh_discovery()

        return self.tariffs

    async def async_update_intelligent_devices(self, account_id):
        """
        Update the intelligent device
        """
        import_tariff = self.tariffs.get("import", {})
        tariffCode = import_tariff.get("tariffCode", "")
        if not self.is_intelligent_go_tariff(tariffCode):
            return
        deviceID = import_tariff.get("deviceID", None)
        if deviceID:
            intelligent_devices = await self.async_get_intelligent_devices(account_id, deviceID)
            # None means the poll failed, so keep what we have. {} means the poll succeeded and the
            # account has no live EV devices left - the electricity meter stays in the devices list
            # after the last EV is deregistered, so that is a real removal and must be pruned or the
            # dead device stays wired to a car slot forever.
            if intelligent_devices is not None:
                # Update existing intelligent devices with new dispatch data.
                # Always call fetch_previous_dispatch when completed dispatches are available to merge historical data.
                for device_id in intelligent_devices:
                    device = intelligent_devices[device_id]
                    self.apply_smart_control_pending(device_id, device)
                    if "completed_dispatches" in device:
                        self.intelligent_devices[device_id] = device
                        await self.fetch_previous_dispatch(device_id)
                    elif device_id not in self.intelligent_devices:
                        # First time seeing this device with no completed dispatches yet
                        self.intelligent_devices[device_id] = device

                # Drop devices that Octopus no longer returns as LIVE. Without this a device that
                # is deregistered/replaced (e.g. a re-paired charger leaving a stale registration
                # behind - invisible in the Octopus app but still present via the API at some point
                # in the past) stays cached and republished forever, permanently occupying a car
                # slot and holding num_cars up even though only one real device remains.
                # Not when the devices list failed and the known devices were refreshed instead: that
                # says nothing about which are still there.
                removed = [] if self.intelligent_device_list_failed else sorted(set(self.intelligent_devices) - set(intelligent_devices))
                for device_id in removed:
                    self.log("OctopusAPI: Intelligent device {} no longer live, removing".format(device_id))
                    del self.intelligent_devices[device_id]
        return self.intelligent_devices

    def suffix_to_device_id(self, suffix):
        """
        Convert an index suffix back to a device ID
        E.g. "12345" -> "smart-meter-12345"
        This is a best-effort approach based on the assumption that the device ID ends with the suffix after a hyphen
        """
        for device_id in self.intelligent_devices:
            if device_id.endswith(suffix):
                return device_id
        return None

    def device_id_to_index_suffix(self, device_id):
        """
        Convert a device ID to an index suffix for entity naming
        E.g. "smart-meter-12345" -> "12345"
        """
        if "-" in device_id:
            return device_id.split("-")[-1]
        else:
            return device_id

    async def fetch_previous_dispatch(self, device_id):
        intelligent_device = self.intelligent_devices.get(device_id, None)
        if intelligent_device is None:
            return

        index_suffix = self.device_id_to_index_suffix(device_id)

        # Get current completed dispatches from the device data
        current_completed = intelligent_device.get("completed_dispatches", [])
        if not current_completed or not isinstance(current_completed, list):
            current_completed = []

        # Merge old dispatches with current completed dispatches, avoiding duplicates based on start time
        entity_id = self.get_entity_name("binary_sensor", "intelligent_dispatch", index=index_suffix)
        old_dispatches = self.get_state_wrapper(entity_id, attribute="completed_dispatches", default=[])
        if old_dispatches and isinstance(old_dispatches, list):
            for dispatch in old_dispatches:
                if isinstance(dispatch, dict):
                    already_exists = False
                    for current in current_completed:
                        current_start = parse_date_time(current.get("start", None))
                        dispatch_start = parse_date_time(dispatch.get("start", None))
                        if dispatch_start == current_start:
                            already_exists = True
                    if not already_exists and dispatch.get("start", None) and dispatch.get("end", None) and dispatch.get("charge_in_kwh", None):
                        current_completed.append(dispatch)

        # Remove any duplicates, give priority to those with a location set
        unique_dispatches = {}
        for dispatch in current_completed:
            start = dispatch.get("start", None)
            if start:
                key = start
                dispatch_location = dispatch.get("location") or dispatch.get("meta", {}).get("location")
                existing_location = unique_dispatches[key].get("location") or unique_dispatches[key].get("meta", {}).get("location") if key in unique_dispatches else None
                if key not in unique_dispatches or (dispatch_location and not existing_location):
                    unique_dispatches[key] = dispatch
        current_completed = list(unique_dispatches.values())
        current_completed = sorted([x for x in current_completed if x.get("start")], key=lambda x: parse_date_time(x.get("start")))
        # Prune completed dispatches for results older than 5 days
        current_completed = [x for x in current_completed if x.get("start") and parse_date_time(x.get("start")) > self.now_utc_exact - timedelta(days=5)]
        intelligent_device["completed_dispatches"] = current_completed

    def join_saving_session_event(self, event_code):
        """
        Join a saving session event
        """
        self.commands.append({"command": "join_saving_session_event", "event_code": event_code})

    async def async_set_intelligent_target_schedule(self, account_id, device_id, target_percentage=None, target_time=None):
        """
        Set the intelligent target schedule
        """
        devices = self.get_intelligent_devices()
        if not devices:
            self.log("Warn: OctopusAPI: Try to set target schedule, but no intelligent device found")
            return
        device = devices.get(device_id, None)
        if device:
            daysOfWeek = ["MONDAY", "TUESDAY", "WEDNESDAY", "THURSDAY", "FRIDAY", "SATURDAY", "SUNDAY"]
            if target_time is None:
                target_time = self.get_intelligent_target_time(device_id)
            if target_time and len(target_time) > 5:
                target_time = target_time[:5]  # HH:MM format
            if target_percentage is None:
                target_percentage = self.get_intelligent_target_soc(device_id)
            self.log("OctopusAPI: Setting intelligent target device_id {} schedule time {} percentage {}".format(device_id, target_time, target_percentage))
            schedule = ", ".join(list(map(lambda day: intelligent_settings_mutation_schedule.format(day_of_week=day, target_percentage=target_percentage, target_time=target_time), daysOfWeek)))
            await self.async_graphql_query(intelligent_settings_mutation.format(device_id=device_id, schedules=schedule), "set-intelligent-target-time", returns_data=False)

            # Update cached data
            device["weekend_target_time"] = target_time
            device["weekend_target_soc"] = target_percentage
            device["weekday_target_time"] = target_time
            device["weekday_target_soc"] = target_percentage
        else:
            self.log("Warn: OctopusAPI: Try to set target schedule, but no intelligent device ID {} found".format(device_id))

    async def async_set_intelligent_smart_control(self, device_id, enabled):
        """
        Turn Octopus Smart Control on (UNSUSPEND) or off (SUSPEND) for an intelligent device, and show it on the switch
        once Octopus accepts it. If Octopus rejects it the switch is left as it was.

        It is sent even when the device already shows the asked-for state: that state can be up to a poll old, so
        skipping it could drop a change the user really asked for.
        """
        device = self.intelligent_devices.get(device_id)
        if not device:
            self.log("Warn: OctopusAPI: Try to set Smart Control, but no intelligent device ID {} found".format(device_id))
            return False
        action = "UNSUSPEND" if enabled else "SUSPEND"
        self.log("OctopusAPI: Setting Smart Control {} for intelligent device {}".format(action, device_id))
        try:
            result = await self.async_graphql_query(intelligent_smart_control_mutation.format(device_id=device_id, action=action), "set-intelligent-smart-control", returns_data=False)
        except Exception as error:  # pylint: disable=broad-exception-caught
            self.log("Warn: OctopusAPI: Smart Control {} for intelligent device {} raised {}".format(action, device_id, error))
            result = None
        if not result or result.get("updateDeviceSmartControl") is None:
            self.log("Warn: OctopusAPI: Failed to {} Smart Control for intelligent device {}, the switch stays as it was".format(action, device_id))
            self.publish_smart_control_switch(device_id, device)
            return False
        device["suspended"] = not enabled
        self.smart_control_pending[device_id] = (not enabled, datetime.now() + timedelta(seconds=SMART_CONTROL_PENDING_SECONDS))
        self.publish_smart_control_switch(device_id, device)
        return True

    async def async_join_saving_session_events(self, account_id, event_code):
        """
        Join the saving session events

        The "joined" notification is sent here, not by the caller that triggers this (the
        select-entity join path in fetch_octopus_sessions()), because this is the only point
        where the real GraphQL result is known - the select-entity write just queues this call
        for a later cycle, so notifying at write time would claim success before the join has
        even been attempted (issue #4593).
        """
        if event_code:
            # Join the saving sessions
            self.log("OctopusAPI: Joining saving session event {}".format(event_code))
            result = await self.async_graphql_query(octoplus_saving_session_join_mutation.format(account_id=account_id, event_code=event_code), "join-saving-session-event", returns_data=False, use_backend=True)
            join_info = result.get("joinSavingSessionsEvent") if isinstance(result, dict) else None
            joined_codes = join_info.get("joinedEventCodes") if isinstance(join_info, dict) else None
            if joined_codes and event_code in joined_codes:
                if self.get_arg("set_event_notify"):
                    self.call_notify("Predbat: Joined Octopus saving event {}".format(event_code))
            elif result is None:
                self.log("Warn: OctopusAPI: Failed to join saving session event {}".format(event_code))
            else:
                self.log("Warn: OctopusAPI: Join did not confirm event {} was joined: {}".format(event_code, result))
            # Re-fetch the saving sessions if we have joined any
            self.saving_sessions = await self.async_get_saving_sessions(account_id)

    def car_slots_released_to_us(self, slot_owner, active_devices):
        """
        Has another component given up the car slots for this one to wire to its own dispatches.

        Only when there is something to wire them to: a live, non-suspended Intelligent device on a
        tariff that is still Intelligent. A component also lets go when there are no dispatches to
        be had from anyone - every device suspended, or the tariff no longer Intelligent, where
        self.intelligent_devices is not refreshed and still holds the old device - and has then
        wired the slots to something of its own, which must not be overwritten or cleared (#5405 review).
        """
        if slot_owner and slot_owner != "octopus":
            return False
        if not active_devices:
            return False
        return self.is_intelligent_go_tariff(self.tariffs.get("import", {}).get("tariffCode"))

    def get_active_intelligent_device_ids(self):
        """
        Return the sorted list of live intelligent device IDs that are not suspended.

        This is exactly the set automatic_config() wires car slots to, so run() can compare it
        against the wiring it built last time and re-run the wiring when the account changes.
        """
        return sorted(device_id for device_id, device in self.intelligent_devices.items() if not device.get("suspended"))

    def get_intelligent_devices(self):
        """
        Get the intelligent device
        """
        return self.intelligent_devices

    def get_intelligent_completed_dispatches(self, device_id):
        """
        Get the completed intelligent dispatches
        """
        devices = self.get_intelligent_devices()
        completed_dispatches = []
        if devices:
            device = devices.get(device_id, None)
            if device:
                completed_dispatches = device.get("completed_dispatches", [])
        return completed_dispatches

    def get_intelligent_planned_dispatches(self, device_id):
        """
        Get the intelligent dispatches
        """
        devices = self.get_intelligent_devices()
        planned_dispatches = []
        if devices:
            device = devices.get(device_id, None)
            if device:
                planned_dispatches = device.get("planned_dispatches", [])
        return planned_dispatches

    def get_intelligent_vehicle(self, device_id):
        """
        Get the intelligent vehicle
        """
        vehicle = {}

        devices = self.get_intelligent_devices()
        if devices:
            device = devices.get(device_id, None)
            if device:
                vehicle["vehicleBatterySizeInKwh"] = device.get("vehicle_battery_size_in_kwh", None)
                vehicle["chargePointPowerInKw"] = device.get("charge_point_power_in_kw", None)
                vehicle["weekdayTargetTime"] = device.get("weekday_target_time", None)
                vehicle["weekdayTargetSoc"] = device.get("weekday_target_soc", None)
                vehicle["weekendTargetTime"] = device.get("weekend_target_time", None)
                vehicle["weekendTargetSoc"] = device.get("weekend_target_soc", None)
                vehicle["minimumSoc"] = device.get("minimum_soc", None)
                vehicle["maximumSoc"] = device.get("maximum_soc", None)
                vehicle["suspended"] = device.get("suspended", None)
                vehicle["model"] = device.get("model", None)
                vehicle["provider"] = device.get("provider", None)
                vehicle["status"] = device.get("status", None)
                # Remove None's from the dictionary
                vehicle = {k: v for k, v in vehicle.items() if v is not None}

        return vehicle

    def get_intelligent_battery_size(self, device_id):
        """
        Get the intelligent battery sizes
        """
        devices = self.get_intelligent_devices()
        if devices:
            device = devices.get(device_id, None)
            if device:
                return device.get("vehicle_battery_size_in_kwh", None)
        return None

    def get_intelligent_target_time(self, device_id):
        """
        Get the intelligent target times
        """
        devices = self.get_intelligent_devices()
        if devices:
            device = devices.get(device_id, None)
            if device:
                is_weekend = self.now_utc_exact.weekday() >= 5
                return device.get("weekday_target_time" if not is_weekend else "weekend_target_time", None)
        else:
            return None

    def get_intelligent_target_soc(self, device_id):
        """
        Get the intelligent target socs
        """
        devices = self.get_intelligent_devices()
        if devices:
            device = devices.get(device_id, None)
            if device:
                is_weekend = self.now_utc_exact.weekday() >= 5
                return device.get("weekday_target_soc" if not is_weekend else "weekend_target_soc", None)
        else:
            return None

    def get_entity_name(self, root, suffix, index=""):
        """
        Get the entity name
        """
        if index:
            entity_name = root + "." + self.prefix + "_octopus_" + self.account_id.replace("-", "_") + "_" + suffix + "_" + index
        else:
            entity_name = root + "." + self.prefix + "_octopus_" + self.account_id.replace("-", "_") + "_" + suffix
        entity_name = entity_name.lower()
        return entity_name

    def get_saving_session_data(self):
        """
        Get the saving sessions data
        """
        return_joined_events = []
        return_available_events = []

        available_events = self.saving_sessions.get("events", [])
        joined_events = self.saving_sessions.get("account", {}).get("joinedEvents", [])
        has_joined = self.saving_sessions.get("account", {}).get("hasJoinedCampaign", False)
        joined_ids = {}
        event_reward = {}
        event_code = {}
        event_type = {}

        # Default saving session rate in octopoints/kWh
        # octopus_saving_session_rate is in p/kWh, convert to octopoints
        octopoints_per_penny = self.get_arg("octopus_saving_session_octopoints_per_penny", 8)
        default_rate_pence = self.get_arg("octopus_saving_session_rate", 100.0)  # 100p/kWh default
        default_octopoints = default_rate_pence * octopoints_per_penny

        if not has_joined:
            self.log("OctopusAPI: User has not joined Octopus saving sessions campaign")
            available_events = []

        # Some saving sessions are only valid for specific NESO grid regions - Octopus still lists
        # them as available to every account regardless of region, so joining one the account isn't
        # eligible for is rejected by the API (matches BottleCapDave/HomeAssistant-OctopusEnergy#1737).
        # An empty/missing targetRegion means the event is nationwide, not region-restricted.
        account_region_id = (self.saving_sessions.get("account", {}) or {}).get("signedUpMeterPoint", {}) or {}
        account_region_id = account_region_id.get("regionId", None)

        for event in joined_events:
            event_id = event.get("eventId", None)
            if event_id:
                joined_ids[event_id] = True

        for event in available_events:
            start = event.get("startAt", None)
            end = event.get("endAt", None)
            event_id = event.get("id", None)
            code = event.get("code", None)
            reward = event.get("rewardPerKwhInOctoPoints", None)
            if reward is None:
                reward = default_octopoints
            if event_id:
                event_reward[event_id] = reward
                event_code[event_id] = code
                event_type[event_id] = event.get("eventType", None)
            # A Weekend Happy Hour cannot be joined through the API - Octopus either allocates one
            # or the user books it on the website - so listing it as available only produces join
            # attempts the API rejects (#4593/#4595) and clutters the join selector with options
            # that cannot be selected. BottleCapDave's integration stopped passing these through in
            # v19.0.1 for the same reason; match that. The reward/code/type maps are populated above
            # first, because a joined Happy Hour whose own record has no eventType (an older cached
            # response) takes its type from this list.
            if event.get("eventType", None) == "WEEKEND_HAPPY_HOUR":
                # Logged once an hour per event (by id, so events with no code are told apart): the event list is re-read every poll
                self.log_gate.log(self.log, "happy-hour", (event_id, code), ["OctopusAPI: Not offering Weekend Happy Hour event code {} as available - it cannot be joined through the API".format(code)], None)
                continue
            target_regions = [region.get("regionId") for region in (event.get("targetRegion", None) or []) if region]
            if target_regions and account_region_id not in target_regions:
                self.log("OctopusAPI: Skipping saving event code {} - not eligible for account region {} (event targets regions {})".format(code, account_region_id, target_regions))
                continue
            if start and end and event_id not in joined_ids:
                endDataTime = parse_date_time(end)
                if endDataTime > self.now_utc_exact:
                    return_available_events.append({"start": start, "end": end, "octopoints_per_kwh": reward, "code": code, "id": event_id, "event_type": event.get("eventType", None)})

        for event in joined_events:
            start = event.get("startAt", None)
            end = event.get("endAt", None)
            event_id = event.get("eventId", None)
            reward = event_reward.get(event_id, None)
            if reward is None:
                reward = default_octopoints  # Inject default when API doesn't provide reward
            if start and end:
                joined_event = {
                    "start": start,
                    "end": end,
                    "octopoints_per_kwh": reward,
                    "id": event_id,
                    "code": event_code.get(event_id, None),
                    "event_type": event.get("eventType", None) or event_type.get(event_id, None),
                }
                # Only a feed that reports awards lists one, null until Octopus posts it (the History view counts those as pending)
                if "rewardGivenInOctoPoints" in event:
                    joined_event["rewarded_octopoints"] = event.get("rewardGivenInOctoPoints")
                return_joined_events.append(joined_event)

        saving_attributes = {"friendly_name": "Octopus Intelligent Saving Sessions", "icon": "mdi:currency-usd", "joined_events": return_joined_events, "available_events": return_available_events}

        # Check if currently in an active saving session
        # Handle both old API keys (start/end) and new API keys (startAt/endAt)
        # A joined Weekend Happy Hour is free electricity, not a turn-down session - the planner prices it as a
        # free slot (fetch_octopus_sessions), so it must not assert the saving session sensor either (#5615).
        # The joined event's own eventType is used, falling back to the events list. Events whose type is
        # absent or unresolvable still count, matching the planner's fall-through.
        active_event = False
        for event in joined_events:
            if (event.get("eventType", None) or event_type.get(event.get("eventId", None), None)) == "WEEKEND_HAPPY_HOUR":
                continue
            start = event.get("startAt", event.get("start", None))
            end = event.get("endAt", event.get("end", None))
            if start and end:
                try:
                    start_dt = parse_date_time(start)
                    end_dt = parse_date_time(end)
                    if start_dt <= self.now_utc_exact and end_dt > self.now_utc_exact:
                        active_event = True
                        break
                except (ValueError, TypeError):
                    pass
        self.dashboard_item(self.get_entity_name("binary_sensor", "saving_session"), "on" if active_event else "off", attributes=saving_attributes, app="octopus")

        # Create joiner dropdown for available events
        possible_codes = []
        for event in available_events:
            code = event.get("code", None)
            if code:
                possible_codes.append(code)
        self.dashboard_item(self.get_entity_name("select", "saving_session_join"), "", attributes={"options": possible_codes, "friendly_name": "Join Octopus Saving Session Event", "icon": "mdi:currency-usd"}, app="octopus")

        # Publish free electricity events from flexibility API
        free_electric_events = []
        for event in self.free_electricity_events:
            start = event.get("startAt")
            end = event.get("endAt")
            code = event.get("code")
            if start and end:
                free_electric_events.append({"start": start, "end": end, "code": code, "rate": 0})
        free_attributes = {"friendly_name": "Octopus Free Electricity Sessions", "icon": "mdi:flash", "events": free_electric_events}
        active_free_event = False
        for event in free_electric_events:
            start = event.get("start")
            end = event.get("end")
            if start and end:
                try:
                    start_dt = parse_date_time(start)
                    end_dt = parse_date_time(end)
                    if start_dt <= self.now_utc_exact and end_dt > self.now_utc_exact:
                        active_free_event = True
                        break
                except (ValueError, TypeError):
                    pass
        self.dashboard_item(self.get_entity_name("sensor", "free_electricity"), "on" if active_free_event else "off", attributes=free_attributes, app="octopus")

        return return_available_events, return_joined_events

    def automatic_config(self, tariffs):
        """
        Automatic configuration of entities
        """
        self.log("OctopusAPI: Automatic configuration of entities")
        previous_tariff_keys = self.automatic_config_tariff_keys or set()
        self.automatic_config_tariff_keys = set(tariffs)
        # An export or gas agreement that has ended drops out of the tariffs, and its rates sensor is no longer
        # published, so clear its setting - otherwise the plan keeps replicating its last rates until a restart (GH#6493).
        # Only clear what is still this component's own wiring. Import is left alone: without it there is no plan.
        for tariff in sorted({"export", "gas"} & (previous_tariff_keys - self.automatic_config_tariff_keys)):
            arg = "metric_octopus_{}".format(tariff)
            if self.get_arg(arg, default=None, indirect=False) == self.get_entity_name("sensor", tariff + "_rates"):
                self.log("OctopusAPI: The {} tariff has ended, clearing {}".format(tariff, arg))
                self.set_arg(arg, None)
        self.set_arg("octopus_saving_session", self.get_entity_name("binary_sensor", "saving_session"))
        self.set_arg("octopus_saving_session_join", self.get_entity_name("select", "saving_session_join"))
        self.set_arg("octopus_free_electricity", self.get_entity_name("sensor", "free_electricity"))
        for tariff in tariffs:
            # A rate source the user chose in apps.yaml that ranks below metric_octopus_xxx is kept, not out-ranked
            self.set_arg_unless_user_set("metric_octopus_{}".format(tariff), self.get_entity_name("sensor", tariff + "_rates"), rate_sources_below_octopus(tariff))
            if tariff == "import":
                # The standing charge is not a rate source, so it is wired whichever rate source the user chose; only a fixed value of their own (not the template's "re:" pattern) wins
                if not self.user_fixed_arg("metric_standing_charge"):
                    self.set_arg("metric_standing_charge", self.get_entity_name("sensor", tariff + "_standing"))
        devices = self.get_intelligent_devices()
        # Also enter this block when the device set has emptied, so the slot args are cleared rather
        # than left pointing at a device that no longer exists. Only once real devices have actually
        # been wired though - hence the truthiness test rather than an `is not None` one. The set
        # below is recorded on every call, including calls that wired nothing, so it is [] and not
        # None after the first run on an account with no devices; treating that as "previously
        # wired" would blank a user's own apps.yaml entries, which auto-discovery never touched.
        # Another component may have claimed the car slots - the Ohme component does when it is
        # set to take the Intelligent slots from the charger instead. This method re-runs whenever
        # the tariff or device set moves, so without this check it would quietly take them back.
        # The claim is on the ready time and charge limit only. The dispatch sensor is still wired
        # here: it is Octopus's record of what was dispatched, which the other component reads its
        # completed slots from while supplying the planned ones itself (#5413).
        slot_owner = getattr(self.base, "car_slot_owner", None)
        other_owner = bool(slot_owner and slot_owner != "octopus")
        if devices or self.intelligent_config_devices:
            # Suspended devices (e.g. an old/decommissioned charger still linked to the Octopus
            # account) aren't actively charging, so exclude them from the entity lists and from
            # the num_cars count below - otherwise a stale suspended device can silently push
            # num_cars past what Predbat actually supports (see fetch_config_options' clamp).
            active_devices = {device_id: device for device_id, device in devices.items() if not device.get("suspended")}
            slot_list = []
            smart_control_list = []
            ready_list = []
            limit_list = []
            # Sort so a given device always lands in the same car slot. The slot index is what
            # per-car settings (car_charging_battery_size, car_charging_limit, manual SoC,
            # exclusive) are keyed on, and self.intelligent_devices is in first-seen order - so
            # without this a device dropping out of one poll and returning on the next would
            # re-order the slots and silently apply one car's settings to another.
            for device_id in sorted(active_devices):
                index_suffix = self.device_id_to_index_suffix(device_id)
                slot_list.append(self.get_entity_name("binary_sensor", "intelligent_dispatch", index=index_suffix))
                smart_control_list.append(self.get_entity_name("switch", "intelligent_smart_charge", index=index_suffix))
                ready_list.append(self.get_entity_name("select", "intelligent_target_time", index=index_suffix))
                limit_list.append(self.get_entity_name("number", "intelligent_target_soc", index=index_suffix))
            # With no active device left the wiring is cleared - but only wiring that is still what
            # was put there from here. The slots are not claimed while nothing owns them, so another
            # component may have wired them to something of its own since: the Ohme component does,
            # to the charger's own schedule, when the device it was following is suspended
            current_slots = self.get_arg("octopus_intelligent_slot", default=None, indirect=False)
            if not active_devices and (not self.intelligent_config_slots or current_slots != self.intelligent_config_slots):
                self.log("OctopusAPI: No active intelligent devices, and the car slot wiring is not from here - leaving it alone")
            else:
                self.set_arg("octopus_intelligent_slot", slot_list)
                self.set_arg("octopus_intelligent_smart_control", smart_control_list)
                if other_owner:
                    self.log("OctopusAPI: Car ready time and charge limit are wired by the {} component, leaving them alone".format(slot_owner))
                else:
                    self.set_arg("octopus_ready_time", ready_list)
                    self.set_arg("octopus_charge_limit", limit_list)
                self.intelligent_config_slots = slot_list
                # Increase number of cars if we have more active devices than the current limit to ensure all devices can be configured
                num_cars = self.get_arg("num_cars", 0)
                if num_cars < len(active_devices):
                    self.set_arg("num_cars", len(active_devices))
                if active_devices:
                    self.log("OctopusAPI: Car slots wired to intelligent devices {}".format(sorted(active_devices)))
                else:
                    self.log("OctopusAPI: No active intelligent devices remain, cleared the car slot wiring")

        # Record the device set this wiring was built for so run() can spot it changing later
        self.intelligent_config_devices = self.get_active_intelligent_device_ids()
        # And who held the car slots, so run() can wire them once another component lets go of them
        self.intelligent_config_owner = slot_owner

    def _current_standing_charge_p(self, direction):
        """
        Today's standing charge for one tariff direction, in pence, or None if not yet fetched.

        Reuses _get_rate_for_time against the raw standing-charges list fetch_tariffs() already
        downloaded (self.tariffs[direction]["standing"]), rather than re-deriving it through
        get_octopus_rates_direct()'s minute_data() conversion - that helper always returns a
        number, falling back to an all-zero dict before any data has ever been fetched, and
        reporting a fabricated 0 as a real standing charge would be worse than reporting nothing.
        """
        standing = self.tariffs.get(direction, {}).get("standing")
        if not standing:
            return None
        return self._get_rate_for_time(standing, self.now_utc_exact)

    def build_discovery(self):
        """
        Describe the discovered Octopus meters, tariffs and intelligent-device cars for the discovery catalogue.

        One `meters` record per direction present in self.tariffs ("import", "export", "gas") -
        never a fixed list, since not every account has an export or gas agreement. Each direction
        uses ITS OWN agreement's mpan, recorded per direction by async_find_tariffs(): export is a
        separate supply point with a different MPAN, so taking self.mpan (the import one) for both
        published the import MPAN as the export meter's identity and gave the two records the same
        device_id. self.mpan is still the fallback for import alone, the one direction it is known
        to describe. mpan is only known for electricity (import/export); this component tracks no
        separate MPRN for gas, so a gas record's account_ids carries only the account id rather
        than mislabelling it with the electricity MPAN. Both mpan and account identify the customer rather than a
        product, so they go in account_ids, the container for account identifiers (published readable,
        like every identifier - see docs/discovery-catalogue.md). The tariff and product
        codes describe a publicly listed Octopus product rather than the customer, so they go in
        the clear, in the nested `tariff` sub-record's info container, alongside flags built from
        this component's own existing classifiers (is_intelligent_go_tariff, has_six_hour_cap) plus
        "agile" when the product code names an Agile product - so a future change to those
        classifiers is picked up here too, rather than a second copy of the same logic drifting out
        of step with the one automatic_config() and the rest of this component already use.
        standing_charge_p is today's standing charge in pence, reported only once it has actually
        been fetched.

        One `cars` record per ACTIVE (non-suspended) intelligent device: get_active_intelligent_device_ids()
        is the exact filter automatic_config() itself applies when wiring the car slots into
        apps.yaml, so the catalogue never lists a slot that is no longer being wired. Its four
        entities (octopus_intelligent_slot, octopus_intelligent_smart_control, octopus_ready_time,
        octopus_charge_limit - see OCTOPUS_CAR_ENTITY_SPEC) are included only when they actually exist in the state store:
        async_intelligent_update_sensor() publishes them per device, never as a fixed set, so the
        catalogue must not claim one exists that Home Assistant has never seen. Vehicle battery
        size and charge-point power are reported in ratings where Octopus's own vehicle/charger
        catalogue lookup found them. The Intelligent device id itself is carried in account_ids
        as well as in the device_id, labelling it as a UUID unique to this account's vehicle
        enrolment rather than a public product identifier.

        Reporting is independent of self.automatic: it records what Octopus's own account
        describes, not whether this component wired Predbat's apps.yaml to it - that distinction is
        what the report's own "automatic" flag is for, not a gate on reporting here. run() calls
        refresh_discovery() (which calls this) unconditionally once per cycle, in addition to
        beside each of automatic_config()'s own three call sites, so this genuinely is reached
        regardless of self.automatic - see run()'s own comment for why the automatic-gated call
        sites alone are not enough.
        """
        meters = []
        for direction, tariff in self.tariffs.items():
            tariff_code = tariff.get("tariffCode")
            product_code = tariff.get("productCode")
            mpan = tariff.get("mpan") if direction in ("import", "export") else None
            if not mpan and direction == "import":
                mpan = self.mpan
            record = {"device_id": "octopus:{}".format(mpan or direction), "direction": direction}

            account_ids = {}
            if mpan:
                account_ids["mpan"] = mpan
            if self.account_id:
                account_ids["account"] = self.account_id
            if account_ids:
                record["account_ids"] = account_ids

            info = {}
            if tariff_code:
                info["tariff_code"] = tariff_code
            if product_code:
                info["product_code"] = product_code
            flags = []
            if self.is_intelligent_go_tariff(tariff_code):
                flags.append("intelligent_go")
            if self.has_six_hour_cap(tariff_code):
                flags.append("six_hour_cap")
            if product_code and "AGILE" in product_code:
                flags.append("agile")
            tariff_record = {}
            if info:
                tariff_record["info"] = info
            if flags:
                tariff_record["flags"] = flags
            if tariff_record:
                record["tariff"] = tariff_record

            standing_charge_p = self._current_standing_charge_p(direction)
            if standing_charge_p is not None:
                record["ratings"] = {"standing_charge_p": standing_charge_p}

            meters.append(record)

        cars = []
        for device_id in self.get_active_intelligent_device_ids():
            device = self.intelligent_devices.get(device_id, {})
            index_suffix = self.device_id_to_index_suffix(device_id)
            # account_ids carries the Intelligent device id itself: it is a UUID assigned by Octopus to
            # this specific account's vehicle enrolment, not a public identifier like a tariff or
            # product code, so it is labelled as an account identifier alongside mpan/account above
            record = {"device_id": "octopus:{}".format(device_id), "account_ids": {"intelligent_device_id": device_id}}

            ratings = {}
            battery_size = device.get("vehicle_battery_size_in_kwh")
            if battery_size is not None:
                ratings["vehicle_battery_kwh"] = battery_size
            charge_point_power = device.get("charge_point_power_in_kw")
            if charge_point_power is not None:
                ratings["charge_point_power_kw"] = charge_point_power
            record["ratings"] = ratings

            record["entities"] = self.discovery_entities({name: {"entity_id": self.get_entity_name(domain, suffix, index=index_suffix), "domain": domain, "access": access} for name, (domain, suffix, access) in OCTOPUS_CAR_ENTITY_SPEC.items()})

            cars.append(record)

        return {"automatic": self.automatic, "meters": meters, "cars": cars, "programmes": self._discovery_programmes(meters)}

    def _discovery_programmes(self, meters):
        """The Octoplus flexibility programmes the account is in, for the discovery catalogue.

        saving_session: the account has joined the Saving Sessions campaign (hasJoinedCampaign, which the
        cache restores across a restart). free_electricity: a Free Electricity session has been seen for
        the account - that campaign has no joined flag, so a session is the only evidence, and once seen
        the programme stays for the life of the process rather than flickering as sessions come and go.
        Both rewrite rates for their windows (fetch_octopus_sessions()), hence rate_override, and both link
        to the import meter. Their entities are the ones automatic_config() binds - the saving session
        sensor and its join select, which Predbat writes, and the free electricity sensor - once Home
        Assistant has seen them; reported whether or not self.automatic wired them.
        """
        import_meter = next((record["device_id"] for record in meters if record.get("direction") == "import"), None)
        if import_meter is None and self.mpan:
            import_meter = "octopus:{}".format(self.mpan)
        programmes = []

        def programme(kind, entities):
            """One programme record of this kind on the import meter."""
            record = {"device_id": "octopus:{}:{}".format(kind, self.account_id), "kind": kind}
            if import_meter:
                record["meter"] = import_meter
            record["account_ids"] = {"account": self.account_id}
            record["effects"] = ["rate_override"]
            seen = self.discovery_entities(entities)
            if seen:
                record["entities"] = seen
            return record

        if (self.saving_sessions or {}).get("account", {}).get("hasJoinedCampaign"):
            programmes.append(
                programme(
                    "saving_session",
                    {
                        "octopus_saving_session": {"entity_id": self.get_entity_name("binary_sensor", "saving_session"), "domain": "binary_sensor", "access": "r"},
                        "octopus_saving_session_join": {"entity_id": self.get_entity_name("select", "saving_session_join"), "domain": "select", "access": "rw"},
                    },
                )
            )
        if self.free_electricity_seen:
            programmes.append(programme("free_electricity", {"octopus_free_electricity": {"entity_id": self.get_entity_name("sensor", "free_electricity"), "domain": "sensor", "access": "r"}}))
        return programmes

    async def async_get_saving_sessions(self, account_id):
        """
        Get the saving sessions
        """
        response_data = await self.async_graphql_query(octoplus_saving_session_query.format(account_id=self.account_id), "get-saving-sessions", ignore_errors=True, use_backend=True)
        if response_data is None:
            return self.saving_sessions
        # With ignore_errors an answer carrying errors still returns its data, the failed part null - Octopus
        # answers account null with OE-0003 ("Temporary service error"). Null is not "nothing joined": an
        # account with nothing joined comes back with an empty joinedEvents list. Read as empty it dropped a
        # joined Weekend Happy Hour while it ran, and the emptied account outlived the failures that
        # followed (#5745), so keep the last known part instead.
        savingSessions = response_data.get("savingSessions", None)
        if savingSessions is None:
            if self.saving_sessions:
                self.log("Warn: OctopusAPI: Saving sessions not returned, keeping the last known ones")
            return self.saving_sessions
        cached = self.saving_sessions or {}
        if "account" in savingSessions and savingSessions["account"] is None:
            cached_account = cached.get("account") or {}
            if cached_account:
                self.log("Warn: OctopusAPI: Saving session account not returned, keeping the last known joined events")
            savingSessions["account"] = cached_account
        # The lists inside can be nulled the same way. Joined sessions are found by walking the events list, so
        # either one read as empty would drop them too, and left as None the session data cannot loop over it.
        if "events" in savingSessions and savingSessions["events"] is None:
            savingSessions["events"] = cached.get("events") or []
            if savingSessions["events"]:
                self.log("Warn: OctopusAPI: Saving session events not returned, keeping the last known ones")
        account = savingSessions.get("account")
        if account and "joinedEvents" in account and account["joinedEvents"] is None:
            account["joinedEvents"] = (cached.get("account") or {}).get("joinedEvents") or []
            if account["joinedEvents"]:
                self.log("Warn: OctopusAPI: Saving session joined events not returned, keeping the last known ones")
        return savingSessions

    async def async_get_flexibility_events(self, account_id):
        """
        Get flexibility campaign events (saving sessions + free electricity)
        using the new customerFlexibilityCampaignEvents API.
        Falls back to legacy savingSessions query if MPAN is not available.
        """
        if not self.mpan:
            self.log("OctopusAPI: No MPAN available, falling back to legacy saving sessions query")
            return await self.async_get_saving_sessions(account_id)

        # Query saving sessions
        saving_events = []
        response_data = await self.async_graphql_query(flexibility_campaign_query.format(account_id=account_id, mpan=self.mpan, campaign_slug="octoplus-saving-sessions"), "get-flexibility-saving-sessions", ignore_errors=True)
        if response_data is not None:
            campaign_data = response_data.get("customerFlexibilityCampaignEvents", {})
            if campaign_data:
                edges = campaign_data.get("edges", [])
                for edge in edges:
                    node = edge.get("node", {})
                    if node:
                        saving_events.append(
                            {
                                "code": node.get("code"),
                                "startAt": node.get("startAt"),
                                "endAt": node.get("endAt"),
                            }
                        )
                self.log("OctopusAPI: Found {} saving session events via flexibility API".format(len(saving_events)))

        # Query free electricity sessions
        free_events = []
        response_data = await self.async_graphql_query(flexibility_campaign_query.format(account_id=account_id, mpan=self.mpan, campaign_slug="free_electricity"), "get-flexibility-free-electricity", ignore_errors=True)
        campaign_data = (response_data or {}).get("customerFlexibilityCampaignEvents", None)
        if campaign_data is not None:
            if campaign_data:
                edges = campaign_data.get("edges", [])
                for edge in edges:
                    node = edge.get("node", {})
                    if node:
                        free_events.append(
                            {
                                "code": node.get("code"),
                                "startAt": node.get("startAt"),
                                "endAt": node.get("endAt"),
                            }
                        )
                self.log("OctopusAPI: Found {} free electricity events via flexibility API".format(len(free_events)))

        # Store free electricity events for use by fetch_octopus_sessions. This API is their only source, so
        # a failed query - whole, or the events null beside an error - keeps the last known ones rather than
        # dropping the free sessions until the next poll (#5745). An answer with no events still clears them.
        if campaign_data is not None:
            self.free_electricity_events = free_events
            if free_events:
                self.free_electricity_seen = True
        elif self.free_electricity_events:
            self.log("Warn: OctopusAPI: Free electricity events not returned, keeping the last known ones")

        # If no saving session events from new API, fall back to legacy query
        # The new flexibility API may not have events populated yet for all accounts
        if not saving_events:
            self.log("OctopusAPI: No saving session events from flexibility API, falling back to legacy query")
            legacy_result = await self.async_get_saving_sessions(account_id)
            return legacy_result

        # Map to existing internal format
        # New API doesn't distinguish available vs joined — treat all as joined
        # ... and doesn't report the Octopoints awarded, so rewardGivenInOctoPoints is left out rather than null: null says an award
        # is still to come, which this feed can never post
        # ... and doesn't report the event type, which says whether a session is a Power Down (TURN_DOWN) or a Power Up (TURN_UP) and
        # so which way Predbat prices it (#6470). The legacy feed lists the same events by code with their type, so it is looked up there;
        # a code it doesn't list, or a failed lookup, leaves the type out and the session is priced as a Power Down, as before
        event_types = await self.async_get_saving_event_types(account_id)
        result = {"events": [], "account": {"hasJoinedCampaign": len(saving_events) > 0, "joinedEvents": []}}  # No "available" events (no separate list in new API)
        for event in saving_events:
            joined_event = {
                "eventId": event.get("code"),
                "startAt": event.get("startAt"),
                "endAt": event.get("endAt"),
            }
            if event_types.get(event.get("code")):
                joined_event["eventType"] = event_types[event.get("code")]
            result["account"]["joinedEvents"].append(joined_event)

        return result

    async def async_get_saving_event_types(self, account_id):
        """
        The event type (eventType: TURN_DOWN, TURN_UP or WEEKEND_HAPPY_HOUR) of each saving session event, keyed by event code,
        from the legacy savingSessions query; empty when the query fails or lists no events.
        """
        response_data = await self.async_graphql_query(octoplus_saving_session_query.format(account_id=account_id), "get-saving-session-types", ignore_errors=True, use_backend=True)
        events = ((response_data or {}).get("savingSessions") or {}).get("events") or []
        return {event.get("code"): event.get("eventType") for event in events if isinstance(event, dict) and event.get("code") and event.get("eventType")}

    async def _async_get_product_rate_link_types(self, product_code, tariff_code):
        """
        Fetch the Octopus product info and return the set of rate link rel types for the given tariff_code.

        The product endpoint returns multiple regional entries (e.g. _A, _B, _C) under each tariff type
        section. We search all regions and payment types to find the entry whose code matches tariff_code,
        then extract the rel values from its links list.

        Returns a set of strings such as {"standard_unit_rates"} or {"day_unit_rates", "night_unit_rates"},
        or None if the product info could not be fetched or tariff_code was not found (caller should fall back).
        """
        if product_code not in self._product_info_cache:
            url = f"{OCTOPUS_API_URL}/v1/products/{product_code}/"
            product_info = await self.fetch_url_cached(url, json_only=True)
            if not product_info or not isinstance(product_info, dict):
                self.log("Warn: OctopusAPI: Could not fetch product info for {}".format(product_code))
                return None
            self._product_info_cache[product_code] = product_info

        product_info = self._product_info_cache[product_code]
        tariff_sections = ["single_register_electricity_tariffs", "dual_register_electricity_tariffs", "four_rate_ev_electricity_tariffs"]
        payment_types = ["direct_debit_monthly", "varying"]
        for section_key in tariff_sections:
            section = product_info.get(section_key, {})
            if not section:
                continue
            for _region_key, region_data in section.items():
                if not isinstance(region_data, dict):
                    continue
                for payment_type in payment_types:
                    entry = region_data.get(payment_type, {})
                    if not entry:
                        continue
                    if entry.get("code") == tariff_code:
                        links = entry.get("links", [])
                        return {link["rel"] for link in links if "rel" in link}
        self.log("Warn: OctopusAPI: Tariff code {} not found in product info for {}".format(tariff_code, product_code))
        return None

    def _get_rate_for_time(self, rates_list, timestamp, now=None):
        """
        Find the rate from rates_list that is valid at the given timestamp.
        A rate is considered valid if valid_from <= timestamp < valid_to.
        Missing/null valid_from is treated as the epoch (always started).
        Missing/null valid_to is treated as far future (never expires).
        Among all matching entries the one with the most recent valid_from wins.
        If now is provided, entries whose valid_from is after now are ignored
        (they represent future rate announcements not yet in effect).
        Returns value_inc_vat or None if no entry covers the timestamp.
        """
        _EPOCH = timestamp - timedelta(days=365 * 50)  # 50 years ago, effectively the epoch for our purposes
        _FAR_FUTURE = timestamp + timedelta(days=365 * 50)  # 50 years in the future, effectively never expires for our purposes
        best_rate = None
        best_valid_from = None
        for rate in rates_list:
            valid_from_str = rate.get("valid_from") or ""
            valid_to_str = rate.get("valid_to") or ""
            try:
                valid_from_stamp = strptime_aware(valid_from_str, DATE_TIME_STR_FORMAT) if valid_from_str else _EPOCH
            except ValueError:
                valid_from_stamp = _EPOCH
            try:
                valid_to_stamp = strptime_aware(valid_to_str, DATE_TIME_STR_FORMAT) if valid_to_str else _FAR_FUTURE
            except ValueError:
                valid_to_stamp = _FAR_FUTURE
            if now is not None and valid_from_stamp > now:
                continue  # Ignore rates that haven't become active yet as of now
            if valid_from_stamp <= timestamp < valid_to_stamp:
                if best_valid_from is None or valid_from_stamp > best_valid_from:
                    best_valid_from = valid_from_stamp
                    best_rate = rate.get("value_inc_vat", None)
        return best_rate

    @staticmethod
    def is_intelligent_go_tariff(tariff_code):
        """
        Determine whether a tariff code is an Intelligent GO (IOG) tariff.
        """
        if not tariff_code:
            return False
        else:
            return ("INTELLI-" in tariff_code) or ("IOG-" in tariff_code)

    @staticmethod
    def has_six_hour_cap(tariff_code):
        """
        Determine whether a tariff code enforces Octopus's 6-hour (12-slot) Intelligent cap.
        """
        return bool(tariff_code) and "IOG-SMB" in tariff_code

    async def async_get_tou_night_windows(self, days=7, local_tz=None):
        """
        Read the meter's real off-peak windows from the measurements API's TOU bucket labels.

        Octopus labels every half-hour interval with the time-of-use bucket it bills against, which
        is the meter's actual switching schedule rather than something inferred from the tariff
        code. Returns (start_minute, end_minute) offsets from UTC midnight, or from local midnight
        when local_tz is given for a meter on local time, or None when the labels are unavailable
        so the caller falls back to the hard-wired windows. The labelled samples are cached for the
        day, since a meter's schedule does not change between polls, and either clock is read from
        them.
        """
        if not self.mpan or not self.account_id:
            return None
        today = self.now_utc_exact.astimezone(timezone.utc).strftime(DATE_STR_FORMAT)
        if self.tou_windows_day == today:
            return _tou_windows_from_samples(self.tou_samples, local_tz=local_tz)

        end_at = self.now_utc_exact.astimezone(timezone.utc).replace(hour=0, minute=0, second=0, microsecond=0)
        start_at = end_at - timedelta(days=days)
        query = MEASUREMENTS_QUERY.format(
            account_id=self.account_id,
            first=days * 48 + 48,
            mpan=self.mpan,
            frequency="THIRTY_MIN_INTERVAL",
            start_at=start_at.strftime("%Y-%m-%dT%H:%M:%SZ"),
            end_at=end_at.strftime("%Y-%m-%dT%H:%M:%SZ"),
        )
        try:
            response_data = await self.async_graphql_query(query, "get-tou-buckets", ignore_errors=True)
        except Exception as error:  # noqa: BLE001 - a diagnostic lookup must never break rate fetching
            self.log("Warn: OctopusAPI: TOU bucket lookup failed ({}), falling back to hard-wired windows".format(error))
            response_data = None
        # Only a lookup that returned data settles the day. A failed or rate-limit-held one is
        # retried on the next fetch rather than leaving the hard-wired windows in place until
        # UTC midnight.
        if response_data is not None:
            self.tou_windows_day = today
        self.tou_samples = _tou_samples_from_measurements(response_data)
        return _tou_windows_from_samples(self.tou_samples, local_tz=local_tz)

    def _fallback_night_window(self, tariff_code, log_unknown=True):
        """
        Pick the hard-wired off-peak window for a tariff code, used when nothing better is known.

        log_unknown is cleared by callers that only want the window's clock anchor rather than its
        times, so reading the anchor for a tariff we do not recognise does not warn about falling
        back to a window that is not actually being used.
        """
        if self.is_intelligent_go_tariff(tariff_code):
            return OCTOPUS_NIGHT_RATE_WINDOWS["iog"]
        if tariff_code and "GO-" in tariff_code:
            return OCTOPUS_NIGHT_RATE_WINDOWS["go"]
        if tariff_code and tariff_code.startswith("E-2R-"):
            return OCTOPUS_NIGHT_RATE_WINDOWS["eco7"]
        if log_unknown:
            self.log("Warn: OctopusAPI: Unknown tariff code {}, defaulting to GO night rate window".format(tariff_code))
        return OCTOPUS_NIGHT_RATE_WINDOWS["go"]

    async def async_get_day_night_rates(self, url, product_code="", tariff_code=""):
        """
        Get day and night rates from Octopus.

        Selects the correct night/day window based on the tariff type:
        - IOG TOU (product_code contains INTELLI+IOG+TOU): 23:30 to 05:30 local (crosses midnight)
        - Economy 7 (tariff_code starts with E-2R-): 00:30 to 07:30 UTC
        - GO, and any tariff code not recognised: 00:30 to 05:30 local
        """
        mdata = []
        self.log("Info: OctopusAPI: tariff has day and night rates, fetching both")
        url_day = url.replace("standard-unit-rates", "day-unit-rates")
        url_night = url.replace("standard-unit-rates", "night-unit-rates")
        # A Flexible dual-register tariff returns both payment method variants of each window here
        # too, and the schedule built below carries no payment_method of its own, so the filter
        # applied at get_octopus_rates_direct would never see these rows - resolve them up front.
        result_day = filter_payment_method(await self.fetch_url_cached(url_day))
        result_night = filter_payment_method(await self.fetch_url_cached(url_night))
        self.log("Info: OctopusAPI: Day rate entries: {} night rate entries: {}".format(len(result_day) if result_day else 0, len(result_night) if result_night else 0))
        if result_day and result_night:
            # A hand-configured schedule wins outright: it exists precisely for a meter whose real
            # bands the API does not report. Failing that, the meter's own labels beat any guess
            # made from the tariff code, and the hard-wired window is the last resort.
            windows = _windows_from_night_times(self.get_arg("octopus_night_times", [], indirect=False), log=self.log)
            if windows:
                self.log("Info: OctopusAPI: Using off-peak windows {} from octopus_night_times".format(windows))
            elif self.is_intelligent_go_tariff(tariff_code):
                # On Intelligent GO the off-peak buckets cover the guaranteed overnight window plus
                # whichever ad-hoc dispatch slots Octopus granted on the nights sampled. Dispatches are
                # decided night by night, so a slot that merely recurred across the sample is not a
                # schedule - baking it in invents a cheap half-hour the customer has not been given, and
                # Predbat then plans a battery charge into it while the meter bills the full day rate.
                # The guaranteed window taken below is the only fixed part of an IOG day.
                self.log("Info: OctopusAPI: Tariff {} is Intelligent GO, its off-peak periods are dispatch-driven so the TOU labels are not read as a schedule".format(tariff_code))
            else:
                # The labels are UTC instants, but only some meters are on a UTC-fixed schedule. Read
                # them on whichever clock this tariff's off-peak period is really fixed to - holding a
                # summer-sampled window at its UTC offset would run it an hour early through winter.
                anchor_utc = self._fallback_night_window(tariff_code, log_unknown=False).get("utc", False)
                tou_windows = await self.async_get_tou_night_windows(local_tz=None if anchor_utc else self.now_utc_exact.tzinfo)
                if tou_windows:
                    windows = [(start_minute, end_minute, anchor_utc) for start_minute, end_minute in tou_windows]
                    clock_name = "UTC" if anchor_utc else "local"
                    self.log("Info: OctopusAPI: Using off-peak windows {} ({} minutes from midnight) from measurement TOU labels, anchored to {} time".format(tou_windows, clock_name, clock_name))
            if not windows:
                window = self._fallback_night_window(tariff_code)
                start_minute = window["start"][0] * 60 + window["start"][1]
                end_minute = window["end"][0] * 60 + window["end"][1]
                if window["cross_midnight"]:
                    end_minute += 24 * 60
                windows = [(start_minute, end_minute, window.get("utc", False))]
                self.log("Info: OctopusAPI: Using hard-wired night rate window {} anchored to {} based on tariff code {}".format(window, "UTC" if window.get("utc", False) else "local time", tariff_code))

            # Anchor each window to whichever clock it is fixed to. Economy 7 is UTC, so anchoring it
            # locally would run it an hour early through British Summer Time; GO and Intelligent GO
            # are local wall-clock windows and must not move with the seasons. A TOU-derived schedule
            # takes its tariff's clock, and a hand-configured one may mix the two.
            utc_midnight = self.now_utc_exact.astimezone(timezone.utc).replace(hour=0, minute=0, second=0, microsecond=0)
            local_tz = self.now_utc_exact.tzinfo
            local_midnight_naive = self.now_utc_exact.replace(hour=0, minute=0, second=0, microsecond=0, tzinfo=None)

            # Build the off-peak intervals over the 8-day schedule, starting 2 days back. A ninth
            # day is generated so the last day-rate gap has a following off-peak window to end at.
            # Local windows are worked out in naive wall-clock time and only then localised, so each
            # end takes the offset in force at that moment. Adding days or minutes to an aware
            # datetime keeps the original offset, which across the autumn clock change put two nights
            # on the same date and dropped the last day of the schedule.
            night_intervals = []
            for day in range(-2, 7):
                utc_base = utc_midnight + timedelta(days=day)
                local_base_naive = local_midnight_naive + timedelta(days=day)
                for start_minute, end_minute, window_is_utc in windows:
                    if window_is_utc:
                        night_intervals.append((utc_base + timedelta(minutes=start_minute), utc_base + timedelta(minutes=end_minute)))
                    else:
                        night_start = _localise_wall_clock(local_tz, local_base_naive + timedelta(minutes=start_minute))
                        night_end = _localise_wall_clock(local_tz, local_base_naive + timedelta(minutes=end_minute))
                        # A window lying wholly in the skipped spring hour never happens that night
                        if night_end > night_start:
                            night_intervals.append((night_start, night_end))
            night_intervals.sort()

            # The day rate fills each gap between consecutive off-peak windows, which generalises to
            # a meter with several off-peak blocks a day rather than assuming a single one.
            intervals = []
            for index in range(len(night_intervals) - 1):
                night_start, night_end = night_intervals[index]
                next_start = night_intervals[index + 1][0]
                intervals.append((night_start, night_end, result_night))
                if night_end < next_start:
                    intervals.append((night_end, next_start, result_day))

            current_time = self.now_utc_exact
            for interval_start, interval_end, rates in intervals:
                rate = self._get_rate_for_time(rates, interval_start, now=current_time)
                if rate is not None:
                    mdata.append({"valid_from": interval_start.strftime(DATE_TIME_STR_FORMAT), "valid_to": interval_end.strftime(DATE_TIME_STR_FORMAT), "value_inc_vat": rate})
        return mdata

    async def async_download_octopus_url(self, url, json_only=False):
        """
        Download octopus rates directly from a URL.
        If json_only=True, return the raw JSON dict without results unwrapping or pagination
        (used for product-info endpoints that return a top-level object rather than a paginated list).
        """
        mdata = []

        pages = 0
        while url and pages < 3:
            self.requests_total += 1
            timeout = aiohttp.ClientTimeout(total=20)
            try:
                async with self.http_session(timeout=timeout) as session:
                    async with session.get(url, headers={"accept": "application/json", "user-agent": "predbat/1.0"}) as response:
                        if response.status not in [200, 201]:
                            self.failures_total += 1
                            self.log("Warn: OctopusAPI: Error downloading Octopus data from URL {}, code {}".format(url, response.status))
                            record_api_call("octopus_url", False, "server_error")
                            return {}
                        try:
                            data = await response.json()
                            self.last_success_timestamp = datetime.now(timezone.utc)
                            record_api_call("octopus_url")
                        except (aiohttp.ContentTypeError, json.JSONDecodeError):
                            self.failures_total += 1
                            self.log("Warn: OctopusAPI: Error downloading Octopus data from URL {} (JSONDecodeError)".format(url))
                            record_api_call("octopus_url", False, "decode_error")
                            return {}

                        if json_only:
                            return data

                        if "results" in data:
                            mdata += data["results"]
                        else:
                            detail = data.get("detail", "")
                            self.failures_total += 1
                            self.log("Warn: OctopusAPI: Error downloading Octopus data from URL {} (No Results) - {}".format(url, detail))
                            return {}
                        # The new host still links further pages on the old one (GH#5786)
                        url = migrate_octopus_url(data.get("next", None))
                        pages += 1
            except (aiohttp.ClientError, asyncio.TimeoutError) as e:
                self.failures_total += 1
                self.log("Warn: OctopusAPI: Error downloading Octopus data from URL {} - {}".format(url, e))
                return {}

        return mdata

    async def fetch_url_cached(self, url, json_only=False):
        """
        Fetch a URL from the shared cache or reload it via the storage component.

        Uses storage.fetch_cached (stale-while-revalidate). With the default
        single-instance StorageBase the refresh lock is a no-op; a StorageBase
        subclass that implements a real distributed lock (e.g. a multi-instance
        backend) ensures only one instance refreshes while others serve stale.
        If json_only=True, the raw JSON dict is returned without results
        unwrapping or pagination.
        """
        url_hash = hashlib.sha256(url.encode()).hexdigest()[:16]
        if not self.storage:
            data = await self.async_download_octopus_url(url, json_only=json_only)
            if not data:
                self.log("Warn: Unable to download Octopus data from URL {}".format(url))
            return data or None

        async def _download():
            result = await self.async_download_octopus_url(url, json_only=json_only)
            return result if result else None

        data = await self.storage.fetch_cached("octopus", url_hash, _download, fresh_minutes=30, stale_minutes=35, format="yaml")
        if not data:
            self.log("Warn: Unable to download Octopus data from URL {}".format(url))
        return data

    async def fetch_tariffs(self, tariffs):
        """
        Fetch the tariff data
        """
        for tariff in sorted(tariffs, key=lambda t: 0 if t == "import" else 1):
            product_code = tariffs[tariff]["productCode"]
            tariff_code = tariffs[tariff]["tariffCode"]

            # Fetch from URL or URL cache
            if tariff == "gas":
                tariff_type = "gas"
            else:
                tariff_type = "electricity"
            standard_url = f"{OCTOPUS_API_URL}/v1/products/{product_code}/{tariff_type}-tariffs/{tariff_code}/standard-unit-rates/"
            if tariff_type == "electricity":
                # Always check product links first to determine the correct rate endpoint type,
                # avoiding the 400 round-trip for tariffs that only expose day/night rate endpoints.
                link_types = await self._async_get_product_rate_link_types(product_code, tariff_code)
                if link_types is not None and "standard_unit_rates" not in link_types and "day_unit_rates" in link_types:
                    # Day/night tariff (e.g. IOG-TOU, GO): fetch directly without hitting standard-unit-rates
                    self.log("Info: OctopusAPI: Product {} tariff {} has day/night rate endpoints (no standard-unit-rates), fetching directly".format(product_code, tariff_code))
                    tariffs[tariff]["data"] = await self.async_get_day_night_rates(standard_url, product_code=product_code, tariff_code=tariff_code)
                else:
                    # Standard rates, or product info unavailable — fall back to existing path
                    # (which handles the 400 "This tariff has day and night rates" error for Economy 7)
                    tariffs[tariff]["data"] = await self.fetch_url_cached(standard_url)
            else:
                tariffs[tariff]["data"] = await self.fetch_url_cached(standard_url)
            if not tariffs[tariff]["data"] and tariff == "export" and "INTELLI-FLUX-EXPORT" in product_code:
                # INTELLI-FLUX-EXPORT rates are the same as INTELLI-FLUX-IMPORT rates, but INTELLI-FLUX-EXPORT
                # is not on the public REST API — fetch the equivalent INTELLI-FLUX-IMPORT tariff instead
                flux_import_product = product_code.replace("FLUX-EXPORT", "FLUX-IMPORT")
                flux_import_tariff_code = tariff_code.replace("FLUX-EXPORT", "FLUX-IMPORT")
                flux_import_url = f"{OCTOPUS_API_URL}/v1/products/{flux_import_product}/electricity-tariffs/{flux_import_tariff_code}/standard-unit-rates/"
                import_data = await self.fetch_url_cached(flux_import_url)
                if import_data:
                    tariffs[tariff]["data"] = import_data
                    self.log("OctopusAPI: Using FLUX-IMPORT ({}) rates as fallback for {} export tariff".format(flux_import_product, product_code))
                else:
                    import_data = tariffs.get("import", {}).get("data", None)
                    if import_data:
                        tariffs[tariff]["data"] = import_data
                        self.log("OctopusAPI: Using current import rates as fallback for {} export tariff (FLUX-IMPORT also unavailable)".format(product_code))
                    else:
                        self.log("Warn: OctopusAPI: No import data available for INTELLI-FLUX-EXPORT fallback, export rates will be zero")
            tariffs[tariff]["standing"] = await self.fetch_url_cached(f"{OCTOPUS_API_URL}/v1/products/{product_code}/{tariff_type}-tariffs/{tariff_code}/standing-charges/")

            rates = self.get_octopus_rates_direct(tariff)
            standing = self.get_octopus_rates_direct(tariff, standingCharge=True)

            rates_stamp = []
            for minute in range(-24 * 60, 60 * 24 * 2, self.plan_interval_minutes):
                time_now = self.midnight_utc + timedelta(minutes=minute)
                rate_value = rates.get(minute, None)
                if rate_value is not None:
                    start_time = time_now.strftime(TIME_FORMAT)
                    end_time = (time_now + timedelta(minutes=self.plan_interval_minutes)).strftime(TIME_FORMAT)
                    rates_stamp.append({"start": start_time, "end": end_time, "value_inc_vat": dp4(rate_value / 100)})
            rate_now = rates.get(self.now_utc.minute + self.now_utc.hour * 60, None)
            if rate_now:
                rate_now = dp4(rate_now / 100)
            standing_now = standing.get(self.now_utc.minute + self.now_utc.hour * 60, None)
            if standing_now:
                standing_now = dp4(standing_now / 100)

            self.dashboard_item(
                self.get_entity_name("sensor", tariff + "_rates"),
                rate_now,
                attributes={"friendly_name": "Octopus Tariff Rates " + tariff, "icon": "mdi:currency-gbp", "standing_charge": standing_now, "rates": rates_stamp, "product_code": product_code, "tariff_code": tariff_code},
                app="octopus",
            )
            self.dashboard_item(
                self.get_entity_name("sensor", tariff + "_standing"),
                standing_now,
                attributes={"friendly_name": "Octopus Tariff Standing Charge " + tariff, "icon": "mdi:currency-gbp", "product_code": product_code, "tariff_code": tariff_code},
                app="octopus",
            )

    def get_octopus_rates_direct(self, tariff_type, standingCharge=False):
        """
        Get the direct import rates from Octopus
        """
        tariff = self.get_tariff(tariff_type)
        if tariff and ("data" in tariff):
            if standingCharge:
                tariff_data = tariff["standing"]
            else:
                tariff_data = tariff["data"]

            # For Octopus rate data valid to of None means forever
            if tariff_data:
                for rate in tariff_data:
                    valid_to = rate.get("valid_to", None)
                    if valid_to is None:
                        rate["valid_to"] = (self.midnight_utc + timedelta(days=7)).strftime(TIME_FORMAT_OCTOPUS)

            tariff_data = filter_payment_method(tariff_data)
            pdata, ignore_io = minute_data(tariff_data, 3, self.midnight_utc, "value_inc_vat", "valid_from", backwards=False, to_key="valid_to")
            return pdata
        else:
            # No tariff
            self.log("OctopusAPI: tariff {} not available, using zero".format(tariff_type))
            return {n: 0 for n in range(0, 60 * 24)}

    async def async_read_response_retry(self, response, url, ignore_errors=False):
        """
        Read a response once, counting a failed read in failures_total.

        This used to re-read a failed response up to five times with exponential backoff, but
        aiohttp caches the body, so a re-read can never change the outcome - it only stalled the
        poll for ~15s and repeated the warning. A transient failure is retried by the next poll and
        a rate limit by the backoff in async_refresh_token() and async_graphql_query(), which read
        last_read_rate_limited straight after this returns.
        """
        self.last_read_rate_limited = False
        data_as_json = await self.async_read_response(response, url, ignore_errors=ignore_errors)
        if data_as_json is None:
            self.failures_total += 1
        return data_as_json

    async def async_read_response(self, response, url, ignore_errors=False):
        """Reads the response, logging any json errors"""

        request_context = response.request_info.headers[integration_context_header] if integration_context_header in response.request_info.headers else "Unknown"

        try:
            text = await response.text()
        except UnicodeDecodeError as error:
            # A body that does not decode in the charset it declares (a proxy cutting a multi-byte character short) is a failed read like
            # unreadable JSON, rather than a ValueError that escapes the caller's connection-error handler and fails the whole run
            self.log(f"Warn: OctopusAPI: Failed to decode response - {url} ({request_context}) - status {response.status}: {error}")
            return None

        if response.status >= 400:
            if response.status >= 500:
                msg = f"Warn: OctopusAPI: Response received - {url} ({request_context}) - DO NOT REPORT - Octopus Energy server error ({url}): {response.status}; {text}"
                self.log(msg)
                return None
            elif response.status in [401, 403]:
                msg = f"Warn: OctopusAPI: Response received - {url} ({request_context}) - Unauthenticated request: {response.status}; {text}"
                self.log(msg)
                return None
            elif response.status == 429:
                self.log(f"Warn: OctopusAPI: Response received - {url} ({request_context}) - Rate limited: {response.status}; {text}")
                record_api_call("octopus", False, "rate_limit")
                self.last_read_rate_limited = True
                return None
            elif response.status not in [404]:
                msg = f"Warn: OctopusAPI: Response received - {url} ({request_context}) - Unexpected response received: {response.status}; {text}"
                self.log(msg)
                return None

            self.log(f"Warn: OctopusAPI: Response received - {url} ({request_context}) - Unexpected response received: {response.status}; {text}")
            return None

        data_as_json = None
        try:
            data_as_json = json.loads(text)
        except Exception as e:
            self.log(f"Warn: OctopusAPI: Failed to extract response json: {e} - {url} - {text}")
            return None

        # Check for rate limit errors - these return None and set last_read_rate_limited so the caller backs off
        if ("graphql" in url) and data_as_json and ("errors" in data_as_json):
            for error in data_as_json.get("errors", []):
                error_code = error.get("extensions", {}).get("errorCode")
                if error_code == "KT-CT-1199":
                    msg = f'Warn: OctopusAPI: Rate limit error in request ({url}): {data_as_json["errors"]}'
                    self.log(msg)
                    record_api_call("octopus", False, "rate_limit")
                    self.last_read_rate_limited = True
                    return None

        # Return the response as-is - let caller handle other errors (including auth errors that need retry)
        return data_as_json

    def start_token_mint_backoff(self, reason="edge/WAF blocked", retry_after=None):
        """Back off from the token mint after a CDN/WAF block or a rate limit, and log why.

        Args:
            reason: How the mint was refused - "edge/WAF blocked" or "rate limited".
            retry_after: Seconds the server asked us to wait, or None.
        """
        # KT-CT-1199 is a per-key limit that an hourly retry can keep tripped, so let it rest longer
        max_seconds = TOKEN_MINT_RATE_LIMIT_BACKOFF_MAX_SECONDS if reason == "rate limited" else None
        delay = self.token_mint_backoff.start(reason, retry_after, max_seconds=max_seconds)
        self.log("Warn: OctopusAPI: Token mint {} (block {}) - this is rate limiting, not a bad API key. Backing off for {}s".format(reason, self.token_mint_backoff.count, delay))

    def log_token_mint_backoff(self):
        """Repeat the backoff reason occasionally so it stays visible in a short log window"""
        if self.token_mint_backoff.due_reminder():
            backoff = self.token_mint_backoff
            self.log("Warn: OctopusAPI: Token mint still {} (block {}) - suppressing mints until {}".format(backoff.reason, backoff.count, backoff.until.strftime(TIME_FORMAT)))

    def clear_token_mint_backoff(self):
        """Clear the mint backoff after a successful token mint"""
        count = self.token_mint_backoff.clear()
        if count:
            self.log("OctopusAPI: Token mint recovered after {} refused mint(s)".format(count))

    def start_graphql_rate_limit_backoff(self, reason, retry_after=None):
        """Pause GraphQL queries after a rate limit, so the rest of the poll does not run into the same limit, and log why.

        Args:
            reason: What limited the query - "rate limited" or "edge/WAF blocked".
            retry_after: Seconds the server asked us to wait, or None.
        """
        delay = self.graphql_backoff.start(reason, retry_after)
        self.log("Warn: OctopusAPI: GraphQL {} (rate limit {}) - pausing GraphQL queries for {}s".format(reason, self.graphql_backoff.count, delay))

    def log_graphql_rate_limit_backoff(self):
        """Repeat the pause reason occasionally: held queries send nothing, so would otherwise log nothing"""
        if self.graphql_backoff.due_reminder():
            self.log("Warn: OctopusAPI: GraphQL still rate limited (rate limit {}) - holding queries until {}".format(self.graphql_backoff.count, self.graphql_backoff.until.strftime(TIME_FORMAT)))

    def clear_graphql_rate_limit_backoff(self):
        """Clear the GraphQL pause and the edge block run after a successful query"""
        count = self.graphql_backoff.clear()
        if count:
            self.log("OctopusAPI: GraphQL rate limit cleared after {} rate limit(s)".format(count))
        self.consecutive_edge_blocks = 0
        self.edge_block_started_at = None

    async def async_refresh_token(self):
        """
        Refresh the token using JWT expiry from the token itself
        """
        # Check if we have a valid token by decoding its expiry
        now = datetime.now()
        expiry = self.decode_kraken_token_expiry(self.graphql_token) if self.graphql_token else None
        if expiry and expiry > now + timedelta(minutes=5):
            return self.graphql_token

        # Re-minting while the mint is edge blocked would only be refused again, so skip the
        # request until the backoff window elapses. A token inside the five minute proactive
        # refresh window has NOT actually expired, so keep using it rather than manufacturing
        # an outage the block itself would not have caused. Callers that hit a genuine auth
        # failure clear graphql_token before re-minting, so a revoked token is never revived
        # here - only one we have simply not been able to renew yet.
        if self.token_mint_backoff.active():
            if expiry and expiry > now:
                return self.graphql_token
            self.log_token_mint_backoff()
            return None

        # An edge/WAF block on the mint has been seen to stick to one HTTP session for days, while a
        # fresh process on the same key was let straight through (Nov 2026). So retry a blocked mint
        # from a fresh session, with no cookies or pooled connections carried over from the block.
        if self.token_mint_backoff.count and self.token_mint_backoff.reason == "edge/WAF blocked":
            self.log("OctopusAPI: Starting a fresh HTTP session to retry the token mint after edge/WAF block {}".format(self.token_mint_backoff.count))
            await self.api.async_reset_client_session()

        client = await self.api.async_create_client_session()
        url = f"{self.api.base_url}/v1/graphql/"
        payload = {"query": api_token_query.format(api_key=self.api_key)}
        headers = {integration_context_header: "refresh-token"}

        try:
            async with client.post(url, headers=headers, json=payload) as token_response:
                # A 403 carrying a CDN block page is rate limiting, not a revoked credential.
                # Handled here rather than in async_read_response so it is logged as the edge
                # block it is - the generic "Unauthenticated request" line reads like a bad
                # API key and sends anyone diagnosing this down the wrong path.
                if token_response.status == 403 and is_edge_block_body(await token_response.text(errors="replace")):
                    self.failures_total += 1
                    self.start_token_mint_backoff()
                    # The block says nothing about the token already held, so do not fail this
                    # call as well: the backoff guard above would hand the same token to the very
                    # next caller anyway. Re-read the clock rather than reusing the one sampled
                    # before the request, which may have been seconds ago.
                    if expiry and expiry > datetime.now():
                        return self.graphql_token
                    return None

                token_response_body = await self.async_read_response_retry(token_response, url)
                # A mint refused by a rate limit (KT-CT-1199 or HTTP 429) backs off exactly as an edge
                # block does: re-minting on every query would only keep the limit going.
                if token_response_body is None and self.last_read_rate_limited:
                    self.start_token_mint_backoff("rate limited", parse_retry_after(token_response.headers.get("Retry-After")))
                    if expiry and expiry > datetime.now():
                        return self.graphql_token
                    return None
                if (
                    token_response_body is not None
                    and "data" in token_response_body
                    and "obtainKrakenToken" in token_response_body["data"]
                    and token_response_body["data"]["obtainKrakenToken"] is not None
                    and "token" in token_response_body["data"]["obtainKrakenToken"]
                ):
                    self.graphql_token = token_response_body["data"]["obtainKrakenToken"]["token"]
                    self.clear_token_mint_backoff()
                    # Save token to cache immediately
                    await self.save_octopus_cache()
                    return self.graphql_token
                else:
                    self.log("Warn: OctopusAPI: Failed to retrieve auth token")
                    return None
        except (TimeoutError, aiohttp.ClientError) as error:
            # A timeout, no network, a DNS failure or a dropped connection: a failed mint the caller handles by keeping the
            # data it has, rather than an exception that fails the whole run (and the component's start)
            self.failures_total += 1
            if isinstance(error, TimeoutError):
                self.log(f"Warn: OctopusAPI: Failed to connect. Timeout of {self.api.timeout} exceeded.")
            else:
                self.log(f"Warn: OctopusAPI: Failed to connect to mint a token: {error}")
            return None

    async def async_graphql_query(self, query, request_context, returns_data=True, ignore_errors=False, _retry_count=0, use_backend=False):
        """
        Execute a graphql query with automatic token refresh on auth errors.
        If use_backend=True, uses the backend host (OCTOPUS_BACKEND_API_URL) with no JWT prefix
        (required for saving sessions since Feb 2026 API migration).

        While a rate limit pause is running (see start_graphql_rate_limit_backoff) a query is not sent
        and returns None. Mutations (returns_data=False) are user commands rather than polls, so they
        are always sent, and a retry after a token refresh is part of the request that was let through.
        """
        if returns_data and _retry_count == 0 and self.graphql_backoff.active():
            self.log_graphql_rate_limit_backoff()
            return None
        token = await self.async_refresh_token()
        if token is None:
            self.failures_total += 1
            if returns_data:
                self.log(f"Warn: OctopusAPI: Failed to retrieve data from graphql query {request_context} - token refresh failed")
            return None
        # Whether the request was logged in full, and its full line, so a failure can show the request beside it
        request_logged = [True, None]

        def log_request_beside_failure():
            """Log the full request beside a failure when it was only logged briefly ("as logged in full at ...").

            Not on a retry: only a failure causes one, and that failure has just logged the request in full."""
            if not request_logged[0] and request_logged[1] and _retry_count == 0:
                # Through the gate, so it records this full log: later brief lines name this time, and the hourly re-log counts from it
                self.log_gate.log(self.log, ("request", request_context), query, [request_logged[1]], None, always_full=True)
                request_logged[0] = True

        def log_response(status, text, always_full):
            """Log a response in full when new, due again or always_full, else as one line naming when it was last logged in full."""
            self.log_gate.log(
                self.log,
                ("response", request_context),
                "{} {}".format(status, text),
                ["OctopusAPI: GraphQL response for {} (status {}): {}".format(request_context, status, text)],
                lambda when: "OctopusAPI: GraphQL response for {} (status {}) same as logged in full at {}, {} characters".format(request_context, status, when, len(text)),
                always_full=always_full,
            )

        try:
            self.requests_total += 1
            client = await self.api.async_create_client_session()
            base = self.api.backend_url if use_backend else self.api.base_url
            url = f"{base}/v1/graphql/"
            payload = {"query": query}
            auth_prefix = "" if use_backend else "JWT "
            headers = {"Authorization": f"{auth_prefix}{self.graphql_token}", integration_context_header: request_context}
            # Redact the Authorization header so the JWT token is never written to the log
            log_headers = {**headers, "Authorization": f"{auth_prefix}<redacted>"}
            request_line = "OctopusAPI: Making GraphQL request to {} payload {} headers {}".format(url, payload, log_headers)
            request_logged[0] = self.log_gate.log(self.log, ("request", request_context), query, [request_line], lambda when: "OctopusAPI: Making GraphQL request {} to {} (query as logged in full at {})".format(request_context, url, when))
            request_logged[1] = request_line
            async with client.post(url, json=payload, headers=headers) as response:
                # Check for HTTP-level 401/403 (transport-level auth failure) and retry once.
                # This handles cases where the JWT has been revoked server-side and the server
                # returns a bare 401/403 status rather than a GraphQL error body — which would
                # otherwise loop forever without ever refreshing the token. The one exception is
                # a 403 carrying a CDN/WAF block page, handled immediately below.
                if response.status in [401, 403]:
                    log_request_beside_failure()
                if response.status in [401, 403] and _retry_count == 0:
                    # A CDN/WAF block is rate limiting, not an auth failure. Re-minting a token
                    # here would be rejected by the same block, leaving the component permanently
                    # locked out, so keep the cached token and let the caller back off instead.
                    # Only 403 is treated this way: Kraken reports genuine auth problems as HTTP
                    # 200 with a GraphQL errorCode, or as a 401, so a 403 carrying a non-JSON
                    # body comes from the edge rather than the API.
                    # Log the response in full first: the WAF return and the retry below both leave before the
                    # response logger further down. A second-attempt 401/403 is not logged here: its body is logged
                    # by async_read_response_retry below
                    error_text = await response.text(errors="replace")
                    log_response(response.status, error_text, always_full=True)
                    edge_block_token = None
                    if response.status == 403 and is_edge_block_body(error_text):
                        now = datetime.now(timezone.utc)
                        self.consecutive_edge_blocks += 1
                        if self.edge_block_started_at is None:
                            self.edge_block_started_at = now
                        record_api_call("octopus", False, "rate_limit")
                        self.start_graphql_rate_limit_backoff("edge/WAF blocked", parse_retry_after(response.headers.get("Retry-After")))
                        blocked_seconds = (now - self.edge_block_started_at).total_seconds()
                        # While the mint is itself refused, discarding the token would leave nothing
                        # to query with once the block lifts, so only fall back when it could work.
                        if blocked_seconds < EDGE_BLOCK_REFRESH_AFTER_SECONDS or self.token_mint_backoff.active():
                            if not ignore_errors:
                                self.log(f"Warn: OctopusAPI: HTTP {response.status} edge/WAF block for graphql query {request_context} - rate limited, keeping cached token")
                                self.failures_total += 1
                            return None
                        # Persistently blocked. The body may be a generic 403 page from a revoked
                        # credential rather than a WAF, so fall through and refresh the token.
                        if not ignore_errors:
                            self.log(f"Warn: OctopusAPI: {self.consecutive_edge_blocks} consecutive edge blocks over {int(blocked_seconds / 60)} minutes for {request_context} - refreshing token in case the credential was revoked")
                        self.consecutive_edge_blocks = 0
                        self.edge_block_started_at = None
                        edge_block_token = self.graphql_token
                    if not ignore_errors:
                        self.log(f"OctopusAPI: HTTP {response.status} for graphql query {request_context}, forcing token refresh and retry")
                    record_api_call("octopus", False, "auth_error")
                    self.graphql_token = None
                    retry_token = await self.async_refresh_token()
                    if retry_token is None:
                        # A mint refused by rate limiting says nothing about the token the edge block
                        # made us doubt, so keep it rather than leave the component with no token at all.
                        if edge_block_token and self.token_mint_backoff.active():
                            self.graphql_token = edge_block_token
                        self.failures_total += 1
                        self.log(f"Warn: OctopusAPI: Failed to refresh token for retry of graphql query {request_context}")
                        return None
                    return await self.async_graphql_query(query, request_context, returns_data=returns_data, ignore_errors=ignore_errors, _retry_count=1, use_backend=use_backend)

                # Process response (which reads the text)
                response_body = await self.async_read_response_retry(response, url, ignore_errors=ignore_errors)
                if self.last_read_rate_limited:
                    self.start_graphql_rate_limit_backoff("rate limited", parse_retry_after(response.headers.get("Retry-After")))
                body_text = str(response_body)
                # Logged in full with its request: a bad status, a body that is missing (unreadable JSON, a rate limit)
                # or has no data, or any errors key - even a partial error returned with data when ignore_errors is set
                failed = response.status != 200 or not isinstance(response_body, dict) or "errors" in response_body or response_body.get("data") is None
                if failed:
                    log_request_beside_failure()
                log_response(response.status, body_text, always_full=failed)

                # Check for auth errors and retry once
                if response_body and "errors" in response_body and _retry_count == 0:
                    for error in response_body.get("errors", []):
                        error_code = error.get("extensions", {}).get("errorCode")
                        if error_code in ("KT-CT-1139", "KT-CT-1111", "KT-CT-1143"):
                            self.log(f"Warn: OctopusAPI: Kraken token invalid (error {error_code}), forcing refresh and retry")
                            record_api_call("octopus", False, "auth_error")
                            self.graphql_token = None
                            retry_token = await self.async_refresh_token()
                            if retry_token is None:
                                self.failures_total += 1
                                self.log(f"Warn: OctopusAPI: Failed to refresh token for retry of graphql query {request_context}")
                                return None
                            # Token is now refreshed and cached in self.graphql_token
                            # Retry the query with new token (_retry_count=1 prevents infinite loop)
                            return await self.async_graphql_query(query, request_context, returns_data=returns_data, ignore_errors=ignore_errors, _retry_count=1, use_backend=use_backend)

                # Check for other errors (non-auth)
                if response_body and "errors" in response_body and not ignore_errors:
                    msg = f'Warn: OctopusAPI: Errors in request ({url}): {response_body["errors"]}'
                    self.log(msg)
                    self.failures_total += 1
                    if returns_data:
                        self.log(f"Warn: OctopusAPI: Failed to retrieve data from graphql query {request_context}")
                    return None

                if response_body and ("data" in response_body):
                    self.clear_graphql_rate_limit_backoff()
                    self.update_success_timestamp()
                    record_api_call("octopus")
                    return response_body["data"]
                else:
                    if not ignore_errors:
                        self.failures_total += 1
                        if returns_data:
                            self.log(f"Warn: OctopusAPI: Failed to retrieve data from graphql query {request_context}")
                    return None
        except (TimeoutError, aiohttp.ClientError) as error:
            # A timeout, no network, a DNS failure or a dropped connection: a failed query, so a poll keeps what the
            # component already has (see async_update_intelligent_devices) instead of failing the whole run
            self.failures_total += 1
            log_request_beside_failure()
            if isinstance(error, TimeoutError):
                self.log(f"Warn: OctopusAPI: Failed to connect, timeout exceeded.")
            else:
                self.log(f"Warn: OctopusAPI: Failed to connect for graphql query {request_context}: {error}")
            record_api_call("octopus", False, "connection_error")

        return None

    def log_catalogue_ambiguity(self, message, make, model, values, value, unit):
        """
        Warn, once per make and model, when the catalogue lists a device more than once with different values.

        The log line is the only sign a user gets that catalogue_value() had to choose, so it names the
        values the catalogue gave and the one Predbat is using.

        Args:
            message (str): What was looked up and what the user can do about it, formatted with the
                device ({device}), the values ({values}), the one in use ({value}), the unit ({unit}) and
                the entity prefix in use ({prefix})
            make (str): The device's make
            model (str): The device's model
            values (list): The distinct values the catalogue gave, from catalogue_value()
            value (float): The value catalogue_value() chose
            unit (str): The values' unit
        """
        if len(values) < 2:
            return
        key = (message, make, model)
        if key in self.catalogue_ambiguity_logged:
            return
        self.catalogue_ambiguity_logged.add(key)
        self.log("Warn: OctopusAPI: " + message.format(device="{} '{}'".format(make, model), values=", ".join("{:g}".format(v) for v in values), value="{:g}".format(value), unit=unit, prefix=self.prefix))

    async def async_get_vehicle_catalogue(self):
        """
        Get the global EV / charge-point catalogue, cached across polls and instances.

        The catalogue is static reference data shared by every account, so it is stored
        under the "octopus" storage module. The SaaS KeyDB backend routes that module to
        a shared namespace, so a single fetch serves the whole fleet; on a local
        filesystem backend it simply persists between polls.

        Returns:
            dict: The catalogue, or an empty dict if it could not be obtained.
        """

        async def _fetch():
            """Download the catalogue from the GraphQL API."""
            return await self.async_graphql_query(intelligent_catalogue_query, "get-vehicle-catalogue", ignore_errors=True)

        if not self.storage:
            return await _fetch() or {}

        catalogue = await self.storage.fetch_cached(
            "octopus",
            "vehicle_catalogue",
            _fetch,
            fresh_minutes=CATALOGUE_FRESH_MINUTES,
            stale_minutes=CATALOGUE_STALE_MINUTES,
            format="json",
        )
        return catalogue or {}

    async def async_get_intelligent_devices(self, account_id, device_id):
        """
        Get the intelligent dispatches/device
        """
        results = {}
        if device_id:
            self.log("OctopusAPI: Fetching intelligent dispatches for device {}".format(device_id))
            device_result = await self.async_graphql_query(intelligent_device_query.format(account_id=account_id), "get-intelligent-devices", ignore_errors=True)
            intelligent_device = {}
            """
            'devices':
            [
            {'id': '00000000-0002-4000-8020-0000000ea7d3', 'provider': 'JEDLIX_V2', 'deviceType': 'ELECTRIC_VEHICLES', 'status': {'current': 'LIVE'}, '__typename': 'SmartFlexVehicle', 'make': 'Mini', 'model': 'Cooper SE'},
            {'id': '00000000-0002-4000-8020-0000000df503', 'provider': 'JEDLIX_V2', 'deviceType': 'ELECTRIC_VEHICLES', 'status': {'current': 'LIVE'}, '__typename': 'SmartFlexVehicle', 'make': 'BMW', 'model': 'iX3'},
            {'id': '00000000-000a-4000-8020-07ffff4ce519', 'provider': 'OCTOPUS_ENERGY', 'deviceType': 'ELECTRICITY_METERS', 'status': {'current': 'LIVE'}, '__typename': 'SmartFlexDevice'}]}
            ]
            """

            devices = self.live_ev_devices(device_result)
            self.intelligent_device_list_failed = devices is None
            if devices is None:
                if not self.intelligent_devices:
                    # The devices query failed with no device known to refresh. Returning {} here would be
                    # indistinguishable from an account that genuinely has no EVs left on it, and the caller
                    # would prune the cache on every blip - report the failure so it can leave the cache alone.
                    return None
                # Octopus can fail the list on one device's status alone (KT-CT-4360, "Device status could
                # not be fetched"), and as status is non-null that nulls the whole list. The dispatch and
                # settings queries for each device are separate and still answer, so refresh the devices
                # already known rather than keeping last poll's plan, with its running dispatch untrimmed.
                devices = [{**device, "device_id": known_id} for known_id, device in self.intelligent_devices.items()]
                self.log("Warn: OctopusAPI: Could not list intelligent devices, refreshing the {} known device(s) instead".format(len(devices)))
            catalogue = await self.async_get_vehicle_catalogue()
            chargePointVariants = catalogue.get("chargePointVariants", [])
            electricVehicles = catalogue.get("electricVehicles", [])
            for device in devices:
                deviceType = device.get("deviceType", None)
                status = device.get("status", None)
                isCharger = device.get("is_charger", False)
                make = device.get("provider", None)
                model = device.get("model", None)
                vehicleBatterySizeInKwh = None
                chargePointPowerInKw = None
                IntelligentdeviceID = device.get("device_id", None)
                device_setting_result = {}
                planned = []
                # Get previously completed dispatches, as we want to keep the old ones and merge
                completed = self.get_intelligent_completed_dispatches(IntelligentdeviceID)

                dispatch_result = await self.async_graphql_query(intelligent_dispatches_query.format(account_id=account_id, device_id=IntelligentdeviceID), "get-intelligent-dispatches", ignore_errors=True)
                if IntelligentdeviceID:
                    device_setting_data = await self.async_graphql_query(intelligent_settings_query.format(account_id=account_id, device_id=IntelligentdeviceID), "get-intelligent-settings")
                    if device_setting_data:
                        for setting in device_setting_data.get("devices", []):
                            if setting.get("id", None) == IntelligentdeviceID:
                                device_setting_result["suspended"] = setting.get("status", {}).get("isSuspended", None)
                                chargingPreferences = setting.get("chargingPreferences", {})
                                device_setting_result["weekday_target_time"] = chargingPreferences.get("weekdayTargetTime", None)
                                device_setting_result["weekday_target_soc"] = chargingPreferences.get("weekdayTargetSoc", None)
                                device_setting_result["weekend_target_time"] = chargingPreferences.get("weekendTargetTime", None)
                                device_setting_result["weekend_target_soc"] = chargingPreferences.get("weekendTargetSoc", None)
                                device_setting_result["minimum_soc"] = chargingPreferences.get("minimumSoc", None)
                                device_setting_result["maximum_soc"] = chargingPreferences.get("maximumSoc", None)
                    else:
                        # Dropping the device here would make async_update_intelligent_devices
                        # treat it as no longer LIVE and evict it from the cache, so one flaky
                        # settings query would un-register a real car - and with the device set
                        # driving car slot re-wiring (issue #4648) that flaps the slots on every
                        # blip. Carry the last known settings forward instead, so the suspended
                        # flag only moves when Octopus actually says it has.
                        cached_device = self.intelligent_devices.get(IntelligentdeviceID, {})
                        if "suspended" not in cached_device:
                            self.log("Warn: OctopusAPI: No settings for intelligent device {} and none cached, skipping it this poll".format(IntelligentdeviceID))
                            continue
                        self.log("Warn: OctopusAPI: Settings fetch failed for intelligent device {}, reusing the last known settings".format(IntelligentdeviceID))
                        for setting_key in INTELLIGENT_DEVICE_SETTING_KEYS:
                            if setting_key in cached_device:
                                device_setting_result[setting_key] = cached_device[setting_key]

                if isCharger:
                    chargePointPowerInKw, values = catalogue_value(chargePointVariants, make, model, "powerInKw", min)
                    self.log_catalogue_ambiguity(CATALOGUE_AMBIGUOUS_CHARGER, make, model, values, chargePointPowerInKw, "kW")
                else:
                    vehicleBatterySizeInKwh, values = catalogue_value(electricVehicles, make, model, "batterySize", max)
                    self.log_catalogue_ambiguity(CATALOGUE_AMBIGUOUS_VEHICLE, make, model, values, vehicleBatterySizeInKwh, "kWh")

                intelligent_device = {
                    "deviceType": deviceType,
                    "status": status,
                    "provider": make,
                    "model": model,
                    "is_charger": isCharger,
                    "charge_point_power_in_kw": chargePointPowerInKw,
                    "vehicle_battery_size_in_kwh": vehicleBatterySizeInKwh,
                    "device_id": IntelligentdeviceID,
                }
                if dispatch_result:
                    plannedDispatches = dispatch_result.get("flexPlannedDispatches") or []
                    completedDispatches = dispatch_result.get("completedDispatches") or []
                    for plannedDispatch in plannedDispatches:
                        start = plannedDispatch.get("start", None)
                        end = plannedDispatch.get("end", None)
                        if not (start and end):
                            self.log("Warn: OctopusAPI: Planned dispatch missing start or end time, skipping: {}".format(plannedDispatch))
                            continue
                        delta = plannedDispatch.get("energyAddedKwh", plannedDispatch.get("delta", None))
                        dispatch_type = plannedDispatch.get("type", "")
                        meta = plannedDispatch.get("meta", {})
                        try:
                            delta = dp4(float(delta))
                        except (ValueError, TypeError):
                            delta = None

                        dispatch = {"start": start, "end": end, "charge_in_kwh": delta, "source": meta.get("source", dispatch_type), "location": meta.get("location", None)}
                        # Keep planned (flexPlannedDispatches) entries in the planned list only - do NOT promote
                        # in-progress slots into completed_dispatches (see issue #4114). flexPlannedDispatches is
                        # Octopus's optimiser schedule and includes plug-independent SMART grid-flex events that
                        # Octopus routinely withdraws on its next re-plan. Promoting them immortalised provisional
                        # slots as permanent cheap "completed" slots that never had a matching real dispatch.
                        # Genuine charging is still cached below via the metered completedDispatches feed
                        # (location=AT_HOME).
                        #
                        self.trim_started_dispatch(dispatch, self.now_utc_exact)
                        planned.append(dispatch)
                    for completedDispatch in completedDispatches:
                        start = completedDispatch.get("start", None)
                        end = completedDispatch.get("end", None)
                        if not (start and end):
                            self.log("Warn: OctopusAPI: Completed dispatch missing start or end time, skipping: {}".format(completedDispatch))
                            continue
                        delta = completedDispatch.get("delta", None)
                        meta = completedDispatch.get("meta", {})
                        try:
                            delta = dp4(float(delta))
                        except (ValueError, TypeError):
                            delta = None

                        dispatch = {"start": start, "end": end, "charge_in_kwh": delta, "source": meta.get("source", None), "location": meta.get("location", None)}
                        # Check if the dispatch is already in the completed list, if its already there then don't add it again
                        found = False
                        for cached in completed:
                            if cached.get("start") == start:
                                cached.update(dispatch)
                                found = True
                                break
                        if not found:
                            completed.append(dispatch)
                current_state = self.dispatch_current_state(dispatch_result, IntelligentdeviceID)
                # When the state was last read from Octopus: a failed query keeps the last known state, and this keeps
                # its time, so the Smart Control record can tell a fresh reading from a stale one (#6364)
                current_state_time = self.intelligent_devices.get(IntelligentdeviceID, {}).get("current_state_time")
                if not dispatch_result or dispatch_result.get("flexPlannedDispatches") is None:
                    # The dispatch query failed (e.g. rate limited), or Octopus answered it without the planned
                    # dispatches: an error on that field (KT-CT-4340, "Unable to fetch planned dispatches") comes
                    # back as null beside the rest of the data, where no dispatches is an empty list (#5492).
                    # Keep the last known planned dispatches,
                    # as a failed settings query keeps its settings: publishing an empty list dropped the car's
                    # slots and dispatch rates until the next poll, and the change requested a replan without them.
                    # Planned dispatches are never pruned, so drop any that have ended since, and re-trim the one
                    # in progress so the energy delivered since the last poll is not counted again.
                    planned = self.cached_planned_dispatches(IntelligentdeviceID)
                    if planned:
                        self.log("Warn: OctopusAPI: Dispatch fetch failed for intelligent device {}, reusing the last known planned dispatches".format(IntelligentdeviceID))
                else:
                    planned = self.planned_dispatches_for_state(IntelligentdeviceID, planned, current_state)
                    current_state_time = self.now_utc_exact.strftime(TIME_FORMAT)

                # Sort by start time
                planned = sorted([x for x in planned if x.get("start")], key=lambda x: parse_date_time(x.get("start")))
                completed = sorted([x for x in completed if x.get("start")], key=lambda x: parse_date_time(x.get("start")))

                # Prune completed dispatches for results older than 5 days
                completed = [x for x in completed if x.get("start") and parse_date_time(x.get("start")) > self.now_utc_exact - timedelta(days=5)]
                # Store results
                result = {**intelligent_device, **device_setting_result, "current_state": current_state, "current_state_time": current_state_time, "planned_dispatches": planned, "completed_dispatches": completed}
                results[IntelligentdeviceID] = result
        return results

    def live_ev_devices(self, device_result):
        """
        The live EV devices in a devices list answer, each as the identity the cache keeps for it, or None
        when the list failed.

        The electricity meter is listed too, and stays listed after the last EV is deregistered, so an
        answer with no live EV in it is [] - the account has none - where no answer, or a null or empty
        list, is None: the list failed.
        """
        devices = (device_result or {}).get("devices")
        if not devices:
            return None
        live = []
        for device in devices:
            if (device.get("status") or {}).get("current") == "LIVE" and device.get("deviceType") == "ELECTRIC_VEHICLES":
                live.append(
                    {
                        "device_id": device.get("id"),
                        "deviceType": "ELECTRIC_VEHICLES",
                        "status": "LIVE",
                        "is_charger": device.get("__typename") == "SmartFlexChargePoint",
                        "provider": device.get("make"),
                        "model": device.get("model"),
                    }
                )
        return live

    def dispatch_current_state(self, dispatch_result, device_id):
        """
        The device's currentState from a dispatch query answer, e.g. SMART_CONTROL_IN_PROGRESS.

        A failed query keeps the last known state, as it keeps the last known planned dispatches. An
        answer without the state is None, unknown: the car might be plugged in, so its planned list is
        taken as it is rather than judged by a state from an earlier poll - a stale
        SMART_CONTROL_NOT_AVAILABLE would otherwise drop every plan until a state came back.
        """
        if not dispatch_result or dispatch_result.get("flexPlannedDispatches") is None:
            return self.intelligent_devices.get(device_id, {}).get("current_state")
        for device in dispatch_result.get("devices") or []:
            if device.get("id") == device_id:
                return (device.get("status") or {}).get("currentState") or None
        return None

    def cached_planned_dispatches(self, device_id):
        """
        The device's last known planned dispatches, still to come, for a poll that did not get a usable planned list.

        Planned dispatches are never pruned, so any that have ended since are dropped, and the one in
        progress is re-trimmed so the energy delivered since the last poll is not counted again. Copies,
        so the cache itself is left as it was.
        """
        now = self.now_utc_exact
        planned = []
        for cached in self.intelligent_devices.get(device_id, {}).get("planned_dispatches", []):
            cached_end = parse_date_time(cached.get("end"))
            if cached_end and cached_end <= now:
                continue
            dispatch = dict(cached)
            self.trim_started_dispatch(dispatch, now)
            planned.append(dispatch)
        return planned

    def planned_dispatches_for_state(self, device_id, planned, state):
        """
        The planned dispatches to keep from a dispatch query answer, given the device's currentState.

        Unplugged or out of reach (SMART_CONTROL_NOT_AVAILABLE), or with smart control off, the device
        is dispatched nothing, yet Octopus can go on listing the plan it had - seen for 12 hours after a
        car was unplugged, none of it ever completed. Priced as dispatches, that plan has the house
        charge at peak rate on the strength of slots that never come.

        While a smart charge is in progress Octopus re-plans it, and answers an empty planned list
        for a few minutes as it does (seen 2 to 8 minutes, a dozen times a night). The session is still
        running, so the last known plan is kept, for OCTOPUS_PLANNED_EMPTY_HOLD_MINUTES from the first
        empty answer - long enough to bridge a re-plan, short enough that a plan Octopus really has
        ended does not linger. In any other state an empty list means there are no dispatches.
        """
        if state in OCTOPUS_STATES_NOT_DISPATCHING:
            self.intelligent_planned_empty_since.pop(device_id, None)
            if planned and self.intelligent_devices.get(device_id, {}).get("planned_dispatches"):
                self.log("Info: OctopusAPI: Intelligent device {} is {}, ignoring the planned dispatches Octopus still lists for it".format(device_id, state))
            return []
        if planned or state != OCTOPUS_STATE_SMART_CONTROL_IN_PROGRESS:
            self.intelligent_planned_empty_since.pop(device_id, None)
            return planned
        now = self.now_utc_exact
        empty_since = self.intelligent_planned_empty_since.setdefault(device_id, now)
        if now - empty_since >= timedelta(minutes=OCTOPUS_PLANNED_EMPTY_HOLD_MINUTES):
            return []
        kept = self.cached_planned_dispatches(device_id)
        if kept and empty_since == now:
            self.log("Info: OctopusAPI: Intelligent device {} has no planned dispatches while its smart charge is in progress, keeping the last known ones while Octopus re-plans".format(device_id))
        return kept

    def trim_started_dispatch(self, dispatch, now):
        """
        Trim the elapsed portion of a planned dispatch that is already in progress at now: advance its start
        to now and scale charge_in_kwh to the remaining time. decode_octopus_slot does not trim a started slot
        when charge_in_kwh > 0, so without this the already-delivered energy would be double counted,
        inflating predicted car SoC/cost for the active window.

        Also used on a cached dispatch reused after a failed fetch: its start was already advanced to the
        previous poll and its energy scaled to match, so the same proportion trims it again correctly.
        """
        start_date_time = parse_date_time(dispatch.get("start"))
        end_date_time = parse_date_time(dispatch.get("end"))
        if start_date_time and end_date_time and start_date_time < now < end_date_time:
            total_minutes = (end_date_time - start_date_time).total_seconds() / 60
            remaining_minutes = (end_date_time - now).total_seconds() / 60
            if total_minutes > 0:
                delta = dispatch.get("charge_in_kwh")
                if delta is not None:
                    dispatch["charge_in_kwh"] = dp4(delta * remaining_minutes / total_minutes)
                dispatch["start"] = now.strftime(DATE_TIME_STR_FORMAT)

    async def async_intelligent_update_sensor(self, account_id):
        """
        Update the intelligent device sensor
        """
        intelligent_devices = self.get_intelligent_devices()
        if not intelligent_devices:
            # The last car going removes its dispatches, which the plan must pick up
            self.intelligent_dispatch_replan_check([])
            return

        dispatch_slots = []
        for device_id in sorted(intelligent_devices):
            device = intelligent_devices[device_id]
            device_index = self.device_id_to_index_suffix(device_id)
            planned = device.get("planned_dispatches", [])
            completed = device.get("completed_dispatches", [])

            active_event = False
            for dispatch in planned + completed:
                start = dispatch.get("start", None)
                end = dispatch.get("end", None)
                if start and end:
                    start = parse_date_time(start)
                    end = parse_date_time(end)
                    if start <= self.now_utc_exact and end > self.now_utc_exact:
                        active_event = True
            dispatch_attributes = {"friendly_name": "Octopus Intelligent Dispatches", "icon": "mdi:flash", **device}
            self.dashboard_item(self.get_entity_name("binary_sensor", "intelligent_dispatch", index=device_index), "on" if active_event else "off", attributes=dispatch_attributes, app="octopus")
            self.publish_smart_control_switch(device_id, device)
            dispatch_slots.append(planned + completed)

            weekday_target_time = device.get("weekday_target_time", None)
            weekday_target_soc = device.get("weekday_target_soc", None)
            weekend_target_time = device.get("weekend_target_time", None)
            weekend_target_soc = device.get("weekend_target_soc", None)
            # Check if we are on a weekend?
            if self.now_utc_exact.weekday() >= 5:
                target_time = weekend_target_time
                target_soc = weekend_target_soc
            else:
                target_time = weekday_target_time
                target_soc = weekday_target_soc
            if target_time:
                target_time = target_time[:5]  # Only HH:MM
            self.dashboard_item(
                self.get_entity_name("select", "intelligent_target_time", index=device_index), target_time, attributes={"friendly_name": "Octopus Intelligent Target Time", "icon": "mdi:clock-outline", "options": OPTIONS_TIME}, app="octopus"
            )
            self.dashboard_item(self.get_entity_name("number", "intelligent_target_soc", index=device_index), target_soc, attributes={"friendly_name": "Octopus Intelligent Target SOC", "icon": "mdi:battery-percent", "min": 0, "max": 100}, app="octopus")

        self.intelligent_dispatch_replan_check(dispatch_slots)

    def intelligent_dispatch_replan_check(self, dispatch_slots):
        """
        Request a replan when the dispatches, one list per device, differ from the last poll's.

        Nothing else starts a plan cycle when they change - fetch only compares them once a cycle is already
        running, so a new or withdrawn dispatch waited up to 5 minutes (or relied on the entity being on the
        watch list). Only dispatches still to end count: completed records arriving, up to an hour after a
        dispatch, and the 5-day prune cannot change the plan ahead. The first poll after startup is not
        compared, as that cycle runs anyway. A future dispatch's energy counts only as unknown, some or none
        (include_energy=False): a revised amount is left to the next scheduled cycle rather than replanning
        on every poll.
        """
        now = self.now_utc_exact
        upcoming = []
        for slots in dispatch_slots:
            device_slots = []
            for slot in slots:
                try:
                    ended = parse_date_time(slot.get("end")) <= now
                except (ValueError, TypeError, AttributeError):
                    ended = False
                if not ended:
                    device_slots.append(slot)
            upcoming.append(device_slots)
        signature = dispatch_slots_signature(upcoming, now, include_energy=False)
        if self.intelligent_dispatch_signature is not None and signature != self.intelligent_dispatch_signature:
            self.request_replan("Octopus Intelligent dispatches changed")
        self.intelligent_dispatch_signature = signature

    async def async_get_account(self, account_id):
        """
        Get the user's account
        """

        response_data = await self.async_graphql_query(account_query.format(account_id=account_id), "get-account")
        if response_data is None:
            self.log("Error: OctopusAPI: Failed to retrieve account")
            return self.account_data

        response_account = response_data.get("account", {})
        if response_account:
            self.account_data = response_data
        else:
            self.log("Error: OctopusAPI: Failed to retrieve account data for account {}".format(account_id))

        return self.account_data


class Octopus:
    """High-level Octopus rate loading mixin used by the Fetch class.

    Provides methods for downloading rates from URLs, loading intelligent
    dispatch slots, applying free/saving sessions, and converting Octopus
    rate data to per-minute dictionaries.
    """

    def octopus_free_line(self, res, free_sessions):
        """
        Parse a line from the octopus free data
        """

        if res:
            daynumber = res.group(2)
            month = res.group(4)
            time_from = res.group(5)
            time_to = res.group(6)
            if "pm" in time_to:
                is_pm = True
            else:
                is_pm = False
            if "pm" in time_from:
                is_fpm = True
            elif "am" in time_from:
                is_fpm = False
            else:
                is_fpm = is_pm
            time_from = time_from.replace("am", "")
            time_from = time_from.replace("pm", "")
            time_to = time_to.replace("am", "")
            time_to = time_to.replace("pm", "")
            try:
                time_from = int(time_from)
                time_to = int(time_to)
            except (ValueError, TypeError):
                return
            if is_fpm:
                time_from += 12
            if is_pm:
                time_to += 12
            # Convert into timestamp object
            now = datetime.now()
            year = now.year
            time_from = str(time_from)
            time_to = str(time_to)
            daynumber = str(daynumber)
            if len(time_from) == 1:
                time_from = "0" + time_from
            if len(time_to) == 1:
                time_to = "0" + time_to
            if len(daynumber) == 1:
                daynumber = "0" + daynumber

            try:
                timestamp_start = strptime_aware("{} {} {} {} {} Z".format(year, month, daynumber, str(time_from), "00"), "%Y %B %d %H %M %z")
                timestamp_end = strptime_aware("{} {} {} {} {} Z".format(year, month, daynumber, str(time_to), "00"), "%Y %B %d %H %M %z")
                # Change to local timezone, but these times were in local zone so push the hour back to the correct one
                timestamp_start = timestamp_start.astimezone(self.local_tz)
                timestamp_end = timestamp_end.astimezone(self.local_tz)
                timestamp_start = timestamp_start.replace(hour=int(time_from))
                timestamp_end = timestamp_end.replace(hour=int(time_to))
                free_sessions.append({"start": timestamp_start.strftime(TIME_FORMAT), "end": timestamp_end.strftime(TIME_FORMAT), "rate": 0.0})
            except (ValueError, TypeError):
                pass

    def download_octopus_free_func(self, url):
        """
        Download octopus free session data directly from a URL, no caching.
        """
        try:
            r = http_get(url, timeout=120)
        except HttpError as e:
            # HttpError covers HttpTimeout as well as HttpConnectionError - a read timeout is not a connection error (#5743)
            self.log("Warn: Octopus: Unable to download Octopus data from URL {} ({})".format(url, type(e).__name__))
            self.record_status("Warn: Unable to download Octopus free session data", debug=url, had_errors=True)
            return None

        if r.status_code not in [200, 201]:
            self.log("Warn: Octopus: Error downloading Octopus data from URL {}, code {}".format(url, r.status_code))
            self.record_status("Warn: Error downloading Octopus free session data", debug=url, had_errors=True)
            return None

        return r.text

    def _load_octopus_url_cache_from_storage(self):
        """Pre-warm the entire octopus_url_cache (free sessions and rates) from storage on first call after restart."""
        components = getattr(self, "components", None)
        storage = components.get_component("storage") if components else None
        if self.octopus_url_cache_loaded or not storage:
            return
        try:
            self.octopus_url_cache_loaded = True
            data = run_async(storage.load(OCTOPUS_URL_CACHE_MODULE, OCTOPUS_URL_CACHE_NAME))
            if data:
                self.octopus_url_cache = decode_octopus_url_cache(data, log=self.log, packed=True)
                self.log("Octopus: Loaded URL cache from storage ({} entries)".format(len(self.octopus_url_cache)))
                return
            # No JSON cache: on the first start after upgrading, fall back once on the YAML file the old version wrote,
            # so a failed first download still has rates. Saving it as JSON straight away means it is never read again.
            legacy = run_async(storage.load(OCTOPUS_URL_CACHE_MODULE, OCTOPUS_URL_CACHE_LEGACY_NAME))
            if legacy:
                self.octopus_url_cache = adopt_legacy_octopus_url_cache(legacy, log=self.log)
                self.log("Octopus: Loaded URL cache from the previous version's YAML file ({} entries), saving it as JSON".format(len(self.octopus_url_cache)))
                if self.octopus_url_cache:
                    self._save_octopus_url_cache_to_storage()
        except Exception as e:
            self.log("Warn: Octopus: Failed to load URL cache from storage: {}".format(e))

    def _save_octopus_url_cache_to_storage(self):
        """Persist the entire octopus_url_cache (free sessions and rates) to storage so it survives restarts."""
        components = getattr(self, "components", None)
        storage = components.get_component("storage") if components else None
        if not storage:
            return

        # Prune entries older than 2 days so stale keys (e.g. after a tariff URL change) don't accumulate forever
        now = datetime.now()
        stale = [url for url, entry in self.octopus_url_cache.items() if not isinstance(entry, dict) or not entry.get("stamp") or (now - entry["stamp"]) > timedelta(days=2)]
        for url in stale:
            del self.octopus_url_cache[url]
        if stale:
            self.log("Octopus: Pruned {} stale URL cache entries (older than 2 days)".format(len(stale)))

        try:
            run_async(storage.save(OCTOPUS_URL_CACHE_MODULE, OCTOPUS_URL_CACHE_NAME, encode_octopus_url_cache(self.octopus_url_cache), format="json", expiry=datetime.now(timezone.utc) + timedelta(hours=8)))
        except Exception as e:
            self.log("Warn: Octopus: Failed to save URL cache to storage: {}".format(e))

    def download_octopus_free(self, url):
        """
        Download octopus free session data.
        If response is JSON, parse as Go API response. Otherwise, use legacy HTML parsing.
        Caches the parsed sessions list (not the raw response) to avoid retaining large text bodies.
        On first call after a restart, pre-warms the in-memory cache from storage before checking expiry.
        """
        # Pre-warm the entire cache from storage once per process lifetime
        self._load_octopus_url_cache_from_storage()

        # Check the cache first
        now = datetime.now()
        if url in self.octopus_url_cache:
            stamp = self.octopus_url_cache[url]["stamp"]
            cached_midnight = self.octopus_url_cache[url].get("midnight_utc")
            age = now - stamp

            # Cache is valid if: age < 30 minutes AND midnight_utc hasn't changed (to avoid stale data after midnight)
            if age.total_seconds() < (30 * 60) and cached_midnight == self.midnight_utc:
                self.log("Octopus: Return cached octopus data for {} age {} minutes".format(url, dp1(age.total_seconds() / 60)))
                return PackedUrlCacheRates.unpack(self.octopus_url_cache[url]["data"])
            elif cached_midnight != self.midnight_utc:
                self.log("Octopus: Cached octopus data for {} is stale (midnight crossed), re-downloading".format(url))

        free_sessions = []
        pdata = self.download_octopus_free_func(url)
        if not pdata:
            return free_sessions

        # Check if response is JSON (Go API) or HTML (legacy)
        try:
            data = json.loads(pdata)
            sessions = data.get("sessions", [])

            # Convert Go API format to PredBat format
            for session in sessions:
                if "session_start" in session and "session_end" in session:
                    start_time = datetime.fromisoformat(session["session_start"].replace("Z", "+00:00"))
                    end_time = datetime.fromisoformat(session["session_end"].replace("Z", "+00:00"))

                    start_local = start_time.astimezone(self.local_tz)
                    end_local = end_time.astimezone(self.local_tz)

                    predbat_session = {"start": start_local.strftime(TIME_FORMAT), "end": end_local.strftime(TIME_FORMAT), "rate": 0.0}
                    free_sessions.append(predbat_session)

        except json.JSONDecodeError:
            # Not JSON, use legacy HTML parsing
            free_sessions = self.download_octopus_free_legacy(pdata)

        self.octopus_url_cache[url] = {"stamp": now, "midnight_utc": self.midnight_utc, "data": free_sessions}
        self._save_octopus_url_cache_to_storage()
        return free_sessions

    def download_octopus_free_legacy(self, pdata):
        """
        Legacy method: Parse HTML directly (fallback only).
        Kept for backward compatibility when Go API is unavailable.
        """
        free_sessions = []
        if not pdata:
            return free_sessions

        # Legacy parsing logic - basic pattern matching
        for line in pdata.split("\n"):
            # Look for the most common current format
            # "Last Free Electricity Session: DOUBLE Session 12-2pm, Sunday 7th September"
            if "Free Electricity Session:" in line or "Last Free Electricity:" in line:
                # Extract session time and date with regex
                match = re.search(r"(\d{1,2})-(\d{1,2})(am|pm),?\s+(\w+day)\s+(\d{1,2})(?:st|nd|rd|th)\s+(\w+)", line, re.IGNORECASE)
                if match:
                    start_hour = int(match.group(1))
                    end_hour = int(match.group(2))
                    period = match.group(3).lower()
                    day_num = int(match.group(5))
                    month = match.group(6)

                    session = self.create_free_session_simple(start_hour, end_hour, period, day_num, month)
                    if session:
                        free_sessions.append(session)
                        self.log(f"Octopus: Legacy parser found session: {session['start']} to {session['end']}")

            # Legacy format support for older patterns
            if "Free Electricity:" in line:
                res = re.search(r"Free Electricity:\s+(\S+)\s+(\d+)(\S+)\s+(\S+)\s+(\S+)-(\S+)", line)
                self.octopus_free_line(res, free_sessions)

        return free_sessions

    def to_aware_tz(self, dt):
        """
        Converts a naive datetime object to an aware datetime object
        using the pytz library.
        """
        local_tz = pytz.timezone(self.args.get("timezone", "Europe/London"))
        # The .localize() method makes the naive datetime object aware.
        aware_dt = local_tz.localize(dt)
        return aware_dt

    def create_free_session_simple(self, start_hour, end_hour, period, day_num, month):
        """
        Create a free session from basic components (simplified legacy method).
        """
        try:
            # Adjust hours for AM/PM
            if period == "pm" and start_hour != 12:
                start_hour += 12
                end_hour += 12
            elif period == "am" and start_hour == 12:
                start_hour = 0
                if end_hour == 12:
                    end_hour = 0

            # Simple month parsing
            month_names = ["january", "february", "march", "april", "may", "june", "july", "august", "september", "october", "november", "december"]
            month_num = None
            for i, month_name in enumerate(month_names, 1):
                if month.lower().startswith(month_name[:3]):
                    month_num = i
                    break

            if not month_num:
                return None

            # Create session

            year = datetime.now().year
            start_time = datetime(year, month_num, day_num, start_hour, 0)
            end_time = datetime(year, month_num, day_num, end_hour, 0)

            # Determine if the specified date is in or out of daylight savings time
            start_time = self.to_aware_tz(start_time)
            end_time = self.to_aware_tz(end_time)
            return {"start": start_time.strftime(TIME_FORMAT), "end": end_time.strftime(TIME_FORMAT), "rate": 0.0}

        except Exception as e:
            self.log(f"Octopus: Error in create_free_session_simple: {e}")
            return None

    def download_octopus_rates(self, url):
        """
        Download octopus rates directly from a URL or return from cache if recent
        Retry 3 times and then throw error
        """
        legacy_url = url
        url = migrate_octopus_url(url)
        if url != legacy_url and legacy_url not in self.octopus_url_migrated:
            self.octopus_url_migrated.add(legacy_url)
            self.log("Warn: Octopus: URL {} uses the old Octopus API address, using {} instead - please update apps.yaml".format(legacy_url, url))

        self.log("Octopus: Download Octopus rates from {}".format(url))

        # Pre-warm the entire cache from storage once per process lifetime (shared with free sessions).
        # Done before any in-memory population so the one-shot storage load cannot clobber freshly cached entries.
        self._load_octopus_url_cache_from_storage()

        # Rates cached under the old address before the upgrade stay the fallback for a failed download
        if url != legacy_url and url not in self.octopus_url_cache and legacy_url in self.octopus_url_cache:
            self.octopus_url_cache[url] = self.octopus_url_cache.pop(legacy_url)

        # Check the cache first
        now = datetime.now()
        if url in self.octopus_url_cache:
            stamp = self.octopus_url_cache[url]["stamp"]
            cached_midnight = self.octopus_url_cache[url].get("midnight_utc")
            # Each read is a new dict the caller owns, so changing it cannot reach the cache
            pdata = PackedUrlCacheRates.unpack(self.octopus_url_cache[url]["data"])
            age = now - stamp
            # Cache is valid if: age < 30 minutes AND midnight_utc hasn't changed (to avoid stale rates after midnight)
            if age.total_seconds() < (30 * 60) and cached_midnight == self.midnight_utc:
                self.log("Octopus: Return cached octopus data for {} age {} minutes".format(url, dp1(age.total_seconds() / 60)))
                return pdata
            elif cached_midnight != self.midnight_utc:
                self.log("Octopus: Cached octopus data for {} is stale (midnight crossed), re-downloading".format(url))

        # Retry up to 3 minutes
        for _retry in range(3):
            pdata = self.download_octopus_rates_func(url)
            if pdata:
                break

        # Download failed?
        if not pdata:
            self.log("Warn: Octopus: Unable to download Octopus data from URL {} (data empty)".format(url))
            self.record_status("Warn: Octopus: Unable to download Octopus data from cloud", debug=url, had_errors=True)
            if url in self.octopus_url_cache:
                pdata = PackedUrlCacheRates.unpack(self.octopus_url_cache[url]["data"])
                return pdata
            else:
                raise ValueError

        # Downloaded data with a valid response but nothing covering the current time onward -
        # e.g. a retired Octopus product whose URL still returns historical results (#2726).
        # Retrying wouldn't help (the URL isn't broken, the product behind it is stale), so this
        # is checked once per fresh download rather than inside the retry loop above.
        if max(pdata.keys(), default=-1) < self.minutes_now:
            self.log("Warn: Octopus: Downloaded data from URL {} has no current or future rates - the product may have been retired, check the URL in apps.yaml".format(url))
            self.record_status("Warn: Octopus: URL has no current rates, check apps.yaml", debug=url, had_errors=True)
            if url in self.octopus_url_cache:
                pdata = PackedUrlCacheRates.unpack(self.octopus_url_cache[url]["data"])
                return pdata
            else:
                raise ValueError

        # Cache New Octopus data
        self.octopus_url_cache[url] = {}
        self.octopus_url_cache[url]["stamp"] = now
        self.octopus_url_cache[url]["midnight_utc"] = self.midnight_utc
        # Held packed (or as a copy), so the dict returned below is the caller's own
        self.octopus_url_cache[url]["data"] = PackedUrlCacheRates.pack_copy(pdata)
        self._save_octopus_url_cache_to_storage()
        return pdata

    def download_octopus_rates_func(self, url):
        """
        Download octopus rates directly from a URL
        """
        mdata = []

        pages = 0

        while url and pages < 3:
            if self.debug_enable:
                self.log("Download {}".format(url))
            try:
                r = http_get(url, headers={"accept": "application/json", "user-agent": "predbat/1.0"}, timeout=20)
            except HttpError as e:
                # HttpError covers HttpTimeout as well as HttpConnectionError - a read timeout is not a connection error (#5743)
                self.log("Warn: Octopus: Unable to download Octopus data from URL {} ({})".format(url, type(e).__name__))
                self.record_status("Warn: Unable to download Octopus data from cloud", debug=url, had_errors=True)
                return {}
            if r.status_code not in [200, 201]:
                self.log("Warn: Octopus: Error downloading Octopus data from URL {}, code {}".format(url, r.status_code))
                self.record_status("Warn: Octopus: Error downloading Octopus data from cloud", debug=url, had_errors=True)
                return {}
            try:
                data = r.json()
            except HttpJSONDecodeError:
                self.failures_total += 1
                self.log("Warn: Octopus: Error downloading Octopus data from URL {} (JSONDecodeError)".format(url))
                self.record_status("Warn: Octopus: Error downloading Octopus data from cloud", debug=url, had_errors=True)
                return {}
            if "results" in data:
                mdata += data["results"]
            else:
                self.log("Warn: Octopus: Error downloading Octopus data from URL {} (No Results)".format(url))
                self.record_status("Warn: Octopus: Error downloading Octopus data from cloud", debug=url, had_errors=True)
                return {}
            # The new host still links further pages on the old one (GH#5786)
            url = migrate_octopus_url(data.get("next", None))
            pages += 1

        mdata = filter_payment_method(mdata)
        pdata, _ = minute_data(mdata, 3, self.midnight_utc, "value_inc_vat", "valid_from", backwards=False, to_key="valid_to")
        return pdata

    def octopus_slots_signature(self, octopus_slots):
        """
        Build a single change-detection signature value for the intelligent dispatch slots.

        Returns an opaque tuple intended only to be compared for equality against another signature -
        callers should not index into it. Per-car grouping is preserved inside so a slot moving
        between cars still registers as a change. Timestamps are normalised to the parsed instant so
        equivalent values in different formats (+0000 vs +00:00 vs Z) do not register as a change;
        an unparseable value falls back to its raw string (and never raises) so a genuine change is
        still detected without breaking the update cycle.

        An in-progress dispatch has its start advanced to now and its charge_in_kwh scaled to the
        remaining time on every component refresh (see async_get_intelligent_devices). Comparing the
        raw slots would therefore report a change on every cycle throughout an active charging window
        and force a needless replan each time. For a currently active slot the signature keeps only
        the stable fields (window end, source, location); genuine changes - new/removed slots, a
        moved window end, a revised future slot, a future slot becoming active - still alter it.

        A held slot (octopus_held_dispatches()) is left out: it only re-states a half hour a planned dispatch
        already priced, and the one for the half hour in progress ends at now, so moves every cycle.
        """
        return dispatch_slots_signature([[slot for slot in car_slots if not slot.get("held", False)] for car_slots in octopus_slots], self.now_utc)

    def load_free_slot(self, octopus_free_slots, rate_dict, export=False, rate_replicate=None):
        """
        Load octopus free session slot into rate_dict (in place)

        A slot whose start/end cannot be decoded is skipped entirely - it must not
        re-apply the previous slot's rate over the previous slot's minute range.
        """
        if rate_replicate is None:
            rate_replicate = {}

        for octopus_free_slot in octopus_free_slots:
            start = octopus_free_slot["start"]
            end = octopus_free_slot["end"]
            rate = octopus_free_slot["rate"]

            if start and end:
                try:
                    start = str2time(start)
                    end = str2time(end)
                except (ValueError, TypeError):
                    start = None
                    end = None
                    self.log("Warn: Octopus: Unable to decode Octopus free session start/end time {}".format(octopus_free_slot))

                if start and end:
                    # forecast_minutes is a duration from minutes_now, while start/end are absolute
                    # minutes from midnight_utc - so the window end is minutes_now + forecast_minutes.
                    # load_saving_slot() and load_axle_slot() both bound themselves that way.
                    start_minutes = minutes_to_time(start, self.midnight_utc)
                    end_minutes = min(minutes_to_time(end, self.midnight_utc), self.forecast_minutes + self.minutes_now)

                    if start_minutes >= 0 and end_minutes != start_minutes and start_minutes < (self.forecast_minutes + self.minutes_now):
                        self.log("Setting Octopus free session in range {} - {} export {} rate {}".format(self.time_abs_str(start_minutes), self.time_abs_str(end_minutes), export, rate))
                        for minute in range(start_minutes, end_minutes):
                            if export:
                                rate_dict[minute] = rate
                            else:
                                rate_dict[minute] = min(rate, rate_dict[minute])
                                self.load_scaling_dynamic[minute] = self.load_scaling_free
                            rate_replicate[minute] = "saving"

    def load_saving_slot(self, octopus_saving_slots, rate_dict, export=False, rate_replicate=None, scale_only=False):
        """
        Load octopus saving session slot into rate_dict (in place)

        With scale_only only the household's load scaling is applied, leaving the rates alone: for a joined session the
        plan is made without pricing in (#2090), which the household still cuts its usage for.

        A Power Down (TURN_DOWN, or a slot with no event type) pays for importing less, so the session
        rate is added to both import and export: import costs more and export earns more. A Power Up
        (TURN_UP) pays for importing more, so the rate is subtracted from both: import costs less, and
        exporting gives up reward, so it earns less (#6470). The import price can go below zero when the
        reward is bigger than the tariff. load_scaling_saving assumes the household cuts its usage, so it
        only applies to a Power Down.
        """
        if rate_replicate is None:
            rate_replicate = {}
        start_minutes = 0
        end_minutes = 0

        for octopus_saving_slot in octopus_saving_slots:
            start = octopus_saving_slot["start"]
            end = octopus_saving_slot["end"]
            rate = octopus_saving_slot["rate"]
            state = octopus_saving_slot["state"]
            turn_up = octopus_saving_slot.get("event_type", None) == "TURN_UP"
            if turn_up:
                rate = -rate

            if start and end:
                try:
                    start = str2time(start)
                    end = str2time(end)
                except (ValueError, TypeError):
                    start = None
                    end = None
                    self.log("Warn: Octopus: Unable to decode Octopus saving session start/end time {}".format(octopus_saving_slot))
            if state and (not start or not end):
                self.log("Octopus: Currently in saving session, assume current 30 minute slot")
                start_minutes = int(self.minutes_now / 30) * 30
                end_minutes = start_minutes + 30
            elif start and end:
                start_minutes = minutes_to_time(start, self.midnight_utc)
                end_minutes = min(minutes_to_time(end, self.midnight_utc), self.forecast_minutes + self.minutes_now)

            if start_minutes < (self.forecast_minutes + self.minutes_now) and scale_only:
                if not turn_up:
                    for minute in range(start_minutes, end_minutes):
                        if minute in rate_dict:
                            self.load_scaling_dynamic[minute] = self.load_scaling_saving
            elif start_minutes < (self.forecast_minutes + self.minutes_now):
                self.log("Octopus: Setting Octopus {} session in range {} - {} export {} rate {}".format("Power Up" if turn_up else "saving", self.time_abs_str(start_minutes), self.time_abs_str(end_minutes), export, rate))
                for minute in range(start_minutes, end_minutes):
                    if minute in rate_dict:
                        rate_dict[minute] += rate
                        rate_replicate[minute] = "saving"
                        if not export and not turn_up:
                            self.load_scaling_dynamic[minute] = self.load_scaling_saving

    def decode_octopus_slot(self, car_n, slot, raw=False, boundaries_only=False):
        """
        Decode IOG slot

        boundaries_only skips the kWh/source/location handling below - including the "remove
        empty slots" check, which real HA-integration started_dispatches entries (start/end only,
        no kWh, source or location) would otherwise trip, decoding them as empty (#4516 Stage 1's
        build_dispatch_timeline() review). Only start/end are meaningful there.
        """
        if "start" in slot:
            start = strptime_aware(slot["start"], TIME_FORMAT)
            end = strptime_aware(slot["end"], TIME_FORMAT)
        else:
            start = strptime_aware(slot["startDtUtc"], TIME_FORMAT_OCTOPUS)
            end = strptime_aware(slot["endDtUtc"], TIME_FORMAT_OCTOPUS)

        source = slot.get("source", "")
        location = slot.get("location", "")

        start_minutes = minutes_to_time(start, self.midnight_utc)
        end_minutes = minutes_to_time(end, self.midnight_utc)
        org_minutes = end_minutes - start_minutes

        # Cap slot times into the forecast itself
        if not raw:
            start_minutes = max(start_minutes, 0)
            end_minutes = max(min(end_minutes, self.forecast_minutes + self.minutes_now), start_minutes)

        if start_minutes == end_minutes:
            return 0, 0, 0, source, location

        if boundaries_only:
            return start_minutes, end_minutes, 0, source, location

        cap_minutes = end_minutes - start_minutes

        # The load expected is stored in chargeKwh for the period in use
        if "charge_in_kwh" in slot:
            kwh = slot.get("charge_in_kwh", None)
        elif "energy" in slot:
            kwh = slot.get("energy", None)
        else:
            kwh = slot.get("chargeKwh", None)

        # Remove empty slots
        if kwh is None and location == "" and source == "":
            return 0, 0, 0, source, location

        # Create kWh if missing
        if kwh is None:
            kwh = org_minutes * self.car_charging_rate[car_n] / 60.0

        try:
            kwh = abs(float(kwh))
        except (ValueError, TypeError):
            kwh = 0.0

        if org_minutes > 0:
            kwh = kwh * cap_minutes / org_minutes
        else:
            kwh = 0

        return start_minutes, end_minutes, kwh, source, location

    def dispatch_never_happened(self, dispatch_end, kwh):
        """
        Whether a dispatch is over and delivered nothing, so it is taken never to have happened and uses none of the daily
        cap: a withdrawn planned slot Octopus has not dropped yet, or one that genuinely delivered nothing. One still to
        come or running is kept even at zero kWh, as its kWh is usually synthesised. Shared by rate_add_io_slots() and
        octopus_slot_segments() so the two cap counters drop the same dispatches (#6483).
        """
        return dispatch_end <= self.minutes_now and kwh <= 0

    def dispatch_billed_off_peak(self, car_n, source, location, start_minutes, end_minutes, held=False):
        """
        Decide whether an Octopus Intelligent dispatch should be priced at the off-peak rate.

        The location test only applies to dispatches that haven't finished yet. Octopus bills a
        completed smart-charge dispatch at the off-peak rate regardless of the location it ends up
        reported at, and that label is not stable - a completed dispatch can be retroactively
        relabelled AT_HOME to AWAY hours after it ran. Since rate_import is rebuilt from the tariff
        every cycle, such a relabel would silently un-stamp the cheap rate on minutes that have
        already been metered, and today_cost() re-prices the whole day, so the day's cost steps up
        on an hour with no import at all (issue #4946). A slot still to come is a different matter
        and keeps the location test: a genuinely-away car would otherwise have the planner import
        against a cheap window that never materialises (the GH#4516 family).

        A dispatch straddling minutes_now is deliberately treated as not-yet-completed, so its
        already-elapsed minutes keep the location test until it finishes. Keying the exemption on
        the start instead would stamp the whole remaining tail of a multi-hour window cheap, which
        is the #4516 risk above; the residual is bounded by one in-progress dispatch and is
        strictly narrower than the pre-#4946 behaviour, where every AWAY minute stayed mispriced.

        This is only the off-peak *eligibility* test - callers still apply the midday-to-midday
        slot cap on top, so a completed dispatch beyond the day's budget is still priced at
        rate_max_base. That is deliberate: Octopus's 6-hour guarantee is a daily allowance and a
        completed dispatch consumes it like any other.

        A dispatch too short to trust (see dispatch_too_short()) is not eligible either, completed or not:
        it was never priced cheap while it was to come, so it cannot step the day's cost up once it is over.
        A held half hour (octopus_held_dispatches()) is exempt: it passed this test when it was seen running,
        and the one in progress only runs to now, so it can be any length.

        Octopus also lists charging the car does away from home as completed dispatches, labelled AWAY or
        UNABLE_TO_IDENTIFY like a relabelled home dispatch, and that charging does not make the home meter
        cheap (#6364). So a completed dispatch reported anywhere but AT_HOME is only off-peak if Octopus's
        Smart Control was running a charge in it (octopus_smart_control_ran()): a home dispatch shows
        SMART_CONTROL_IN_PROGRESS, a charge away from home SMART_CONTROL_NOT_AVAILABLE, and with Smart
        Control switched off SMART_CONTROL_OFF. Unless the state was watched for (nearly) all of it the exemption stands.

        :param car_n: Car the dispatch belongs to
        :param source: Dispatch source, e.g. smart-charge, bump-charge, BOOST or charger-schedule
        :param location: Dispatch location label - AT_HOME, AWAY, UNABLE_TO_IDENTIFY or blank
        :param start_minutes: Dispatch start time in minutes from midnight - the dispatch's own, not a trimmed piece of it
        :param end_minutes: Dispatch end time in minutes from midnight - likewise
        :param held: True for a held half hour from octopus_held_dispatches()
        :return: True if the dispatch is eligible for the off-peak rate
        """
        return self.dispatch_off_peak_refusal(car_n, source, location, start_minutes, end_minutes, held) is None

    def dispatch_off_peak_refusal(self, car_n, source, location, start_minutes, end_minutes, held=False):
        """
        Why a dispatch is not eligible for the off-peak rate, as one of the OFF_PEAK_REFUSED_* reasons, or None when it
        is. The test itself is described in dispatch_billed_off_peak(); the reason lets the slot log say why.
        """
        # Ignore bump-charge slots as their cost won't change
        if source in OCTOPUS_MANUAL_DISPATCH_SOURCES:
            return OFF_PEAK_REFUSED_MANUAL
        # A charger's own schedule on a tariff with no dispatch rate: car load only, never a cheap slot
        if source == DISPATCH_SOURCE_CHARGER_SCHEDULE:
            return OFF_PEAK_REFUSED_CHARGER_SCHEDULE
        if not held and self.dispatch_too_short(car_n, start_minutes, end_minutes):
            return OFF_PEAK_REFUSED_SHORT
        if end_minutes > self.minutes_now:
            return None if not location or location == "AT_HOME" else OFF_PEAK_REFUSED_AWAY
        if held or not location or location == "AT_HOME":
            return None
        if self.octopus_smart_control_ran(car_n, start_minutes, end_minutes) is False:
            return OFF_PEAK_REFUSED_NOT_CHARGED
        return None

    def octopus_smart_period(self, when):
        """
        The half hour a time falls in, as the epoch second it starts at, as octopus_smart_seen records smart charges.
        """
        return int(when.timestamp() // OCTOPUS_SMART_PERIOD_SECONDS * OCTOPUS_SMART_PERIOD_SECONDS)

    def octopus_smart_state(self, entity_id, now=None):
        """
        Octopus's Smart Control state for the car whose dispatches come from entity_id (its octopus_intelligent_slot),
        e.g. SMART_CONTROL_IN_PROGRESS, or None when it cannot be read or is not one of OCTOPUS_SMART_WATCHED_STATES.

        Predbat's own Octopus component carries it as the current_state attribute of that sensor, with the time it was
        read in current_state_time. A failed dispatch query keeps the last known state, so given now, a state read more
        than OCTOPUS_SMART_STALE_SECONDS before it is None: a stale SMART_CONTROL_NOT_AVAILABLE must not count as
        watching a smart charge that ran meanwhile.

        The Octopus Energy integration has a sensor of its own for it, named after the dispatching sensor:
        binary_sensor.octopus_energy_<device_id>_intelligent_dispatching has sensor.octopus_energy_<device_id>_intelligent_state
        (the integration's "Current State" sensor), and binary_sensor.octopus_energy_intelligent_dispatching has
        sensor.octopus_energy_intelligent_state.
        """
        if not entity_id or not isinstance(entity_id, str) or entity_id.startswith("re:"):
            return None
        state = self.get_state_wrapper(entity_id=entity_id, attribute="current_state")
        if state and now is not None:
            read_at = self.get_state_wrapper(entity_id=entity_id, attribute="current_state_time")
            if read_at:
                try:
                    if (now - strptime_aware(read_at, TIME_FORMAT)).total_seconds() > OCTOPUS_SMART_STALE_SECONDS:
                        return None
                except (ValueError, TypeError):
                    return None
        if not state:
            match = re.match(r"^binary_sensor\.(octopus_energy(?:_.+)?)_intelligent_dispatching$", entity_id)
            if match:
                state = self.get_state_wrapper(entity_id="sensor.{}_intelligent_state".format(match.group(1)))
        if not isinstance(state, str) or state.upper() not in OCTOPUS_SMART_WATCHED_STATES:
            return None
        return state.upper()

    def octopus_smart_merge(self, spans):
        """
        The stretches of time the Smart Control state was watched for, as sorted [start, end] epoch seconds, with any
        two closer than OCTOPUS_SMART_BRIDGE_SECONDS joined into one.
        """
        merged = []
        for start, end in sorted(spans):
            if merged and start - merged[-1][1] <= OCTOPUS_SMART_BRIDGE_SECONDS:
                merged[-1][1] = max(merged[-1][1], end)
            else:
                merged.append([start, end])
        return merged

    def octopus_smart_record(self, car_n, entity_id, now):
        """
        Add a reading of Octopus's Smart Control state for car_n at now to octopus_smart_seen, which holds per car:
        - charging: the half hours a reading showed a smart charge in progress in;
        - seen: the stretches of time the state was watched for (see octopus_smart_merge()).
        Called every cycle and from the 15 second poll.

        Completed dispatches arrive an hour or more after they ran, so the state has to be recorded as it happens for
        octopus_smart_control_ran() to judge them. Kept for OCTOPUS_SMART_KEEP_DAYS, longer than Octopus lists them for.

        :return: True when this reading is the first to show a smart charge in its half hour, so it is worth saving now
        """
        state = self.octopus_smart_state(entity_id, now)
        if state is None:
            return False
        when = int(now.timestamp())
        record = self.octopus_smart_seen.setdefault(car_n, {"charging": set(), "seen": []})
        started = False
        if state == OCTOPUS_STATE_SMART_CONTROL_IN_PROGRESS:
            period = self.octopus_smart_period(now)
            started = period not in record["charging"]
            record["charging"].add(period)
        oldest = when - OCTOPUS_SMART_KEEP_DAYS * 24 * 60 * 60
        record["charging"] = {period for period in record["charging"] if period >= oldest}
        record["seen"] = [span for span in self.octopus_smart_merge(record["seen"] + [[when, when]]) if span[1] >= oldest]
        return started

    def octopus_smart_poll(self, now=None):
        """
        Called from the 15 second loop between plan cycles: read each car's Smart Control state into
        octopus_smart_seen (see octopus_smart_record()), so a short smart charge between two cycles is not missed.
        A smart charge seen in a new half hour is saved at once, not at the next cycle, so a restart cannot lose it.
        """
        now = now if now is not None else datetime.now(timezone.utc)
        started = False
        for car_n, entity_id in self.octopus_smart_entities.items():
            started |= self.octopus_smart_record(car_n, entity_id, now)
        if started:
            self.octopus_smart_save()

    def octopus_smart_control_ran(self, car_n, start_minutes, end_minutes):
        """
        Whether Octopus's Smart Control was running a charge for car_n in a past dispatch: True when it showed
        SMART_CONTROL_IN_PROGRESS in any half hour the dispatch touches; False when it did not, and the state was
        watched for all of the dispatch bar OCTOPUS_SMART_UNSEEN_SECONDS; and None otherwise, when there is no evidence
        either way (Predbat not running for part of it, no state sensor).

        :param car_n: Car the dispatch belongs to
        :param start_minutes: Dispatch start in minutes from midnight
        :param end_minutes: Dispatch end in minutes from midnight
        """
        record = self.octopus_smart_seen.get(car_n)
        if not record or self.midnight_utc is None or end_minutes <= start_minutes:
            return None
        start = self.midnight_utc + timedelta(minutes=start_minutes)
        start_ts = start.timestamp()
        end_ts = (self.midnight_utc + timedelta(minutes=end_minutes)).timestamp()
        period = self.octopus_smart_period(start)
        while period < end_ts:
            if period in record["charging"]:
                return True
            period += OCTOPUS_SMART_PERIOD_SECONDS
        watched = sum(max(0, min(span_end, end_ts) - max(span_start, start_ts)) for span_start, span_end in record["seen"])
        # Some of it must have been watched: a dispatch no longer than the allowance is otherwise "watched" from nothing
        return False if watched > 0 and end_ts - start_ts - watched <= OCTOPUS_SMART_UNSEEN_SECONDS else None

    def octopus_smart_state_saved(self):
        """
        octopus_smart_seen in a form storage can hold: per car, the half hours a smart charge was seen in and the
        stretches of time the state was watched for, oldest first.
        """
        return {str(car_n): {"charging": sorted(record["charging"]), "seen": [list(span) for span in record["seen"]]} for car_n, record in sorted(self.octopus_smart_seen.items()) if record["charging"] or record["seen"]}

    def octopus_smart_save(self):
        """
        Save octopus_smart_seen to storage when it has changed since the last save, so a restart does not forget
        which half hours Smart Control ran a charge in before Octopus lists them as completed.
        """
        state = self.octopus_smart_state_saved()
        if state == self.octopus_smart_saved:
            return
        storage = self.components.get_component("storage") if self.components else None
        if not storage:
            return
        try:
            expiry = datetime.now(timezone.utc) + timedelta(days=OCTOPUS_SMART_KEEP_DAYS)
            if run_async(storage.save("predbat", "octopus_smart_control", {"cars": state}, format="json", expiry=expiry)):
                self.octopus_smart_saved = state
            else:
                self.log("Warn: Octopus Intelligent: failed to save the record of the Smart Control state")
        except Exception as e:
            self.log("Warn: Octopus Intelligent: failed to save the record of the Smart Control state: {}".format(e))

    def octopus_smart_load(self):
        """
        Restore octopus_smart_seen, saved by octopus_smart_save(), at start up.
        """
        storage = self.components.get_component("storage") if self.components else None
        if not storage:
            return
        try:
            data = run_async(storage.load("predbat", "octopus_smart_control"))
        except Exception as e:
            self.log("Warn: Octopus Intelligent: failed to load the record of the Smart Control state: {}".format(e))
            return
        cars = data.get("cars") if isinstance(data, dict) else None
        if not isinstance(cars, dict):
            return
        for key, entry in cars.items():
            try:
                car_n = int(key)
                charging = {int(period) for period in entry.get("charging", [])}
                seen = [[int(start), int(end)] for start, end in entry.get("seen", [])]
            except (ValueError, TypeError, AttributeError):
                continue
            if charging or seen:
                record = self.octopus_smart_seen.setdefault(car_n, {"charging": set(), "seen": []})
                record["charging"] |= charging
                record["seen"] = self.octopus_smart_merge(record["seen"] + seen)
        self.octopus_smart_saved = self.octopus_smart_state_saved()

    def dispatch_too_short(self, car_n, start_minutes, end_minutes):
        """
        Whether an Octopus Intelligent dispatch is too short to be trusted as off-peak.

        Octopus now issues dispatches as short as one minute. A car is unlikely to start charging in one,
        yet rounded out to its half hour such a dispatch would have the planner charge the house battery at
        the cheap rate for thirty minutes. So a dispatch shorter than OCTOPUS_SLOT_MIN_MINUTES is only cheap
        in a half hour dynamic load saw the car charging in (dynamic_load_car_confirmed_periods). That needs
        octopus_intelligent_dynamic On and a car_charging_now sensor - the 15 second poll is the only check
        fine enough to catch a one-minute dispatch - or, much less reliably, the car inside the CT clamp.

        Never under the window billing rule (dispatch_billing_window()): the supplier bills the whole planned
        window whether the car charges or not, and dynamic load confirms nothing there.

        start_minutes/end_minutes must be the dispatch's own boundaries: load_octopus_slots() trims and splits
        slots, and the last few minutes left of a long dispatch are not a short one.
        """
        if end_minutes - start_minutes >= OCTOPUS_SLOT_MIN_MINUTES:
            return False
        if self.dispatch_billing_window():
            return False
        periods = self.dynamic_load_car_confirmed_periods.get(car_n, set())
        period_start, period_end = round_out_to_period(start_minutes, end_minutes)
        for period in range(period_start, period_end, 30):
            if self.midnight_utc + timedelta(minutes=period + 30) in periods:
                return False
        return True

    def get_octopus_slot_max(self):
        """
        Resolve the Octopus Intelligent daily low-rate slot cap.

        An explicit apps.yaml octopus_slot_max always wins. Otherwise IOG-SMB tariffs, which
        Octopus enforces a 6-hour daily cap on, default to 12 slots; every other tariff
        (including the older INTELLI-VAR) stays uncapped. The tariff code comes from
        octopus_import_tariff_code().
        """
        if "octopus_slot_max" in self.args:
            return self.get_arg("octopus_slot_max", OCTOPUS_SLOT_MAX_DEFAULT)

        if OctopusAPI.has_six_hour_cap(self.octopus_import_tariff_code()):
            return OCTOPUS_SLOT_MAX_CAPPED
        return OCTOPUS_SLOT_MAX_DEFAULT

    def octopus_import_tariff_code(self):
        """
        The Octopus import tariff code, or None if it is not known.

        Taken from the Octopus Direct component when there is one. Otherwise (rates from the Octopus
        Energy integration, #6478) from the metric_octopus_import entity's tariff attribute, falling
        back to tariff_code, the same attributes import_export_is_agile() reads in futurerate.py.
        """
        components = getattr(self, "components", None)
        octopus_api = components.get_component("octopus") if components else None
        tariff_code = octopus_api.tariffs.get("import", {}).get("tariffCode") if octopus_api else None
        if tariff_code:
            return tariff_code

        import_entity = self.get_arg("metric_octopus_import", default=None, indirect=False)
        if not is_entity_id(import_entity):
            return None
        tariff_code = self.get_state_wrapper(import_entity, attribute="tariff")
        if not tariff_code:
            tariff_code = self.get_state_wrapper(import_entity, attribute="tariff_code")
        return tariff_code if isinstance(tariff_code, str) and tariff_code else None

    def get_octopus_cap_minutes(self):
        """
        The Octopus Intelligent daily low-rate cap in minutes of dispatch.

        The cap is on minutes of charging, so minutes are what is counted against it: the start and
        end Octopus sends for a completed dispatch and the planned start and end of one still to
        come, as they are, with no rounding to half hours (#5510). Octopus counts "the actual amount
        of time the car is charged for", but reports completed dispatches in whole half hours, so the
        past minutes Predbat saw no car charging in use none of the cap (#6252, see octopus_cap_record()
        and take_cap_dispatch_minutes()). octopus_slot_max stays in 30-minute
        slots, as it is set in apps.yaml.
        """
        return self.get_octopus_slot_max() * OCTOPUS_SLOT_MAX_MINUTES

    def octopus_cap_counts(self):
        """
        Whether the minutes no car charged in can matter: the daily cap is shorter than a day, and not under the window
        billing rule (dispatch_billing_window()), where the whole planned window is billed whether the car charges or not.
        """
        return self.get_octopus_cap_minutes() < 24 * 60 and not self.dispatch_billing_window()

    def octopus_cap_cars(self):
        """
        The cars with Octopus Intelligent dispatches, whose charging uses the daily cap.
        """
        return [car_n for car_n in range(min(self.num_cars, len(self.octopus_slots))) if self.octopus_slots[car_n]]

    def octopus_cap_reading(self):
        """
        Whether, right now, no car is charging for the daily cap: True (no car charging), False (a car charging) or None (no
        evidence either way).

        The same reading the dispatch check takes (dynamic_load_car_evidence()): any car's car_charging_now reading charging
        counts, whichever car has the dispatches, as Predbat cannot tell which charger the dispatched car is on. Otherwise
        every car with dispatches must read not charging on its own sensor. The low-load test the dispatch check falls back on
        for a car without a sensor is not used: it averages the five minutes before the last cycle rather than reading now,
        so it cannot say which minutes were idle.
        """
        cars = self.octopus_cap_cars()
        if not cars:
            return None
        if self.dynamic_load_any_car_charging_now():
            return False
        for car_n in cars:
            if car_n not in self.dynamic_load_car_sensors or self.car_charging_now_reading(car_n) is None:
                return None
        return True

    def octopus_cap_record(self, now, save=True):
        """
        Add a reading taken at now (see octopus_cap_reading()) to octopus_cap_runs, the stretches of time no car was charging
        in, as [start, end] in seconds since the epoch on the real clock. Called every cycle and from the 15 second poll.

        The record counts the cap the safe way round: a minute uses the cap unless the record shows no car charging through
        it. Two "not charging" readings at most OCTOPUS_CAP_BRIDGE_MINUTES apart are one stretch, which bridges the poll
        being skipped while the plan is calculated. Anything longer - Predbat restarting or stopped, a charging reading, or no
        evidence - ends the stretch, so a minute nothing was known about counts. A reading that is not "not charging" also
        takes OCTOPUS_CAP_LAG_MINUTES off the end of the stretch before it, as a charger's sensor can report a charge late,
        and so does a gap: a charge that started just before it and was reported late could no longer cut it, as after a
        restart (octopus_cap_load()).

        With save True the record is written to storage when a stretch is cut, and on each cycle (save "cycle") when it has
        changed, so a restart keeps it (see octopus_cap_load()). A new or longer stretch can wait for the cycle, as losing
        it only loses some of the saving; a cut cannot, or a restart would bring back the minutes it took off.
        """
        if not self.octopus_cap_counts() or not self.octopus_cap_cars():
            return
        now_ts = now.timestamp()
        reading = self.octopus_cap_reading()
        runs = self.octopus_cap_runs
        last = self.octopus_cap_last
        bridged = last is not None and now_ts - last[0] <= OCTOPUS_CAP_BRIDGE_MINUTES * 60
        cut = False
        trim_from = None
        if not reading:
            trim_from = now_ts - OCTOPUS_CAP_LAG_MINUTES * 60
        if last is not None and not bridged:
            # The lag comes off the stretch the gap ended, measured from the last reading before it (#6252 review)
            trim_from = last[0] - OCTOPUS_CAP_LAG_MINUTES * 60 if trim_from is None else min(trim_from, last[0] - OCTOPUS_CAP_LAG_MINUTES * 60)
        if trim_from is not None:
            kept = []
            for start, end in runs:
                if end <= trim_from:
                    kept.append([start, end])
                elif start < trim_from:
                    kept.append([start, trim_from])
            if kept != runs:
                cut = True
            runs = kept
        if reading:
            if bridged and last[1] and runs and runs[-1][1] == last[0]:
                runs[-1][1] = now_ts
            else:
                runs.append([now_ts, now_ts])
        oldest = now_ts - OCTOPUS_CAP_KEEP_DAYS * 24 * 60 * 60
        self.octopus_cap_runs = [run for run in runs if run[1] >= oldest]
        self.octopus_cap_last = (now_ts, reading)
        if save and (cut or save == "cycle"):
            self.octopus_cap_save()

    def octopus_cap_save(self):
        """
        Write octopus_cap_runs to storage when it differs from what was last written.
        """
        if self.octopus_cap_runs == self.octopus_cap_saved:
            return
        storage = self.components.get_component("storage") if self.components else None
        if not storage:
            return
        runs = [list(run) for run in self.octopus_cap_runs]
        try:
            expiry = datetime.now(timezone.utc) + timedelta(days=OCTOPUS_CAP_KEEP_DAYS)
            if run_async(storage.save("predbat", "octopus_cap", {"runs": runs}, format="json", expiry=expiry)):
                # Only once written: a cut that failed to save must be tried again, or a restart would bring back the
                # minutes it took off
                self.octopus_cap_saved = runs
            else:
                self.log("Warn: Octopus Intelligent: failed to save the record of the time no car charged in")
        except Exception as e:
            self.log("Warn: Octopus Intelligent: failed to save the record of the time no car charged in: {}".format(e))

    def octopus_cap_load(self):
        """
        Restore octopus_cap_runs, saved by octopus_cap_save(), at start up. The latest reading is not restored, so the first
        reading after a restart starts a new stretch: the time Predbat was not running is not known. The last
        OCTOPUS_CAP_LAG_MINUTES of the latest stretch are taken off too, as a charge reported late can no longer cut them.
        """
        storage = self.components.get_component("storage") if self.components else None
        if not storage:
            return
        try:
            data = run_async(storage.load("predbat", "octopus_cap"))
        except Exception as e:
            self.log("Warn: Octopus Intelligent: failed to load the record of the time no car charged in: {}".format(e))
            return
        runs = data.get("runs") if isinstance(data, dict) else None
        if not isinstance(runs, list):
            return
        restored = []
        for run in runs:
            try:
                start, end = float(run[0]), float(run[1])
            except (ValueError, TypeError, IndexError, KeyError):
                continue
            if start <= end:
                restored.append([start, end])
        restored.sort()
        if restored:
            # Only the latest stretch can still need its end cutting: each earlier one was ended by a reading that cut it
            restored[-1][1] -= OCTOPUS_CAP_LAG_MINUTES * 60
            if restored[-1][1] < restored[-1][0]:
                restored.pop()
        self.octopus_cap_runs = restored

    def octopus_cap_poll(self, now=None):
        """
        Called from the 15 second loop between plan cycles: add a reading to the record of the time no car charged in (see
        octopus_cap_record()).
        """
        if not self.num_cars or self.midnight_utc is None:
            return
        self.octopus_cap_record(now if now is not None else datetime.now(timezone.utc))

    def octopus_cap_idle_load(self):
        """
        The past minutes, as minutes past midnight_utc, in which no car charged, from octopus_cap_runs, or None when there
        are none. Read once a cycle by fetch_sensor_data_cars() into self.octopus_cap_idle, once the dispatches are in and
        before the car plans and the rates count the cap.

        Octopus counts the time the car actually charged towards the daily cap, but reports its completed dispatches in
        whole half hours, so a half hour the car charged for two minutes of would otherwise use thirty (#6252). A minute
        is only idle when it lies wholly inside a stretch of the record, and not within OCTOPUS_CAP_LAG_MINUTES of now, as
        a late charging reading may still cut the stretch. Nothing before midday yesterday (the earliest start of the
        current midday-to-midday period) is needed.
        """
        cars = self.octopus_cap_cars() if self.num_cars and self.octopus_cap_counts() else []
        if not cars:
            return None
        # Logged only when the cause changes
        reason = None
        missing = [car_n for car_n in cars if car_n not in self.dynamic_load_car_sensors]
        if missing:
            reason = "car(s) {} have no car_charging_now sensor".format(missing)
        if reason != self.octopus_cap_idle_reason:
            if reason:
                self.log("Octopus Intelligent: counting the daily cap in whole dispatch minutes, as {}".format(reason))
            self.octopus_cap_idle_reason = reason
        if reason:
            # The record was taken without that car, which could have charged in any of it
            return None

        midnight_ts = self.midnight_utc.timestamp()
        cutoff = midnight_ts - 12 * 60 * 60
        settled = self.now_utc_real.timestamp() - OCTOPUS_CAP_LAG_MINUTES * 60
        idle = set()
        for start, end in self.octopus_cap_runs:
            start, end = max(start, cutoff), min(end, settled)
            if end > start:
                idle.update(range(math.ceil((start - midnight_ts) / 60.0), math.floor((end - midnight_ts) / 60.0)))
        return idle or None

    def octopus_cap_idle_minutes(self):
        """
        The past minutes no car charged in, which use none of the daily cap (see take_cap_dispatch_minutes()), or None.
        """
        if not self.octopus_cap_idle or self.octopus_cap_idle_midnight != self.midnight_utc or not self.octopus_cap_counts():
            # Built for another day's midnight_utc: calculate_yesterday() re-runs the car plan with the clock a day back
            return None
        return self.octopus_cap_idle

    @staticmethod
    def minute_runs(start_minutes, end_minutes, minutes):
        """
        Split start_minutes to end_minutes into runs of consecutive minutes that are all in, or all out of,
        the set minutes, as [start, end, in_minutes] lists in time order.
        """
        runs = []
        for minute in range(start_minutes, end_minutes):
            inside = minute in minutes
            if runs and runs[-1][2] == inside:
                runs[-1][1] = minute + 1
            else:
                runs.append([minute, minute + 1, inside])
        return runs

    def take_cap_dispatch_minutes(self, minutes_per_day, day_offset, wanted_minutes, cap_minutes, idle_minutes):
        """
        Charge a dispatch's minutes, in time order, to a midday-to-midday period's budget, returning the ones that fitted.

        Shared by octopus_cap_segments() and rate_add_io_slots() so the two count the cap the same way. A past minute
        no car charged in (idle_minutes, from octopus_cap_idle_minutes()) fits while any of the budget is left but uses
        none of it: Octopus counts the time the car actually charged for, not the half hours it bills in (#6252).
        """
        granted = []
        used_minutes = minutes_per_day.get(day_offset, 0)
        for minute in wanted_minutes:
            if used_minutes >= cap_minutes:
                break
            if not (idle_minutes and minute < self.minutes_now and minute in idle_minutes):
                used_minutes += 1
            granted.append(minute)
        minutes_per_day[day_offset] = used_minutes
        return granted

    def build_dispatch_timeline(self, car_n, completed, started, planned, window_before_hours=4, window_after_hours=24, step=30):
        """
        Build a fixed-width, one-character-per-block dispatch status string for the diagnostic
        timeline log (#4516 Stage 1 - not yet used for any rate/plan decision, purely observational).

        Each character covers `step` minutes, spanning [-window_before_hours, +window_after_hours)
        around now. The grid is anchored to the `step` boundary at or before now rather than to
        now itself: dispatch slots are 30-minute aligned, so an off-boundary anchor would split
        one slot across two columns ("pp") and register as a spurious change.

        'p' = planned (provisional), 's' = started, 'c' = completed, over a background of '-'
        where importing is cheap (at or below the planner's low-rate threshold), '.' where it is
        not, and '?' where that block's rate is not known - so the overnight cheap session shows
        as the backdrop a dispatch sits on, and a rate-data gap is visible as a gap. Where
        lists disagree on the same block, the most-confirmed status wins (completed > started >
        planned) - reflects Octopus's own view having moved on, not a genuine simultaneous claim.

        Where Predbat's own plan imports but there is no dispatch, the background is replaced
        instead: 'I' on a cheap block, 'X' on an expensive one. Every planned import therefore
        shows as exactly one of 'P'/'S'/'C' (in a dispatch), 'I' (cheap, no dispatch) or 'X'
        (expensive, no dispatch) - the three are mutually exclusive, since a block either carries
        a dispatch or does not, and if it does not its rate is either cheap or it is not. A block
        whose rate is unknown stays '?' even when Predbat imports there, because it cannot be
        classified as cheap or expensive.

        'X' is the one to look for. A withdrawn dispatch leaves the block with no letter, so
        before this the evidence that Predbat had committed an import there vanished with the
        slot - exactly the case this diagnostic exists to catch. Now a rescinded slot reads as a
        stripe that turns from 'P' into 'I' or 'X' rather than disappearing.

        A single '|' marks where now falls, inserted between columns rather than overwriting one,
        so past and future are distinguishable without losing a dispatch character.

        The letter is UPPERCASED where Predbat's own plan charges in that block, so 'P' is a
        provisional slot Predbat is relying on and 'p' one it is not. That distinction is the
        point: a slot that disappears having never been planned against costs nothing, while one
        Predbat committed an import to is a plan that will not happen - so the case that matters
        is the one that shouts.

        Stacking consecutive lines (a heartbeat one per 30-minute boundary, plus one on any
        earlier change - see the caller in fetch.py) in a monospace log viewer reveals dispatch
        lifecycle as diagonal stripes: a specific dispatch drifts one column per line as `now`
        advances, so a rescinded slot shows as a stripe that stops before reaching the `now`
        column, while a genuinely-delivered one runs through into 'C'.
        """
        total_before = window_before_hours * 60
        total_after = window_after_hours * 60
        num_blocks = (total_before + total_after) // step

        # Anchor the grid to the `step` boundary at or before now, not to now itself. Dispatch
        # slots are always 30-minute aligned, so anchoring on an off-boundary `minutes_now` (any
        # cycle not landing exactly on :00/:30) makes a single slot straddle two columns and
        # render as "pp" - which then also reads as a change against the previous line and gets
        # marked '*', reporting churn that is purely an artefact of when the cycle ran.
        origin = (self.minutes_now // step) * step - total_before

        # Background: '-' where importing is cheap (at or below the planner's own low-rate
        # threshold), '.' where it is not, and '?' where the rate for that block is not known.
        # Uses the planner's tariff low-rate threshold, so the render agrees with the cheap windows it
        # picks (ahead of a saving session or Axle event the plan may also charge at other tariff rates).
        #
        # The '?' matters: rate_import is rebuilt each cycle and is briefly empty while apps.yaml
        # is re-read, so a missing rate is a real state the render can hit. Drawing those blocks
        # as '.' made a transient data gap indistinguishable from a genuinely expensive slot -
        # the whole overnight band would vanish for one cycle and come back on the next, looking
        # like the rates had changed when only the render had lost them.
        status = []
        rates = self.rate_import or {}
        threshold = getattr(self, "rate_import_cost_threshold", None)
        for block in range(num_blocks):
            rate = rates.get(origin + block * step, None)
            if threshold is None or rate is None:
                status.append("?")
            else:
                status.append("-" if rate <= threshold else ".")

        def mark(slots, char):
            for slot in slots or []:
                start_minutes, end_minutes, _, _, _ = self.decode_octopus_slot(car_n, slot, raw=True, boundaries_only=True)
                if start_minutes == end_minutes:
                    continue
                block_start = max(0, (start_minutes - origin) // step)
                block_end = min(num_blocks, -(-(end_minutes - origin) // step))  # ceil division
                for block in range(int(block_start), int(block_end)):
                    status[block] = char

        mark(planned, "p")
        mark(started, "s")
        mark(completed, "c")

        # Uppercase where Predbat's own plan plans to import - so a stripe shows not just the
        # dispatch's lifecycle but whether Predbat had committed a charge window to it. A slot
        # that reads 'P' and then vanishes before reaching the now column is one Predbat planned
        # around and lost, which is the case a plain p/s/c timeline cannot distinguish from a
        # slot nothing depended on. Uppercase carries the slots that matter so they stand out
        # against both the background and the dispatches Predbat is ignoring.
        #
        # This runs in fetch, before the planner, so the windows are the *previous* cycle's plan -
        # one 5-minute cycle stale against 30-minute blocks. That is deliberate: what Predbat
        # believed while the slot was still live is the more useful thing to record.
        for window_n, window in enumerate(self.charge_window_best or []):
            if window_n < len(self.charge_limit_best or []) and self.charge_limit_best[window_n] <= 0:
                continue
            block_start = max(0, (window.get("start", 0) - origin) // step)
            block_end = min(num_blocks, -(-(window.get("end", 0) - origin) // step))
            for block in range(int(block_start), int(block_end)):
                if status[block] in ("p", "s", "c"):
                    # A dispatch Predbat is importing in: uppercase it.
                    status[block] = status[block].upper()
                elif status[block] == "-":
                    # Importing on a cheap rate with no dispatch under it.
                    status[block] = "I"
                elif status[block] == ".":
                    # Importing at a normal rate with no dispatch - either a deliberate expensive
                    # charge, or a dispatch that was withdrawn after Predbat planned around it.
                    status[block] = "X"

        # Mark where `now` falls, so past and future symbols can be told apart at a glance. The
        # marker sits *between* columns (inserted before the block containing now) rather than
        # overwriting one, so no dispatch character is lost to it. Every line carries exactly one,
        # so the fixed-width stacking the render depends on still holds.
        now_block = total_before // step
        return "".join(status[:now_block]) + "|" + "".join(status[now_block:])

    def dispatch_timeline_should_log(self, car_n, timeline):
        """
        Decide whether fetch.py should log a dispatch-timeline diagnostic line this cycle, and
        what marker to append if so.

        A 30-minute heartbeat always logs - dispatch decisions are 30-min-granular anyway, so log
        volume stays sane at that cadence - but a change from the last logged timeline for this
        car also logs immediately outside that boundary, marked with a trailing ' *' (#4948
        review). Without this, a provisional slot that appears and disappears entirely within one
        half-hour window would never appear in this log at all, however briefly Predbat's own
        plan relied on it - exactly the pattern this diagnostic exists to catch.

        The marker is a suffix, appended by the caller after build_dispatch_timeline()'s
        fixed-width string, rather than a prefix - so heartbeat and change-triggered lines still
        stack column-for-column in a monospace viewer. That alignment is the whole point of the
        render: consecutive lines are meant to line up into diagonal stripes.

        Records the new timeline as "last logged" as a side effect whenever this returns True, so
        a caller must log with the returned marker exactly when told to, and no other times.
        """
        is_heartbeat = self.minutes_now % 30 == 0
        changed = timeline != self.dispatch_timeline_last.get(car_n)
        if not (is_heartbeat or changed):
            return False, ""
        self.dispatch_timeline_last[car_n] = timeline
        return True, "" if is_heartbeat else " *"

    def log_dispatch_timelines(self):
        """
        Render and log the dispatch timelines captured earlier in this fetch cycle (#4516 Stage 1).

        Split from the capture site because the two halves need different moments. The dispatch
        lists and the plugged-in reading are only correct during the car fetch - the Octopus branch
        later overwrites car_charging_planned with "has dispatch slots" - while the cheap-rate
        background needs rate_import and rate_import_cost_threshold, which are not set until after
        the car fetch has run. Rendering here gives both halves their correct values; rendering at
        the capture site drew the background from the previous cycle's rates, and drew none at all
        on the first cycle after a restart.
        """
        hours_before = 4
        hours_after = 24
        for pending in self.dispatch_timeline_pending:
            car_n = pending["car_n"]
            timeline = self.build_dispatch_timeline(car_n, pending["completed"], pending["started"], pending["planned"], window_before_hours=hours_before, window_after_hours=hours_after)
            should_log, marker = self.dispatch_timeline_should_log(car_n, timeline)
            if should_log:
                plugged = "plugged" if pending["plugged"] else "unplugged"
                soc = "{} soc {}/{}kWh {}".format(timeline, dp2(self.car_charging_soc[car_n]), dp2(self.car_charging_limit[car_n]), plugged)
                self.log("Octopus: Dispatch timeline car {} @ {} [-{}h..+{}h]: {}{}".format(car_n, self.time_abs_str(self.minutes_now), hours_before, hours_after, soc, marker))
            self.log_dispatch_unconfirmed(car_n, pending.get("started"), pending.get("charging_now"))
        self.dispatch_timeline_pending = []

    def log_dispatch_unconfirmed(self, car_n, started, charging_now):
        """
        Log a slot where a dispatch is running but the car is not drawing power (GH#5080).

        Predbat prices a live dispatch at the off-peak rate and imports against it. If the car
        never charges in that slot, Octopus may bill the import at the full rate instead - a
        direct loss that only becomes provable days later, when the per-slot costs settle and
        MEASUREMENTS_QUERY can be re-read for that half-hour.

        This is the flag, not the proof: it records which slots are worth reconciling so the
        check has somewhere to start, rather than trawling every half-hour of history. Logged
        once per half-hour slot per car so a dispatch that runs for hours does not repeat the
        line every cycle.

        Deliberately not an error or a warning. A car that finishes charging part-way through a
        dispatch, or a dispatch Octopus honours anyway, both produce this line legitimately - so
        it reads as something to check, not something that has gone wrong.

        charging_now is a tri-state: True/False from a configured car_charging_now sensor, or
        None when the (optional) sensor isn't set up. None can't confirm or deny the car is
        drawing power, so it's treated the same as True here - no signal, no flag.

        started_dispatches is retained by the HA Octopus integration as recent history, not
        trimmed to the current interval, so a dispatch that started earlier and already ended
        still appears here. Each entry is decoded to its own start/end and checked against
        minutes_now - a non-empty list is not enough, a dispatch must actually cover now.
        """
        if charging_now or charging_now is None:
            return
        dispatch_active = False
        for slot_entry in started or []:
            start_minutes, end_minutes, _, _, _ = self.decode_octopus_slot(car_n, slot_entry, raw=True, boundaries_only=True)
            if start_minutes <= self.minutes_now < end_minutes:
                dispatch_active = True
                break
        if not dispatch_active:
            return
        slot = (self.minutes_now // 30) * 30
        # minutes_now resets to 0 at each local midnight (Copilot review on #5077), so the dedup
        # key needs the day too - otherwise an unconfirmed dispatch flagged at, say, 00:00 would
        # suppress the same car's genuinely new 00:00 slot the following day.
        dedup_key = (self.midnight_utc, slot)
        if self.dispatch_unconfirmed_last.get(car_n) == dedup_key:
            return
        self.dispatch_unconfirmed_last[car_n] = dedup_key
        self.log("Octopus: Note: car {} dispatch active at {} but the car is not charging - import in this slot may be billed at the full rate, needs reconciling against the bill (GH#5080)".format(car_n, self.time_abs_str(slot)))

    def split_slot_by_rate(self, start_minutes, end_minutes, kwh):
        """
        Split a car slot wherever the import rate changes, as (start, end, kwh, rate) chunks.

        For a slot billed at the normal tariff rate rather than a dispatch rate - a charger's own
        schedule (see DISPATCH_SOURCE_CHARGER_SCHEDULE), or a BOOST / bump-charge dispatch
        (dispatch_billed_off_peak() returns False for both, #6048). Such a session commonly runs for hours and
        crosses rate bands, so pricing all of it at the rate it starts on would give the car a rate
        of its own that differs from the house rate for the rest of the slot (car_charge_slot_rate()).
        kWh is apportioned to each chunk by its share of the slot's duration.
        """
        span = end_minutes - start_minutes
        if span <= 0:
            return []
        chunks = []
        chunk_start = start_minutes
        rate = self.rate_import.get(start_minutes, self.rate_min_base)
        for minute in range(start_minutes + 1, end_minutes):
            minute_rate = self.rate_import.get(minute, rate)
            if minute_rate != rate:
                chunks.append((chunk_start, minute, kwh * (minute - chunk_start) / span, rate))
                chunk_start = minute
                rate = minute_rate
        chunks.append((chunk_start, end_minutes, kwh * (end_minutes - chunk_start) / span, rate))
        return chunks

    def reprice_charger_schedule_slots(self):
        """
        Price the charger schedule slots in the car plan against this cycle's import rates.

        load_octopus_slots() runs before the rates are built - the Intelligent dispatches it reads are
        what the rates are built from - so it can only price a slot on the previous cycle's rate_import:
        empty on the first cycle after a restart, a day out on the first after midnight, and behind
        whenever new rates arrive. An Intelligent slot does not care, it is priced at the dispatch
        rate. A charger schedule, BOOST or bump-charge slot is priced at the tariff, so each of its slots is split and priced
        again here, once the rates are known.

        Done in place rather than by building the slots again, so that what dynamic_load_car_check()
        has cancelled in between stays cancelled.
        """
        for car_n in range(min(self.num_cars, len(self.car_charging_slots))):
            slots = self.car_charging_slots[car_n]
            if not any(slot.get("tariff_rate", False) for slot in slots):
                continue
            new_slots = []
            for slot in slots:
                span = slot["end"] - slot["start"]
                if not slot.get("tariff_rate", False) or span <= 0:
                    new_slots.append(slot)
                    continue
                kwh_left = slot["kwh"]
                for chunk_start, chunk_end, chunk_kwh, rate in self.split_slot_by_rate(slot["start"], slot["end"], slot["kwh"]):
                    kwh_left -= chunk_kwh
                    new_slot = slot.copy()
                    new_slot["start"] = chunk_start
                    new_slot["end"] = chunk_end
                    new_slot["kwh"] = chunk_kwh
                    new_slot["average"] = rate
                    new_slot["cost"] = dp2(rate * chunk_kwh)
                    if "soc" in slot:
                        # The slot's own figure is the car at its end, so each part stops short by what follows it
                        new_slot["soc"] = dp2(max(slot["soc"] - max(kwh_left, 0) * self.car_charging_loss, 0))
                    if "kwh_cancelled" in slot:
                        new_slot["kwh_cancelled"] = slot["kwh_cancelled"] * (chunk_end - chunk_start) / span
                    new_slots.append(new_slot)
            self.car_charging_slots[car_n] = new_slots

    def octopus_account_slots(self, car_n, octopus_slots):
        """
        car_n's dispatches, octopus_slots, and every other configured car's, as (car, slots) pairs.

        The daily cap is per account and shared between the cars, used up by their dispatches earliest
        first (#5215), so load_octopus_slots() and rate_add_io_slots() each count every car's dispatches
        against it, not only those of the car they were called for.
        """
        account_slots = [(car_n, octopus_slots)]
        for slot_car in range(min(self.num_cars, len(self.octopus_slots))):
            if slot_car != car_n:
                account_slots.append((slot_car, self.octopus_slots[slot_car]))
        return account_slots

    def octopus_slot_segments(self, car_n, octopus_slots):
        """
        Decode car_n's dispatches into slots cut clear of each other, sorted by start, as
        (start, end, kwh, source, location, dispatch_start, dispatch_end, held).

        The part of a dispatch before midnight is kept too, with its share of the dispatch's energy: the plan starts at
        midnight, but the midday-to-midday cap does not, so last night's dispatches use this morning's budget, as
        rate_add_io_slots() counts them (#6483). It is never planned, as it is over. Like the rates, a dispatch that never
        happened (dispatch_never_happened()) is left out, and nothing before midday yesterday is kept, as no earlier
        minute can be in the current period.
        """
        slots_decoded = []
        # Decode the slots
        for slot in octopus_slots:
            start_minutes, end_minutes, kwh, source, location = self.decode_octopus_slot(car_n, slot)
            # Octopus zeros chargeKwh once it calculates the car has hit its target SoC, but the
            # dispatch window stays open and the charger may still draw power. Preserve active slots
            # with a duration-based kwh so the "Hold for car" guard in execute.py still fires.
            # The cap is counted from the dispatch's own start, as rate_add_io_slots() counts it, so the
            # part already gone is kept as a part with no load: it uses the budget and emits nothing.
            # Uncapped, as rate_add_io_slots() decodes it too: a long dispatch that began before midnight
            # must not look like a short one (dispatch_too_short()) from the part of it left today
            dispatch_start, dispatch_end, _, _, _ = self.decode_octopus_slot(car_n, slot, raw=True, boundaries_only=True)
            held = slot.get("held", False)
            parts = []
            if dispatch_start < 0:
                # Decoded as rate_add_io_slots() decodes it, so the same dispatches are dropped as empty or as never having happened
                raw_start, raw_end, raw_kwh, _, _ = self.decode_octopus_slot(car_n, slot, raw=True)
                part_start, part_end = max(raw_start, -12 * 60), min(raw_end, 0)
                if part_end > part_start and not self.dispatch_never_happened(raw_end, raw_kwh):
                    parts.append((part_start, part_end, raw_kwh * (part_end - part_start) / (raw_end - raw_start)))
            if kwh == 0 and start_minutes <= self.minutes_now < end_minutes:
                remaining_minutes = end_minutes - self.minutes_now
                kwh = remaining_minutes * self.car_charging_rate[car_n] / 60.0
                if start_minutes < self.minutes_now:
                    parts.append((start_minutes, self.minutes_now, 0))
                start_minutes = self.minutes_now  # align span with the synthesised kwh so downstream rate calculations are consistent
            if kwh > 0:
                parts.append((start_minutes, end_minutes, kwh))
            for start_minutes, end_minutes, kwh in parts:
                # Don't add overlapping slots, bug in Octopus API means that sometimes slots overlap.
                # Subtract every already-decoded slot's span from this slot's remaining segments -
                # a slot can be trimmed at the start, trimmed at the end, removed entirely (it's
                # fully covered by an existing slot), or - the case that was previously missing
                # here (issue #4497) - it can fully CONTAIN an existing slot, which must split it
                # into up to two remaining segments rather than just trimming one edge, or the
                # whole future remainder silently disappears. This matters because fetch.py merges
                # the HA Octopus Energy integration's completed_dispatches ahead of
                # planned_dispatches: a short completed historical interval commonly sits inside a
                # much longer still-active planned interval.
                original_span = end_minutes - start_minutes
                segments = [(start_minutes, end_minutes)]
                for current_slot in slots_decoded:
                    current_start, current_end, _, _, _, _, _, current_held = current_slot
                    if current_held and source == DISPATCH_SOURCE_CHARGER_SCHEDULE:
                        # A held half hour has already run and only keeps its rate: it does not trim a charger's own
                        # schedule (#5339), so a running one is still counted from now rather than keeping all of its
                        # energy for what is left of it. Anything else is trimmed as before, so should an Octopus
                        # dispatch ever overlap a held half hour it is neither counted twice nor charged twice to the cap
                        continue
                    remaining = []
                    for seg_start, seg_end in segments:
                        if seg_start < current_end and seg_end > current_start:
                            if seg_start < current_start:
                                remaining.append((seg_start, current_start))
                            if seg_end > current_end:
                                remaining.append((current_end, seg_end))
                        else:
                            remaining.append((seg_start, seg_end))
                    segments = remaining
                # A single remaining segment (the common case: no overlap, or the previously-existing
                # single-edge-trim behaviour) keeps its original full kwh unchanged. Only when the
                # slot was actually split into multiple pieces is kwh scaled by each piece's share of
                # the original span, so a genuine split never duplicates energy across the pieces.
                split = len(segments) > 1
                for seg_start, seg_end in segments:
                    if seg_start == seg_end:
                        continue
                    seg_kwh = kwh * (seg_end - seg_start) / original_span if (split and original_span > 0) else kwh
                    slots_decoded.append((seg_start, seg_end, seg_kwh, source, location, dispatch_start, dispatch_end, held))

        return sorted(slots_decoded, key=lambda x: x[0])

    def octopus_cap_segments(self, car_n, octopus_slots, period_minutes=None):
        """
        Count every car's dispatches on the account against the midday-to-midday cap, earliest first.

        Returns car_n's own slots from octopus_slot_segments() as (slot, capped) pairs, capped when the slot is
        eligible for the off-peak rate and so counted against the cap, and the set of minutes, of any car's
        dispatch, that fitted the budget. Shared by load_octopus_slots() and octopus_over_cap_minutes(). With
        period_minutes, a dict, the minutes that fitted are also listed in it by period (see octopus_cap_usage()).
        """
        octopus_slot_low_rate = self.get_arg("octopus_slot_low_rate", True)
        cap_minutes = self.get_octopus_cap_minutes()
        idle_minutes = self.octopus_cap_idle_minutes()
        minutes_per_day = {}  # Track dispatch minutes used per midday-to-midday period
        budget_minutes = set()  # The minutes, of any car's dispatch, that fitted the budget

        # Earliest first across the cars, the lower car first on a tie
        account_segments = sorted(
            ((segment, slot_car) for slot_car, car_slots in self.octopus_account_slots(car_n, octopus_slots) for segment in self.octopus_slot_segments(slot_car, car_slots)),
            key=lambda entry: (entry[0][0], entry[1]),
        )

        # Apply the midday-to-midday cap. A slot that only partly fits the remaining daily budget is
        # split where the budget runs out - e.g. a single 8-hour overnight IOG dispatch with only 2 of
        # its 6 daily hours left gets 2 hours at the low rate and the other 6 at the max rate, not the
        # whole 8 hours flipped to max rate the way an all-or-nothing check would (batpred#4624).
        # The budget is counted in the slot's own minutes, not in half hours it touches (#5510);
        # octopus_slot_segments() has cut each car's slots clear of that car's other slots, and budget_minutes
        # counts a minute two cars' dispatches share once, as the allowance is in clock time. Every car's slots take
        # their share first, so a minute of this car's that a later dispatch of another car is granted is
        # cheap here too, and a slot can come out as any number of cheap and over-the-cap runs. A held half hour is
        # left overlapping only a charger's own schedule (#5339), which never takes cap minutes; octopus_slot_segments()
        # still trims anything else clear of it.
        own_segments = []
        for slot, slot_car in account_segments:
            start_minutes, end_minutes, kwh, source, location, dispatch_start, dispatch_end, held = slot
            # Eligibility and the budget's period go by the whole dispatch, not by the part of it
            # this slot is, so every part of one dispatch is treated alike. A short dispatch is judged
            # against its own car's charging (dispatch_too_short()), so it spends none of the shared cap
            capped = source != DISPATCH_SOURCE_CHARGER_SCHEDULE and octopus_slot_low_rate and self.dispatch_billed_off_peak(slot_car, source, location, dispatch_start, dispatch_end, held)
            if capped:
                day_offset = (dispatch_start - 720) // (24 * 60)
                wanted_minutes = [minute for minute in range(start_minutes, end_minutes) if minute not in budget_minutes]
                granted = self.take_cap_dispatch_minutes(minutes_per_day, day_offset, wanted_minutes, cap_minutes, idle_minutes)
                budget_minutes.update(granted)
                if period_minutes is not None:
                    period_minutes.setdefault(day_offset, []).extend(granted)
            if slot_car == car_n:
                own_segments.append((slot, capped))
        return own_segments, budget_minutes

    def octopus_cap_usage(self):
        """
        How much of the current midday-to-midday period's daily cap the account's dispatches use, as a dict of minutes:
        used (the dispatch minutes up to now that used it, leaving out those no car charged in, see octopus_cap_record()),
        planned (the dispatch minutes from now that fit what is left) and cap. None when there is no cap to count, which
        includes octopus_slot_low_rate off: no dispatch is priced cheap then, so octopus_cap_segments() counts none of them.
        """
        if not self.get_arg("octopus_slot_low_rate", True):
            return None
        cars = self.octopus_cap_cars() if self.num_cars and self.octopus_cap_counts() else []
        if not cars:
            return None
        period_minutes = {}
        self.octopus_cap_segments(cars[0], self.octopus_slots[cars[0]], period_minutes)
        day_offset = (self.minutes_now - 720) // (24 * 60)
        idle_minutes = self.octopus_cap_idle_minutes() or set()
        minutes = period_minutes.get(day_offset, [])
        used = len([minute for minute in minutes if minute < self.minutes_now and minute not in idle_minutes])
        planned = len([minute for minute in minutes if minute >= self.minutes_now])
        return {"used": used, "planned": planned, "cap": self.get_octopus_cap_minutes(), "period_start": 720 + day_offset * 24 * 60}

    def publish_octopus_cap(self):
        """
        Publish how much of the Octopus Intelligent daily cap is used (see octopus_cap_usage()), when there is one, and 0
        once there is not.
        """
        usage = self.octopus_cap_usage()
        if usage is None:
            if self.octopus_cap_published:
                # Cleared rather than left showing the last period's figures
                self.dashboard_item(self.prefix + ".octopus_cap_used", state=0, attributes={"friendly_name": "Predbat Octopus Intelligent daily cap used", "state_class": "measurement", "unit_of_measurement": "min", "icon": "mdi:timer-sand"})
                self.octopus_cap_published = False
            return
        self.octopus_cap_published = True
        self.dashboard_item(
            self.prefix + ".octopus_cap_used",
            state=usage["used"],
            attributes={
                "friendly_name": "Predbat Octopus Intelligent daily cap used",
                "planned_minutes": usage["planned"],
                "cap_minutes": usage["cap"],
                "remaining_minutes": max(0, usage["cap"] - usage["used"] - usage["planned"]),
                "period_start": (self.midnight_utc + timedelta(minutes=usage["period_start"])).strftime(TIME_FORMAT),
                "state_class": "measurement",
                "unit_of_measurement": "min",
                "icon": "mdi:timer-sand",
            },
        )

    def octopus_over_cap_minutes(self, car_n, octopus_slots):
        """
        The minutes of car_n's dispatches beyond the midday-to-midday cap, past ones included, each with the
        dispatch's own energy for that minute.

        Octopus bills the car's charging in these at the peak rate while the house keeps its own rate.
        load_octopus_slots() only plans from now on, and the running dispatch's start is moved up to now each
        cycle, so its slots cannot say what has already been charged beyond the cap - today_cost() reads that from here.
        """
        over_cap = {}
        if car_n >= self.num_cars:
            return over_cap
        own_segments, budget_minutes = self.octopus_cap_segments(car_n, octopus_slots)
        idle_minutes = self.octopus_cap_idle_minutes()
        for slot, capped in own_segments:
            start_minutes, end_minutes, kwh = slot[0], slot[1], slot[2]
            if not capped or end_minutes <= start_minutes:
                continue
            # A past minute no car charged in (octopus_cap_idle_minutes()) has none of the segment's energy, over the cap or
            # not: it goes to the minutes the car charged in, at no more than the car's charging rate (the energy of a
            # dispatch still running is Octopus's plan for all of it)
            charging_minutes = [minute for minute in range(start_minutes, end_minutes) if not (idle_minutes and minute in idle_minutes)]
            if not charging_minutes:
                continue
            kwh_per_minute = kwh / len(charging_minutes)
            if len(charging_minutes) < end_minutes - start_minutes:
                kwh_per_minute = min(kwh_per_minute, max(kwh / (end_minutes - start_minutes), self.car_charging_rate[car_n] / 60.0))
            for minute in charging_minutes:
                if minute not in budget_minutes:
                    over_cap[minute] = over_cap.get(minute, 0.0) + kwh_per_minute
        return over_cap

    def load_octopus_slots(self, car_n, octopus_slots, octopus_intelligent_consider_full):
        """
        Turn octopus slots into charging plan
        """
        new_slots = []
        if car_n >= self.num_cars:
            # Car not configured, just return the slots as they are (for export or other non-car use)
            return new_slots
        car_soc = self.car_charging_soc[car_n]
        limit = self.car_charging_limit[car_n]
        own_segments, budget_minutes = self.octopus_cap_segments(car_n, octopus_slots)

        # Add in the current charging slot
        for slot, capped in own_segments:
            start_minutes, end_minutes, kwh, source, location, dispatch_start, dispatch_end, held = slot
            # kWh is apportioned to each chunk by its share of the slot's duration - an
            # approximation (real draw isn't perfectly uniform across the slot).
            # Marked so reprice_charger_schedule_slots() can find them again once this cycle's rates are built
            # A BOOST or bump-charge dispatch is billed at the tariff, not the off-peak rate
            # (dispatch_billed_off_peak() returns False for both), so like a charger schedule it
            # is priced on the tariff split wherever the rate changes (#6048): such a session
            # commonly runs for hours across rate bands, and pricing all of it at the rate its
            # start minute lands on would freeze a cheap start rate for the whole slot.
            tariff_rate_slot = source == DISPATCH_SOURCE_CHARGER_SCHEDULE or source in ("BOOST", "bump-charge")
            slot_minutes = end_minutes - start_minutes

            chunks = [(start_minutes, end_minutes, kwh, self.rate_import.get(start_minutes, self.rate_min_base))]
            if tariff_rate_slot:
                chunks = self.split_slot_by_rate(start_minutes, end_minutes, kwh)
            elif capped:
                low_runs = self.minute_runs(start_minutes, end_minutes, budget_minutes)
                # Full precision here - rounding to dp2() can make the parts' kWh drift from the original kwh,
                # so the last part takes what is left, and this function's non-split chunks already carry
                # kwh at full precision too (dp2() is only applied downstream, to cost/soc).
                chunks = []
                kwh_left = kwh
                for run_index, (run_start, run_end, run_low) in enumerate(low_runs):
                    run_kwh = kwh_left if run_index == len(low_runs) - 1 else kwh * (run_end - run_start) / slot_minutes
                    kwh_left -= run_kwh
                    chunks.append((run_start, run_end, run_kwh, self.rate_min_base if run_low else self.rate_max_base))

            for chunk_start, chunk_end, chunk_kwh, slot_average in chunks:
                kwh_original = chunk_kwh
                end_minutes_original = chunk_end
                start_minutes, end_minutes, kwh = chunk_start, chunk_end, chunk_kwh

                # Emission is future-only, so dispatch_billed_off_peak()'s completed-dispatch exemption
                # (#4946) can never apply here - a plain location test is equivalent and is kept as-is.
                if (end_minutes > start_minutes) and (end_minutes > self.minutes_now) and (not location or location == "AT_HOME"):
                    if octopus_intelligent_consider_full and start_minutes < self.minutes_now:
                        # A dispatch in progress: only its remaining span and energy are still to come, so cap the
                        # car's need from now, not from the dispatch's original start. The Octopus API component
                        # already trims a running dispatch (trim_started_dispatch()); octopus_intelligent_slot doesn't.
                        # Done after the slot-cap chunking above, which counts the dispatch from its real start.
                        kwh = kwh * (end_minutes - self.minutes_now) / (end_minutes - start_minutes)
                        kwh_original = kwh
                        start_minutes = self.minutes_now
                    kwh_expected = kwh * self.car_charging_loss
                    if octopus_intelligent_consider_full:
                        kwh_expected = max(min(kwh_expected, limit - car_soc), 0)
                        kwh = dp2(kwh_expected / self.car_charging_loss)

                    # Remove the remaining unused time
                    if octopus_intelligent_consider_full and kwh > 0 and (min(car_soc + kwh_expected, limit) >= limit):
                        required_extra_soc = max(limit - car_soc, 0)
                        required_minutes = int(required_extra_soc / (kwh_original * self.car_charging_loss) * (end_minutes - start_minutes) + 0.5) if kwh_original > 0 else 0
                        required_minutes = min(required_minutes, end_minutes - start_minutes)
                        end_minutes = start_minutes + required_minutes

                        car_soc = min(car_soc + kwh_expected, limit)
                        new_slot = {}
                        new_slot["start"] = start_minutes
                        new_slot["end"] = end_minutes
                        new_slot["kwh"] = kwh
                        new_slot["average"] = slot_average
                        new_slot["cost"] = dp2(new_slot["average"] * kwh)
                        new_slot["soc"] = dp2(car_soc)
                        new_slot["octopus"] = True
                        if tariff_rate_slot:
                            new_slot["tariff_rate"] = True
                        new_slots.append(new_slot)

                        if end_minutes_original > end_minutes:
                            new_slot = {}
                            new_slot["start"] = end_minutes
                            new_slot["end"] = end_minutes_original
                            new_slot["kwh"] = 0.0
                            new_slot["average"] = slot_average
                            new_slot["cost"] = 0.0
                            new_slot["soc"] = dp2(car_soc)
                            new_slot["octopus"] = True
                            if tariff_rate_slot:
                                new_slot["tariff_rate"] = True
                            new_slots.append(new_slot)

                    else:
                        car_soc = min(car_soc + kwh_expected, limit)
                        new_slot = {}
                        new_slot["start"] = start_minutes
                        new_slot["end"] = end_minutes
                        new_slot["kwh"] = kwh
                        new_slot["average"] = slot_average
                        new_slot["cost"] = dp2(new_slot["average"] * kwh)
                        new_slot["soc"] = dp2(car_soc)
                        new_slot["octopus"] = True
                        if tariff_rate_slot:
                            new_slot["tariff_rate"] = True
                        new_slots.append(new_slot)
        return new_slots

    def rate_add_io_slots(self, car_n, rates, octopus_slots):
        """
        Add in any planned octopus slots

        Octopus limits cheap dispatches to 6 hours per midday-to-midday period on some tariffs. That
        budget is counted in the minutes of each dispatch as Octopus sends them, less any past minute
        the car did not charge in, see get_octopus_cap_minutes(). The budget is per account, so every car's dispatches use it up
        (see octopus_account_slots()), earliest first and in clock time - a minute two cars' dispatches
        share is counted once - and only car_n's are priced here. The cheap rate is still stamped by
        whole plan periods: a period with any dispatch minute inside the budget is cheap throughout,
        including the one the budget runs out in.
        """
        octopus_slot_low_rate = self.get_arg("octopus_slot_low_rate", True)
        cap_minutes = self.get_octopus_cap_minutes()
        idle_minutes = self.octopus_cap_idle_minutes()

        # Dispatch minutes charged to each 24-hour period (keyed by day offset from midday)
        # Period 0 = noon today to 11:59 tomorrow, Period -1 = noon yesterday to 11:59 today, etc.
        minutes_per_day = {}

        # The dispatch minutes that fitted the budget, so a minute in two dispatches is charged once even
        # when they are for different cars, as the allowance is in clock time, and the plan periods car_n's
        # fall in, which are the ones that get the cheap rate
        budget_minutes = set()
        budget_periods = set()
        plan_interval_minutes = self.plan_interval_minutes
        saved_slots = set()  # For logging purposes, track which slots we actually applied as low rate
        slot_lines = []  # One log line per half hour of each slot, logged after the loop only when the list changes
        # Dynamic load has seen this car in its slot but not charging: none of its dispatches from now
        # on get the cheap rate (see dynamic_load_car_check()). Elapsed minutes keep theirs - they record
        # what the tariff charged, and today's cost is built from them. None when the car is not cancelled.
        strip_from = self.dynamic_load_car_strip_from(car_n)

        if octopus_slots:
            # Earliest first across the cars, as load_octopus_slots() takes them, so the budget goes to the same dispatches in both
            decoded_slots = sorted(
                ((self.decode_octopus_slot(slot_car, slot, raw=True) + (slot.get("held", False),), slot_car) for slot_car, car_slots in self.octopus_account_slots(car_n, octopus_slots) for slot in car_slots),
                key=lambda entry: (entry[0][0], entry[1]),
            )

            # Add in IO slots
            for (dispatch_start, dispatch_end, kwh, source, location, held), slot_car in decoded_slots:
                # A dispatch that's already fully in the past and delivered zero kWh either never
                # actually happened (a withdrawn planned slot Octopus hasn't dropped yet) or genuinely
                # delivered nothing, so it shouldn't use up any of the day's capped low-rate minutes.
                # A future/still-active slot is left alone even at zero kWh - its kWh is usually
                # synthesised rather than genuinely zero, and an in-progress dispatch is still real.
                # This runs ahead of the completed-dispatch exemption below on purpose: a zero-kWh past
                # dispatch is treated as never having happened, so it is dropped whatever its location.
                if self.dispatch_never_happened(dispatch_end, kwh):
                    continue

                # Off-peak eligibility (source, location and the completed-dispatch exemption for
                # issue #4946) is shared with load_octopus_slots() so the two cap counters agree.
                refusal = self.dispatch_off_peak_refusal(slot_car, source, location, dispatch_start, dispatch_end, held)
                if refusal is None:
                    # Round slots to 30 minute boundary
                    # Floor the start (round down) and ceiling the end (round up)
                    # This ensures any partial overlap with a 30-min slot marks the entire slot as off-peak
                    start_minutes, end_minutes = round_out_to_period(dispatch_start, dispatch_end, plan_interval_minutes)
                    start_minutes = max(start_minutes, -96 * 60)  # Allow for previous 2 days
                    end_minutes = min(end_minutes, self.forecast_minutes)

                    # Calculate which day this slot belongs to (day boundary at midday)
                    # Period 0 = noon today (720) to 11:59 tomorrow (2159), etc.
                    # Python's floor division handles negative numbers correctly
                    #
                    # Key this on the slot's START, not the current minute: a window that opens in
                    # the evening and runs past noon the next day would otherwise cross into the
                    # next period part-way through and be handed a second budget, re-stamping its
                    # tail at rate_min_base in the middle of the day-rate block. load_octopus_slots
                    # already charges a window to its start period the same way.
                    day_offset = (start_minutes - 720) // (24 * 60)

                    # Charge the dispatch's own minutes to the budget, earliest first. A minute the car
                    # is not trusted to charge in, or that no car needs, is never cheap and uses none of it
                    slot_strip_from = strip_from if slot_car == car_n else self.dynamic_load_car_strip_from(slot_car)
                    dispatch_minutes = [minute for minute in range(max(dispatch_start, start_minutes), min(dispatch_end, end_minutes)) if not self.io_slot_minute_withheld(minute, slot_strip_from)]
                    wanted_minutes = [minute for minute in dispatch_minutes if minute not in budget_minutes]
                    budget_minutes.update(self.take_cap_dispatch_minutes(minutes_per_day, day_offset, wanted_minutes, cap_minutes, idle_minutes))
                    if slot_car != car_n:
                        continue  # Another car's dispatch only uses up the budget, its own call prices it
                    budget_periods.update((minute // plan_interval_minutes) * plan_interval_minutes for minute in dispatch_minutes if minute in budget_minutes)

                    for minute in range(start_minutes, end_minutes):
                        if octopus_slot_low_rate:
                            assumed_price = self.rate_min_base
                        else:
                            # Use the `rates` working dict, not self.rate_import: fetch now publishes
                            # rate_import atomically at the end of the rebuild, so self.rate_import holds
                            # the previous cycle's data here. (On main these were the same object, so this
                            # is behaviour-preserving there and simply avoids the staleness this PR adds.)
                            assumed_price = rates.get(start_minutes, self.rate_min)

                        if self.io_slot_minute_withheld(minute, strip_from):
                            continue  # Car is not charging or no car needs this minute, the dispatch is not cheap here

                        if minute in saved_slots:
                            continue  # Already applied a low rate slot to this minute, skip
                        else:
                            saved_slots.add(minute)

                        if (minute // plan_interval_minutes) * plan_interval_minutes in budget_periods:
                            # Mark the minutes this dispatch made cheaper in io_adjusted, as the Octopus Energy
                            # integration's feed does with is_intelligent_adjusted, so the plan treats them as a
                            # dispatch that may still move or vanish. A minute already off-peak by tariff is
                            # certain, so it keeps its own rate and stays unmarked. rate_min_base is rounded by
                            # dp2 but the tariff feed is not, so allow for that: an off-peak 5.2314p is not
                            # lowered by the 5.23p dispatch (#5392).
                            if assumed_price < rates.get(minute, assumed_price) - IO_RATE_TOLERANCE:
                                self.io_adjusted[minute] = True
                                rates[minute] = assumed_price
                        else:
                            assumed_price = self.rate_max_base  # Beyond the day's budget

                        if minute % 30 == 0 and start_minutes > -24 * 60:
                            slot_lines.append(
                                "Octopus: Intelligent slot at {}-{}, assumed price {}, amount {}, kWh location {}, source {}, octopus_slot_low_rate {}".format(
                                    self.time_abs_str(start_minutes), self.time_abs_str(end_minutes), dp2(assumed_price), dp2(kwh), location, source, octopus_slot_low_rate
                                )
                            )
                elif slot_car == car_n and refusal == OFF_PEAK_REFUSED_SHORT and dispatch_start > -24 * 60:
                    # Only a dispatch Octopus bills off-peak can be turned down for being short; a charger's own
                    # schedule or a bump charge never was low rate, so this reason would mislead
                    slot_lines.append(
                        "Octopus: Intelligent slot at {}-{} is under {} minutes and car {} has not been seen charging in it, not treated as low rate".format(
                            self.time_abs_str(dispatch_start), self.time_abs_str(dispatch_end), OCTOPUS_SLOT_MIN_MINUTES, car_n
                        )
                    )
                elif slot_car == car_n and refusal == OFF_PEAK_REFUSED_NOT_CHARGED and dispatch_start > -24 * 60:
                    slot_lines.append(
                        "Octopus: Intelligent slot at {}-{} is reported {} and Smart Control was not running a charge for car {} in it, so it was not charged at home: not treated as low rate".format(
                            self.time_abs_str(dispatch_start), self.time_abs_str(dispatch_end), location, car_n
                        )
                    )

        # The slot list is re-derived every plan but rarely changes, so log it only when it does, and at least hourly
        if slot_lines:
            self.io_slot_log_gate.log(self.log, ("slots", car_n), "\n".join(slot_lines), slot_lines, lambda when: "Octopus: Intelligent slots for car {} same as logged in full at {}, {} half-hour slot lines".format(car_n, when, len(slot_lines)))

        # Log the dispatch minutes charged to each day's budget for debugging
        for day_offset in sorted(minutes_per_day.keys()):
            if minutes_per_day[day_offset] > 0:
                self.log("Octopus: Intelligent slot minutes for day {}: {} of {} max".format(day_offset, minutes_per_day[day_offset], cap_minutes))

        return rates

    def io_slot_minute_withheld(self, minute, strip_from):
        """
        Whether a dispatch minute is denied the cheap rate whatever the budget says.

        True from strip_from on, when dynamic load has seen the car in its slot but not charging (None
        when it is not cancelled), and for a minute no car needs - see octopus_surplus_minutes().
        """
        return (strip_from is not None and minute >= strip_from) or minute in self.octopus_surplus

    def octopus_planned_running(self, car_n, planned, minute_exact=None):
        """
        The planned dispatch that is pricing the current half hour off-peak for car_n, as (source, end) with
        end in minutes since midnight_utc, or None when none is.

        The dispatch must be running on the exact clock: started - the Octopus API component advances the
        start of a running dispatch to the time of its last poll, which is after minutes_now - and not yet
        ended. One still to start is not counted, though rate_add_io_slots() prices its half hour too:
        Octopus can withdraw it before it runs. Nor is an entry still listed after its end, which was never
        seen running, and which dispatch_billed_off_peak() would take as finished whatever its location.

        minute_exact is the minute to judge it at on that clock, from the 15 second poll; None for this cycle's.
        """
        if minute_exact is None:
            minute_exact = self.dynamic_load_car_minute(self.now_utc_real)
        for slot in planned or []:
            start_minutes, end_minutes, _, source, location = self.decode_octopus_slot(car_n, slot, raw=True)
            if start_minutes == end_minutes or not self.dispatch_billed_off_peak(car_n, source, location, start_minutes, end_minutes):
                continue
            if start_minutes <= minute_exact < end_minutes:
                return source, end_minutes
        return None

    def dispatch_billing_window(self):
        """
        Whether planned dispatches are billed off-peak for every half hour they were in force, whether or not
        the car charged in it - the window rule E.ON Next Drive Smart bills by (GH#5521) - rather than only
        where the car charged, as Octopus Intelligent does.

        From intelligent_dispatch_billing in apps.yaml: "window" or "octopus" force a rule, and "auto" (the
        default) takes the window rule when the Kraken component is running on provider eon, which is then
        where the dispatches come from. Anything else is warned about once and taken as auto.
        """
        setting = str(self.get_arg("intelligent_dispatch_billing", "auto", indirect=False)).strip().lower()
        if setting not in DISPATCH_BILLING_CHOICES:
            if self.dispatch_billing_warned != setting:
                self.dispatch_billing_warned = setting
                self.log("Warn: intelligent_dispatch_billing is set to {} - it should be one of {}, using auto".format(setting, ", ".join(DISPATCH_BILLING_CHOICES)))
            setting = "auto"
        if setting != "auto":
            return setting == "window"
        kraken = self.components.get_component("kraken") if self.components else None
        return kraken is not None and str(getattr(kraken, "provider", "")).strip().lower() == "eon"

    def octopus_hold_minutes(self):
        """
        How long a held half hour keeps the dispatch rate after it ends: until the completed dispatch can be
        expected under the Octopus rule, and for a day under the window rule, where none ever comes for a half
        hour the car did not charge in.
        """
        return OCTOPUS_DISPATCH_WINDOW_HOLD_MINUTES if self.dispatch_billing_window() else OCTOPUS_DISPATCH_HOLD_MINUTES

    def octopus_held_update(self, now=None):
        """
        Remember the half hour a planned Octopus Intelligent dispatch is running in, per car, so it keeps the
        dispatch rate once it has passed (see octopus_held_dispatches()).

        Called once per cycle after dynamic_load_car_check(), so that a half hour in which the car was seen
        in its dispatch but not charging is not kept - unless it charged earlier in the same half hour,
        which Octopus bills off-peak whole (see dynamic_load_car_strip_from()). Under the window rule the car
        is never cancelled (see dynamic_load_car_active()), so every half hour of a running dispatch is kept.
        Half hours are kept by their absolute start, as minutes since midnight_utc mean something else after
        midnight, dropped octopus_hold_minutes() after they end, and saved to storage when they change.

        Also called from the 15 second poll with its time as now, judged on that exact clock: a dispatch
        shorter than the 5 minute cycle is never running at one (see dispatch_too_short()).

        A half hour the car is charging in during a smart charge, with no planned dispatch listed for it,
        is kept as well (see octopus_charging_unlisted()) - but not in the tail of the half hour before it
        (see octopus_dispatch_tail()).

        One whose dispatch Octopus withdrew before the car charged in it is let go (see
        octopus_held_withdrawn()). Returns True when one was, so a replan is asked for.
        """
        hold_minutes = self.octopus_hold_minutes()
        minute_exact = self.dynamic_load_car_minute(now) if now is not None else None
        period_minute = int(minute_exact // 30) * 30 if now is not None else (self.minutes_now // 30) * 30
        period_start = self.midnight_utc + timedelta(minutes=period_minute)
        released = False
        for car_n in range(self.num_cars):
            held = self.octopus_slots_held.setdefault(car_n, {})
            held_until = self.octopus_slots_held_until.setdefault(car_n, {})
            held_charged = self.octopus_slots_held_charged.setdefault(car_n, set())
            for start in list(held):
                if start + timedelta(minutes=30 + hold_minutes) <= self.now_utc:
                    del held[start]
            for start in list(held_until):
                if start not in held:
                    del held_until[start]
            held_charged.intersection_update(held)
            strip_from = self.dynamic_load_car_strip_from(car_n)
            if strip_from is not None and strip_from < period_minute + 30:
                held.pop(period_start, None)
                continue
            planned = self.octopus_slots_planned.get(car_n, [])
            running = self.octopus_planned_running(car_n, planned, minute_exact)
            # As in dynamic_load_car_poll, an old plan cannot establish a new half hour (#6876).
            # An unlisted smart charge can still be seen from the live device state.
            if running is not None and period_minute > self.minutes_now:
                continue
            source = None
            if running is not None:
                source, end_minutes = running
                held_until[period_start] = self.midnight_utc + timedelta(minutes=end_minutes)
            if (running is not None or period_start in held) and self.octopus_car_charging_reading(car_n, period_minute, load=now is None) is True:
                held_charged.add(period_start)
            # A fetch that never reached this car is not an empty supplier response.
            if running is None and car_n in self.octopus_slots_planned and self.octopus_held_withdrawn(car_n, period_start, planned, minute_exact):
                self.log("Octopus Intelligent: car {} dispatch was withdrawn before the car charged in it, no longer keeping the dispatch rate for the half hour from {}".format(car_n, self.time_abs_str(period_minute)))
                held.pop(period_start, None)
                held_until.pop(period_start, None)
                held_charged.discard(period_start)
                released = True
                continue
            if source is None and not self.octopus_dispatch_tail(held, period_minute, minute_exact) and self.octopus_charging_unlisted(car_n):
                source = DISPATCH_SOURCE_CHARGING_UNLISTED
            if source is not None:
                held[period_start] = source
        self.octopus_held_save()
        return released

    def octopus_held_withdrawn(self, car_n, period_start, planned, minute_exact=None):
        """
        Whether the half hour from period_start that car_n holds for a planned dispatch is one Octopus withdrew
        before the car charged in it, so it is not billed off-peak and must not keep the dispatch rate (GH#5957).

        A half hour is held at the first check that sees its dispatch running, which can be the boundary itself,
        before there is any evidence the car is charging. Octopus often re-plans a dispatch just as it starts:
        it leaves the planned list with no completed dispatch to follow, and nothing else lets the hold go - the
        dispatch check only judges a car that is inside a dispatch (see dynamic_load_car_target()).

        All of these must hold:
        - octopus_intelligent_dynamic is on, and not the window rule, which bills the half hour off-peak whether
          the car charges or not (see dispatch_billing_window());
        - it is the half hour in progress: an earlier one was judged by the dispatch check while it ran;
        - the dispatch it was held for was last seen due to run past now (octopus_slots_held_until), so it was
          withdrawn rather than ran to its end - restored after a restart only from a store saved in the same
          half hour (see octopus_held_load()), and without one the hold is kept as before;
        - no planned dispatch reaches the half hour any more - one moved within it still prices it;
        - the car was never confirmed charging in it (dynamic_load_car_confirmed_periods), nor seen charging at
          any check while it was held (octopus_slots_held_charged): confirmation waits a few minutes into the
          half hour, and a car that filled up in them, with Octopus ending its dispatch, was billed off-peak;
        - the car is seen not charging now (octopus_car_charging_reading()), from DYNAMIC_LOAD_CAR_START_MINUTES into
          the half hour, as the dispatch check only takes it once the car and charger have had time to wake up.

        The planned list is the one the last cycle fetched, so a withdrawal is seen at the cycle after it; the 15
        second poll only lets go a half hour that cycle kept for want of a reading.

        minute_exact is the minute to judge it at on the exact clock, from the 15 second poll; None for this cycle's.
        Reads state only, so octopus_held_dispatches() can leave the half hour out in the same cycle.
        """
        # Both the fetch and the monitor ask this. Only a readable plan can show that a dispatch disappeared.
        if planned is None:
            return False
        poll = minute_exact is not None
        until = self.octopus_slots_held_until.get(car_n, {}).get(period_start)
        if until is None or period_start not in self.octopus_slots_held.get(car_n, {}):
            return False
        if not self.octopus_intelligent_dynamic or self.dispatch_billing_window():
            return False
        if minute_exact is None:
            minute_exact = self.dynamic_load_car_minute(self.now_utc_real)
        period_minute = minutes_to_time(period_start, self.midnight_utc)
        if not period_minute + DYNAMIC_LOAD_CAR_START_MINUTES <= minute_exact < period_minute + 30 or minutes_to_time(until, self.midnight_utc) <= minute_exact:
            return False
        for slot in planned:
            start_minutes, end_minutes, _, _, _ = self.decode_octopus_slot(car_n, slot, raw=True, boundaries_only=True)
            if start_minutes != end_minutes and start_minutes < period_minute + 30 and end_minutes > period_minute:
                return False
        if period_start in self.octopus_slots_held_charged.get(car_n, set()):
            return False
        period_end = period_start + timedelta(minutes=30)
        if period_end in self.dynamic_load_car_confirmed_periods.get(car_n, set()):
            return False
        confirmed = self.dynamic_load_car_confirmed.get(car_n)
        if confirmed is not None and confirmed >= period_end:
            return False
        return self.octopus_car_charging_reading(car_n, period_minute, load=not poll) is False

    def octopus_car_charging_reading(self, car_n, period_minute, load=True):
        """
        Whether car_n is charging now in the half hour from period_minute: True (charging, or may be), False
        (not charging) or None (no evidence), from the evidence the dispatch check uses (see
        dynamic_load_car_evidence()):
        - any car's car_charging_now sensor reading charging is charging;
        - otherwise the car's own car_charging_now sensor, read live;
        - without one, for a car inside the CT clamp, the load over the last PREDICT_STEP minutes once that
          window lies inside the half hour (see dynamic_load_car_load_low()) - load that is not low may be the car.
          Only with load True: the 15 second poll passes False, as the window is the last cycle's and judging it
          again only repeats the sensor reads and the log.
        """
        if self.dynamic_load_any_car_charging_now():
            return True
        if car_n in self.dynamic_load_car_sensors:
            return self.car_charging_now_reading(car_n)
        if load and self.car_energy_reported_load and self.load_minutes and self.minutes_now > 5 and self.minutes_now - PREDICT_STEP >= period_minute:
            low = self.dynamic_load_car_load_low(car_n, log=False)
            return None if low is None else not low
        return None

    def octopus_dispatch_tail(self, held, period_minute, minute_exact=None):
        """
        Whether it is still the tail of the half hour before period_minute, which held keeps for a dispatch:
        the first OCTOPUS_DISPATCH_TAIL_MINUTES of the half hour, on the exact clock (minute_exact from the
        15 second poll; None for this cycle's).

        A dispatch ending at the boundary leaves car_charging_now showing charging for a car that has stopped
        - seen for 10 seconds - while Octopus still reports the smart charge in progress, and the half hour
        after it was held as an unlisted smart charge it never had (GH#5884). A car plugged in at the boundary,
        with nothing held before it, is not in a tail, so its half hour is held straight away.
        """
        if self.midnight_utc + timedelta(minutes=period_minute - 30) not in held:
            return False
        if minute_exact is None:
            minute_exact = self.dynamic_load_car_minute(self.now_utc_real)
        return minute_exact - period_minute < OCTOPUS_DISPATCH_TAIL_MINUTES

    def octopus_charging_unlisted(self, car_n):
        """
        Whether car_n is charging in a smart charge Octopus has not listed a planned dispatch for.

        Octopus starts charging as soon as the car is plugged in, but never lists that first half hour
        as a planned dispatch - only as a completed one, an hour or so later, billed off-peak. Seen on
        three of six Ohme instances, where Ohme's own schedule had been standing in for it. Until the
        completed dispatch arrives the half hour is priced at the day rate, and the plan can export
        the battery through a charge the house is getting at the dispatch rate.

        The device's currentState comes from the Octopus component's dispatch sensor for the car, so a
        car wired to any other slot sensor - the Octopus Energy integration's, or a charger's - is never
        taken as charging unlisted. Only SMART_CONTROL_IN_PROGRESS counts: a boost is BOOSTING and
        billed at the day rate, and in any other state Octopus is not driving the charge.

        Kept as a held half hour rather than a car slot, so it prices the half hour in progress and
        no later: a slot from car_charging_now would turn on a charger Predbat drives and keep the
        charge going (see execute_plan()'s "Hold for car").

        A car with no octopus_intelligent_slot entry of its own is never read: fetch_sensor_data_cars() only
        records the planned dispatches of a car that has one, and a single entity would otherwise resolve to
        car 0's sensor at any index - with a warning from get_arg() every cycle and 15 second poll.

        The car_charging_now sensor is read live, as octopus_held_update() also runs from the 15 second
        poll: the snapshot taken at the last cycle can still say charging after the car has stopped, and
        a half hour held from it is not let go. The snapshot decides only when the sensor gives no
        evidence (see car_charging_now_reading()).
        """
        if car_n not in self.octopus_slots_planned:
            return False
        charging = self.car_charging_now_reading(car_n)
        if charging is None:
            charging = car_n < len(self.car_charging_now) and self.car_charging_now[car_n]
        if not charging:
            return False
        entity_id = self.get_arg("octopus_intelligent_slot", None, index=car_n, indirect=False)
        if not entity_id or not isinstance(entity_id, str) or entity_id.startswith("re:"):
            return False
        return self.get_state_wrapper(entity_id=entity_id, attribute="current_state") == OCTOPUS_STATE_SMART_CONTROL_IN_PROGRESS and self.get_state_wrapper(entity_id=entity_id) not in ("unavailable", "unknown")

    def octopus_held_state(self):
        """
        The held half hours in a form storage can hold, keyed by car and the absolute start of each half hour:
        - cars: the source of the dispatch that ran in it;
        - until: when the dispatch it was held for was last seen due to end (octopus_slots_held_until);
        - charged: the half hours the car was seen charging in while held (octopus_slots_held_charged).

        until and charged are what octopus_held_withdrawn() needs to judge the half hour in progress, so a
        restart in it neither keeps the rate of a dispatch Octopus withdraws after it nor lets go one the car
        charged in before it. Empty when nothing is held, so an install with no dispatches never writes.
        """
        cars = {}
        until = {}
        charged = {}
        for car_n, held in sorted(self.octopus_slots_held.items()):
            if not held:
                continue
            cars[str(car_n)] = {start.isoformat(): source for start, source in sorted(held.items())}
            held_until = {start.isoformat(): end.isoformat() for start, end in sorted(self.octopus_slots_held_until.get(car_n, {}).items()) if start in held}
            if held_until:
                until[str(car_n)] = held_until
            held_charged = [start.isoformat() for start in sorted(self.octopus_slots_held_charged.get(car_n, set())) if start in held]
            if held_charged:
                charged[str(car_n)] = held_charged
        if not cars:
            return {}
        return {"cars": cars, "until": until, "charged": charged}

    def octopus_held_save(self):
        """
        Save the held half hours to storage when they have changed since the last save, so a restart neither
        loses one Octopus has not listed yet nor, under the window rule, the record of the day. Called every
        cycle, so it costs nothing when nothing has changed - and an install with no dispatches never writes.

        Recorded as saved only once a write works: under the window rule the half hours can stay unchanged
        for hours after the last dispatch, so a failed write is retried each cycle rather than left unsaved
        until they expire. The state changes at most a few times a half hour, even from the 15 second poll,
        so it needs none of the throttle dynamic_load_car_save() has against it.
        """
        state = self.octopus_held_state()
        if state == self.octopus_slots_held_saved:
            return
        storage = self.components.get_component("storage") if self.components else None
        if not storage:
            return

        try:
            # Expiry is on the real clock, as storage.load() checks it (see save_plan()). It only tidies up:
            # octopus_held_load() decides what is still current
            expiry = datetime.now(timezone.utc) + timedelta(minutes=30 + OCTOPUS_DISPATCH_WINDOW_HOLD_MINUTES)
            if run_async(storage.save("predbat", "octopus_held", state, format="json", expiry=expiry)):
                self.octopus_slots_held_saved = state
            else:
                self.log("Warn: Octopus Intelligent: failed to save the held dispatch half hours")
        except Exception as e:
            self.log("Warn: Octopus Intelligent: failed to save the held dispatch half hours: {}".format(e))

    def octopus_held_load(self):
        """
        Restore the held half hours saved by octopus_held_save(), at start up, taking only those still inside
        the hold of the billing rule in use.

        A dispatch's end and whether the car charged are taken only for the half hour still in progress, the only
        one octopus_held_withdrawn() judges: the store can be hours old, and under the window rule a day, and
        an older record says nothing about the half hour now. A store saved before they were kept has neither,
        so the half hour in progress keeps its hold as before.
        """
        storage = self.components.get_component("storage") if self.components else None
        if not storage or self.now_utc is None:
            return

        try:
            data = run_async(storage.load("predbat", "octopus_held"))
        except Exception as e:
            self.log("Warn: Octopus Intelligent: failed to load the held dispatch half hours: {}".format(e))
            return
        cars = data.get("cars") if isinstance(data, dict) else None
        if not isinstance(cars, dict):
            return

        hold_minutes = self.octopus_hold_minutes()
        restored = 0
        for key, periods in cars.items():
            try:
                car_n = int(key)
                items = list(periods.items())
            except (ValueError, TypeError, AttributeError):
                continue
            held = self.octopus_slots_held.setdefault(car_n, {})
            for start, source in items:
                try:
                    start = datetime.fromisoformat(start)
                    current = start + timedelta(minutes=30 + hold_minutes) > self.now_utc
                except (ValueError, TypeError):
                    continue
                if current:
                    held[start] = source
                    restored += 1
        self.octopus_held_load_in_progress(data)
        self.octopus_slots_held_saved = self.octopus_held_state()
        if restored:
            self.log("Octopus Intelligent: restored {} held dispatch half hour(s) from storage".format(restored))

    def octopus_held_load_in_progress(self, data):
        """
        Restore, from the store octopus_held_load() read, the dispatch end (octopus_slots_held_until) and the
        car seen charging (octopus_slots_held_charged) of each restored half hour that is still in progress.
        An entry that does not parse, or a dispatch end not after the start of its half hour, is skipped.
        """
        until_cars = data.get("until")
        charged_cars = data.get("charged")
        for car_n, held in self.octopus_slots_held.items():
            in_progress = {start for start in held if start <= self.now_utc < start + timedelta(minutes=30)}
            if not in_progress:
                continue
            periods = until_cars.get(str(car_n)) if isinstance(until_cars, dict) else None
            if isinstance(periods, dict):
                for start, end in periods.items():
                    try:
                        start = datetime.fromisoformat(start)
                        end = datetime.fromisoformat(end)
                        valid = start in in_progress and end > start
                    except (ValueError, TypeError):
                        continue
                    if valid:
                        self.octopus_slots_held_until.setdefault(car_n, {})[start] = end
            starts = charged_cars.get(str(car_n)) if isinstance(charged_cars, dict) else None
            if isinstance(starts, list):
                for start in starts:
                    try:
                        start = datetime.fromisoformat(start)
                    except (ValueError, TypeError):
                        continue
                    if start in in_progress:
                        self.octopus_slots_held_charged.setdefault(car_n, set()).add(start)

    def octopus_held_dispatches(self, car_n, completed, planned):
        """
        The half hours a planned dispatch of car_n ran in that nothing else covers any more, as dispatches
        that have finished, to go into octopus_slots with the completed ones.

        A planned dispatch only covers what is still to come: the Octopus API component advances the start
        of a running one to now (trim_started_dispatch()) and any source drops one that has ended, while
        Octopus lists it as completed 15 to 60 minutes later. In between the half hour went back to the
        day rate, and as today's cost is priced from the current rates the day's cost jumped up after each
        half hour of charging and fell back when the completed dispatch arrived (#5520).

        A half hour is covered from when it was seen running (octopus_held_update()) until a completed
        dispatch overlaps it - which is then the record, including one of no energy, which is treated as
        never having happened - or the hold runs out. It is left out while a planned dispatch still reaches
        it, so it is not counted twice against the daily slot cap. A slot of a charger's own schedule does
        not end a hold: it is not Octopus's record of a dispatch, and is never priced off-peak or counted
        against the cap. While Smart Control is off a charger's own slots are re-tagged as one (#5339),
        though Octopus did dispatch the half hour they ran in before then. The one in progress ends at now: it
        has finished, so load_octopus_slots() plans no car charging in it, and rate_add_io_slots() prices the
        rest of the half hour as Octopus bills it once a dispatch has started in it (GH#5316).

        Under the window rule (dispatch_billing_window()) the half hour was billed off-peak whether the car
        charged or not, so a completed dispatch of no energy does not take it back.

        One whose dispatch Octopus withdrew before the car charged in it is left out (octopus_held_withdrawn()).
        """
        held = self.octopus_slots_held.get(car_n, {})
        if not held:
            return []
        window = self.dispatch_billing_window()
        hold_minutes = self.octopus_hold_minutes()
        # Under the window rule a completed dispatch of no energy covers nothing: rate_add_io_slots() drops it
        # as never having happened
        covering = [slot for slot in completed if not window or self.decode_octopus_slot(car_n, slot, raw=True)[2] > 0]
        covered = []
        for slot in covering:
            start_minutes, end_minutes, _, source, _ = self.decode_octopus_slot(car_n, slot, raw=True, boundaries_only=True)
            if start_minutes != end_minutes and source != DISPATCH_SOURCE_CHARGER_SCHEDULE:
                covered.append(round_out_to_period(start_minutes, end_minutes))
        planned_spans = []
        for slot in planned or []:
            start_minutes, end_minutes, _, source, _ = self.decode_octopus_slot(car_n, slot, raw=True, boundaries_only=True)
            if start_minutes != end_minutes and source != DISPATCH_SOURCE_CHARGER_SCHEDULE:
                planned_spans.append((start_minutes, end_minutes))

        dispatches = []
        for period_start in sorted(held):
            period_end = period_start + timedelta(minutes=30)
            end = min(period_end, self.now_utc)
            if end <= period_start or period_end + timedelta(minutes=hold_minutes) <= self.now_utc:
                continue
            period_minute = minutes_to_time(period_start, self.midnight_utc)
            if any(start_minutes < period_minute + 30 and end_minutes > period_minute for start_minutes, end_minutes in covered):
                continue
            # Let go by octopus_held_update() after the rates are built, so left out here too, for this cycle
            if self.octopus_held_withdrawn(car_n, period_start, planned):
                continue
            # A planned dispatch still reaching the half hour covers it from its own start: the running one's start is
            # advanced to now, so the part of the half hour it has already run in is held up to there, or the cap would
            # not count those minutes and the car's charging in them would be priced as if it never happened
            reached_from = [start_minutes for start_minutes, end_minutes in planned_spans if start_minutes < period_minute + 30 and end_minutes > period_minute]
            if reached_from:
                planned_start = min(reached_from)
                if planned_start <= period_minute:
                    continue
                end = min(end, self.midnight_utc + timedelta(minutes=planned_start))
            dispatches.append({"start": period_start.strftime(TIME_FORMAT), "end": end.strftime(TIME_FORMAT), "source": held[period_start], "location": "AT_HOME", "held": True})
        return dispatches

    def in_iog_fixed_window(self, minute):
        """
        Whether minute falls in the fixed 23:30-05:30 Intelligent Go window, cheap by tariff rather than by
        dispatch, so no dispatch decision ever changes its rate.
        """
        window = OCTOPUS_NIGHT_RATE_WINDOWS["iog"]
        window_start = window["start"][0] * 60 + window["start"][1]
        window_end = window["end"][0] * 60 + window["end"][1]
        minute_of_day = minute % (24 * 60)
        return minute_of_day >= window_start or minute_of_day < window_end

    def octopus_surplus_from(self):
        """
        The first minute the car-need gate can withhold: the half hour after the current one, as the car may
        already have charged in the current one, making the whole period cheap.
        """
        return (self.minutes_now // 30 + 1) * 30

    def octopus_surplus_changed(self, previous):
        """
        Whether this cycle's surplus differs from the previous cycle's, so the plan must be recomputed. Only the
        part of the previous surplus still ahead is compared, so time passing alone isn't a change.
        """
        start = self.octopus_surplus_from()
        return {minute for minute in previous if minute >= start} != self.octopus_surplus

    def octopus_surplus_minutes(self):
        """
        Future Octopus Intelligent dispatch minutes no car can use, when octopus_intelligent_consider_full is on.

        load_octopus_slots() already ends each car's slots where the car reaches its limit, so a dispatch
        minute no car still needs is one no car will draw in, and Octopus only bills a dispatch cheap when
        the car charges in it (#4482). Its cheap rate is withheld from the house battery's plan the same way
        a cancelled car's is (see dynamic_load_car_strip_feed_rates()).

        Decided per car, then shared, as the rates are shared: a minute stays cheap if any car can still use
        it before the point that car's own cheap rate ends (dynamic_load_car_strip_from()). A car can use
        - its needed slots - with kWh left, or kWh kept in kwh_cancelled for a cancelled car. A dispatch in
          progress is capped from now (see load_octopus_slots()), so this holds mid-dispatch too;
        - every dispatch, for a car not modelled from its Octopus slots this cycle (e.g. ignored while unplugged).

        Rounded out to whole 30 minute rate periods, from the half hour after the current one (the car may have
        charged earlier in it, making the whole period cheap) and outside the fixed window.
        """
        if not self.octopus_intelligent_consider_full or self.dispatch_billing_window():
            # Under the window rule a dispatch is billed off-peak whether the car draws in it or not
            return set()
        dispatch_minutes = set()
        usable_minutes = set()
        next_period = self.octopus_surplus_from()
        for car_n in range(min(self.num_cars, len(self.octopus_slots))):
            car_slots = self.car_charging_slots[car_n] if car_n < len(self.car_charging_slots) else []
            modelled = any(slot.get("octopus", False) for slot in car_slots)
            strip_from = self.dynamic_load_car_strip_from(car_n)
            usable_until = strip_from if strip_from is not None else float("inf")
            for slot in self.octopus_slots[car_n]:
                start_minutes, end_minutes, _, _, _ = self.decode_octopus_slot(car_n, slot, raw=True, boundaries_only=True)
                if start_minutes == end_minutes:
                    continue
                start_minutes, end_minutes = round_out_to_period(start_minutes, end_minutes)
                dispatch_minutes.update(range(max(start_minutes, next_period), end_minutes))
                if not modelled:
                    usable_minutes.update(range(start_minutes, min(end_minutes, usable_until)))
            for slot in car_slots:
                if slot.get("kwh", 0) > 0 or slot.get("kwh_cancelled", 0) > 0:
                    start_minutes, end_minutes = round_out_to_period(slot["start"], slot["end"])
                    usable_minutes.update(range(start_minutes, min(end_minutes, usable_until)))
        return {minute for minute in dispatch_minutes - usable_minutes if not self.in_iog_fixed_window(minute)}

    def octopus_strip_withdrawn_feed_rates(self, rates, save=True):
        """
        Remove an Octopus Intelligent discount the rate feed still carries for a dispatch Octopus has withdrawn
        (GH#5663).

        The Octopus Energy integration's rate sensor lowers the price of dispatch minutes and marks them
        is_intelligent_adjusted (self.io_adjusted), and has been seen to keep doing so for half an hour after the
        dispatch left the dispatching sensor. Every other check keys on the dispatch list, so once the dispatch
        has gone the discount is unchecked and the plan charges the battery through it at what is really the day
        rate. Octopus only bills a dispatch off-peak where the car charged in it.

        A minute is set back to rate_max_base, and loses its io_adjusted marker, when it is from now onwards,
        outside the fixed 23:30-05:30 window, and its half hour is not covered by any car's dispatch now -
        planned, completed or held (see octopus_held_dispatches()) - but was at an earlier cycle. A discount no
        dispatch has ever covered is left alone: the feed may be ahead of the dispatching sensor, or no sensor
        may be set up at all. The half hours seen covered are saved to storage (octopus_feed_save()), so a restart
        while the feed is still stale does not bring the discount back. Not under the window rule (dispatch_billing_window()),
        where the supplier bills a planned dispatch's half hours off-peak whether or not it ran.

        Nothing is stripped while any car reads charging: Octopus answers an empty planned list for a few minutes
        while it re-plans a running session, which looks just like a withdrawal, and the Octopus Energy integration
        has no hold over it (see OCTOPUS_PLANNED_EMPTY_HOLD_MINUTES). The half hour in progress is left alone with
        octopus_intelligent_dynamic Off too: a dispatch the car charged in is billed off-peak for the whole half
        hour (GH#5316), and only the dispatch check's 15 second poll holds that half hour (octopus_held_update())
        when the dispatch starts and is withdrawn between two cycles.

        With save False (compare.py) the minutes are stripped but nothing is recorded or logged.
        """
        if self.dispatch_billing_window() or self.midnight_utc is None:
            if save:
                self.octopus_feed_covered = set()
                self.octopus_feed_stripped = set()
                self.octopus_feed_save()
            return rates
        covered = set()
        for car_n in range(min(self.num_cars, len(self.octopus_slots))):
            for slot in self.octopus_slots[car_n]:
                start_minutes, end_minutes, _, _, _ = self.decode_octopus_slot(car_n, slot, raw=True, boundaries_only=True)
                if start_minutes == end_minutes:
                    continue
                start_minutes, end_minutes = round_out_to_period(start_minutes, end_minutes)
                for period_minute in range(start_minutes, end_minutes, 30):
                    covered.add(self.midnight_utc + timedelta(minutes=period_minute))

        current_minute = (self.minutes_now // 30) * 30
        keep_current = not self.octopus_intelligent_dynamic
        candidates = [] if any(self.car_charging_now) else sorted(self.io_adjusted)
        stripped = 0
        stripped_periods = set()
        for minute in candidates:
            if minute < self.minutes_now or not self.io_adjusted.get(minute, False) or self.in_iog_fixed_window(minute):
                continue
            if keep_current and minute < current_minute + 30:
                continue
            period_start = self.midnight_utc + timedelta(minutes=(minute // 30) * 30)
            if period_start in covered or period_start not in self.octopus_feed_covered:
                continue
            rates[minute] = self.rate_max_base
            del self.io_adjusted[minute]
            stripped += 1
            stripped_periods.add(period_start)

        if not save:
            return rates
        current = self.midnight_utc + timedelta(minutes=current_minute)
        self.octopus_feed_covered = {period for period in self.octopus_feed_covered | covered if period >= current}
        self.octopus_feed_save()
        # The feed is re-read every cycle, so the same half hours are stripped again each time, and fewer of their
        # minutes as time passes - log only when a half hour is newly stripped
        if stripped_periods - self.octopus_feed_stripped:
            self.log("Octopus Intelligent: removed the dispatch rate the rate feed still carries from {} minutes, as their dispatch has been withdrawn".format(stripped))
        self.octopus_feed_stripped = stripped_periods
        return rates

    def octopus_feed_state(self):
        """
        The half hours seen covered by a dispatch (octopus_strip_withdrawn_feed_rates()) in a form storage can hold:
        the absolute start of each, oldest first.
        """
        return [period.isoformat() for period in sorted(self.octopus_feed_covered)]

    def octopus_feed_save(self):
        """
        Save the half hours seen covered by a dispatch to storage when they have changed since the last save, so a
        restart while the rate feed still carries a withdrawn dispatch's discount does not keep it (GH#5663).
        Recorded as saved only once a write works, so a failed write is retried next cycle, as octopus_held_save()
        does. An install that never sees a dispatch never writes.
        """
        state = self.octopus_feed_state()
        if state == self.octopus_feed_covered_saved:
            return
        storage = self.components.get_component("storage") if self.components else None
        if not storage:
            return

        try:
            # Expiry is on the real clock, as storage.load() checks it. It only tidies up: octopus_feed_load()
            # drops the half hours that have passed, and no dispatch is listed further ahead than the plan's 48 hours
            expiry = datetime.now(timezone.utc) + timedelta(hours=48)
            if run_async(storage.save("predbat", "octopus_feed_covered", {"periods": state}, format="json", expiry=expiry)):
                self.octopus_feed_covered_saved = state
            else:
                self.log("Warn: Octopus Intelligent: failed to save the half hours seen covered by a dispatch")
        except Exception as e:
            self.log("Warn: Octopus Intelligent: failed to save the half hours seen covered by a dispatch: {}".format(e))

    def octopus_feed_load(self):
        """
        Restore the half hours saved by octopus_feed_save(), at start up, taking only those not yet over.
        """
        storage = self.components.get_component("storage") if self.components else None
        if not storage or self.now_utc is None:
            return

        try:
            data = run_async(storage.load("predbat", "octopus_feed_covered"))
        except Exception as e:
            self.log("Warn: Octopus Intelligent: failed to load the half hours seen covered by a dispatch: {}".format(e))
            return
        periods = data.get("periods") if isinstance(data, dict) else None
        if not isinstance(periods, list):
            return

        restored = 0
        for period in periods:
            try:
                period = datetime.fromisoformat(period)
                current = period + timedelta(minutes=30) > self.now_utc
            except (ValueError, TypeError):
                continue
            if current:
                self.octopus_feed_covered.add(period)
                restored += 1
        self.octopus_feed_covered_saved = self.octopus_feed_state()
        if restored:
            self.log("Octopus Intelligent: restored {} half hour(s) seen covered by a dispatch from storage".format(restored))

    def dynamic_load_car_strip_feed_rates(self, rates):
        """
        Remove an Octopus Intelligent discount the rate feed itself delivered for a dispatch of a car that
        dynamic load has cancelled (see dynamic_load_car_check()).

        The feed marks dispatch minutes as is_intelligent_adjusted (self.io_adjusted) and has already
        lowered their price, so unlike rate_add_io_slots()'s own overlay there is nothing to withhold -
        the price has to be overwritten. Called before the rates are replicated and snapshotted, so
        nothing downstream sees the discount.

        A minute is set back to rate_max_base, and loses its io_adjusted marker, only when it is from now
        onwards, outside the fixed 23:30-05:30 window (cheap by tariff, not by dispatch), covered by a
        cancelled car's dispatch and not covered by a dispatch of any car still trusted - the rates are
        shared by every car. The rest of a half hour a cancelled car was seen charging in is still trusted
        (see dynamic_load_car_strip_from()), whatever another cancelled car's dispatch covers.
        """
        cancelled_cars = [car_n for car_n in range(self.num_cars) if self.dynamic_load_car_effective.get(car_n, False)]
        if (not cancelled_cars and not self.octopus_surplus) or not self.io_adjusted:
            self.dynamic_load_car_stripped = 0
            return rates

        # Rounded out to whole 30 minute rate periods: the feed marks and prices whole periods, and
        # rate_add_io_slots() likewise treats any overlap with a period as the whole period
        cancelled_minutes = set()
        trusted_minutes = set()
        for car_n in range(min(self.num_cars, len(self.octopus_slots))):
            strip_from = self.dynamic_load_car_strip_from(car_n)
            for slot in self.octopus_slots[car_n]:
                start_minutes, end_minutes, _, _, _ = self.decode_octopus_slot(car_n, slot, raw=True, boundaries_only=True)
                if start_minutes == end_minutes:
                    continue
                start_minutes, end_minutes = round_out_to_period(start_minutes, end_minutes)
                start_minutes = max(start_minutes, self.minutes_now)
                if strip_from is None:
                    trusted_minutes.update(range(start_minutes, end_minutes))
                else:
                    trusted_minutes.update(range(start_minutes, min(end_minutes, strip_from)))
                    cancelled_minutes.update(range(max(start_minutes, strip_from), end_minutes))

        stripped = 0
        stripped_surplus = 0
        for minute in sorted((cancelled_minutes - trusted_minutes) | self.octopus_surplus):
            if not self.io_adjusted.get(minute, False):
                continue
            if self.in_iog_fixed_window(minute):
                continue
            rates[minute] = self.rate_max_base
            del self.io_adjusted[minute]
            stripped += 1
            if minute in self.octopus_surplus:
                stripped_surplus += 1
        # The feed is re-read every cycle, so the same minutes are stripped again each time - log only
        # when that changes, not every 5 minutes for the length of a cancellation
        if stripped and stripped != self.dynamic_load_car_stripped:
            self.log("Octopus Intelligent: removed the dispatch rate from {} minutes - {} of cars {} which are not charging, {} no car needs".format(stripped, stripped - stripped_surplus, cancelled_cars, stripped_surplus))
        self.dynamic_load_car_stripped = stripped
        return rates

    def fetch_octopus_rates(self, entity_id, adjust_key=None, spot_arg=None, band_out=None):
        """
        Fetch the Octopus rates from the sensor

        :param entity_id: The entity_id of the sensor
        :param adjust_key: The key use to find Octopus Intelligent adjusted rates. self.io_adjusted is only
            replaced when this is given, so a fetch without it (export, gas) keeps the import's markers
        :param spot_arg: The metric_spot_xxx apps.yaml name that replaces this call's metric_octopus_xxx setting for sensors
            that supply raw_today / raw_tomorrow. When given and the rates came from those attributes a one-off
            deprecation warning is logged
        :param band_out: optional RateBand, given the low/high range of any slots that carry one (rate_band.py)
        """
        data_all = []
        rate_data = {}
        raw_used = False  # True when the rates came from raw_today / raw_tomorrow
        if entity_id:
            # From 9.0.0 of the Octopus plugin the data is split between previous rate, current rate and next rate
            # and the sensor is replaced with an event - try to support the old settings and find the new events

            if self.debug_enable:
                self.log("Octopus: Fetch Octopus rates from {}".format(entity_id))

            # Previous rates
            if "_current_rate" in entity_id:
                # Try as event
                prev_rate_id = entity_id.replace("_current_rate", "_previous_day_rates").replace("sensor.", "event.")
                data_import = self.get_state_wrapper(entity_id=prev_rate_id, attribute="rates")
                if data_import:
                    data_all += data_import
                else:
                    self.log("Warn: Octopus: No Octopus data in event {} attribute 'rates'".format(prev_rate_id))

            # Current rates
            if "_current_rate" in entity_id:
                current_rate_id = entity_id.replace("_current_rate", "_current_day_rates").replace("sensor.", "event.")
            else:
                current_rate_id = entity_id

            data_import = self.get_state_wrapper(entity_id=current_rate_id, attribute="rates")
            if not data_import:
                data_import = self.get_state_wrapper(entity_id=current_rate_id, attribute="raw_today")
                raw_used = bool(data_import)
            if not data_import:
                data_import = self.get_state_wrapper(entity_id=current_rate_id, attribute="prices")

            if data_import:
                data_all += data_import
            else:
                self.log("Warn: Octopus: No Octopus data in sensor {} attribute 'rates' / 'raw_today' / 'prices'".format(current_rate_id))

            # Next rates
            if "_current_rate" in entity_id:
                next_rate_id = entity_id.replace("_current_rate", "_next_day_rates").replace("sensor.", "event.")
                data_import = self.get_state_wrapper(entity_id=next_rate_id, attribute="rates")
                if data_import:
                    data_all += data_import
            else:
                # Nordpool tomorrow
                data_import = self.get_state_wrapper(entity_id=current_rate_id, attribute="raw_tomorrow")
                if data_import:
                    data_all += data_import

        if data_all:
            rate_key, from_key, to_key, scale = rate_slot_keys(data_all[0])
            rate_data, io_adjusted = minute_data(data_all, self.forecast_days + 1, self.midnight_utc, rate_key, from_key, backwards=False, to_key=to_key, adjust_key=adjust_key, scale=scale)
            if band_out is not None:
                band_out.merge(RateBand.from_slots(data_all, self.forecast_days + 1, self.midnight_utc, rate_key, from_key, to_key, scale))
            # A fetch without adjust_key has no markers to give, so it must not wipe the ones an earlier
            # import fetch found (#5286)
            if adjust_key:
                self.io_adjusted = io_adjusted

            if raw_used and spot_arg and rate_data:
                self.spot_rates_warn_once(
                    "deprecated:" + spot_arg,
                    "Warn: Sensor {} supplies its rates in raw_today / raw_tomorrow attributes. Reading these through metric_octopus_import / metric_octopus_export is deprecated, please change apps.yaml to use {} for this sensor instead".format(
                        entity_id, spot_arg
                    ),
                )

        return rate_data

    def _saving_event_conflicts_axle(self, start_time, end_time, axle_sessions):
        """
        Return True if the saving session [start_time, end_time) overlaps any Axle VPP session
        """
        if not axle_sessions or start_time is None or end_time is None:
            return False
        for axle_session in axle_sessions:
            axle_start = axle_session.get("start_time")
            axle_end = axle_session.get("end_time")
            if not axle_start or not axle_end:
                continue
            try:
                axle_start = str2time(axle_start)
                axle_end = str2time(axle_end)
            except (ValueError, TypeError):
                continue
            # Standard half-open interval overlap test
            if start_time < axle_end and axle_start < end_time:
                return True
        return False

    def fetch_octopus_sessions(self, axle_sessions=None):
        """
        Fetch the Octopus saving/free sessions

        Available saving session events that overlap an Axle VPP session are not auto-joined,
        so Predbat does not commit to two conflicting events for the same period.
        """
        if axle_sessions is None:
            axle_sessions = []

        # Octopus free session
        octopus_free_slots = []
        if "octopus_free_session" in self.args:
            entity_id = self.get_arg("octopus_free_session", indirect=False)
            if entity_id:
                events = self.get_state_wrapper(entity_id=entity_id, attribute="events")
                if events:
                    for event in events:
                        start = event.get("start", None)
                        end = event.get("end", None)
                        code = event.get("code", None)
                        if start and end:
                            start_time = str2time(start)  # reformat the saving session start & end time for improved readability
                            end_time = str2time(end)
                            diff_time = start_time - self.now_utc
                            if abs(diff_time.days) <= 3:
                                # Auto-joined events (e.g. Weekend Happy Hours) publish code: null - only
                                # "available to join" events carry a code, so fall back to the event id.
                                self.log("Octopus: free events code {} {}-{}".format(code or event.get("id"), start_time.strftime("%a %d/%m %H:%M"), end_time.strftime("%H:%M")))
                            octopus_free_slot = {}
                            octopus_free_slot["start"] = start
                            octopus_free_slot["end"] = end
                            octopus_free_slot["rate"] = 0
                            octopus_free_slots.append(octopus_free_slot)
        # Direct Octopus URL
        if "octopus_free_url" in self.args:
            free_online = self.download_octopus_free(self.get_arg("octopus_free_url", indirect=False))
            octopus_free_slots.extend(free_online)

        # Load free electricity events from Octopus flexibility API
        if "octopus_free_electricity" in self.args:
            entity_id = self.get_arg("octopus_free_electricity", indirect=False)
            if entity_id:
                events = self.get_state_wrapper(entity_id=entity_id, attribute="events")
                if events:
                    for event in events:
                        start = event.get("start", None)
                        end = event.get("end", None)
                        if start and end:
                            octopus_free_slot = {}
                            octopus_free_slot["start"] = start
                            octopus_free_slot["end"] = end
                            octopus_free_slot["rate"] = 0
                            octopus_free_slots.append(octopus_free_slot)

        # Octopus saving session
        octopus_saving_slots = []
        if "octopus_saving_session" not in self.args:
            self.octopus_saving_joined_events = []
        if "octopus_saving_session" in self.args:
            saving_rate = 200  # Default rate if not reported
            octopoints_per_penny = self.get_arg("octopus_saving_session_octopoints_per_penny", 8)  # Default 8 octopoints per penny
            octopoints_min_threshold = self.get_arg("octopus_saving_session_min_octopoints_per_kwh", 0.0)
            join_lead_hours = self.get_arg("octopus_saving_auto_join_lead_hours", 0)

            joined_events = []
            available_events = []
            state = False

            entity_id = self.get_arg("octopus_saving_session", indirect=False)
            if entity_id:
                state = self.get_arg("octopus_saving_session", False)
                joined_events = self.get_state_wrapper(entity_id=entity_id, attribute="joined_events", default=_ATTRIBUTE_UNSET)
                available_events = self.get_state_wrapper(entity_id=entity_id, attribute="available_events", default=_ATTRIBUTE_UNSET)
                if joined_events is _ATTRIBUTE_UNSET and available_events is _ATTRIBUTE_UNSET:
                    # Legacy binary_sensor entities carry neither attribute at all - fall back to the
                    # newer event entity naming convention, but only adopt it if it actually has data.
                    # A configured entity that has the attributes but with no events right now (empty
                    # lists) is a valid state and must not trigger this fallback.
                    fallback_entity_id = entity_id.replace("binary_sensor.", "event.").replace("_sessions", "_session_events")
                    fallback_joined_events = self.get_state_wrapper(entity_id=fallback_entity_id, attribute="joined_events", default=_ATTRIBUTE_UNSET)
                    fallback_available_events = self.get_state_wrapper(entity_id=fallback_entity_id, attribute="available_events", default=_ATTRIBUTE_UNSET)
                    if fallback_joined_events is not _ATTRIBUTE_UNSET or fallback_available_events is not _ATTRIBUTE_UNSET:
                        entity_id = fallback_entity_id
                        joined_events = fallback_joined_events
                        available_events = fallback_available_events
                # Every joined session the sensor lists, past ones included, for the History view's billing comparison: published in one
                # assignment, and kept while the entity has no attributes (unavailable after a restart) rather than emptied
                if joined_events is not _ATTRIBUTE_UNSET:
                    self.octopus_saving_joined_events = list(joined_events or [])
                joined_events = [] if joined_events is _ATTRIBUTE_UNSET else joined_events
                available_events = [] if available_events is _ATTRIBUTE_UNSET else available_events
                # Every announced session, before auto-join filtering, so the baseline excludes its day joined or not (#2090)
                self.octopus_saving_available_events = list(available_events or [])

            if available_events and not self.get_arg("octopus_saving_auto_join", True):
                self.log("Octopus: Saving session auto-join is disabled, not joining available events")
                # Clear the 2h throttle so re-enabling auto-join can take effect immediately
                self.octopus_last_joined_try = None
                available_events = []
            if available_events:
                # Only try to join every 2 hours to avoid spamming if it fails
                if not self.octopus_last_joined_try or (self.now_utc - self.octopus_last_joined_try).total_seconds() > 2 * 60 * 60:
                    for event in available_events:
                        code = event.get("code", None)  # decode the available events structure for code, start/end time & rate
                        start = event.get("start", None)
                        end = event.get("end", None)
                        start_time = str2time(start)  # reformat the saving session start & end time for improved readability
                        end_time = str2time(end)
                        octopoints_kwh = event.get("octopoints_per_kwh", None)
                        if octopoints_kwh is not None:
                            saving_rate = octopoints_kwh / octopoints_per_penny  # Octopoints per pence
                        else:
                            saving_rate = saving_rate  # Use default if not specified
                        # Skip an event whose reward doesn't exceed the configured minimum rather than
                        # join-attempting it - the Octopus integration currently puts national Power Up
                        # (free electricity) events into the Power Down available_events set at 0 p/kWh
                        # (#4548 point 5), so with the default threshold of 0 every one of those gets
                        # skipped instead of joined, rejected by the integration, and still firing a false
                        # "joined" notification (#4593/#4595). Raising octopus_saving_session_min_octopoints_per_kwh
                        # above 0 lets a user also skip genuine but low-value Power Down sessions they don't
                        # consider worth the disruption (#4595 review, gcoan). None keeps its existing meaning
                        # (rate not reported, default applies) - only an explicit reported rate is checked
                        # against the threshold, matching the >0 requirement the planning side's joined_events
                        # loop already applies (with its own fixed 0) when building octopus_saving_slots.
                        if octopoints_kwh is not None and octopoints_kwh <= octopoints_min_threshold:
                            self.log(
                                "Octopus: Skipping saving event code {} {}-{} - reward rate {} does not exceed the configured minimum {}".format(
                                    code, start_time.strftime("%a %d/%m %H:%M"), end_time.strftime("%H:%M"), octopoints_kwh, octopoints_min_threshold
                                )
                            )
                            continue
                        # Do not auto-join a saving session that overlaps an Axle VPP session - we cannot honour both for the same period
                        if self._saving_event_conflicts_axle(start_time, end_time, axle_sessions):
                            self.log("Octopus: Skipping saving event code {} {}-{} - conflicts with an Axle VPP session".format(code, start_time.strftime("%a %d/%m %H:%M"), end_time.strftime("%H:%M")))
                            continue
                        # If a lead hours is set, skip joining session until we are within that many hours of the start time
                        if join_lead_hours and (start_time - timedelta(hours=join_lead_hours)) > self.now_utc:
                            self.log("Octopus: Delaying join of saving event code {} {}-{} - not within configured lead hours ({}) of start of event".format(code, start_time.strftime("%a %d/%m %H:%M"), end_time.strftime("%H:%M"), join_lead_hours))
                            continue
                        if code:  # Join the new Octopus saving event and send an alert if successfully joined
                            self.log("Octopus: Joining Octopus saving event code {} {}-{} at rate {} p/kWh".format(code, start_time.strftime("%a %d/%m %H:%M"), end_time.strftime("%H:%M"), saving_rate))
                            entity_id_join = self.get_arg("octopus_saving_session_join", indirect=False)
                            if entity_id_join:
                                # Join via selector (Octopus Energy Direct, or any other integration wired
                                # up this way) - unaffected by which Bottle Cap Dave service name is current.
                                # This only queues the join - OctopusAPI's own select_event() picks up the
                                # entity write and performs the real join on a later cycle, so the "joined"
                                # notification is sent there (async_join_saving_session_events()), once the
                                # actual result is known, not here (issue #4593).
                                self.call_service_wrapper("select/select_option", entity_id=entity_id_join, option=code)
                            else:
                                # Join via Bottle Cap Dave's Octopus Energy HA integration. Try the current
                                # service name first (join_octoplus_power_down_session_event, which
                                # superseded join_octoplus_saving_session_event - see the integration's
                                # ADR-0004), falling back to the old name for anyone on an integration
                                # version that predates the rename. Both remain registered until the old
                                # one is removed in January 2027, so this fallback is a temporary bridge,
                                # not a permanent branch.
                                # TODO(#4599): remove this fallback once the old service name is retired upstream.
                                # Once the current service name is confirmed to exist it can't stop existing
                                # again for the life of this run (it only depends on the installed integration
                                # version), so a confirmed success is cached to skip re-probing it on every
                                # future join. A falsy result is deliberately *not* cached the same way and
                                # still re-probes every time - the underlying call can return a false negative
                                # on an ambiguous timeout (see async_call_service_websocket_command), and an
                                # occasional harmless extra probe is a much smaller cost than permanently
                                # mis-classifying someone who genuinely has the current service.
                                if self.octopus_join_service_power_down is True:
                                    # Already confirmed to exist - still call it to actually perform the join,
                                    # just without needing to check the result to decide on a fallback.
                                    self.call_service_wrapper("octopus_energy/join_octoplus_power_down_session_event", event_code=code, entity_id=entity_id)
                                elif self.call_service_wrapper("octopus_energy/join_octoplus_power_down_session_event", event_code=code, entity_id=entity_id):
                                    self.octopus_join_service_power_down = True
                                else:
                                    self.log("Note: octopus_energy/join_octoplus_power_down_session_event not available, falling back to the deprecated join_octoplus_saving_session_event service")
                                    self.call_service_wrapper("octopus_energy/join_octoplus_saving_session_event", event_code=code, entity_id=entity_id)
                                if self.get_arg("set_event_notify"):
                                    self.call_notify("Predbat: Joined Octopus saving event {}-{}, {} p/kWh".format(start_time.strftime("%a %d/%m %H:%M"), end_time.strftime("%H:%M"), saving_rate))
                            self.octopus_last_joined_try = self.now_utc

            # Default saving session rate for when octopoints_per_kwh is not available
            # (e.g. new flexibility API events that don't report reward rates)
            default_rate_pence = self.get_arg("octopus_saving_session_rate", 0.0)

            if joined_events:
                for event in joined_events:
                    start = event.get("start", None)
                    end = event.get("end", None)
                    # The session's Octopoints per kWh over octopoints_per_penny, or the configured default rate when it reports none;
                    # shared with the History view's billing comparison, so both price a session the same way
                    event_rate = saving_session_rate(event.get("octopoints_per_kwh", None), octopoints_per_penny, default_rate_pence)
                    if event_rate is not None:
                        saving_rate = event_rate

                    # Octopus publishes Power Up and Power Down events through the same savingSessions
                    # feed and distinguishes them with eventType (#4548 point 5/7):
                    #   TURN_DOWN           - reduce consumption, rewarded in octopoints
                    #   WEEKEND_HAPPY_HOUR  - an earned free import hour, reward 0
                    #   TURN_UP             - increase consumption, rewarded in octopoints
                    # Only WEEKEND_HAPPY_HOUR is free. TURN_UP is a rewarded increase event, not free
                    # import, so it stays on the saving path - do not be tempted to fold it in here on
                    # the grounds that both mean "import more".
                    #
                    # The reward value cannot stand in for the type. A TURN_DOWN reporting 0 - an
                    # unknown reward published as 0 rather than null - would be zeroed on IMPORT,
                    # making Predbat grid-charge through a session where the user is meant to be
                    # reducing import. eventType is the only sound discriminator (#4851).
                    #
                    # An absent eventType (older API, or a feed that does not carry it) falls through
                    # to the existing behaviour rather than guessing.
                    if start and end and event.get("event_type", None) == "WEEKEND_HAPPY_HOUR":
                        try:
                            start_time = str2time(start)
                            end_time = str2time(end)
                        except (ValueError, TypeError):
                            self.log("Warn: Bad start time for joined Octopus Weekend Happy Hour: {}-{}".format(start, end))
                            continue
                        if abs((start_time - self.now_utc).days) <= 3:
                            self.log("Octopus: Joined Octopus Weekend Happy Hour {}-{} - treating as a free electricity session".format(start_time.strftime("%a %d/%m %H:%M"), end_time.strftime("%H:%M")))
                            octopus_free_slots.append({"start": start, "end": end, "rate": 0})
                        continue

                    # Skip events with no rate info unless default is configured
                    if start and end and event_rate is not None:
                        # Save the saving slot?
                        try:
                            start_time = str2time(start)
                            end_time = str2time(end)
                            diff_time = start_time - self.now_utc
                            if abs(diff_time.days) <= 3:
                                self.log("Octopus: Joined Octopus saving session: {}-{} at rate {} p/kWh state {}".format(start_time.strftime("%a %d/%m %H:%M"), end_time.strftime("%H:%M"), saving_rate, state))

                                # Save the slot
                                octopus_saving_slot = {}
                                octopus_saving_slot["start"] = start
                                octopus_saving_slot["end"] = end
                                octopus_saving_slot["rate"] = saving_rate
                                octopus_saving_slot["state"] = state
                                # Kept so load_saving_slot() can price a TURN_UP (Power Up) the opposite way to a TURN_DOWN (#6470)
                                octopus_saving_slot["event_type"] = event.get("event_type", None)
                                octopus_saving_slots.append(octopus_saving_slot)
                        except (ValueError, TypeError):
                            # Format the raw values: start_time/end_time are bound inside the try above, so this handler can run with them unbound
                            self.log("Warn: Bad start time for joined Octopus saving session: {}-{} at rate {} p/kWh state {}".format(start, end, saving_rate, state))

                # In saving session that's not reported, assumed 30-minutes
                if state and not joined_events:
                    octopus_saving_slot = {}
                    octopus_saving_slot["start"] = None
                    octopus_saving_slot["end"] = None
                    octopus_saving_slot["rate"] = saving_rate
                    octopus_saving_slot["state"] = state
                    octopus_saving_slots.append(octopus_saving_slot)
                if state:
                    self.log("Octopus Saving session is active!")
        return octopus_free_slots, octopus_saving_slots

    def saving_sessions_configured(self):
        """
        True when octopus_saving_session is set to an entity: an Octopus Energy integration events entity the
        apps.yaml regular expression matched, or the binary sensor Octopus Direct sets. False when it is missing,
        empty or still an unmatched "re:" pattern (#2090).
        """
        if "octopus_saving_session" not in self.args:
            return False
        entity_id = self.get_arg("octopus_saving_session", indirect=False)
        return bool(entity_id) and isinstance(entity_id, str) and not entity_id.startswith("re:")

    def update_saving_session_baseline(self):
        """
        Record Predbat's own baseline history and calculate the baselines of upcoming saving sessions (#2090).

        Each run records the completed half hours of net import from the import_today/export_today
        history, the days of every announced Octopus session (joined or not) and when each Axle event
        was first seen, saves the record if it changed, then publishes the per-half-hour baseline of
        each upcoming session to predbat.octopus_event_baseline. Only runs when saving sessions are configured
        and octopus_saving_session points at an entity: the default apps.yaml sets it to a regular expression,
        which stays as its literal "re:" text when nothing matches (no Octopus integration, or its Power Down
        events entity not enabled), so those households keep no history and get no sensor.
        """
        if not self.saving_sessions_configured():
            return
        storage = self.components.get_component("storage") if self.components else None
        if self.saving_baseline is None:
            data = None
            if storage:
                try:
                    data = run_async(storage.load(SAVING_BASELINE_MODULE, SAVING_BASELINE_NAME))
                except Exception as e:
                    self.log("Warn: Octopus: Failed to load saving session baseline history: {}".format(e))
            self.saving_baseline = SavingBaseline(data)
            self.saving_baseline.logged_days = self.saving_baseline.history_days()
            if self.saving_baseline.logged_days:
                self.log("Octopus: Loaded saving session baseline history, {} days".format(self.saving_baseline.logged_days))
            else:
                self.log("Octopus: No saving session baseline history saved yet, building it from Home Assistant history")

        store = self.saving_baseline
        changed = store.record_net_from_cumulative(self.import_today, self.export_today, self.now_utc, self.local_tz, self.max_days_previous * 24 * 60) > 0
        # Log only when the history covers a different number of days (startup fill, then about once a day), not every run
        if store.history_days() != store.logged_days:
            store.logged_days = store.history_days()
            self.log("Octopus: Saving session baseline history now covers {} days".format(store.logged_days))
        changed |= store.record_session_events(self.octopus_saving_joined_events, self.local_tz, joined=True)
        changed |= store.record_session_events(self.octopus_saving_available_events, self.local_tz)
        changed |= store.record_axle_events(self.axle_sessions, self.now_utc, self.local_tz)
        changed |= store.prune(self.now_utc.astimezone(self.local_tz).date())
        if changed and storage:
            try:
                run_async(storage.save(SAVING_BASELINE_MODULE, SAVING_BASELINE_NAME, store.to_dict(), format="json"))
            except Exception as e:
                self.log("Warn: Octopus: Failed to save saving session baseline history: {}".format(e))

        self.saving_session_baselines = self.calculate_saving_session_baselines()
        self.publish_saving_session_baseline()

    def calculate_saving_session_baselines(self):
        """
        Return the baseline of each upcoming joined or available saving session.

        A list of dicts (start, end, joined, event_type, octopoints_per_kwh, baseline, days_used, day_type)
        for sessions that have not yet ended and start within three days, earliest first. baseline is the
        per-half-hour net import in kWh, or None when there are not enough eligible days yet.
        """
        sessions = []
        seen = set()
        for joined, events in ((True, self.octopus_saving_joined_events), (False, self.octopus_saving_available_events)):
            for event in events or []:
                start = event.get("start")
                end = event.get("end")
                if not start or not end or start in seen or event.get("event_type") == "WEEKEND_HAPPY_HOUR":
                    continue
                try:
                    start_time = str2time(start)
                    end_time = str2time(end)
                except (ValueError, TypeError):
                    continue
                if end_time <= self.now_utc or (start_time - self.now_utc) > timedelta(days=3):
                    continue
                seen.add(start)
                slots = max(1, int((end_time - start_time).total_seconds() // 1800))
                baseline, info = self.saving_baseline.baseline_for(start_time.astimezone(self.local_tz), slots)
                sessions.append(
                    {
                        "start": start,
                        "end": end,
                        "joined": joined,
                        # No type means a Power Down: the integration's saving-session entity lists only those
                        "event_type": event.get("event_type") or "TURN_DOWN",
                        "octopoints_per_kwh": event.get("octopoints_per_kwh"),
                        "baseline": baseline,
                        "days_used": info["days_used"],
                        "day_type": info["day_type"],
                    }
                )
        sessions.sort(key=lambda session: str2time(session["start"]))
        return sessions

    def value_saving_sessions(self, import_kwh_time, export_kwh_time):
        """
        Value each session in saving_session_baselines against a plan's predicted import and export running totals (#2090).

        Returns one dict per session: its rate in pence, the predicted net import per half hour (half hours already
        over use the net import Predbat recorded), whether each half hour beats the baseline, the expected reward
        (None without a baseline), the value the plan credits it with when the session is priced into the rates
        (plan_assumed_pence) and the difference between the two (correction_pence). plan_assumed_remaining_pence is the
        part of plan_assumed_pence still to come, which is all the plan's metric includes once a session is under way.
        """
        octopoints_per_penny = self.get_arg("octopus_saving_session_octopoints_per_penny", 8) or 8
        # The same fallback fetch_octopus_sessions() prices sessions with, so a session it leaves unpriced (no reported
        # rate and no octopus_saving_session_rate) is not valued here either. Octopus Direct folds its own default into
        # the session's octopoints, so it is unaffected.
        default_rate_pence = self.get_arg("octopus_saving_session_rate", 0.0)
        rewards = []
        for session in self.saving_session_baselines or []:
            try:
                start_time = str2time(session["start"])
                end_time = str2time(session["end"])
            except (ValueError, TypeError, KeyError):
                continue
            slots = max(1, int((end_time - start_time).total_seconds() // 1800))
            rate_pence = saving_session_rate(session.get("octopoints_per_kwh"), octopoints_per_penny, default_rate_pence)
            if rate_pence is None:
                continue
            predicted = predicted_session_net(import_kwh_time, export_kwh_time, start_time, slots, self.now_utc, self.import_today, self.export_today)
            # Half hours already over use the net import Predbat recorded for them
            for slot, value in enumerate(predicted):
                if value is None:
                    slot_local = (start_time + timedelta(minutes=30 * slot)).astimezone(self.local_tz)
                    recorded = self.saving_baseline.net.get(slot_local.date().isoformat())
                    index = slot_local.hour * 2 + slot_local.minute // 30
                    if recorded and recorded[index] is not None:
                        predicted[slot] = recorded[index]
            baseline = session.get("baseline")
            turn_up = session.get("event_type") == "TURN_UP"
            reward = expected_reward_pence(baseline, predicted, rate_pence, turn_up=turn_up) if baseline else None
            # The plan's metric only covers from now on, so its credit for a session under way is only for what is still to come,
            # and only in the minutes whose rate still carries the session's (a rate override replaces it)
            assumed_remaining = session_credit_pence(
                import_kwh_time,
                export_kwh_time,
                start_time,
                slots,
                self.now_utc,
                rate_pence,
                import_share=lambda when, minutes: self.saving_rate_share(when, minutes),
                export_share=lambda when, minutes: self.saving_rate_share(when, minutes, export=True),
            )
            # The whole session: the half hours already over at the session rate on every kWh, as before, plus what is to come
            assumed_past = assumed_session_value_pence(predicted, rate_pence) - assumed_session_value_pence(predicted_session_net(import_kwh_time, export_kwh_time, start_time, slots, self.now_utc), rate_pence)
            assumed = assumed_past + assumed_remaining
            if turn_up:
                # A Power Up's rate is taken off the plan's rates (#6470), so the plan credits it for net import
                assumed = -assumed
                assumed_remaining = -assumed_remaining
            beats = None
            if baseline:
                beats = [None if base is None or actual is None else ((actual > base) if turn_up else (actual < base)) for base, actual in zip(baseline, predicted)]
            rewards.append(
                {
                    "start": session["start"],
                    "end": session["end"],
                    "joined": session.get("joined", False),
                    "rate_pence": rate_pence,
                    "baseline": baseline,
                    "predicted_net": predicted,
                    "beats_baseline": beats,
                    "expected_reward_pence": reward,
                    "expected_octopoints": None if reward is None else int(reward * octopoints_per_penny),
                    "plan_assumed_pence": assumed,
                    "plan_assumed_remaining_pence": assumed_remaining,
                    "correction_pence": None if reward is None else reward - assumed,
                }
            )
        return rewards

    def update_saving_session_reward(self):
        """
        Value each upcoming saving session from the plan just made, against its baseline (#2090).

        For every session in saving_session_baselines, works out the plan's net import for each half hour,
        the reward Octopus would pay (only the kWh beyond the baseline, per half hour, rounded to whole
        pence) and what Predbat's plan currently credits it with (the session rate on every kWh of net
        export, with no baseline); the difference is the
        correction to the plan's cost. The results are added to each session in predbat.octopus_event_baseline.
        Informational only: choose_saving_session_plan() is what acts on them.
        """
        if "octopus_saving_session" not in self.args or self.saving_baseline is None:
            return
        rewards = self.value_saving_sessions(self.import_kwh_time_best, self.export_kwh_time_best)
        for reward in rewards:
            # A session the plan was made without (choose_saving_session_plan()) is credited with nothing
            if self.saving_session_unpriced(reward["start"]):
                reward["plan_assumed_pence"] = 0
                reward["correction_pence"] = reward["expected_reward_pence"]
        self.saving_session_rewards = rewards
        # One sensor for saving sessions: add the reward fields to each session's baseline entry and republish
        by_start = {reward["start"]: reward for reward in rewards}
        for session in self.saving_session_baselines or []:
            reward = by_start.get(session["start"])
            if reward:
                for key in ("rate_pence", "predicted_net", "beats_baseline", "expected_reward_pence", "expected_octopoints", "plan_assumed_pence", "correction_pence"):
                    session[key] = reward[key]
        self.publish_saving_session_baseline()

    def publish_saving_session_baseline(self):
        """
        Publish predbat.octopus_event_baseline, Predbat's one saving session (Octopus event) sensor.

        The state is the next session's total baseline (kWh net import). The events attribute lists every
        upcoming session with its per-half-hour baseline and, once a plan has been made, the plan's predicted
        net import and the expected reward; next_expected_reward_pence is the next joined session's reward, and
        next_event_expected_reward_pence the next session's whether or not it is joined (next_event_joined says which),
        so a dashboard doesn't have to search the events list.
        """
        sessions = self.saving_session_baselines or []
        next_reward = None
        for session in sessions:
            if session.get("joined"):
                next_reward = session.get("expected_reward_pence")
                break
        # Sessions are sorted earliest first, so the first is the next one (possibly already under way)
        next_event = sessions[0] if sessions else {}
        # Home Assistant rejects a null state (the entity is never created), so publish "unknown" until there is a baseline
        state = "unknown"
        if sessions and sessions[0]["baseline"] is not None:
            state = round(sum(sessions[0]["baseline"]), 3)
        self.dashboard_item(
            self.prefix + ".octopus_event_baseline",
            state=state,
            attributes={
                "friendly_name": "Predbat Octopus event baseline",
                "unit_of_measurement": "kWh",
                "icon": "mdi:transmission-tower-export",
                "history_days": self.saving_baseline.history_days() if self.saving_baseline else 0,
                "next_expected_reward_pence": next_reward,
                "next_event_expected_reward_pence": next_event.get("expected_reward_pence"),
                "next_event_joined": next_event.get("joined"),
                # Published with their units in the names; the in-memory sessions keep the short ones
                "events": [{SAVING_SESSION_PUBLISHED_NAMES.get(key, key): value for key, value in session.items()} for session in sessions],
                # Only meaningful once choose_saving_session_plan() has compared the two plans; otherwise unset
                "plan_with_event": None if self.saving_plan_comparison is None else not self.saving_plan_unpriced,
                "plan_comparison": self.saving_plan_comparison,
            },
        )

    def saving_display_rates(self, import_kwh_time, export_kwh_time):
        """
        The import and export rates Predbat publishes, with each joined saving session valued at its real reward (#2090).

        The planner prices a joined session at its full rate on every kWh, which is the right incentive for
        the kWh beyond the baseline but credits the session with export Octopus doesn't pay for. Everything
        Predbat publishes - the plan, its costs, the rate sensors and cost today - uses these rates instead:
        in each half hour of a session with a baseline, the full rate the planner added (none for a session
        planned without it) is replaced by the reward Octopus would pay for that half hour divided by its net
        export, or nothing when it doesn't beat the baseline. A half hour already over uses the net import
        Predbat recorded, so cost today shows the reward actually earned; the rest use the plan's prediction
        (import_kwh_time/export_kwh_time). Returns (rate_import, rate_export), or (None, None) when there is
        nothing to adjust or octopus_event_baseline is off.
        """
        if not self.get_arg("octopus_event_baseline", False) or self.saving_baseline is None or "octopus_saving_session" not in self.args:
            return None, None
        if not self.rate_import or not self.octopus_saving_slots:
            return None, None
        horizon_end = self.now_utc + timedelta(minutes=self.forecast_minutes)
        rate_import = None
        rate_export = None
        for slot in self.octopus_saving_slots:
            try:
                start_time = str2time(slot["start"])
                end_time = str2time(slot["end"])
                rate = float(slot.get("rate") or 0.0)
            except (ValueError, TypeError, KeyError):
                continue
            # Today's sessions (for cost today) and those in the plan
            if end_time <= self.midnight_utc or start_time >= horizon_end or rate <= 0:
                continue
            slots = max(1, int((end_time - start_time).total_seconds() // 1800))
            baseline, _ = self.saving_baseline.baseline_for(start_time.astimezone(self.local_tz).replace(tzinfo=None), slots)
            if not baseline:
                continue
            turn_up = slot.get("event_type") == "TURN_UP"
            predicted = predicted_session_net(import_kwh_time, export_kwh_time, start_time, slots, self.now_utc, self.import_today, self.export_today)
            applied = 0.0 if self.saving_session_unpriced(slot["start"]) else (-rate if turn_up else rate)
            # baseline_for() stops at midnight, so a session running past it has baselines for its first part only;
            # the half hours after midnight keep the planner's rate, as value_saving_sessions() leaves them out too
            for index in range(min(slots, len(baseline))):
                slot_start = start_time + timedelta(minutes=30 * index)
                net = predicted[index]
                if net is None:
                    slot_local = slot_start.astimezone(self.local_tz)
                    recorded = self.saving_baseline.net.get(slot_local.date().isoformat())
                    position = slot_local.hour * 2 + slot_local.minute // 30
                    net = recorded[position] if recorded and recorded[position] is not None else None
                base = baseline[index]
                if net is None or base is None:
                    continue
                reward = rate * max(0.0, (net - base) if turn_up else (base - net))
                # The rate that makes the plan's cost for this half hour come out at its real reward: rate x net = -reward
                adjusted = -reward / net if abs(net) >= 0.01 else 0.0
                if rate_import is None:
                    rate_import, rate_export = dict(self.rate_import), dict(self.rate_export)
                first = int((slot_start - self.midnight_utc).total_seconds() // 60)
                for minute in range(first, first + 30):
                    # A minute a rate override or manual rate replaced has no session rate in it, so it keeps the user's rate
                    if minute in rate_import and not self.saving_rate_overridden(minute):
                        rate_import[minute] = rate_import[minute] - applied + adjusted
                    if minute in rate_export and self.rate_export_max > 0 and not self.saving_rate_overridden(minute, export=True):
                        rate_export[minute] = rate_export[minute] - applied + adjusted
        return rate_import, rate_export

    def saving_display_begin(self):
        """
        Switch the rates to saving_display_rates() for the runs that publish the plan (calculate_plan()), keeping
        the planner's own rates to put back with saving_display_end(). The plan's energy flows don't depend on
        its rates, so they are predicted once with the planner's rates to work out the display rates.
        """
        self.rate_import_display = None
        self.rate_export_display = None
        if self.saving_display_saved is not None:
            return
        if not self.get_arg("octopus_event_baseline", False) or self.saving_baseline is None:
            return
        # Which events are priced in changed after this cycle's rates were built, so the rates don't match it until the next
        # fetch: publish the planner's rates this once rather than adjust them for events they don't price as assumed
        if self.saving_plan_force_replan:
            return
        # Without an event saving_display_rates() has nothing to adjust, so skip the prediction it would be given
        if not self.rate_import or not self.octopus_saving_slots:
            return
        self.run_prediction(self.charge_limit_best, self.charge_window_best, self.export_window_best, self.export_limits_best, False, end_record=self.end_record, save="saving")
        rate_import, rate_export = self.saving_display_rates(self.import_kwh_time_saving, self.export_kwh_time_saving)
        if rate_import is None:
            return
        self.saving_display_saved = (self.rate_import, self.rate_export, self.prediction.rate_import, self.prediction.rate_export)
        self.rate_import_display, self.rate_export_display = rate_import, rate_export
        self.rate_import, self.rate_export = rate_import, rate_export
        self.prediction.rate_import, self.prediction.rate_export = rate_import, rate_export

    def saving_display_end(self):
        """Put back the planner's own rates after saving_display_begin(); safe to call when nothing was switched."""
        if self.saving_display_saved is None:
            return
        self.rate_import, self.rate_export, self.prediction.rate_import, self.prediction.rate_export = self.saving_display_saved
        self.saving_display_saved = None

    def saving_session_unpriced(self, start):
        """True when the plan is made without the session that starts at start priced into the rates (#2090)."""
        if not self.saving_plan_unpriced or not start:
            return False
        try:
            return str2time(start) in self.saving_plan_unpriced
        except (ValueError, TypeError):
            return False

    def saving_slots_priced(self):
        """The saving session slots to price into the rates: all of them, less any choose_saving_session_plan() found better planned without (#2090)."""
        if not self.saving_plan_unpriced:
            return self.octopus_saving_slots
        return [slot for slot in self.octopus_saving_slots if not self.saving_session_unpriced(slot.get("start"))]

    def saving_slots_unpriced(self):
        """The saving session slots the plan is made without pricing in (#2090): the ones saving_slots_priced() leaves out."""
        if not self.saving_plan_unpriced:
            return []
        return [slot for slot in self.octopus_saving_slots if self.saving_session_unpriced(slot.get("start"))]

    def set_saving_plan_unpriced(self, unpriced, reason=None):
        """Change which sessions the plan leaves unpriced; a change makes the next cycle fetch its rates again and replan."""
        unpriced = set(unpriced)
        if unpriced == self.saving_plan_unpriced:
            return
        if reason:
            self.log("Octopus: Saving session plan: {}".format(reason))
        self.saving_plan_unpriced = unpriced
        self.saving_plan_force_replan = True

    def saving_plan_true_cost(self, priced, candidates):
        """
        What the plan in force really costs once its candidate saving sessions are valued against their baselines (#2090).

        The plan's metric, plus what the rates credited the candidate sessions with from now on when they were priced in
        (Octopus pays nothing for net import above the baseline), less the reward Octopus would pay on the plan's
        predicted net import. Returns (cost in pence, the session values), or (None, None) when a candidate has no reward.

        The metric blends the nominal, PV10 and PV90 scenarios (compute_metric()), each with the session credit priced into
        its own rates, so the credit added back is the same blend of each scenario's credit. The reward is the nominal one.
        """
        metric = self.run_prediction_metric(self.charge_limit_best, self.charge_window_best, self.export_window_best, self.export_limits_best, end_record=self.end_record)[0]
        # The same weights the metric was blended with; run_prediction_metric() simulates PV90 only when it is weighted
        weight_nominal, weight10, weight90 = self.pv_scenario_weights(self.pv_metric90_weight > 0)
        scenario_credits = []
        if priced:
            # The other scenarios first, so the nominal run below is the last and leaves its state behind, as in run_prediction_metric()
            for scenario, weight in ((PV_SCENARIO_PV10, weight10), (PV_SCENARIO_PV90, weight90)):
                if weight <= 0:
                    continue
                self.run_prediction(self.charge_limit_best, self.charge_window_best, self.export_window_best, self.export_limits_best, scenario, end_record=self.end_record, save="saving")
                credits = {value["start"]: value.get("plan_assumed_remaining_pence", value["plan_assumed_pence"]) for value in self.value_saving_sessions(self.import_kwh_time_saving, self.export_kwh_time_saving)}
                scenario_credits.append((weight, credits))
        self.run_prediction(self.charge_limit_best, self.charge_window_best, self.export_window_best, self.export_limits_best, False, end_record=self.end_record, save="saving")
        values = [value for value in self.value_saving_sessions(self.import_kwh_time_saving, self.export_kwh_time_saving) if str2time(value["start"]) in candidates]
        cost = metric
        for value in values:
            if value["expected_reward_pence"] is None:
                return None, None
            cost -= value["expected_reward_pence"]
            if priced:
                # Only what the metric still includes: credit for half hours (or minutes) already over is not in it
                credit = value.get("plan_assumed_remaining_pence", value["plan_assumed_pence"])
                blended = weight_nominal * credit
                for weight, credits in scenario_credits:
                    blended += weight * credits.get(value["start"], credit)
                cost += blended
        return cost, values

    def saving_rate_overridden(self, minute, export=False):
        """True when a rate override or manual rate replaced the rate at minute (from midnight_utc), so a saving session's rate is not in it (#2090)."""
        tags = self.rate_export_replicated if export else self.rate_import_replicated
        return (tags or {}).get(minute) in SAVING_RATE_REPLACED_TAGS

    def saving_rate_share(self, when_utc, minutes, export=False):
        """The fraction of the minutes from when_utc whose rate carries a priced-in saving session's, as load_saving_slot() adds it (#2090)."""
        if export and self.rate_export_max <= 0:
            # load_saving_slot() leaves the export rates alone without an export tariff
            return 0.0
        first = int((when_utc - self.midnight_utc).total_seconds() // 60)
        carried = sum(1 for minute in range(first, first + minutes) if not self.saving_rate_overridden(minute, export))
        return carried / minutes if minutes > 0 else 1.0

    def saving_rate_deltas(self, candidates):
        """The amount each candidate session adds to the import and export rates, by minute, as load_saving_slot() prices it."""
        slots = [slot for slot in self.octopus_saving_slots if slot.get("start") and str2time(slot["start"]) in candidates]
        delta_import = {minute: 0.0 for minute in self.rate_import}
        delta_export = {minute: 0.0 for minute in self.rate_export}
        load_scaling_dynamic = self.load_scaling_dynamic
        self.load_scaling_dynamic = dict(load_scaling_dynamic)
        try:
            self.load_saving_slot(slots, delta_import, export=False, rate_replicate={})
            if self.rate_export_max > 0:
                self.load_saving_slot(slots, delta_export, export=True, rate_replicate={})
        finally:
            self.load_scaling_dynamic = load_scaling_dynamic
        # A minute a rate override or manual rate replaced has no session rate in it either way, as fetch replaces it again
        for minute in delta_import:
            if delta_import[minute] and self.saving_rate_overridden(minute):
                delta_import[minute] = 0.0
        for minute in delta_export:
            if delta_export[minute] and self.saving_rate_overridden(minute, export=True):
                delta_export[minute] = 0.0
        return delta_import, delta_export

    def run_saving_plan_alternative(self, priced_now, candidates):
        """
        Make the other plan - with the candidate sessions priced in if the plan in force is without them, or without them
        if it has them - and return its true cost and session values (saving_plan_true_cost()). Nothing is published,
        and the plan in force, its rates and every other piece of plan state are put back afterwards, as Compare does.
        """
        from compare import COMPARE_RESTORED_STATE, COMPARE_RESTORED_COPIES

        names = set(COMPARE_RESTORED_STATE) | set(SAVING_PLAN_EXTRA_STATE)
        saved = {name: getattr(self, name) for name in names if hasattr(self, name)}
        copies = set(COMPARE_RESTORED_COPIES) | {"charge_window_best", "charge_limit_best", "export_window_best", "export_limits_best"}
        saved.update({name: copy.deepcopy(getattr(self, name)) for name in copies if hasattr(self, name)})
        try:
            delta_import, delta_export = self.saving_rate_deltas(candidates)
            sign = -1 if priced_now else 1
            self.rate_import = {minute: rate + sign * delta_import.get(minute, 0.0) for minute, rate in self.rate_import.items()}
            self.rate_export = {minute: rate + sign * delta_export.get(minute, 0.0) for minute, rate in self.rate_export.items()}
            self.calculate_plan(recompute=True, debug_mode=False, publish=False)
            return self.saving_plan_true_cost(not priced_now, candidates)
        finally:
            for name, value in saved.items():
                setattr(self, name, value)

    @staticmethod
    def saving_session_nets_match(values_a, values_b):
        """
        True when two plans' session values (value_saving_sessions()) predict the same net import, to within
        SAVING_PLAN_NET_TOLERANCE_KWH, in every half hour of every session (#2090). A half hour either plan has no
        prediction for, or a session only one plan has, counts as different.
        """
        nets_a = {value["start"]: value.get("predicted_net") for value in values_a or []}
        nets_b = {value["start"]: value.get("predicted_net") for value in values_b or []}
        if not nets_a or set(nets_a) != set(nets_b):
            return False
        for start, net_a in nets_a.items():
            net_b = nets_b[start]
            if not net_a or not net_b or len(net_a) != len(net_b):
                return False
            for kwh_a, kwh_b in zip(net_a, net_b):
                if kwh_a is None or kwh_b is None or abs(kwh_a - kwh_b) > SAVING_PLAN_NET_TOLERANCE_KWH:
                    return False
        return True

    def choose_saving_session_plan(self, recomputed=True):
        """
        Plan joined saving sessions against their baselines (#2090), when octopus_event_baseline is on.

        Predbat normally prices a joined session into the rates, which credits every kWh the plan cuts, even
        those above the baseline that Octopus pays nothing for. So when every joined session in the plan has a
        baseline, the plan is also made without them priced in, and each plan is costed with the reward Octopus
        would actually pay on its predicted net import. The cheaper one is used from the next cycle on, by
        changing which sessions fetch prices in; a switch needs metric_min_improvement_plan in its favour, and the
        plans must differ in their predicted net import in the sessions (otherwise the gap is optimiser noise). The
        second plan is made at most every SAVING_PLAN_REEVALUATE_MINUTES, or when the sessions change, and only
        in a cycle whose plan was itself just optimised (recomputed): a plan kept from an earlier cycle can be
        stale, and comparing it with a freshly optimised one would favour whichever plan was made second.
        """
        enabled = self.get_arg("octopus_event_baseline", False)
        if not enabled or "octopus_saving_session" not in self.args or self.saving_baseline is None:
            self.set_saving_plan_unpriced(set(), "planning saving sessions against the baseline is off, pricing them in")
            self.saving_plan_comparison = None
            return
        horizon_end = self.now_utc + timedelta(minutes=self.forecast_minutes)
        candidates = set()
        for session in self.saving_session_baselines or []:
            if not session.get("joined"):
                continue
            try:
                start = str2time(session["start"])
            except (ValueError, TypeError, KeyError):
                continue
            if start >= horizon_end:
                continue
            if not session.get("baseline"):
                # A session in the plan with no baseline can't be valued, so the plan stays as Predbat normally makes it
                candidates = set()
                break
            candidates.add(start)
        if not candidates:
            self.set_saving_plan_unpriced(set(), "no joined saving session with a baseline in the plan, pricing them in")
            self.saving_plan_comparison = None
            return
        # The plan in force prices either every candidate in or none of them; the comparison below relies on that
        unpriced = self.saving_plan_unpriced & candidates
        if unpriced and unpriced != candidates:
            # A session joined while another was planned without its rate, so the rates in force mix the two. Price them
            # all in, and compare once a fresh plan has been made with those rates
            self.set_saving_plan_unpriced(set(), "a newly joined session mixes priced and unpriced sessions, pricing them all in to compare afresh")
            self.saving_plan_key = None
            return
        if unpriced != self.saving_plan_unpriced:
            # Forget sessions no longer in the plan
            self.set_saving_plan_unpriced(unpriced)
        key = tuple(sorted(candidates))
        if self.saving_plan_key == key and self.saving_plan_evaluated and (self.now_utc - self.saving_plan_evaluated) < timedelta(minutes=SAVING_PLAN_REEVALUATE_MINUTES):
            return
        if not recomputed:
            # Wait for a cycle that optimises the plan afresh, so both plans compared are equally up to date
            return
        if self.saving_plan_force_replan:
            # Which events are priced in changed after this cycle's rates were built (here or earlier in the cycle), so the
            # plan in force doesn't match it; compare once the next fetch has built the rates for it and replanned
            return
        priced_now = not (self.saving_plan_unpriced & candidates)
        cost_now, values_now = self.saving_plan_true_cost(priced_now, candidates)
        if cost_now is None:
            return
        cost_alt, values_alt = self.run_saving_plan_alternative(priced_now, candidates)
        if cost_alt is None:
            return
        self.saving_plan_key = key
        self.saving_plan_evaluated = self.now_utc
        cost_priced, cost_unpriced = (cost_now, cost_alt) if priced_now else (cost_alt, cost_now)
        values_priced, values_unpriced = (values_now, values_alt) if priced_now else (values_alt, values_now)
        margin = max(self.metric_min_improvement_plan, 0)
        same_net = self.saving_session_nets_match(values_priced, values_unpriced)
        if same_net:
            # Pricing the sessions in made no difference to what the plans do in them, so a gap in cost comes from the
            # optimiser settling differently elsewhere in the plan, and switching would only churn the plan
            self.log(
                "Octopus: Saving session plan: keeping the plan {} the session priced in, both plans predict the same net import in the sessions (priced {}p, without {}p)".format("with" if priced_now else "without", dp2(cost_priced), dp2(cost_unpriced))
            )
        elif priced_now and cost_unpriced < cost_priced - margin:
            self.set_saving_plan_unpriced(candidates, "planning without the session priced in is cheaper against the baseline ({}p v {}p), replanning without it".format(dp2(cost_unpriced), dp2(cost_priced)))
        elif not priced_now and cost_priced < cost_unpriced - margin:
            self.set_saving_plan_unpriced(set(), "planning with the session priced in is cheaper against the baseline ({}p v {}p), replanning with it".format(dp2(cost_priced), dp2(cost_unpriced)))
        else:
            self.log("Octopus: Saving session plan: keeping the plan {} the session priced in (priced {}p, without {}p)".format("with" if priced_now else "without", dp2(cost_priced), dp2(cost_unpriced)))
        self.saving_plan_comparison = {
            "evaluated": self.now_utc.isoformat(),
            "priced_cost_pence": dp2(cost_priced),
            "unpriced_cost_pence": dp2(cost_unpriced),
            "priced_reward_pence": sum(value["expected_reward_pence"] for value in values_priced),
            "unpriced_reward_pence": sum(value["expected_reward_pence"] for value in values_unpriced),
            "same_event_net": same_net,
        }
        self.publish_saving_session_baseline()


class MockBase(SharedMockBase):  # pragma: no cover
    """Mock base for the Octopus command-line harness, with its own cache directory."""

    def __init__(self):
        """Initialise the shared mock with the Octopus cache root."""
        super().__init__(config_root="./temp_octopus")


async def test_fetch_tariffs(product_code, tariff_code):  # pragma: no cover
    """
    Fetch real tariff rates from the Octopus API and print a 5-day rate schedule.

    Calls fetch_tariffs with the given product/tariff codes, then extracts the rates
    attribute from the dashboard item (rates_stamp format) and prints all entries
    covering 5 days starting 2 days before today.
    """
    print(f"\nFetching tariff rates for product={product_code} tariff={tariff_code}")

    class QuietMockBase(MockBase):
        """MockBase variant that silently stores dashboard items without printing them."""

        def dashboard_item(self, entity_id, state=None, attributes=None, app=None):
            self.set_state_wrapper(entity_id, state, attributes)

    mock_base = QuietMockBase()

    # Ensure temp cache dir exists
    os.makedirs(mock_base.config_root, exist_ok=True)

    octopus_api = OctopusAPI(mock_base, key="", account_id="test", automatic=False)
    octopus_api.tariffs = {"import": {"productCode": product_code, "tariffCode": tariff_code}}

    await octopus_api.fetch_tariffs(octopus_api.tariffs)

    # Extract the rates_stamp from the captured dashboard item
    entity_id = octopus_api.get_entity_name("sensor", "import_rates")
    entity = mock_base.entities.get(entity_id, {})
    rates_stamp = entity.get("attributes", {}).get("rates", [])

    if not rates_stamp:
        print("No rate data returned — check product/tariff codes are valid.")
        return

    # Determine 5-day window: 2 days back from today to 3 days ahead
    today_midnight = mock_base.midnight_utc
    window_start = today_midnight - timedelta(days=2)
    window_end = today_midnight + timedelta(days=3)

    print(f"\nUnit rates from {window_start.strftime('%Y-%m-%d')} to {window_end.strftime('%Y-%m-%d')}:")
    print(f"{'Start':<32}  {'End':<32}  {'p/kWh':>8}")
    print("-" * 76)

    # Collect entries within the 5-day window
    window_entries = []
    for entry in rates_stamp:
        try:
            start_dt = strptime_aware(entry["start"], TIME_FORMAT)
        except (ValueError, KeyError):
            continue
        if start_dt >= window_start and start_dt < window_end:
            window_entries.append(entry)

    if not window_entries:
        print("(No entries in 5-day window — printing all available rates instead)")
        window_entries = rates_stamp

    # Merge consecutive entries with the same rate into contiguous blocks.
    # This turns dozens of 30-min same-rate slots (e.g. day/night tariffs) into
    # clean "23:30 -> 05:30 = 8.5p" lines instead of 12 identical 30-min rows.
    merged = []
    for entry in window_entries:
        rate_pence = round(entry["value_inc_vat"] * 100, 4)
        if merged and abs(merged[-1]["rate"] - rate_pence) < 0.0001:
            merged[-1]["end"] = entry["end"]
        else:
            merged.append({"start": entry["start"], "end": entry["end"], "rate": rate_pence})

    for entry in merged:
        print(f"{entry['start']:<32}  {entry['end']:<32}  {entry['rate']:>7.4f}p")

    print(f"\n{len(merged)} rate slot(s) shown.")


async def test_octopus_api(api_key, account_id):  # pragma: no cover
    """
    Test the Octopus API
    """

    print(f"Testing Octopus API with account: {account_id}")

    # Create a mock base object
    mock_base = MockBase()

    # Create OctopusAPI instanceFoxAPI(mock_base, **arg_dict)
    arg_dict = {
        "key": api_key,
        "account_id": account_id,
        "automatic": True,
    }
    octopus_api = OctopusAPI(mock_base, **arg_dict)
    await octopus_api.run(0, True)

    # Fetch data
    planned_dispatches = {}
    completed_dispatches = {}
    vehicles = {}
    for dev_id in octopus_api.get_intelligent_devices():
        planned_dispatches[dev_id] = octopus_api.get_intelligent_planned_dispatches(dev_id)
        completed_dispatches[dev_id] = octopus_api.get_intelligent_completed_dispatches(dev_id)
        vehicles[dev_id] = octopus_api.get_intelligent_vehicle(dev_id)
    available_events, joined_events = octopus_api.get_saving_session_data()

    print("Planned dispatches: {}".format(planned_dispatches))
    print("Completed dispatches: {}".format(completed_dispatches))
    print("Vehicles: {}".format(vehicles))
    print("Saving session available {}".format(available_events))
    print("Saving session joined {}".format(joined_events))

    # Test joining a saving session event
    octopus_api.join_saving_session_event("EVENT_26_270326")
    await octopus_api.run(1, False)
    await octopus_api.final()

    print("Test completed")


# Query for per-half-hour consumption plus the cost Octopus itself attributes to each slot.
# Deriving rate = cost / consumption for every slot reveals the meter's real switching times,
# which the day-unit-rates/night-unit-rates endpoints do not publish.
MEASUREMENTS_QUERY = """query {{
  account(accountNumber: "{account_id}") {{
    properties {{
      measurements(
        first: {first}
        utilityFilters: [{{electricityFilters: {{readingFrequencyType: {frequency}, marketSupplyPointId: "{mpan}"}}}}]
        startAt: "{start_at}"
        endAt: "{end_at}"
        timezone: "Europe/London"
      ) {{
        edges {{
          node {{
            value
            unit
            ... on IntervalMeasurementType {{
              startAt
              endAt
            }}
            metaData {{
              statistics {{
                type
                label
                description
                value
                costInclTax {{ estimatedAmount costCurrency }}
                costExclTax {{ estimatedAmount costCurrency }}
              }}
            }}
          }}
        }}
      }}
    }}
  }}
}}"""


def _slot_cost_incl_tax(node):  # pragma: no cover
    """
    Pull the inc-VAT consumption cost out of a measurements node, in pence.

    Skips standing-charge statistics, which are a flat daily amount landed on one slot and
    would otherwise swamp that slot's derived unit rate.
    """
    meta = node.get("metaData") or {}
    stats = meta.get("statistics") or []
    total = None
    for stat in stats:
        label = "{} {} {}".format(stat.get("type") or "", stat.get("label") or "", stat.get("description") or "").lower()
        if "standing" in label:
            continue
        cost = stat.get("costInclTax") or {}
        amount = cost.get("estimatedAmount", None)
        if amount is None:
            continue
        try:
            total = (total or 0.0) + float(amount)
        except (TypeError, ValueError):
            continue
    return total


def _parse_agreement_time(stamp):  # pragma: no cover
    """
    Parse an agreement validFrom/validTo stamp, returning None when it is absent or unparseable.
    """
    if not stamp:
        return None
    try:
        return datetime.fromisoformat(stamp.replace("Z", "+00:00"))
    except (TypeError, ValueError):
        return None


def _active_tariff_code(meter_point, now):  # pragma: no cover
    """
    Return the tariff code of the agreement covering `now`, rather than the one left open-ended.

    A fixed-term product carries a future validTo, so selecting on `validTo is None` finds nothing.
    """
    for agr in meter_point.get("agreements", []) or []:
        valid_from = _parse_agreement_time(agr.get("validFrom", None))
        valid_to = _parse_agreement_time(agr.get("validTo", None))
        if valid_from is not None and valid_from > now:
            continue
        if valid_to is not None and valid_to <= now:
            continue
        code = (agr.get("tariff", {}) or {}).get("tariffCode", None)
        if code:
            return code
    return None


def _import_meter_details(account, at_time=None):  # pragma: no cover
    """
    Pick the import MPAN, meter serial and currently-active tariff code out of account data.

    An account with an export meter point has two of everything, so the export side is skipped by
    both its smartExportElectricityMeter marker and its OUTGOING tariff code. Pass at_time to get
    the tariff that was active then, which matters when analysing a historic window.
    """
    now = at_time or datetime.now(timezone.utc)
    fallback = (None, None, None)
    for agreement in account.get("electricityAgreements", []) or []:
        meter_point = agreement.get("meterPoint", {}) or {}
        mpan = meter_point.get("mpan", None)
        tariff_code = _active_tariff_code(meter_point, now)
        for meter in meter_point.get("meters", []) or []:
            serial = meter.get("serialNumber", None)
            is_export = bool(meter.get("smartExportElectricityMeter", None)) or "OUTGOING" in (tariff_code or "")
            if is_export:
                if fallback == (None, None, None):
                    fallback = (mpan, serial, tariff_code)
                continue
            return mpan, serial, tariff_code
    return fallback


def _cheapest_tou_label(dominant, medians):  # pragma: no cover
    """
    Pick which TOU bucket is the cheap one, by comparing each bucket's median derived rate.

    Returns None when there are not at least two buckets to choose between, leaving the caller to
    fall back to a plain rate threshold.
    """
    labels = set(dominant.values())
    if len(labels) < 2:
        return None
    by_label = {}
    for slot, label in dominant.items():
        if slot in medians:
            by_label.setdefault(label, []).append(medians[slot])
    if len(by_label) < 2:
        # Nothing to compare on price, so fall back to the conventional naming.
        for label in labels:
            if "NIGHT" in label.upper() or "OFF_PEAK" in label.upper():
                return label
        return None
    return min(by_label, key=lambda label: sorted(by_label[label])[len(by_label[label]) // 2])


def _print_slot_table(medians, dominant, cheap_slots, days):  # pragma: no cover
    """
    Print each half-hour of the day with its derived rate, its TOU bucket and whether it bills cheap.
    """
    print("Rate and TOU bucket by half-hour (median across {} days, inc VAT):".format(days))
    print("{:<8} {:>10}  {:<12} {}".format("Time", "p/kWh", "bucket", "band"))
    for hour in range(24):
        for minute in (0, 30):
            slot = (hour, minute)
            label = "{:02d}:{:02d}".format(hour, minute)
            rate = "{:>10.4f}".format(medians[slot]) if slot in medians else "{:>10}".format("-")
            bucket = dominant.get(slot, "-")
            band = "CHEAP" if slot in cheap_slots else ("day" if slot in dominant or slot in medians else "(no data)")
            print("{:<8} {}  {:<12} {}".format(label, rate, bucket, band))


def _merge_windows(slots):  # pragma: no cover
    """
    Collapse a set of (hour, minute) slots into contiguous windows, in minutes from midnight.
    """
    windows = []
    for hour, minute in sorted(slots):
        start_minutes = hour * 60 + minute
        if windows and windows[-1][1] == start_minutes:
            windows[-1][1] = start_minutes + 30
        else:
            windows.append([start_minutes, start_minutes + 30])
    return windows


def _scale_to_pence(raw_by_slot):  # pragma: no cover
    """
    Convert raw cost/consumption ratios to pence per kWh, deciding the unit once for the whole set.

    Choosing per slot would let the same tariff land in different units depending on how much was
    used in that half hour, so a single dataset-wide decision is made from the median ratio: a
    genuine p/kWh unit rate is of order 1-100, so a median below 1 means the amounts are pounds.
    """
    ratios = sorted(ratio for values in raw_by_slot.values() for ratio in values)
    typical = ratios[len(ratios) // 2]
    scale = 100.0 if typical < 1.0 else 1.0
    return {slot: [ratio * scale for ratio in values] for slot, values in raw_by_slot.items()}, scale


async def _graphql_post(octopus_api, query, context):  # pragma: no cover
    """
    Send one GraphQL request and return (data, errors) without the retry loop.

    A schema error is a 400 that will never succeed on retry, so the diagnostic reads the error
    body directly instead of hammering the endpoint five times for the same rejection.
    """
    token = await octopus_api.async_refresh_token()
    if token is None:
        return None, [{"message": "token refresh failed"}]
    client = await octopus_api.api.async_create_client_session()
    url = "{}/v1/graphql/".format(octopus_api.api.base_url)
    headers = {"Authorization": "JWT {}".format(octopus_api.graphql_token), integration_context_header: context}
    async with client.post(url, json={"query": query}, headers=headers) as response:
        body = await response.text()
        try:
            parsed = json.loads(body)
        except json.JSONDecodeError:
            return None, [{"message": "non-JSON response {}: {}".format(response.status, body[:300])}]
    return parsed.get("data", None), parsed.get("errors", None)


async def _discover_reading_frequency(octopus_api):  # pragma: no cover
    """
    Introspect the ReadingFrequencyType enum and return its half-hourly member.

    The enum member name has changed across Kraken versions, so it is read from the live schema
    rather than hard-coded.
    """
    query = '{ __type(name: "ReadingFrequencyType") { enumValues { name } } }'
    data, errors = await _graphql_post(octopus_api, query, "night-window-introspect")
    if errors or not data:
        print("Introspection of ReadingFrequencyType failed: {}".format(errors))
        return None
    values = [value["name"] for value in ((data.get("__type", {}) or {}).get("enumValues", []) or [])]
    print("ReadingFrequencyType accepts: {}".format(values))
    # Kraken has spelled the half-hourly member several ways across versions, so try the known
    # names in preference order before falling back to any member that reads as a 30-minute one.
    for preferred in ["HALF_HOURLY", "HALF_HOUR", "THIRTY_MIN_INTERVAL", "THIRTY_MINUTE_INTERVAL"]:
        if preferred in values:
            return preferred
    for value in values:
        if "HALF" in value.upper() or "THIRTY_MIN" in value.upper():
            return value
    return None


async def _describe_measurement_types(octopus_api):  # pragma: no cover
    """
    Print the concrete types behind MeasurementInterface and the fields each exposes.

    A different reading frequency can return a different concrete type, so this shows which inline
    fragment the query needs before guessing at one.
    """
    query = '{ __type(name: "MeasurementInterface") { possibleTypes { name fields { name } } } }'
    data, errors = await _graphql_post(octopus_api, query, "night-window-types")
    if errors or not data:
        print("Introspection of MeasurementInterface failed: {}".format(errors))
        return
    for possible in (data.get("__type", {}) or {}).get("possibleTypes", []) or []:
        names = [field["name"] for field in possible.get("fields", []) or []]
        print("MeasurementInterface type {}: {}".format(possible.get("name"), names))
    print("")


def _collect_slot_data(response_data, timezone_local):  # pragma: no cover
    """
    Walk the measurements edges, collecting per-slot cost ratios and TOU bucket labels.

    Returns (raw_by_slot, labels_by_slot, all_nodes, node_count, sample) where sample is the first
    slot carrying both a cost and a consumption, for unit sanity checking.
    """
    raw_by_slot = {}
    labels_by_slot = {}
    all_nodes = []
    node_count = 0
    sample = None
    for prop in (response_data.get("account", {}) or {}).get("properties", []) or []:
        for edge in (prop.get("measurements", {}) or {}).get("edges", []) or []:
            node = edge.get("node", {}) or {}
            node_count += 1
            all_nodes.append(node)
            if not node.get("startAt", None):
                continue
            start = str2time(node["startAt"]).astimezone(timezone_local)
            slot = (start.hour, start.minute)
            # The TOU bucket label is Octopus's own classification of the slot, so it is recorded
            # for every node - including ones with no consumption, where no rate can be derived.
            label = _slot_tou_label(node)
            if label:
                labels_by_slot.setdefault(slot, []).append(label)
            try:
                value = float(node.get("value", 0.0))
            except (TypeError, ValueError):
                continue
            cost = _slot_cost_incl_tax(node)
            if cost is None or value <= 0.0:
                continue
            if sample is None:
                sample = (start, cost, value)
            raw_by_slot.setdefault(slot, []).append(cost / value)
    return raw_by_slot, labels_by_slot, all_nodes, node_count, sample


def _dump_nodes(all_nodes):  # pragma: no cover
    """
    Print the first few measurement nodes and write the complete set to a file for inspection.
    """
    for index, node in enumerate(all_nodes[:3]):
        print("Node {} payload:\n{}\n".format(index + 1, json.dumps(node, indent=2)[:2500]))
    dump_path = "measurements_dump.json"
    with open(dump_path, "w") as handle:
        json.dump(all_nodes, handle, indent=2)
    print("Wrote all {} raw nodes to {}\n".format(len(all_nodes), dump_path))


async def test_night_window(api_key, account_id, days, frequency=None, dump=False, end_date=None):  # pragma: no cover
    """
    Work out a two-register meter's real day/night switching times from live account data.

    For E-2R tariffs Octopus publishes only two prices and no times, so Predbat currently guesses
    the window from the tariff code prefix. The measurements API instead states a TOU_BUCKET_COST
    label (DAY_RATE / NIGHT_RATE) against every half-hour interval, which is the switching schedule
    itself rather than an inference from it, so the windows are read straight off those labels.

    Cost and consumption are still read, but only to report each bucket's actual p/kWh alongside
    the schedule; they play no part in deciding which half-hours are cheap.
    """
    print("Testing night rate window detection for account: {}".format(account_id))

    mock_base = MockBase()
    os.makedirs(mock_base.config_root, exist_ok=True)
    octopus_api = OctopusAPI(mock_base, key=api_key, account_id=account_id, automatic=True)

    account_data = await octopus_api.async_get_account(account_id)
    account = (account_data or {}).get("account", {}) or {}

    timezone_local = pytz.timezone("Europe/London")
    if end_date:
        try:
            end_at = timezone_local.localize(datetime.strptime(end_date, DATE_STR_FORMAT))
        except ValueError:
            print("ERROR: --end-date must be YYYY-MM-DD, got {}".format(end_date))
            await octopus_api.final()
            return
    else:
        end_at = datetime.now(timezone_local).replace(hour=0, minute=0, second=0, microsecond=0)
    start_at = end_at - timedelta(days=days)

    mpan, serial, tariff_code = _import_meter_details(account, at_time=start_at)

    print("MPAN {} serial {} import tariff {}".format(mpan, serial, tariff_code))
    if not mpan or not serial:
        print("ERROR: could not determine MPAN/serial from the account, cannot continue")
        await octopus_api.final()
        return

    print("Analysing {} -> {} ({} days, UTC offset {})\n".format(start_at, end_at, days, start_at.strftime("%z")))

    if dump:
        await _describe_measurement_types(octopus_api)
    if not frequency:
        frequency = await _discover_reading_frequency(octopus_api)
    else:
        print("Using caller-supplied ReadingFrequencyType {}".format(frequency))
    if not frequency:
        print("ERROR: could not determine the half-hourly ReadingFrequencyType value, cannot continue")
        await octopus_api.final()
        return
    query = MEASUREMENTS_QUERY.format(
        account_id=account_id, first=days * 48 + 48, mpan=mpan, frequency=frequency, start_at=start_at.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"), end_at=end_at.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    )
    response_data, errors = await _graphql_post(octopus_api, query, "night-window-probe")
    if errors:
        print("Measurements query errors: {}".format(json.dumps(errors, indent=2)[:2000]))
    if not response_data:
        print("ERROR: measurements query returned no data.")
        await octopus_api.final()
        return

    raw_by_slot, labels_by_slot, all_nodes, node_count, sample = _collect_slot_data(response_data, timezone_local)
    print("Measurements nodes returned: {}, slots with a rate: {}, slots with a TOU label: {}".format(node_count, len(raw_by_slot), len(labels_by_slot)))
    if dump:
        _dump_nodes(all_nodes)
    if not raw_by_slot and not labels_by_slot:
        print("No slot carried either a TOU label or a derivable rate.")
        print("Raw response for inspection: {}".format(json.dumps(response_data, indent=2)[:2000]))
        await octopus_api.final()
        return

    medians = {}
    if raw_by_slot:
        print("Sample slot {}: cost {} / consumption {} kWh".format(sample[0].strftime("%Y-%m-%d %H:%M"), sample[1], sample[2]))
        rates_by_slot, scale = _scale_to_pence(raw_by_slot)
        print("Cost amounts read as {} (scale x{:g})\n".format("pounds" if scale != 1.0 else "pence", scale))
        for slot, values in rates_by_slot.items():
            values = sorted(values)
            medians[slot] = values[len(values) // 2]

    # 3. Band each half-hour by its TOU bucket label where present, since that is stated by the API
    # rather than inferred, and falls back to the derived rate only if no label was returned.
    dominant = {slot: max(set(values), key=values.count) for slot, values in labels_by_slot.items()}
    cheap_label = _cheapest_tou_label(dominant, medians)
    if cheap_label:
        print("TOU buckets seen: {}".format(sorted(set(dominant.values()))))
        print("Treating '{}' as the cheap bucket\n".format(cheap_label))
        cheap_slots = {slot for slot, label in dominant.items() if label == cheap_label}
    else:
        threshold = (min(medians.values()) + max(medians.values())) / 2.0
        print("No TOU labels returned, falling back to a rate threshold of {:.4f}p\n".format(threshold))
        cheap_slots = {slot for slot, rate in medians.items() if rate < threshold}

    _print_slot_table(medians, dominant, cheap_slots, days)
    windows = _merge_windows(cheap_slots)
    if medians:
        cheap_rates = [medians[slot] for slot in cheap_slots if slot in medians]
        day_rates = [medians[slot] for slot in medians if slot not in cheap_slots]
        if cheap_rates and day_rates:
            print("\nCheap rate {:.4f}p, day rate {:.4f}p".format(min(cheap_rates), max(day_rates)))
    print("Detected cheap windows (local time):")
    for start_minutes, end_minutes in windows:
        print("  {:02d}:{:02d} -> {:02d}:{:02d}".format(start_minutes // 60, start_minutes % 60, (end_minutes // 60) % 24, end_minutes % 60))

    predbat_window = OCTOPUS_NIGHT_RATE_WINDOWS["eco7"] if (tariff_code or "").startswith("E-2R-") else OCTOPUS_NIGHT_RATE_WINDOWS["go"]
    print("\nPredbat currently assumes: {:02d}:{:02d} -> {:02d}:{:02d}".format(predbat_window["start"][0], predbat_window["start"][1], predbat_window["end"][0], predbat_window["end"][1]))

    await octopus_api.final()
    print("\nTest completed")


def main():  # pragma: no cover
    """
    Main function for command line execution to test Octopus API
    """
    import argparse

    parser = argparse.ArgumentParser(description="Test Octopus API")
    parser.add_argument("--api-key", default="", help="Octopus API key")
    parser.add_argument("--account", default="", help="Octopus account ID")
    parser.add_argument("--product-code", help="Product code for tariff rate test (e.g. AGILE-FLEX-22-11-25)")
    parser.add_argument("--tariff-code", help="Tariff code for tariff rate test (e.g. E-1R-AGILE-FLEX-22-11-25-C)")
    parser.add_argument("--night-window", action="store_true", help="Detect the meter's real day/night switching times from billed half-hourly costs")
    parser.add_argument("--days", type=int, default=7, help="Days of history to analyse for --night-window (default 7)")
    parser.add_argument("--frequency", default=None, help="Override the ReadingFrequencyType enum value (e.g. RAW_INTERVAL) instead of auto-discovering it")
    parser.add_argument("--dump", action="store_true", help="Print the measurement type schema and the first raw node payload")
    parser.add_argument("--end-date", default=None, help="End the analysed window on this date (YYYY-MM-DD) instead of today, e.g. to probe a winter GMT period")

    args = parser.parse_args()

    if args.night_window:
        if not (args.api_key and args.account):
            parser.error("--night-window requires --api-key and --account")
        asyncio.run(test_night_window(args.api_key, args.account, args.days, args.frequency, args.dump, args.end_date))
    elif args.product_code and args.tariff_code:
        # Tariff rate fetch test — no API key required (uses public Octopus REST API)
        asyncio.run(test_fetch_tariffs(args.product_code, args.tariff_code))
    elif args.api_key and args.account:
        # Full account API test
        asyncio.run(test_octopus_api(args.api_key, args.account))
    else:
        parser.error("Provide either --product-code and --tariff-code (tariff rate test) or --api-key and --account (full API test)")


if __name__ == "__main__":
    main()
