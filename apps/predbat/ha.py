# -----------------------------------------------------------------------------
# Predbat Home Battery System
# Copyright Trefor Southwell 2026 - All Rights Reserved
# This application maybe used for personal use only and not for commercial use
# -----------------------------------------------------------------------------
# fmt off
# pylint: disable=consider-using-f-string
# pylint: disable=line-too-long
# pylint: disable=attribute-defined-outside-init


"""Home Assistant communication interface.

Provides the HAInterface class for direct WebSocket and REST API communication
with Home Assistant. Manages state caching, entity synchronisation, service
calls, history retrieval, and optional SQLite database mirroring. Also includes
HAHistory for automatic entity history tracking and pruning.
"""

import os
from datetime import timedelta, datetime, timezone
import asyncio
from aiohttp import ClientError, WSMsgType, WSServerHandshakeError
import array
import bisect
import json
import traceback
import threading
import time
from utils import str2time, strptime_aware
from const import TIME_FORMAT_HA, TIMEOUT, TIME_FORMAT_HA_TZ
from component_base import ComponentBase
from http_sync import http_get, http_post, http_request, HttpError, HttpJSONDecodeError, HttpTimeout, HttpConnectionError, run_async, RunThread  # noqa: F401 (run_async and RunThread are imported from here by other modules)

# Maximum days of history fetched per request. Long windows are split so only one chunk's
# response body, decoded string and parsed objects are resident at a time.
HISTORY_CHUNK_DAYS = 3
HA_STARTUP_API_RETRY_INTERVAL = 5
HA_STARTUP_API_RETRY_TIMEOUT = 10 * 60
# How long a service call waits to complete, over the websocket or looped back to a Predbat-published control
HA_SERVICE_CALL_TIMEOUT = 2 * 60

# How long Home Assistant may be continuously unreachable before Predbat gives up and stops (#5437).
# A Home Assistant restart takes minutes to serve its API again, so the limit is a duration,
# not a count of failed calls (which a restart exhausts in seconds).
HA_OUTAGE_LIMIT_SECONDS = 15 * 60

# Failures further apart than this are separate outages: a long silence between two failures says nothing
# about whether Home Assistant was down in between
HA_OUTAGE_GAP_SECONDS = 10 * 60

# HTTP statuses a gateway or proxy in front of Home Assistant returns while it is restarting: 502/503/504, and
# Cloudflare's origin-down family (520 empty reply, 521 refused, 522/524 timed out, 523 unreachable, 530 tunnel down).
# Not Cloudflare's 525/526 (TLS to the origin failed, a certificate problem waiting will not fix), nor 500 or 501,
# which a misconfigured proxy or one that cannot do the Web Socket upgrade keeps sending, and Home Assistant itself can send 500.
HA_RESTARTING_STATUSES = (502, 503, 504, 520, 521, 522, 523, 524, 530)

# Request errors that are not Home Assistant being down, so waiting will not fix them: a malformed ha_url or ha_key
# (e.g. a trailing newline), a redirect loop, or a body that cannot be encoded. http_sync raises these as a plain
# HttpError; its subclasses for a timeout, a lost connection and a reply we cannot decode are outages and are caught
# before this in api_call().
HA_NOT_OUTAGE_ERRORS = (HttpError,)

# How long a reconnect's state refresh waits for Home Assistant to report it has finished starting (#6355)
HA_START_WAIT_SECONDS = 10 * 60

# How long to wait before trying again a full state read that failed both ways (#6622)
STATES_REFRESH_RETRY_SECONDS = 60

# The largest web socket message accepted from Home Assistant. aiohttp's default of 4 MB is too small for the
# get_states reply of a large install, which the state read falls back to when /api/states fails (#6622)
HA_WS_MAX_MSG_BYTES = 64 * 1024 * 1024

# How much of an error reply's body to log
HA_ERROR_BODY_LOG_CHARS = 300

# The 2-minute refresh of a tracked entity reads from its last record or from its last check less
# this overlap, whichever is later, so a quiet entity is not re-read from a change days ago. The
# overlap catches a record that reached the database a little after the moment it is stamped; one
# that arrives later than that is stamped before every refresh window and is not seen until a
# restart: the cost of not re-reading the whole window.
HISTORY_REFRESH_OVERLAP_SECONDS = 15 * 60
# A tracked entity whose history read came back empty (a read that worked, not one that failed)
# is cached as empty and asked again only this often
HISTORY_EMPTY_RECHECK_SECONDS = 30 * 60
# State attributes holding a list of at least this many strings are stored as one shared copy per
# distinct list (see HAInterface.share_long_lists), and the share cache is reset at this many lists
SHARED_LIST_MIN_LENGTH = 64
SHARED_LIST_CACHE_MAX = 256


class OutageTimer:
    """
    Tracks one run of failures to reach Home Assistant, so that an outage is measured in time rather than by counting
    failed calls (a restart exhausts any count in seconds). The REST calls and the Web Socket each have their own
    timer: one channel working must not hide the other being down.
    """

    def __init__(self):
        """Start with no outage in progress."""
        self.lock = threading.Lock()
        self.since = None  # time.monotonic() of the first failure in the current outage
        self.last = None  # time.monotonic() of the latest failure

    def failure(self):
        """
        Record a failure. Returns "started" for the first failure of an outage, "expired" once the outage has
        lasted HA_OUTAGE_LIMIT_SECONDS with no contact, otherwise None. Failures more than HA_OUTAGE_GAP_SECONDS
        apart are separate outages.
        """
        now = time.monotonic()
        with self.lock:
            if self.since is None or now - self.last > HA_OUTAGE_GAP_SECONDS:
                self.since = self.last = now
                return "started"
            self.last = now
            if now - self.since >= HA_OUTAGE_LIMIT_SECONDS:
                return "expired"
        return None

    def success(self):
        """End any outage, returning how many seconds it lasted (None if there was none)."""
        with self.lock:
            since = self.since
            self.since = self.last = None
        return None if since is None else int(time.monotonic() - since)


class EntityHistory:
    """
    Compact columnar storage for a single entity's history.

    Stores timestamps as epoch seconds and numeric states in typed arrays (~16 bytes
    per record) instead of keeping the decoded JSON record dicts (~300 bytes per
    record). Non-numeric states and per-record attribute variations are kept in small
    exception maps keyed by epoch time. Records are materialised back into the
    standard list-of-dicts form on demand by to_records(). Records must be appended
    oldest to newest so the epoch array stays sorted.
    """

    __slots__ = ["epochs", "states", "state_exceptions", "state_intern", "shared_attributes", "attribute_exceptions", "attribute_schemas", "anchored"]

    def __init__(self):
        """
        Create an empty history store
        """
        self.epochs = array.array("d")
        self.states = array.array("d")
        self.state_exceptions = {}
        # One string object per distinct string state still held, so repeated states (e.g. a status) share it.
        # Kept per store rather than sys.intern()ed so a string is released once prune() drops its last record.
        self.state_intern = {}
        self.shared_attributes = None
        # epoch -> (keys, values) for each record whose attributes differ from shared_attributes: the key tuple is
        # shared by every record with the same keys (see attribute_schemas) and the values are an array of doubles
        # when every value is a float, else a tuple. This costs far less than a dict per record.
        self.attribute_exceptions = {}
        # One key tuple per distinct key sequence seen, so records with the same keys share it
        self.attribute_schemas = {}
        # True while the first record is one prune() re-stamped at its cutoff rather than a real change
        self.anchored = False

    def __len__(self):
        """
        Return the number of records stored
        """
        return len(self.epochs)

    def __getitem__(self, index):
        """
        Materialise and return the record dict at the given integer index
        """
        epoch = self.epochs[index]
        if self.state_exceptions and epoch in self.state_exceptions:
            state = self.state_exceptions[epoch]
        else:
            state = self.states[index]
        if self.attribute_exceptions and epoch in self.attribute_exceptions:
            attributes = dict(zip(*self.attribute_exceptions[epoch]))
        else:
            attributes = dict(self.shared_attributes) if self.shared_attributes else {}
        return {"state": state, "last_updated": datetime.fromtimestamp(epoch, timezone.utc).isoformat(), "attributes": attributes}

    def __iter__(self):
        """
        Iterate over the stored records, materialising each as a record dict
        """
        for index in range(len(self.epochs)):
            yield self[index]

    def append_record(self, record, epoch=None):
        """
        Append a single history record, which must be newer than all stored records.

        Returns True if the record was stored, False if its last_updated could not be parsed.
        """
        if epoch is None:
            last_updated = record.get("last_updated", None)
            if not last_updated:
                return False
            try:
                epoch = str2time(last_updated).timestamp()
            except (ValueError, TypeError):
                return False

        state = record.get("state", None)
        try:
            state_value = float(state)
        except (ValueError, TypeError):
            state_value = None
        if state_value is None or state_value != state_value:
            # Keep non-numeric states (including NaN, which would break equality checks) as-is
            # Repeated string states (e.g. a status) then share one string object
            if type(state) is str:
                state = self.state_intern.setdefault(state, state)
            self.state_exceptions[epoch] = state
            state_value = 0.0
        self.epochs.append(epoch)
        self.states.append(state_value)

        attributes = record.get("attributes", None) or {}
        if self.shared_attributes is None:
            self.shared_attributes = dict(attributes)
        elif attributes != self.shared_attributes:
            self.attribute_exceptions[epoch] = self._pack_attributes(attributes)
        return True

    def _pack_attributes(self, attributes):
        """
        Pack an attributes dict into a (keys, values) pair for attribute_exceptions.

        The keys tuple is shared with every earlier record of the same key sequence. The values are an
        array of doubles when each one is exactly a float (bools and ints keep their type in a tuple), else
        a tuple. dict(zip(keys, values)) rebuilds an equal dict with the same key order.
        """
        keys = tuple(attributes)
        keys = self.attribute_schemas.setdefault(keys, keys)
        values = tuple(attributes.values())
        if values and all(type(value) is float for value in values):
            return (keys, array.array("d", values))
        return (keys, values)

    @classmethod
    def from_records(cls, records):
        """
        Build a store from a list of history record dicts ordered oldest to newest
        """
        store = cls()
        for record in records:
            store.append_record(record)
        return store

    def to_records(self):
        """
        Materialise the store back into the standard list of history record dicts.

        Each returned record dict, and its "state"/"last_updated" values, are freshly
        created and safe for callers to reassign. The "attributes" dict is NOT: records
        that shared identical attributes when stored share one attributes dict object in
        the output, so mutating it in place (rather than replacing record["attributes"]
        wholesale) will affect every other record sharing it. Callers that need to edit
        attributes in place must dict.copy() first.
        """
        shared_attributes = dict(self.shared_attributes) if self.shared_attributes else {}
        state_exceptions = self.state_exceptions
        attribute_exceptions = self.attribute_exceptions
        states = self.states
        utc = timezone.utc
        records = []
        for index, epoch in enumerate(self.epochs):
            if state_exceptions and epoch in state_exceptions:
                state = state_exceptions[epoch]
            else:
                state = states[index]
            if attribute_exceptions and epoch in attribute_exceptions:
                attributes = dict(zip(*attribute_exceptions[epoch]))
            else:
                attributes = shared_attributes
            records.append({"state": state, "last_updated": datetime.fromtimestamp(epoch, utc).isoformat(), "attributes": attributes})
        return records

    def prune(self, cutoff_epoch):
        """
        Drop all records older than the given cutoff epoch time.

        The last record before the cutoff holds the state in force at the cutoff, so unless a record
        lands exactly on the cutoff it is kept and re-stamped at the cutoff, as Home Assistant stamps
        the first record of a history window. Dropping it would leave a rarely-changing sensor with
        no history before its next change (#5456).
        """
        index = bisect.bisect_left(self.epochs, cutoff_epoch)
        if index == 0:
            return
        anchor_epoch = None
        if index == len(self.epochs) or self.epochs[index] != cutoff_epoch:
            index -= 1
            anchor_epoch = self.epochs[index]
        self.epochs = self.epochs[index:]
        self.states = self.states[index:]
        self.anchored = anchor_epoch is not None
        if self.anchored:
            self.epochs[0] = cutoff_epoch
        if self.state_exceptions:
            self.state_exceptions = self._prune_exceptions(self.state_exceptions, cutoff_epoch, anchor_epoch)
            self.state_intern = {state: state for state in self.state_exceptions.values() if type(state) is str}
        if self.attribute_exceptions:
            self.attribute_exceptions = self._prune_exceptions(self.attribute_exceptions, cutoff_epoch, anchor_epoch)

    @staticmethod
    def _prune_exceptions(exceptions, cutoff_epoch, anchor_epoch):
        """
        Return the exceptions at or after the cutoff, with the kept anchor's (if any) moved to the cutoff
        """
        pruned = {epoch: value for epoch, value in exceptions.items() if epoch >= cutoff_epoch}
        if anchor_epoch in exceptions:
            pruned[cutoff_epoch] = exceptions[anchor_epoch]
        return pruned


class HAHistory(ComponentBase):
    """
    Home Assistant History Data
    """

    def initialize(self):
        self.history_entities = {}
        self.history_data = {}
        # Epoch time each tracked entity's history was last read successfully, up to which it is known
        self.history_checked = {}
        # Untracked entities whose empty reads may be cached (allow_empty_cache), each with how long in seconds an empty
        # read of it is kept, and for each one found empty, (epoch it was checked, days it was checked over)
        self.empty_cacheable = {}
        self.untracked_empty = {}
        self.history_lock = threading.Lock()

    def allow_empty_cache(self, entity_id, recheck_seconds=HISTORY_EMPTY_RECHECK_SECONDS):
        """
        Let an untracked read of entity_id that finds no history be cached as empty for recheck_seconds.

        For a caller that reads a rarely-set entity untracked on every rebuild of a view, such as the History view's event
        and rate override sensors. Without it each rebuild reads the entity's whole window again, and a history store that
        has to scan the window to prove it empty (Loki) is slow, and times out under load. Other untracked reads, such as a
        chart or an ad hoc lookup, are not cached: an entity that has just had its first value must show it at once.
        recheck_seconds must be longer than the gap between the caller's reads, or the entry has expired by the next one.
        """
        with self.history_lock:
            self.empty_cacheable[entity_id] = recheck_seconds

    def add_entity(self, entity_id, days):
        """
        Add an entity to the history list
        """
        if entity_id in self.history_entities:
            if days > self.history_entities[entity_id]:
                self.history_entities[entity_id] = days
        else:
            self.history_entities[entity_id] = days

    def get_history(self, entity_id, days=30, tracked=True):
        """
        Get history data for an entity

        An entity found to have no history is a cache hit too, answered [[]], until a recheck finds some.
        A failed read (None from the interface) is not cached, so it is tried again.

        An untracked read is not cached, except that one of an entity passed to allow_empty_cache that finds no history
        is answered [[]] from then on, for the recheck it was opted in with and for up to as many days as it was read over.
        """
        result = None
        now = datetime.now(self.local_tz)

        with self.history_lock:
            store = self.history_data.get(entity_id, None)
            cached = bool(store) or (store is not None and entity_id in self.history_checked)
            if cached and self.history_entities.get(entity_id, 0) >= days:
                # Materialise fresh record dicts from the compact store (replaces the previous
                # deepcopy) - callers can reassign record["state"]/["attributes"] without
                # corrupting the cache, but must not mutate a returned attributes dict in place
                # (see EntityHistory.to_records docstring: it may be shared across records)
                result = [store.to_records()]
            elif not tracked and entity_id in self.empty_cacheable:
                empty = self.untracked_empty.get(entity_id, None)
                if empty and empty[1] >= days and 0 <= now.timestamp() - empty[0] < self.empty_cacheable[entity_id]:
                    result = [[]]

        if result is None:
            ha_interface = self.base.components.get_component("ha")
            if not ha_interface:
                self.log("Error: HAHistory: No HAInterface available, cannot fetch history")
                return None
            if tracked:
                self.add_entity(entity_id, days)
                days = self.history_entities[entity_id]
            history_data = ha_interface.get_history(entity_id, now, days=days)
            if history_data and len(history_data) > 0:
                history_data = history_data[0]
                if tracked:
                    self.update_entity(entity_id, history_data, checked_time=now)
                else:
                    with self.history_lock:
                        if not history_data and entity_id in self.empty_cacheable:
                            self.untracked_empty[entity_id] = (now.timestamp(), days)
                        else:
                            self.untracked_empty.pop(entity_id, None)
                # The store keeps its own compact copy of the data, so the fetched records
                # can be handed to the caller directly
                result = [history_data]

        return result

    def prune_history(self, now):
        """
        Prune history data older than required
        """
        with self.history_lock:
            for entity_id in list(self.history_data.keys()):
                max_days = self.history_entities.get(entity_id, 30)
                cutoff_epoch = (now - timedelta(days=max_days)).timestamp()
                self.history_data[entity_id].prune(cutoff_epoch)

    def update_entity(self, entity_id, new_history_data, checked_time=None, window_start=None):
        """
        Update history data for an entity

        checked_time is the end of the window new_history_data was read for, recorded as the time the
        entity was last checked. Pass it only for a read that worked: a failed read (None) must not get
        here. A read that found nothing for an entity with no stored history caches it as empty.

        window_start is the start of a refresh window. Records stamped at or before it are dropped: Home
        Assistant opens every window with the state in effect at its start, stamped at the start, which
        would otherwise be stored again on every refresh, and anything real there was in the previous read.
        """
        if new_history_data and window_start is not None:
            floor_epoch = window_start.timestamp()
            kept = []
            for entry in new_history_data:
                try:
                    if str2time(entry.get("last_updated")).timestamp() <= floor_epoch:
                        continue
                except (ValueError, TypeError, AttributeError):
                    pass
                kept.append(entry)
            new_history_data = kept

        if not new_history_data:
            if checked_time is not None:
                with self.history_lock:
                    if not self.history_data.get(entity_id, None):
                        self.history_data[entity_id] = EntityHistory()
                    self.history_checked[entity_id] = checked_time.timestamp()
            return

        FILTER_ATTRIBUTES = ["friendly_name", "unit_of_measurement", "icon", "device_class", "results", "state_class", "entity_id"]
        FILTER_ENTRIES = ["last_changed", "entity_id"]

        # Filter useless data from history data
        for entry in new_history_data:
            if entry.get("attributes"):
                for attr in FILTER_ATTRIBUTES:
                    entry["attributes"].pop(attr, None)
            for entry_attr in FILTER_ENTRIES:
                entry.pop(entry_attr, None)
            # Normalise numeric states to float here (mirroring EntityHistory.append_record) so a
            # tracked entity's first (uncached) fetch returns the same state type as later cache hits
            try:
                state_value = float(entry["state"])
            except (ValueError, TypeError, KeyError):
                state_value = None
            if state_value is not None and state_value == state_value:
                entry["state"] = state_value

        with self.history_lock:
            store = self.history_data.get(entity_id, None)
            if store and len(store) > 0:
                # Scan new data (always in order from oldest to newest), appending entries newer
                # than the stored data and collecting any entries older than the stored data
                first_epoch = store.epochs[0]
                last_epoch = store.epochs[-1]
                older_entries = []
                for entry in new_history_data:
                    this_updated = entry.get("last_updated", None)
                    if not this_updated:
                        continue
                    try:
                        epoch = str2time(this_updated).timestamp()
                    except (ValueError, TypeError):
                        continue
                    if epoch > last_epoch:
                        store.append_record(entry, epoch=epoch)
                        last_epoch = epoch
                    elif epoch < first_epoch:
                        older_entries.append(entry)

                if older_entries:
                    # Rebuild the store with the older entries merged in (rare, only happens
                    # when more days of history are requested than previously cached). A re-stamped
                    # prune anchor is dropped: the older entries already hold the state in force at the
                    # cutoff, and the anchor would contradict them if the cache had missed a change
                    stored_records = store.to_records()
                    if store.anchored:
                        stored_records = stored_records[1:]
                    combined = older_entries + stored_records
                    combined.sort(key=lambda x: str2time(x.get("last_updated")))
                    self.history_data[entity_id] = EntityHistory.from_records(combined)
            else:
                self.history_data[entity_id] = EntityHistory.from_records(new_history_data)
            if checked_time is not None:
                self.history_checked[entity_id] = checked_time.timestamp()

        # Update last success timestamp
        self.update_success_timestamp()

    async def run(self, seconds, first):
        if first:
            self.log("Info: Starting HAHistory")

        ha_interface = self.base.components.get_component("ha")
        if not ha_interface:
            self.log("Error: HAHistory: No HAInterface available, cannot start history updates")
            return False

        if first or (seconds % (2 * 60) == 0):
            # Update history data every 2 minutes
            now = datetime.now(self.local_tz)
            for entity_id in list(self.history_entities.keys()):
                # self.log("HAHistory: Updating history for {}".format(entity_id))
                store = self.history_data.get(entity_id, None)
                checked_epoch = self.history_checked.get(entity_id, None) if store is not None else None
                if store:
                    # Read from the last record, or from the last check less the overlap if that is later.
                    # A failed read leaves the check time where it was, so the next refresh covers the gap
                    start_epoch = store.epochs[-1]
                    if checked_epoch is not None:
                        start_epoch = max(start_epoch, checked_epoch - HISTORY_REFRESH_OVERLAP_SECONDS)
                    from_time = datetime.fromtimestamp(start_epoch, timezone.utc)
                    history_data = ha_interface.get_history(entity_id, now, days=1, from_time=from_time)
                    if history_data and len(history_data) > 0:
                        history_data = history_data[0]
                        self.update_entity(entity_id, history_data, checked_time=now, window_start=from_time)
                elif checked_epoch is not None:
                    # Cached as empty: ask again only every HISTORY_EMPTY_RECHECK_SECONDS, from the last check
                    # less the overlap
                    if now.timestamp() - checked_epoch < HISTORY_EMPTY_RECHECK_SECONDS:
                        continue
                    from_time = datetime.fromtimestamp(checked_epoch - HISTORY_REFRESH_OVERLAP_SECONDS, timezone.utc)
                    history_data = ha_interface.get_history(entity_id, now, days=self.history_entities[entity_id], from_time=from_time)
                    if history_data and len(history_data) > 0:
                        history_data = history_data[0]
                        self.update_entity(entity_id, history_data, checked_time=now, window_start=from_time)
                else:
                    history_data = ha_interface.get_history(entity_id, now, days=self.history_entities[entity_id])
                    if history_data and len(history_data) > 0:
                        history_data = history_data[0]
                        self.update_entity(entity_id, history_data, checked_time=now)

        if first or (seconds % (60 * 60) == 0):
            # Prune history data every hour
            self.log("Info: HAHistory: Pruning history data started.")
            self.prune_history(datetime.now(self.local_tz))
            self.log("Info: HAHistory: Pruning history data completed.")
        return True


class HAInterface(ComponentBase):
    """
    Direct interface to Home Assistant
    """

    def is_alive(self):
        if not self.api_started:
            return False
        if self.ha_key and not self.websocket_active:
            return False
        return True

    def wait_api_started(self):
        """
        Wait for the API to start
        """
        self.log("HAInterface: Waiting for API to start")
        count = 0
        while not self.api_started and count < 240:
            time.sleep(1)
            count += 1
        if not self.api_started:
            self.log("Warn: HAInterface: Failed to start")
            return False
        return True

    def initialize(self, ha_url, ha_key, db_enable, db_mirror_ha, db_primary):
        """
        Initialise the interface to Home Assistant.
        """
        self.ha_url = ha_url
        self.ha_key = ha_key
        self.db_enable = db_enable
        self.db_mirror_ha = db_mirror_ha
        self.db_primary = db_primary
        self.db_manager = None
        self.db_mirror_list = {}
        self.db = None
        self.db_cursor = None
        self.websocket_active = False
        self.outage = OutageTimer()
        self.auth_rejected = False
        self.auth_failures = 0
        self.last_api_status = None
        self.last_success_timestamp = None

        self.state_data = {}
        self.shared_attribute_lists = {}
        self.slug = None

        # Websocket command queue infrastructure
        self.ws_command_queue = []
        self.ws_pending_requests = {}
        self.ws_pending_lock = threading.Lock()
        self.ws_sync_event = threading.Event()
        self.ws_async_event = None  # Created in async context
        self.ws_event_loop = None
        self.ws_bridge_thread = None
        self.ws_callback_tasks = set()  # Service callbacks running off socketLoop (#3460), referenced so they are not garbage collected
        self.ws_callback_lock = None  # Created in socketLoop's event loop; runs those callbacks one at a time, in arrival order
        # Set on a web socket reconnect, taken by refresh_states_after_reconnect(): Home Assistant does not
        # restore states written by POST /api/states, so after an HA restart the cache still holds entities HA
        # has lost, and anything published only when missing from the cache is never recreated (#6355)
        self.states_refresh_pending = False
        self.states_refresh_since = None
        # Not before this time.monotonic(): set when a full state read failed both ways, so a read Home Assistant
        # keeps failing is retried once a minute rather than on every 15-second tick (#6622)
        self.states_refresh_retry_at = None
        self.ws_connected_before = False
        self.currency = None
        self.currency_read = False
        self.currency_retry_after = None

        if not self.ha_key:
            if not (self.db_enable and self.db_primary):
                self.log("Error: ha_key or SUPERVISOR_TOKEN not found, you must set ha_url/ha_key in apps.yaml")
                raise ValueError
            else:
                self.log("Info: Using SQL Lite database as primary data source, no HA interface available")

        if self.ha_key:
            # Get the current app info, but suppress warning message if the API call fails as non-HAOS installs won't have supervisor running
            #
            # HA changed terminology from 'addons' to 'apps' in HA 2026.2 but retained the old service calls for transition
            #
            # At present have not changed Predbat API call in order to not break installations that are still using an older HA supervisor
            # Propose in Feb 2027 that Predbat be changed to use the new service call
            res = self.api_call("/addons/self/info", core=False, silent=True)
            if res:
                # get app slug name which is the actual directory name under /app_configs that /config is mounted to
                self.slug = res["data"]["slug"]
                self.log("Info: App slug is {}".format(self.slug))

            # Supervisor can start this app before Home Assistant Core is ready. Retry
            # transient proxy/API failures instead of failing component construction.
            deadline = time.monotonic() + HA_STARTUP_API_RETRY_TIMEOUT
            attempts = 0
            while True:
                check = self.api_call("/api/services", silent=True, track_outage=False)
                if isinstance(check, list):
                    break

                status = self.last_api_status
                if status is not None and 400 <= status < 500 and status not in (408, 429):
                    self.log("Error: Home Assistant at {} rejected the startup API request with HTTP {}, please check your configuration of ha_url/ha_key".format(self.ha_url, status))
                    self.ha_key = None
                    raise ValueError

                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    self.log("Error: Home Assistant API at {} did not become ready within {} seconds, please check your configuration of ha_url/ha_key".format(self.ha_url, HA_STARTUP_API_RETRY_TIMEOUT))
                    self.ha_key = None
                    raise ValueError

                attempts += 1
                if attempts == 1 or attempts % 6 == 0:
                    self.log("Warn: Home Assistant API at {} is not ready during startup (HTTP {}); retrying".format(self.ha_url, status if status is not None else "unavailable"))
                time.sleep(min(HA_STARTUP_API_RETRY_INTERVAL, remaining))

        if self.db_enable:
            # Open the SQL Lite database called predbat.db using the DatabaseManager
            self.db_manager = self.base.components.get_component("db")

        # API Has started
        self.base.ha_interface = self  # Set pointer back to ourselves as other components require this one

    async def start(self):
        if self.ha_key:
            self.log("Info: Starting HA interface")
            self.websocket_active = True

            # Create async event and start bridge thread
            self.ws_async_event = asyncio.Event()
            self.ws_event_loop = asyncio.get_event_loop()
            self.ws_bridge_thread = threading.Thread(target=self.bridge_event, args=(self.ws_event_loop,), daemon=True)
            self.ws_bridge_thread.start()

            await self.socketLoop()
        else:
            self.log("Info: Starting Dummy HA interface")
            seconds = 0
            self.api_started = True
            while not self.api_stop:
                if seconds % 60 == 0:
                    self.update_success_timestamp()
                await asyncio.sleep(5)
                seconds += 5
        self.api_started = False
        self.log("Info: HA interface stopped")

    def get_slug(self):
        """
        Get the app slug.
        """
        return self.slug

    def bridge_event(self, loop):
        """
        Bridge sync event to async event loop (runs in separate thread)
        """
        while not self.api_stop:
            self.ws_sync_event.wait(timeout=1.0)
            self.ws_sync_event.clear()
            if self.ws_event_loop and self.ws_async_event and not loop.is_closed():
                loop.call_soon_threadsafe(self.ws_async_event.set)

    def queue_websocket_command(self, domain, service, service_data, return_response):
        """
        Queue a command for socketLoop to send, and wait up to HA_SERVICE_CALL_TIMEOUT for its result.

        :return: The result holder: success, response, error (a local send or transport failure) and ha_error (HA's reason).
        """
        event = threading.Event()
        result_holder = {"response": None, "success": None, "error": None, "ha_error": None}
        with self.ws_pending_lock:
            self.ws_command_queue.append((domain, service, service_data, return_response, event, result_holder))
        # Signal bridge thread to wake socketLoop
        self.ws_sync_event.set()
        event.wait(timeout=HA_SERVICE_CALL_TIMEOUT)
        return result_holder

    def call_service_websocket_command(self, domain, service, data):
        """
        Call a service via the web socket interface
        """
        return run_async(self.async_call_service_websocket_command(domain, service, data))

    async def async_call_service_websocket_command(self, domain, service, service_data):
        """
        Call a service via the web socket interface (queued via socketLoop)
        """
        return_response = service_data.get("return_response", False)
        if "return_response" in service_data:
            del service_data["return_response"]

        result_holder = self.queue_websocket_command(domain, service, service_data, return_response)

        # Extract result
        if result_holder.get("error"):
            self.log("Warn: Service call {}/{} failed: {}".format(domain, service, result_holder["error"]))
            return None

        # Check for timeout (neither success nor error was set). This is indistinguishable here from
        # a call that actually succeeded but whose response arrived (or was processed) just after the
        # 2 minute deadline - callers that treat a falsy return as "try a different service name"
        # (e.g. octopus.py's join fallback) can in principle be tricked into a harmless-but-redundant
        # duplicate call by this specific edge case. Not fully resolved - the timeout window is long
        # enough that this should be rare in practice, and the alternative (a real explicit failure)
        # is by far the more common falsy case.
        if result_holder.get("success") is None and not result_holder.get("error"):
            self.log("Warn: Service call {}/{} failed or timed out: result {}".format(domain, service, result_holder))
            return None

        success = result_holder.get("success", False)
        if not success:
            self.log("Warn: Service call {}/{} data {} failed: {}".format(domain, service, service_data, result_holder.get("ha_error")))
            return None

        # Return response data if requested
        if return_response:
            return result_holder.get("response")

        return True

    def dispatch_service_callback(self, service_data):
        """
        Run the handler for an HA call_service event as its own task, so socketLoop keeps going.

        socketLoop is the only thing that sends queued web socket commands and routes their results.
        Awaiting a handler inline stalled it for the handler's whole run, so a handler that made a
        web socket service call of its own (the upgrade and save/restore notifications) waited two
        minutes for a send that could not happen until it returned (#3460). The lock keeps handlers
        one at a time and in arrival order, as they were when awaited inline.
        """
        task = asyncio.create_task(self.run_service_callback(service_data))
        self.ws_callback_tasks.add(task)
        task.add_done_callback(self.ws_callback_tasks.discard)

    async def run_service_callback(self, service_data):
        """
        Run one call_service handler under the callback lock, logging any exception it raises.
        """
        async with self.ws_callback_lock:
            try:
                await self.base.trigger_callback(service_data)
            except asyncio.CancelledError:
                # socketLoop's event loop is shutting down (stop, fatal error or component restart)
                self.log("Warn: Web Socket service callback {} cancelled by shutdown".format(service_data))
                raise
            except Exception as e:
                self.log("Error: Web Socket service callback {} failed: {}".format(service_data, e))
                self.log("Error: " + traceback.format_exc())

    async def socketLoop(self):
        """
        Web socket loop for HA interface
        """
        error_count = 0
        ws_outage = OutageTimer()
        self.ws_callback_lock = asyncio.Lock()

        while True:
            if self.api_stop or self.fatal_error:
                self.log("Info: Web socket stopping")
                break
            if error_count >= 10:
                self.log("Error: Web socket failed 10 times, stopping")
                self.fatal_error_occurred()
                break

            url = "{}/api/websocket".format(self.ha_url)
            self.log("Info: Start socket for url {}".format(url))
            async with self.http_session() as session:
                try:
                    async with session.ws_connect(url, max_msg_size=HA_WS_MAX_MSG_BYTES) as websocket:
                        await websocket.send_json({"type": "auth", "access_token": self.ha_key})
                        sid = 1

                        # Connected okay, reset error count
                        error_count = 0

                        # Subscribe to all state changes
                        await websocket.send_json({"id": sid, "type": "subscribe_events", "event_type": "state_changed"})
                        sid += 1

                        # Listen for services
                        await websocket.send_json({"id": sid, "type": "subscribe_events", "event_type": "call_service"})
                        sid += 1

                        # Fire events to say we have registered services, this will be repeated later after startup
                        # To make sure we don't miss any events due to them not being active yet.
                        for item in self.base.SERVICE_REGISTER_LIST:
                            await websocket.send_json({"id": sid, "type": "fire_event", "event_type": "service_registered", "event_data": {"service": item["service"], "domain": item["domain"]}})
                            sid += 1

                        self.log("Info: Web Socket active")
                        if self.ws_connected_before:
                            # Re-read every state once HA has finished starting: it may have restarted and dropped
                            # every state Predbat posted (#6355). Not on the first connect, which startup's read covers
                            # (and owes a read itself if it fails, #6622). Timed from this reconnect, so a second HA
                            # restart gets its own wait. A failed read's retry spacing is kept: if the get_states reply
                            # itself broke the socket, clearing it would retry, and break it, every tick
                            self.states_refresh_since = time.monotonic()
                            self.states_refresh_pending = True
                        self.ws_connected_before = True
                        self.base.update_pending = True  # Force an update when web-socket reconnects
                        self.api_started = True

                        # Timeout tracking
                        last_timeout_check = time.time()

                        while not self.api_stop and not self.fatal_error:
                            # Check for incoming messages with timeout so we can process commands even if no messages arrive
                            try:
                                message = await asyncio.wait_for(websocket.receive(), timeout=0.1)
                            except asyncio.TimeoutError:
                                # No message received, but we can still process commands
                                message = None

                            if message and message.type == WSMsgType.TEXT:
                                try:
                                    data = json.loads(message.data)
                                    if data:
                                        message_type = data.get("type", "")
                                        if message_type == "event":
                                            event_info = data.get("event", {})
                                            event_type = event_info.get("event_type", "")
                                            if event_type == "state_changed":
                                                event_data = event_info.get("data", {})
                                                old_state = event_data.get("old_state", {})
                                                new_state = event_data.get("new_state", {})
                                                if new_state:
                                                    entity_id = new_state.get("entity_id", None)
                                                    if entity_id:
                                                        self.update_state_item(new_state, entity_id)
                                                        # Only trigger on value change or you get too many updates
                                                        if not old_state or (new_state.get("state", None) != old_state.get("state", None)):
                                                            await self.base.trigger_watch_list(entity_id, event_data.get("attribute", None), event_data.get("old_state", None), new_state)
                                                        error_count = 0  # Reset error count on successful result
                                                        self.update_success_timestamp()
                                                    else:
                                                        self.log("Warn: Web Socket state_changed event has no entity_id {}".format(new_state))
                                                        error_count += 1
                                            elif event_type == "call_service":
                                                service_data = event_info.get("data", {})
                                                self.dispatch_service_callback(service_data)
                                                error_count = 0  # Reset error count on successful result
                                                self.update_success_timestamp()
                                            else:
                                                self.log("Info: Web Socket unknown message {}".format(data))
                                        elif message_type == "result":
                                            # Route result to waiting thread
                                            result_id = data.get("id")
                                            if result_id:
                                                with self.ws_pending_lock:
                                                    if result_id in self.ws_pending_requests:
                                                        request_info = self.ws_pending_requests.pop(result_id)
                                                        result_holder = request_info["result_holder"]
                                                        # #3460: .get()'s default only covers a *missing* key - some
                                                        # services (observed for notify.notify) return a "result"
                                                        # message with "success" explicitly present but null, which
                                                        # .get("success", False) passes through as None rather than
                                                        # False. That left success/error both None, indistinguishable
                                                        # from a genuine 2-minute timeout to the caller and producing
                                                        # a misleading "failed or timed out" warning immediately.
                                                        result_holder["success"] = bool(data.get("success"))
                                                        # A service call's result is a dict carrying its response; get_states' is the list of states
                                                        result = data.get("result")
                                                        result_holder["response"] = result.get("response", None) if isinstance(result, dict) else result
                                                        result_holder["error"] = None
                                                        # HA's own reported reason when success is False (e.g. {"code": "not_found", "message": "..."})
                                                        # - distinct from "error" above, which is reserved for a local send/transport failure.
                                                        result_holder["ha_error"] = data.get("error")
                                                        request_info["event"].set()

                                            success = data.get("success", False)
                                            if not success:
                                                self.log("Warn: Web Socket result failed {}".format(data))
                                                error_count += 1
                                            else:
                                                self.update_success_timestamp()
                                                error_count = 0  # Reset error count on successful result
                                        elif message_type == "auth_required":
                                            pass
                                        elif message_type == "auth_ok":
                                            self.outage_success(ws_outage)  # Connected and authenticated, any outage is over
                                        elif message_type == "auth_invalid":
                                            self.log("Warn: Web Socket auth failed, check your ha_key setting")
                                            self.websocket_active = False
                                            error_count += 1
                                            self.outage_failure(ws_outage, "Web Socket auth failed")
                                            raise Exception("Web Socket auth failed")
                                        else:
                                            self.log("Info: Web Socket unknown message {}".format(data))

                                except Exception as e:
                                    self.log("Error: Web Socket exception in update loop: {}".format(e))
                                    self.log("Error: " + traceback.format_exc())
                                    error_count += 1
                                    break

                            elif message and message.type == WSMsgType.CLOSED:
                                self.outage_failure(ws_outage, "Web Socket closed")
                                break
                            elif message and message.type == WSMsgType.ERROR:
                                self.outage_failure(ws_outage, "Web Socket error")
                                break

                            # Process queued commands (runs even if no message received)
                            while True:
                                command = None
                                with self.ws_pending_lock:
                                    if self.ws_command_queue:
                                        command = self.ws_command_queue.pop(0)

                                if not command:
                                    break

                                domain, service, service_data, return_response, event, result_holder = command

                                # Send command with current sid
                                try:
                                    if domain == "fire_event":
                                        await websocket.send_json({"id": sid, "type": domain, "event_type": service, "event_data": {"service": service_data["event_service"], "domain": service_data["event_domain"]}})
                                    elif domain == "get_states":
                                        await websocket.send_json({"id": sid, "type": "get_states"})
                                    else:
                                        # HA's call_service command expects 'target' (entity_id/device_id/area_id
                                        # addressing) as a sibling of service_data, not nested inside it - a
                                        # nested target is rejected with invalid_format: extra keys not allowed
                                        # @ data['target'] (#4662). Callers commonly configure services with a
                                        # target: entity_id: ... block (the standard HA action syntax), which
                                        # lands as a "target" key inside service_data, so it must be pulled out
                                        # here. Pop from a copy, not service_data itself - the original dict is
                                        # the same object async_call_service_websocket_command() logs on failure
                                        # ("Warn: Service call ... data ... failed"), so mutating it in place
                                        # would silently drop target from that diagnostic.
                                        outgoing_data = dict(service_data) if isinstance(service_data, dict) else service_data
                                        target = outgoing_data.pop("target", None) if isinstance(outgoing_data, dict) else None
                                        call_frame = {"id": sid, "type": "call_service", "domain": domain, "service": service, "service_data": outgoing_data, "return_response": return_response}
                                        if target:
                                            call_frame["target"] = target
                                        await websocket.send_json(call_frame)

                                    # Track pending request (only if send succeeded)
                                    with self.ws_pending_lock:
                                        self.ws_pending_requests[sid] = {"event": event, "result_holder": result_holder, "timestamp": time.time()}

                                    sid += 1
                                    self.update_success_timestamp()
                                    error_count = 0  # Reset error count on successful result
                                except Exception as e:
                                    # Failed to send - notify caller immediately
                                    self.log("Warn: Failed to send {}: exception: {}".format("get_states" if domain == "get_states" else "service call {}/{}".format(domain, service), e))
                                    error_count += 1
                                    result_holder["error"] = "send_failed: {}".format(e)
                                    result_holder["success"] = False
                                    event.set()

                            # Check for command queue updates via async event (non-blocking)
                            if self.ws_async_event and self.ws_async_event.is_set():
                                self.ws_async_event.clear()

                            # Periodic timeout cleanup (every 10 seconds), check for requests older than 2 minutes
                            current_time = time.time()
                            if current_time - last_timeout_check > 10.0:
                                last_timeout_check = current_time
                                with self.ws_pending_lock:
                                    timed_out = []
                                    for req_id, req_info in list(self.ws_pending_requests.items()):
                                        if current_time - req_info["timestamp"] > 2 * 60.0:
                                            timed_out.append(req_id)

                                    for req_id in timed_out:
                                        req_info = self.ws_pending_requests.pop(req_id)
                                        req_info["result_holder"]["error"] = "timeout"
                                        req_info["result_holder"]["success"] = False
                                        req_info["event"].set()
                                        self.log("Warn: Service call timeout for request id {}".format(req_id))
                                        error_count += 1

                except (ClientError, asyncio.TimeoutError, ConnectionError) as e:
                    if isinstance(e, WSServerHandshakeError) and e.status not in HA_RESTARTING_STATUSES:
                        # Home Assistant answered but refused the upgrade (wrong URL path, a proxy rejecting us...), which waiting will not fix
                        self.log("Error: Web Socket handshake rejected with HTTP {}: {}".format(e.status, e))
                        error_count += 1
                    else:
                        # Home Assistant is down or restarting (connection refused, 502 on the upgrade...), so this is
                        # an outage to ride out rather than a count towards giving up (#5437). Only the first failure logs the outage
                        # warning; each reconnect attempt still logs its own Info/Warn lines below.
                        self.outage_failure(ws_outage, "Web Socket could not connect: {}".format(e))
                except Exception as e:
                    self.log("Error: Web Socket exception in startup: {}".format(e))
                    self.log("Error: " + traceback.format_exc())
                    error_count += 1

                # Fail all pending requests on connection drop
                with self.ws_pending_lock:
                    for _req_id, req_info in list(self.ws_pending_requests.items()):
                        req_info["result_holder"]["error"] = "connection_lost"
                        req_info["result_holder"]["success"] = False
                        req_info["event"].set()
                    self.ws_pending_requests.clear()
                    if self.ws_command_queue:
                        self.log("Warn: {} queued commands dropped due to connection loss".format(len(self.ws_command_queue)))
                        for dropped_cmd in self.ws_command_queue:
                            dropped_domain, dropped_service, dropped_data, dropped_rr, dropped_event, dropped_result = dropped_cmd
                            dropped_result["error"] = "connection_lost"
                            dropped_result["success"] = False
                            dropped_event.set()
                        self.ws_command_queue.clear()

            if not self.api_stop:
                self.log("Warn: Web Socket closed, will try to reconnect in 5 seconds - error count {}".format(error_count))
                await asyncio.sleep(5)

        self.api_started = False
        if not self.api_stop:
            self.log("Error: Web Socket failed to reconnect, stopping....")
            self.websocket_active = False
            self.fatal_error_occurred()

        self.log("Info: Web Socket stopped")

    def get_state(self, entity_id=None, default=None, attribute=None, refresh=False, raw=False):
        """
        Get state from cached HA data
        """
        if entity_id:
            if isinstance(entity_id, list):
                self.log("Error: get_state called with list entity_id: {}, this should be a single entity string".format(entity_id))
                return default
            self.db_mirror_list[entity_id.lower()] = True

        if not entity_id:
            return self.state_data
        elif entity_id.lower() in self.state_data:
            if refresh and not self.ha_key:
                # Only refresh from DB/HA if we are not the primary data source
                self.update_state(entity_id)
            state_info = self.state_data[entity_id.lower()]
            if raw:
                return state_info
            elif attribute:
                if attribute in state_info["attributes"]:
                    return state_info["attributes"][attribute]
                else:
                    return default
            else:
                return state_info["state"]
        else:
            return default

    def update_state_db(self, entity_id):
        """
        Update state for entity_id from the SQLLite database
        """
        self.db_mirror_list[entity_id.lower()] = True
        if not self.db_enable:
            return
        item = self.db_manager.get_state_db(entity_id)
        if item:
            self.update_state_item(item, entity_id, nodb=True)

    def update_state(self, entity_id):
        """
        Update state for entity_id
        """
        self.db_mirror_list[entity_id.lower()] = True

        if self.db_primary and self.db_enable and not self.ha_key:
            self.update_state_db(entity_id)
            return

        if not self.ha_key:
            return

        item = self.api_call("/api/states/{}".format(entity_id))
        if item:
            self.update_state_item(item, entity_id)

    def share_long_lists(self, attributes):
        """
        Return attributes with each long list of strings replaced by one shared copy.

        GivTCP publishes dozens of time-slot selects whose 'options' are the same 1440 time strings,
        and every state fetch or event decodes a fresh copy (about 84 KB each). Storing one copy per
        distinct list keeps the state cache from holding dozens of identical ones.

        The caller's dict and lists are never modified or kept: a new dict is returned when anything
        is shared, and the shared list is the cache's own copy. A shared list that no longer matches
        its content (something changed it in place) is replaced rather than handed out.
        """
        if not isinstance(attributes, dict):
            return attributes
        cache = self.shared_attribute_lists
        shared_attributes = None
        for name, value in attributes.items():
            if not isinstance(value, list) or len(value) < SHARED_LIST_MIN_LENGTH or not all(isinstance(entry, str) for entry in value):
                continue
            key = tuple(value)
            shared = cache.get(key)
            if shared is None or shared != value:
                if len(cache) >= SHARED_LIST_CACHE_MAX:
                    cache.clear()
                shared = list(key)
                cache[key] = shared
            if shared_attributes is None:
                shared_attributes = dict(attributes)
            shared_attributes[name] = shared
        return attributes if shared_attributes is None else shared_attributes

    def update_state_item(self, item, entity_id, nodb=False):
        """
        Update state table for item
        """
        entity_id = entity_id.lower()
        attributes = self.share_long_lists(item.get("attributes", {}))
        last_changed = item.get("last_changed", item.get("last_updated", None))
        if "state" in item:
            state = item["state"]
            self.state_data[entity_id] = {"state": state, "attributes": attributes, "last_changed": last_changed}
            if not nodb and self.db_enable and ((self.db_mirror_ha and (entity_id in self.db_mirror_list)) or self.db_primary):
                # Instead of appending to a local mirror_updates list, call the database manager to schedule the update
                if last_changed:
                    try:
                        last_changed = strptime_aware(last_changed, TIME_FORMAT_HA_TZ)
                    except (ValueError, TypeError):
                        # Try fallback format without microseconds
                        try:
                            last_changed = strptime_aware(last_changed, "%Y-%m-%dT%H:%M:%S%z")
                        except (ValueError, TypeError) as e:
                            self.log("Warn: Failed to parse last_changed time {} for entity {} : {}".format(last_changed, entity_id, e))
                            last_changed = datetime.now(timezone.utc)
                else:
                    last_changed = datetime.now(timezone.utc)

                self.db_manager.set_state_db(entity_id, state, attributes, timestamp=last_changed)

    def update_states_db(self):
        """
        Update the state data from the SQL Lite database
        """
        if not self.db_enable:
            return

        entities = self.db_manager.get_all_entities_db()
        if entities:
            for entity_name in entities:
                self.update_state_db(entity_name)
        else:
            self.log("Warn: Failed to update state data from DB")

    def update_states(self):
        """
        Update the state data from Home Assistant.

        :return: False if Home Assistant's states could not be read, otherwise True (the database path always reports True).
        """

        if self.db_primary and self.db_enable and not self.ha_key:
            self.update_states_db()
            return True

        if not self.ha_key:
            return True

        res = self.api_call("/api/states")
        status = self.last_api_status
        if (not isinstance(res, list) or not res) and status is not None and status not in HA_RESTARTING_STATUSES:
            # Home Assistant answers /api/states with a 500 when any one entity's state cannot be serialised, while
            # its web socket get_states skips that entity and logs it. Without a full read only the entities that
            # change afterwards reach the cache, and every other one reads as missing (#6622). Only when Home
            # Assistant answered: with no answer, or a gateway's restart status, the web socket is down too.
            res = self.get_states_websocket()
            if res:
                self.log("Info: Read {} states from Home Assistant over the web socket, as /api/states failed with HTTP {}".format(len(res), status))
                # Home Assistant answered, so the failed REST read was not an outage
                self.ha_available()
        if res:
            self.state_data = {}
            for item in res:
                entity_id = item.get("entity_id", None)
                if entity_id:
                    self.update_state_item(item, entity_id)
                else:
                    self.log("Warn: Failed to update state data from HA, item has no entity_id {}".format(item))
            # An owed read is left owed: a reconnect during this read may have asked for it, and it costs one more read
            self.states_refresh_since = None
            self.states_refresh_retry_at = None
            return True
        self.log("Warn: Failed to update state data from HA, will try again in {} seconds".format(STATES_REFRESH_RETRY_SECONDS))
        # Owe a read, so the 15-second loop tries again (refresh_states_after_reconnect). Before, a failed read at
        # start-up was never retried. The start of the first failure is kept until a read works, so the retry's
        # wait for Home Assistant to finish starting still ends after HA_START_WAIT_SECONDS.
        if self.states_refresh_since is None:
            self.states_refresh_since = time.monotonic()
        self.states_refresh_pending = True
        self.states_refresh_retry_at = time.monotonic() + STATES_REFRESH_RETRY_SECONDS
        return False

    def get_states_websocket(self):
        """
        Read every state with the web socket's get_states command, the fallback when /api/states fails (#6622).

        :return: The list of states, or None if the web socket is not connected or the read failed.
        """
        if not self.websocket_active or not self.api_started:
            return None
        try:
            running_loop = asyncio.get_running_loop()
        except RuntimeError:
            running_loop = None
        if running_loop is not None and running_loop is self.ws_event_loop:
            # Waiting here would block socketLoop, the only thing that can send the command
            return None

        result_holder = self.queue_websocket_command("get_states", None, None, True)
        states = result_holder.get("response")
        if result_holder.get("success") and isinstance(states, list):
            return states
        self.log("Warn: Failed to read states over the web socket: {}".format(result_holder.get("error") or result_holder.get("ha_error") or "no reply"))
        return None

    def refresh_states_after_reconnect(self):
        """
        Re-read every state if a web socket reconnect asked for it and Home Assistant has finished starting (#6355).

        Home Assistant's API answers while integrations are still loading, when inverter sensors are
        missing or unavailable, so the read waits until /api/config reports RUNNING, for at most
        HA_START_WAIT_SECONDS from the reconnect so an /api/config that never answers usefully cannot hold
        it for ever. A failed read stays owed and is tried again once STATES_REFRESH_RETRY_SECONDS have passed.

        update_states() also owes a read when it fails, so a failed read at start-up is retried here too (#6622).

        :return: True if the states were re-read, so the caller should replan on them; otherwise False.
        """
        if not self.states_refresh_pending:
            return False
        if self.states_refresh_retry_at is not None and time.monotonic() < self.states_refresh_retry_at:
            return False
        waited = time.monotonic() - (self.states_refresh_since or 0)
        if waited < HA_START_WAIT_SECONDS and not self.ha_core_running():
            return False
        # Cleared before the read, so a reconnect during it asks for another
        self.states_refresh_pending = False
        try:
            refreshed = self.update_states()
        except Exception as e:
            self.log("Error: Failed to re-read Home Assistant states after a reconnect: {}".format(e))
            self.log("Error: " + traceback.format_exc())
            refreshed = False
            self.states_refresh_retry_at = time.monotonic() + STATES_REFRESH_RETRY_SECONDS
        if not refreshed:
            self.states_refresh_pending = True
        return refreshed

    def get_currency(self):
        """
        Return Home Assistant's own currency (Settings > General), an ISO 4217 code such as GBP, or None.

        Read once on first use rather than at start-up, as it is optional and only the web UI needs it.
        """
        now = time.monotonic()
        if not self.currency_read and self.ha_key and (self.currency_retry_after is None or now >= self.currency_retry_after):
            try:
                config = self.api_call("/api/config", silent=True, track_outage=False)
            except Exception as e:
                self.log("Warn: Could not read Home Assistant's currency setting: {}".format(e))
                config = None
            if isinstance(config, dict):
                self.currency_read = True
                if isinstance(config.get("currency"), str):
                    self.currency = config["currency"]
            else:
                # Home Assistant unreachable: try again later rather than losing the currency until restart
                self.currency_retry_after = now + 300
        return self.currency

    def ha_core_running(self):
        """
        Return True once Home Assistant reports it has finished starting.

        Its API answers while integrations are still loading, when inverter sensors are missing or
        unavailable, so a full state read is held until /api/config reports RUNNING. An answer without a
        usable state is taken as running, so an unexpected answer cannot hold the read for ever; no answer
        at all is not.
        """
        # A start-up probe, so a failure is not counted towards the Home Assistant outage limit. Untracked, a
        # request error (bad URL, redirect loop) is raised: waiting will not fix that, so the read goes ahead.
        try:
            config = self.api_call("/api/config", silent=True, track_outage=False)
        except HA_NOT_OUTAGE_ERRORS:
            return True
        if not isinstance(config, dict):
            return False
        state = config.get("state")
        if not isinstance(state, str) or not state.strip():
            return True
        return state.strip().upper() == "RUNNING"

    def get_history_window(self, sensor, start, end):
        """
        Fetch a single window of history for a sensor.

        :param sensor: The sensor to get the history for.
        :param start: Start of the window.
        :param end: End of the window.
        :return: The raw API response, or None.
        """
        res = self.api_call("/api/history/period/{}".format(start.strftime(TIME_FORMAT_HA)), {"filter_entity_id": sensor, "end_time": end.strftime(TIME_FORMAT_HA)})
        if isinstance(res, list) and len(res) > 0:
            return res
        return None

    def get_history(self, sensor, now, days=30, from_time=None, force_db=False, chunk_days=HISTORY_CHUNK_DAYS):
        """
        Get the history for a sensor from Home Assistant.

        Long windows are fetched in chunks so only one chunk's response body, decoded string
        and parsed objects are resident at a time rather than the whole window's. A 21 day
        window of a power sensor is tens of megabytes of JSON, and holding all three
        representations of it at once dominated the peak memory of a plan cycle.

        The exception is a chunked read that may have come back short (a chunk with data after an
        empty one, #6240): the window is fetched again in one request, which pays the whole-window
        peak that chunking avoids, alongside any history already gathered from the chunks before it.
        It happens only on windows longer than chunk_days, such as a cold read after a restart.

        :param sensor: The sensor to get the history for.
        :param now: Current time, the end of the window.
        :param days: How many days of history to fetch.
        :param from_time: Explicit window start, overriding days.
        :param force_db: Read from the database rather than Home Assistant.
        :param chunk_days: Maximum days per request; 0 or None fetches the window in one request.
        :return: The history for the sensor, oldest first, or None.
        """
        if not sensor:
            return None

        self.db_mirror_list[sensor.lower()] = True

        if (self.db_primary or force_db) and self.db_enable:
            return self.db_manager.get_history_db(sensor, now, days=days, from_time=from_time)

        if from_time:
            start = from_time
        else:
            start = now - timedelta(days=days)
        end = now

        if not chunk_days or (end - start) <= timedelta(days=chunk_days):
            return self.get_history_window(sensor, start, end)

        history = []
        cursor = start
        empty_chunk = None
        refetched = False
        while cursor < end:
            window_end = min(cursor + timedelta(days=chunk_days), end)
            res = self.get_history_window(sensor, cursor, window_end)
            if not res:
                if empty_chunk is None:
                    empty_chunk = (cursor, window_end)
            elif empty_chunk and not refetched:
                # Home Assistant answers an older bounded window with nothing, not an error, when its
                # check for states before that window fails, though one request ending now returns the
                # same days (#6240). Data after an empty chunk means this read may have come back short,
                # and a short read would be cached as complete, so fetch the window again in one request.
                refetched = True
                self.log("Info: History for {} came back empty for {} - {} but has later data, fetching the window in one request".format(sensor, empty_chunk[0], empty_chunk[1]))
                full = self.get_history_window(sensor, start, end)
                if full:
                    return full
                self.log("Warn: History for {} could not be fetched in one request, keeping the chunked history".format(sensor))
            if res:
                for item in res[0]:
                    # Home Assistant opens every window with the state in effect at start_time.
                    # For chunks after the first that instant is already covered by the previous
                    # chunk, and the synthesised record can land inside a gap in the recording
                    # where it would add a data point a single request never returns, changing
                    # how minute_data interpolates across that gap.
                    if cursor > start and item.get("last_updated") and str2time(item["last_updated"]) <= cursor:
                        continue
                    history.append(item)
            cursor = window_end

        return [history] if history else None

    async def set_state_external(self, entity_id, state, attributes=None):
        """
        Used for external changes to Predbat state data
        """
        if attributes is None:
            attributes = {}
        new_value = state
        new_state = {"entity_id": entity_id, "state": state, "attributes": attributes}
        old_value = self.get_state(entity_id)
        old_state = self.state_data.get(entity_id.lower(), None)

        # See if the modified entity is in the CONFIG_ITEMS list
        for item in self.base.CONFIG_ITEMS:
            if item.get("entity") == entity_id:
                old_value = item.get("value", "")
                step = item.get("step", 1)
                itemtype = item.get("type", "")
                if old_value is None:
                    old_value = item.get("default", "")
                if itemtype == "input_number" and step == 1:
                    old_value = int(old_value)
                if old_value != new_value:
                    service_data = {}
                    service_data["domain"] = itemtype
                    if itemtype == "switch":
                        service_data["service"] = "turn_on" if new_value else "turn_off"
                        service_data["service_data"] = {"entity_id": entity_id}
                    elif itemtype == "input_number":
                        service_data["service"] = "set_value"
                        service_data["service_data"] = {"entity_id": entity_id, "value": new_value}
                    elif itemtype == "select":
                        service_data["service"] = "select_option"
                        service_data["service_data"] = {"entity_id": entity_id, "option": new_value}
                    else:
                        continue

                    await self.base.trigger_callback(service_data)
                    return

        # Call back to Predbat handled entities
        domain = entity_id.split(".")[0] if "." in entity_id else ""
        service_data = {"domain": domain}
        if domain in ["switch", "input_boolean"]:
            # For toggle switches, check if value is 'on' or 'off'
            service_data["service"] = "turn_on" if new_value else "turn_off"
            service_data["service_data"] = {"entity_id": entity_id}
        elif domain in ["number", "input_number"]:
            service_data["service"] = "set_value"
            service_data["service_data"] = {"entity_id": entity_id, "value": new_value}
        elif domain in ["select", "input_select"]:
            service_data["service"] = "select_option"
            service_data["service_data"] = {"entity_id": entity_id, "option": new_value}
        elif domain == "input_datetime":
            value_str = str(new_value)
            current_attributes = old_state.get("attributes", {}) if old_state else {}
            has_date = current_attributes.get("has_date", None)
            has_time = current_attributes.get("has_time", None)
            service_data["service"] = "set_datetime"
            if has_date is True and has_time is False:
                service_data["service_data"] = {"entity_id": entity_id, "date": value_str}
            elif has_date is False and has_time is True:
                service_data["service_data"] = {"entity_id": entity_id, "time": value_str}
            elif has_date is True and has_time is True:
                service_data["service_data"] = {"entity_id": entity_id, "datetime": value_str}
            else:
                if ("T" in value_str) or (" " in value_str and ":" in value_str):
                    service_data["service_data"] = {"entity_id": entity_id, "datetime": value_str}
                elif ":" in value_str:
                    service_data["service_data"] = {"entity_id": entity_id, "time": value_str}
                else:
                    service_data["service_data"] = {"entity_id": entity_id, "date": value_str}
        elif domain == "input_text":
            value_str = str(new_value)
            service_data["service"] = "set_value"
            service_data["service_data"] = {"entity_id": entity_id, "value": value_str}
        else:
            service_data = None
        if service_data:
            await self.base.trigger_callback(service_data)
            return

        # If its not found then its a sensor and we can set the state directly
        self.set_state(entity_id, state, attributes)

        # Only trigger on value change or you get too many updates
        if (old_value is None) or (new_value != old_value):
            await self.base.trigger_watch_list(entity_id, attributes, old_state, new_state)

    def set_state(self, entity_id, state, attributes=None):
        """
        Set the state of an entity in Home Assistant.
        """
        if attributes is None:
            attributes = {}
        self.db_mirror_list[entity_id] = True

        if self.db_enable and (self.db_mirror_ha or self.db_primary):
            item = self.db_manager.set_state_db(entity_id, state, attributes)
            # Locally cache state until DB update happens
            self.update_state_item(item, entity_id, nodb=True)

        if self.ha_key:
            data = {"state": state}
            if attributes:
                data["attributes"] = attributes
                data["unrecorded_attributes"] = ["results"]
            self.api_call("/api/states/{}".format(entity_id), data, post=True)
            self.update_state(entity_id)

    def _is_owned_virtual_control(self, domain, data):
        """
        Return True if this service call targets only controls Predbat published itself.

        Every component control made with dashboard_item(..., app=...) is recorded in
        dashboard_index_app and published to HA as state only (POST /api/states), with no
        select/number/switch platform behind it. HA fires the call_service event for such an
        entity but then logs "Referenced entities ... are missing" because no platform owns it,
        so these writes are looped back to Predbat directly instead of going through HA.
        """
        if domain not in ("select", "number", "switch"):
            return False
        entities = data.get("entity_id")
        if not entities:
            return False
        if isinstance(entities, str):
            entities = [entities]
        elif not isinstance(entities, (list, tuple, set)):
            return False
        return all(entity_id in self.base.dashboard_index_app for entity_id in entities)

    def call_service_owned_control(self, domain, service, data):
        """
        Run a write to a Predbat-published control on a thread, waiting up to HA_SERVICE_CALL_TIMEOUT for it.

        Routing the write through Home Assistant used to wait for the handler: HA fires the call_service
        event before it runs the service and sends the websocket result after, and the socket loop ran the
        Predbat handler inline on that event. Since #3460 the socket loop runs the handler as a task, so that
        route returns once HA accepts the call, possibly before the handler has applied the value. Running
        the handler here keeps the guarantee that the caller waits for it, capped by the same timeout, and
        that a handler exception never reaches the caller. Returns the handler's result, or None
        (the websocket branch's failure value) if the handler raised or is still running at the timeout,
        in which case it is left to finish on its thread.
        """
        data_frame = {"domain": domain, "service": service, "service_data": data}
        outcome = {}

        def run_handler():
            """Thread body: run the handler on its own event loop and keep its result or exception."""
            try:
                outcome["result"] = asyncio.run(self.base.trigger_callback(data_frame))
            except Exception as e:
                outcome["error"] = e
                self.log("Warn: Service call {}/{} data {} failed: exception {}".format(domain, service, data, e))
                self.log("Warn: " + traceback.format_exc())

        thread = threading.Thread(target=run_handler, name="predbat-service-{}.{}".format(domain, service), daemon=True)
        thread.start()
        thread.join(timeout=HA_SERVICE_CALL_TIMEOUT)
        if thread.is_alive():
            self.log("Warn: Service call {}/{} data {} did not complete within {} seconds (timeout), leaving it to finish".format(domain, service, data, HA_SERVICE_CALL_TIMEOUT))
            return None
        if "error" in outcome:
            return None
        return outcome.get("result")

    def call_service(self, service, **kwargs):
        """
        Call a service in Home Assistant via Websocket
        or loopback to Predbat in standalone mode
        """
        data = {}
        for key in kwargs:
            data[key] = kwargs[key]
        if "/" in service:
            domain, service = service.split("/")
        elif "." in service:
            domain, service = service.split(".")
        else:
            domain = ""

        if self.websocket_active:
            if self._is_owned_virtual_control(domain, data):
                # A control Predbat published itself: HA has no platform for it, so run it here
                return self.call_service_owned_control(domain, service, data)
            return self.call_service_websocket_command(domain, service, data)
        else:
            # Loopback with no home assistant
            data_frame = {"domain": domain, "service": service, "service_data": data}
            return run_async(self.base.trigger_callback(data_frame))

    def delete_state(self, entity_id):
        """
        Delete a state from Home Assistant.
        """
        entity_id_lower = entity_id.lower()
        success = True
        if self.db_enable:
            success = self.db_manager is not None and self.db_manager.delete_state_db(entity_id_lower) is not None
        self.db_mirror_list.pop(entity_id, None)
        self.db_mirror_list.pop(entity_id_lower, None)
        self.state_data.pop(entity_id_lower, None)
        if self.ha_key:
            success = self.api_call("/api/states/{}".format(entity_id_lower), delete=True) is not None and success
        return success

    def outage_failure(self, timer, reason):
        """
        Record that Home Assistant could not be reached (restarting, 502, timeout, refused connection...) on one channel.

        This is expected for a few minutes whenever Home Assistant restarts, so it only becomes fatal once the
        outage has lasted HA_OUTAGE_LIMIT_SECONDS without a single successful contact (#5437, #5354).
        """
        result = timer.failure()
        if result == "started":
            self.log("Warn: Home Assistant is unavailable ({}), will keep retrying for up to {} minutes".format(reason, HA_OUTAGE_LIMIT_SECONDS // 60))
        elif result == "expired" and not self.fatal_error:
            self.log("Error: Home Assistant has been unavailable for {} minutes ({}), stopping".format(HA_OUTAGE_LIMIT_SECONDS // 60, reason))
            self.fatal_error_occurred()

    def outage_success(self, timer):
        """
        Record that Home Assistant answered on one channel, ending any outage in progress.
        """
        lasted = timer.success()
        if lasted is not None:
            self.log("Info: Home Assistant is available again after {} seconds".format(lasted))

    def ha_available(self):
        """
        Record that a REST call to Home Assistant worked.
        """
        self.outage_success(self.outage)
        self.auth_rejected = False
        self.auth_failures = 0

    def ha_unavailable(self, reason):
        """
        Record that a REST call could not reach Home Assistant.
        """
        self.outage_failure(self.outage, reason)

    def api_call(self, endpoint, data_in=None, post=False, core=True, silent=False, track_outage=True, delete=False):
        """
        Make an API call to Home Assistant.

        :param endpoint: The API endpoint to call.
        :param data_in: The data to send in the body of the request.
        :param post: True if this is a POST request, False for GET.
        :param delete: True if this is a DELETE request
        :param core: True is this is a call to HA Core, False if it is a Supervisor call
        :param silent: True if warning message from the API call is to be suppressed
        :param track_outage: False when the caller is already retrying for itself and the outage timer must not also give up (initialize)
        :return: The response from the API.
        """
        if core:
            url = self.ha_url + endpoint
            key = self.ha_key
        else:
            # make an API call to the Supervisor using the supervisor token
            url = "http://supervisor" + endpoint
            key = os.environ.get("SUPERVISOR_TOKEN", None)

        if key is None:
            return None

        headers = {
            "Authorization": "Bearer " + key,
            "Content-Type": "application/json",
            "Accept": "application/json",
        }
        track = core and track_outage
        self.last_api_status = None
        try:
            if delete:
                response = http_request("DELETE", url, headers=headers, timeout=TIMEOUT)
            elif post:
                if data_in:
                    response = http_post(url, headers=headers, json=data_in, timeout=TIMEOUT)
                else:
                    response = http_post(url, headers=headers, timeout=TIMEOUT)
            else:
                if data_in:
                    response = http_get(url, headers=headers, params=data_in, timeout=TIMEOUT)
                else:
                    response = http_get(url, headers=headers, timeout=TIMEOUT)
            self.last_api_status = response.status_code
            # Home Assistant is up but rejecting our key, which waiting will not fix
            auth_failed = core and response.status_code == 401
            if auth_failed:
                self.log("Error: Home Assistant rejected the ha_key (HTTP {}), please check your configuration of ha_key".format(response.status_code))
                self.auth_rejected = True
                self.auth_failures += 1
                if track:
                    self.outage_success(self.outage)  # it did answer
                if self.auth_failures >= 10:
                    self.log("Error: Too many rejected API calls, stopping")
                    self.fatal_error_occurred()
                return None
            if core and response.status_code in HA_RESTARTING_STATUSES:
                # A gateway in front of Home Assistant answering for it while it restarts, whatever the body says.
                # Checked even when not tracking, so initialize() keeps retrying rather than taking a JSON error body as ready.
                if not silent:
                    self.log("Warn: HTTP {} from {}".format(response.status_code, url))
                if track:
                    self.ha_unavailable("HTTP {} from {}".format(response.status_code, endpoint))
                return None
            if delete and response.status_code == 404:
                # Home Assistant answers 404 for a state it does not hold (never published, or gone with an HA restart).
                # The state is absent either way, so the delete has done its job - the same as a missing DB row.
                if track:
                    self.ha_available()
                return {}
            if delete and not 200 <= response.status_code < 300:
                if track:
                    self.ha_available()
                self.log("Warn: HTTP status {} deleting state from {}".format(response.status_code, url))
                return None
            data = {} if delete and not response.text else response.json()
            if track:
                self.ha_available()
        except HttpJSONDecodeError:
            if not silent:  # suppress warning message for call to get slug id from supervisor because in docker installs this will always error (no supervisor)
                detail = ""
                if not 200 <= response.status_code < 300:
                    # The error body is Home Assistant's (or a proxy's) own reason, which the status alone does not give (#6622)
                    body = " ".join(response.text[: HA_ERROR_BODY_LOG_CHARS * 4].split())[:HA_ERROR_BODY_LOG_CHARS]
                    if body:
                        detail = ": {}".format(body)
                self.log("Warn: Failed to decode response {} from {}{}".format(response, url, detail))
            if track:
                self.ha_unavailable("bad response from {}".format(endpoint))
            data = None
        except HttpTimeout:
            if not silent:
                self.log("Warn: Timeout from {}".format(url))
            if track:
                self.ha_unavailable("timeout from {}".format(endpoint))
            data = None
        except HttpConnectionError as e:
            if not silent:
                self.log("Warn: Connection error from {}: {}".format(url, e))
            if track:
                self.ha_unavailable("connection error from {}".format(endpoint))
            data = None
        except HA_NOT_OUTAGE_ERRORS as e:
            # Not an outage and waiting will not fix it: initialize() lets it fail at once naming the real problem,
            # while at runtime one bad call is logged and dropped rather than aborting the whole update cycle
            if not track_outage:
                raise
            if not silent:
                self.log("Warn: Request error from {}: {}".format(url, e))
            data = None

        return data
