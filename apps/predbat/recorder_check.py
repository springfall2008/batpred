# -----------------------------------------------------------------------------
# Predbat Home Battery System
# Copyright Trefor Southwell 2026 - All Rights Reserved
# This application maybe used for personal use only and not for commercial use
# -----------------------------------------------------------------------------
# fmt off
# pylint: disable=consider-using-f-string
# pylint: disable=line-too-long
# pylint: disable=attribute-defined-outside-init

"""Check that Home Assistant's recorder records the entities Predbat reads history from (#6288).

Every entity Predbat reads history from is noted by get_history_wrapper(), apart from the reads of
whatever entity a user or agent asks about (the web entity pages and charts, and the agent tools). After
the first plan cycle, and then once a day, Home Assistant is asked about each one with the
recorder/entity_options/get web socket command (Home Assistant 2026.7 and later), which answers from the
recorder's own include and exclude settings. Each entity it doesn't record is logged as a warning.

Asking the recorder's filter replaces guessing from history reads: an empty read can't tell an entity the
recorder doesn't record from a change it hasn't written yet, or from one whose rows have been purged.
Home Assistant before 2026.7 doesn't know the command, so the check is skipped there, as it is when
Predbat reads history from its own database (db_primary).
"""

import time
from datetime import timedelta
from utils import is_entity_id

# How often the check runs once it has run after the first plan cycle
RECORDER_CHECK_INTERVAL_HOURS = 24
# After Home Assistant didn't answer, the check runs again this much sooner than the full interval
RECORDER_CHECK_RETRY_HOURS = 1
# The check runs on the plan cycle's thread and stops once it has taken this long, so a slow Home Assistant
# holds up a cycle by seconds at most. A healthy one answers each question in milliseconds, and any entity
# not reached is asked again an hour later
RECORDER_CHECK_BUDGET_SECONDS = 10
# How long one question waits for Home Assistant's answer, at most (and never past the budget)
RECORDER_CHECK_TIMEOUT = 5


class RecorderCheck:
    """Notes the entities Predbat reads history from, and checks Home Assistant's recorder records them (#6288)."""

    def note_history_read(self, entity_id):
        """
        Note an entity Predbat reads history from, for the recorder check.

        :param entity_id: The entity read.
        """
        if is_entity_id(entity_id):
            # Lower case, as Home Assistant's history and state reads accept any case but the recorder command
            # rejects an entity id with capitals (#6288). Under the lock, as web pages read history from their
            # own threads while the check copies the set
            with self.recorder_check_lock:
                self.recorder_check_entities.add(entity_id.lower())

    def recorder_check(self, now=None):
        """Run the recorder check when it is due: after the first plan cycle, then daily. It never raises."""
        try:
            self.recorder_check_run(now or self.now_utc)
        except Exception as e:
            self.log("Warn: Recorder check: failed: {}".format(e))

    def recorder_check_run(self, now):
        """
        Ask Home Assistant's recorder about every entity noted so far, when the check is due, and log what it finds.

        :param now: The current time, which sets when the check is next due.
        """
        last = self.recorder_check_last
        if last is not None and (now - last) < timedelta(hours=RECORDER_CHECK_INTERVAL_HOURS):
            return
        if not self.recorder_check_entities:
            # Nothing read yet
            return
        # Set first, so whatever fails below is retried in a day, not every cycle
        self.recorder_check_last = now
        ha_interface = self.ha_interface
        if not ha_interface or not ha_interface.ha_key:
            # No Home Assistant to ask
            return
        if ha_interface.db_primary and ha_interface.db_enable:
            self.log("Info: Recorder check: skipped, as Predbat reads history from its own database (db_primary)")
            return

        retry = list(self.recorder_check_retry)
        self.recorder_check_retry = []
        if retry:
            # A retry asks only about the entities the last check didn't reach, so its warnings aren't repeated
            entities = retry
        else:
            with self.recorder_check_lock:
                entities = sorted(self.recorder_check_entities)
        not_recorded = []
        unknown = []
        unchecked = []
        started = time.monotonic()
        for index, entity_id in enumerate(entities):
            remaining = RECORDER_CHECK_BUDGET_SECONDS - (time.monotonic() - started)
            if remaining <= 0:
                unchecked = entities[index:]
                break
            recorded, reason = ha_interface.recorder_records_entity(entity_id, timeout=min(RECORDER_CHECK_TIMEOUT, remaining))
            if recorded is None:
                if reason == "unsupported":
                    self.log("Info: Recorder check: skipped, as Home Assistant can't say which entities its recorder records: it needs Home Assistant 2026.7 or later, with the recorder running")
                    return
                if reason == "unauthorized":
                    self.log("Info: Recorder check: skipped, as Home Assistant only tells an admin user which entities its recorder records, and ha_key belongs to a user who isn't an admin")
                    return
                if reason == "no_answer":
                    unchecked = entities[index:]
                    break
                # A definite answer that a retry won't change (e.g. an entity id Home Assistant rejects): skip just this entity
                unknown.append("{} ({})".format(entity_id, reason))
                continue
            if not recorded:
                not_recorded.append(entity_id)

        for entity_id in not_recorded:
            self.log("Warn: Recorder check: Home Assistant's recorder doesn't record {}, so Predbat can't read its history. Add it to the recorder's include settings, or take it off the exclude settings (see the Predbat FAQ)".format(entity_id))
        if unknown:
            self.log("Info: Recorder check: Home Assistant couldn't say whether its recorder records {}".format(", ".join(unknown)))
        checked = len(entities) - len(unchecked)
        if unchecked:
            # Try again in an hour rather than a day, as Home Assistant may have been restarting; only the rest are asked about then
            self.recorder_check_retry = unchecked
            self.recorder_check_last = now - timedelta(hours=RECORDER_CHECK_INTERVAL_HOURS - RECORDER_CHECK_RETRY_HOURS)
            self.log("Info: Recorder check: Home Assistant didn't answer in time; {} of {} entities checked, {} left for a check in {} hour".format(checked, len(entities), len(unchecked), RECORDER_CHECK_RETRY_HOURS))
        elif not not_recorded and not unknown and not retry:
            # Not after a retry, which asked about only some entities and may follow warnings about others
            self.log("Info: Recorder check: all {} entities Predbat reads history from are recorded by Home Assistant".format(len(entities)))
        elif retry and not not_recorded and not unknown:
            self.log("Info: Recorder check: the {} entities left from the last check are recorded by Home Assistant".format(len(entities)))
