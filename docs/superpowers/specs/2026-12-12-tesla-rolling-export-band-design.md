# Teslemetry: rolling 30-minute export band (GH#4887) - design

## Intent

Under signal-tariff control (`teslemetry_tbc_control`, the default) Predbat pushes the whole running export
window to the Powerwall as one flat 100p `ON_PEAK` band. On a long window Tesla's Time-Based Control is free
to cover the house first and export late, so part of the planned export never happens. A fleet audit
(45 Powerwall sites, 12 Nov - 12 Dec 2026) found this in 7 of 1,119 windows of 45 minutes or more, all long
evening windows, and in no window under 45 minutes. So the band Tesla sees should never be long: it covers
at most 30 minutes ahead and rolls forward while the committed window runs on.

## Goals

- The pushed export band ends at most 30 minutes ahead of now and always more than 10 minutes ahead (until
  it reaches the window end).
- Every band edge sits exactly on a 5-minute boundary.
- The band is worked out from the committed window and the clock alone. It needs no stored state, so a
  restart or a pod change during a rolling deploy gives the same band, and the existing write-on-change
  dedupe still decides when to push.

## Non-goals

- The charge band: it stays as it is (the whole window). Possibly later. A charge window is never in the
  tariff while an export runs: `execute.py` disables the charge window while the plan's export window is
  live, and otherwise commits it at most `set_window_minutes` (one plan interval) before it starts.
- The real-rate tariff path (`teslemetry_tbc_control: false`): unchanged.
- The planner and the committed window itself: unchanged. Only what goes into the signal tariff changes.

## Approaches

- **A. Calculate the band from the window start (chosen).** It needs no state. The band end steps forward
  20 minutes at a time, measured from the window start.
- **B. Store the band end and extend it from now** when 10 minutes remain. Rejected: it needs saved state
  that has to survive restarts and pod changes, and the band end depends on when each cycle happens to run,
  so two pods can disagree.

## Design

In `_export_window_active` (or a helper it calls), for a running window `(start, end)` at `minutes_now`:

```text
s = floor5(start)
e = floor5(end)
length  = (e - s) % 1440
elapsed = (minutes_now - s) % 1440
reach   = min(length, 30 + 20 * (elapsed // 20))
band    = (s, (s + reach) % 1440)
```

For a 17:00-20:00 window the band ends 17:30, then 17:50 from 17:20, 18:10 from 17:40, and so on, finally
20:00. The band start stays at the window start (already in the past, so it does not affect Tesla) and does
not cause a push. Midnight wrap and an end of exactly midnight go through `_window_intervals` as today.

Window edges are rounded down to 5 minutes as well. They are already 5-minute aligned unless a clock-skew
setting is in use, and rounding them keeps every edge exact.

The running-window test uses the rounded window, so the tariff and `evaluate_schedule_tbc`'s mode choice
(both go through `_signal_windows`) still agree. When `minutes_now` is in the last part of a window whose end
was rounded down, the band is withdrawn at the rounded end.

## Trade-off accepted

The tariff is pushed about every 20 minutes during an export: roughly 10 pushes for a 3-hour window instead
of 2, which uses more Teslemetry command credits. A window of 30 minutes or less is unchanged (one push in,
one out).

The 5-8 minute delay before discharge that the fleet audit saw at the start of export windows is sensor
lag. Tesla acts on a tariff push in under a minute, and an extension reaches a battery that is already
exporting, so the extra pushes are not expected to cost export time.

## Left to the builder

- Unit tests in `tests/test_teslemetry.py`: the lookahead steps, the cap at the window end, midnight wrap,
  clock-skewed (non-5-minute) edges, and that the tariff body is unchanged between steps, so it is not pushed
  again.
- Update the docstrings that say the whole window is pushed once it starts (`_export_window_active`,
  `sync_tariff`, `evaluate_schedule_tbc`).
- Docs: `docs/inverter-setup.md` (Teslemetry section, "100p over the export window once it has started") and
  the `tbc_control` row in `docs/components.md`, if it needs it.
