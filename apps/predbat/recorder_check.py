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
# No more entities are asked about once the check has taken this long, so a slow Home Assistant can't hold up a cycle for long
RECORDER_CHECK_BUDGET_SECONDS = 60


class RecorderCheck:
    """Notes the entities Predbat reads history from, and checks Home Assistant's recorder records them (#6288)."""

    def note_history_read(self, entity_id):
        """
        Note an entity Predbat reads history from, for the recorder check.

        :param entity_id: The entity read.
        """
        if is_entity_id(entity_id):
            # Under the lock, as web pages read history from their own threads while the check copies the set
            with self.recorder_check_lock:
                self.recorder_check_entities.add(entity_id)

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
        ha_interface = self.ha_interface
        if not ha_interface or not ha_interface.ha_key or not self.recorder_check_entities:
            # No Home Assistant to ask, or nothing read from it yet
            return
        self.recorder_check_last = now
        if ha_interface.db_primary and ha_interface.db_enable:
            self.log("Info: Recorder check: skipped, as Predbat reads history from its own database (db_primary)")
            return

        with self.recorder_check_lock:
            entities = sorted(self.recorder_check_entities)
        not_recorded = []
        unchecked = []
        started = time.monotonic()
        for index, entity_id in enumerate(entities):
            if time.monotonic() - started > RECORDER_CHECK_BUDGET_SECONDS:
                unchecked = entities[index:]
                break
            recorded, reason = ha_interface.recorder_records_entity(entity_id)
            if recorded is None:
                if reason == "unsupported":
                    self.log("Info: Recorder check: skipped, as Home Assistant is older than 2026.7 and can't say which entities its recorder records")
                    return
                if reason == "unauthorized":
                    self.log("Info: Recorder check: skipped, as Home Assistant only tells an admin user which entities its recorder records, and ha_key belongs to a user who isn't an admin")
                    return
                self.log("Info: Recorder check: Home Assistant didn't answer for {} ({})".format(entity_id, reason))
                unchecked = entities[index:]
                break
            if not recorded:
                not_recorded.append(entity_id)

        for entity_id in not_recorded:
            self.log("Warn: Recorder check: Home Assistant's recorder doesn't record {}, so Predbat can't read its history. Add it to the recorder's include settings, or take it off the exclude settings (see the Predbat FAQ)".format(entity_id))
        checked = len(entities) - len(unchecked)
        if unchecked:
            # Try again in an hour rather than a day: Home Assistant may have been restarting
            self.recorder_check_last = now - timedelta(hours=RECORDER_CHECK_INTERVAL_HOURS - RECORDER_CHECK_RETRY_HOURS)
            self.log("Info: Recorder check: {} of {} entities read for history checked; {} left for a check in {} hour".format(checked, len(entities), len(unchecked), RECORDER_CHECK_RETRY_HOURS))
        elif not not_recorded:
            self.log("Info: Recorder check: all {} entities Predbat reads history from are recorded by Home Assistant".format(len(entities)))
