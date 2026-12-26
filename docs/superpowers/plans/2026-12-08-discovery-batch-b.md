# Teslemetry, Sigenergy and Sunsynk through discovery: Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** The discovery coordinator configures Teslemetry, Sigenergy and Sunsynk inverters from their records, with
the old `automatic_config()` writes kept as `_legacy_bindings()` and a passive checker logging any difference.

**Architecture:** The batch A recipe (`solax.py` and `growatt.py` as converted in #6558 and #6561: `automatic_config`,
`_automatic_options`, `_legacy_bindings`, `check_automatic_config`, `_check_automatic_config`, `_log_check_once`,
`_warn_check`, `_check_manual_<x>_slots`), applied to each component with its own exceptions. One task per
component, each on its own branch from `main` and its own PR. Sunsynk also copies Growatt's two-phase
`_refresh_automatic_options()`.

**Tech Stack:** Python 3, Predbat component framework, `coordinator.py` / `bindings.py`, the repo's own test runner.

**Spec:** `docs/superpowers/specs/2026-12-08-discovery-batch-b-design.md`

## Global Constraints

- Start only after #6586 has merged: every branch is cut from `origin/main` containing it (`match_account_ids`,
  full-length slot lists). None of the three passes `match_account_ids`. _Superseded by #6762 (13 Dec 2026): Sigenergy
  now passes `match_account_ids` and Teslemetry `match_own_entities`._
- Line length 256 (Black), 250 (Flake8); a docstring on every new function and class (`interrogate` 100%).
- British English in code, comments and docs (CSpell `en-gb`); new words go in `.cspell/custom-dictionary-workspace.txt`.
- `lower_case_with_underscores` names. Never `git stash` in this checkout.
- Tests run from `coverage/` with output saved to a file, then read: `./run_all --test <name> > /tmp/<name>.log 2>&1`.
- Commits end with `Co-Authored-By: Claude Opus 5.5 <noreply@anthropic.com>`.
- `automatic_config()` never raises. It returns True once opted in. `run()` calls it at the point where it is called
  today, every cycle while automatic is on and the component has not opted in, not only on the first cycle.
- With no coordinator: log once `"Warn: <Name>: automatic configuration needs the discovery coordinator, which is not available - no inverter is configured"` and return False.
- Nothing to drive is an error only for Sunsynk (spec). Sigenergy's existing `return False` with no systems is
  unchanged; Teslemetry keeps waiting at its gate.
- Your values win where they do today: `keep_user_settings` holds each setting written today with `overwrite=False`
  that is not WRITTEN_TUNING (`bindings.py`). Exact tuples per task below.
- The checker follows Solis's contract, as in batch A:
  - synchronous, with no I/O;
  - never raises (a failure is one Info line and `[]`);
  - each distinct line logged once per process (`_log_check_once`);
  - Info where `apps.yaml` gives the slot a value for a kept or WRITTEN_TUNING setting, Warn otherwise;
  - `"<Name>: discovery configuration matches the previous automatic configuration"` when there is no Warn;
  - invert flags compared as bools, summed settings compared as multisets of the entities they count.
- A hand-written slot of the component's own `inverter_type` (lowercased) that no record took is a Warn from
  `_check_manual_<x>_slots()`, documented as outliving the checker. Never take such a slot over.
- No `reset_settings`. Each task adds `test_<x>_legacy_bindings_write_no_none` (the roadmap's drift test): no value
  in `_legacy_bindings()`, nor any list entry, is `None`.
- Existing tests that assert on what `automatic_config()` wrote now read the old configuration through a test helper
  `_apply_legacy(component)`. It writes `_legacy_bindings()` with `set_arg_auto`, passing `overwrite=False` for
  exactly the settings written that way today, as `tests/test_growatt.py:2881` does. Their assertions stay as they
  are. Contract tests that compare a record with `capture_automatic_config()` compare it with `_legacy_bindings()`.
- Acceptance tests go in each component's own test module. Each builds a real component on `MockBase` with a real
  `Coordinator` through `mock_base.CoordinatorHarness`, as `tests/test_discovery_automatic.py` `_solis_site()` does.
  It asserts args equal `_legacy_bindings()` under the rules above, with no checker Warn (`_checker_warnings(lines,
  component)` from that module).

## Review Focus

1. A user's `apps.yaml` that already holds the full old configuration (saved from a template or a dump): every slot
   keeps its place, nothing is counted twice, and the checker is quiet. Pinned by each task's
   `test_accept_<x>_apps_yaml_holds_old_config`.
2. Sunsynk energy totals arriving for one inverter a cycle after the other: no partial total is ever bound, the
   user's `apps.yaml` total survives in between, and the full total is bound once both report. Pinned by
   `test_accept_sunsynk_counter_arrives_later` (Task 3).
3. Teslemetry limits published on a later `fetch_site_info()` than the one that opted in: the coordinator binds them
   on the next report, where the old code never did. Pinned by `test_accept_teslemetry_limit_published_later`
   (Task 1).
4. Sunsynk restarted with cached ratings but a first live poll that fails: it must not opt in until a poll comes back
   and the parallel slaves have been waited for. Pinned by `test_sunsynk_run_does_not_opt_in_before_live_poll`
   (Task 3).
5. `automatic` switched off: none of the three opts in, reports are still filed, and nothing is written. Pinned by
   each task's `test_<x>_automatic_off_writes_nothing`.

---

### Task 1: Teslemetry

Branch `feat/teslemetry-discovery` from `origin/main`; this branch also carries the spec and this plan.

**Files:**
- Modify: `apps/predbat/teslemetry.py`:
  - `automatic_config` `:1380-1433`;
  - the `run` gate `:865-867`;
  - add `TESLEMETRY_KEEP_USER_SETTINGS`, `_legacy_bindings`, the checker methods and `_check_manual_tesla_slots`.
- Modify: `apps/predbat/tests/test_teslemetry.py`:
  - `:447`;
  - `:530-576`;
  - `:2588-2661`;
  - `:3099-3140`;
  - every `capture_automatic_config` contract test.
- Modify: `docs/components.md` (Teslemetry section `:1596`, converted list `:577`), `docs/discovery-catalogue.md` (converted list `:137`, checker lines `:497`)
- Add: `docs/superpowers/specs/2026-12-08-discovery-batch-b-design.md`, `docs/superpowers/plans/2026-12-08-discovery-batch-b.md`

**Interfaces:**
- Produces:
  - `TESLEMETRY_KEEP_USER_SETTINGS = ("soc_max", "battery_rate_max", "inverter_limit", "export_limit", "battery_min_soc")`;
  - `TESLEMETRY_INVERTER_TYPES = ("tesla",)`;
  - `TeslemetryAPI._legacy_bindings(self) -> dict`;
  - `TeslemetryAPI.automatic_config(self) -> bool` (async);
  - `TeslemetryAPI.check_automatic_config(self, slots) -> list`.
- The existing `self.automatic_done` is kept as the opted-in flag. It is set from `automatic_config()`'s return, not
  unconditionally.
- Device id: `build_discovery()`'s, `"teslemetry:{gateway serial}"` or `"teslemetry:site:{site_id}"`, one slot.
- The record (`_discovery_entities`) already matches the old writes; it is not changed.

- [ ] **Step 1: Write the failing tests** in `tests/test_teslemetry.py`, called from `test_teslemetry()`:
  - `test_teslemetry_legacy_bindings`: after site info with `soc_max` and all four limit sensors published:
    - `inverter_type == ["TESLA"]` and `num_inverters == 1`;
    - `grid_power_invert == [True]` and `battery_power_invert == [False]`;
    - `battery_min_soc == [0]`;
    - `battery_export_permitted == ["binary_sensor.<prefix>_teslemetry_battery_export_permitted"]` (the name `self.entity()` gives);
    - each limit present.

    With no limit sensors published, none of the four keys is present.
  - `test_teslemetry_legacy_bindings_write_no_none`.
  - `test_teslemetry_automatic_config_opts_in`: `allow_automatic_config` is called once with
    `keep_user_settings=TESLEMETRY_KEEP_USER_SETTINGS`, then `refresh_discovery()` once. It returns True and makes
    no `set_arg`/`set_arg_auto` call.
  - `test_teslemetry_no_coordinator_warns_once`.
  - `test_teslemetry_run_asks_until_opted_in`:
    - not asked before `soc_max` is published;
    - asked on the next two cycles when the first answers False;
    - not asked again once one answers True;
    - `run()` returns True throughout.
  - `test_teslemetry_automatic_off_writes_nothing`.
  - Acceptance, with helper `_teslemetry_site(apps_yaml=None, limits=True) -> (base, api, log_lines)`:
    - `test_accept_teslemetry_site`;
    - `test_accept_teslemetry_apps_yaml_holds_old_config`;
    - `test_accept_teslemetry_user_values_win`: `apps.yaml` gives `soc_max: [13.5]`, `export_limit: [5000]` and
      `battery_min_soc: [10]`. All three are kept, with one Info line each and no Warn;
    - `test_accept_teslemetry_user_export_permitted_wins`: `apps.yaml` gives `battery_export_permitted: [False]`. It
      is kept, with one Info line and no Warn;
    - `test_accept_teslemetry_manual_slot_kept`: a GivTCP-style slot 0 stays slot 0, and Tesla takes slot 1;
    - `test_accept_teslemetry_leftover_tesla_slot_warns`: an `apps.yaml` slot 0 with `inverter_type: TESLA` and a
      `charge_start_service` is kept, so `num_inverters == 2`. One Warn names slot 0 and contains
      `"almost certainly the same Powerwall"` and `"remove that slot from apps.yaml"`;
    - `test_accept_teslemetry_limit_published_later`: the site opts in with no `export_limit` sensor. The sensor is
      published and a later cycle reports, so `export_limit == [<the sensor>]`.
  - Checker:
    - `test_teslemetry_checker_warns_on_difference`: changing `base.args["reserve"][0]` gives one Warn naming
      `reserve[0]`;
    - `test_teslemetry_checker_never_raises`.
- [ ] **Step 2: Run them and watch them fail.** `cd coverage && ./run_all --test teslemetry > /tmp/teslemetry.log 2>&1`. Expected: the new tests fail (`_legacy_bindings` missing, `automatic_config` writing).
- [ ] **Step 3: Implement.**
  - `_legacy_bindings()` is today's writes as a dict, with the limits conditional on their sensor as today.
  - `automatic_config()`, the gate and the checker follow the Global Constraints.
  - The Warn from `_check_manual_tesla_slots()` reads `"Warn: Teslemetry: inverter slot {n} is configured by hand as {type} beside the Powerwall discovery configures - it is almost certainly the same Powerwall, so remove that slot from apps.yaml, or it is counted and driven twice"`.
- [ ] **Step 4: Move the existing tests.** The tests at `:447`, `:530-576` and `:3099-3140` use `_apply_legacy(api)`
  with `overwrite=False` for `TESLEMETRY_KEEP_USER_SETTINGS`. The hybrid tests at `:2588-2661` keep their record
  assertions and drop `automatic_config()`.
- [ ] **Step 5: Run and pass.** Run `./run_all --test teslemetry --test teslemetry_sim --test teslemetry_soc_estimate > /tmp/teslemetry.log 2>&1`. Expected: all pass. Then run `./run_all --quick > /tmp/quick.log 2>&1`. Expected: no failures.
- [ ] **Step 6: Docs.**
  - In the `docs/components.md` Teslemetry section, say that configuration comes through discovery.
  - Say which `apps.yaml` values win, including `battery_export_permitted`.
  - Say that a leftover `TESLA` slot is warned about and must be removed (the spec's release-note wording).
  - Add Teslemetry to both converted lists and its checker line to `docs/discovery-catalogue.md`.
- [ ] **Step 7: Commit** spec, plan, code, tests and docs as `feat(teslemetry): Teslemetry configured through discovery`. Run `cd coverage && ./run_pre_commit` first. Expected: every hook passes.

### Task 2: Sigenergy

Branch `feat/sigenergy-discovery`, from `origin/main` (`git checkout -b feat/sigenergy-discovery origin/main`).

**Files:**
- Modify: `apps/predbat/sigenergy.py`:
  - `automatic_config` `:2962-3030`;
  - `build_discovery` `:2917-2960` (add `extra_entities`);
  - the `run` call `:4085-4086`;
  - add `SIGENERGY_KEEP_USER_SETTINGS`, `_legacy_bindings`, the checker methods and `_check_manual_sigenergy_slots`.
- Modify: `apps/predbat/tests/test_sigenergy.py` (`:618-640`, `:808-855`, `:1074-1105`, `:1136-1180`, and the record contract tests)
- Modify: `docs/components.md` (Sigenergy section `:1770`, converted list), `docs/discovery-catalogue.md`

**Interfaces:**
- Produces:
  - `SIGENERGY_KEEP_USER_SETTINGS = ("export_limit", "battery_min_soc")`;
  - `SIGENERGY_INVERTER_TYPES = ("sig", "sigcloud")`;
  - `SigenergyAPI._discovery_extra_entities(self, system_id) -> dict`, which returns
    `{"pv_today": [{"entity_id": "sensor.{prefix}_sigenergy_{slug}_third_party_pv_lifetime", "access": "r", "unit": "kWh"}]}`
    for every system, unconditionally, as the old writes were;
  - `_legacy_bindings(self) -> dict`, which is `{}` with no systems;
  - `automatic_config(self) -> bool`;
  - `check_automatic_config(self, slots) -> list`;
  - `automatic_config_done: bool`.
- `automatic_config()` calls `bind_car_charging_energy()` and `log_undecided_hybrid()` only after a successful
  opt-in. The `:4076` history-refresh rebind is unchanged.
- Device ids: `build_discovery()`'s, one per system in `self.systems` order.

- [ ] **Step 1: Write the failing tests** in `tests/test_sigenergy.py`, registered in `run_sigenergy_tests`:
  - `test_sigenergy_record_has_third_party_pv_extra`: each of two records carries `extra_entities["pv_today"]` naming
    its own system's `third_party_pv_lifetime`.
  - `test_sigenergy_legacy_bindings`: for two systems, `pv_today` has four entries (native, native, third-party,
    third-party), and `inverter_type == ["SIGCLOUD", "SIGCLOUD"]`.
  - `test_sigenergy_legacy_bindings_write_no_none`.
  - `test_sigenergy_automatic_config_opts_in`: opts in with `keep_user_settings=SIGENERGY_KEEP_USER_SETTINGS`, then
    `refresh_discovery()` once, then `bind_car_charging_energy()`. No `set_arg` call except `car_charging_energy`.
  - `test_sigenergy_no_coordinator_warns_once`: `car_charging_energy` is not bound.
  - `test_sigenergy_run_asks_until_opted_in`.
  - `test_sigenergy_automatic_off_writes_nothing`.
  - Acceptance, with helper `_sigenergy_site(systems=1, apps_yaml=None, ev=False)`:
    - `test_accept_sigenergy_two_systems`: args equal the legacy bindings, with `pv_today` compared as a multiset,
      and the checker is quiet;
    - `test_accept_sigenergy_apps_yaml_holds_old_config`;
    - `test_accept_sigenergy_user_values_win`: `export_limit` and `battery_min_soc` from `apps.yaml` are kept, with
      Info and no Warn;
    - `test_accept_sigenergy_manual_slot_kept`;
    - `test_accept_sigenergy_leftover_sig_slot_warns`: an `apps.yaml` slot with `inverter_type: SIG` gives one Warn
      naming it;
    - `test_accept_sigenergy_car_energy_still_bound`: with an AC charger's `TO_EVAC > 0`, `car_charging_energy`
      names its lifetime sensor after opt-in.
  - Checker: `test_sigenergy_checker_warns_on_difference`, `test_sigenergy_checker_never_raises`.
- [ ] **Step 2: Run them and watch them fail.** `./run_all --test sigenergy > /tmp/sigenergy.log 2>&1`.
- [ ] **Step 3: Implement.**
  - `build_discovery()` passes `extra_entities=self._discovery_extra_entities(system_id)` to `inverter_record`, as
    `fox.py` does.
  - `run()` asks `if self.automatic and not self.automatic_config_done`, at today's place. Its return value is
    unchanged.
  - The checker's per-slot comparison maps legacy index *i* to the slot of system *i*'s device id. Its `pv_today`
    compares the whole args list with the legacy list as multisets.
- [ ] **Step 4: Move the existing tests.**
  - The tests at `:618-640`, `:808-855` and `:1074-1105` use `_apply_legacy(api)`, with `overwrite=False` for
    `SIGENERGY_KEEP_USER_SETTINGS`, `inverter_limit_charge` and `inverter_limit_discharge`.
  - The car tests at `:1136-1180` opt in through the recorder from Step 1 before calling `automatic_config()`, and
    keep their assertions.
  - The contract tests compare the record, including its extras, with `_legacy_bindings()`.
- [ ] **Step 5: Run and pass**, then the quick suite, as in Task 1.
- [ ] **Step 6: Docs**, as in Task 1. In the Sigenergy section, say that the car charger energy is still bound by
  the integration, and that a system added after start-up needs a restart.
- [ ] **Step 7: Commit** `feat(sigenergy): Sigenergy configured through discovery` after `./run_pre_commit`.

### Task 3: Sunsynk

Branch `feat/sunsynk-discovery`, from `origin/main`.

**Files:**
- Modify: `apps/predbat/sunsynk.py`:
  - `automatic_config` `:1950-2040`;
  - `_discovery_sensor_bindings` `:2084-2118`;
  - `_discovery_entities` `:2120-2160`;
  - `build_discovery` `:2162-2220`;
  - `run` `:2390-2420`;
  - add `_counters_every_device_reports`, `_automatic_options`, `_skip_order`, `_refresh_automatic_options`,
    `_legacy_bindings`, the checker methods and `_check_manual_sunsynk_slots`.
- Modify: `apps/predbat/bindings.py:57-58` (the comment only: `battery_charge_today`/`battery_discharge_today` are
  per inverter, decided by the Sunsynk conversion)
- Modify:
  - `apps/predbat/tests/test_sunsynk_config.py`: `:203-323` and `:540-610`;
  - `apps/predbat/tests/test_sunsynk_parallel.py`: `:567-600` and `:660-680`;
  - `apps/predbat/tests/test_sunsynk_api.py`: `:1623`.
- Modify: `docs/components.md` (Sunsynk section `:1903`, converted list), `docs/discovery-catalogue.md`, `docs/superpowers/plans/2026-12-05-discovery-rollout-roadmap.md` (tick batch B)

**Interfaces:**
- Produces:
  - `SUNSYNK_INVERTER_TYPES = ("sk", "sunsynkcloud")`;
  - `SunsynkAPI._counters_every_device_reports(self) -> set`: the `SUNSYNK_ENERGY` leaves in every driven inverter's
    sticky bindings;
  - `_discovery_entities(self, sn, counters) -> dict`, which drops each `SUNSYNK_ENERGY` leaf not in `counters`
    (update every caller);
  - `_automatic_options(self) -> dict`, which returns
    `{"skip_settings": self._skip_order(skip), "keep_user_settings": ("battery_size_power",)}`. `skip` holds
    `pv_today` and `pv_power` under `automatic_ignore_pv`, plus every `SUNSYNK_ENERGY` leaf not in `counters`;
  - `_refresh_automatic_options(self, before_report=False)` and `automatic_options_sent`, exactly Growatt's;
  - `_legacy_bindings(self) -> dict`, which is `{}` when `inverter_list` is empty;
  - `automatic_config(self) -> bool`;
  - `check_automatic_config(self, slots) -> list`;
  - `automatic_config_done: bool`;
  - `automatic_no_inverter_warned: bool`.
- Ratings stay per device in the record: `_discovery_sensor_bindings` already binds them per inverter. Only the
  energy leaves become fleet-wide.
- Device ids: `"sunsynk:{sn}"` in `inverter_list` order.

- [ ] **Step 1: Write the failing tests** in `tests/test_sunsynk_config.py`, registered in `run_sunsynk_config_tests`:
  - `test_sunsynk_record_energy_all_or_none`: with two inverters, where only A reports `load_today` and both report
    `import_today`, neither record binds `load_today`, and both bind `import_today`. After B's `load_today` arrives,
    both bind it.
  - `test_sunsynk_record_ratings_per_device`: B reports no `battery_rate_max`, so A's record binds it and B's does
    not.
  - `test_sunsynk_legacy_bindings_write_no_none`.
  - `test_sunsynk_automatic_config_opts_in`: opts in with `_automatic_options()` and writes nothing.
  - `test_sunsynk_options_skip_incomplete_counters`: with `load_today` missing on B, `"load_today"` is in
    `skip_settings`. Under ignore-PV, `pv_today` and `pv_power` are in it as well.
  - `test_sunsynk_no_inverter_is_an_error`: with automatic on and `inverter_list` empty, `run()` returns False twice.
    The report is filed, the Warn
    `"Warn: Sunsynk: automatic configuration found no inverter Predbat can drive"` is logged once, and
    `update_success_timestamp` did not run.
  - `test_sunsynk_run_asks_until_opted_in`.
  - `test_sunsynk_run_does_not_opt_in_before_live_poll`: the first live poll fails, so it does not opt in. A later
    good poll opts in.
  - `test_sunsynk_automatic_off_writes_nothing`.
  - Acceptance, with helper `_sunsynk_site(devices, apps_yaml=None, ignore_pv=False)`:
    - `test_accept_sunsynk_two_inverters`;
    - `test_accept_sunsynk_apps_yaml_holds_old_config`;
    - `test_accept_sunsynk_rating_falls_back_per_slot`: B reports no `inverter_limit`, and `apps.yaml` has
      `inverter_limit: [5000, 3600]`. The result is `inverter_limit == [<A's sensor>, 3600]`, and the checker is
      quiet;
    - `test_accept_sunsynk_user_size_power_wins`: an `apps.yaml` `battery_size_power` is kept, with Info;
    - `test_accept_sunsynk_counter_arrives_later`: `apps.yaml` gives `load_today: [sensor.user_load]`, and B lacks
      `load_today`, so it stays `[sensor.user_load]`. After B reports and the next two cycles, it is both
      inverters' sensors, and no cycle in between leaves it cleared;
    - `test_accept_sunsynk_ignore_pv`;
    - `test_accept_sunsynk_parallel_group_one_slot`;
    - `test_accept_sunsynk_leftover_sk_slot_warns`.
  - Checker: `test_sunsynk_checker_warns_on_difference`, `test_sunsynk_checker_never_raises`. The checker compares
    the ratings and the energy leaves only where the legacy bindings carry them.
- [ ] **Step 2: Run them and watch them fail.** `./run_all --test sunsynk_config > /tmp/sunsynk.log 2>&1`.
- [ ] **Step 3: Implement.**
  - `build_discovery()` computes `counters` once and passes it to each `_discovery_entities()`.
  - `run()`:
    - keeps both `first`-only deferrals;
    - calls `_refresh_automatic_options(before_report=True)` before `refresh_discovery()` and
      `_refresh_automatic_options()` after it, as Growatt does;
    - then asks while not opted in.
  - With automatic on and an empty `inverter_list`, `run()` logs the Warn once and returns False, after the report is
    filed and before `update_success_timestamp()`.
  - `bindings.py:57-58`: replace the "not checked" sentence with: Sunsynk binds them per inverter, all-or-none across
    the fleet, and nothing reads them.
- [ ] **Step 4: Move the existing tests.**
  - `test_sunsynk_config.py:203-323`, `test_sunsynk_parallel.py:567-600` and `test_sunsynk_api.py:1623` use
    `_apply_legacy(s)`, with `overwrite=False` for `soc_max_fallback` and `battery_size_power`.
  - The record contract tests (`:540-610`, parallel `:589`) compare with `_legacy_bindings()` on fixtures where every
    inverter reports everything.
  - The parallel test at `:675` asserts that the component has not opted in before the slave is read.
- [ ] **Step 5: Run and pass.** Run `./run_all -k sunsynk > /tmp/sunsynk.log 2>&1`, then the quick suite.
- [ ] **Step 6: Docs**, as in Task 1. In the Sunsynk section, say:
  - that ratings are now per inverter;
  - that energy totals are still bound only when every inverter reports them;
  - that automatic configuration with no inverter to drive is now an error.

  Tick batch B in the roadmap.
- [ ] **Step 7: Commit** `feat(sunsynk): Sunsynk configured through discovery` after `./run_pre_commit`.

## Shared-file conflicts

The three PRs each edit the converted-components line in `docs/components.md` and the lists in
`docs/discovery-catalogue.md`. Whichever merges second and third merges `main` in and keeps every name (no
force-push).
