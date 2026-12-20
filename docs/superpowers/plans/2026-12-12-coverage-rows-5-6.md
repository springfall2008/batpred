# Coverage Rows 5-6 Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Cover the mainline branches of classification rows 5-6 — the fetch.py data paths (get_historical, download_ge_data, fetch_extra_load_forecast) and the mid-tier mainline bundle (utils.update_nested_yaml_value, hanchu.run, solax.write_battery_schedule_event, inverter.adjust_pause_mode, plan.optimise_swap_export, plan.optimise_detailed_pass) — tests-only, as two area-grouped PRs.

**Architecture:** Each task adds test functions to existing (or new) registered test files, drives the production code through its uncovered branches with the file's existing fixture patterns, and proves the improvement with per-function miss counts from a coverage run. No production code changes. Each task gets its own branch off origin/main, so each PR is independently green; main moves during the wave — rebase the second branch if main has moved when Task 2 starts.

**Tech Stack:** Python 3.14, coverage.py (venv at `coverage/venv`), the `unit_test.py` harness (`create_predbat()`, `TestHAInterface`), pre-commit (black 256, ruff, interrogate, cspell en-GB).

**Spec:** `docs/superpowers/specs/2026-12-08-important-holes-design.md` — its Non-goals section names rows 5-6 as exactly this deferred wave; the campaign rules in that spec's sibling plan (2026-12-08-important-holes.md) carry over unchanged.

## Global Constraints

- Tests-only: no production code changes, no coverage exclusions, no new floors.
- Conventional commits; end commit messages with `Co-Authored-By: Claude Code <noreply@anthropic.com>`; end PR bodies with `🤖 Generated with [Claude Code](https://claude.com/claude-code)`.
- New test functions get a `TEST_REGISTRY` entry in `apps/predbat/unit_test.py` with `slow=False` unless inherently slow; quick-suite inflation stays ≤ ~10%.
- Weekday-independent fixtures: never hardcode a weekday name (`"Mon 03:00"`) — derive from the component's own clock (`(iface.now_utc + timedelta(...)).strftime("%a %H:%M")`). This is the wave-0 lesson (PR #6627).
- No network access in tests; mock at the same layer the existing area tests use.
- Every module-level or instance monkeypatch restored in a `finally` (test-order independence, #5079).
- Docstrings 100% (interrogate); black line length 256; ruff (F401,E713,F811,E722,F841,E712,B007,B006); cspell en-GB.
- Per-task gates: area tests green; per-function miss counts reduced (evidence in the task report); `run_pre_commit --checks-only` green; quick suite green.
- Floor must not regress: `tools/check_module_coverage.py` exits 0 on the full run (`PREDBAT_KERNEL_REQUIRED=1`, from `coverage/`).
- I never merge; the user merges.

## Review Focus

1. **Weekday/date-dependent fixtures** in new tests — the wave-0 trap; every time fixture derives from the component clock, never a hardcoded weekday name.
2. **Tests that pass without pinning behaviour** — each new test asserts real return values or state changes, never merely "does not raise". For the two async handlers (hanchu.run, solax.write_battery_schedule_event) the assertion is on recorded API calls / published state, not on absence of exceptions.
3. **Test-order pollution** — module-level state touched by new tests is restored; hanchu tests must not leak the component's debounced-write state between tests (journal trap: debounced writes since #6077, hold stops at clamped target+1 #6127/#6133); solax tests must not assume `dict.get` defaults apply (journal trap: SolaX realtime payloads carry explicit nulls, so `.get(k, default)` never fires).
4. **Quick-suite bloat** — each new registry entry adds quick-suite runtime; keep fixtures lean.
5. **Coverage-data poisoning** — generated source fixtures never live in a deleted `TemporaryDirectory` (journal trap); use fixed per-PID dirs.
6. **The pause_mode set_arg clobber trap (GH#5056)** — in adjust_pause_mode tests, a mocked `set_args` store records `None` rather than deleting the key; tests asserting the "gracefully gives up when entities missing" path must assert against that behaviour, not against an idealised one.

---

### Task 1: Row 5 — fetch.py data paths

**Files:**
- Modify: `apps/predbat/tests/test_fetch_ge_cloud_load_source.py` (already drives `download_ge_data` and `fetch_extra_load_forecast`) and/or `apps/predbat/tests/test_fetch_no_load_source.py` (already drives `fetch_extra_load_forecast`) — Step 1 decides which file takes which test, or whether one new file (`test_fetch_historical_paths.py`) is cleaner for `get_historical`
- Modify: `apps/predbat/unit_test.py` (registry entries beside the existing `fetch_*` entries at ~:852)

**Baseline miss anchors** (full run 2026-12-12, 535/535 green, `/tmp/rows56_baseline_cov.json`; b25bd1805):

| Function | Anchor (origin/main) | Misses | Missing lines |
| --- | --- | --- | --- |
| `fetch.get_historical` | fetch.py:1020-1046 | 17 | 1024-1026, 1029-1030, 1032-1040, 1043-1044, 1046 |
| `fetch.download_ge_data` | fetch.py:3089-3139 | 28 | 3103-3108, 3110-3115, 3118-3122, 3124-3126, 3129-3131, 3134-3136, 3138-3139 (dense tail: the whole from-3103 band) |
| `fetch.fetch_extra_load_forecast` | fetch.py:4953-5019 | 13 | 4967, 4971-4972, 4980-4982, 4986-4989, 5007-5008, 5016 |

Liveness verified: `get_historical` ← the Fetch mixin's historical-load path (note `predheat.py:366` has a *different* `get_historical` — do not conflate); `download_ge_data` ← the gecloud component pull path; `fetch_extra_load_forecast` ← the extra-load forecast fetch. All three LIVE — cover them.

**Interfaces:**
- Consumes: the fixture patterns in `test_fetch_ge_cloud_load_source.py` / `test_fetch_no_load_source.py` (how fetch tests seed sensors, minute_data, the geccloud component); `create_predbat()` config fixtures from `test_fetch_sensor_data.py` (#6641's file — the newest fetch-area pattern).
- Produces: new/extended test functions in the chosen file(s), registered beside the `fetch_*` entries (slow=False). No production interface changes.

- [ ] **Step 1: Map anchors to branches.** Read the three functions at their baseline miss ranges (coverage json → `/tmp/ranges.py`); for every missing line record which branch it belongs to (mainline vs defensive/error). Write the mapping into the task report. Known mainline shapes to expect: `get_historical` — the weighted average across `self.days_previous` with `days_previous_weight`, the `get_from_incrementing` negative-index wrap, the backwards `max(diff, 0)` clamp; `download_ge_data` — the geccloud_data component pull, the minute_data conversions for consumption/import/export/pv, `load_minutes_source="ge_cloud"`, the "more up to date" sensor paths for the `load_today`/`import_today`/`export_today` args; `fetch_extra_load_forecast` — the `ml_forecast` + `load_forecast` arg entities, the `"$attribute"` split, dict→array conversion, minute_data. Cover mainline branches; error branches only where cheap and adjacent (the campaign's anti-theatre rule).

- [ ] **Step 2: Write the tests.** One test function per behaviour class the mapping identifies, following each chosen file's naming convention. Assert real values: the weighted historical average, the converted minute_data arrays, the `load_minutes_source` flag, the parsed extra-load forecast — never "does not raise". Weekday-independent fixtures only.

- [ ] **Step 3: Register.** Add a `TEST_REGISTRY` entry per new function beside the existing `fetch_*` entries (~unit_test.py:852), `slow=False`. If a file's runner is an aggregator (`run_*_tests`), wire the new function the way that file already does.

- [ ] **Step 4: Run the area.** `cd coverage && ./run_all -k fetch_ > /tmp/rows56_task1_area.log 2>&1` — expect every fetch entry PASSED, no regressions in the other fetch_* entries.

- [ ] **Step 5: Coverage evidence.** From `coverage/`: `venv/bin/python -m coverage run ../apps/predbat/unit_test.py -k fetch_ && venv/bin/python -m coverage json -o /tmp/rows56_task1_cov.json && venv/bin/python /tmp/ranges.py /tmp/rows56_task1_cov.json <repo-root> fetch.py get_historical download_ge_data fetch_extra_load_forecast`. Record before/after miss counts per function in the task report.

- [ ] **Step 6: Gates and commit.** `./run_pre_commit --checks-only` green; quick suite green. Commit on branch `coverage/fetch-historical-paths` (off origin/main), conventional message + trailer.

### Task 2: Row 6 — mid-tier mainline bundle

**Files:**
- Create: `apps/predbat/tests/test_utils_nested_yaml.py` (pure-function style, mirroring `test_utils_allocate.py` which imports `allocate_export_rates` directly from utils)
- Modify: `apps/predbat/tests/test_hanchu_control.py` and/or `test_hanchu_publish.py` (both drive `run()` — Step 1 decides which takes the run()-level tests)
- Modify: `apps/predbat/tests/test_solax.py` (the Solax component's own harness; note the Fox copy at fox.py:2271 is a *different* function — test_fox_api.py's existing tests do not cover solax.py:834)
- Modify: `apps/predbat/tests/test_inverter.py` (adjust_pause_mode)
- Modify: `apps/predbat/tests/test_optimise_swap_export.py` (both plan functions — it already drives the swap-export path)
- Modify: `apps/predbat/unit_test.py` (registry entries beside the matching area entries: utils ~:376, hanchu ~:342-347, solax ~:140, inverter ~:761, optimise_swap_export ~:93)

**Baseline miss anchors** (full run 2026-12-12, 535/535 green, `/tmp/rows56_baseline_cov.json`; b25bd1805):

| Function | Anchor (origin/main) | Misses | Missing lines |
| --- | --- | --- | --- |
| `utils.update_nested_yaml_value` | utils.py:1448-1495 | 12 | 1469, 1474, 1480-1483, 1488-1491, 1493, 1495 |
| `hanchu.run` | hanchu.py:2183-2257 | 31 | 2204-2205, 2207-2218, 2220, 2227-2231, 2234, 2236, 2241, 2243, 2248-2249, 2251-2252, 2255-2257 |
| `solax.write_battery_schedule_event` | solax.py:834-893 | 14 | 859-863, 867-868, 870-871, 880-881, 885-887 |
| `inverter.adjust_pause_mode` | inverter.py:2843-2922 | 12 | 2865, 2870-2871, 2876-2877, 2880-2881, 2907-2908, 2912-2913, 2920 |
| `plan.optimise_swap_export` | plan.py:4998-5241 | 19 | 5033, 5044-5045, 5048-5050, 5066-5074, 5076, 5079, 5169, 5196 |
| `plan.optimise_detailed_pass` | plan.py:5381-5773 | 13 | 5491, 5496, 5501, 5520, 5528, 5562, 5623, 5635, 5656, 5659, 5715, 5738, 5753 |

Liveness verified: `update_nested_yaml_value` ← `set_apps_config` (shared with web.py's `html_apps_post` path, #4768); `hanchu.run` ← ComponentBase.start(); `write_battery_schedule_event` ← the Solax component's event router; `adjust_pause_mode` ← the inverter pause-mode path; `optimise_swap_export` / `optimise_detailed_pass` ← the plan optimisation sequence. All six LIVE.

**Interfaces:**
- Consumes: `test_utils_allocate.py`'s direct-import style for the utils test; the hanchu suite's component harness (`component_sim_harness.py` in tests/) for run()-level tests; `test_solax.py`'s Solax API mocking layer; `test_inverter.py`'s inverter fixture; `test_optimise_swap_export.py`'s scenario fixtures (rates + window configs that force the optimizer paths).
- Produces: new/extended test functions per the file above, registered beside the matching area entries (slow=False). No production interface changes.

- [ ] **Step 1: Map anchors to branches.** Read the six functions at their baseline miss ranges; for every missing line record which branch it belongs to (mainline vs defensive/error). Write the mapping into the task report. Known mainline shapes to expect: `update_nested_yaml_value` — dot-path navigation with `[index]` handling, the KeyError on missing keys (assert with the plain try/except + failed-flag idiom test_web.py already uses — not pytest.raises); `hanchu.run` — the restore_state guard, the account/password guard, `ensure_token` failure, the tier-expiry refreshes (static/config/power/energy), the per-device schedule read; `write_battery_schedule_event` — entity_id parsing (plant_id, charge/export direction, field join), the controls-dict guards; `adjust_pause_mode` — the `inv_has_timed_pause` guard, pause_start/end/mode entities, the GE-cloud vs GivTCP pause-name spelling (PauseBoth/PauseCharge vs "Pause Charge & Discharge"), the graceful give-up when entities are missing (mind the GH#5056 mocked-set_args clobber); `optimise_swap_export` — the swap loop's skip guards (manual_all_times, already-swapped, car window), the drop path, the improvement acceptance; `optimise_detailed_pass` — the price-sorted window optimisation, the freeze/normal/trim/low sub-passes, the refine-iteration loop. Cover mainline branches; error branches only where cheap and adjacent.

- [ ] **Step 2: Write the tests.** One test function per behaviour class per function, following each chosen file's convention. Assert real values: the mutated nested dict, the recorded Hanchu API calls, the Solax controls state, the pause-mode writes, the optimiser's chosen windows/metric — never "does not raise". Weekday-independent fixtures only; the two plan-optimizer tests reuse `test_optimise_swap_export.py`'s existing scenario-builder pattern.

- [ ] **Step 3: Register.** Add `TEST_REGISTRY` entries per new function beside the matching area entries, `slow=False`. Where a file's runner is an aggregator, wire the new function the way that file already does.

- [ ] **Step 4: Run the area.** `cd coverage && ./run_all -k hanchu > /tmp/rows56_task2_hanchu.log 2>&1` then the same for `solax`, `inverter`, `optimise_swap_export`, `utils`, `web` — expect every entry PASSED, no regressions.

- [ ] **Step 5: Coverage evidence.** `-k` is `action="store"` (unit_test.py:1327) — multiple `-k` flags silently keep only the last one, so select the areas with the append-capable `--test` instead (unit_test.py:1326). Get the exact registry names from `./run_all --list` (the hanchu_* six, solax, inverter, optimise_swap_export, the utils/allocate entry, plus any new entries this task adds). From `coverage/`: `venv/bin/python -m coverage run ../apps/predbat/unit_test.py --test <name1> --test <name2> ... && venv/bin/python -m coverage json -o /tmp/rows56_task2_cov.json && venv/bin/python /tmp/ranges.py /tmp/rows56_task2_cov.json <repo-root> utils.py update_nested_yaml_value hanchu.py run solax.py write_battery_schedule_event inverter.py adjust_pause_mode plan.py optimise_swap_export optimise_detailed_pass`. Record before/after miss counts per function in the task report. (Note: `hanchu.py run` may match more than one `run` symbol — verify ranges.py keys on the right function; if ambiguous, filter by anchor line.)

- [ ] **Step 6: Gates and commit.** `./run_pre_commit --checks-only` green; quick suite green. Commit on branch `coverage/mid-tier-mainline` (off origin/main, rebased if main moved), conventional message + trailer.

## Campaign completion (after both tasks)

- Full serial run with the floor checker: `cd coverage && PREDBAT_KERNEL_REQUIRED=1 venv/bin/python -m coverage run ../apps/predbat/unit_test.py && venv/bin/python ../tools/check_module_coverage.py` — expect exit 0, no regressions vs the 2026-12-12 baseline.
- Whole-branch review per the SDD skill, then the two PRs go to the user to merge (order is theirs).
