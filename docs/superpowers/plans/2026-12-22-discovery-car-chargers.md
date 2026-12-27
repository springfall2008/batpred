# Car chargers through discovery: Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** A home with several chargers has all of them in Predbat's car lists, each driven from its own car's plan, with
every integration's automatic configuration rules unchanged, and `num_cars` managed by discovery.

**Architecture:** Pure functions in a new `car_bindings.py` order the reported chargers and work out the car settings. The coordinator
runs them as a second, separate pass inside `configure()` and keeps a `{device_id: car}` map. `CarChargerControl` and the Hub read that map
in place of a charger's position. Each integration then swaps its own writes for an opt-in.

**Tech Stack:** Python 3, Predbat component framework, `coordinator.py`, the repo's own test runner.

**Spec:** `docs/superpowers/specs/2026-12-22-discovery-car-chargers-design.md`

## Pull requests

| PR | Tasks | Branch |
| --- | --- | --- |
| 1 | 1 to 4: the coordinator, control, Wallbox and Hypervolt | `feat/car-charger-discovery` |
| 2 | 5: myenergi and GivEnergy Cloud | `feat/car-charger-discovery-2` |
| 3 | 6 to 8: the Hub, Ohme, AlphaESS and Sigenergy | `feat/car-charger-discovery-3` |

Batch C (#6900, #6903, #6905) comes first: the code named below is as it is on `feat/hanchu-discovery`. Each PR is cut from the one before, or
from `main` once that has merged. Pushing a branch and opening a PR need the maintainer's go-ahead.

## Global Constraints

- Line length 256 (Black), 250 (Flake8). A docstring on every new function and class (`interrogate` 100%).
- British English (CSpell `en-gb`); new words go in `.cspell/custom-dictionary-workspace.txt`. `lower_case_with_underscores` names.
- Run GitNexus `impact` (upstream) before editing an existing symbol and `detect_changes` before each commit. Tell the maintainer about a HIGH
  or CRITICAL result before going on.
- Tests run from `coverage/` with output saved to a file, then read:
  `PATH=<main checkout>/coverage/venv/bin:$PATH python3 ../apps/predbat/unit_test.py --test <name> > <scratch>/<name>.log 2>&1`.
- `git add` a new file before running pre-commit. No bare `git stash`. Commits end with a `Co-Authored-By` line for the model that wrote them.
- The coordinator writes only `car_charging_planned`, `car_charging_plugged`, `car_charging_now`, `car_charging_energy`,
  `car_charging_power` and `num_cars`. It never writes `car_charging_soc` or any `octopus_*` setting.
- Order: Ohme first, then component name (the registry name, such as `gecloud`), then the integration's own order.
- With one integration, the settings equal what it writes today, apart from `num_cars` and hand-wired cars. A single value and a list of that one
  value count as equal.
- `num_cars` is raised to the number of chargers, never lowered, and never past `PREDBAT_MAX_CARS` (8). A value in `apps.yaml` is a minimum. The same for every integration.
- Octopus and Kraken go on raising `num_cars` for their own cars. Neither file is edited.
- A failure in the car pass must not undo the inverter pass, nor the reverse.
- With no coordinator an integration logs once
  `"Warn: <name>: automatic configuration needs the discovery coordinator, which is not available - no charger is configured"` and writes nothing.
  A command-line harness attaches `CoordinatorHarness`, as `gecloud.py` does.

## Review Focus

1. A held charger (stopped by Predbat) whose number changes, or which loses its car: it is released or re-driven, never stranded.
   Pinned by `test_number_change_keeps_a_held_charger_recoverable` (Task 3).
2. After a restart the slot sensors still show the last run's plan, which may be another charger's: nothing is started or stopped from it.
   Pinned by `test_no_command_before_a_newer_plan` (Task 3).
3. One charger on an account cannot be read at start-up: the others keep their numbers. Pinned by
   `test_unread_charger_keeps_its_number` (Task 4).
4. `num_cars` in `apps.yaml` is text, missing or 0: it is raised without an exception. Pinned by `test_num_cars_values` (Task 1).
5. A hand-wired car after the chargers, with some of its sensors missing: what is there is kept, and nothing else moves.
   Pinned by `test_hand_wired_car_kept` (Task 1).
6. The user's own `car_charging_energy` also lists a heat pump: they still get today's warning naming what was dropped.
   Pinned by `test_replaced_energy_still_warns` (Task 2).

---

### Task 1: Ordering chargers and working out the settings

**Files:**

- Create: `apps/predbat/car_bindings.py`, `apps/predbat/tests/test_car_bindings.py`
- Modify: `apps/predbat/unit_test.py` (register `("car_bindings", run_car_bindings_tests, "Discovery car bindings: charger order and car settings", False)`)

**Interfaces:**

- Consumes: `MIN_SERIAL_LENGTH`, `CONNECTION_ORDER` from `bindings.py`; `PREDBAT_MAX_CARS` from `const.py`.
- Produces, all pure (no Home Assistant, no args written, no logging):
  - `CAR_SETTINGS = ("car_charging_planned", "car_charging_plugged", "car_charging_now", "car_charging_energy", "car_charging_power")`
  - A *source* is a dict: `name`, `records` (its charger records), and the options `keep_user_settings` (frozenset), `keep_resolved_user_settings`
    (frozenset), `first` (bool) and `device_ids` (tuple, or None for all).
  - `place_chargers(sources: list[dict]) -> dict` returning `{"cars": [...], "energy_only": [...], "standby": [...], "waiting": [...], "over_limit": [...]}`.
    Each entry is `{"source", "device_id", "entities": {setting: entity_id}}`; a standby entry adds `"active_source"`.
  - `car_map(placement: dict) -> dict[str, int]`, `{device_id: car number}`.
  - `kept_settings(placement, sources, raw, resolved, desired) -> frozenset`, the settings left to the user.
  - `desired_car_settings(placement: dict, resolved: dict, user_num_cars: int) -> dict[str, list[str]]`.
  - `desired_num_cars(placement, live) -> int | None`, None for "leave alone".

**Rules the tests pin:**

- A record with `serves_cars` takes a car; one without is energy only. `car_charging_now` is the record's own entity if it has one, else
  its `car_charging_power`.
- A car charger missing any of the five settings goes in `waiting` and takes no number, so a list never has a gap.
- Two sources' car chargers with the same serial (compared case-insensitively, at least `MIN_SERIAL_LENGTH` characters) are one car: `connection`
  local before cloud, then source name. The other is `standby`.
- `desired_car_settings()`: the chargers in order; then the user's hand-wired cars, which are the entries of `resolved` (the baseline) from the number of chargers up to
  `user_num_cars` (at most `PREDBAT_MAX_CARS`), stopping at the first blank or entity a charger already binds, as going past it would move later cars down a number; then, for energy and power, the energy-only entries.
  `user_num_cars` is what `apps.yaml` gives (0 when missing or not a number), not the live value, which Octopus may have raised. A setting with no charger entry is left out, so it is not written.
- `kept_settings()`: a setting is kept only if every source with a placed entry binding it keeps it. For `keep_user_settings` the user has set it when
  `raw` (`args_from_apps_yaml`) has it (not None; a blank the user wrote counts) and it differs from `desired`, as `set_arg_auto(overwrite=False)` decides. For `keep_resolved_user_settings`
  the user has set it when `resolved` (the baseline, unmatched `re:` dropped) has it and it is not `desired`. When energy is kept by a
  `keep_resolved_user_settings` source, power is kept too.

- [ ] **Step 1: Write the failing tests** in `test_car_bindings.py`, with a `_source(name, *records, **options)` helper:

```python
def test_order():
    """Ohme (first) leads, then component name, then each source's own order - whatever order sources are given in."""
    sources = [_source("wallbox", _car("wallbox:2"), _car("wallbox:1")), _source("hypervolt", _car("hypervolt:9")), _source("ohme", _car("ohme:7"), first=True)]
    expected = {"ohme:7": 0, "hypervolt:9": 1, "wallbox:2": 2, "wallbox:1": 3}
    for order in itertools.permutations(sources):
        assert car_map(place_chargers(list(order))) == expected

def test_same_serial_is_one_car():
    """The Hub (local) and GE Cloud (cloud) reporting one charger give one car, driven by the Hub."""
    placement = place_chargers([_source("gecloud", _car("gecloud:evc1234", serial="EVC1234", connection="cloud")), _source("gateway", _car("gateway:evc:evc1234", serial="evc1234", connection="local"))])
    assert [entry["device_id"] for entry in placement["cars"]] == ["gateway:evc:evc1234"]
    assert placement["standby"][0]["active_source"] == "gateway"

def test_num_cars_values():
    """Raised from None, 0, "1" and junk; never lowered; never past 8."""
    for live, expected in ((None, 2), (0, 2), ("1", 2), ("junk", 2), (2, None), (5, None)):
        assert desired_num_cars(TWO_CARS, live) == expected

def test_hand_wired_car_kept():
    """num_cars 2 with one charger: the user's car 1 entries stay where they are there; at num_cars 1 they go, as today."""
    resolved = {"car_charging_planned": ["binary_sensor.old", "binary_sensor.car_1"], "car_charging_energy": "sensor.old"}
    desired = desired_car_settings(ONE_CAR, resolved, 2)
    assert desired["car_charging_planned"] == ["binary_sensor.wallbox_connected", "binary_sensor.car_1"]
    assert desired["car_charging_energy"] == ["sensor.wallbox_energy"]
    assert desired_car_settings(ONE_CAR, resolved, 1)["car_charging_planned"] == ["binary_sensor.wallbox_connected"]
```

  Also: `test_energy_only_after_cars`, `test_missing_entity_waits`, `test_short_serial_not_matched`, `test_over_limit` (nine chargers, eight cars),
  `test_kept_needs_every_source` (Wallbox and the Hub: `car_charging_now` not kept; Wallbox and Hypervolt: kept),
  `test_ohme_energy_kept_leaves_power`, `test_unmatched_pattern` (`"re:x"` in `raw`: kept under `keep_user_settings`, not under
  `keep_resolved_user_settings`), `test_hand_wired_stops_at_a_blank`, `test_hand_wired_skips_a_charger_entity`,
  `test_hand_wired_before_energy_only`, `test_device_ids_filter`, `test_no_chargers_no_settings`.
- [ ] **Step 2: Run** `--test car_bindings`. Expected: FAIL, no module `car_bindings`.
- [ ] **Step 3: Implement** `car_bindings.py`.
- [ ] **Step 4: Run** `--test car_bindings`. Expected: PASS.
- [ ] **Step 5: Commit** `feat(discovery): work out car settings from every reported charger`.

### Task 2: The coordinator's car pass

**Files:**

- Modify: `apps/predbat/coordinator.py`, `apps/predbat/component_base.py`, `apps/predbat/output.py` (`publish_car_plan`), `apps/predbat/predbat.py` (`reset`)
- Test: `apps/predbat/tests/test_discovery_cars.py` (new; register as `discovery_cars`)

**Interfaces:**

- Consumes: Task 1.
- Produces:
  - `Coordinator.allow_automatic_chargers(component_name, keep_user_settings=(), keep_resolved_user_settings=(), first=False, device_ids=None) -> bool`.
    A separate opt-in from `allow_automatic()`: GivEnergy Cloud, the Hub, AlphaESS and Sigenergy use both, behind different switches. Runs a pass.
  - `Coordinator.charger_car(component_name, device_id) -> tuple[int | None, datetime] | None`: the car and when it was given; None when the component has not opted in.
  - `ComponentBase.allow_automatic_charger_config(**options) -> bool` (False with no coordinator) and
    `ComponentBase.discovery_charger_car(device_id)`, which passes `component_name`.
  - `component_base.note_apps_yaml_override(base, log, arg, value, overwrite) -> bool`, the body of the existing method, which now calls it.
  - `charger_record(..., connection=None)` and `charger_with_stub_car(..., connection=None)`; `connection` joins `SECTION_SPEC["chargers"]["structural"]`, validated as for inverters.
  - `base.car_plan_published`: None from `reset()`, set to `self.now_utc` (the cycle's start) at the end of `publish_car_plan()`.

**Behaviour:**

- `configure()` runs the inverter pass if anything opted in for inverters, then the car pass if anything opted in for chargers, each with its own `before`, `try` and
  `_undo()`. `report()` calls `configure()` when either opt-in exists and the report changed.
- The car pass takes its own baseline of `CAR_SETTINGS` the first time (give `capture_baseline()` an optional `settings` argument).
- It writes a setting only when the live value differs, through `_recording_set_arg()`, and calls `note_apps_yaml_override()` for each setting it decides, so
  `apps_yaml_overridden` and the once-only notes are as now.
- With no chargers left it writes nothing, so the last values stay (as myenergi does today), with one exception: when only energy-only
  chargers were placed before, the energy and power it wrote go back to the baseline, or are removed (as AlphaESS does today).
- Logs once `"Coordinator: num_cars raised from {old} to {new}"` when `apps.yaml` sets it, and once for each hand-wired entry it keeps.
- Logs once per change `"Coordinator: car {n} is charger {device_id} ({source})"`, an Info line for a standby or waiting charger, and a Warn for one over the limit.
- `assemble()` adds `"car": n` to a placed charger's entry, as `slot` is added to inverters.

- [ ] **Step 1: Write the failing tests** (real `Coordinator`, the `_Base` stub from `test_discovery_automatic.py`):

```python
def test_two_integrations_both_added():
    """Whichever reports first, both chargers are in every list at the same number and num_cars is 2."""
    for order in (("wallbox", "hypervolt"), ("hypervolt", "wallbox")):
        base, coordinator = _setup(args={"num_cars": 1})
        for name in order:
            coordinator.allow_automatic_chargers(name, keep_user_settings=("car_charging_now",))
            coordinator.report(name, _charger_report(name))
        assert base.args["car_charging_planned"] == ["binary_sensor.hypervolt_connected", "binary_sensor.wallbox_connected"]
        assert base.args["car_charging_energy"] == ["sensor.hypervolt_energy", "sensor.wallbox_energy"]
        assert base.args["num_cars"] == 2
        assert coordinator.charger_car("wallbox", "wallbox:1")[0] == 1
```

  Also: `test_unchanged_report_writes_nothing`, `test_number_change_updates_its_time` (Hypervolt joining moves Wallbox to 1 with a newer time; a pass
  that does not move it keeps the time), `test_not_opted_in_writes_nothing`, `test_octopus_raising_num_cars_keeps_no_extra_entry` (`apps.yaml` says 1 and lists a heat pump second; live is 2),
  `test_car_failure_keeps_inverters` and its reverse, `test_user_now_kept`,
  `test_replaced_energy_still_warns` (raw energy lists a heat pump: `"car_charging_energy" in base.apps_yaml_overridden`, and
  `Fetch.car_charging_energy_check()` names it), `test_last_charger_gone_leaves_values`, `test_energy_only_gone_restores_user_value`,
  `test_catalogue_carries_cars`, `test_connection_validated`, `test_car_plan_published_is_cycle_start`.
- [ ] **Step 2: Run** `--test discovery_cars`. Expected: FAIL, no `allow_automatic_chargers`.
- [ ] **Step 3: Implement.**
- [ ] **Step 4: Run** `--test discovery_cars --test coordinator --test discovery_automatic --test discovery_contract`. Expected: PASS.
- [ ] **Step 5: Commit** `feat(discovery): the coordinator configures every reported charger`.

### Task 3: Control follows the coordinator's car number

**Files:**

- Modify: `apps/predbat/car_charger_control.py`
- Test: `apps/predbat/tests/test_car_charger_control.py`

**Interfaces:**

- Consumes: `discovery_charger_car()`, `base.car_plan_published`.
- Produces, on `CarChargerControl`:
  - `charger_control_discovery = False`, set by `charger_control_setup()`; a component sets it True once `allow_automatic_charger_config()` returned True.
  - `charger_control_device_id(key, handle) -> str | None`: the charger's discovery `device_id`. None by default; each component overrides it.
  - `charger_control_assignments() -> list[tuple[int | None, key, handle]]`: with `charger_control_discovery` off, the position, and None from
    `charger_control_car_count()` on (today's behaviour). With it on, the coordinator's car, or None when it has none or it is not below the live `num_cars` setting
    (read with `get_arg`, as `self.num_cars` lags a cycle).
  - `charger_control_plan_ready(key, handle) -> bool`: True with discovery off; otherwise `car_plan_published` is later than when the car was given.

**Behaviour:**

- Every `enumerate(chargers[:car_count])`, `chargers[car_count:]` and `range(car_count)` uses the assignments instead: `charger_control_guest_over`,
  `_refresh_windows`, `_release_inactive`, `_apply`, `_force_hold_busy`, `_publish_guest_cars` (which takes the assignments) and `_force_hold_tick`.
- `charger_control_drive_one()` and starting a force hold return without a command until the plan is ready. Releasing, handing to Octopus, handing back a hold and
  releasing on unplug are not held up.
- A charger that has a number but no ready plan keeps what Predbat last set. One with no number is released by `charger_control_car_gone()`.
- On a number change, for both the old and new car: drop the entries in `charger_control_octopus_cars` and `charger_control_discovery_since`. A force hold's
  `"car"` moves to the new number and the old car's `car_force_hold_until` is cleared.

- [ ] **Step 1: Write the failing tests** (extend `FakeComponent` with a settable `cars` map `{key: (car, since)}`):

```python
def test_two_components_follow_their_own_cars():
    """Two components with one charger each: the one given car 1 charges in car 1's window only."""
    first, second = _discovered("A", car=0), _discovered("B", car=1)
    for component in (first, second):
        component.plans = {SLOT_0: [_window(1, 2)], SLOT_1: [_window(3, 4)]}
    _tick(first, hour=1.5), _tick(second, hour=1.5)
    assert first.commands == [("A", True)] and second.commands == [("B", False)]

def test_no_command_before_a_newer_plan():
    """A plan from before the number was given, or from the same moment, starts and stops nothing; a later one does."""
    component = _discovered("A", car=0, since=NOW)
    for published in (None, NOW - timedelta(minutes=5), NOW):
        component.base.car_plan_published = published
        _tick(component)
        assert component.commands == []
    component.base.car_plan_published = NOW + timedelta(minutes=5)
    _tick(component)
    assert component.commands == [("A", True)]
```

  Also: `test_number_change_keeps_a_held_charger_recoverable` (stopped on car 0, moved to car 1: no command until a newer plan, then driven by car 1's; and
  moved to no car: released), `test_unplugged_released_without_a_plan`, `test_force_hold_moves_with_its_car`, `test_octopus_verdict_forgotten_on_change`,
  `test_car_at_or_past_num_cars_is_released`, `test_discovery_off_is_positional`.
- [ ] **Step 2: Run** `--test car_charger_control`. Expected: the new tests FAIL, the existing ones PASS.
- [ ] **Step 3: Implement.**
- [ ] **Step 4: Run** `--test car_charger_control --test wallbox --test hypervolt --test myenergi --test ohme` and `--test ge_cloud`. Expected: PASS, with no existing test changed.
- [ ] **Step 5: Commit** `feat(chargers): follow the car number discovery gives each charger`.

### Task 4: Wallbox and Hypervolt

**Files:**

- Modify: `apps/predbat/wallbox.py`, `apps/predbat/hypervolt.py`
- Modify: `docs/ev-chargers.md`, `docs/components-chargers.md`, `docs/car-charging.md`, `docs/apps-yaml.md`, `docs/discovery-catalogue.md`
- Modify: `apps/predbat/config/apps.yaml` and the templates that set `num_cars: 1`
- Test: `apps/predbat/tests/test_wallbox.py`, `test_hypervolt.py`, `test_discovery_cars.py`

**Interfaces:**

- Consumes: Tasks 2 and 3.
- Produces the recipe for Task 5. `automatic_config()` becomes: file the report, `allow_automatic_charger_config(keep_user_settings=("car_charging_now",))`, set
  `charger_control_discovery` to the answer, warn once if False.

**Behaviour:**

- `build_discovery()` reports every charger in `car_order`, read or not, `connection="cloud"`, with its car settings not filtered by `discovery_entities()`: the
  names are fixed by the charger id, and an entity that does not exist yet is wired today too. An unread Wallbox has no serial, so it is
  `wallbox:charger:{id}` until read. This keeps numbers steady.
- `charger_control_device_id()` gives the same id as the record; share one helper between the two.
- `_auto_configured_order` still decides when `automatic_config()` runs. Hypervolt's V2 API line stays.

- [ ] **Step 1: Write the failing tests.** For each: the existing `test_automatic_config_*` expectations, unchanged, read from a base with a real
  `Coordinator` attached (extend each file's `_make_component()`), plus:
  - `test_unread_charger_keeps_its_number`: charger 1 of 2 fails its first read; charger 2 is car 1 before and after.
  - `test_automatic_off_reports_but_writes_nothing`, `test_no_coordinator_warns_once`.
  - In `test_discovery_cars.py`, `test_wallbox_and_hypervolt_end_to_end`: both real components on one base, in both start orders. Both are in all five lists,
    and each sends its start only in its own car's window.
- [ ] **Step 2: Run** `--test wallbox --test hypervolt --test discovery_cars`. Expected: the new tests FAIL.
- [ ] **Step 3: Implement**, removing the `set_arg` calls from both.
- [ ] **Step 4: Run** the same tests. Expected: PASS.
- [ ] **Step 5: Templates.** Comment out `num_cars: 1` in `apps/predbat/config/apps.yaml` and every template that sets it, with the note
  `# Counted for you, 0 until a car or charger is found; set it here only to add cars you wire up by hand`. Leave `num_cars: 0`. Some templates have CRLF line endings: edit bytes, and check that
  `git diff --stat` shows only the lines meant. Check nothing (tests, the web editor, the annual tool) needs the key to be there.
- [ ] **Step 6: Update the docs.** `apps-yaml.md` and `car-charging.md` say discovery manages `num_cars` and that a value set there is a minimum. `ev-chargers.md` line 326 ("charger N follows car N") becomes: with several makes, the Ohme is first and the rest follow in
  name order, and the log says which car each charger is. Say that a supplier's car takes the first number, so with two chargers it may be matched to the wrong one.
- [ ] **Step 7: Run** the whole quick suite and `pre-commit run --all-files`. Expected: PASS.
- [ ] **Step 8: Commit** `feat(discovery): add Wallbox and Hypervolt chargers together`.

### Task 5: myenergi and GivEnergy Cloud

**Files:**

- Modify: `apps/predbat/myenergi.py`, `apps/predbat/gecloud.py`, `docs/ev-chargers.md`, `docs/components-chargers.md`
- Test: `apps/predbat/tests/test_myenergi.py`, `apps/predbat/tests/test_ge_cloud.py`, `test_discovery_cars.py`

**Interfaces:** Consumes Task 4's recipe. Both pass `keep_user_settings=("car_charging_now",)`. Both report `connection="cloud"`.

**Behaviour:**

- myenergi opts in only with `automatic and automatic_zappi`, and still writes `iboost_energy_today` itself. Its records stay in `controlled_zappis()` order, live
  Zappis only, so a Zappi that dies gives up its number as now. Its own clearing of the control caches (`control_zappi_ids`) goes, as Task 3 does it.
- `ev-chargers.md` line 201, which says myenergi does not change `num_cars`, is replaced.
- GivEnergy Cloud's `async_automatic_config_evc()` opts in under `ge_cloud_automatic_evc` only, whatever `ge_cloud_automatic` says. A charger with no serial
  yet is still skipped with its warning.

- [ ] **Step 1: Write the failing tests:** the existing automatic configuration expectations through a real coordinator, plus
  `test_zappi_raises_num_cars` (from 0, 1 and unset), `test_zappi_offline_then_back` (numbers move and return, with no command
  from an old plan), `test_evc_without_inverter_automatic` (`ge_cloud_automatic: false`, `ge_cloud_automatic_evc: true`: the charger is configured, no inverter setting is written).
- [ ] **Step 2: Run** `--test myenergi --test discovery_cars` and `--test ge_cloud`. Expected: the new tests FAIL.
- [ ] **Step 3: Implement.**
- [ ] **Step 4: Run** the same, then the quick suite and pre-commit. Expected: PASS.
- [ ] **Step 5: Commit** `feat(discovery): add Zappi and GivEnergy Cloud chargers alongside others`.

### Task 6: The GivEnergy Hub

**Files:**

- Modify: `apps/predbat/gateway.py`, `docs/ev-chargers.md`
- Test: `apps/predbat/tests/test_gateway.py`, `test_discovery_cars.py`

**Interfaces:** Consumes Task 2. Opts in with `device_ids=(<the chosen charger's device_id>,)` and no `keep_user_settings`.

**Behaviour:**

- `_register_ev_car()` still picks the charger, then opts in; its `set_arg` calls go. Every charger stays in the report, with `connection="local"`.
- A chosen charger with no charge point id is reported as `gateway:evc:unknown`, with no `hardware_ids`, so it is still configured as today.
- `_refresh_ev_windows()` reads the slot sensor of the Hub's car (`_car_charging_slot`, `_car_charging_slot_1`, ...) and gives no windows without a car. The control
  tick sends nothing until the plan is newer than the number.
- The charge rate goes to `car_charging_rate`, or `car_charging_rate_{n}` for car n, and again if the number changes.

- [ ] **Step 1: Write the failing tests:** the existing `_register_ev_car` expectations through a real coordinator, plus `test_hub_keeps_a_larger_num_cars`
  (user value 2 stays 2; unset gives 1), `test_hub_beside_ohme_is_car_1` (windows, rate setting and start all from car 1), `test_hub_waits_for_a_newer_plan`,
  `test_hub_and_cloud_same_serial_is_one_car`, `test_hub_charger_without_id`.
- [ ] **Step 2: Run** `--test gateway --test discovery_cars`. Expected: the new tests FAIL.
- [ ] **Step 3: Implement.**
- [ ] **Step 4: Run** the same. Expected: PASS.
- [ ] **Step 5: Commit** `feat(discovery): add the Hub's charger alongside others`.

### Task 7: Ohme

**Files:**

- Modify: `apps/predbat/ohme.py`, `docs/ev-chargers.md`, `docs/components-chargers.md`
- Test: `apps/predbat/tests/test_ohme.py`, `test_discovery_cars.py`

**Interfaces:** Consumes Tasks 2 and 3. Opts in with `first=True, keep_user_settings=("car_charging_now",), keep_resolved_user_settings=("car_charging_energy",)`. Reports `connection="cloud"`.

**Behaviour:**

- `automatic_config()` keeps only `car_charging_soc`. The slot, planned slot, ready time and charge limit code is not touched, and nor is `car_slot_owner`: Ohme is always car 0.
- Its line saying that it left the user's `car_charging_energy` alone stays.

- [ ] **Step 1: Write the failing tests:** the existing expectations through a real coordinator, plus `test_ohme_is_car_0_with_any_other` (each other integration, both
  start orders), `test_ohme_joining_late_takes_car_0` (Wallbox first: it moves to car 1 and sends nothing until a newer plan),
  `test_ohme_keeps_user_energy_and_power`, `test_ohme_energy_beside_wallbox` (user value present: Wallbox's rule wins and both are listed).
- [ ] **Step 2: Run** `--test ohme --test discovery_cars`. Expected: the new tests FAIL.
- [ ] **Step 3: Implement.**
- [ ] **Step 4: Run** the same. Expected: PASS.
- [ ] **Step 5: Commit** `feat(discovery): add the Ohme alongside other chargers`.

### Task 8: AlphaESS and Sigenergy chargers, and finishing off

**Files:**

- Modify: `apps/predbat/alphaess.py`, `apps/predbat/sigenergy.py`
- Modify: `docs/components-inverters.md`, `docs/discovery-catalogue.md`, `docs/superpowers/plans/2026-12-05-discovery-rollout-roadmap.md` (tick section 4's done items, list what the spec left for later)
- Test: `apps/predbat/tests/test_alphaess_publish.py`, `test_sigenergy.py`, `test_discovery_cars.py`

**Interfaces:** Consumes Task 2. Records come from `charger_record()` with no `serves_cars`, `connection="cloud"`:

| Integration | `device_id` | Entities | Opt-in |
| --- | --- | --- | --- |
| AlphaESS | `alphaess:evc:{serial}` | `car_charging_energy`, `car_charging_power` | no options |
| Sigenergy AC | `sigenergy:evac:{system slug}` | `car_charging_energy` | `keep_resolved_user_settings=("car_charging_energy",)` |
| Sigenergy DC | `sigenergy:evdc:{system slug}` | `car_charging_energy` | the same |

**Behaviour:**

- AlphaESS reports the chargers `_bind_car_charging()` lists today: only while the system's load is counted. `_car_setting_is_ours()`, `_write_car_setting()`,
  `_restore_car_setting()` and `_car_values` go, as the coordinator does their job. The comments in both files saying no charger record is made are replaced.
- Sigenergy reports a charger once its lifetime total is above 0, and re-files after each history refresh. It keeps its line telling the user to add the sensors to their own list.
- Each opts in where it configures its chargers today: under `alphaess_automatic` and `sigenergy_automatic`.

- [ ] **Step 1: Write the failing tests:** the existing expectations through a real coordinator, plus `test_sigenergy_ac_and_dc_records`,
  `test_sigenergy_beside_wallbox` (energy is Wallbox's then Sigenergy's, `num_cars` 1), `test_sigenergy_keeps_user_energy`,
  `test_alphaess_charger_follows_counted_load`, `test_alphaess_last_charger_gone_restores_user_value`.
- [ ] **Step 2: Run** `-k alphaess`, `--test sigenergy --test discovery_cars`. Expected: the new tests FAIL.
- [ ] **Step 3: Implement.**
- [ ] **Step 4: Write** `test_every_pair_adds_both` in `test_discovery_cars.py`: every pair of the eight integrations, both start orders, gives every charger in every list it
  has an entity for, with the same numbers. Run it. Expected: PASS.
- [ ] **Step 5: Check nothing else writes the settings:** `grep -n 'set_arg.*"car_charging_\(planned\|plugged\|now\|energy\|power\)"' apps/predbat/*.py`. Expected: no component.
- [ ] **Step 6: Update the docs and roadmap, then run** the quick suite and pre-commit. Expected: PASS.
- [ ] **Step 7: Commit** `feat(discovery): report AlphaESS and Sigenergy chargers`.

## Not proved by these tests

No real charger is involved. Whether the Hub's charge point id equals GivEnergy Cloud's serial needs a home with both; the PR 3 description must ask for one.
