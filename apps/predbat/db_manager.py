# -----------------------------------------------------------------------------
# Predbat Home Battery System
# Copyright Trefor Southwell 2026 - All Rights Reserved
# This application maybe used for personal use only and not for commercial use
# -----------------------------------------------------------------------------
# Database Manager for Predbat Home Battery System
# This module handles all SQL Lite database operations.
# -----------------------------------------------------------------------------


"""Async database manager with IPC queue.

Wraps DatabaseEngine in an async-safe ComponentBase with thread-bridged
IPC queue for database operations. Ensures thread-safe access to SQLite
from multiple async contexts.
"""

from datetime import datetime, timezone
import asyncio
import inspect
import time
import traceback
import threading
from db_engine import DatabaseEngine, TIME_FORMAT_DB
from component_base import ComponentBase

IPC_TIMEOUT = 60.0  # Seconds to wait for IPC response


class DatabaseManager(ComponentBase):
    """Async database manager with IPC queue.

    Wraps DatabaseEngine in thread-bridged IPC for async-safe database
    operations. Processes get_history, set_state, delete_state,
    get_all_entities, and get_state commands from the queue.
    """

    def initialize(self, db_enable, db_days):
        self.db_days = db_days
        self.db_queue = []
        self.queue_id = 0
        self.queue_results = {}
        self.sync_event = threading.Event()
        self.async_event = asyncio.Event()
        self.return_event = threading.Event()
        self.api_started = False
        self.last_success_timestamp = None
        self.last_commit_time = datetime.now(timezone.utc)

    def bridge_event(self, loop):
        """
        This function runs in a separate thread to bridge the event loop and the database manager.
        It waits for the sync_event to be set and then sets the async_event to notify the main loop.
        This allows the database manager to process commands asynchronously.
        """
        while not self.api_stop:
            self.sync_event.wait()
            self.sync_event.clear()  # Clear the event to allow the loop to continue
            self.wake_loop(loop)
        # stop() sets api_stop before it signals, so this thread can see api_stop and exit before that
        # signal arrives. Wake the main loop once more so it sees api_stop too, rather than waiting forever.
        self.wake_loop(loop)

    def wake_loop(self, loop):
        """
        Set async_event on the database loop from this thread. Once start() has returned the loop may
        already be closed, and then there is nothing left to wake.
        """
        try:
            loop.call_soon_threadsafe(self.async_event.set)
        except RuntimeError:
            pass

    async def start(self):
        """
        Initialise the database and clean up old data
        """

        self.db_engine = DatabaseEngine(self.base, self.db_days)

        loop = asyncio.get_running_loop()

        # Start the bridge in a thread
        threading.Thread(target=self.bridge_event, args=(loop,), daemon=True).start()

        self.log("db_manager: Started")
        self.api_started = True

        while not self.api_stop:
            if not self.db_queue:
                await self.async_event.wait()
                self.async_event.clear()
                continue
            else:
                item = self.db_queue.pop(0)

            try:
                queue_id, command, info = item[0], item[1], item[2]
                if command == "get_history":
                    history = self.get_history_from_engine(info)
                    self.queue_results[queue_id] = history
                    self.return_event.set()  # Notify that the result is ready
                elif command == "set_state":
                    self.db_engine._set_state_db(info["entity_id"], info["state"], info["attributes"], timestamp=info["timestamp"])
                elif command == "delete_state":
                    deleted = self.db_engine._delete_state_db(info["entity_id"])
                    self.db_engine._commit_db()
                    self.last_commit_time = datetime.now(timezone.utc)
                    self.queue_results[queue_id] = deleted
                    self.return_event.set()  # Notify that the result is ready
                elif command == "get_all_entities":
                    entities = self.db_engine._get_all_entities_db()
                    self.queue_results[queue_id] = entities
                    self.return_event.set()  # Notify that the result is ready
                elif command == "get_state":
                    state = self.db_engine._get_state_db(info["entity_id"])
                    self.queue_results[queue_id] = state
                    self.return_event.set()  # Notify that the result is ready

                # Commit if the queue is empty and at least 5 seconds have passed since last commit
                if not self.db_queue:
                    now = datetime.now(timezone.utc)
                    if self.last_commit_time is None or (now - self.last_commit_time).total_seconds() >= 5.0:
                        if hasattr(self.db_engine, "_commit_db"):
                            self.db_engine._commit_db()
                            self.last_commit_time = now
                self.last_success_timestamp = datetime.now(timezone.utc)

            except Exception as e:
                self.log(f"Error in database thread: {e}")
                self.log("Error: " + traceback.format_exc())

        if hasattr(self.db_engine, "_commit_db"):
            self.db_engine._commit_db()
        self.db_engine._close()
        self.log("db_manager: Stopped cleanly")
        self.api_started = False

    def send_via_ipc(self, command, info, expect_response=False):
        """
        Send a command to the database manager thread via IPC
        """
        queue_id = self.queue_id
        self.queue_id += 1
        self.db_queue.append((queue_id, command, info))
        self.return_event.clear()  # Clear the event before waiting
        self.sync_event.set()  # Notify the thread to process the queue

        if expect_response:
            count = 0.0
            while (queue_id not in self.queue_results) and count < IPC_TIMEOUT:
                self.return_event.wait(0.1)
                if queue_id not in self.queue_results:
                    time.sleep(0.1)  # Wait a bit before checking again
                count += 0.1
            if queue_id in self.queue_results:
                result = self.queue_results[queue_id]
                del self.queue_results[queue_id]
                return result
            else:
                self.log("Error: No response received for command '{}' after waiting".format(command))
                return None
        return None

    async def stop(self):
        """
        Close the database connection
        """
        self.api_started = False
        self.api_stop = True
        loop = asyncio.get_event_loop()
        await loop.run_in_executor(None, self.send_via_ipc, "stop", {}, False)
        self.log("db_manager: stop command sent")

    def get_state_db(self, entity_id):
        """
        Get entity current state but run it from the DB thread
        """
        # Queue the request using IPC and wait for the result

        result = self.send_via_ipc("get_state", {"entity_id": entity_id}, expect_response=True)
        return result

    def get_all_entities_db(self):
        """
        Get all entity names from the SQLLite database but run it from the DB thread
        """
        # Queue the request using IPC and wait for the result

        result = self.send_via_ipc("get_all_entities", {}, expect_response=True)
        return result

    def delete_state_db(self, entity_id):
        """
        Delete an entity's current state through the DB thread.
        """
        return self.send_via_ipc("delete_state", {"entity_id": entity_id}, expect_response=True)

    def set_state_db(self, entity_id, state, attributes, timestamp=None):
        if timestamp is not None:
            now_utc = timestamp
        else:
            now_utc = self.now_utc_exact

        # Convert time to GMT+0, refusing a naive stamp rather than guessing it is host-local time
        if now_utc.utcoffset() is None:
            raise ValueError("set_state_db needs a timezone-aware timestamp, got {}".format(now_utc))
        now_utc = now_utc.astimezone(timezone.utc).replace(tzinfo=None)
        self.send_via_ipc("set_state", {"entity_id": entity_id, "state": state, "attributes": attributes, "timestamp": now_utc})

        item = {"last_changed": now_utc.strftime(TIME_FORMAT_DB), "state": state, "attributes": attributes}
        return item

    def get_history_db(self, sensor, now, days=30, from_time=None):
        """
        Get history but run it from the DB thread

        from_time, when given, is the window start and overrides days (HAHistory's refresh asks
        only for what is newer than its last sample).
        """
        # Queue the request using IPC and wait for the result
        result = self.send_via_ipc("get_history", {"sensor": sensor, "now": now, "days": days, "from_time": from_time}, expect_response=True)
        return result

    def get_history_from_engine(self, info):
        """
        Run a queued get_history request against the database engine (DB thread only).

        from_time is passed only to an engine whose _get_history_db accepts it. A replacement
        engine written before it existed would raise TypeError, and an exception here posts no
        result, so the caller would wait out IPC_TIMEOUT on every refresh. Without it the engine
        reads the whole days window, a superset the caller already de-duplicates.
        """
        from_time = info.get("from_time")
        if from_time is not None and self.engine_accepts_from_time():
            return self.db_engine._get_history_db(info["sensor"], info["now"], info["days"], from_time=from_time)
        return self.db_engine._get_history_db(info["sensor"], info["now"], info["days"])

    def engine_accepts_from_time(self):
        """
        True when the database engine's _get_history_db takes a from_time argument (checked once per engine).
        """
        engine = self.db_engine
        if getattr(self, "from_time_engine", None) is not engine:
            try:
                parameters = inspect.signature(engine._get_history_db).parameters
                accepts = "from_time" in parameters or any(p.kind == inspect.Parameter.VAR_KEYWORD for p in parameters.values())
            except (TypeError, ValueError):
                accepts = False
            self.from_time_engine = engine
            self.from_time_supported = accepts
        return self.from_time_supported
