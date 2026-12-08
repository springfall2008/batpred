# Solis Cloud automatic configuration through discovery: implementation plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Solis Cloud configures its inverters through the discovery coordinator, with nothing lost: the per-direction slot power caps, every inverter's PV, the parallel fold, and the user's hand-set values for settings Solis never binds.

**Architecture:**
- The coordinator gains a small set of user tuning it writes from records where the user gives none (`WRITTEN_TUNING`).
- `SolisAPI` opts in through `allow_automatic_config()`, with a fallback set for everything its record never binds. It latches the parallel fold itself.
- Its old `automatic_config()` body survives as a pure `_legacy_bindings()` with a passive checker, as Fox's does (#6517).

**Tech Stack:** Python 3; Predbat's test runner (`coverage/run_all`).

**Spec:** `docs/superpowers/specs/2026-12-04-solis-discovery-automatic-config-design.md`

## Global Constraints

- Run tests from `coverage/` with `./run_all --test <name>`. Save the output to a file in the scratchpad and read the file: never pipe it into grep.
- Every new function and class has a docstring. Names are `lower_case_with_underscores`. Black line length is 256. Spelling is British English; add new words to `.cspell/custom-dictionary-workspace.txt`.
- `WRITTEN_TUNING` = `inverter_limit_charge`, `inverter_limit_discharge`, `battery_export_permitted`, `soc_max_fallback`.
- **Solis opt-in:**
  - `skip_settings = ("load_today", "pv_today", "load_power", "pv_power")` under `solis_cloud_pv_load_ignore`, else `()`;
  - `keep_user_settings = ()`;
  - `include_pv_only = True`;
  - `fallback_user_settings = SOLIS_FALLBACK_USER_SETTINGS`.
- Solis inverter types a hand-written slot may carry, casefolded: `gs`, `gs_fb00`, `solis_rc`, `soliscloud`.
- A single `apps.yaml` value is inverter 0's: no whole-key special case.
- Commits end with `Co-Authored-By: Claude Opus 5.5 <noreply@anthropic.com>`. The GitNexus index is stale, so use grep for callers before editing a symbol.

## Review Focus

1. **The template's single `soc_max: 7.5` with one Solis inverter.** It survives configuration as inverter 0's value, and is never deleted. Covered by Task 5.
2. **A user `inverter_limit_charge` list in `apps.yaml`.** It wins at its slot. A slot it leaves empty gets the record's cap sensor. Covered by Tasks 1 and 5.
3. **A parallel master and slave whose master detail arrives a cycle late.**
   - The slave isn't folded and the fold isn't latched until the master is read.
   - Once read, the record and `is_folded_parallel_slave()` agree, and the latch holds through a later poll that drops `batteryHealthSoh`.
   - Covered by Task 3.
4. **A leftover Solis Modbus slot (`inverter_type: GS`)** beside Solis Cloud. It is kept, and one Warn names it. Covered by Tasks 4 and 5.
5. **First cycle with details unread.** Info rather than Warn, no exception, and configuration follows on the cycle the details arrive. Covered by Tasks 3 and 5.

---

### Task 1: The coordinator writes reported tuning, user wins

**Files:**
- Modify: `apps/predbat/bindings.py`: new `WRITTEN_TUNING`, and `desired_args()`
- Modify: `apps/predbat/tests/discovery_contract.py`: `REPORTED_TUNING = WRITTEN_TUNING`
- Modify: `docs/discovery-catalogue.md`: Automatic configuration, a short "Tuning a record names" paragraph
- Test: `apps/predbat/tests/test_bindings.py`, registered in `test_bindings_all`

**Interfaces:**
- Produces: `bindings.WRITTEN_TUNING: frozenset[str]`. `desired_args()` decides a `WRITTEN_TUNING` member only when some discovered slot's `settings` binds it.

- [ ] **Step 1: Write the failing tests.** Records come from `_rec` with `inverter_limit_charge: _ro("sensor.a_charge_max")`.
  - `test_replay_written_tuning_from_the_record`: one discovered slot, `apps.yaml` silent. `desired["inverter_limit_charge"] == ["sensor.a_charge_max"]`.
  - `test_replay_written_tuning_user_wins`:
    - `apps.yaml` `inverter_limit_charge: [3000]` (a list) gives `[3000]`, the slot's own value;
    - `apps.yaml` `inverter_limit_charge: 3000` (one value) is inverter 0's, so `[3000]` too;
    - with two discovered slots and `apps.yaml` `[3000]`, the result is `[3000, "sensor.b_charge_max"]`.
  - `test_replay_written_tuning_left_alone_when_no_record_binds_it`:
    - no record binds it: `"inverter_limit_charge" not in desired`, and an `apps.yaml` value survives replay untouched;
    - a manual slot beside a binding discovered slot keeps its live entry.
  - `test_replay_written_tuning_moves_with_its_inverter`: after compaction moves `b11111` from slot 1 to slot 0, `inverter_limit_charge[0]` is `b`'s sensor.
  - Update `test_binding_settings_leave_tuning_alone`: tuning is still not in `BINDING_SETTINGS`, and `WRITTEN_TUNING` is a subset of that tuning set.
- [ ] **Step 2: Run** `./run_all --test bindings`. Expected: FAIL (ImportError on `WRITTEN_TUNING`, then the asserts).
- [ ] **Step 3: Implement.**
  - In `desired_args()`, loop over `WRITTEN_TUNING` members that some discovered entry's `settings` binds (a descriptor that isn't `user_fallback`).
  - Build each slot's entry with the kept-setting rule `_discovered_value()` already applies. Simplest: treat the setting as in the entry's `keep_user_settings` for that call.
  - Manual slots use `slot_value(args.get(setting), slot)`.
  - Skip a setting whose every entry is None.
- [ ] **Step 4: Run** `./run_all --test bindings --test coordinator --test discovery_contract --test discovery_automatic --test fox_api --test givtcp_component --test ge_cloud`. Expected: all pass. GE Cloud, GivTCP and Fox records bind no tuning, so nothing changes for them.
- [ ] **Step 5: Document, then commit**: `feat(discovery): write reported tuning from records where the user gives none`.

### Task 2: `_legacy_bindings()`, a pure function of today's Solis configuration

**Files:**
- Modify: `apps/predbat/solis.py`: `automatic_config()`, and new `_legacy_bindings()`
- Test: `apps/predbat/tests/test_solis.py`

**Interfaces:**
- Produces:
  - `SolisAPI._legacy_bindings() -> dict`: today's body from the battery count to the last `set_arg_auto`, returning `{setting: value}`.
    - Pure: no logging, no latch.
    - `{}` wherever today returns False, or True having bound nothing.
  - `SOLIS_LEGACY_USER_WINS = ("inverter_limit_charge", "inverter_limit_discharge")`: the keys written with `overwrite=False`.
  - Test helper `_run_legacy(api) -> dict`: applies `_legacy_bindings()` through `api.set_arg_auto(key, value, overwrite=key not in SOLIS_LEGACY_USER_WINS)` and returns the dict.

- [ ] **Step 1: Convert the tests.**
  - Every `await api.automatic_config()` / `asyncio.run(api.automatic_config())` in `test_solis.py` that then reads the recorded `set_arg_auto` values becomes `_run_legacy(api)`. That covers `_run_automatic_config()`, `_capture_fold()` (return `(bool(recorded), recorded)`), `test_automatic_config` and the limit tests near line 7552.
  - A test asserting the False (retry) result asserts `api._legacy_bindings() == {}`.
  - `test_parallel_fold_latched_by_automatic_config` keeps calling the real `automatic_config()` for now; Task 3 rewrites it.
  - The agreement tests (`_assert_solis_fleet_agrees`) capture `dict(api._legacy_bindings())` instead of `capture_automatic_config(api)`.
- [ ] **Step 2: Run** `./run_all --test solis`. Expected: FAIL (`_legacy_bindings` missing).
- [ ] **Step 3: Implement.**
  - Move the binding body into `_legacy_bindings()`.
  - `automatic_config()` keeps today's logging and return values, applying the dict through `set_arg_auto` with the `SOLIS_LEGACY_USER_WINS` rule, then latching. Behaviour is unchanged in this task.
- [ ] **Step 4: Run** `./run_all --test solis --test solis_handover --test discovery_contract`. Expected: PASS.
- [ ] **Step 5: Commit**: `refactor(solis): previous automatic configuration as pure _legacy_bindings()`.

### Task 3: Solis opts in to the coordinator

**Files:**
- Modify: `apps/predbat/solis.py`:
  - module constants `SOLIS_RECORD_SETTINGS` and `SOLIS_FALLBACK_USER_SETTINGS`;
  - `automatic_config()`, `run_cycle()` (the block at about lines 5450-5463), `initialize()`;
  - new `latch_fold_when_ready()`.
- Modify: `docs/components.md`: the Solis section
- Test: `apps/predbat/tests/test_solis.py`

**Interfaces:**
- Consumes: Task 2's `_legacy_bindings()`; `ComponentBase.allow_automatic_config`, `refresh_discovery`.
- Produces:
  - `SOLIS_RECORD_SETTINGS: frozenset`: every key `_discovery_entities()` / `_discovery_pv_entities()` can bind;
  - `SOLIS_FALLBACK_USER_SETTINGS: tuple`: `sorted(BINDING_SETTINGS - SOLIS_RECORD_SETTINGS - set(INVERT_SETTINGS) - SITE_SETTINGS - set(SUMMED_SETTINGS) - {"inverter_type"})`;
  - `async SolisAPI.latch_fold_when_ready() -> None`;
  - `self.automatic_unavailable_warned`, `self.no_battery_logged`, `self.automatic_check_logged` set in `initialize()`.
  - `automatic_config()` returns True once opted in, so `automatic_config_done` now means "opted in".

- [ ] **Step 1: Write the failing tests.**
  - `test_solis_automatic_config_opts_in`: with a recorder on `allow_automatic_config` returning True, the kwargs equal the Global Constraints values, `refresh_discovery` is called once, and `set_arg_auto` is never called.
  - `test_solis_automatic_config_pv_load_ignore_skips`: `solis_cloud_pv_load_ignore` gives the four skipped settings.
  - `test_solis_fallback_user_settings_cover_what_the_record_does_not_bind`:
    - `SOLIS_RECORD_SETTINGS` equals the union of `_discovery_entities("X")` and `_discovery_pv_entities("X")` keys;
    - `"soc_max" in SOLIS_FALLBACK_USER_SETTINGS`;
    - the fallback set has nothing in common with the record settings, invert, site or summed settings.
  - `test_solis_no_battery_logs`:
    - details all read with no battery inverter: exactly one line starting `"Warn: Solis API: no inverter with a battery Predbat can drive"`;
    - details unread: exactly one line starting `"Info: Solis API: inverter details not read yet"`;
    - no exception in either case, and it still opts in.
  - `test_solis_without_coordinator_warns_once`: the recorder returns False. One line `"Warn: Solis API: automatic configuration needs the discovery coordinator, which is not available - no inverter is configured"` across two calls.
  - `test_solis_run_cycle_opts_in_before_first_report`: in `_make_run_api(automatic=True)`, with a recorder on `refresh_discovery`, `automatic_config` comes before the first `refresh_discovery`.
  - Rewrite `test_parallel_fold_latched_by_automatic_config` as `test_parallel_fold_latched_when_ready`:
    1. With the master's detail unread, `latch_fold_when_ready()` leaves `parallel_folded is None`.
    2. Once read, it latches `{slave: master}`.
    3. A later poll dropping `batteryHealthSoh` keeps `is_folded_parallel_slave(slave)` true.
    4. A second call changes nothing.

    Keep the existing decode/share assertions.
- [ ] **Step 2: Run** `./run_all --test solis`. Expected: the new tests fail.
- [ ] **Step 3: Implement.**
  - **`automatic_config()`:**
    1. Return False if `not self.automatic` or there are no inverters.
    2. Log the no-battery line, once each kind (`self.no_battery_logged`), when no inverter `drives_battery()`.
    3. Opt in with the Global Constraints options.
    4. On True, `self.refresh_discovery()` and return True; otherwise the one-time Warn, and return False.
  - **`latch_fold_when_ready()`:** when `self.automatic`, `self.parallel_folded is None` and `self._legacy_bindings()` is non-empty, `await self.latch_parallel_fold(self.folded_parallel_slaves())`.
  - **`run_cycle()`:**
    1. Move the `automatic_config()` gate above the cycle's `refresh_discovery()`.
    2. After `refresh_discovery()`, `await self.latch_fold_when_ready()`.
    3. Rewrite the comment block to explain the new order.
- [ ] **Step 4: Run** `./run_all --test solis --test solis_handover`. Expected: PASS.
- [ ] **Step 5: Document.** In `docs/discovery-catalogue.md`, add Solis Cloud (`solis_automatic`) to the components the Automatic configuration intro names, and Solis's `solis_cloud_pv_load_ignore` skip to Options a component passes. In `docs/components.md` (Solis), say:
  - it configures through discovery;
  - hand-set values of settings it does not configure, `soc_max` among them, are kept;
  - its slot power caps are written only where `apps.yaml` gives none;
  - its PV joins the totals once each inverter's details are read.
- [ ] **Step 6: Commit**: `feat(solis): configure through the discovery coordinator`.

### Task 4: The passive checker

**Files:**
- Modify: `apps/predbat/solis.py`: `check_automatic_config()`, `_check_automatic_config()`, `_check_manual_solis_slots()`, `_log_check_once()`, `_warn_check()`
- Modify: `docs/discovery-catalogue.md`: "Checking it against the old configuration"
- Test: `apps/predbat/tests/test_solis.py`

**Interfaces:**
- Consumes: `_legacy_bindings()`; `discovery_slot_map()`, `discovery_standby()`, `apps_yaml_value()`; `SITE_SETTINGS`, `SUMMED_SETTINGS`, `slot_value` from `bindings`.
- Produces: `SolisAPI.check_automatic_config(slots) -> list[str]`, with the same contract as `FoxAPI.check_automatic_config` (`fox.py`).

- [ ] **Step 1: Write the failing tests.** Each uses a real `CoordinatorHarness` (`from mock_base import CoordinatorHarness, MockBase`) and a real `SolisAPI` built on it, with `inverter_sn`, `inverter_details` and `cached_values` filled from the existing fixtures (`_DETAIL_WITH_BATTERY`).
  - `test_solis_checker_quiet_on_a_matching_site`: no Warn, and exactly one line starting `"Solis API: discovery configuration matches the previous automatic configuration"`.
  - `test_solis_checker_warns_on_a_changed_slot_setting`: with `base.args["soc_percent"] = ["sensor.other"]`, the result is `["Warn: Solis API: discovery set soc_percent[0] to sensor.other, the previous automatic configuration would set sensor.predbat_solis_<sn>_battery_soc"]`.
  - `test_solis_checker_compares_battery_power_invert_as_a_bool`: the legacy `"True"` against the live `True` is not a difference.
  - `test_solis_checker_skips_user_caps`: `apps.yaml` `inverter_limit_charge: [3000]` gives no Warn.
  - `test_solis_checker_unread_pv_is_info`: an inverter whose detail is unread is in the legacy PV lists but not the live ones. That is one Info line naming it, not a Warn.
  - `test_solis_checker_warns_on_a_leftover_modbus_slot`: `apps.yaml` with a manual `GS` slot gives one Warn starting `"Warn: Solis API: inverter slot 0 is configured by hand as GS"`.
  - `test_solis_checker_never_raises`: with `_legacy_bindings` raising, the result is `[]` and one Info line is logged.
- [ ] **Step 2: Run** `./run_all --test solis`. Expected: FAIL.
- [ ] **Step 3: Implement**, mirroring `FoxAPI`'s checker.
  - **Per slot.** Legacy index `i` is the `i`-th battery inverter `_legacy_bindings()` binds, in `inverter_sn` order minus folded slaves: device `"solis:" + sn`.
  - **Summed settings,** compared by content:
    - every legacy entity id must be in the live list;
    - a legacy id belonging to an inverter whose detail is unread is Info;
    - a live id listed twice is a Warn containing `"counted twice"`.
  - **The caps** are compared only where `slot_value(self.apps_yaml_value(setting), slot)` is None.
  - **`battery_power_invert`** is compared as a bool.
  - **Leftover Modbus slots:** the per-type Warn, with the Global Constraints types.
- [ ] **Step 4: Run** `./run_all --test solis`. Expected: PASS.
- [ ] **Step 5: Document, then commit**: `feat(solis): checker comparing discovery with the previous automatic configuration`.

### Task 5: Acceptance with a real SolisAPI and a real Coordinator

**Files:**
- Test: `apps/predbat/tests/test_discovery_automatic.py`, registered in `test_discovery_automatic_all`

**Interfaces:**
- Produces: `_solis_site(details, apps_yaml=None, pv_load_ignore=False, parallel_slaves=None) -> (base, api, log_lines)`.
  - It builds a `MockBase` with a `CoordinatorHarness`, then a real `SolisAPI(base, api_key="k", api_secret="s", automatic=True, parallel_slaves=parallel_slaves)`.
  - It sets `component_name="solis"`, registers it, and fills `inverter_sn` and `inverter_details` (and `cached_values` empty) from `details`.
  - It runs one cycle's configuration steps directly: `run_async(api.automatic_config())`, `api.refresh_discovery()`, `run_async(api.latch_fold_when_ready())`.
  - `apps_yaml` is the snapshot and the starting args. `solis_cloud_pv_load_ignore` is set in `base.args` when asked.

- [ ] **Step 1: Write the tests.** Unless a test says otherwise, each asserts that every key `_legacy_bindings()` holds equals `base.args`, with these exceptions:
  - summed settings are compared by content;
  - `battery_power_invert` is compared as a bool;
  - caps are compared only where `apps.yaml` is silent;
  - `num_inverters` is compared directly.

  Each also asserts no `"Warn: Solis API: discovery"` line.
  - `test_accept_solis_one_battery`, with `apps_yaml={"soc_max": 7.5}` (Review Focus 1): `base.args["soc_max"] == [7.5]`.
  - `test_accept_solis_two_batteries`.
  - `test_accept_solis_battery_plus_pv_only`: the PV-only inverter's PV is in both lists.
  - `test_accept_solis_parallel_folded`: one slot, both inverters' PV counted, `api.parallel_folded == {slave: master}` (Review Focus 3).
  - `test_accept_solis_pv_load_ignore`: the four settings stay as `apps.yaml` has them.
  - `test_accept_solis_user_charge_cap` (Review Focus 2): `apps.yaml` `inverter_limit_charge: [3000]` stays `[3000]`, and `inverter_limit_discharge` is the record's sensor.
  - `test_accept_solis_details_unread_then_read` (Review Focus 5): the first pass configures nothing and logs the Info line; filling the details and calling `refresh_discovery()` configures the inverter.
  - `test_accept_solis_leftover_modbus_slot` (Review Focus 4): `apps.yaml` `{"num_inverters": 1, "inverter_type": ["GS"], "charge_rate": ["number.solis_charge_rate"]}` gives `inverter_type == ["GS", "SolisCloud"]` and one leftover-slot Warn.
  - `test_accept_solis_no_battery`: no `inverter_type` written, one Warn, nothing raised.
- [ ] **Step 2: Run** `./run_all --test discovery_automatic`. Expected: PASS. A failure is a finding against Tasks 1 to 4: fix it at its source, under TDD.
- [ ] **Step 3: Check one test can fail.** Remove the `fallback_user_settings` argument from `automatic_config()`'s `allow_automatic_config()` call, and `test_accept_solis_one_battery` must fail on `soc_max`. Restore it.
- [ ] **Step 4: Run** the full suite (`./run_all`) and `./run_pre_commit --checks-only` from `coverage/`. Expected: all pass. Re-stage anything a hook rewrote.
- [ ] **Step 5: Commit**: `test(discovery): Solis Cloud acceptance through the real coordinator`.
