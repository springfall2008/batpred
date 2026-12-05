# Module Coverage Floor Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Every measured module of `apps/predbat/*.py` reaches ≥90% statement coverage, measured exactly, enforced nightly from the campaign's final PR.

**Architecture:** A campaign worktree (`.worktrees/coverage-90-floor`) produces one PR per area group, each branch cut from fresh `origin/main` (or stacked on the previous campaign branch if unmerged). Each module goes through the same rhythm: triage its uncovered lines from the last full coverage run, write or delete tests, register them, verify against a full-run measurement. A new check tool (`tools/check_module_coverage.py`) is the campaign's progress tracker and, once wired to the nightly workflow, the floor's enforcement.

**Tech Stack:** Python 3.11+ (CI pins 3.14), coverage.py, the repo's own `unit_test.py` registry runner, GitHub Actions, pre-commit.

**Spec:** `docs/superpowers/specs/2026-12-05-module-coverage-floor-design.md`

## Global Constraints

- Tests run with `coverage/` as the working directory; new tests register in `TEST_REGISTRY` (`apps/predbat/unit_test.py` ~line 643) as `(name, function, description, slow)`, with the import added alongside the other `from tests.test_x import ...` lines at the top.
- Floor definition: covered/total ≥ 0.90 on exact statement counts (htmlcov `data-ratio="covered total"` cells or the `.coverage` data file), never the rounded display percentage. Measured by a **full** `./run_cov` run (no `--quick`), because quick skips slow tests and under-reports.
- Excluded from measurement (added to `coverage/run_cov`'s omit list in Task 1): `gateway_status_pb2.py`, `enphase_livestream_pb2.py`. No other exclusions without individual maintainer sign-off; each sign-off is recorded in the spec and marked in code with `# pragma: no cover`.
- Docstrings on every function and class (interrogate convention).
- Test-order independence: each test gets its own `PredBat` via `create_predbat()`; no new module-level state without a restore (issue #5079 is the standing hazard).
- pre-commit: black (line-length 256), ruff (`F401,E713,F811,E722,F821,F841,E712,B007,B006`), cspell (en-GB).
- CI quick suite budget: ≤ ~10% wall-time growth over the `test_timings.json` baseline at `origin/main` 2a07a22f (tracked file; its current contents are the baseline). New tests default to quick unless they need the kernel or are heavy.
- Tests that need the kernel run with `PREDBAT_KERNEL_REQUIRED=1`; the kernel must be built in the worktree (`bash apps/predbat/build_kernel.sh`) — stale kernel binaries are a documented trap (`tools/debug-journal.md`).
- PR shape (maintainer, 2026-12-05): area-grouped, each PR independently green. Branches: `coverage/small-modules`, `coverage/integrations`, `coverage/annual-ml`, `coverage/chat-agent`, `coverage/web-layer`, `coverage/enforcement`. Commit messages follow the repo's conventional style (`test(...)`, `fix(...)`, `feat(...)`); PR bodies end with the 🤖 Generated with [Claude Code](https://claude.com/claude-code) line.
- The spec's "branch coverage/90-percent-floor" single-branch note is refined here: one worktree, per-batch branches.

## Review Focus

Failure modes the spec implies but no single module's tests exercise; each is pinned by the named verification step in the task that owns it:

1. **Test-order pollution** — a new test mutating module-level state (a `PLOT_ENABLED`-style global) breaks an unrelated *later* test depending on run order (#5079). Pinned by: every batch's full-run verification (parallel `--jobs 4` shuffles order) plus `./run_shuffle --hunt --quick` on any suspicious failure.
2. **Date/time dependence** — a test asserting against wall-clock "today" goes wrong at midnight or in another timezone (the nightly workflow comment says exactly this). Pinned by: new tests use fixed fixtures (`FIXTURE_MINUTES_NOW`, `make_history` synthetic time), never `datetime.now()` in an assertion; batch verification includes one run with `TZ` shifted (step in every batch task).
3. **Quick-suite bloat** — new quick tests silently inflate the per-PR CI runtime the repo just won back (#6415/#6417/#6436). Pinned by: the per-batch timing-delta step against the tracked `test_timings.json` baseline, budget ≤ ~10%.
4. **Coverage theatre** — a test that executes lines but asserts nothing exists only to move a number. Pinned by: every PR's review gate — each new test must assert real behaviour; a test that can only exist to cover a line is a signal the code is dead or needs reshaping, and that goes to the maintainer, not into the suite.
5. **Stale kernel** — kernel-touching tests pass locally against an old `.so` and fail in CI (or vice versa). Pinned by: Task 1 builds the kernel in the worktree; batch verification runs kernel-dependent tests with `PREDBAT_KERNEL_REQUIRED=1`.
6. **Live network in tests** — an integration test that reaches a real API is flaky and leaks customer-visible calls. Pinned by: new integration tests use the fake-cloud/stub pattern (`teslemetry_fake_cloud.py`, `gecloud_fake_cloud.py`, giv-cloud-server, `MockAxleAPI` subclassing); `tests/network_guard.py` stays in force.

## File Structure

- `tools/check_module_coverage.py` (create, Task 2) — reads a coverage data file, applies the floor + exemption list, exits nonzero listing violating modules. The campaign's tracker and, from Task 6, main's nightly gate.
- `tools/test_check_module_coverage.py` (create, Task 2) — its unit tests, run directly like the other `tools/test_*.py`.
- `.pre-commit-config.yaml` (modify, Task 2) — hook entry running the tool's tests, mirroring `owner-gate-tests`.
- `coverage/run_cov` (modify, Task 1) — omit list gains the two generated pb2 files.
- `apps/predbat/unit_test.py` (modify, Tasks 3–5) — imports + `TEST_REGISTRY` entries for every new test.
- `apps/predbat/tests/test_*.py` (create/modify, Tasks 3–5) — new tests, one file per module area following the existing naming (`test_<module>.py` or area-prefixed).
- `.github/workflows/code-quality.yml` (modify, Task 6) — nightly `coverage-floor` job.
- `docs/superpowers/specs/2026-12-05-module-coverage-floor-design.md`, this plan (create/commit, Task 1) — copied from the main checkout into the worktree and committed on `coverage/small-modules`.

---

### Task 1: Campaign setup and baseline

**Files:**
- Create: `.worktrees/coverage-90-floor/` (git worktree, branch `coverage/small-modules` from `origin/main`)
- Modify: `coverage/run_cov` (in the worktree) — omit list
- Create (committed): `docs/superpowers/specs/2026-12-05-module-coverage-floor-design.md`, `docs/superpowers/plans/2026-12-05-module-coverage-floor.md` (copied from the main checkout)

**Interfaces:**
- Produces: the worktree every later task works in; the `coverage/small-modules` branch carrying the run_cov omit change and the docs; the baseline full-run measurement (`coverage/htmlcov/`, `coverage/.coverage`) and the timing baseline (`test_timings.json` at origin/main 2a07a22f).

- [ ] **Step 1: Create the worktree and branch**

```bash
cd /Users/treforsouthwell/predbat/batpred
git fetch origin
git worktree add .worktrees/coverage-90-floor -b coverage/small-modules origin/main
```

The main checkout stays on `fix/givtcp-battery-scaling-user-wins` untouched. All campaign work happens in the worktree; later batch tasks switch branches inside it.

- [ ] **Step 2: Set up the worktree environment and build the kernel**

```bash
cd /Users/treforsouthwell/predbat/batpred/.worktrees/coverage-90-floor/coverage
source setup.csh        # creates venv, installs requirements.txt (minutes)
cd .. && bash apps/predbat/build_kernel.sh
```

- [ ] **Step 3: Add the generated files to the omit list**

In `coverage/run_cov`, the html line becomes:

```
python3 -m coverage html --omit='../apps/predbat/tests/*,../apps/predbat/unit_test.py,../apps/predbat/gateway_status_pb2.py,../apps/predbat/enphase_livestream_pb2.py'
```

- [ ] **Step 4: Baseline measurement**

From the worktree's `coverage/`: run `./run_cov` in the background (full suite, ≈23 min). While it runs, copy the spec and this plan from the main checkout into the worktree's `docs/superpowers/{specs,plans}/`. When it finishes, record in the worktree (scratch, not committed): the per-module `<90%` list — it must match the spec's 25-module table exactly, with the two pb2 files absent from `htmlcov/`.

- [ ] **Step 5: Commit and open the first PR later**

```bash
git add coverage/run_cov docs/superpowers
git commit -m "test(coverage): campaign setup - exclude generated protobuf files from measurement

Co-Authored-By: Claude Code <noreply@anthropic.com>"
```

(The PR for this branch opens after Task 3's module work lands on it — see Task 3's final step.)

---

### Task 2: Floor-check tool

**Files:**
- Create: `tools/check_module_coverage.py`
- Create: `tools/test_check_module_coverage.py`
- Modify: `.pre-commit-config.yaml` — new local hook entry

**Interfaces:**
- Produces: `evaluate(stats: dict[str, tuple[int, int]], floor: float) -> list[str]` — pure function, `stats` maps module filename to `(covered, total)`; returns sorted module names whose `covered/total < floor`, exemptions already removed by the caller. `EXEMPT_FILES: set[str]` = the two pb2 filenames. CLI: `python3 tools/check_module_coverage.py [--data-file PATH] [--floor 90] [--json]` — default data file `.coverage` in the cwd; prints one violating module per line (`name covered/total pct`) and exits 1 if any, 0 otherwise; `--json` prints `{"violations": [...], "floor": 90}`.
- Consumes: Task 1's baseline `.coverage` for the end-to-end check.

- [ ] **Step 1: Write the failing tests**

`tools/test_check_module_coverage.py` (unittest style, like `tools/test_owner_gate.py`): `test_evaluate_flags_under_floor` (a module at 89.9% violates, 90.0% does not — exact boundary), `test_evaluate_ignores_exempt` (exempt file under floor produces no violation), `test_cli_on_synthetic_coverage` (build a tiny real `.coverage` by running `coverage run` on a temp script, point the CLI at it with `--data-file`, assert exit code and output).

- [ ] **Step 2: Run tests to verify they fail**

Run: `python3 tools/test_check_module_coverage.py` — Expected: FAIL, `ModuleNotFoundError: check_module_coverage`.

- [ ] **Step 3: Implement the tool**

`tools/check_module_coverage.py`: read the coverage data file via the coverage API (or `coverage json` subprocess — implementer's choice), produce per-file `(covered, total)` statement stats, apply `evaluate` with `EXEMPT_FILES` removed, print and exit per the interface above. Module docstring required (interrogate convention).

- [ ] **Step 4: Run tests to verify they pass**

Run: `python3 tools/test_check_module_coverage.py` — Expected: all PASS.

- [ ] **Step 5: End-to-end check against the real baseline**

Run: `cd coverage && python3 ../tools/check_module_coverage.py` — Expected: exit 1 listing exactly the 30 modules of the exact-count under-90 set (the spec table's 25 plus sigenergy, growatt, components, carbon, live_display — the five hidden by display rounding; spec decision 7), percentages matching the htmlcov baseline.

- [ ] **Step 6: Add the pre-commit hook and commit**

In `.pre-commit-config.yaml`, mirror the `owner-gate-tests` entry: id `coverage-floor-check-tests`, entry `python tools/test_check_module_coverage.py`, files `^tools/(check_module_coverage\.py|test_check_module_coverage\.py)$`, `pass_filenames: false`. Then:

```bash
git add tools/check_module_coverage.py tools/test_check_module_coverage.py .pre-commit-config.yaml
git commit -m "test(coverage): per-module coverage floor checker

Co-Authored-By: Claude Code <noreply@anthropic.com>"
```

---

### Task 3: PR 1 — small-modules batch (campaign foundation PR)

**Files:**
- Create/modify: `apps/predbat/tests/test_*.py` for the thirteen modules below
- Modify: `apps/predbat/unit_test.py` — imports + `TEST_REGISTRY` entries

**Interfaces:**
- Consumes: Task 1's baseline htmlcov (uncovered lines per module), Task 2's check tool.
- Produces: thirteen modules at ≥90%; the branch `coverage/small-modules` carries the campaign's foundation (setup, tool, first batch) and opens as the campaign's first PR.

**Standing rhythm (every module step below):** triage the module's uncovered lines from the last full-run htmlcov page into testable logic / dead code / untestable glue → write tests (fake-cloud or stub pattern per the module's hint; each asserts real behaviour — Review Focus 4) → register each test in `TEST_REGISTRY` (quick unless kernel-dependent or heavy) → confirm the module's own tests pass. Dead-code deletion and any exclusion go to the maintainer first (Global Constraints).

Modules (current missing / existing test files; missing counts are exact from the worktree baseline):

- [ ] **Step 1: live_display.py** — 10 missing / 89.90% exact (displays as 90% — the rounding trap, spec decision 7), 1 test file (`test_live_display.py`; extend).
- [ ] **Step 2: carbon.py** — 11 missing / 89.52% exact (same trap), 1 test file (`test_carbon.py`, registry name `carbon`; extend).
- [ ] **Step 3: energydataservice.py** — 17 missing / 80%, 1 test file. Triage then rhythm.
- [ ] **Step 4: predbat_metrics.py** — 19 missing / 87%, 1 test file.
- [ ] **Step 5: temperature.py** — 23 missing / 87%, 2 test files.
- [ ] **Step 6: components.py** — 26 missing / 89.56% exact (same trap), existing coverage: `test_components.py` (registry name `components`, imports all components) plus `test_component_health_status.py`; extend rather than duplicate.
- [ ] **Step 7: alertfeed.py** — 30 missing / 86%, 0 test files. Create `test_alertfeed.py`; there is `test_alert_feed.py` — check whether it covers the module under a different name before writing a second file.
- [ ] **Step 8: chat_tools.py** — 40 missing / 89%, 1 test file.
- [ ] **Step 9: hass.py** — 47 missing / 71%, 2 test files (`TestHAInterface` in `tests/test_infra.py` is the existing harness).
- [ ] **Step 10: futurerate.py** — 54 missing / 88%, 2 test files.
- [ ] **Step 11: storage.py** — 67 missing / 75%, 1 test file.
- [ ] **Step 12: compare.py** — 67 missing / 86%, 1 test file.
- [ ] **Step 13: plugin_system.py** — 85 missing / 18%, 0 test files. Live extension point (predbat.py/web.py call its hooks; `test_plugin_startup.py` mocks it). Create `test_plugin_system.py` exercising discovery, register_hook, call_hooks with a fake plugin module.
- [ ] **Step 14: Batch verification**

From the worktree's `coverage/`:
1. `PREDBAT_KERNEL_REQUIRED=1 ./run_cov` (full, background ≈23 min; the env var makes a missing/stale kernel fail loudly rather than skip kernel behaviour — Review Focus 5). Then: all thirteen modules ≥90% exactly (htmlcov `data-ratio`), and `python3 ../tools/check_module_coverage.py` lists only the 17 remaining campaign modules (integrations 6, annual-ml 5, chat-agent 2, web-layer 4 — recompute from the run, do not trust this list).
2. Timing delta: `./run_all --quick --jobs 4 --timings-out /tmp/timings_batch1.json`; compare the quick-suite total against the origin/main `test_timings.json` baseline; >10% growth → move the offending tests to slow (registry flag) and re-measure.
3. TZ check: run the batch's new tests once with `TZ=Europe/London` and once with `TZ=Pacific/Kiritimati` — no failures (Review Focus 2).
4. Order sanity: only if a failure looks order-dependent, `./run_shuffle --hunt --quick`.

- [ ] **Step 12: Commit and open the PR**

```bash
git add apps/predbat tests docs  # stage what changed
git commit -m "test(coverage): bring thirteen small modules to >=90% statement coverage

<one line per module: what the new tests pin>

Co-Authored-By: Claude Code <noreply@anthropic.com>"
git push -u origin coverage/small-modules
gh pr create   # body ends with the 🤖 line; note the campaign and the remaining batches
```

---

### Task 4: PR 2 — integrations batch

**Files:**
- Create/modify: `apps/predbat/tests/test_*.py` for stromligning, axle, deye, growatt, kraken, sigenergy
- Modify: `apps/predbat/unit_test.py`

**Interfaces:**
- Consumes: Task 3's merged-or-stacked branch point (cut from fresh `origin/main`, or stacked on `coverage/small-modules` if unmerged); the fake-cloud/stub pattern (Review Focus 6).
- Produces: six integration modules at ≥90%; branch `coverage/integrations`.

**Standing rhythm:** as Task 3. Integration tests use stubbed HTTP (the `MockAxleAPI` subclassing pattern in `test_axle.py`, `create_aiohttp_mock_session` from `tests/test_infra.py`, or a fake-cloud harness where one exists); no live network.

- [ ] **Step 1: stromligning.py** — 61 missing / 9%, 0 test files. Create `test_stromligning.py`; stub the API like `test_axle.py` does.
- [ ] **Step 2: axle.py** — 77 missing / 82%, 1 test file (`test_axle.py`, MockAxleAPI pattern already exists — extend it).
- [ ] **Step 3: deye.py** — 98 missing / 89%, 7 test files. Triage which lines the existing seven miss; extend rather than duplicate.
- [ ] **Step 4: growatt.py** — 127 missing / 89.80% exact (displays as 90% — the rounding trap, spec decision 7), 1 test file (`test_growatt.py`, registry name `growatt`; extend).
- [ ] **Step 5: kraken.py** — 148 missing / 86%, 3 test files. Extend the existing pattern.
- [ ] **Step 6: sigenergy.py** — 198 missing / 89.77% exact (same trap; borderline across tree states — the spec's older run measured 90.44%). The batch's largest gap. 1 test file (`test_sigenergy.py`, registry name `sigenergy`; extend). Aim for margin, not a 90.01% pass.
- [ ] **Step 7: Batch verification** — as Task 3 Step 14 (full run; check tool now lists 11 remaining — annual-ml 5, chat-agent 2, web-layer 4; timing delta; TZ check; shuffle only if needed).
- [ ] **Step 8: Commit and open the PR** — branch `coverage/integrations`, same commit/PR shape as Task 3 Step 15.

---

### Task 5: PR 3 — annual + ML batch, and PR 4 — chat/agent batch

Two branches, one rhythm each. Both cut from fresh `origin/main` (or stacked on the previous unmerged campaign branch).

**PR 3 (branch `coverage/annual-ml`):** annual.py (134 missing / 86%, 18 test files — extend the existing `test_annual_*` set, harness `annual_stub.py`), annual_load.py (30 / 84%, 1 file), annual_http.py (14 / 12%, 0 files), annual_job.py (20 / 86%, 1 file), load_ml_component.py (94 / 85%, 0 files — create `test_load_ml_component.py`; the existing ML tests are the pattern; kernel-dependent parts go slow).

**PR 4 (branch `coverage/chat-agent`):** chat.py (147 / 86%, 3 files), agent_tools.py (143 / 83%, 1 file). chat_tools.py is already in Task 3's batch — not repeated here.

- [ ] **Step 1: PR 3 modules** — rhythm per module (5 steps), then batch verification (full run; check tool; timing delta; TZ; shuffle if needed), then commit + PR on `coverage/annual-ml`.
- [ ] **Step 2: PR 4 modules** — rhythm per module (2–3 steps), then batch verification, then commit + PR on `coverage/chat-agent`.

---

### Task 6: PR 5 — web layer, and PR 6 — enforcement

**PR 5 (branch `coverage/web-layer`):** web_chat.py (68 / 85%, 1 file), web_mcp.py (145 / 76%, 2 files), userinterface.py (173 / 88%, 0 files — create `test_userinterface.py`), web.py (979 / 77%, 21 test files). web.py is the campaign's judgment call: triage its 979 into clusters (handlers, HA glue, websocket, error paths); each cluster gets tests, a reshaping, or — only with individual maintainer sign-off — `# pragma: no cover` recorded in the spec. If triage shows web.py needs its own PR, split the branch here (the spec allows ~5–6 PRs; this makes 7 — say so in the PR body).

**PR 6 (branch `coverage/enforcement`):** wire the floor.

- [ ] **Step 1: PR 5 modules** — rhythm per module; web.py clusters triaged and decided; batch verification; commit + PR.
- [ ] **Step 2: Nightly job** — add a `coverage-floor` job to `.github/workflows/code-quality.yml`: runs on the existing nightly schedule only (`if: github.event_name == 'schedule'`), ubuntu-latest, python 3.14 pinned like the other jobs, `pip install -r requirements.txt`, build kernel, then `cd coverage && PREDBAT_KERNEL_REQUIRED=1 python3 -m coverage run ../apps/predbat/unit_test.py && python3 ../tools/check_module_coverage.py`. The env var makes a stale or missing kernel fail the job loudly instead of silently skipping kernel behaviour (Review Focus 5). A red nightly here is the campaign working as designed.
- [ ] **Step 3: Final verification** — full `./run_cov` on the enforcement branch: every measured module ≥90% exactly; `python3 tools/check_module_coverage.py` exits 0.
- [ ] **Step 4: Close out** — update the spec's status line to approved-and-delivered; commit + PR on `coverage/enforcement`; update the shared-memory status entry (`repo:batpred, status:open, topic:coverage`) to done; add a debug-journal entry if the campaign surfaced a trap worth recording.

---

## Out of scope (per spec)

Modules already ≥90% keep their existing uncovered statements (3,515 of them); 100% anywhere; branch coverage; reworking `TEST_REGISTRY`/`select_tests.py`/`run_shuffle`/the fake-cloud harnesses beyond registering new tests.
