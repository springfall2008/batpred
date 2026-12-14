# Discovery keeps unbound user settings Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** At a discovered slot, every per-inverter setting the record does not bind keeps the user's own `apps.yaml` value by default; a component names only what it resets (GE Cloud), and the per-component fallback lists go.

**Architecture:** `bindings._fill_user_fallbacks()` already keeps the user's baseline value for a listed set; it now applies to every per-inverter member except the entry's `reset_settings`. A new source option `reset_settings` replaces `fallback_user_settings` through `Coordinator.allow_automatic()` and `ComponentBase.allow_automatic_config()`. GE Cloud passes `GE_CLOUD_RESET_SETTINGS`; GivTCP, Fox and Solis pass nothing.

**Tech Stack:** Python, Predbat's own test runner (`coverage/run_all`).

**Spec:** `docs/superpowers/specs/2026-12-04-discovery-keeps-unbound-user-settings-design.md`

## Global Constraints

- One rule for every component: at a discovered slot, a per-inverter setting the record does not bind keeps the user's own `apps.yaml` value for that slot (from the baseline, `scan_args`).
- Out of the rule: invert settings, site settings, summed settings, `inverter_type`. `WRITTEN_TUNING` is unchanged.
- A single (non-list) value is inverter 0's (unchanged).
- A user value is placed by slot index (unchanged).
- No checker may newly warn.
- Docstrings on every new function/class; British English; line length 256; `lower_case_with_underscores`.
- Run tests from `coverage/` with output saved to a file, then grep the file.

## Review Focus

1. **A GivTCP template slot taken over by GE Cloud on a device lacking a control.** The template's entity for pause or the charge-limit switch must be cleared, never left driving a control that does not exist. Pinned in Task 1 (`test_accept_gecloud_template_controls_the_device_lacks_are_cleared`).
2. **`GE_CLOUD_RESET_SETTINGS` drifting from `_legacy_bindings()`.** A setting GE Cloud starts writing must join the reset set. Pinned in Task 1 (`test_gecloud_reset_settings_are_what_the_old_configuration_wrote`).
3. **A previously-written discovery value mistaken for the user's.** The kept value must come from the baseline, never from live args that replay wrote. The existing baseline test is kept and rewritten for the default in Task 2.
4. **The compacted slot.** An inverter moved down a slot takes the user's value at its new index (existing behaviour). The existing compaction tests must stay green; no new test.
5. **A newly added `BINDING_SETTINGS` member.** It must be kept by default. Pinned by the property test in Task 1.

---

### Task 1: Keep is the coordinator's default; GE Cloud names its resets

**Files:**
- Modify: `apps/predbat/bindings.py` (`_discovered_entry`, `_fill_user_fallbacks`, `build_bindings` docstring, new constant)
- Modify: `apps/predbat/coordinator.py` (`Coordinator.allow_automatic`)
- Modify: `apps/predbat/component_base.py` (`allow_automatic_config`)
- Modify: `apps/predbat/gecloud.py` (new `GE_CLOUD_RESET_SETTINGS`; the `allow_automatic_config()` call near line 2100)
- Test: `apps/predbat/tests/test_bindings.py`, `apps/predbat/tests/test_discovery_automatic.py`

**Interfaces:**
- Produces:
  - `bindings.USER_VALUE_SETTINGS: frozenset`, equal to `BINDING_SETTINGS - set(INVERT_SETTINGS) - SITE_SETTINGS - set(SUMMED_SETTINGS) - {"inverter_type"}`.
  - The source option and entry key `reset_settings`. On the entry it is a sorted list, present only when non-empty, like `fallback_user_settings` today.
  - `Coordinator.allow_automatic(component_name, skip_settings=(), keep_user_settings=(), include_pv_only=False, fallback_user_settings=(), reset_settings=())`. The options dict gains `"reset_settings": frozenset(...)`.
  - `ComponentBase.allow_automatic_config(..., fallback_user_settings=(), reset_settings=())` passes it on.
  - `gecloud.GE_CLOUD_RESET_SETTINGS: tuple` (sorted). Its members are the 27 the spec lists.
  - `fallback_user_settings` is still accepted in this task, but bindings no longer read it (Task 2 removes it).

- [ ] **Step 1: Write the failing bindings tests** in `test_bindings.py` and register them in `test_bindings_all()`:
  - `test_unbound_setting_keeps_user_value_by_default`. `_src([_rec("a11111"), _rec("b11111")])` with no options; `apps = {"soc_kw": ["sensor.a_kwh", "sensor.b_kwh"], "battery_min_soc": 4}`, `args = copy.deepcopy(apps)`. Assert:
    - `desired["soc_kw"] == ["sensor.a_kwh", "sensor.b_kwh"]`;
    - `desired["battery_min_soc"] == [4, None]`;
    - with `apps = {}`, `desired.get("soc_kw") is None`.
  - `test_reset_setting_cleared_unless_the_record_binds_it`. The record from `test_fallback_user_setting_kept_where_the_record_cannot_bind_it` (binds `charge_rate` and `pause_mode`), with `apps_yaml` adding `"pause_mode": ["select.mine_pause"], "charge_limit_enable": ["switch.mine"]`. The source is `dict(_group_source("givtcp", record), reset_settings=frozenset({"charge_limit_enable", "pause_mode"}))`. Assert:
    - `desired["charge_limit_enable"] is None`;
    - `desired["pause_mode"] == ["select.predbat_givtcp_0_pause_mode"]`.
  - `test_every_per_inverter_setting_kept_by_default`. One `_rec("a11111")` source; for each `setting in sorted(USER_VALUE_SETTINGS - set(_rec("a11111").get("entities") or {}))`, a sentinel `apps = {setting: ["sentinel.x"]}`. Assert `desired[setting] == ["sentinel.x"]`. Also assert `USER_VALUE_SETTINGS == BINDING_SETTINGS - set(INVERT_SETTINGS) - SITE_SETTINGS - set(SUMMED_SETTINGS) - {"inverter_type"}`.
- [ ] **Step 2: Write the failing acceptance tests** in `test_discovery_automatic.py` and register them:
  - `test_accept_gecloud_keeps_hand_set_settings_it_does_not_bind`. `old, new, log = run_old_and_new(*_one_battery(), apps_yaml={"battery_size_power": [3.6], "battery_voltage": ["sensor.my_voltage"], "soc_kw": ["sensor.my_soc_kwh"]})`. Then:
    - `_assert_accepted(old, new, log)`;
    - `new["battery_size_power"] == [3.6]`;
    - `new["soc_kw"] == ["sensor.my_soc_kwh"]`.
  - `test_accept_gecloud_template_controls_the_device_lacks_are_cleared`. Registers are `{k: v for k, v in GEC_FULL_REGISTERS.items() if v["name"] not in ("Pause_Battery", "Pause_Battery_Start_Time", "Enable_AC_Charge_Upper_Percent_Limit")}`, with apps.yaml `dict(_template_apps_yaml("battery001"), charge_limit_enable=["switch.ge_inverter_battery001_enable_charge_target"])`. Run `run_old_and_new` with them. Assert:
    - `_normal(new.get("pause_mode")) is None`;
    - `_normal(new.get("charge_limit_enable")) is None`;
    - `_assert_accepted(old, new, log)`.
  - `test_accept_givtcp_keeps_hand_set_settings_it_does_not_bind`. Modelled on `test_accept_givtcp_keeps_user_values_the_inverter_cannot_bind` (`_aged_blob(1, serial="AB123456")`), with `apps_yaml = {"battery_min_soc": [4], "battery_size_power": [3.6]}` and `_givtcp_site`. Assert:
    - both are unchanged in `base.args`;
    - `_checker_warnings(lines)` is empty, using the `lines` `_givtcp_site` returns (check its return order).
  - `test_gecloud_reset_settings_are_what_the_old_configuration_wrote`. Build an `_AutoGECloud(_Base(args={}, apps_yaml={}))`, `_install` it with `_one_battery()` and `site=(5000, ["battery001"])`, then compute `wrote = set(ge._legacy_bindings(ge.devices_dict))`. Assert:
    - `set(GE_CLOUD_RESET_SETTINGS) == (wrote & BINDING_SETTINGS) - set(GE_CLOUD_KEEP_USER_SETTINGS) - set(SUMMED_SETTINGS) - {"inverter_type"}`;
    - none of `"battery_size_power"`, `"battery_voltage"`, `"soc_kw"`, `"idle_start_time"` is in it.
- [ ] **Step 3: Run the new tests and watch them fail.**
  Run: `cd coverage && ./run_all --test bindings --test discovery_automatic > /tmp/claude-keep-t1-red.log 2>&1; grep -n "FAIL\|Error\|PASS: .*by default\|PASS: accept gecloud keeps" /tmp/claude-keep-t1-red.log | head -30`
  Expected:
  - the three bindings tests and the GE Cloud keep and GivTCP keep tests fail on the kept value being None;
  - the reset-set test fails with ImportError on `GE_CLOUD_RESET_SETTINGS`;
  - the template-controls test may already pass, since today clears everything. That is acceptable: it guards the reset after the change.
- [ ] **Step 4: Implement.**
  - In `bindings.py`:
    - Add `USER_VALUE_SETTINGS` after `WRITTEN_TUNING`, with a comment.
    - `_discovered_entry`: carry `reset_settings` as `fallback_user_settings` is carried, and drop the `fallback_user_settings` copy.
    - `_fill_user_fallbacks`: iterate `sorted(USER_VALUE_SETTINGS - set(entry.get("reset_settings", ())))` in place of the entry's list. Keep the function name and the `user_fallback` descriptor flag (`_bound_tuning()` reads it).
    - Update the docstrings of `_fill_user_fallbacks` and `build_bindings`.
  - In `coordinator.py` and `component_base.py`, add `reset_settings=()` as above, with docstrings.
  - In `gecloud.py`:
    - Add `GE_CLOUD_RESET_SETTINGS` beside `GE_CLOUD_KEEP_USER_SETTINGS`, with a comment that it is what `_legacy_bindings()` writes, so a device lacking a register has it cleared.
    - Pass `reset_settings=GE_CLOUD_RESET_SETTINGS` in the `allow_automatic_config()` call.
  - Update `test_allow_automatic_config_wrapper`'s expected options dict to include `"reset_settings": frozenset()`.
- [ ] **Step 5: Run the affected suites.**
  Run: `cd coverage && ./run_all --test bindings --test discovery_automatic --test coordinator --test discovery_contract --test ge_cloud --test givtcp_component --test fox_api --test solis > /tmp/claude-keep-t1.log 2>&1; tail -5 /tmp/claude-keep-t1.log; grep -n "FAIL\|Traceback\|AssertionError" /tmp/claude-keep-t1.log | head -40`
  Expected: the new tests PASS. A pre-existing test that fails because an unbound setting at a discovered slot is now the baseline's value, not None, is the intended change. Sort each one:
  - If the test's point is the clearing on GE Cloud, it should already pass via `GE_CLOUD_RESET_SETTINGS`. If it does not, the reset set is wrong: debug, don't edit the test.
  - If the test's point is the clearing under a bare source (bindings tests with `_src`/`_group_source`), give that source `reset_settings` for the setting, keeping what the test pins.
  - Otherwise update the expected value to the baseline's.
  - Ledger every edited test as a `Ruling:` line naming the test and the bucket.
  - In `test_fallback_user_setting_kept_where_the_record_cannot_bind_it`, the "Without the option the unbound setting is cleared" assertion becomes "kept" (default). Task 2 rewrites the test.
- [ ] **Step 6: Check one test can fail.** Remove `reset_settings=GE_CLOUD_RESET_SETTINGS` from the GE Cloud call; `test_accept_gecloud_template_controls_the_device_lacks_are_cleared` must fail. Restore it.
- [ ] **Step 7: Commit.**
```bash
git add apps/predbat/bindings.py apps/predbat/coordinator.py apps/predbat/component_base.py apps/predbat/gecloud.py apps/predbat/tests/
git commit -m "fix(discovery): keep the user's value for any setting a record does not bind; GE Cloud names what it resets"
```

### Task 2: Remove `fallback_user_settings` and the per-component lists; docs

**Files:**
- Modify: `apps/predbat/coordinator.py`, `apps/predbat/component_base.py` (drop the parameter)
- Modify: `apps/predbat/givtcp.py` (drop `GIVTCP_FALLBACK_USER_SETTINGS`, the argument, and its comment)
- Modify: `apps/predbat/fox.py` (drop `FOX_FALLBACK_USER_SETTINGS`, and `FOX_RECORD_SETTINGS` if nothing else uses it; drop the `fallback_user_settings` key from `_automatic_options()`)
- Modify: `apps/predbat/solis.py` (drop `SOLIS_FALLBACK_USER_SETTINGS` and the key in its options dict; keep `SOLIS_RECORD_SETTINGS`, which a test pins against the record)
- Modify: `docs/discovery-catalogue.md` ("Fallback settings" bullet, ~line 200), `docs/components.md` (GE Cloud paragraph ~line 570; Fox bullet ~1485 and Solis bullet ~1662 keep their wording but link the renamed bullet), `docs/apps-yaml.md` (GivTCP list ~line 2084)
- Test: `test_bindings.py`, `test_givtcp_component.py` (fake coordinator ~3687, assertion ~3746), `test_fox_api.py` (~8353, ~8582, `test_fox_fallback_user_settings_cover_what_the_record_does_not_bind`), `test_solis.py` (~4260, `test_solis_fallback_user_settings_cover_what_the_record_does_not_bind`), `test_discovery_automatic.py` (wrapper test)

**Interfaces:**
- Consumes: Task 1's `reset_settings`, `USER_VALUE_SETTINGS` and `GE_CLOUD_RESET_SETTINGS`.
- Produces:
  - `Coordinator.allow_automatic(component_name, skip_settings=(), keep_user_settings=(), include_pv_only=False, reset_settings=())`;
  - `ComponentBase.allow_automatic_config(skip_settings=(), keep_user_settings=(), include_pv_only=False, reset_settings=())`.

- [ ] **Step 1: Update the tests first.**
  - Rewrite the three fallback tests in `test_bindings.py` as tests of the default, with no option passed:
    - `test_fallback_user_setting_kept_where_the_record_cannot_bind_it` → `test_unbound_user_setting_kept_where_the_record_cannot_bind_it`;
    - `..._reads_the_baseline_not_live_args` → `test_unbound_user_setting_reads_the_baseline_not_live_args`;
    - `test_replay_fallback_single_value_is_inverter_zeros` → `test_replay_unbound_single_value_is_inverter_zeros`.
  - Replace the Fox and Solis `..._fallback_user_settings_cover_...` tests with `test_fox_keeps_settings_its_record_never_binds` and `test_solis_keeps_settings_its_record_never_binds`. Each asserts its `allow_automatic_config` options carry no `fallback_user_settings` and no `reset_settings`. The acceptance tests `test_accept_fox_keeps_hand_set_settings_it_does_not_bind` and the Solis `soc_max` acceptance test cover the behaviour.
  - Drop `fallback_user_settings` from the expected call dicts and the GivTCP fake coordinator. Replace the `coordinator.fallbacks` assertion with one that GivTCP passes no `reset_settings`.
  - Add `test_allow_automatic_rejects_fallback_user_settings` in `test_discovery_automatic.py`: `coordinator.allow_automatic("gecloud", fallback_user_settings=("soc_max",))` raises `TypeError`.
- [ ] **Step 2: Run and watch them fail.**
  Run: `cd coverage && ./run_all --test bindings --test discovery_automatic --test givtcp_component --test fox_api --test solis > /tmp/claude-keep-t2-red.log 2>&1; grep -n "FAIL\|ImportError\|TypeError\|AssertionError" /tmp/claude-keep-t2-red.log | head -20`
  Expected:
  - the rejects test fails (no TypeError raised);
  - the Fox, Solis and GivTCP option assertions fail on the extra `fallback_user_settings` key.
- [ ] **Step 3: Remove the option and the constants** as listed under Files. `grep -rn "fallback_user_settings\|FALLBACK_USER_SETTINGS" apps/predbat` must find nothing.
- [ ] **Step 4: Docs.**
  - `discovery-catalogue.md`: the "Fallback settings" bullet becomes **Settings a record does not bind**:
    - your `apps.yaml` value for that slot is kept (a single value is inverter 0's; values are placed by slot index);
    - otherwise the setting is unset;
    - the exception is GE Cloud, which clears the controls its old configuration wrote wherever a device lacks the register (pause, discharge target, rates, reserve, charge limit and its switch, the schedule switches), so a GivTCP template's entity for a control the device lacks does not stay bound.
    - Keep the `#automatic-configuration` anchor the Fox and Solis bullets link to.
  - `components.md` GE Cloud paragraph: add that a value you set for a setting GE Cloud does not configure (`battery_size_power`, `battery_voltage`, `soc_kw`, `battery_min_soc`, ...) is kept.
  - `apps-yaml.md` GivTCP list: add that a value you set for a setting GivTCP does not configure is kept.
- [ ] **Step 5: Full verification.**
  Run: `cd coverage && ./run_all --quick > /tmp/claude-keep-t2.log 2>&1; tail -4 /tmp/claude-keep-t2.log` → Expected: "All tests passed".
  Then: `./run_pre_commit --checks-only > /tmp/claude-keep-precommit.log 2>&1; tail -30 /tmp/claude-keep-precommit.log` (from `coverage/`) → Expected: every hook Passed (re-stage `.cspell` if it was re-sorted).
- [ ] **Step 6: Commit.**
```bash
git add apps/predbat docs
git commit -m "refactor(discovery): drop fallback_user_settings and the per-component fallback lists; document the keep rule"
```
