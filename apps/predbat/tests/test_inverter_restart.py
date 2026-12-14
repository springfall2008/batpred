# -----------------------------------------------------------------------------
# Predbat Home Battery System
# Copyright Trefor Southwell 2026 - All Rights Reserved
# This application maybe used for personal use only and not for commercial use
# -----------------------------------------------------------------------------
"""Tests for the inverter restart policy (inverter_restart.py), Execute.check_inverter_restart() and Inverter.restart_inverter()."""

from types import SimpleNamespace

from inverter import Inverter
from inverter_restart import ACTION_GIVE_UP, ACTION_RESTART, RESTART_COOLDOWN_S, RESTART_FAILURES, RESTART_WINDOW_S, SETTLE_S, InverterRestartPolicy

T0 = 1_800_000_000.0
HOUR = 3600


def fail(policy, times, inverter_id=0):
    """Feed failures at the given times and return the decision after each one."""
    decisions = []
    for at in times:
        policy.note_failure(inverter_id, at)
        decisions.append(policy.decide(inverter_id, at))
    return decisions


def check(condition, message):
    """Print an error and return True when condition is false."""
    if not condition:
        print("ERROR: " + message)
        return True
    return False


def test_restart_after_threshold():
    """Fewer than RESTART_FAILURES failures do nothing; the next one inside the window asks for a restart."""
    policy = InverterRestartPolicy()
    decisions = fail(policy, [T0 + n * 600 for n in range(RESTART_FAILURES)])
    failed = check(decisions[:-1] == [None] * (RESTART_FAILURES - 1), "restart asked for before the threshold: {}".format(decisions))
    failed |= check(decisions[-1] == ACTION_RESTART, "no restart at the threshold: {}".format(decisions))
    return failed


def test_window_excludes_old_failures():
    """Failures spread wider than the window never add up to a restart."""
    policy = InverterRestartPolicy()
    spacing = RESTART_WINDOW_S // (RESTART_FAILURES - 1) + 60
    decisions = fail(policy, [T0 + n * spacing for n in range(RESTART_FAILURES + 2)])
    return check(ACTION_RESTART not in decisions, "failures outside the window led to a restart: {}".format(decisions))


def test_failures_are_per_inverter():
    """Failures on one inverter do not count towards another."""
    policy = InverterRestartPolicy()
    for n in range(RESTART_FAILURES - 1):
        policy.note_failure(1, T0 + n * 60)
    policy.note_failure(0, T0 + 600)
    return check(policy.decide(0, T0 + 600) is None and policy.decide(1, T0 + 600) is None, "failures leaked between inverters")


def test_settle_ignores_the_reboot():
    """Failures in the settle time after a restart are the reboot itself and do not count."""
    policy = InverterRestartPolicy()
    policy.record_restart(0, T0)
    decisions = fail(policy, [T0 + 60 * n for n in range(1, RESTART_FAILURES + 2)])
    failed = check(decisions == [None] * len(decisions), "reboot failures counted: {}".format(decisions))
    failed |= check(policy.evidence_count(0, T0 + 600) == 0, "settle failures counted as evidence")
    return failed


def test_give_up_when_restart_did_not_help():
    """Failures back after the settle time, inside the cooldown, mean give up once - then stay quiet, never restart."""
    policy = InverterRestartPolicy()
    policy.record_restart(0, T0)
    start = T0 + SETTLE_S + 60
    decisions = fail(policy, [start + n * 600 for n in range(RESTART_FAILURES + 3)])
    failed = check(decisions.count(ACTION_GIVE_UP) == 1, "expected exactly one give up: {}".format(decisions))
    failed |= check(ACTION_RESTART not in decisions, "restarted again inside the cooldown: {}".format(decisions))
    failed |= check(0 in policy.gave_up, "give up not recorded")
    return failed


def test_give_up_clears_after_quiet_day():
    """A given-up inverter can be restarted again only after a whole cooldown with no failures."""
    policy = InverterRestartPolicy()
    policy.record_restart(0, T0)
    start = T0 + SETTLE_S + 60
    fail(policy, [start + n * 600 for n in range(RESTART_FAILURES)])
    last_failure = start + (RESTART_FAILURES - 1) * 600
    # Still inside a day of the last failure: nothing, even with new failures
    failed = check(policy.decide(0, last_failure + RESTART_COOLDOWN_S - 60) is None, "given up cleared while failures were recent")
    # A quiet day later the failures have aged out and the next burst restarts it
    quiet = last_failure + RESTART_COOLDOWN_S + 60
    failed |= check(policy.decide(0, quiet) is None, "decided something with no failures")
    failed |= check(0 not in policy.gave_up, "give up not cleared after a quiet day")
    decisions = fail(policy, [quiet + n * 600 for n in range(RESTART_FAILURES)])
    failed |= check(decisions[-1] == ACTION_RESTART, "no restart after the give up cleared: {}".format(decisions))
    return failed


def test_restart_again_after_cooldown():
    """A restart that helped (no failures after it) allows another restart once the cooldown has passed."""
    policy = InverterRestartPolicy()
    policy.record_restart(0, T0)
    later = T0 + RESTART_COOLDOWN_S + HOUR
    decisions = fail(policy, [later + n * 600 for n in range(RESTART_FAILURES)])
    return check(decisions[-1] == ACTION_RESTART, "no restart a day after a restart that worked: {}".format(decisions))


def test_state_round_trip():
    """state() and restore() carry the restart history across a restart of Predbat; garbage is ignored."""
    policy = InverterRestartPolicy()
    policy.record_restart(0, T0)
    policy.gave_up[1] = T0 + 5
    restored = InverterRestartPolicy()
    failed = check(restored.restore(policy.state()), "restore of a valid state refused")
    failed |= check(restored.last_restart == {0: T0} and restored.gave_up == {1: T0 + 5} and restored.total == 1, "restore lost data: {}".format(restored.state()))
    # A restored restart still blocks a second one inside the cooldown
    start = T0 + SETTLE_S + 60
    decisions = fail(restored, [start + n * 600 for n in range(RESTART_FAILURES)])
    failed |= check(decisions[-1] == ACTION_GIVE_UP, "restored history did not block a second restart: {}".format(decisions))

    junk = InverterRestartPolicy()
    failed |= check(not junk.restore(None) and not junk.restored, "None restored")
    failed |= check(junk.restore({"last_restart": {"x": "y", "2": "not a time"}, "gave_up": "nonsense", "total": "many"}), "partly bad state refused")
    failed |= check(junk.last_restart == {} and junk.gave_up == {} and junk.total == 0, "bad entries restored: {}".format(junk.state()))
    return failed


class FakeInverter:
    """Stands in for an Inverter: records restart requests and returns a chosen result."""

    def __init__(self, inverter_id=0, result=True):
        """No restarts yet."""
        self.id = inverter_id
        self.result = result
        self.reasons = []

    def restart_inverter(self, reason):
        """Record the request and return the configured result."""
        self.reasons.append(reason)
        return self.result


class EngineHarness:
    """Sets up my_predbat for check_inverter_restart() and puts everything back afterwards."""

    def __init__(self, my_predbat, enabled=True, entity="switch.inverter_restart"):
        """Fresh policy, the switch and config as asked, and notifications captured."""
        self.my_predbat = my_predbat
        self.saved_policy = my_predbat.inverter_restart_policy
        self.saved_arg = my_predbat.args.get("inverter_restart", None)
        self.saved_read_only = my_predbat.set_read_only
        self.saved_notify = my_predbat.call_notify
        self.saved_enabled = my_predbat.get_arg("inverter_auto_restart", False)
        self.notes = []
        # What the restore reads back for the inverter_restarts entity, keyed by attribute (None is the state): nothing by default
        self.saved_entity = {}
        self.original_load = my_predbat.load_previous_value_from_ha
        my_predbat.load_previous_value_from_ha = self.load
        my_predbat.inverter_restart_policy = InverterRestartPolicy()
        my_predbat.args["inverter_restart"] = [entity] if entity else None
        my_predbat.set_read_only = False
        my_predbat.call_notify = lambda message: self.notes.append(message) or True
        my_predbat.expose_config("inverter_auto_restart", enabled)
        my_predbat.dashboard_values.pop(my_predbat.prefix + ".inverter_restarts", None)

    def load(self, entity, attribute=None):
        """Answer the restore's reads of the inverter_restarts entity from saved_entity, and defer anything else."""
        if entity == self.my_predbat.prefix + ".inverter_restarts":
            return self.saved_entity.get(attribute)
        return self.original_load(entity, attribute=attribute)

    def close(self):
        """Restore what __init__ changed."""
        my_predbat = self.my_predbat
        my_predbat.load_previous_value_from_ha = self.original_load
        my_predbat.inverter_restart_policy = self.saved_policy
        if self.saved_arg is None:
            my_predbat.args.pop("inverter_restart", None)
        else:
            my_predbat.args["inverter_restart"] = self.saved_arg
        my_predbat.set_read_only = self.saved_read_only
        my_predbat.call_notify = self.saved_notify
        my_predbat.expose_config("inverter_auto_restart", self.saved_enabled)
        my_predbat.dashboard_values.pop(my_predbat.prefix + ".inverter_restarts", None)

    def failures(self, inverter, count, start=T0, spacing=600):
        """Report count failures and return the actions taken."""
        return [self.my_predbat.check_inverter_restart(inverter, start + n * spacing) for n in range(count)]


def test_engine_disabled(my_predbat):
    """With inverter_auto_restart off nothing is restarted, but the failures are still counted."""
    harness = EngineHarness(my_predbat, enabled=False)
    try:
        inverter = FakeInverter()
        actions = harness.failures(inverter, RESTART_FAILURES + 1)
        failed = check(actions == [None] * len(actions) and not inverter.reasons, "restarted while disabled: {}".format(actions))
        failed |= check(len(my_predbat.inverter_restart_policy.failures.get(0, [])) == RESTART_FAILURES + 1, "failures not counted while disabled")
        return failed
    finally:
        harness.close()


def test_engine_no_switch(my_predbat):
    """An inverter with no inverter_restart switch is never restarted."""
    harness = EngineHarness(my_predbat, entity=None)
    try:
        inverter = FakeInverter()
        actions = harness.failures(inverter, RESTART_FAILURES + 1)
        return check(not inverter.reasons and ACTION_RESTART not in actions, "restarted with no switch: {}".format(actions))
    finally:
        harness.close()


def test_engine_read_only(my_predbat):
    """Read-only mode never restarts an inverter."""
    harness = EngineHarness(my_predbat)
    try:
        my_predbat.set_read_only = True
        inverter = FakeInverter()
        harness.failures(inverter, RESTART_FAILURES + 1)
        return check(not inverter.reasons, "restarted in read-only mode")
    finally:
        harness.close()


def test_engine_restarts_once_and_publishes(my_predbat):
    """At the threshold the inverter is restarted once, the history is published and a notification sent; the reboot's own failures change nothing."""
    harness = EngineHarness(my_predbat)
    try:
        inverter = FakeInverter()
        actions = harness.failures(inverter, RESTART_FAILURES)
        failed = check(actions[-1] == ACTION_RESTART and len(inverter.reasons) == 1, "no single restart at the threshold: {} {}".format(actions, inverter.reasons))
        failed |= check("{} control failures".format(RESTART_FAILURES) in inverter.reasons[0] if inverter.reasons else False, "reason does not give the failure count: {}".format(inverter.reasons))
        item = my_predbat.dashboard_values.get(my_predbat.prefix + ".inverter_restarts")
        failed |= check(item is not None and item["state"] == 1, "restart count not published: {}".format(item))
        if item is not None:
            failed |= check(item["attributes"].get("last_restart") == {"0": T0 + (RESTART_FAILURES - 1) * 600}, "last restart not published: {}".format(item["attributes"]))
        failed |= check(len(harness.notes) == 1 and "restarted inverter 0" in harness.notes[0], "no restart notification: {}".format(harness.notes))
        # The reboot fails whatever slot is running: those failures neither restart nor give up
        restart_at = T0 + (RESTART_FAILURES - 1) * 600
        more = harness.failures(inverter, RESTART_FAILURES + 1, start=restart_at + 60, spacing=60)
        failed |= check(more == [None] * len(more) and len(inverter.reasons) == 1, "reboot failures acted on: {}".format(more))
        return failed
    finally:
        harness.close()


def test_engine_gives_up_and_notifies(my_predbat):
    """Failures back after a restart give up with one notification and no second restart."""
    harness = EngineHarness(my_predbat)
    try:
        inverter = FakeInverter()
        harness.failures(inverter, RESTART_FAILURES)
        restart_at = T0 + (RESTART_FAILURES - 1) * 600
        later = harness.failures(inverter, RESTART_FAILURES + 2, start=restart_at + SETTLE_S + 60)
        failed = check(later.count(ACTION_GIVE_UP) == 1 and ACTION_RESTART not in later, "expected one give up and no restart: {}".format(later))
        failed |= check(len(inverter.reasons) == 1, "restarted a second time: {}".format(inverter.reasons))
        failed |= check(len(harness.notes) == 2 and "still failing" in harness.notes[1], "no give-up notification: {}".format(harness.notes))
        item = my_predbat.dashboard_values.get(my_predbat.prefix + ".inverter_restarts")
        failed |= check(item is not None and "0" in item["attributes"].get("gave_up", {}), "give up not published: {}".format(item))
        return failed
    finally:
        harness.close()


def test_engine_failed_press_not_recorded(my_predbat):
    """A restart that could not be sent is not recorded, so the next failure tries again."""
    harness = EngineHarness(my_predbat)
    try:
        inverter = FakeInverter(result=False)
        actions = harness.failures(inverter, RESTART_FAILURES + 1)
        failed = check(ACTION_RESTART not in actions, "a failed press reported as a restart: {}".format(actions))
        failed |= check(len(inverter.reasons) == 2 and my_predbat.inverter_restart_policy.total == 0, "failed press recorded or not retried: {} total {}".format(inverter.reasons, my_predbat.inverter_restart_policy.total))
        failed |= check(not harness.notes, "notified about a restart that was not sent")
        return failed
    finally:
        harness.close()


def test_engine_restores_history(my_predbat):
    """A restart published before Predbat restarted still blocks a second one: the history is read back from the entity."""
    harness = EngineHarness(my_predbat)
    try:
        restart_at = T0 - HOUR
        harness.saved_entity = {None: "1", "last_restart": {"0": restart_at}, "gave_up": {}}
        inverter = FakeInverter()
        actions = harness.failures(inverter, RESTART_FAILURES)
        failed = check(my_predbat.inverter_restart_policy.restored, "history not restored")
        failed |= check(actions[-1] == ACTION_GIVE_UP and not inverter.reasons, "restarted again within a day of a restart before Predbat restarted: {}".format(actions))
        return failed
    finally:
        harness.close()


def test_inverter_restart_inverter():
    """Inverter.restart_inverter() presses the inverter_restart switch, and refuses with no switch or in read-only mode."""
    logs = []
    presses = []
    args = {"inverter_restart": ["switch.inv0_restart", None]}
    base = SimpleNamespace(set_read_only=False, log=logs.append, get_arg=lambda arg, default=None, indirect=True, index=None: (args.get(arg) or [default] * 2)[index])

    def make(inverter_id):
        """An Inverter shell with just what restart_inverter() uses."""
        inverter = Inverter.__new__(Inverter)
        inverter.id = inverter_id
        inverter.base = base
        inverter._press_single_toggle_button = lambda entity_id: presses.append(entity_id) or True
        return inverter

    failed = check(make(0).restart_inverter("test") is True and presses == ["switch.inv0_restart"], "switch not pressed: {}".format(presses))
    presses.clear()
    failed |= check(make(1).restart_inverter("test") is False and not presses, "restarted an inverter with no switch")
    base.set_read_only = True
    failed |= check(make(0).restart_inverter("test") is False and not presses, "restarted in read-only mode")
    return failed


def test_engine_give_up_clears_after_quiet_day(my_predbat):
    """Through the engine, which counts each failure before deciding: a quiet day after a give up lets the next burst restart the inverter again."""
    harness = EngineHarness(my_predbat)
    try:
        inverter = FakeInverter()
        harness.failures(inverter, RESTART_FAILURES)
        restart_at = T0 + (RESTART_FAILURES - 1) * 600
        later = harness.failures(inverter, RESTART_FAILURES, start=restart_at + SETTLE_S + 60)
        failed = check(later[-1] == ACTION_GIVE_UP, "did not give up: {}".format(later))
        last_failure = restart_at + SETTLE_S + 60 + (RESTART_FAILURES - 1) * 600
        quiet = last_failure + RESTART_COOLDOWN_S + 60
        again = harness.failures(inverter, RESTART_FAILURES, start=quiet)
        failed |= check(again[-1] == ACTION_RESTART, "no restart after a quiet day: {}".format(again))
        failed |= check(len(inverter.reasons) == 2, "expected a second restart: {}".format(inverter.reasons))
        failed |= check(0 not in my_predbat.inverter_restart_policy.gave_up, "give up not cleared: {}".format(my_predbat.inverter_restart_policy.gave_up))
        return failed
    finally:
        harness.close()


def test_engine_give_up_holds_while_failing(my_predbat):
    """A given-up inverter that keeps failing, never a whole day apart, is never restarted again."""
    harness = EngineHarness(my_predbat)
    try:
        inverter = FakeInverter()
        harness.failures(inverter, RESTART_FAILURES)
        restart_at = T0 + (RESTART_FAILURES - 1) * 600
        harness.failures(inverter, RESTART_FAILURES, start=restart_at + SETTLE_S + 60)
        last_failure = restart_at + SETTLE_S + 60 + (RESTART_FAILURES - 1) * 600
        # One failure every 20 hours for a week, then a burst: never a quiet day, so never restarted
        sparse = harness.failures(inverter, 8, start=last_failure + 20 * HOUR, spacing=20 * HOUR)
        burst = harness.failures(inverter, RESTART_FAILURES, start=last_failure + 9 * 20 * HOUR)
        failed = check(ACTION_RESTART not in sparse + burst, "restarted while still failing: {} {}".format(sparse, burst))
        failed |= check(len(inverter.reasons) == 1, "restarted a second time: {}".format(inverter.reasons))
        failed |= check(0 in my_predbat.inverter_restart_policy.gave_up, "give up cleared without a quiet day")
        return failed
    finally:
        harness.close()


def run_inverter_restart_tests(my_predbat):
    """Run the inverter restart tests; returns True on failure."""
    failed = False
    for name, fn in [
        ("restart_after_threshold", test_restart_after_threshold),
        ("window_excludes_old_failures", test_window_excludes_old_failures),
        ("failures_are_per_inverter", test_failures_are_per_inverter),
        ("settle_ignores_the_reboot", test_settle_ignores_the_reboot),
        ("give_up_when_restart_did_not_help", test_give_up_when_restart_did_not_help),
        ("give_up_clears_after_quiet_day", test_give_up_clears_after_quiet_day),
        ("restart_again_after_cooldown", test_restart_again_after_cooldown),
        ("state_round_trip", test_state_round_trip),
        ("inverter_restart_inverter", test_inverter_restart_inverter),
    ]:
        print("**** inverter_restart: {} ****".format(name))
        if fn():
            print("ERROR: inverter_restart test {} failed".format(name))
            failed = True
    for name, fn in [
        ("engine_disabled", test_engine_disabled),
        ("engine_no_switch", test_engine_no_switch),
        ("engine_read_only", test_engine_read_only),
        ("engine_restarts_once_and_publishes", test_engine_restarts_once_and_publishes),
        ("engine_gives_up_and_notifies", test_engine_gives_up_and_notifies),
        ("engine_give_up_clears_after_quiet_day", test_engine_give_up_clears_after_quiet_day),
        ("engine_give_up_holds_while_failing", test_engine_give_up_holds_while_failing),
        ("engine_failed_press_not_recorded", test_engine_failed_press_not_recorded),
        ("engine_restores_history", test_engine_restores_history),
    ]:
        print("**** inverter_restart: {} ****".format(name))
        if fn(my_predbat):
            print("ERROR: inverter_restart test {} failed".format(name))
            failed = True
    return failed
