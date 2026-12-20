# -----------------------------------------------------------------------------
# Predbat Home Battery System
# Copyright Trefor Southwell 2026 - All Rights Reserved
# This application maybe used for personal use only and not for commercial use
# -----------------------------------------------------------------------------
# Inverter restart policy - decide when restarting an inverter may clear repeated control failures
# -----------------------------------------------------------------------------

"""Decide when to restart an inverter that keeps ignoring Predbat's commands, and when to stop trying.

Some inverters get into a state where they accept every setting yet will not move the battery until
they are restarted. The control failure monitor (control_monitor.py) sees this as one failed slot
after another. Restarting the inverter is a heavy action - it drops off the network for a few
minutes - so this policy is deliberately sparing:

- Restart only after RESTART_FAILURES failures on that inverter within RESTART_WINDOW_S.
- At most one restart per inverter per RESTART_COOLDOWN_S.
- Failures within SETTLE_S of a restart are ignored: the reboot itself fails whatever slot is running.
- If the failures come back after a restart, the restart did not help, so give up (notify instead) and
  do not restart again until the inverter has gone RESTART_COOLDOWN_S with no failures at all.

Failures are fed in with note_failure() from any detector (the control failure monitor today), so a
later detector can share the same limits. This module has no engine dependencies so it can be tested
standalone.
"""

# Failures on one inverter, inside RESTART_WINDOW_S, that justify a restart
RESTART_FAILURES = 3
# The window those failures must fall in (seconds)
RESTART_WINDOW_S = 6 * 3600
# At most one restart per inverter in this time (seconds); also how long an inverter must go without failures before a gave-up state clears
RESTART_COOLDOWN_S = 24 * 3600
# Failures this soon after a restart are the reboot itself, not evidence (seconds)
SETTLE_S = 30 * 60

ACTION_RESTART = "restart"
ACTION_GIVE_UP = "give_up"


class InverterRestartPolicy:
    """Per-inverter failure counts and restart history, and the decision taken from them."""

    def __init__(self):
        """Start with no failures, no restarts and nothing restored."""
        # inverter id -> failure times (epoch seconds), pruned to RESTART_COOLDOWN_S
        self.failures = {}
        # inverter id -> time of the last restart Predbat asked for
        self.last_restart = {}
        # inverter id -> time Predbat gave up restarting it (the restart did not help)
        self.gave_up = {}
        # Count of restarts asked for, across restarts of Predbat
        self.total = 0
        self.restored = False

    def note_failure(self, inverter_id, now):
        """Record one control failure on an inverter at epoch seconds now."""
        # Judge the quiet spell before this failure is added, or the failure being reported would always break it
        self._clear_give_up_if_quiet(inverter_id, now)
        self.failures.setdefault(inverter_id, []).append(now)
        self._prune(inverter_id, now)

    def _clear_give_up_if_quiet(self, inverter_id, now):
        """Clear a give-up once the inverter has gone RESTART_COOLDOWN_S since the give-up and since its last recorded failure."""
        given_up_at = self.gave_up.get(inverter_id)
        if given_up_at is None:
            return
        quiet_since = max([given_up_at] + self.failures.get(inverter_id, []))
        if now - quiet_since >= RESTART_COOLDOWN_S:
            self.gave_up.pop(inverter_id, None)

    def _prune(self, inverter_id, now):
        """Forget failures older than RESTART_COOLDOWN_S, the longest span any rule looks back over."""
        times = [at for at in self.failures.get(inverter_id, []) if now - at < RESTART_COOLDOWN_S]
        if times:
            self.failures[inverter_id] = times
        else:
            self.failures.pop(inverter_id, None)

    def _evidence(self, inverter_id, now):
        """The failures that count towards a restart: inside the window and not caused by the last restart."""
        restarted_at = self.last_restart.get(inverter_id)
        counted = []
        for at in self.failures.get(inverter_id, []):
            if now - at >= RESTART_WINDOW_S:
                continue
            if restarted_at is not None and at < restarted_at + SETTLE_S:
                continue
            counted.append(at)
        return counted

    def decide(self, inverter_id, now):
        """
        Return what to do about an inverter now: ACTION_RESTART, ACTION_GIVE_UP or None.

        ACTION_GIVE_UP is returned once, when failures come back after a restart; the caller notifies.
        While given up nothing is returned until the inverter goes RESTART_COOLDOWN_S with no failures:
        note_failure() clears the give-up when the failure it records ends such a quiet spell.
        """
        self._prune(inverter_id, now)
        self._clear_give_up_if_quiet(inverter_id, now)
        if inverter_id in self.gave_up:
            return None

        if len(self._evidence(inverter_id, now)) < RESTART_FAILURES:
            return None

        restarted_at = self.last_restart.get(inverter_id)
        if restarted_at is not None and now - restarted_at < RESTART_COOLDOWN_S:
            # Failing again after a restart: restarting did not fix it
            self.gave_up[inverter_id] = now
            return ACTION_GIVE_UP
        return ACTION_RESTART

    def record_restart(self, inverter_id, now):
        """Record that a restart was requested, so the cooldown and settle time start now."""
        self.last_restart[inverter_id] = now
        self.total += 1

    def evidence_count(self, inverter_id, now):
        """How many failures currently count towards a restart of this inverter."""
        return len(self._evidence(inverter_id, now))

    def state(self):
        """The restart history as a dict of plain values, for publishing as entity attributes (restore() reads it back)."""
        return {
            "last_restart": {str(key): value for key, value in self.last_restart.items()},
            "gave_up": {str(key): value for key, value in self.gave_up.items()},
            "total": self.total,
        }

    def restore(self, saved):
        """
        Restore the restart history published by state(), so a restart of Predbat cannot restart an inverter twice in a cooldown.

        Failure times are not restored: the failures that led to a restart are already behind it, and new ones arrive from the monitor.
        Anything that does not parse is ignored. Returns True once something usable (or an empty history) has been read.
        """
        if not isinstance(saved, dict):
            return False

        def times(value):
            """Inverter id -> epoch seconds, skipping entries that are not numbers."""
            result = {}
            if isinstance(value, dict):
                for key, at in value.items():
                    try:
                        result[int(key)] = float(at)
                    except (TypeError, ValueError):
                        continue
            return result

        self.last_restart.update(times(saved.get("last_restart")))
        self.gave_up.update(times(saved.get("gave_up")))
        try:
            self.total = max(self.total, int(saved.get("total", 0)))
        except (TypeError, ValueError):
            pass
        self.restored = True
        return True
