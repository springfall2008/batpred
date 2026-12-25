# Design: every module ≥90% statement coverage

Date: 2026-12-05
Status: approved-and-delivered 2026-12-07 (maintainer); campaign delivered via subagent-driven development - web layer in PR #6578, nightly enforcement in the stacked PR. Post-baseline drift (two upstream commits landed on main 2026-12-06) stays maintenance per Goals decision 7, caught by the new nightly job.
Scope: the 109 measured modules of `apps/predbat/*.py` (as reported by `coverage/run_cov`)

## Intent and why

The maintainer wants every module to reach ≥90% statement coverage. The aggregate is
healthy — 91.4% overall (6,355 uncovered of 73,886 statements, full run of 2026-12-05) —
but the aggregate hides the distribution: 27 modules sit under 90%, some far under
(stromligning.py 9%, annual_http.py 12%, plugin_system.py 18%). A per-module floor stops
any one module rotting to a tenth of its statements uncovered while the headline stays green.

Baseline (full run 2026-12-05, `coverage/cov_run_full.log` + `coverage/htmlcov/`):

- 109 modules measured; 27 under 90% by display-rounded percentages; 2,840 uncovered
  statements across them. On exact statement counts the under-floor set is **30** modules
  (decision 7) — the display rounds 89.5–89.9% up to "90%".
- Two of the 27 are protobuf-generated (`gateway_status_pb2.py` 27%,
  `enphase_livestream_pb2.py` 31%) — excluded from measurement, not tested (see Goals).
- The table below lists 25 (display-rounded basis); the exact-count set adds five more
  (decision 7). The 25 carry 2,780 uncovered statements between them. web.py alone is 979 —
  more than the next four combined. Most of the rest sit at 84–89%: a few test cases from
  the bar, not a rewrite.
- Modules already ≥90% hold another 3,515 uncovered statements. Out of scope: the goal is a
  per-module floor, not a global raise.

## Goals

1. Every measured module ≥90% statement coverage, measured exactly (covered/total ≥ 0.90
   on statement counts, not the rounded percentage the HTML report displays). The
   campaign's finish line is the **fixed 30-module exact-count backlog** of the 2026-12-05
   baseline (decision 7);
   after the campaign the enforcement check makes ≥90% a **dynamic property of main** —
   any module drifting below is caught and fixed as maintenance, not campaign scope.
2. `gateway_status_pb2.py` and `enphase_livestream_pb2.py` excluded from measurement via
   the omit list in `coverage/run_cov`. Generated code; testing it is coverage theatre.
3. At campaign end, a check that enforces the floor so it does not rot back (wiring in
   Enforcement below).

## Non-goals

- Modules already ≥90% stay as they are.
- 100% coverage anywhere; branch coverage (the report shows a branch column; the floor is
  statements only).
- Reworking test infrastructure beyond registering new tests: `TEST_REGISTRY`,
  `select_tests.py`, `run_shuffle`, the fake-cloud harnesses stay as they are.

## Anti-goals (what would make this a failure even if it technically works)

- **Coverage theatre.** Tests that exist only to move a line number. Every new test asserts
  real behaviour. If a test can only exist to cover a line, that is a signal the code is
  dead or needs reshaping — say so instead of writing the test.
- **Silent exclusions.** Omitting real code from measurement to hit the floor. Exclusions
  are limited to generated files and are recorded here and in `run_cov`.
- **CI-time regression.** The quick suite is what CI runs on every PR, and its runtime is
  recently-won ground (PRs #6415, #6417, #6436 moved work to slow or made it cheaper).
  New tests respect the quick/slow split: a new test defaults to quick unless it needs the
  kernel or is heavy. Budget (my call): the campaign inflates the quick suite's wall time
  by no more than ~10% over its 2026-12-05 baseline; beyond that, tests move to slow.
  Tracked with the existing `--timings-out` mechanism.

## Constraints

- Tests run with `coverage/` as the working directory; new tests register in
  `TEST_REGISTRY` (`apps/predbat/unit_test.py` ~line 643) as
  `(name, function, description, slow)`.
- Docstrings on every function and class (repo convention, enforced by interrogate).
- Test-order independence: each test gets its own `PredBat` via `create_predbat()`;
  module-level state that leaks between tests is a known hazard (issue #5079). New tests
  must not depend on run order; `./run_shuffle --hunt --quick` if a failure looks
  order-dependent.
- pre-commit: black (line-length 256), ruff (F401,E713,F811,E722,F821,F841,E712,B007,B006),
  cspell (en-GB dictionary), trailing-whitespace/end-of-file fixers.
- CI runs `unit_test.py --quick --jobs 4` with `PREDBAT_KERNEL_REQUIRED=1`; kernel binaries
  are committed and verified. Tests touching kernel behaviour need the built kernel
  (`apps/predbat/build_kernel.sh`); stale kernel binaries are a documented trap
  (`tools/debug-journal.md`).
- Upstream is `springfall2008/batpred`; work lands via PR.

## Approaches considered

1. **Smallest-first (chosen).** Knock out the small gaps first, building the per-module
   triage rhythm and shrinking the under-90 count fast; middle band next; web.py last,
   with full context. Momentum early; the hard web.py decisions get made warmed up.
2. **Biggest-first.** Attack web.py's 979 while there is slack, then cascade down. Gets the
   hardest module out of the way, but it is a slog before anything visibly improves, and the
   triage rhythm gets learned on the worst module instead of the easiest.
3. **By area.** All inverter integrations together (one fake-cloud pattern reused), then the
   web layer, then annual. Best pattern reuse, but the under-90 count stays high longest and
   the campaign's progress is hardest to see.

Chosen: 1. The ordering below is by uncovered-statement count, ascending.

## The per-module rhythm

For each module under the floor, in order:

1. **Measure.** The module's page in `coverage/htmlcov/` lists every uncovered line.
2. **Triage** each uncovered region into: testable logic → tests; dead/unreachable code →
   delete (counts toward the floor and shrinks the codebase); structurally untestable glue →
   surface it to the maintainer, never silently exclude.
3. **Write tests** following existing patterns: fake-cloud harnesses for integrations
   (`teslemetry_fake_cloud.py`, `gecloud_fake_cloud.py`, giv-cloud-server), handler stubs for
   the web layer, `create_predbat()` for engine behaviour.
4. **Register** each test in `TEST_REGISTRY`; mark slow only if it genuinely is slow.
5. **Verify.** Full-suite coverage run (≈23 min) for the batch; confirm the module is
   ≥90% exactly before moving on. Runs happen in the background while the next module is
   triaged.

### Order (ascending uncovered statements; generated files excluded)

| # | Module | Missing | Currently |
|---|--------|---------|-----------|
| 1 | annual_http.py | 14 | 12% |
| 2 | energydataservice.py | 17 | 80% |
| 3 | predbat_metrics.py | 19 | 87% |
| 4 | annual_job.py | 20 | 86% |
| 5 | temperature.py | 23 | 87% |
| 6 | alertfeed.py | 30 | 86% |
| 7 | annual_load.py | 30 | 84% |
| 8 | chat_tools.py | 40 | 89% |
| 9 | hass.py | 47 | 71% |
| 10 | futurerate.py | 54 | 88% |
| 11 | stromligning.py | 61 | 9% |
| 12 | storage.py | 67 | 75% |
| 13 | compare.py | 67 | 86% |
| 14 | web_chat.py | 68 | 85% |
| 15 | axle.py | 77 | 82% |
| 16 | plugin_system.py | 85 | 18% |
| 17 | load_ml_component.py | 94 | 85% |
| 18 | deye.py | 98 | 89% |
| 19 | annual.py | 134 | 86% |
| 20 | agent_tools.py | 143 | 83% |
| 21 | web_mcp.py | 145 | 76% |
| 22 | chat.py | 147 | 86% |
| 23 | kraken.py | 148 | 86% |
| 24 | userinterface.py | 173 | 88% |
| 25 | web.py | 979 | 77% |

**Rounding correction (decision 7):** the table's percentages are htmlcov's display-rounded
values. Five modules that display as 90% measure under the floor on exact statement counts
and join the campaign: sigenergy 89.77% (198 missing), growatt 89.80% (127), components
89.56% (26), carbon 89.52% (11), live_display 89.90% (10). The campaign's finish line is
the exact-count set (30 modules at baseline), not this table.

Notes on the embarrassing trio — stromligning.py (9%), annual_http.py (12%),
plugin_system.py (18%): triage first. A module this untested may be experimental, dead, or
simply new; deletion or an honest "WIP, excluded until it has users" beats ten theatre
tests. plugin_system.py is an extension point — whether it deserves tests depends on
whether anything plugs into it yet.

### Measurement and the floor definition

- The floor is measured by a **full** run (`./run_cov` with no `--quick`), because `--quick`
  skips slow tests and would report lower per-module numbers than the floor is defined
  against. The enforcement check must run the same suite shape.
- Exact counts come from the coverage data (htmlcov `data-ratio="covered total"` cells or
  the `.coverage` sqlite), not the rounded display percentages.

### Enforcement (campaign end)

- A check script (new, in `tools/` or `coverage/`) that reads a full-run coverage result and
  fails listing any measured module under 90%, with the generated files omitted.
- **Sequencing (my call):** the check lands in the campaign's *final* PR, when every module
  is already ≥90%, so main's nightly is green from day one — no transition exemption list,
  no weeks of red. (Landing it with the first module PR would fail nightly for every
  not-yet-fixed module.)
- **Wiring (decided, maintainer may revisit):** nightly-only to start — `code-quality.yml`
  already has a nightly schedule on main, and a full-suite coverage run per PR would add
  ≈23 minutes to every PR. A PR gate can follow once the floor is real and the nightly has
  proven the check.
- **PR gate (added 2026-12-21, #6871):** PRs gate on the `--quick` suite, not the full one,
  via `PREDBAT_COVERAGE=1` on the existing `--jobs` test step: each worker measures itself
  under `coverage run --parallel-mode`, the runner combines the data and fails when a
  measured module sits below 90%. This deliberately makes the PR gate stricter than the
  floor definition above: every module must clear 90% *without* the slow tests. The nightly
  full run stays as the backstop for slow-test-only coverage. Consequence for marking a
  test `slow`: its coverage leaves the PR gate (not the nightly), so if it is the only
  cover for a module, the PR gate fails until fast coverage replaces it — see
  `docs/developing.md`.

### Where the work happens

A git worktree at `.worktrees/coverage-90-floor`, on per-batch branches
(`coverage/small-modules`, `coverage/integrations`, `coverage/annual-ml`,
`coverage/chat-agent`, `coverage/web-layer`, `coverage/enforcement`), each cut from fresh
`origin/main` (or stacked while the previous campaign branch is unmerged) — the repo's
established convention for parallel efforts, and it leaves the main checkout on its current
branch untouched. (My call; the repo already uses
`.worktrees/` for solis-discovery, board-memory and friends.)

## Resolved decisions

Builder check ran 2026-12-05 and raised five questions; all resolved:

1. **PR shape (maintainer, 2026-12-05): area-grouped.** ~5–6 PRs: small-modules batch,
   integrations batch, web layer, annual batch, enforcement PR last. Each PR independently
   green; upstream merges one at a time.
2. **Frozen vs dynamic floor (my call):** campaign finish line is the fixed 30-module
   exact-count backlog (decision 7); post-campaign the check makes ≥90% dynamic on main
   (see Goals).
3. **Enforcement sequencing and wiring (my call / decided):** check lands in the final PR;
   nightly-only to start (see Enforcement).
4. **The embarrassing trio (builder-verified, settled):** stromligning.py, annual_http.py
   and plugin_system.py are all live, user-facing code — fetch.py, predbat.py and
   annual_load.py import them — so deletion is off the table; they get real tests like
   everything else.
5. **Exclusion authority for real code (my call):** none by default. If web.py triage finds
   genuinely untestable glue, each exclusion is brought to the maintainer individually with
   justification, recorded here, and marked in code with `# pragma: no cover` (travels with
   the code, unlike an omit-list entry). The omit list stays limited to the generated files.
6. **Quick-suite budget (my call):** ≤ ~10% wall-time growth over the 2026-12-05 baseline
   (see Anti-goals).
7. **The exact-count finish line is 30 modules (controller ruling F6, during execution).**
   The 25-module table above was built from display-rounded percentages; five modules that
   display as 90% measure under the floor on exact statement counts and join the campaign:
   sigenergy 89.77% (198 missing), growatt 89.80% (127), components 89.56% (26), carbon
   89.52% (11), live_display 89.90% (10). Placement: growatt and sigenergy join the
   integrations batch; components, carbon and live_display join small-modules. Sigenergy is
   borderline across tree states (89.77% on the campaign baseline vs 90.44% on the older
   run that produced the table), so the integrations batch aims for margin on it, not a
   90.01% pass.

## What's left to the builder

- Per-module triage outcomes (test / delete / reshape) — decided inside the rhythm above;
  anything deleted or excluded-with-justification is recorded here as it happens.
- The exact area-group boundaries for the PRs (proposed in the plan).
