# Car Cancel Export Rate Threshold Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** A `car_charging_cancel_export_rate` setting (p/kWh, default 0). Above 0, it only lets a car slot be cancelled when the export rate during it reaches the threshold, and it values the car's energy at the cheapest import rate, `max(rate_min_base, 0)`, rather than at 1.1 x peak.

**Architecture:**
- A new `PredBat.car_cancel_export_rate()` reads and clamps the setting.
- `car_cancel_slots()` (plan.py) drops slots whose export rate is below the threshold. The plan, the export gate (`car_cancel_keys`) and the published `cancelled_for_export` attribute already derive from this, so they stay in agreement.
- `build_car_cancel_table()` (car_cancel.py) uses `max(rate_min_base, 0)` as `penalty_rate` when the threshold is set. It is still one scalar, so the C++ kernel is unchanged.

**Tech Stack:** Python 3, the Predbat test harness (`coverage/run_all`), MkDocs docs.

**Spec:** `docs/superpowers/specs/2026-12-05-car-cancel-export-rate-design.md`

## Global Constraints

- The setting is `car_charging_cancel_export_rate`: `input_number`, min 0, max 100, step 0.5, unit `p/kWh`, default 0. It sits in `config.py` directly after `car_charging_cancel_for_export`, with `"enable": "num_cars"` and `"enable_condition": "num_cars > 0"`.
- A threshold of 0 (or anything at or below 0, for example set in apps.yaml) must behave exactly as main does today: no gate, `penalty_rate = rate_max_base * CAR_CANCEL_PENALTY_MARGIN`.
- `revert_rate` (a cancelled Intelligent dispatch going back to peak) and `floor_kw` are unchanged.
- No change to `prediction_kernel.cpp` and no `KERNEL_ABI_VERSION` bump.
- CLAUDE.md rules:
  - Run GitNexus `impact` (upstream) before editing a symbol. Run `gitnexus analyze --index_only` first, because the index is stale.
  - Docstrings on every new function.
  - British English, including in comments and docs.
  - Run tests from `coverage/` with output saved to a file.
  - Run `detect_changes` before each commit.

## Review Focus

- **A slot whose export rate is only partly above the threshold:** it passes the gate when any `PREDICT_STEP` in it reaches the threshold (export over any part cancels the whole slot today). Test: `test_export_rate_gate_partial_slot` (Task 1).
- **A negative value set in apps.yaml, bypassing the UI minimum:** clamped to 0, so it behaves as main does. Test: `test_export_rate_negative_is_zero` (Task 1).
- **A slot a charger is already holding off (forced), with a low export rate:** it stays forced. Test: `test_export_rate_gate_keeps_forced` (Task 1).
- **The published sensor:** a slot that fails the gate is never listed in `cancelled_for_export`, even with a target export over it. Test: `test_publish_export_rate_gate` (Task 1).
- **No export rate data for the slot's minutes:** with a threshold set, the missing rate is read as 0 and the slot is not cancellable. Test: `test_export_rate_gate_missing_rate` (Task 1).

---

### Task 1: Setting and export rate gate

**Files:**
- Modify: `apps/predbat/config.py` (after the `car_charging_cancel_for_export` item, about line 987)
- Modify: `apps/predbat/plan.py`: add `car_cancel_export_rate()` next to `car_cancel_enabled()` (about line 740), and change `car_cancel_slots()` (about lines 750–766)
- Test: `apps/predbat/tests/test_car_cancel.py`: new tests, plus registration in `run_car_cancel_tests()`

**Interfaces:**
- Produces:
  - `PredBat.car_cancel_export_rate(self) -> float`, which returns `max(float(self.get_arg("car_charging_cancel_export_rate", 0.0)), 0.0)`.
  - `PredBat.car_cancel_slots()` keeps its signature. When the threshold is above 0, it leaves out every non-forced slot for which `max(self.rate_export.get(m, 0) for m in range(slot.start, slot.end, PREDICT_STEP))` is below the threshold.
- Test helper: `_set_export_rate(my_predbat, value)`, which calls `my_predbat.expose_config("car_charging_cancel_export_rate", value, force=True)`, like `_set_switch`. Every new test saves and restores the setting with try/finally, as the existing tests do for the switch.

- [ ] **Step 1: Refresh the index and run impact analysis**

Run: `gitnexus analyze --index_only`, then `impact({target: "car_cancel_slots", direction: "upstream"})`.
Expected: the callers include `calculate_plan`'s cancel table build, `car_cancelled_for_export_windows`, and `car_cancel_keys`. Report the risk level to the user, and stop if it is HIGH or CRITICAL.

- [ ] **Step 2: Write the failing tests**

Each test sets up one Predbat-led car, following the `test_car_cancel_slots` pattern, and sets `my_predbat.rate_export` as a minute-to-rate dict.

```python
def test_export_rate_zero_unchanged(my_predbat):
    # Threshold 0, slot (120,150) with rate_export 5p over it: still cancellable (current behaviour)
    assert [(s.start, s.end) for s in my_predbat.car_cancel_slots()] == [(120, 150)]

def test_export_rate_gate(my_predbat):
    # Threshold 20: slot (120,150) at 25p kept, slot (180,210) at 15p dropped, slot (240,270) at exactly 20p kept
    assert [s.start for s in my_predbat.car_cancel_slots()] == [120, 240]

def test_export_rate_gate_partial_slot(my_predbat):
    # Threshold 20, slot (120,180): 10p for 120-149, 25p for 150-179 -> kept
    assert [s.start for s in my_predbat.car_cancel_slots()] == [120]

def test_export_rate_gate_keeps_forced(my_predbat):
    # Threshold 20, 5p export, car_force_hold_until covers slot (60,90): kept and forced
    slots = my_predbat.car_cancel_slots()
    assert [(s.start, s.forced) for s in slots] == [(60, True)]

def test_export_rate_gate_missing_rate(my_predbat):
    # Threshold 20, rate_export = {}: no slot cancellable
    assert my_predbat.car_cancel_slots() == []

def test_export_rate_negative_is_zero(my_predbat):
    # Threshold set to -1 via my_predbat.args (bypasses the UI min): car_cancel_export_rate() == 0.0 and the 5p slot stays cancellable
    assert my_predbat.car_cancel_export_rate() == 0.0

def test_publish_export_rate_gate(my_predbat):
    # _publish_scenario(export_over=(30, 60)) with rate_export 10p everywhere and threshold 20:
    # attributes["cancelled_for_export"] == [], both slots in "planned", car_cancelled_for_export == {}
    # Then threshold 5 (same scenario): slot A listed in cancelled_for_export, as in test_publish_cancelled_for_export
```

Register all seven in `run_car_cancel_tests()`, after `test_full_car_not_cancellable`, except `test_publish_export_rate_gate`, which goes after `test_publish_cancelled_for_export`.

Also add a gate test using `_gate_run`. With threshold 20 and `rate_export` at 10p over the slot, `allow_this_export_window(0)` returns the same as `test_gate_blocked_for_uncancellable`: the export window is blocked. Name it `test_gate_blocked_below_export_rate`.

- [ ] **Step 3: Run them to see them fail**

Run: `cd coverage && ./run_all --test car_cancel > /private/tmp/claude-501/-Users-treforsouthwell-predbat-batpred/b6a8df32-ef5b-4d98-b6bb-90846ce7cc0f/scratchpad/cc_t1.txt 2>&1; grep -n "Error\|assert\|passed" /private/tmp/claude-501/-Users-treforsouthwell-predbat-batpred/b6a8df32-ef5b-4d98-b6bb-90846ce7cc0f/scratchpad/cc_t1.txt`
Expected: FAIL with `AttributeError` on `car_cancel_export_rate`, or an assertion in `test_export_rate_gate`.

- [ ] **Step 4: Add the config item and the gate**

- Add the config item exactly as in Global Constraints, with `"friendly_name": "Export rate that allows a car slot to be cancelled"` and `"icon": "mdi:currency-gbp"`.
- In `car_cancel_slots()`, filter the result of `cancellable_slots(...)`. Keep `cancellable_slots()` in car_cancel.py free of rate data, so its unit tests are unchanged.
- Filtering after the `CAR_CANCEL_MAX_SLOTS` cap could leave fewer than 64 slots where more were eligible. Accept that, and say so in a comment: 64 future cancellable car slots does not happen in practice.

- [ ] **Step 5: Run the tests to see them pass**

Run: `cd coverage && ./run_all --test car_cancel --test config > /private/tmp/claude-501/-Users-treforsouthwell-predbat-batpred/b6a8df32-ef5b-4d98-b6bb-90846ce7cc0f/scratchpad/cc_t1.txt 2>&1; tail -5 /private/tmp/claude-501/-Users-treforsouthwell-predbat-batpred/b6a8df32-ef5b-4d98-b6bb-90846ce7cc0f/scratchpad/cc_t1.txt`
Expected: `car cancel tests passed` and no failures.

- [ ] **Step 6: Commit**

Run `detect_changes()`: only `car_cancel_slots`, `car_cancel_export_rate`, `CONFIG_ITEMS` and the test file should change.

```bash
git add apps/predbat/config.py apps/predbat/plan.py apps/predbat/tests/test_car_cancel.py
git commit -m "feat(car): only cancel a car slot when the export rate reaches car_charging_cancel_export_rate"
```

---

### Task 2: Buy-back priced at the cheapest import rate

> Revised 2026-12-05 after the first build: the penalty is `max(rate_min_base, 0)`, not the threshold (see the spec's "Rejected during build"). The tests assert penalty_rate == the cheapest rate (OFF_PEAK in the fixtures), and `test_penalty_negative_min_rate` asserts a negative rate_min_base gives 0.

**Files:**
- Modify: `apps/predbat/car_cancel.py`, in `build_car_cancel_table()` (about line 186) and the `CarCancelTable` docstring line for `penalty_rate`
- Test: `apps/predbat/tests/test_car_cancel.py` (engine and end-to-end tests)
- Test: `apps/predbat/tests/test_kernel_parity.py` (`apply_random_car_cancel`)

**Interfaces:**
- Consumes: `base.car_cancel_export_rate() -> float` (Task 1).
- Produces: `CarCancelTable.penalty_rate` is `max(rate_min_base, 0)` when `threshold > 0`, otherwise `rate_max_base * CAR_CANCEL_PENALTY_MARGIN`.
- `_plan(...)` in the tests gains a keyword argument, `export_rate_threshold=0.0`. It sets the setting through `expose_config` before `calculate_plan`.

- [ ] **Step 1: Run impact analysis**

Run: `impact({target: "build_car_cancel_table", direction: "upstream"})`. Report it, and stop on HIGH or CRITICAL.

- [ ] **Step 2: Write the failing tests**

```python
def test_penalty_threshold(my_predbat):
    # _engine_scenario, slot (1080,1110), threshold 20 and rate_export 25p over the slot:
    # table.penalty_rate == 20.0; metric_keep rise vs no car == CAR_KWH * 20.0 (as test_valuation_ready_time_not_free)

def test_penalty_threshold_zero(my_predbat):
    # Same with threshold 0: table.penalty_rate == PENALTY

def test_valuation_threshold_cancels():
    # _plan(20.0, export_rate_threshold=20.0): _exports_over_slot non-empty and cancelled_mask(...) == 1

def test_valuation_threshold_above_export():
    # _plan(20.0, export_rate_threshold=25.0): slots == [] and no export over the slot

def test_valuation_threshold_zero_still_loses():
    # _plan(20.0): slot cancellable but cancelled_mask(...) == 0 (33p buy-back beats a 20p export)
```

`test_valuation_threshold_cancels` is the user's own case (cancel at 20p+). If the plan does not cancel because the battery is worth more covering the 30p peak later, do not tune the scenario to force a pass. Stop and report the metric numbers: that is a design finding.

Register these after `test_valuation_ready_time_not_free` (the engine tests) and after `test_valuation_peak_slot_not_cancelled` (the plan tests).

In `apply_random_car_cancel` (test_kernel_parity.py), as the **last** draw before `car_slots_model = ...` (so the earlier draws in each scenario are not shifted), add the following. Restore it to 0 wherever the switch is reset after a scenario, if such a reset exists. Otherwise reset it alongside `set_car_cancel_switch(my_predbat, False)`.

```python
my_predbat.expose_config("car_charging_cancel_export_rate", rng.choice([0.0, 0.0, round(rng.uniform(5, 40), 1)]), force=True)
```

- [ ] **Step 3: Run them to see them fail**

Run: `cd coverage && ./run_all --test car_cancel > /private/tmp/claude-501/-Users-treforsouthwell-predbat-batpred/b6a8df32-ef5b-4d98-b6bb-90846ce7cc0f/scratchpad/cc_t2.txt 2>&1; grep -n "Error\|assert\|passed" /private/tmp/claude-501/-Users-treforsouthwell-predbat-batpred/b6a8df32-ef5b-4d98-b6bb-90846ce7cc0f/scratchpad/cc_t2.txt`
Expected: FAIL in `test_penalty_threshold` (`penalty_rate` is 33.0, not 20.0).

- [ ] **Step 4: Implement the penalty change in `build_car_cancel_table()`**

```python
threshold = base.car_cancel_export_rate()
penalty_rate = threshold if threshold > 0 else peak_rate * CAR_CANCEL_PENALTY_MARGIN
```

Leave `revert_rate`, which uses `peak_rate`, untouched. Update the module comment above `CAR_CANCEL_PENALTY_MARGIN` and the `penalty_rate` docstring line.

- [ ] **Step 5: Run the tests to see them pass**

Run: `cd coverage && ./run_all --test car_cancel --test kernel_parity > /private/tmp/claude-501/-Users-treforsouthwell-predbat-batpred/b6a8df32-ef5b-4d98-b6bb-90846ce7cc0f/scratchpad/cc_t2.txt 2>&1; tail -8 /private/tmp/claude-501/-Users-treforsouthwell-predbat-batpred/b6a8df32-ef5b-4d98-b6bb-90846ce7cc0f/scratchpad/cc_t2.txt`
Expected: both pass. Check `./run_all --list` for the parity test's exact name.

- [ ] **Step 6: Commit**

Run `detect_changes()`: expect `build_car_cancel_table` plus the tests.

```bash
git add apps/predbat/car_cancel.py apps/predbat/tests/test_car_cancel.py apps/predbat/tests/test_kernel_parity.py
git commit -m "feat(car): price a cancelled car slot's energy at car_charging_cancel_export_rate when set"
```

---

### Task 3: Documentation and full verification

**Files:**
- Modify: `docs/car-charging.md`, the "Cancelling a car slot for an export" section (about line 1105) and the settings list (about line 1324)
- Modify: `docs/customisation.md` (after line 369)
- Modify: `docs/components.md` (about line 1349, the "1.1 times the peak import rate" sentence)

- [ ] **Step 1: Write the docs**

In `car-charging.md`, add **input_number.predbat_car_charging_cancel_export_rate** to "What a cancellation costs" and to "Which slots can be cancelled". Cover every point in the spec's "The docs must explain" list:

- what 0 means;
- the worked example: 20p threshold, 7p slot, 13p per kWh, cancelling at about 20p;
- that it is not a guarantee, because the battery may be worth more later;
- why it cannot go below 0;
- the small-threshold option (for example 1p) and its warning that the car may miss charge it needs.

Add a one-line entry in `customisation.md` and in the car-charging settings list, each linking to the section. In `components.md`, change the 1.1 x peak sentence to "...at 1.1 times the peak import rate, or at **car_charging_cancel_export_rate** when that is set...".

- [ ] **Step 2: Run the checks and the quick suite**

Run: `./run_pre_commit > /private/tmp/claude-501/-Users-treforsouthwell-predbat-batpred/b6a8df32-ef5b-4d98-b6bb-90846ce7cc0f/scratchpad/cc_pre.txt 2>&1; tail -30 /private/tmp/claude-501/-Users-treforsouthwell-predbat-batpred/b6a8df32-ef5b-4d98-b6bb-90846ce7cc0f/scratchpad/cc_pre.txt`
Expected: every hook Passed or Skipped, and the quick suite passes. Add any word CSpell rejects to `.cspell/custom-dictionary-workspace.txt` and re-stage it.

- [ ] **Step 3: Commit**

Run `detect_changes({scope: "compare", base_ref: "main"})` and confirm only the symbols from Tasks 1 and 2 have changed.

```bash
git add docs/car-charging.md docs/customisation.md docs/components.md .cspell/custom-dictionary-workspace.txt
git commit -m "docs(car): car_charging_cancel_export_rate"
```
