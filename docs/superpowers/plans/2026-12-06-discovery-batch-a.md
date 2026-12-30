# SolaX, Enphase and Growatt through discovery: Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** The discovery coordinator configures SolaX Cloud, Enphase and Growatt inverters from their records, with
the old `automatic_config()` writes kept as `_legacy_bindings()` and a passive checker logging any difference.

**Architecture:** The recipe Solis Cloud used (`solis.py` `automatic_config`, `_automatic_options`,
`check_automatic_config`, `_check_automatic_config`, `_legacy_bindings`), applied to each component with its own
exceptions. One task per component, each on its own branch from `main` and its own PR.

**Tech Stack:** Python 3, Predbat component framework, `coordinator.py` / `bindings.py`, the repo's own test runner.

**Spec:** `docs/superpowers/specs/2026-12-06-discovery-batch-a-design.md`

## Global Constraints

- Line length 256 (Black), 250 (Flake8); a docstring on every new function and class (`interrogate` 100%).
- British English in code, comments and docs (CSpell `en-gb`); add new words to `.cspell/custom-dictionary-workspace.txt`.
- `lower_case_with_underscores` names. Never `git stash` in this checkout.
- Tests run from `coverage/` with output saved to a file, then read: `./run_all --test <name> > /tmp/... 2>&1`.
- Commits end with `Co-Authored-By: Claude Opus 5.5 <noreply@anthropic.com>`.
- `automatic_config()` never raises. It returns True once opted in; `run()` calls it every cycle while
  `self.automatic and not self.automatic_config_done` (set from its return), not only on the first cycle.
- No inverter Predbat can drive is an error (maintainer, 6 Dec 2026): for SolaX and Enphase, while `automatic` is on
  and there is nothing to configure, `run()` files its report, logs the warning once, and returns False (the
  component is unhealthy and retried, as today). Growatt is unchanged: it never failed for this.
- With no coordinator it logs once `"Warn: <Name>: automatic configuration needs the discovery coordinator, which is not available - no inverter is configured"` and returns False.
- The checker follows Solis's contract: synchronous, no I/O, never raises (a failure is one Info line and `[]`),
  each distinct line logged once per process (`_log_check_once`), Info where `apps.yaml` gives the slot a value for a
  kept setting, Warn otherwise, and `"<Name>: discovery configuration matches the previous automatic configuration"`
  when there is no Warn. Invert flags are compared as bools; summed settings by the entities they count.
- No `reset_settings` for any of the three.
- Each component's existing tests that assert on what `automatic_config()` wrote now read the old configuration
  through a test helper `_apply_legacy(component)` that writes `_legacy_bindings()` with `set_arg` (Growatt:
  `set_arg_auto`, `export_limit` with `overwrite=False`), as `tests/test_solis.py:1305` does. Their assertions stay as
  they are. Contract tests that compare a record with `capture_automatic_config()` compare it with
  `_legacy_bindings()` instead.
- Acceptance tests go in each component's own test module (not `test_discovery_automatic.py`), so the three PRs do
  not conflict. They build a real component on `MockBase` with a real `Coordinator` through
  `mock_base.CoordinatorHarness`, as `tests/test_discovery_automatic.py` `_solis_site()` does, and assert args equal
  `_legacy_bindings()` under the rules above with no checker Warn.

## Review Focus

1. A restart where SolaX's cached `plant_inverters` (from `load_static_info`) names plants before their first realtime poll: the record and the legacy bindings must agree on slot order, and nothing configures from half-read data.
2. Enphase schedules (CFG/DTG support) read on a later cycle than the battery capacity: the component must opt in on that later cycle, not never.
3. Growatt energy counters arriving for one device a cycle after the other: no partial total is ever bound, and the full total is bound once both report.
4. A user's `apps.yaml` that already holds a full SolaX/Enphase/Growatt configuration (from the old cloud writes being saved in a template): every slot keeps its place and the checker stays quiet.
5. `automatic` switched off: none of the three opts in, reports still filed, nothing written.

---

### Task 1: SolaX Cloud

Branch `feat/solax-discovery` (already created from `main`); this branch also carries the spec and this plan.

**Files:**
- Modify: `apps/predbat/solax.py` (`automatic_config` `:625-700`, `run` `:3281-3285`; add `_legacy_bindings`, `check_automatic_config`, `_check_automatic_config`, `_log_check_once`, `_warn_check`, `_check_manual_solax_slots`)
- Modify: `apps/predbat/tests/test_solax.py` (`_solax_discovery_tests` `:168-292`, `test_battery_power_config_main` `:6932+`, `test_automatic_config_main` `:7302-7445`, `test_run_main` Test 6 `:7778-7803`)
- Modify: `docs/components.md` (SolaX section and the converted list), `docs/discovery-catalogue.md` (converted list)
- Add: `docs/superpowers/specs/2026-12-06-discovery-batch-a-design.md`, `docs/superpowers/plans/2026-12-06-discovery-batch-a.md`

**Interfaces:**
- Produces: `SOLAX_MODBUS_INVERTER_TYPES = ("sx4", "solax")` (module constant); `SolaxAPI._legacy_bindings(self) -> dict`;
  `SolaxAPI.automatic_config(self) -> bool` (async); `SolaxAPI.check_automatic_config(self, slots) -> list`;
  `SolaxAPI.automatic_config_done: bool`, `automatic_unavailable_warned: bool`, `automatic_check_logged: set`.
- Device ids: `"solax:{first inverter serial of the plant}"`, plants in `_discovery_plants()` order.

- [ ] **Step 1: Write the failing tests** in `tests/test_solax.py`, registered in `run_solax_tests`:
  - `test_solax_legacy_bindings_one_and_two_plants`: `_legacy_bindings()` for the existing 1- and 2-plant fixtures
    has `inverter_type == ["SolaxCloud"] * n`, `num_inverters == n`, `battery_power_invert == ["True"] * n`,
    `battery_min_soc == [10] * n`, `battery_temperature_history` a scalar naming plant 0's sensor; `{}` when no plant
    has both an inverter and a battery.
  - `test_solax_automatic_config_opts_in`: with `allow_automatic_config` and `refresh_discovery` replaced by recorders,
    `automatic_config()` returns True, calls `allow_automatic_config()` with no keywords, then `refresh_discovery()`
    once, and calls no `set_arg`/`set_arg_auto`.
  - `test_solax_automatic_config_no_battery_plant`: returns False, never raises, logs the Warn line once across two
    calls; `run(0, first=True)` returns False, the report is filed, and `update_success_timestamp` did not run.
  - `test_solax_no_coordinator_warns_once`: `allow_automatic_config` answering False twice gives one Warn line.
  - `test_solax_run_asks_until_opted_in`: `run()` calls `automatic_config` on cycles 1 and 2 when the first answers
    False, and not on cycle 3 after the second answered True.
  - Acceptance (`_solax_site(plants, apps_yaml=None, gecloud_records=None) -> (base, api, log_lines)`):
    `test_accept_solax_one_plant`, `test_accept_solax_two_plants` (args equal the legacy bindings, checker quiet);
    `test_accept_solax_manual_slot_kept` (an `apps.yaml` GivTCP-style slot 0 stays slot 0, SolaX takes slot 1);
    `test_accept_solax_leftover_modbus_slot_warns` (an `apps.yaml` slot with `inverter_type: SX4` gives one Warn naming
    that slot); `test_accept_solax_after_gecloud_checker_quiet` (opted-in GE Cloud records holding slot 0 carry
    `battery_temperature_history`; SolaX's checker does not compare it and stays quiet).
  - Checker: `test_solax_checker_warns_on_difference` (change `base.args["reserve"][0]` after configuring → one Warn
    naming `reserve[0]`); `test_solax_checker_never_raises` (a `_legacy_bindings` that raises → `[]` and one Info line).
- [ ] **Step 2: Run them and watch them fail.** `cd coverage && ./run_all --test solax > /tmp/solax.log 2>&1`; Expected: the new tests fail (`_legacy_bindings` missing, `automatic_config` raising or writing).
- [ ] **Step 3: Implement.**
  - `_legacy_bindings()` is today's writes as a dict. `{}` replaces the `ValueError`.
  - `automatic_config()` and `run()` follow the Global Constraints. The no-plant Warn line reuses the old
    `ValueError` text after `"Warn: SolaX API: "`.
  - The checker is Solis's shape, with three differences. It maps legacy index *i* to the slot of
    `"solax:{serial}"`. It skips `battery_temperature_history` when any non-SolaX discovered device holds a slot below
    SolaX's first, as `gateway.py` `_check_automatic_config` (`site_elsewhere`) does. And
    `_check_manual_solax_slots()` warns for each slot not given to a SolaX record whose `inverter_type` lowercased is
    in `SOLAX_MODBUS_INVERTER_TYPES`, with the docstring note that this warning outlives the checker.
- [ ] **Step 4: Move the existing tests to `_apply_legacy(api)`.**
  - `test_automatic_config_main` Test 4 expects `_legacy_bindings() == {}` in place of `ValueError`.
  - The `:275-292` test asserts that the report is filed and that `run()` returns False.
  - `test_run_main` Test 6 asserts that `automatic_config` is called while not done.
  - The contract check at `:206-216` compares the record with `_legacy_bindings()`.
- [ ] **Step 5: Run and pass.** `./run_all --test solax > /tmp/solax.log 2>&1`; Expected: all pass. Then `./run_all --quick > /tmp/quick.log 2>&1`; Expected: no failures.
- [ ] **Step 6: Docs.**
  - The `docs/components.md` SolaX section says configuration comes through discovery, that manual slots are kept, and that a leftover SX4 slot is warned about.
  - Add SolaX Cloud to the converted lists in `docs/components.md` and `docs/discovery-catalogue.md`.
- [ ] **Step 7: Commit** spec, plan, code, tests and docs: `feat(solax): SolaX Cloud configured through discovery`. Run `cd coverage && ./run_pre_commit` first; Expected: every hook passes.

### Task 2: Enphase

Branch `feat/enphase-discovery`, from `origin/main` (`git checkout -b feat/enphase-discovery origin/main`).

**Files:**
- Modify: `apps/predbat/enphase.py` (`automatic_config` `:1515-1566`, `run` `:490-500`; add `_configure_blocker`, `_automatic_options`, `_legacy_bindings`, the checker methods)
- Modify: `apps/predbat/tests/test_enphase_api.py` (`:1023-1051`, `:1054`, `:1070`, `:1271-1290`, `:2677`, `:2686`, `:2712`)
- Modify: `docs/components.md`, `docs/discovery-catalogue.md`

**Interfaces:**
- Produces: `EnphaseAPI._configure_blocker(self) -> str | None` (the old `ValueError` message, or None when the site
  can be configured); `_automatic_options(self) -> dict` (`{"skip_settings": ("pv_today", "pv_power")}` under
  `automatic_ignore_pv`, else `{}`); `_legacy_bindings(self) -> dict` (`{}` whenever `_configure_blocker()` is not
  None); `automatic_config(self) -> bool`; `check_automatic_config(self, slots) -> list`.
- Device id: `"enphase:{gateway_serial(self.today.get(site_id))}"`, one slot.

- [ ] **Step 1: Write the failing tests** in `tests/test_enphase_api.py`, registered in `run_enphase_api_tests`:
  - `test_enphase_opts_in_only_with_cfg_and_dtg`:
    - No CFG means `automatic_config()` returns False and `allow_automatic_config` is not called.
    - No DTG gives the same result.
    - With both, it opts in with `_automatic_options()`.
    - The Warn line `"Warn: Enphase: Automatic configuration skipped - <reason>"` is logged once per reason across repeated calls.
  - `test_enphase_opts_in_when_schedules_arrive_later`: cycle 1 has no schedules (not opted in), cycle 2 has CFG and DTG supported (opted in).
  - `test_enphase_ignore_pv_skips_pv`: `_automatic_options() == {"skip_settings": ("pv_today", "pv_power")}`.
  - `test_run_no_battery_returns_false_without_raising` keeps its name and assertion: `run()` returns False.
  - `test_enphase_run_without_dtg_is_an_error`: with automatic on and no DTG, `run()` returns False, the report is filed and the Warn is logged once over two cycles; once DTG is supported a later `run()` opts in and returns True.
  - Acceptance (`_enphase_site(cfg=True, dtg=True, ignore_pv=False, apps_yaml=None)`):
    - `test_accept_enphase_one_site`: args match the legacy bindings and the checker is quiet.
    - `test_accept_enphase_ignore_pv_keeps_user_pv`: `apps.yaml` `pv_today` and `pv_power` are kept.
    - `test_accept_enphase_manual_slot_kept`.
    - `test_accept_enphase_without_dtg_configures_nothing`: args equal `apps.yaml`, with no `inverter_type` written.
  - Checker: `test_enphase_checker_warns_on_difference`, `test_enphase_checker_never_raises`.
- [ ] **Step 2: Run them and watch them fail.** `./run_all --test enphase_api > /tmp/enphase.log 2>&1`.
- [ ] **Step 3: Implement.**
  - `run()` loses its `try/except ValueError`; it returns False while `_configure_blocker()` is not None and `automatic` is on, per the Global Constraints.
  - The checker is Solis's shape for one slot.
- [ ] **Step 4: Move the existing tests to `_apply_legacy(api)`.**
  - The two `*_raises` tests assert that `_configure_blocker()` returns the old message and `_legacy_bindings() == {}`.
  - The `:2677` and `:2686` contract tests compare the record with `_legacy_bindings()`.
  - The `:2712` test asserts that the catalogue is filed and that `run()` returns False.
- [ ] **Step 5: Run and pass**, then run the quick suite as in Task 1.
- [ ] **Step 6: Docs**, as in Task 1. The Enphase section says the site is configured only once charge and export scheduling are both supported.
- [ ] **Step 7: Commit** `feat(enphase): Enphase configured through discovery` after `./run_pre_commit`.

### Task 3: Growatt

Branch `feat/growatt-discovery`, from `origin/main`.

**Files:**
- Modify: `apps/predbat/growatt.py` (`automatic_config` `:710-752`, `build_discovery` `:1535-1571`, `_discovery_entities` `:1504-1533`, `run` `:1618-1623`; add `_automatic_options`, `_legacy_bindings`, the checker methods)
- Modify: `apps/predbat/tests/test_growatt.py` (`:422`, `:468`, `:968`, `:1610`, `:1652`)
- Modify: `docs/components.md`, `docs/discovery-catalogue.md`, `docs/superpowers/plans/2026-12-05-discovery-rollout-roadmap.md` (tick batch A)

**Interfaces:**
- Produces:
  - `GrowattAPI._discovery_entities(self, sn, counters) -> dict`. `counters` is the set of energy leaves every device reports; update every caller.
  - `_automatic_options(self) -> dict`, which is `{"skip_settings": ("pv_today", "pv_power") if self.automatic_ignore_pv else (), "keep_user_settings": ("export_limit",)}`.
  - `_legacy_bindings(self) -> dict`, which is `{}` with no devices.
  - `automatic_config(self) -> bool`.
  - `check_automatic_config(self, slots) -> list`.
- Device ids: `"growatt:{sn}"` in `device_list` order.

- [ ] **Step 1: Write the failing tests** in `tests/test_growatt.py`, registered in `run_growatt_tests`:
  - `test_growatt_record_counters_all_or_none`: with two devices, where only A reports `load_today` and both report `import_today`, neither record binds `load_today` and both bind `import_today`.
  - `test_growatt_record_counters_bound_once_every_device_reports`: the same site after B's `load_today` arrives, so both records bind it.
  - `test_growatt_automatic_config_opts_in`: it opts in with `_automatic_options()` and writes nothing.
  - `test_growatt_run_asks_until_opted_in`.
  - Acceptance (`_growatt_site(devices, apps_yaml=None, ignore_pv=False)`):
    - `test_accept_growatt_two_devices`: args match the legacy bindings and the checker is quiet.
    - `test_accept_growatt_rating_falls_back_per_slot`: B reports no battery capacity and `apps.yaml` has `soc_max: [5.0, 9.5]`, so `soc_max == ["sensor.predbat_growatt_<a>_battery_capacity", 9.5]` and the checker is quiet.
    - `test_accept_growatt_user_export_limit_wins`: `apps.yaml` `export_limit: [3000]` is kept, with an Info line and no Warn.
    - `test_accept_growatt_ignore_pv`.
    - `test_accept_growatt_partial_counters_not_summed`: B lacks `load_today`, so `load_today` is unchanged from `apps.yaml` (absent stays absent).
  - Checker: `test_growatt_checker_warns_on_difference`, `test_growatt_checker_never_raises`.
- [ ] **Step 2: Run them and watch them fail.** `./run_all --test growatt > /tmp/growatt.log 2>&1`.
- [ ] **Step 3: Implement.**
  - `build_discovery()` computes `counters` once across `device_list` and passes it to each `_discovery_entities()`.
  - `automatic_config()`, `run()` and the checker follow the Global Constraints. `run()` keeps its `first and not live_ok` deferral before asking.
  - The checker compares ratings only where the legacy bindings carry them, since they are all-or-none.
- [ ] **Step 4: Move the existing tests to `_apply_legacy(api)`.** The `:468` contract test compares the record with `_legacy_bindings()`, and the `:1610` test asserts that `export_limit` is in `keep_user_settings`.
- [ ] **Step 5: Run and pass**, then run the quick suite.
- [ ] **Step 6: Docs**, as in Task 1, and tick batch A in the roadmap.
- [ ] **Step 7: Commit** `feat(growatt): Growatt configured through discovery` after `./run_pre_commit`.

## Shared-file conflicts

The three PRs each edit the converted-components line in `docs/components.md` and the list in
`docs/discovery-catalogue.md`. Whichever merges second and third merges `main` in and keeps every name (no
force-push).
