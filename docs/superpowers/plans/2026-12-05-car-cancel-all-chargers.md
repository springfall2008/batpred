# Cancel Car Slots for Every Charger Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** With `car_charging_cancel_for_export` on, every car's slots can be cancelled. Ohme, Hypervolt, Zappi and GivEnergy chargers hold their car off. A per-car `binary_sensor.predbat_car_charging_cancelled` lets users automate any other charger.

**Architecture:**
- `Plan.car_cancellable_cars()` returns all cars, less guest cars published by the charger components.
- `Output.publish_car_plan()` publishes the new sensor.
- Each charger component implements the existing force-hold hooks in `car_charger_control.py`: `charger_control_can_force_hold`, `_force_pause`, `_force_stopped`, `_force_resume` and `_force_handed_back`.

**Tech Stack:** Python 3, the Predbat test harness (`coverage/`), MkDocs.

**Spec:** `docs/superpowers/specs/2026-12-05-car-cancel-all-chargers-design.md`

## Global Constraints

- The branch `feat/car-cancel-all-chargers` is stacked on `feat/car-cancel-export-rate` (PR #6538). The PR targets that branch until #6538 merges.
- Run GitNexus `impact` before editing each symbol. Warn on HIGH or CRITICAL. Run `detect_changes` before each commit.
- Docstrings on every new function, British English, line length 250.
- Run tests from `coverage/` with the main checkout's venv, `source ../../../coverage/venv/bin/activate`, saving output to a file and grepping it.
- Every hook keeps the contract in `car_charger_control.py:910-935`:
  - `force_pause(handle, saved)` takes one step and returns a JSON-serialisable dict with no secrets; `saved` is None on the first call.
  - A step on a charger whose state is unknown this cycle raises `ChargerControlDeferred`.
  - A hand-back undoes only what the hold did.
- No change to Wallbox, the threshold, or the buy-back price.

## Review Focus

- **A charger the user had paused or stopped before the hold** stays paused or stopped after the hand-back. Tests: `*_force_hold_leaves_a_user_stop_alone` in Tasks 3–5.
- **A hold saved across a restart:** every `saved` dict survives `json.dumps`/`json.loads` and still drives the resume. Tests: `*_force_saved_is_json` in Tasks 3–6.
- **Guest charging switched on mid-hold:** the existing hold hands back, which is existing behaviour, and the car stops being cancellable. Test: `test_guest_car_not_cancellable` (Task 1).
- **An Octopus-led car on a charger Predbat cannot hold,** with the switch on: its slots are cancellable and the sensor turns on. This is the release-note behaviour change. Tests: `test_every_car_cancellable` (Task 1) and `test_cancelled_sensor_state` (Task 2).
- **A second car:** the sensor publishes `_1` with that car's own windows only. Test: `test_cancelled_sensor_per_car` (Task 2).

---

### Task 1: Every car cancellable; guest cars excluded

**Files:**
- Modify: `apps/predbat/plan.py`, `car_cancellable_cars()` (about line 763)
- Modify: `apps/predbat/car_charger_control.py`, `charger_control_publish_holdable()` (line 1009) and the line after it that clears it (about 1034)
- Modify: `apps/predbat/predbat.py`: initialise `self.car_charging_guest = {}` next to `car_force_holdable`
- Test: `apps/predbat/tests/test_car_cancel.py`, `apps/predbat/tests/test_car_charger_control.py`

**Interfaces:**
- Produces:
  - `base.car_charging_guest: dict[int, str]`, mapping a car to the component name while its guest charging is on.
  - `Plan.car_cancellable_cars() -> set[int]`: `{0..num_cars-1} - set(car_charging_guest)` with the switch on, else `set()`.

- [ ] **Step 1: Impact analysis.** `impact` on `car_cancellable_cars` and `charger_control_publish_holdable` (upstream). Report both.
- [ ] **Step 2: Write the failing tests.**

```python
def test_every_car_cancellable(my_predbat):
    # num_cars 3, car_planned_by_predbat {0}, car_force_holdable {}, car_charging_guest {}, switch on
    assert my_predbat.car_cancellable_cars() == {0, 1, 2}
    # switch off
    assert my_predbat.car_cancellable_cars() == set()

def test_guest_car_not_cancellable(my_predbat):
    # num_cars 2, car_charging_guest {1: "Fake"}, switch on
    assert my_predbat.car_cancellable_cars() == {0}
```

- Update `test_car_cancellable_cars`: it expects `{0, 1}` from planned plus holdable. With `num_cars` 2 it still gives `{0, 1}`, so set `num_cars` 3 and expect `{0, 1, 2}`.
- Update `test_neither_car_never_cancelled` to the new behaviour: rename it `test_neither_car_now_cancelled` and assert the slot is cancellable and cancelled. Keep its plan scenario.
- In `test_car_charger_control.py`, add `test_guest_published_and_cleared`. With `FakeComponent`, `component.charger_control_guest = True`, run `charger_control_force_hold_tick(now)`, then:
  - `component.base.car_charging_guest == {0: component.charger_control_log_name}`;
  - after setting guest False and ticking again, it is `{}`;
  - after `charger_control_stopped()` it is `{}`.
- Register every new test in its module's runner.

- [ ] **Step 3: Run the tests and see them fail.** `python3 ../apps/predbat/unit_test.py --test car_cancel --test car_charger_control`. Expected: an assertion fails in `test_every_car_cancellable` (`{0}` returned).
- [ ] **Step 4: Implement.**
  - In `charger_control_publish_holdable(wanted, chargers, car_count)`, maintain `base.car_charging_guest` alongside `car_force_holdable` under the same lock. For each served car, set it to this component's name when `self.charger_control_guest` is true, otherwise delete it if this component owns it. Drop this component's cars that are no longer served. Tolerate a base without the attribute, as the existing code does for `car_force_holdable`.
  - Update the `car_cancellable_cars` docstring.
- [ ] **Step 5: Run the tests and see them pass.** Same command. Expected: both pass. Also run `--test wallbox`, which publishes holdable.
- [ ] **Step 6: Commit.** Run `detect_changes`, then commit `feat(car): every car's slots may be cancelled for an export, except a guest's`.

---

### Task 2: The cancelled sensor

**Files:**
- Modify: `apps/predbat/output.py`, `publish_car_plan()` (lines 284–389)
- Test: `apps/predbat/tests/test_car_cancel.py`, next to the `_publish_scenario` tests

**Interfaces:**
- Produces the entity `binary_sensor.<prefix>_car_charging_cancelled<postfix>`, where postfix is `""` for car 0 and `"_<n>"` after that.
  - State: `on` iff some `(start, end)` in `self.car_cancelled_for_export.get(car_n, [])` has `start <= minutes_now < end`.
  - Attributes:
    - `cancelled_for_export`: the same list as the slot sensor;
    - `next_start` and `next_end`: `time_abs_str` of the first window with `end > minutes_now` (using `start_orig` where the slot has one, as the slot sensor does), else None;
    - `friendly_name`: `"Predbat car charging cancelled" + postfix`;
    - `icon`: `"mdi:car-off"`.

- [ ] **Step 1: Impact analysis.** `impact` on `publish_car_plan` (upstream). Report it.
- [ ] **Step 2: Write the failing tests.**

```python
def test_cancelled_sensor_state(my_predbat):
    # _publish_scenario(export_over=(30, 60)): before slot A (now) -> off, next_start == time_abs_str(base+30)
    # set minutes_now = base + 40, publish again -> on, next_end == time_abs_str(base+60)
    # cancelled_for_export attribute equals the slot sensor's

def test_cancelled_sensor_switch_off(my_predbat):
    # _publish_scenario(export_over=(30, 60), switch=False): state off, cancelled_for_export == [], next_start None

def test_cancelled_sensor_per_car(my_predbat):
    # two cars, only car 1's slot under an export: car 0's sensor off with [] ; car 1's "_1" sensor lists the window
```

- Add a `_cancelled_sensor(my_predbat, postfix="")` helper, like `_sensor`.
- For the 2-car test, extend `PUBLISH_NAMES` handling or save and restore `num_cars` and `car_charging_slots` locally. A slot sensor for car 1 needs `car_charging_slots[1]`.
- Register the new tests in the runner.

- [ ] **Step 3: Run the tests and see them fail.** `--test car_cancel`. Expected: a `KeyError` on the new entity.
- [ ] **Step 4: Implement.** In the per-car loop, after the slot sensor is published, publish the new sensor in both branches (with live slots and without). Build the windows from `self.car_cancelled_for_export.get(car_n, [])`, using the matching slot's `start_orig` for display as `cancelled_for_export` does.
- [ ] **Step 5: Run the tests and see them pass.** `--test car_cancel --test output` (check `--list` for any output/publish test names). Expected: pass.
- [ ] **Step 6: Commit.** Run `detect_changes`, then commit `feat(car): binary_sensor.predbat_car_charging_cancelled for automations`.

---

### Task 3: Ohme force hold

**Files:**
- Modify: `apps/predbat/ohme.py`: add the five hooks after `charger_control_hand_to_octopus` (about line 485)
- Test: `apps/predbat/tests/test_ohme.py`, following its existing component construction, with a fake client recording `async_pause_charge` and `async_resume_charge`

**Interfaces:**
- Consumes `charger_mode()`, which returns a `ChargerMode` or None, and `client.status`, a `ChargerStatus`.
- `saved = {"was_paused": bool}`.

| Hook | Behaviour |
|---|---|
| `can_force_hold(client)` | True |
| `force_pause(client, saved)` | First call (`saved` not a dict holding `"was_paused"`): return `{"was_paused": charger_mode() is ChargerMode.PAUSED}` and send nothing. Later calls: if not already stopped, `await client.async_pause_charge()`; return `saved`. If `charger_mode()` is None (no session read), raise `ChargerControlDeferred`. |
| `force_stopped(client, saved)` | `charger_mode() is ChargerMode.PAUSED` or `client.status in (UNPLUGGED, FINISHED)` |
| `force_resume(client, saved)` | If `saved.get("was_paused") is False` and the mode is PAUSED: `async_resume_charge()` |
| `force_handed_back(client, saved)` | `saved.get("was_paused") is not False or charger_mode() is not ChargerMode.PAUSED` |

- [ ] **Step 1: Impact analysis.** `impact` on the `OhmeAPI` class, or whichever class holds `charger_control_send`.
- [ ] **Step 2: Write the failing tests.**
  - `test_ohme_force_hold_pauses_then_resumes`: the first call sends nothing; the second sends `pause_charge`; stopped once the mode is PAUSED; resume sends `resume_charge`; handed back once it is not paused.
  - `test_ohme_force_hold_leaves_a_user_stop_alone`: `was_paused` True, so resume sends nothing and it is handed back at once.
  - `test_ohme_force_saved_is_json`: `json.loads(json.dumps(saved)) == saved`.
  - `test_ohme_force_unknown_mode_defers`: raises `ChargerControlDeferred`.
- [ ] **Step 3: Run the tests and see them fail.** `--test ohme`. Expected: the base hook's default of no pause fails the assertions.
- [ ] **Step 4: Implement the hooks per the table.**
- [ ] **Step 5: Run the tests and see them pass.** `--test ohme --test car_charger_control`.
- [ ] **Step 6: Commit.** Run `detect_changes`, then commit `feat(ohme): hold the charger off for a slot cancelled for an export`.

---

### Task 4: Hypervolt force hold

**Files:**
- Modify: `apps/predbat/hypervolt.py`: add the hooks after `charger_control_hand_to_octopus` (about line 1390)
- Test: `apps/predbat/tests/test_hypervolt.py`, using `_make_component` and the queued-command pattern of `test_control_stops_outside_window`

**Interfaces:**
- `saved = {"release_state": <str or None>}`.

| Hook | Behaviour |
|---|---|
| `can_force_hold(charger)` | `bool(self.automatic) and bool(self.car_order)` |
| `force_pause(charger, saved)` | If stale (`is_stale(charger, time.time())`), raise `ChargerControlDeferred`. First call: return `{"release_state": charger.release_state}` and send nothing. Later calls: if `charger.release_state != "released"`, `await self.send_command(charger, release_command(False))`. Do not add to `released_by_predbat`, which is Predbat-led control's own record. |
| `force_stopped(charger, saved)` | Not stale and `release_state == "released"` |
| `force_resume(charger, saved)` | If `saved.get("release_state") == "default"` and the charger is now `"released"`: `send_command(charger, release_command(True))`. Stale raises `ChargerControlDeferred`. |
| `force_handed_back(charger, saved)` | `saved.get("release_state") != "default" or charger.release_state == "default"` |

- [ ] **Step 1: Impact analysis.** `impact` on `charger_control_send` in hypervolt.py, for context.
- [ ] **Step 2: Write the failing tests.**
  - `test_hypervolt_force_hold_stops_then_releases`
  - `test_hypervolt_force_hold_leaves_a_user_stop_alone`: `release_state` was `"released"` before, so no release goes out after.
  - `test_hypervolt_force_hold_needs_automatic`
  - `test_hypervolt_force_saved_is_json`
  - `test_hypervolt_force_stale_defers`
- [ ] **Steps 3–5: Red, implement, green.** `--test hypervolt`.
- [ ] **Step 6: Commit.** `feat(hypervolt): hold the charger off for a slot cancelled for an export`.

---

### Task 5: myenergi Zappi force hold

**Files:**
- Modify: `apps/predbat/myenergi.py`: add the hooks after `charger_control_release` (about line 1297)
- Test: `apps/predbat/tests/test_myenergi.py`, using `_make_component` and the fake transport's `set_mode` records (around line 241)

**Interfaces:**
- `saved = {"mode": <zappi mode str>}`.

| Hook | Behaviour |
|---|---|
| `can_force_hold(device)` | `bool(self.automatic and self.automatic_zappi)` |
| `force_pause(device, saved)` | If not `charger_control_connected(device)` (not read this poll), raise `ChargerControlDeferred`. First call: return `{"mode": device.mode}` and send nothing. Later calls: if `device.mode != ZAPPI_MODE_STOPPED`, `await self.transport.set_mode(device, ZAPPI_MODE_STOPPED)`. |
| `force_stopped(device, saved)` | Read this poll and `device.mode == ZAPPI_MODE_STOPPED` |
| `force_resume(device, saved)` | The target is `saved["mode"]`. If it is not in `ZAPPI_MODE_TO_CLOUD`, or is `ZAPPI_MODE_CHARGING` (Fast), use `ZAPPI_MODE_RELEASE`. If `saved.get("mode") == ZAPPI_MODE_STOPPED`, do nothing. If the device's mode differs from the target: `set_mode(device, target)`. Not read this poll raises `ChargerControlDeferred`. |
| `force_handed_back(device, saved)` | `saved.get("mode") in (None, ZAPPI_MODE_STOPPED) or device.mode != ZAPPI_MODE_STOPPED` |

- [ ] **Step 1: Impact analysis.** `impact` on `charger_control_send` in myenergi.py.
- [ ] **Step 2: Write the failing tests.**
  - `test_zappi_force_hold_stops_then_restores_mode` (Eco+ before, Eco+ after)
  - `test_zappi_force_hold_never_restores_fast` (Fast before, Eco+ after)
  - `test_zappi_force_hold_leaves_a_user_stop_alone`
  - `test_zappi_force_hold_needs_automatic`
  - `test_zappi_force_saved_is_json`
  - `test_zappi_force_unpolled_defers`
- [ ] **Steps 3–5: Red, implement, green.** `--test myenergi`.
- [ ] **Step 6: Commit.** `feat(myenergi): hold a Zappi off for a slot cancelled for an export`.

---

### Task 6: GivEnergy Cloud EV charger force hold

**Files:**
- Modify: `apps/predbat/gecloud.py`: add the hooks after `charger_control_release_one` (about line 3052)
- Test: `apps/predbat/tests/test_ge_cloud.py`, following its EVC command tests (`async_send_evc_command` fakes)

**Interfaces:**
- `saved = {}`, as there is nothing to restore.

| Hook | Behaviour |
|---|---|
| `can_force_hold(uuid)` | `bool(self.automatic)` |
| `force_pause(uuid, saved)` | If `self.evc_charging_now(uuid)`: send `EVC_COMMAND_STOP`. A None result raises `EVCCommandFailed`, as `charger_control_send` does. Return `saved or {}`. |
| `force_stopped(uuid, saved)` | `not self.evc_charging_now(uuid)` and the status is known (not None) |
| `force_resume(uuid, saved)` | Nothing (the spec's accepted builder's call) |
| `force_handed_back(uuid, saved)` | True |

- [ ] **Step 1: Impact analysis.** `impact` on `charger_control_send` in gecloud.py.
- [ ] **Step 2: Write the failing tests.**
  - `test_gecloud_evc_force_hold_stops_and_restops`: a charging status sends stop; stopped once the status is preparing; a later charging status sends stop again.
  - `test_gecloud_evc_force_hold_resume_sends_nothing`
  - `test_gecloud_evc_force_hold_needs_automatic`
  - `test_gecloud_evc_force_saved_is_json`
- [ ] **Steps 3–5: Red, implement, green.** `--test ge_cloud` (check `--list` for the exact name).
- [ ] **Step 6: Commit.** `feat(gecloud): hold an EV charger off for a slot cancelled for an export`.

---

### Task 7: Documentation and full verification

**Files:**
- Modify: `docs/car-charging.md`, "Cancelling a car slot for an export" (about lines 1105–1165)
- Modify: `docs/components.md`: the Ohme, Hypervolt, myenergi and GivEnergy Cloud sections, plus the Wallbox note at about line 1353
- Modify: `docs/customisation.md` (the switch's line, about 369)

- [ ] **Step 1: Write the docs.**
  - "Which slots can be cancelled" becomes every car. The two exclusions are a car at its charge limit and a guest car.
  - Add a subsection, "Holding the charger off", with a table of charger against driver:

    | Charger | Predbat-led | Octopus-led | Tested on real hardware |
    |---|---|---|---|
    | Wallbox | Predbat leaves the slot out | OCPP off + pause | Octopus-led: yes |
    | Ohme | slot left out | pause / resume | no |
    | Hypervolt | slot left out | stop / release | no |
    | Zappi | slot left out | Stopped / previous mode | no |
    | GivEnergy charger | slot left out | stop-charge, repeated; no hand-back command | no |
    | Any other charger | your automation on the slot sensor | your automation on the cancelled sensor | n/a |

    - Say each "no" plainly: Octopus may override the stop, or may not restart the charge after the hand-back.
    - Ask users to report results.
  - Document `binary_sensor.predbat_car_charging_cancelled`, its attributes, and a YAML automation example (on → pause the charger, off → resume).
  - State what happens with the switch on and no automation: the car charges anyway while the battery exports. Say that this is a change for existing users, who must add the automation or turn the switch off.
  - `components.md`: one short "Holding the charger off for an export" note per charger, linking to the car-charging section.
- [ ] **Step 2: Run the checks.** `source ../../coverage/venv/bin/activate && python3 -m pre_commit run --all-files`, run from the worktree root. Expected: every hook Passed. Then run `python3 ../apps/predbat/unit_test.py --jobs auto --quick` from `coverage/`. Expected: all pass.
- [ ] **Step 3: Commit.** Run `detect_changes` against `feat/car-cancel-export-rate`, then commit `docs(car): cancel for every charger, the cancelled sensor, and what is untested`.
