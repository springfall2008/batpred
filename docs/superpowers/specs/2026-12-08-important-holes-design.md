# Cover the Important Holes — Design

**Date:** 2026-12-08
**Status:** approved in conversation (scope: top four rows first)
**Predecessor:** 2026-12-05-module-coverage-floor-design.md (delivered: #6578, #6579 merged 2026-12-07)

## Intent and why

The floor campaign set the 90% minimum everywhere; it is met and enforced nightly. What remains are
holes that *look important* rather than error-case noise: user-reachable mainline paths with no tests
pinning their behaviour. The user asked to cover the top of that list ("Lets try to cover these
higher ones", 2026-12-08), scoping to the top four rows first; the remaining rows (fetch
history/GE/extra-load paths; mid-tier utils/hanchu/solax/inverter/plan) are deferred to a later wave.

## Goals

1. **Wave 0 (done — PR #6627):** fix the weekday-dependent override fixture that reddened main's
   first scheduled nightly. Root cause: `get_override_time_from_string()` resolves a weekday name to
   its *next* occurrence, so the hardcoded `"Mon 03:00"` fixture meant ~6 days out on Tue–Fri and
   breached the plan handler's 48h cap. Fixed by deriving fixtures from the handler's own clock;
   added a beyond-48h case covering the plan handler's max-minutes 400 branch.
2. **Octopus Saving Sessions cluster:** cover `create_free_session_simple` (octopus.py:3851, 64% of
   the function uncovered) and its cluster (~94 misses). LIVE — called from octopus.py:3829.
3. **web_annual.html_annual_compare** (web_annual.py:970): 12 of 14 statements uncovered (85.7%).
   LIVE — routed GET /annual_compare (web.py:1030).
4. **fetch.fetch_sensor_data** (fetch.py:1583): 75 misses — the largest single-function hole;
   mainline intake (Octopus-slot/Axle change detection → force_replan, alerts, iBoost).
5. **solis.switch_event_handler:** turn_off/toggle branches (38 misses; turn_on covered) — real
   user actions unexercised.
6. **Fresh baseline:** full-suite coverage run on current main (0de6cf2a + wave 0) → exact miss map
   for the four areas; the campaign's reference point and its no-regress check.

## Non-goals

- Production code changes (tests-only campaign rule stands).
- Coverage exclusions, new floors, or percentage targets — the goal is mainline branches covered,
  not a number. The existing 90% floor must not regress (checker exit 0).
- Rows 5–6 of the classification (fetch.get_historical / download_ge_data /
  fetch_extra_load_forecast; utils.update_nested_yaml_value, hanchu.run,
  solax.write_battery_schedule_event, inverter.adjust_pause_mode, plan.optimise_swap_export /
  optimise_detailed_pass) — deferred wave.
- Dead-code adjudication (held lists in the previous campaign's task reports) — unchanged.

## Anti-goals

- Coverage theatre: error branches only where cheap and adjacent to a mainline path.
- Weakening or deleting existing tests to move numbers.
- Weekday- or date-dependent fixtures anywhere in new tests (this campaign exists because one
  shipped: the override parser resolves weekday names to their next occurrence, and a weekday name
  can never express more than 6d23:59 ahead — the rate handler's 7-day cap branch is unreachable
  by input; noted for the held list, not fixed here).

## Constraints (established campaign rules)

- Tests-only; area-grouped PRs, each independently green off main.
- Conventional commits; `Co-Authored-By: Claude Code <noreply@anthropic.com>` trailer;
  `🤖 Generated with [Claude Code](https://claude.com/claude-code)` PR-body trailer.
- New test files registered in TEST_REGISTRY (unit_test.py); quick-suite budget ≤ ~10%.
- Gates per task: full serial run with the floor checker (tools/check_module_coverage.py,
  PREDBAT_KERNEL_REQUIRED=1, run from coverage/), run_pre_commit, quick suite.
- Test-order independence (#5079); docstrings 100% (interrogate); black 256; ruff; cspell en-GB.
- I never merge the campaign's PRs; the user merges.

## Approach

Subagent-driven execution (established): one implementer per area task, task review after each,
whole-branch review at the end. Area PRs, each off current main, rebased as main moves:

1. `coverage/octopus-saving-sessions` — Saving Sessions cluster.
2. `coverage/web-annual-compare` — html_annual_compare.
3. `coverage/fetch-sensor-data` — fetch_sensor_data mainline branches.
4. `coverage/solis-switch-events` — solis turn_off/toggle.

Each area branch stacks on the wave-0 branch (`coverage/override-fixture` @ d950aefd), not on
origin/main: the web group is quick-suite registered (slow=False), so without the wave-0 fixture
fix any area PR's pre-commit job goes red Tue–Fri. Rebase onto main once #6627 merges.

Wave 0 (`coverage/override-fixture`, PR #6627) lands first on its own — main's nightly is red until
it merges.

## What is left to the builder

- Exact test placement per area (extend an existing test file vs a new registered file) — the plan
  pins Files per task; the implementer follows the plan and the baseline miss map.
- Fixture harnesses: reuse create_predbat()/TestHAInterface patterns; no new network access (the
  network guard test fails tests that reach out).
- Which uncovered lines are mainline vs defensive: the miss map from the baseline run is the input;
  the task briefs name the functions and the branch classes, the implementer reads the code.
