# Powerwall Minimum Export Length and Band-Hold Penalty Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Stop the optimiser planning Powerwall exports shorter than 10 minutes (#6434) and loss-making holds in the 81-96% band (#6423).

**Architecture:** A per-inverter-type `min_export_minutes` (fleet maximum) floors the export-window trim loop in `Plan.optimise_export`. A fleet flag `inverter_reserve_full_only_above_80` makes the prediction add the band hold's unmodelled round-trip loss to `metric_keep`, in both `prediction.py` and the C++ kernel. `cost`, imports and the SoC trace are unchanged.

**Tech Stack:** Python 3, C++ prediction kernel via ctypes (`prediction_kernel.py` / `prediction_kernel.cpp`), Predbat test runner (`coverage/run_all`).

**Spec:** `docs/superpowers/specs/2026-11-29-powerwall-min-export-band-hold-design.md`

## Global Constraints

- Behaviour on every non-Tesla inverter is unchanged (defaults: `min_export_minutes` 5, band flag False).
- TESLA `min_export_minutes` = 10, applied with TBC control on or off.
- Band = hold percent > 80 and < 97 (`SIGNAL_HOLD_ROUND_UP_PERCENT`); 80 and below, and 97 and above, add nothing.
- Penalty goes into `metric_keep` only; `cost`, `import_kwh_battery`, `import_kwh_house`, `export_kwh`, SoC unchanged.
- Fleet flag is True when **any** inverter has `inv_reserve_full_only_above_80`; fleet minimum is the **max** over inverters.
- Kernel change bumps `KERNEL_ABI_VERSION`/`PK_ABI_VERSION` (14 -> 15, struct grows) and `KERNEL_PARITY_REVISION`/`PK_PARITY_REVISION` (24 -> 25).
- No apps.yaml/config item; `high_rate_export_*` sensors and `fetch.scan_export_windows` untouched.
- `$SCRATCH` is the session scratchpad directory. Repo rules: 100% docstrings, British spelling (cspell), `impact` before editing each symbol, `detect_changes` before each commit, tests saved to a file then grepped.

## Review Focus

1. An export already running (`isExporting`, window started in the past) with under 10 minutes left must not be cut off: the length test is `end - start` of the trial, not time remaining. Pinned in Task 1.
2. A scanned export window shorter than the minimum must still evaluate the IDLE option and come out IDLE, not raise or be left as an unevaluated default. Pinned in Task 1.
3. A freeze charge (`charge_limit == reserve` with `set_charge_freeze`) above 80% is also a band hold on the device and must be penalised. Pinned in Task 2.
4. During a band hold with PV exceeding load, no penalty (nothing blocked). Pinned in Task 2.
5. A fleet with the flag off (GE) must produce bit-identical `metric_keep` to main; parity sweep must randomise the new flag. Pinned in Tasks 2 and 3.

---

### Task 1: Minimum export window length

**Files:**
- Modify: `apps/predbat/config.py` (TESLA row of `INVERTER_DEF`, ~line 2292)
- Modify: `apps/predbat/teslemetry.py` (`TESLA_CAPABILITIES`, ~line 88)
- Modify: `apps/predbat/coordinator.py` (`OPTIONAL_CAPABILITY_DEFAULTS`, line 52, and the validation near line 742-770 if it assumes booleans)
- Modify: `apps/predbat/inverter.py` (~line 621, next to `inv_reserve_full_only_above_80`)
- Modify: `apps/predbat/execute.py` (fleet loop ~1771-1889 in `fetch_inverter_data`)
- Modify: `apps/predbat/predbat.py` (defaults ~line 839)
- Modify: `apps/predbat/plan.py` (`optimise_export`, trim loop at line 3578)
- Create: `apps/predbat/tests/test_min_export_length.py`
- Modify: `apps/predbat/unit_test.py` (import + `TEST_REGISTRY` entry, quick suite)

**Interfaces:**
- Produces: `inverter.inv_min_export_minutes: int` (default 5); `PredBat.min_export_minutes: int` (fleet max, rounded up to a multiple of 5, default 5); `INVERTER_DEF["TESLA"]["min_export_minutes"] = 10`; `TESLA_CAPABILITIES["min_export_minutes"] = 10`; `OPTIONAL_CAPABILITY_DEFAULTS["min_export_minutes"] = 5`.

- [ ] **Step 1: Write the failing tests** in `tests/test_min_export_length.py`, reusing `setup_stubbed_window`/`_Sim` from `tests/test_export_gate_nominal.py` but with a stub `launch` that records `(export_mode_of(limit), start)` for every call and returns a winning `_Sim(cost=-100)` for TARGET options:
  - `test_tesla_tries_no_export_under_minimum`: `min_export_minutes = 10`, 30-min window; assert every recorded TARGET trial has `window["end"] - start >= 10`, and a trial with length 10 exists.
  - `test_default_still_tries_five_minutes`: `min_export_minutes = 5`; assert a TARGET trial with `end - start == 5` exists.
  - `test_short_window_stays_idle`: 5-minute window, `min_export_minutes = 10`; assert no TARGET trial is recorded, at least one IDLE trial is, and `chosen()` is `EXPORT_MODE_IDLE`.
  - `test_running_export_not_cut`: `isExporting = True`, window start = `minutes_now - 25`, end = `minutes_now + 5`, `min_export_minutes = 10`; assert the full-window TARGET trial is recorded and chosen.
  - `test_fleet_min_export_is_max`: two `reset_inverter`-style inverters, one with `inv_min_export_minutes = 10`, one 5 (or 7 to check rounding to 10); after the fleet aggregation assert `my_predbat.min_export_minutes == 10`. Use whichever existing test helper builds a two-inverter fleet through `fetch_inverter_data` (search `tests/` for `num_inverters = 2`).
  - `test_tesla_definition`: `INVERTER_DEF["TESLA"]["min_export_minutes"] == 10`, `TESLA_CAPABILITIES["min_export_minutes"] == 10`, and `INVERTER_DEF["GE"].get("min_export_minutes", 5) == 5`.
  - Export `run_min_export_length_tests(my_predbat) -> bool` (True on failure), register as `("min_export_length", run_min_export_length_tests, "Minimum export window length per inverter type (#6434)", False)`.

- [ ] **Step 2: Run to verify failure**
  Run (from `coverage/`): `./run_all --test min_export_length > $SCRATCH/min_export.txt 2>&1; grep -n "FAIL\|Error\|passed\|failed" $SCRATCH/min_export.txt`
  Expected: failures (attribute missing / 5-minute trial present).

- [ ] **Step 3: Implement**
  - `inverter.py`: `self.inv_min_export_minutes = int(INVERTER_DEF[self.inverter_type].get("min_export_minutes", 5))`.
  - `execute.py` fleet loop: track `min_export_minutes = max(min_export_minutes, inverter.inv_min_export_minutes)` starting at 5; after the loop publish `self.min_export_minutes = int(math.ceil(min_export_minutes / 5.0) * 5)`. `predbat.py` default `self.min_export_minutes = 5`.
  - `plan.py` `optimise_export`: per loop option, `min_len = self.min_export_minutes if loop_mode == EXPORT_MODE_TARGET else 5`; `loop_start = window["end"] - min_len`. IDLE/FREEZE keep 5 so a short window still evaluates IDLE. Update the comment to cite #6434.
  - Add the TESLA row/capability/default entries; if coordinator validation of `capabilities` only accepts booleans, accept an int for `min_export_minutes` and add a coordinator test asserting a TESLA discovery record rebuilds the row with 10.

- [ ] **Step 4: Run to verify pass**, then the neighbours that exercise `optimise_export` and discovery:
  `./run_all --test min_export_length --test export_gate_nominal --test export_commitment --test coordinator --test teslemetry > $SCRATCH/t1.txt 2>&1; grep -n "FAIL\|Error\|passed\|failed" $SCRATCH/t1.txt`
  Expected: all pass. (Check `./run_all --list` for the exact coordinator/teslemetry test names.)

- [ ] **Step 5: Commit** (after `detect_changes`): `feat(plan): minimum export window length per inverter type, 10 minutes for Powerwall (#6434)`

---

### Task 2: Band-hold loss penalty in the Python prediction

**Files:**
- Modify: `apps/predbat/execute.py` (fleet loop: `inverter_reserve_full_only_above_80`)
- Modify: `apps/predbat/predbat.py` (default False)
- Modify: `apps/predbat/prediction.py` (`__init__` ~line 217; hold detection ~line 916; ECO branch draw clamp ~line 1290)
- Create: `apps/predbat/tests/test_band_hold_penalty.py`
- Modify: `apps/predbat/unit_test.py`

**Interfaces:**
- Consumes: `inverter.inv_reserve_full_only_above_80` (existing).
- Produces: `PredBat.inverter_reserve_full_only_above_80: bool` and `Prediction.inverter_reserve_full_only_above_80: bool`; module constants in `prediction.py`: `BAND_HOLD_MIN_PERCENT = 80`, `BAND_HOLD_ROUND_UP_PERCENT = 97` (exclusive bounds, mirroring `teslemetry.SIGNAL_MAX_SETTABLE_RESERVE` / `SIGNAL_HOLD_ROUND_UP_PERCENT` - add a test asserting they match, rather than importing teslemetry into prediction).

- [ ] **Step 1: Write the failing tests** in `tests/test_band_hold_penalty.py`. Build a `Prediction` directly (see `tests/test_kernel_parity.py` `make_step_data` and `run_edge_case_tests` for how scalars, `load_minutes_step`, `pv_forecast_minute_step` and flat rates are set) with `prediction_kernel_enable = False`, `set_reserve_enable = True`, `soc_max = 10`, `soc_kw = 9.3`, one charge window covering 120 minutes with limit 93%, constant load 0.5 kW, PV 0, flat import 30.8p:
  - `test_band_hold_penalised`: with flag True, `metric_keep` exceeds the flag-False run by `blocked_ac * (1 / (inverter_loss**2 * battery_loss * battery_loss_discharge) - 1) * 30.8` within 1e-3, where `blocked_ac` is the house load the hold moved to the grid over the window (compute it from the flag-False run's `import_kwh_house` difference against a no-load run, or from 0.5 kW x 2 h when losses are 1.0 — pick the 1.0-loss form for the exact case and a second case with `inverter_loss = 0.96, battery_loss = battery_loss_discharge = 0.95` asserting only "strictly greater and cost equal").
  - `test_band_hold_cost_unchanged`: `cost`, `import_kwh_house`, `import_kwh_battery`, final `soc` identical between flag True and False.
  - `test_hold_at_80_and_97_not_penalised`: limits 80% and 97% (soc_kw 8.0 / 9.7) give identical `metric_keep` with the flag on and off.
  - `test_freeze_charge_in_band_penalised`: `set_charge_freeze = True`, charge limit equal to reserve percent, `soc_kw = 9.0`; flag True gives a higher `metric_keep`.
  - `test_pv_covering_load_no_penalty`: PV 1.0 kW, load 0.5 kW, 93% hold: `metric_keep` identical flag on/off.
  - `test_band_constants_match_teslemetry`: `prediction.BAND_HOLD_MIN_PERCENT == teslemetry.SIGNAL_MAX_SETTABLE_RESERVE` and `BAND_HOLD_ROUND_UP_PERCENT == teslemetry.SIGNAL_HOLD_ROUND_UP_PERCENT`.
  - `test_fleet_flag_any`: two-inverter fleet, one with `inv_reserve_full_only_above_80` True -> `my_predbat.inverter_reserve_full_only_above_80` True; both False -> False.
  - Register `("band_hold_penalty", run_band_hold_penalty_tests, "Powerwall 81-96% hold costs its grid top-up losses in metric_keep (#6423)", False)`.

- [ ] **Step 2: Run to verify failure**
  `./run_all --test band_hold_penalty > $SCRATCH/band.txt 2>&1; grep -n "FAIL\|Error\|passed\|failed" $SCRATCH/band.txt`
  Expected: FAIL (attribute missing / metric_keep equal).

- [ ] **Step 3: Implement in `prediction.py`**
  - Copy the flag in `__init__` from `base`.
  - Per step, at the existing hold detection (`if set_reserve_enable and (soc >= charge_limit_n): reserve_expected = ...`), also set `band_hold = self.inverter_reserve_full_only_above_80 and BAND_HOLD_MIN_PERCENT < calc_percent_limit(charge_limit_n, soc_max) < BAND_HOLD_ROUND_UP_PERCENT`; reset `band_hold = False` each step where `reserve_expected = reserve` is reset (~line 832). Use whatever variables the loop already caches (e.g. hoist `self.inverter_reserve_full_only_above_80` into a local before the loop, as the other flags are).
  - In the ECO branch where `diff > 0`: `battery_draw = min(diff, discharge_rate_now_curve_step, inverter_limit, battery_to_min)`. When `band_hold`, compute `unclamped = min(diff, discharge_rate_now_curve_step, inverter_limit)` and `blocked = unclamped - battery_draw`; if `blocked > 0` add `blocked * inverter_loss * (1.0 / (inverter_loss * inverter_loss * battery_loss * battery_loss_discharge) - 1.0) * import_rate` to `metric_keep`. Precompute the loss factor once before the loop.
  - Only the ECO branch is affected; the force-charge branch is not entered while `soc >= charge_limit_n`.

- [ ] **Step 4: Run to verify pass**
  `./run_all --test band_hold_penalty > $SCRATCH/band.txt 2>&1; grep -n "FAIL\|Error\|passed\|failed" $SCRATCH/band.txt`
  Expected: PASS. Kernel parity will now fail when the flag is True - expected until Task 3; Task 2 tests run with the kernel disabled.

- [ ] **Step 5: Commit** (after `detect_changes`): `feat(prediction): cost a Powerwall 81-96% hold's grid top-up losses in metric_keep (#6423)`

---

### Task 3: Mirror the penalty in the C++ kernel

**Files:**
- Modify: `apps/predbat/prediction_kernel.cpp` (context struct ~line 385; hold detection ~line 1151; ECO draw clamp; `PK_ABI_VERSION` line 69 -> 15; `PK_PARITY_REVISION` line 94 -> 25)
- Modify: `apps/predbat/prediction_kernel.py` (`PkContext._fields_` ~line 142, assignment ~line 913, `KERNEL_ABI_VERSION` line 38 -> 15, `KERNEL_PARITY_REVISION` line 41 -> 25)
- Modify: `apps/predbat/tests/test_kernel_parity.py` (attribute list ~line 104; randomiser ~line 263; edge cases ~line 640)

**Interfaces:**
- Consumes: `Prediction.inverter_reserve_full_only_above_80` (Task 2).
- Produces: `PkContext.inverter_reserve_full_only_above_80: int32`, placed directly after `inverter_support_feedin_first` in both the ctypes struct and the C++ struct.

- [ ] **Step 1: Write the failing parity cases**
  - Add `"inverter_reserve_full_only_above_80"` to the saved/compared attribute list.
  - Randomise it without consuming a new RNG draw (as `inverter_support_feedin_first` does), e.g. `(round(my_predbat.battery_loss_discharge * 1000) % 2) == 0`.
  - Add edge cases `band_hold_93` (flag on, `soc_kw` at 93% of `soc_max`, `[93.0]` limit over `full_window`, load 0.5, `set_reserve_enable` True), `band_hold_freeze` (flag on, `set_charge_freeze` True, soc 90%), and `band_hold_flag_off` (same as `band_hold_93`, flag off).

- [ ] **Step 2: Run to verify failure**
  `./run_all --test kernel_parity > $SCRATCH/parity.txt 2>&1; grep -n "FAIL\|mismatch\|Error\|passed\|failed" $SCRATCH/parity.txt`
  Expected: mismatch on the band cases (or ABI/revision mismatch once the Python constants are bumped first).

- [ ] **Step 3: Implement** the same `band_hold` flag and blocked-draw penalty in `prediction_kernel.cpp`, with the loss factor precomputed once per run, bump both ABI and parity constants, rebuild with `apps/predbat/build_kernel.sh` (see the stale-binary trap in `tools/debug-journal.md`).

- [ ] **Step 4: Run to verify pass**
  `./run_all --test kernel_parity --test band_hold_penalty > $SCRATCH/parity.txt 2>&1; grep -n "FAIL\|mismatch\|Error\|passed\|failed" $SCRATCH/parity.txt`
  Expected: PASS.

- [ ] **Step 5: Commit** (after `detect_changes`): `feat(kernel): mirror the band-hold penalty in the C++ prediction kernel (#6423)`

---

### Task 4: Optimiser-level check and full suite

**Files:**
- Modify: `apps/predbat/tests/test_band_hold_penalty.py`
- Modify: `docs/inverter-setup.md` or the Tesla page under `docs/` (one paragraph each for the 10-minute export floor and the band-hold penalty; find the Powerwall section with `grep -rn "Powerwall" docs/*.md`)

- [ ] **Step 1: Write the marginal-hold optimiser test** `test_marginal_band_hold_planned_only_when_flag_off`, the acceptance test for #6423. One scenario, planned twice through the real optimiser (`create_predbat()`, then the same calculate-plan entry point an existing whole-plan test uses, e.g. in `tests/test_optimise_levels.py`), differing **only** in `inverter_reserve_full_only_above_80`:
  - Scenario: `soc_max = 10`, `soc_kw = 9.3` (93%), `set_reserve_enable = True`, constant house load 0.5 kW, PV 0; import 30.8p from now until a 16:00-18:00 window, export 34p in that window and 0p elsewhere; one charge window spanning now to 16:00 (the hold candidate) and the 16:00-18:00 export window; `metric_battery_cycle = 0`, `metric_min_improvement = 0`, `metric_min_improvement_export = 0`, PV10/PV90 weights 0, `best_soc_keep = 0`, losses `battery_loss = battery_loss_discharge = 0.97`, `inverter_loss = 0.97`.
  - Why it is marginal: holding saves roughly `34 x 0.97 - 30.8 ~ 2.2p` per kWh moved to the evening, while the band-hold penalty is roughly `30.8 x (1/0.97^4 - 1) ~ 4.0p` per kWh of house load held. The hold wins with the flag off and loses with it on.
  - Flag **off**: assert the chosen plan holds - the day charge window is kept with a limit in 81-96% (`calc_percent_limit(charge_limit_best[0], soc_max)`), i.e. a `HoldChrg` through the day.
  - Flag **on**: assert the day window is not held in the band - it is removed, or its limit is <= 80 or >= 97.
  - Both runs: assert the scenario's rates and load are identical (build the scenario in one helper called twice), so the flag is the only difference.
  - If the flag-off run does not choose the hold, adjust the export rate within the margin (keep `export x 0.97 - 30.8` positive and below the penalty) until it does; do not weaken either assertion.

- [ ] **Step 2: Run it**: `./run_all --test band_hold_penalty > $SCRATCH/band.txt 2>&1; grep -n "FAIL\|Error\|passed\|failed" $SCRATCH/band.txt`. Expected: PASS with Tasks 2-3 in place. Red check: with the penalty line in `prediction.py` (and the kernel) temporarily disabled, the flag-on assertion must FAIL. Do this by copying the file aside, not with `git stash`.

- [ ] **Step 3: Docs** paragraph(s) as above, British spelling.

- [ ] **Step 4: Full quick suite and pre-commit**
  `./run_all --quick > $SCRATCH/quick.txt 2>&1; grep -n "FAIL\|Error\|passed\|failed" $SCRATCH/quick.txt` then `./run_pre_commit` from the repo root (and `git add` new files first - pre-commit skips untracked files).
  Expected: all pass, including `debug_cases` goldens (no Tesla case should exist; if one does and moves, inspect the diff before accepting).

- [ ] **Step 5: Commit** (after `detect_changes({scope: "compare", base_ref: "main"})`): `test: optimiser rejects a marginal Powerwall band hold; docs (#6423, #6434)`
