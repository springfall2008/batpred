# Demand (Eco) Mode Control Failures Implementation Plan

> **Superseded in part.** This is the plan the first implementation followed; the shipped code differs from it, and the
> [spec](../specs/2026-12-12-demand-control-failures-design.md) and the code are the contract. Review replaced the
> directional verdicts (wrong way, too small, too big, `DEMAND_NOISE_W`, `DEMAND_BIG_*`) with a single idle check on gross
> fleet activity; `export_headroom=False` skips only the export-limit cap, not the hybrid AC headroom cap; and the
> `DEMAND_*` thresholds were tuned against fleet data, with windows left unjudged for unchanged readings, load above
> the fleet's discharge capability and load reading zero while PV generates.

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Report a control failure when, over a 15-minute window in Demand mode, the whole site's battery goes the wrong way, delivers much less than load - PV, or moves much more than it.

**Architecture:** `control_monitor.py` gains a site-wide Demand tracker beside the per-inverter slot tracking: pure functions for the per-reading expectation and the window verdict, and `ControlMonitor` methods that integrate readings into back-to-back 15-minute windows and raise one event per Demand period into the existing `events` list. `execute.py` decides when the site is in plain Demand (at the end of `execute_plan()`) and feeds summed site readings plus the fleet's charge/discharge capability on every inverter poll (`observe_control_failures()`).

**Tech Stack:** Python 3, Predbat's own test runner (`coverage/run_all`).

**Spec:** `docs/superpowers/specs/2026-12-12-demand-control-failures-design.md`

## Global Constraints

- Battery power convention: positive = discharging, negative = charging. `expected = load - pv` uses the same convention.
- Every threshold is a named module constant in `control_monitor.py`, commented as a placeholder pending fleet data.
- `control_monitor.py` keeps no engine imports.
- 100% docstring coverage, British English, line length 256 (Black) / 250 (Flake8); run `./run_pre_commit` before the final commit.
- Report only: nothing here writes to an inverter.
- Before editing `expected_battery_rates`, `record_control_expectations`, `observe_control_failures` or `execute_plan`, run GitNexus `impact` on the symbol (upstream) and report the blast radius; run `detect_changes` before each commit (CLAUDE.md).

Constants (placeholders) to add to `control_monitor.py`:

```python
MODE_DEMAND = "Demand"
SITE = "site"                     # the inverter field of a Demand event
DEMAND_WINDOW_S = 900             # 15-minute integration window
DEMAND_MIN_READINGS = 8           # a window with fewer readings is not judged
DEMAND_FLOOR_W = 300              # |E| below this is not judged, except by the too-big rule
DEMAND_NOISE_W = 100              # |M| below this has no direction
DEMAND_SMALL_FRACTION = 0.25      # same direction but |M| < this x |E| is too small
DEMAND_BIG_MARGIN_W = 1000        # too big needs |M - E| >= this ...
DEMAND_BIG_MULTIPLE = 2.0         # ... and |M| > this x |E|
DEMAND_RESERVE_MARGIN_PERCENT = 2 # within this of the reserve an inverter is expected not to discharge
DEMAND_FULL_PERCENT = 98          # at or above this an inverter is expected not to charge
```

Verdict strings: `DEMAND_PASS = "pass"`, `DEMAND_UNJUDGED = "unjudged"`, `DEMAND_WRONG_WAY = "wrong way"`, `DEMAND_TOO_SMALL = "too small"`, `DEMAND_TOO_BIG = "too big"`.

## Review Focus

- A Demand period that started before a restart and is still failing after it: the restored event must be extended, not counted again (test in Task 1: `test_demand_restart_extends_restored_event`).
- Strong solar with the battery full: expected charge is capped to 0 by the caller, so a site exporting surplus must stay silent (Task 2: `test_demand_capability_full_and_reserve`).
- A missing or invalid battery reading on any inverter mid-window: the reading is skipped, not integrated as 0 W (Task 2: `test_demand_observe_skips_invalid_battery`).
- Polling gaps longer than `MAX_GAP_S` (HA restart, cloud outage): the open window is discarded rather than judged on partial data (Task 1: `test_demand_gap_discards_window`).
- Read-only or calibration starting between plan runs: Demand judgement stops at the next poll, as the slot modes do (Task 2: `test_demand_cleared_by_read_only`).

---

### Task 1: Demand window judging in the monitor

**Files:**
- Modify: `apps/predbat/control_monitor.py`
- Test: `apps/predbat/tests/test_control_monitor.py` (add tests and register each in `run_control_monitor_tests`)

**Interfaces:**
- Produces:
  - `demand_expected_w(load_w: float, pv_w: float, charge_capability_w: float, discharge_capability_w: float) -> float` - `load - pv` clamped to `[-charge_capability_w, discharge_capability_w]`.
  - `judge_demand_window(expected_w: float, measured_w: float) -> str` - one of the verdict strings.
  - `ControlMonitor.set_demand(now: float, grace_s: float = GRACE_S) -> None` - start a Demand period if none is active; a no-op while one is.
  - `ControlMonitor.clear_demand() -> None` - drop the active period and its open window; events kept.
  - `ControlMonitor.observe_demand(load_w, pv_w, battery_w, charge_capability_w, discharge_capability_w, now) -> dict | None` - returns `None` until a window closes, then `{"window_start", "window_end", "expected_w", "measured_w", "readings", "verdict", "event"}` where `event` is the newly created event dict or `None`.
  - `ControlMonitor.demand` - `None` or the active period's state dict (execute.py tests only check `is None`).
  - `clear_expectation(None)` also clears Demand; `clear_expectation(inverter_id)` does not.

Verdict rules, in this order:
1. `|E| >= DEMAND_FLOOR_W`, `|M| >= DEMAND_NOISE_W` and sign(M) != sign(E) -> wrong way (net charging when it should be net discharging, or the reverse).
2. `|M - E| >= DEMAND_BIG_MARGIN_W and |M| > DEMAND_BIG_MULTIPLE * |E|` -> too big (judged whatever `|E|` is).
3. `|E| < DEMAND_FLOOR_W` -> unjudged.
4. `|M| < DEMAND_SMALL_FRACTION * |E|` -> too small.
5. otherwise pass.

Windowing: readings closer than `MIN_GAP_S` to the last are ignored; readings before `entered_at + grace_s` are ignored; the first counted reading opens a window. Integrate with the trapezoid rule over each gap; a gap over `MAX_GAP_S` discards the window and opens a new one at that reading. A window closes on the first reading with `now - window_start >= DEMAND_WINDOW_S`; averages are integral / elapsed; fewer than `DEMAND_MIN_READINGS` readings -> verdict unjudged. The closing reading also opens the next window.

Event on a failed window: if an event with `inverter == SITE`, `mode == MODE_DEMAND` and `slot_end >= window_start - DEMAND_WINDOW_S` exists (this period's, or one restored across a restart), extend its `slot_end` to `window_end` and add the window's minutes to `failed_minutes`, return `event: None`. Otherwise append `{"inverter": SITE, "mode": MODE_DEMAND, "slot_start": period start, "slot_end": window_end, "at": now, "requested_w": E, "measured_w": M, "failed_minutes": window minutes}`, increment `total`, return it. `failing(now)` is also true while a Demand period is active and its last judged window failed.

`is_valid_event` accepts `inverter == SITE` only together with `mode == MODE_DEMAND`; integer inverters keep the existing rules. `format_failure` for Demand: `Warn: Control failure: site Demand HH:MM-HH:MM - <power_text> vs <E>W expected (load - PV)`, where the power text is the existing charging/discharging/idle wording and E prints as e.g. `1800W discharge` or `1500W charge`.

- [ ] **Step 1: Write the failing tests**

Helper `demand_monitor()` = `ControlMonitor()` with `set_demand(T0)`; helper `feed_demand(monitor, offsets, load, pv, battery, charge_cap=3000, discharge_cap=3000)` returns the list of non-None results.

```python
def test_demand_expected_w():
    assert demand_expected_w(2000, 500, 3000, 3000) == 1500
    assert demand_expected_w(500, 4000, 2500, 3000) == -2500
    assert demand_expected_w(9000, 0, 3000, 2600) == 2600
    assert demand_expected_w(2000, 0, 3000, 0) == 0

def test_judge_demand_window():
    assert judge_demand_window(1500, 1400) == DEMAND_PASS
    assert judge_demand_window(1500, -400) == DEMAND_WRONG_WAY
    assert judge_demand_window(-1500, 600) == DEMAND_WRONG_WAY
    assert judge_demand_window(1500, -50) == DEMAND_TOO_SMALL   # under the noise floor: no direction, just small
    assert judge_demand_window(1500, 200) == DEMAND_TOO_SMALL
    assert judge_demand_window(200, 0) == DEMAND_UNJUDGED
    assert judge_demand_window(0, -3000) == DEMAND_TOO_BIG     # force charge while idle expected
    assert judge_demand_window(1500, 3500) == DEMAND_TOO_BIG   # force export
    assert judge_demand_window(1500, 2500) == DEMAND_PASS      # bigger, but under the margin
    assert judge_demand_window(1500, -4000) == DEMAND_WRONG_WAY  # wrong way wins over too big
```

Window tests (offsets in seconds from T0, readings every 60 s from `GRACE_S`):
- `test_demand_nothing_during_grace` - readings only before `GRACE_S` return nothing and `events == []`.
- `test_demand_window_passes` - load 2000, pv 0, battery 1900 for 16 readings: exactly one result, verdict pass, `expected_w == 2000`, no event, `total == 0`.
- `test_demand_window_fails_once_per_period` - battery 0 for two windows: first result's verdict too small with an event (`inverter == SITE`, `mode == MODE_DEMAND`, `slot_start == T0`); second result's event is None, the single event's `failed_minutes` is about 30, `total == 1`.
- `test_demand_wrong_way` - load 2000, pv 0, battery -1000: verdict wrong way.
- `test_demand_too_few_readings` - with `control_monitor.DEMAND_MIN_READINGS` temporarily set to 20 (restored in `finally`), a full window of 60 s readings: verdict unjudged, no event.
- `test_demand_gap_discards_window` - 10 readings, then a 300 s gap, then readings: no result until 15 minutes after the reading that followed the gap.
- `test_demand_clear` - `clear_expectation(None)` sets `demand` to None and later `observe_demand` returns None; `clear_expectation(0)` leaves it.
- `test_demand_restart_extends_restored_event` - restore a Demand event with `slot_end == T0`, `set_demand(T0 + 60)`, fail one window: no new event, `total` unchanged, restored event's `slot_end` advanced.
- `test_demand_failing` - `failing()` is True after a failed window while Demand is active, False after a passing window and after `clear_demand()`.
- `test_demand_event_valid_and_formatted` - `is_valid_event` accepts the Demand event, rejects `{"inverter": SITE, "mode": MODE_CHARGING, ...}`; `format_failure` output starts with `Warn: Control failure: site Demand` and contains `expected (load - PV)`.

- [ ] **Step 2: Run them to see them fail**

Run: `cd coverage && ./run_all --test control_monitor > /tmp/cm.log 2>&1; grep -n "ERROR\|ImportError\|Traceback" /tmp/cm.log | head`
Expected: ImportError for `demand_expected_w`.

- [ ] **Step 3: Implement the constants, functions and methods above in `control_monitor.py`**, and update the module docstring's first paragraph to mention Demand.

- [ ] **Step 4: Run the tests to see them pass**

Run: `cd coverage && ./run_all --test control_monitor > /tmp/cm.log 2>&1; tail -5 /tmp/cm.log; grep -c "ERROR" /tmp/cm.log`
Expected: pass, 0 errors.

- [ ] **Step 5: Commit** - `feat(control_monitor): judge Demand mode over 15-minute site windows`

---

### Task 2: Wire Demand into execute

**Files:**
- Modify: `apps/predbat/execute.py` (`expected_battery_rates`, `record_control_expectations`, `observe_control_failures`, the `record_control_expectations` call in `execute_plan`)
- Test: `apps/predbat/tests/test_execute.py` (add tests and register them in the list near line 6481)

**Interfaces:**
- Consumes: Task 1's `set_demand`, `clear_demand`, `observe_demand`, `demand`, constants `DEMAND_RESERVE_MARGIN_PERCENT`, `DEMAND_FULL_PERCENT`, `GRACE_S`.
- Produces:
  - `expected_battery_rates(self, inverter, export_headroom=True)` - `export_headroom=False` skips the export-limit cap on discharge (it applies only to forced export); the hybrid AC headroom cap left after PV still applies. Default keeps today's behaviour.
  - `demand_battery_capability(self) -> tuple[int, int]` - summed `(charge_w, discharge_w)` over inverters from `expected_battery_rates(inverter, export_headroom=False)`, an inverter contributing 0 charge when `soc_percent >= DEMAND_FULL_PERCENT` and 0 discharge when `soc_percent <= reserve_percent + DEMAND_RESERVE_MARGIN_PERCENT`; a None rate contributes 0.
  - `record_control_expectations(self, status_per_inverter, monitor_slots, now=None, demand=False)` - after the existing per-inverter handling, `demand` True -> `monitor.set_demand(now, grace_s=<largest grace of any inverter, computed as for the slot modes>)`, otherwise `monitor.clear_demand()`. The read-only/calibration early return already clears everything.

In `execute_plan`, pass:

```python
demand = (
    not status_per_inverter
    and status == RUN_STATE_DEMAND
    and not soc_only_charging
    and not (status_hold_car or status_hold_iboost or status_freeze_export)
    and (self.set_charge_window or self.set_export_window)
    and not any(entry.get("pause_charge") or entry.get("pause_discharge") for entry in intent.values())
)
```

In `observe_control_failures`: the early return becomes `if monitor is None or (not monitor.tracking and monitor.demand is None) or not self.inverters`. After the per-inverter loop, when `monitor.demand is not None` and every inverter's `battery_power_valid` is true, call `observe_demand(self.load_power, self.pv_power, self.battery_power, *self.demand_battery_capability(), now)`. When a result comes back, log `"Control monitor: Demand window {start}-{end} expected {E}W measured {M}W over {n} readings - {verdict}"` (local-time HH:MM, ints), and log `format_failure(event, self.local_tz)` when it carries an event.

- [ ] **Step 1: Write the failing tests**

- `test_expected_battery_rates_no_export_headroom` - with the setup of `test_expected_battery_rates` (hybrid, inverter limit and export limit set, PV high), `expected_battery_rates(inv, export_headroom=False)[1]` equals the curve-capped written rate while the default call is still headroom-capped.
- `test_demand_capability_full_and_reserve` - two inverters, rates 3000/3000: both mid-SoC -> `(6000, 6000)`; inverter 0 at 99% -> charge 3000; inverter 1 at reserve + 1% -> discharge 3000.
- `test_demand_expectation_set_and_cleared` - `record_control_expectations({}, {}, now=T, demand=True)` leaves `control_monitor.demand` not None; a second call with `demand=False` clears it; with `set_read_only` True and `demand=True` it stays None.
- `test_demand_cleared_by_read_only` - Demand set, then `set_read_only = True` and `observe_control_failures(now)` -> `demand is None`.
- `test_demand_observe_skips_invalid_battery` - Demand set past grace, one inverter's `battery_power_valid = False`: 20 polls produce no window result (patch `observe_demand` to count calls: 0).
- `test_demand_observe_logs_window` - Demand set, site load 2000 / pv 0 / battery 0 for 16 polls 60 s apart past grace: one `Warn: Control failure: site Demand` log line and one `Control monitor: Demand window` line; `control_monitor.total == 1`.
- `test_execute_plan_demand_flag` - run the existing plain-Demand execute scenario used elsewhere in `test_execute.py` (no charge/export windows active) and assert `control_monitor.demand is not None`; with a charge window active assert it is None.

- [ ] **Step 2: Run them to see them fail**

Run: `cd coverage && ./run_all --test execute > /tmp/ex.log 2>&1; grep -n "ERROR" /tmp/ex.log | head`
Expected: failures in the new tests (TypeError on `export_headroom` / `demand`).

- [ ] **Step 3: Implement** the signatures above.

- [ ] **Step 4: Run the tests to see them pass**

Run: `cd coverage && ./run_all --test execute --test control_monitor > /tmp/ex.log 2>&1; tail -5 /tmp/ex.log; grep -c "ERROR" /tmp/ex.log`
Expected: pass, 0 errors.

- [ ] **Step 5: Commit** - `feat(execute): judge Demand mode as a site-wide control failure`

---

### Task 3: Docs and full verification

**Files:**
- Modify: `docs/output-data.md` (Control failure data section), `docs/web-interface.md:85`

- [ ] **Step 1: Document Demand** - add a paragraph to Control failure data: in Demand, Predbat integrates load - PV (capped at what the batteries can deliver, zero near reserve and near full) against measured battery power for the whole site over 15-minute windows, after the 5-minute grace; a window fails when the net battery flow is the wrong way, under 25% of expected, or more than double expected by over 1 kW; each Demand period counts once and shows inverter `site`; every judged window is logged; not judged during Hold for car, Hold for iBoost, Demand freeze export, timed pause, Monitor mode, read-only or calibration; thresholds are provisional. Note the common cause: another app or VPP holding the battery. Update `web-interface.md:85` to say "charge, export, freeze and Demand".

- [ ] **Step 2: Pre-commit**

Run: `./run_pre_commit > /tmp/pc.log 2>&1; tail -30 /tmp/pc.log`
Expected: all hooks pass (add unknown words to `.cspell/custom-dictionary-workspace.txt` if needed and re-run).

- [ ] **Step 3: Quick suite**

Run: `cd coverage && ./run_all --quick > /tmp/quick.log 2>&1; tail -15 /tmp/quick.log; grep -n "ERROR\|FAILED" /tmp/quick.log | head`
Expected: all pass.

- [ ] **Step 4: `detect_changes({scope: "compare", base_ref: "main"})`** - only control_monitor, execute and the docs are affected.

- [ ] **Step 5: Commit** - `docs: Demand mode control failures`
