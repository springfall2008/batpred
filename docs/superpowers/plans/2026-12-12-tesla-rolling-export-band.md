# Teslemetry rolling 30-minute export band Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Under signal-tariff control, push only the next 10-30 minutes of a running export window as the `ON_PEAK` band, rolling forward 20 minutes at a time, so Tesla never sees a long flat band it can put off until the end (GH#4887).

**Architecture:** A new stateless helper `TeslemetryAPI._export_band(window, minutes_now)` replaces `_export_window_active` and works out the band from the committed window and the clock alone. `_signal_windows` feeds it to both the tariff and `evaluate_schedule_tbc`, whose export branch switches to keying off the band so the mode and the tariff still agree when clock skew puts window edges off 5-minute boundaries.

**Tech Stack:** Python, batpred test harness (`coverage/run_all`).

**Spec:** `docs/superpowers/specs/2026-12-12-tesla-rolling-export-band-design.md`

## Global Constraints

- Export only, signal-tariff path (`tbc_control` on) only. The charge band, the real-rate path (`build_tariff`) and the planner are unchanged.
- Band end = `min(window end, start + 30 + 20 * (elapsed // 20))`, with both window edges rounded down to 5 minutes and `elapsed` measured from the rounded start.
- Every band edge is on an exact 5-minute boundary.
- No stored state: the band is a function of the committed window and `minutes_now` only.
- Line length 256, docstrings on every function, British English, `lower_case_with_underscores`.

## Review Focus

1. **Clock-skewed window (e.g. 18:12-18:33):** edges snap to 18:10-18:30, the band is pushed only from 18:12 (the real start), and in 18:30-18:32 there is no band and the mode is not `autonomous`. Tests in Task 1 (band) and Task 2 (mode).
2. **Band rolling across midnight (23:40-01:00):** an interim band end past midnight renders as two intervals and wraps correctly. Task 1 test.
3. **Planner extends a running window's end:** the band keeps stepping from the same start, with no reset to 30 minutes. Task 1 test.
4. **Restart or pod change mid-window:** a fresh instance at the same minute builds a byte-identical tariff, so the dedupe does not push again. Task 1 test.
5. **Window too short after rounding (18:11-18:14):** no band at all, rather than a zero-length or negative interval. Task 1 test.

---

### Task 0: Branch

- [ ] **Step 1:** `git checkout -b fix/tesla-rolling-export-band` from `main`, then `git add docs/superpowers/specs/2026-12-12-tesla-rolling-export-band-design.md docs/superpowers/plans/2026-12-12-tesla-rolling-export-band.md` and commit `docs: design and plan for Tesla rolling export band (#4887)`. Commit only these two files. The working tree has unrelated changes (AGENTS.md, CLAUDE.md, .claude/skills, giv-cloud-server) that must stay out.

### Task 1: Rolling export band in the signal tariff

**Files:**
- Modify: `apps/predbat/teslemetry.py`: constants near `SIGNAL_BUY_PRICES` (~line 140); replace `_export_window_active` (~1877); `_signal_windows` (~1896); `sync_tariff` docstring (~2052)
- Modify: `docs/inverter-setup.md:3053` ("100p over the export window once it has started")
- Test: `apps/predbat/tests/test_teslemetry.py` (replace `test_teslemetry_export_window_active_bounds_and_wrap` ~1795 and its call in `test_teslemetry()` ~4068)

**Interfaces:**
- Produces: `TeslemetryAPI._export_band(window: tuple[int, int] | None, minutes_now: int) -> tuple[int, int] | None` (staticmethod). Module constants `EXPORT_BAND_LOOKAHEAD_MINUTES = 30`, `EXPORT_BAND_STEP_MINUTES = 20`, `BAND_ALIGN_MINUTES = 5`. `_signal_windows(minutes_now)` keeps its signature and returns `(charge_window, export_band)`.

- [ ] **Step 1: Impact check.** Run `node .gitnexus/run.cjs impact "_export_window_active" --direction upstream --repo .` and the same for `_signal_windows`. Expected callers: `_signal_windows`, `sync_tariff`, `evaluate_schedule_tbc` and tests only. Report anything else before editing.

- [ ] **Step 2: Write the failing tests** in `test_teslemetry.py`, replacing `test_teslemetry_export_window_active_bounds_and_wrap`, and register each in `test_teslemetry()`:

```python
def test_teslemetry_export_band_rolls_30_minutes_ahead():
    band = TeslemetryAPI._export_band
    w = (16 * 60, 19 * 60)
    assert band(w, 15 * 60 + 59) is None
    assert band(w, 16 * 60) == (960, 990)
    assert band(w, 16 * 60 + 19) == (960, 990)
    assert band(w, 16 * 60 + 20) == (960, 1010)
    assert band(w, 18 * 60 + 40) == (960, 1140)
    assert band(w, 18 * 60 + 59) == (960, 1140)
    assert band(w, 19 * 60) is None
    assert band(None, 0) is None

def test_teslemetry_export_band_short_window_is_whole_window():
    w = (18 * 60 + 10, 18 * 60 + 30)
    assert TeslemetryAPI._export_band(w, 18 * 60 + 10) == w
    assert TeslemetryAPI._export_band(w, 18 * 60 + 29) == w
    assert TeslemetryAPI._export_band(w, 18 * 60 + 9) is None

def test_teslemetry_export_band_wraps_midnight():
    band = TeslemetryAPI._export_band
    w = (23 * 60 + 40, 60)  # 23:40-01:00
    assert band(w, 23 * 60 + 40) == (1420, 10)
    assert band(w, 0) == (1420, 30)
    assert band(w, 50) == (1420, 60)
    assert band(w, 60) is None
    assert band((23 * 60, 0), 23 * 60 + 59) == (1380, 0)  # runs to midnight
    assert band((23 * 60, 0), 0) is None

def test_teslemetry_export_band_snaps_skewed_edges():
    band = TeslemetryAPI._export_band
    w = (18 * 60 + 12, 18 * 60 + 33)
    assert band(w, 18 * 60 + 11) is None          # before the real start
    assert band(w, 18 * 60 + 12) == (1090, 1110)  # 18:10-18:30
    assert band(w, 18 * 60 + 30) is None          # rounded end reached
    assert band(w, 18 * 60 + 32) is None
    assert band((18 * 60 + 11, 18 * 60 + 14), 18 * 60 + 12) is None  # nothing left after rounding

def test_teslemetry_export_band_follows_an_extended_window():
    band = TeslemetryAPI._export_band
    assert band((960, 1020), 16 * 60 + 45) == (960, 1020)
    assert band((960, 1080), 16 * 60 + 45) == (960, 1030)
```

Also add `test_teslemetry_tbc_export_band_pushes_once_per_step`. Use `MockTeslemetryAPI`, `_rate_base`, `tbc_control = True`, a discharge window 16:00-19:00 (enable 1, charge disabled), and `set_tariff` captured with `_record_tariff`. Call `sync_tariff()` for every minute from 15:55 to 19:05 and collect `json.dumps(tariff, sort_keys=True)`. Assert:
- the minutes 16:00-18:59 yield exactly 9 distinct bodies;
- the body at 16:19 equals the one at 16:00;
- a fresh `MockTeslemetryAPI` set up the same way at 17:25 builds a body identical to the first instance's at 17:25 (restart);
- `_signal_tier_at(..., 0, 17*60+29, sell=True) == "ON_PEAK"` and `_signal_tier_at(..., 0, 17*60+30, sell=True) == "PARTIAL_PEAK"` at 17:25 (band 16:00-17:30).

- [ ] **Step 3: Run and see them fail.** From `coverage/`: `./run_all --test teslemetry > <scratchpad>/t1.txt 2>&1`, then grep the file. Expected: failure on the missing `_export_band`.

- [ ] **Step 4: Implement `_export_band`** in place of `_export_window_active` (delete the old method). Running check on the raw window (same modulo test as today), then:

```text
s = start - start % 5 ; e = end - end % 5
length = (e - s) % 1440 ; elapsed = (minutes_now - s) % 1440
if not running or elapsed >= length: None
reach = min(length, 30 + 20 * (elapsed // 20))
return (s, (s + reach) % 1440)
```

Write the docstring around the old GH#5960 reasoning (band only once the window starts) plus GH#4887 (never a long flat band; 10-30 minutes ahead, stepping every 20). Point `_signal_windows` at it. Update the `sync_tariff` docstring: a push per 20-minute step instead of "up to two extra pushes per export window".

- [ ] **Step 5: Run the tests and check they pass.** `./run_all --test teslemetry --test teslemetry_sim > <scratchpad>/t1.txt 2>&1`. Expected: all pass, including the existing `test_teslemetry_tbc_holds_back_the_export_band_until_the_start` and `test_teslemetry_tbc_mode_matches_the_pushed_tariff` unchanged.

- [ ] **Step 6: Docs.** In `docs/inverter-setup.md:3053`, change "100p over the export window once it has started" to say the 100p band covers the export window once it has started, at most 30 minutes ahead, and is extended 20 minutes at a time while the window runs, so Tesla cannot leave the export until the end of a long window.

- [ ] **Step 7: Commit.** `feat(teslemetry): roll the export band 30 minutes ahead under signal-tariff control (#4887)`

### Task 2: Mode follows the band on skewed windows

**Files:**
- Modify: `apps/predbat/teslemetry.py` `evaluate_schedule_tbc` (~1091-1135)
- Test: `apps/predbat/tests/test_teslemetry.py` (`test_teslemetry_tbc_mode_matches_the_pushed_tariff` ~1320, plus one new test)

**Interfaces:**
- Consumes: `_signal_windows(minutes_now) -> (charge_window, export_band)` from Task 1.

- [ ] **Step 1: Write the failing tests.**
  - Add `(None, {"start_time": "18:12:00", "end_time": "18:33:00", "soc": 13, "enable": 1})` to the `schedules` list in `test_teslemetry_tbc_mode_matches_the_pushed_tariff`.
  - Add `test_teslemetry_tbc_export_tail_after_a_rounded_end_is_idle`: `_tbc_api(discharge={"start_time": "18:12:00", "end_time": "18:33:00", "soc": 13, "enable": 1}, reserve=4)`. At `evaluate_schedule_tbc(18*60+31, 60)` assert `mode == "self_consumption"` and `export_rule == "pv_only"`. At `18*60+20` assert `mode == "autonomous"` and `export_rule == "battery_ok"`.

- [ ] **Step 2: Run and see them fail.** Same command as Task 1. Expected: the mode-matches assertion fails at minute 1110-1112 (autonomous with a flat tariff).

- [ ] **Step 3: Implement.** In `evaluate_schedule_tbc`, call `_signal_windows(minutes_now)` once at the top. Replace the export branch's `self.in_window(minutes_now, discharge)` with "the export band is not None", and reuse the same tuple in the idle branch. The charge branch and its precedence are unchanged. Update the docstring: the export state follows the pushed band, so the mode and the tariff agree even on the minutes that rounding takes off a skewed window.

- [ ] **Step 4: Run the tests and check they pass.** `./run_all --test teslemetry --test teslemetry_sim > <scratchpad>/t2.txt 2>&1`. Expected: all pass.

- [ ] **Step 5: Full check.** `node .gitnexus/run.cjs detect-changes --scope all --repo .` (not partial or truncated). Then `./run_pre_commit` from the repo root, saving output to a file. Expected: all hooks pass (`git add` new files first; pre-commit skips untracked files).

- [ ] **Step 6: Commit.** `fix(teslemetry): export mode follows the rolling band so mode and tariff agree on skewed windows (#4887)`
