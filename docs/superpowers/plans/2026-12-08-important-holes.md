# Important Holes Coverage Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Cover the mainline branches of the four most important remaining coverage holes — the Octopus Saving Sessions cluster, `html_annual_compare`, `fetch_sensor_data`, `solis.switch_event_handler` — tests-only, as four area-grouped PRs.

**Architecture:** Each task adds test functions to an existing (or new) registered test file, drives the production code through its uncovered branches with the file's existing fixture patterns, and proves the improvement with per-function miss counts from a coverage run. No production code changes. Area branches stack on the wave-0 branch (`coverage/override-fixture` @ d950aefd, PR #6627) so quick-suite CI is green Tue–Fri; rebase onto main once #6627 merges.

**Tech Stack:** Python 3.14, coverage.py (venv at `coverage/venv`), the `unit_test.py` harness (`create_predbat()`, `TestHAInterface`), pre-commit (black 256, ruff, interrogate, cspell en-GB).

**Spec:** `docs/superpowers/specs/2026-12-08-important-holes-design.md`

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
2. **Tests that pass without pinning behaviour** — each new test asserts real return values or state changes, never merely "does not raise".
3. **Test-order pollution** — module-level state touched by new tests is restored; new tests pass under `./run_shuffle --hunt --quick` discipline (at least: no new module-level mutation).
4. **Quick-suite bloat** — each new registry entry adds quick-suite runtime; keep fixtures lean.
5. **Coverage-data poisoning** — generated source fixtures never live in a deleted `TemporaryDirectory` (journal trap); use fixed per-PID dirs.

---

### Task 1: Octopus Saving Sessions cluster

**Files:**
- Modify: `apps/predbat/tests/test_saving_session.py`
- Modify: `apps/predbat/unit_test.py` (registry entries beside the existing `saving_session*` entries at ~:973)

**Baseline miss anchors** (full run 2026-12-08, 526/526 green, `/tmp/baseline_cov.json`):

| Function | Anchor | Misses | Missing lines |
| --- | --- | --- | --- |
| `octopus.create_free_session_simple` | 3851-3889 | 25 | 3855, 3857-3863, 3866-3871, 3873-3874, 3878-3880, 3883-3885, 3887-3889 (effectively the whole body) |
| `octopus.download_octopus_free_legacy` | 3806-3839 | 20 | 3811-3813, 3816, 3819, 3821-3827, 3829-3832, 3835-3837, 3839 (effectively the whole body) |
| `octopus.get_saving_session_data` | 1845-1992 | 19 | 1889, 1956-1957, 1971-1975, 1979-1989 |
| `octopus.fetch_octopus_sessions` | 6150-6403 | 16 | 6178, 6233-6235, 6363-6365, 6390-6402 |
| `octopus.load_saving_slot` | 4072-4120 | 8 | 4084, 4101-4104, 4106-4108 |

Liveness verified 2026-12-08: `download_octopus_free` → `download_octopus_free_legacy` (octopus.py:3800, the JSON-decode-failure fallback) → `create_free_session_simple` (octopus.py:3829); `get_saving_session_data` ← octopus.py:1177, 6516; `fetch_octopus_sessions` ← fetch.py:1869 (inside `fetch_sensor_data`); `load_saving_slot` ← fetch.py:1914, 1958. All five are LIVE — cover them; none goes on the dead-code held list.

**Interfaces:**
- Consumes: the fixture patterns already in `test_saving_session.py` (`setup_items` closures, `create_predbat()`); the Octopus API mocking layer used by `test_octopus_misc.py`'s join-session tests.
- Produces: new `test_saving_session_*` functions in `test_saving_session.py`, each registered in `TEST_REGISTRY` beside the existing `saving_session*` entries (slow=False). No production interface changes.

- [ ] **Step 1: Map anchors to branches.** Read the five functions at their anchor ranges; for every missing line record which branch it belongs to (mainline vs defensive/error). Write the mapping into the task report. Cover mainline branches; error branches only where cheap and adjacent (the campaign's anti-theatre rule).

- [ ] **Step 2: Write the tests.** Add one test function per behaviour class the mapping identifies, named `test_saving_session_*` following the file's convention. The behaviour classes the anchors imply: joining/creating free sessions from a valid API payload (`create_free_session_simple` whole body); the legacy HTML-parsing fallback when the API response is not JSON (`download_octopus_free_legacy` whole body — feed a non-JSON body through `download_octopus_free`); the uncovered branches of `get_saving_session_data`, `fetch_octopus_sessions` and `load_saving_slot` (read the code to name them — e.g. the slot-pricing paths at the fetch_octopus_sessions tail, the load_saving_slot rate-injection branches). Assert real values: the returned/free_sessions lists, the injected rates, the published entity states — never "does not raise".

- [ ] **Step 3: Register.** Add a `TEST_REGISTRY` entry per new function beside the existing `saving_session*` entries (~unit_test.py:973), `slow=False`.

- [ ] **Step 4: Run the area.** `cd coverage && ./run_all -k saving_session > /tmp/task1_area.log 2>&1` — expect every saving_session entry PASSED.

- [ ] **Step 5: Coverage evidence.** From `coverage/`: `venv/bin/python -m coverage run ../apps/predbat/unit_test.py -k saving_session && venv/bin/python -m coverage json -o /tmp/task1_cov.json && venv/bin/python /tmp/ranges.py /tmp/task1_cov.json <repo-root> octopus.py create_free_session_simple download_octopus_free_legacy get_saving_session_data fetch_octopus_sessions load_saving_slot`. Record before/after miss counts per function in the task report. Target: the two whole-body functions reach 0 mainline misses; the three partial functions lose their anchored lines.

- [ ] **Step 6: Gates and commit.** `./run_pre_commit --checks-only` green; quick suite green. Commit on branch `coverage/octopus-saving-sessions` (stacked on d950aefd), conventional message + trailer.

### Task 2: web_annual html_annual_compare

**Files:**
- Modify: `apps/predbat/tests/test_web_annual.py` (the file whose registry entry `web_annual_pages` claims "compare page" coverage — confirm which file actually drives the compare route and extend that one)
- Modify: `apps/predbat/unit_test.py` (registry entry if a new test function is added)

**Baseline miss anchor:** `web_annual.html_annual_compare` (web_annual.py:970-983): 12 misses — lines 972-983, the entire body. LIVE: routed as GET /annual_compare (web.py routes the annual_compare path).

**Interfaces:**
- Consumes: the WebInterface fixture pattern in `test_web_annual.py` (how existing web_annual_* entries drive routes); `create_predbat()` for the annual store fixtures.
- Produces: new test function(s) in the chosen file, registered beside the `web_annual*` entries (~unit_test.py:918), slow=False.

- [ ] **Step 1: Resolve the puzzle.** The `web_annual_pages` entry claims "config/viewer/compare page" tests yet the handler body has 0% coverage — read what that test actually exercises (nav split? a different renderer?) and record in the report why the body is unreached (route redirects? error before the body? different function?). This decides whether the new test drives the HTTP route or calls the handler directly.

- [ ] **Step 2: Write the tests.** Cover the handler's mainline: a configured annual store with two runs to compare → the rendered compare page with real values (run rows, cost figures) asserted, not merely non-empty. Cover whatever branch Step 1 identified as the reason the body is unreached. Weekday-independent fixtures only.

- [ ] **Step 3: Register** a `TEST_REGISTRY` entry beside the `web_annual*` entries, slow=False.

- [ ] **Step 4: Run the area.** `cd coverage && ./run_all -k web_annual > /tmp/task2_area.log 2>&1` — expect all web_annual entries PASSED.

- [ ] **Step 5: Coverage evidence.** Same ranges.py procedure as Task 1 Step 5 for `web_annual.py html_annual_compare`. Target: 972-983 fully covered (or every residual miss justified in the report as defensive).

- [ ] **Step 6: Gates and commit.** Same as Task 1 Step 6, branch `coverage/web-annual-compare`.

### Task 3: fetch fetch_sensor_data

**Files:**
- Create: `apps/predbat/tests/test_fetch_sensor_data.py`
- Modify: `apps/predbat/unit_test.py` (registry entry)

**Baseline miss anchor:** `fetch.fetch_sensor_data` (fetch.py:1583-2085): 75 misses — 1636, 1643-1646, 1653, 1665-1668, 1708, 1715, 1722, 1743, 1745, 1751-1752, 1755-1759, 1762-1767, 1778-1782, 1784, 1786-1787, 1796-1797, 1828, 1833, 1835, 1838-1842, 1845-1849, 1852-1857, 1894-1895, 1931-1933, 1967-1968, 2013-2014, 2039-2040, 2067, 2077-2078, 2080-2081, 2083-2084. Dense band 1636-1857, scattered to 2084.

**Interfaces:**
- Consumes: the `create_predbat()` config-fixture pattern from `test_fetch_config_options.py` / `test_fetch_no_load_source.py` (how fetch tests seed rates, slots, sensors).
- Produces: `test_fetch_sensor_data()` runner (or per-behaviour functions) in the new file; registry entry `("fetch_sensor_data", ..., False)`.

- [ ] **Step 1: Map anchors to branches.** Read fetch.py:1583-2085; record which behaviour class each miss band belongs to. The classification names them: Octopus-slot / Axle change detection → force_replan; alerts; iBoost. Confirm against the code and write the mapping into the task report.

- [ ] **Step 2: Write the tests.** One test function per behaviour class, asserting real outcomes: the force_replan flag/state after a slot change, the alert entity states, the iBoost sensor handling. Seed configs the way `test_fetch_config_options.py` does. No network.

- [ ] **Step 3: Register** `("fetch_sensor_data", ..., False)` beside the other `fetch_*` entries (~unit_test.py:836).

- [ ] **Step 4: Run the area.** `cd coverage && ./run_all --test fetch_sensor_data > /tmp/task3_area.log 2>&1` — expect PASSED.

- [ ] **Step 5: Coverage evidence.** Same ranges.py procedure for `fetch.py fetch_sensor_data`. Target: the anchored mainline bands covered; residual misses justified per band in the report.

- [ ] **Step 6: Gates and commit.** Same as Task 1 Step 6, branch `coverage/fetch-sensor-data`.

### Task 4: solis switch_event_handler

**Files:**
- Modify: `apps/predbat/tests/test_solis.py`
- Modify: `apps/predbat/unit_test.py` (registry entry if needed — the file's runner is `run_solis_tests`; follow how that aggregator collects test functions)

**Baseline miss anchor:** `solis.switch_event_handler` (solis.py:5010-5208): 38 misses — 5019, 5025, 5034-5035, 5045-5047, 5050-5051, 5077-5079, 5082-5083, 5092-5093, 5107, 5119-5120, 5133, 5140-5143, 5145-5146, 5159, 5166-5169, 5171-5172, 5185, 5197-5198, 5207-5208. The classification: turn_on covered, turn_off/toggle branches uncovered.

**Interfaces:**
- Consumes: `test_solis.py`'s existing Solis API mocking layer (how `test_solis_activated_with_api_key` drives the component).
- Produces: new test function(s) wired into the file's runner/aggregator pattern.

- [ ] **Step 1: Map anchors to branches.** Read solis.py:5010-5208; record which handler branches (turn_off, toggle, unknown-state, guard paths) own each miss. Confirm the turn_on-covered claim against the code.

- [ ] **Step 2: Write the tests.** Drive `switch_event_handler` with the entity events the uncovered branches expect; assert the inverter calls made (the mocked API layer records them) — real call expectations, not "does not raise".

- [ ] **Step 3: Register/wire** per the file's existing pattern.

- [ ] **Step 4: Run the area.** `cd coverage && ./run_all --test solis > /tmp/task4_area.log 2>&1` — expect PASSED.

- [ ] **Step 5: Coverage evidence.** Same ranges.py procedure for `solis.py switch_event_handler`. Target: turn_off/toggle mainline branches covered.

- [ ] **Step 6: Gates and commit.** Same as Task 1 Step 6, branch `coverage/solis-switch-events`.

## Campaign completion (after all four tasks)

- Full serial run with the floor checker: `cd coverage && PREDBAT_KERNEL_REQUIRED=1 venv/bin/python -m coverage run ../apps/predbat/unit_test.py && venv/bin/python ../tools/check_module_coverage.py` — expect exit 0, no regressions vs the 2026-12-08 baseline.
- Whole-branch review per the SDD skill, then the four PRs go to the user to merge (order is theirs; each stacks on wave-0 until #6627 merges, then rebase onto main).
