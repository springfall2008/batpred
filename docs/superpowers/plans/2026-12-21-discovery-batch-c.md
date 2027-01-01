# Deye, AlphaESS and Hanchu through discovery: Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** The discovery coordinator configures Deye, AlphaESS and Hanchu inverters from their records, and decides
`inverter_reserve_max` per inverter.

**Architecture:** The three components have the same shape (`device_list`, `device_energy`, the same four energy totals),
so the recipe that batches A and B copied into each component is written once, as a mixin in a new file. Each component
keeps only its old writes (`_legacy_bindings()`) and its exceptions. The `inverter_reserve_max` rule is a new setting
group in `bindings.py`, decided in `desired_args()`.

**Tech Stack:** Python 3, Predbat component framework, `coordinator.py` / `bindings.py`, the repo's own test runner.

**Spec:** `docs/superpowers/specs/2026-12-21-discovery-batch-c-design.md`

## Pull requests

| PR | Tasks | Branch | Cut from |
|---|---|---|---|
| 1 | 1 and 2 | `feat/deye-discovery` | `feat/discovery-batch-c` (carries the spec and this plan) |
| 2 | 3 | `feat/alphaess-discovery` | `origin/main`, once PR 1 has merged |
| 3 | 4 and 5 | `feat/hanchu-discovery` | `origin/main`, once PR 1 has merged |

PRs 2 and 3 need the mixin from PR 1, but not each other. Pushing a branch and opening a PR need the maintainer's go-ahead.

## Global Constraints

- Line length 256 (Black), 250 (Flake8). A docstring on every new function and class (`interrogate` 100%).
- British English (CSpell `en-gb`); new words go in `.cspell/custom-dictionary-workspace.txt`.
- `lower_case_with_underscores` names. No bare `git stash`: the stash is shared between worktrees.
- Run GitNexus `impact` (upstream) before editing any existing symbol and `detect_changes` before each commit. Tell the
  maintainer about a HIGH or CRITICAL result before going on.
- Tests run from `coverage/` with output saved to a file, then read: `./run_all --test <name> > /tmp/<name>.log 2>&1`.
  A worktree has no `coverage/venv` of its own; use the main checkout's.
- `git add` a new file before running pre-commit, or it is skipped. Commits end with
  `Co-Authored-By: Claude Opus 5.6 <noreply@anthropic.com>`.
- `automatic_config()` never raises. With no coordinator it logs once
  `"Warn: <Name>: automatic configuration needs the discovery coordinator, which is not available - no inverter is configured"`
  and returns False. `run()` asks at today's place, every cycle until it returns True.
- None of the three passes `keep_user_settings`, `reset_settings`, `match_account_ids` or `match_own_entities`.
- The checker is synchronous, does no I/O, never raises, and logs each distinct line once per process.
- `<Name>` in log lines is `DEYE`, `AlphaESS` or `Hanchu`, as each component logs today.

## Review Focus

1. The cloud lists the same inverters in a different order on a later poll: every inverter keeps its slot, nothing is
   rewritten and the checker stays quiet. Pinned by `test_mixin_device_order_change` (Task 1).
2. A total is missing only because of one inverter, and that inverter goes away: the total becomes bound for the rest.
   Pinned by `test_accept_alphaess_unbind_the_only_one_without_a_total` (Task 3).
3. Hanchu's cloud is down after configuring, so its records are retained: the 45% limit stays while another source
   reports. Pinned by `test_reserve_limit_retained_record` (Task 4).
4. `inverter_reserve_max` written as text (`"98"`) or as a list shorter than the inverter count: text compares as a
   number, and a missing entry counts as no user value. Pinned by `test_reserve_limit_text_and_short_list` (Task 4).
5. `automatic` switched off: the report is still filed and nothing is written. Pinned by `test_mixin_automatic_off` (Task 1).

---

### Task 1: The shared recipe

**Files:**
- Create: `apps/predbat/discovery_config.py`
- Create: `apps/predbat/tests/discovery_config_helpers.py`, `apps/predbat/tests/test_discovery_config.py`
- Modify: `apps/predbat/unit_test.py` (register `("discovery_config", run_discovery_config_tests, "Shared automatic configuration through discovery", False)`)

**Interfaces:**
- Consumes, from `ComponentBase`: `allow_automatic_config`, `refresh_discovery`, `discovery_slot_map`,
  `discovery_standby`, `apps_yaml_value`. From the component: `device_list`, `device_energy` (`{sn: {total: value}}`),
  `automatic`, `automatic_ignore_pv`.
- Produces `class DiscoveryConfigMixin` in `discovery_config.py`. Its state is class-level and immutable, replaced on the
  instance, because the test mocks skip `initialize()`:

| Member | Meaning |
|---|---|
| `DISCOVERY_NAME`, `DISCOVERY_PREFIX`, `DISCOVERY_INVERTER_TYPES` | set by the component, e.g. `"DEYE"`, `"deye"`, `("deyecloud",)`; a device id is `"<prefix>:<sn>"` |
| `automatic_config_done = False`, `automatic_options_sent = None`, `automatic_unavailable_warned = False` | opt-in state |
| `automatic_logged = frozenset()`, `energy_totals_seen = frozenset()` | lines logged once; `(sn, total)` pairs seen |
| `complete_energy_totals(self) -> list` | adds what `device_energy` holds now to `energy_totals_seen`, then returns the `COMPACT_SETTINGS` totals every serial in `device_list` has been seen to report (`[]` with no devices) |
| `user_energy_totals(self) -> tuple` | hook, `()` here |
| `_automatic_options(self) -> dict` | `{"skip_settings": <sorted tuple>}`: incomplete totals, `user_energy_totals()`, and `pv_today`/`pv_power` under `automatic_ignore_pv` |
| `file_discovery_report(self)` | what `run()` calls in place of `refresh_discovery()`: add new skips, `refresh_discovery()`, then send the options as they are, then warn about incomplete totals |
| `async automatic_config(self) -> bool` | opts in, logs `_legacy_bindings(log=...)`'s lines, calls `refresh_discovery()`, awaits `_after_opt_in()`, returns True. False, writing nothing, with automatic off or no devices |
| `async _after_opt_in(self)` | hook, does nothing here |
| `async configure_until_done(self)` | what `run()` calls: `if self.automatic and not self.automatic_config_done`, ask and keep the answer |
| `check_automatic_config(self, slots) -> list` | the checker |
| `_check_extra(self, warnings, slots)` | hook for a component's own checks; `slots` is `{serial: slot}` |
| `_log_automatic_once(self, line)` | logs a line the first time it is seen |
| `_legacy_bindings(self, log=None) -> dict` | supplied by the component; pure |

- Produces, in `tests/discovery_config_helpers.py`:
  - `attach_coordinator(component, name, apps_yaml=None) -> (base, harness)`, as `_attach_coordinator` in `tests/test_sunsynk_config.py:1385`;
  - `opt_in_only(component, answer=True) -> (opt_ins, refreshes)`, as `_sk_opt_in_only` there;
  - `apply_legacy(component, keep=()) -> dict`: writes `_legacy_bindings(log=component.log)` with `set_arg_auto`,
    `overwrite=False` for the names in `keep`;
  - `site_lines(component, harness) -> list`, `checker_warnings(lines, name) -> list` (lines starting `"Warn: <name>: discovery"`);
  - `assert_matches_legacy(base, component, offset=0)`, as `_assert_sk_matches_legacy` there, leaving out `inverter_reserve_max`.

The options order around the report is Growatt's and Sunsynk's (`sunsynk.py:2033`): before the report, the skips sent are
the union of the old and new ones; after it, exactly the new ones. Sent the other way round, a pass on the previous
report would clear the user's total.

The checker follows `sunsynk.py:2189-2242` with these differences:
- legacy entry *i* is `device_list[i]`;
- a setting in `skip_settings` is not compared; one in `user_energy_totals()` logs
  `"Info: <Name>: <setting> keeps your apps.yaml value, as the previous automatic configuration did"`;
- there are no kept or tuning settings, so that code is left out;
- the hand-slot Warn reads `"Warn: <Name>: inverter slot {n} is configured by hand as {type} beside the <Name> inverter(s) discovery configures - if it is the same inverter, remove that slot from apps.yaml, or it is counted and driven twice"`.
  Its method's docstring says to keep it when the rest of the checker is retired.

The incomplete-total Warn names the inverters, so one that joins later is logged too:
`"Warn: <Name>: not every inverter reports {total} (missing from {serials}), so it is not configured from discovery - set it in apps.yaml if it never arrives"`.
It is logged only once opted in, and not for a total in `user_energy_totals()` or under `automatic_ignore_pv`.

- [ ] **Step 1: Write the helpers and the failing tests.** `tests/test_discovery_config.py` uses a small fake component,
  `FakeCloud(DiscoveryConfigMixin, ComponentBase)`, on `MockBase`. Its `build_discovery()` gives one `inverter_record` per
  serial (`soc_percent`, `reserve`, and each total in `complete_energy_totals()`), and `_legacy_bindings()` gives the same.
  - `test_mixin_totals_kept_once_seen`: two inverters report `load_today`; one then loses it from `device_energy`.
    `complete_energy_totals()` still contains `"load_today"`, and `args["load_today"]` is unchanged after `file_discovery_report()`.
  - `test_mixin_totals_all_or_none`: with `load_today` missing on B, `"load_today" in _automatic_options()["skip_settings"]`.
  - `test_mixin_total_arrives_later`: `apps_yaml={"load_today": ["sensor.user_load"]}` and B lacks it. Wrap
    `base.set_arg` to record writes: `args["load_today"] == ["sensor.user_load"]` until B reports, no write of `None`
    is ever recorded for it, and after the next `file_discovery_report()` it is both inverters' sensors.
  - `test_mixin_inverter_joins_without_a_total`: A alone is configured, then B joins without `load_today`:
    `num_inverters == 2`, `args["load_today"] == [<A's sensor>]`, one Warn containing `"missing from B"`. Once B reports,
    both are bound.
  - `test_mixin_ignore_pv`: the user's `pv_today` and `pv_power` are kept and the checker is quiet.
  - `test_mixin_opts_in_once`: with `opt_in_only`, `configure_until_done()` twice gives one opt-in with exactly
    `{"skip_settings": ()}`, one refresh, and `_after_opt_in()` awaited once.
  - `test_mixin_asks_until_opted_in`: `answer=False` twice then True: three requests, one unavailable Warn, and
    `_after_opt_in()` awaited only on the third.
  - `test_mixin_automatic_off`: `file_discovery_report()` files the report, `configure_until_done()` writes nothing.
  - `test_mixin_device_order_change`: reverse `device_list`, file again: `args` is equal to a copy taken before, no Warn.
  - `test_mixin_manual_slot_kept`: a GivTCP-style hand slot 0 stays, and the fakes take slots 1 and 2.
  - `test_mixin_own_type_hand_slot_warns`: one Warn naming slot 0.
  - `test_mixin_checker_warns_on_difference`: after `args["reserve"][0] = "number.someone_else"`, one Warn naming `reserve[0]`.
  - `test_mixin_checker_never_raises`: `_legacy_bindings` raising gives `[]` and one Info line over two calls.
- [ ] **Step 2: Run and watch them fail.** `cd coverage && ./run_all --test discovery_config > /tmp/discovery_config.log 2>&1`. Expected: import error for `discovery_config`.
- [ ] **Step 3: Implement `DiscoveryConfigMixin`.**
- [ ] **Step 4: Run and pass**, same command. Expected: no failures.
- [ ] **Step 5: Commit** `feat(discovery): share the automatic configuration recipe between components`.

### Task 2: Deye

**Files:**
- Modify: `apps/predbat/deye.py`: the class line `:94`, `automatic_config` `:1225` (becomes `_legacy_bindings`),
  `_discovery_entities` `:1289`, `build_discovery` `:1357`, `run` `:1702`
- Modify: `apps/predbat/tests/test_deye_api.py`, `apps/predbat/tests/test_deye_publish.py`
- Modify: `docs/components-inverters.md` (`:58` and the Deye notes `:847`), `docs/discovery-catalogue.md` (`:137` and the
  checker lines after Sunsynk's `:530`), the roadmap

**Interfaces:**
- Consumes: Task 1's mixin and helpers.
- Produces: `class DeyeAPI(DiscoveryConfigMixin, ComponentBase, OAuthMixin, TouScheduleMixin)` and
  `_discovery_entities(self, sn, complete_totals)`. A total is in the record only when it is in `complete_totals`
  (`complete_energy_totals()`, worked out once per `build_discovery()`). Ratings stay per inverter, as they are.

- [ ] **Step 1: Write the failing tests** in `test_deye_api.py`, using `_deye_driven_fleet()`:
  - `test_deye_legacy_bindings`: for two inverters, `inverter_type == ["DeyeCloud", "DeyeCloud"]`, `num_inverters == 2`,
    all three invert flags `[False, False]`, and entity ids with lower-case serials.
  - `test_deye_legacy_bindings_write_no_none`: no value, nor any list entry, is `None`.
  - `test_deye_record_keeps_total_through_partial_poll`: after `device_energy["INV1"] = {}`, the record still binds `load_today`.
  - `test_deye_run_does_not_opt_in_before_live_poll`: a first live poll that fails gives no opt-in; a later good one does.
  - `test_deye_run_configures_through_discovery`: `run()` with automatic on makes no `set_arg` call of its own.
  - Acceptance, with `_deye_site(serials, apps_yaml=None, setup=None) -> (base, d, harness)`: each ends with
    `checker_warnings(...) == []`:
    - `test_accept_deye_one_inverter`, `test_accept_deye_two_inverters`: `assert_matches_legacy`;
    - `test_accept_deye_apps_yaml_holds_old_config`: `apps_yaml` is another fleet's `_legacy_bindings()`;
      `num_inverters` stays 2 and `load_today` has two entries;
    - `test_accept_deye_manual_slot_kept`: `assert_matches_legacy(offset=1)`;
    - `test_accept_deye_rating_falls_back_per_slot`: B has no RatedPower and `apps.yaml` has `inverter_limit: [5000, 3600]`:
      `[<A's sensor>, 3600]`;
    - `test_accept_deye_record_wins_over_user_rating`: `apps.yaml` `soc_max: [10]` is replaced by the sensor, as today.
- [ ] **Step 2: Run and watch them fail.** `./run_all -k deye > /tmp/deye.log 2>&1`.
- [ ] **Step 3: Implement.** `_legacy_bindings(log=None)` is today's writes as a dict, logging today's rating Warns
  through `log`; the energy Warn moves to the mixin. `run()` calls `file_discovery_report()` where it calls
  `refresh_discovery()`, and `await self.configure_until_done()` where it calls `automatic_config()`. Update the comments
  there that say automatic configuration runs on the first cycle alone.
- [ ] **Step 4: Move the existing tests.** Those in `test_deye_publish.py` that call `automatic_config()` (from `:248`) use
  `apply_legacy(d)` and keep their assertions, except that the missing-total one checks the mixin's Warn through a site.
  In `test_deye_api.py`, `capture_automatic_config(d)` becomes `d._legacy_bindings()`; the mixed-fleet test (`:945`)
  now expects `load_today` in neither record; fakes for `automatic_config` return True.
- [ ] **Step 5: Run and pass.** `-k deye`, `--test discovery_config`, `--test discovery_contract`,
  `--test discovery_catalogue`, then `./run_all --quick > /tmp/quick.log 2>&1`. Expected: no failures.
- [ ] **Step 6: Docs.** In the Deye notes: configuration comes through discovery, hand-configured inverters are kept,
  ratings are per inverter, and totals need every inverter. Add Deye to both converted lists and describe its checker line.
  In the roadmap: tick 6(a) with the rule chosen; mark "Startup with stored records" dropped (maintainer, 21 Dec 2026);
  mark section 2 held until batch C is done, with the finding that a Hub that has lost its cloud link runs its last plan
  itself, so switching away from it could leave two controllers; add Deye's conversion.
- [ ] **Step 7: Commit** `feat(deye): Deye configured through discovery` after `./run_pre_commit`. Expected: every hook passes.

### Task 3: AlphaESS

**Files:**
- Modify: `apps/predbat/alphaess.py`: the class line `:113`, `automatic_config` `:822`, `_discovery_entities` `:908`,
  `build_discovery` `:951`, `_handle_unbind_event` `:2013`, `run` `:2156`
- Modify: `apps/predbat/tests/test_alphaess_api.py`, `test_alphaess_publish.py`, `test_alphaess_control.py`
- Modify: `docs/components-inverters.md` (`:58`, AlphaESS notes `:943`), `docs/discovery-catalogue.md`, the roadmap

**Interfaces:**
- Consumes: Task 1's mixin and helpers.
- Produces:
  - `DISCOVERY_NAME = "AlphaESS"`, `DISCOVERY_PREFIX = "alphaess"`, `DISCOVERY_INVERTER_TYPES = ("alphaesscloud",)`;
  - `_discovery_entities(self, sn, complete_totals)`;
  - `_bind_car_charging(self)`: today's `car_charging_energy`/`car_charging_power` writes and their log lines;
  - `_after_opt_in()`: `_bind_car_charging()`, then `await self.log_undecided_hybrid()`.
- `_legacy_bindings()` leaves the car settings out. It logs the rating Warns and the `export_limit` Warn.
- The unbind log line ends: `"Predbat can no longer read or control it. While other systems remain, discovery drops it from the plan; if apps.yaml itself configures it, remove it there. Re-bind it from the portal or the CLI to use it again."`

- [ ] **Step 1: Write the failing tests.**
  - The Task 2 set, named for AlphaESS: legacy bindings, no `None`, partial poll, no opt-in before a live poll, and the
    six acceptance tests (the rating tests use `inverter_limit` with no `poinv`, and `soc_max`).
  - `test_alphaess_car_settings_written_once`: with a charger, `car_charging_energy` and `car_charging_power` are written
    on opting in, not again on the next cycle, and not at all with no coordinator.
  - `test_accept_alphaess_restart_with_a_failed_first_poll`: a new component on the same coordinator as a configured one,
    whose first poll fails, leaves the four totals unchanged, never writing one as `None`.
  - `test_accept_alphaess_unbind_one_of_two`: `num_inverters == 1`, `inverter_type == ["AlphaESSCloud"]`, and
    `load_today` holds only the remaining system's sensor.
  - `test_accept_alphaess_unbind_one_of_two_in_apps_yaml`: `apps.yaml` holds both and the first is unbound:
    `num_inverters == 2` and slot 0 keeps its `reserve` entity. The log line contains `"remove it there"`.
  - `test_accept_alphaess_unbind_the_only_system`: `run()` returns False, and `args` is unchanged.
  - `test_accept_alphaess_unbind_the_only_one_without_a_total`: B never reported `import_today`; after B is unbound,
    `args["import_today"] == [<A's sensor>]`.
- [ ] **Step 2: Run and watch them fail.** `./run_all -k alphaess > /tmp/alphaess.log 2>&1`.
- [ ] **Step 3: Implement**, with `run()` changed as in Task 2.
- [ ] **Step 4: Move the existing tests** as in Task 2. The car tests (`test_alphaess_publish.py:361-450`) call
  `_bind_car_charging()`. The hybrid tests (`:173-257`) call `_after_opt_in()`. `test_alphaess_run_only_calls_automatic_config_on_the_first_cycle`
  has its fake return True, still expects one call, and its docstring says the opt-in, not the first cycle, ends the asking.
- [ ] **Step 5: Run and pass**, as in Task 2 with `-k alphaess`.
- [ ] **Step 6: Docs**, as in Task 2, plus: what unbinding a system does in each of the three cases, and that the EV
  charger settings are still set by AlphaESS itself. Add AlphaESS's conversion to the roadmap.
- [ ] **Step 7: Commit** `feat(alphaess): AlphaESS configured through discovery` after `./run_pre_commit`.

### Task 4: `inverter_reserve_max` per inverter

**Files:**
- Modify: `apps/predbat/bindings.py` (`WRITTEN_TUNING` `:117`, `desired_args` `:970`), `apps/predbat/coordinator.py`
  (`_configure_pass`, after the `warnings` loop)
- Modify: `apps/predbat/tests/test_bindings.py`, `tests/test_coordinator.py`, `tests/test_execute.py`,
  `tests/discovery_contract.py:59`
- Modify: `docs/discovery-catalogue.md` (after "Tuning a record names"), `docs/apps-yaml-advanced.md:196`

**Interfaces:**
- Produces, in `bindings.py`:
  - `LIMITED_SETTINGS = {"inverter_reserve_max": 100}`: setting to the default Predbat uses with no value. Not part of
    `BINDING_SETTINGS`, `WRITTEN_TUNING` or `USER_VALUE_SETTINGS`;
  - `limit_messages(bindings, apps_yaml) -> (warnings, infos)`, pure, two lists of strings;
  - `desired_args()` decides each `LIMITED_SETTINGS` member that some discovered entry's descriptor gives a numeric
    `value`, as a list with an entry for every slot.
- `discovery_contract.REPORTED_TUNING = WRITTEN_TUNING | set(LIMITED_SETTINGS)`.
- The coordinator passes `warnings` to `_warn_once` and `infos` to `_note_once`, on every pass.

An entry is worked out from `user`, the snapshot's entry for the slot (a single value counts for every slot; `None` past
the end of a list), and `limit`, the record's value:

| `limit` | `user` | Entry |
|---|---|---|
| a number | none | `limit` |
| a number | a number, or text that is one | `user` if it is lower, else `limit` (Info when lowered) |
| a number | anything else, including a bool | `limit` (Warn) |
| none | none | 100 |
| none | anything | `user` as written |

- Info: `"Coordinator: inverter slot {n}: {setting} is {limit}, the inverter's own limit, not the {user} in apps.yaml"`
- Warn: `"Inverter slot {n}: {setting} in apps.yaml is {user!r}, which is not a number - using the inverter's own limit {limit}"`

- [ ] **Step 1: Write the failing tests.**
  - `test_bindings.py`, each through `build_bindings` and `replay_bindings`:
    - `test_reserve_limit_table`: every row of the spec's examples table, by its exact result. For each,
      `int(entry)` works on every entry, as `validate_config()` requires, and a second `replay_bindings` returns `[]`;
    - `test_reserve_limit_standby_does_not_count`: the only record with a limit is on standby: `98` is untouched;
    - `test_reserve_limit_rises`: `apps.yaml` 98, limit 40 then 45: `[40]` then `[45]`;
    - `test_reserve_limit_not_a_number`: `"lots"` gives `[45]` and one warning;
    - `test_reserve_limit_retained_record`: the Hanchu source reports nothing while another source reports: still `[45, 98]`;
    - `test_reserve_limit_text_and_short_list`: `"98"` gives `[45]`, `"30"` gives `["30"]`, and `[30]` with two Hanchus
      (45, 40) gives `[30, 40]`;
    - `test_reserve_limit_not_cleared`: the record stops binding a limit: the last value stays;
    - `test_reserve_limit_never_marks_a_slot_manual`: `apps.yaml` with only `inverter_reserve_max` gives no manual slot.
  - `test_coordinator.py`, `test_configure_logs_reserve_limit_once`: the Info line appears once over two passes.
  - `test_execute.py`, in `run_execute_tests`, two 10 kWh inverters with `reserve_max_array=[98, 45]`,
    `has_timed_pause_array=[False, False]`, `soc_max=20`, `set_charge_window=True` and `set_export_window=True`:

    | Name | Case | `assert_reserve_array` | `assert_soc_target_array` | Discharge rates |
    |---|---|---|---|---|
    | `reserve_max_mixed_freeze` | freeze charge at 80% | `[81, 0]` | `[100, 80]` | `[0, 0]` |
    | `reserve_max_mixed_hold` | 60% target, at 60% | `[61, 0]` | `[100, 60]` | `[0, 0]` |
    | `reserve_max_mixed_hold_above` | 60% target, at 80% | `[61, 0]` | `[100, 60]` | `[1000, 1000]` |
    | `reserve_max_mixed_hold_low` | 40% target, at 40% | `[41, 41]` | `[100, 100]` | `[0, 0]` |
    | `reserve_max_mixed_car` | car charging, no window, at 80% | `[81, 81]` | `[100, 100]` | `[0, 0]` |

    These describe `execute.py` as it is (simulated 21 Dec 2026), so they pass at once; take the status and window
    assertions, which the rule does not depend on, from the first run. If a value in the table fails, stop and report it.
- [ ] **Step 2: Run and watch the bindings and coordinator tests fail.**
  `./run_all --test bindings --test coordinator --test execute > /tmp/limits.log 2>&1`. Expected: `limit_messages` missing; the execute rows pass.
- [ ] **Step 3: Implement.** Update the `desired_args()` docstring.
- [ ] **Step 4: Run and pass**, the same command plus `--test inverter --test validate_config`.
- [ ] **Step 5: Docs.** The rule in both pages, with the examples table in `discovery-catalogue.md`.
- [ ] **Step 6: Commit** `feat(discovery): limit inverter_reserve_max per inverter`.

### Task 5: Hanchu

**Files:**
- Modify: `apps/predbat/hanchu.py`: the class line `:165`, `reserve_max` `:1022`, `automatic_config` `:1121`,
  `_discovery_entities` `:1208`, `build_discovery` `:1252`, `run` `:2183`
- Modify: `apps/predbat/bindings.py` and `apps/predbat/givtcp.py:341` (`user_named_totals`)
- Modify: `apps/predbat/tests/test_hanchu_publish.py`, `test_hanchu_control.py`
- Modify: `docs/inverter-setup.md:519` (Hanchu has no section in `components-inverters.md`), `docs/components-inverters.md:58`,
  `docs/discovery-catalogue.md`, the roadmap

**Interfaces:**
- Consumes: Task 1's mixin and helpers; Task 4's rule.
- Produces:
  - `bindings.user_named_totals(apps_yaml, settings) -> tuple`: the body of `givtcp_user_total_keys()`, which now calls it
    with `GIVTCP_ENERGY_TODAY_FIELDS`;
  - `DISCOVERY_NAME = "Hanchu"`, `DISCOVERY_PREFIX = "hanchu"`, `DISCOVERY_INVERTER_TYPES = ("hanchucloud",)`;
  - `user_energy_totals()`: `user_named_totals(self.base.args_from_apps_yaml, COMPACT_SETTINGS)`;
  - `_discovery_entities(self, sn, complete_totals)`, which also binds
    `"inverter_reserve_max": {"value": self.reserve_max([sn]), "access": "r", "unit": "%"}`. The rating of that name
    becomes `self.reserve_max([sn])` too;
  - `_check_extra()`: a Warn starting `"Warn: Hanchu: discovery"` when the live `inverter_reserve_max` at a slot is
    missing, or higher than `reserve_max([sn])`. The mixin does not compare that setting with `_legacy_bindings()`.
- PR #6216 changes `hanchu.py` and `test_hanchu_control.py`. If it has merged, start from it; if it merges first, merge `main` in.

- [ ] **Step 1: Write the failing tests** in `test_hanchu_publish.py`:
  - The Task 2 set, named for Hanchu (no opt-in before a live poll goes in `test_hanchu_control.py`).
  - `test_hanchu_record_binds_its_own_reserve_limit`: ranges (5, 45) and (5, 40) give 45 and 40, in entity and rating.
  - `test_accept_hanchu_reserve_limit`: `apps.yaml` 98 gives `[45]` with a quiet checker; 30 gives `[30]`; two devices give `[45, 40]`.
  - `test_accept_hanchu_beside_hand_configured`: a hand-written GivTCP slot 0 and `98` give `[98, 45]`.
  - `test_accept_hanchu_user_total_is_whole`: two devices, `apps.yaml` `import_today: ["sensor.meter"]`:
    `args["import_today"] == ["sensor.meter"]`, `load_today` has both devices' sensors, one Info line, no Warn.
  - `test_accept_hanchu_restart_with_a_failed_first_poll`: a new component on the same coordinator as a configured one,
    whose first poll fails, leaves the four totals unchanged, never writing one as `None`.
  - `test_hanchu_checker_warns_on_reserve_limit`: after `args["inverter_reserve_max"] = [98]`, one Warn naming it.
- [ ] **Step 2: Run and watch them fail.** `./run_all -k hanchu > /tmp/hanchu.log 2>&1`.
- [ ] **Step 3: Implement**, with `run()` changed as in Task 2. The offline-datalogger health check at its end is unchanged.
- [ ] **Step 4: Move the existing tests** as in Task 2, with `apply_legacy(client, keep=COMPACT_SETTINGS)`. The reserve
  test (`:208`) keeps checking the old value (45, then the lowest, 40) through `_legacy_bindings()`.
  `test_hanchu_run_automatic_config_maps_the_args` runs on a site with a coordinator and keeps its assertions.
- [ ] **Step 5: Run and pass**, as in Task 2 with `-k hanchu`, then `-k givtcp` (`-k` takes one keyword a run).
- [ ] **Step 6: Docs**, as in Task 2, plus the reserve limit and that a total you name covers the whole site. In the
  roadmap: tick batch C and the `inverter_reserve_max` question.
- [ ] **Step 7: Commit** `feat(hanchu): Hanchu configured through discovery` after `./run_pre_commit`.

## After each PR

- Release note text comes from the spec's "Behaviour changes".
- The predbat.com alpha ring comparison is the maintainer's; no deploy is part of this plan.
- Whichever of PRs 2 and 3 merges second merges `main` in and keeps every name in the two converted lists.
