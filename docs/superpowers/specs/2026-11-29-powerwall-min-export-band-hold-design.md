# Powerwall: minimum export length and band-hold losses (#6434, #6423)

## Intent

Stop the planner relying on two things a Tesla Powerwall cannot do:

1. **#6434** - export windows shorter than the device's reaction time. Under TBC the export band reaches the
   device only once the window starts, and the Powerwall takes a couple of minutes to act, so a 5-minute export
   is mostly or entirely lost while the plan credits all of it.
2. **#6423** - holds between 81% and 96%. Since firmware 25.18.4 the device honours no reserve in 81-99, so
   `teslemetry._settable_reserve()` runs such a hold as a sawtooth: reserve 80 (the battery covers the house),
   then a grid top-up with a 100 reserve once the SoC is 3% below the hold. The prediction models the hold as
   flat, so it never sees the round-trip loss of each top-up, and a marginal hold can look profitable.

## Goals / non-goals

- Goal: the optimiser stops choosing short exports and loss-making band holds on a Powerwall.
- Goal: behaviour on every other inverter is unchanged.
- Non-goal: making the predicted cost column match the bill for a band hold (the penalty is steering only).
- Non-goal: the Limit column still showing e.g. 93% for a band hold - a display question, left for later.
- Non-goal: a user-facing apps.yaml override for the minimum export length.

## Approaches considered

For #1 the only real option was a minimum export length that the optimiser respects; subtracting a reaction time
from each window would also shorten the window sent to the device (see the #6434 triage).

For #2:

- **A. Flat hold plus a loss penalty in `metric_keep` (chosen).** No new state in the prediction; steers the
  optimiser at the current import rate; leaves `cost` untouched so the plan's figures do not move.
- B. Simulate the sawtooth (3% drift, then grid top-up). Most faithful, but needs hysteresis state carried
  through `prediction.py` and the C++ kernel, for almost the same cost result.
- C. A fixed pence/kWh penalty setting. Cheap, but needs tuning and ignores the import rate, which is what
  makes a day-rate hold uneconomic.
- (Capping hold targets at 80% was ruled out: in the model a hold is a charge window whose target is reached,
  so a cap would also stop ordinary charges to 81-96%.)

## Design

### 1. Minimum export window length

- New `INVERTER_DEF` field `min_export_minutes`, read with `.get(..., 5)` into `inverter.inv_min_export_minutes`
  in `inverter.py`. TESLA sets 10. Add it to `TESLA_CAPABILITIES` in `teslemetry.py` too, so the discovery
  record still rebuilds the row.
- Fleet value: the largest across inverters, held as a scalar on the base (e.g. `self.min_export_minutes`),
  rounded up to a multiple of 5.
- `plan.py` export window search (`loop_start = window["end"] - 5`, currently ~line 3483): start at
  `window["end"] - min_export_minutes`, so no option shorter than the minimum is tried. A window whose whole
  length is below the minimum gets no enabled export option (it stays disabled / off).
- High-rate export scanning in `fetch.py` and the `high_rate_export_*` sensors are unchanged.

### 2. Band-hold loss penalty

- New fleet scalar for the prediction: hold band applies when any inverter has `inv_reserve_full_only_above_80`
  (call: "any", since the penalty only discourages; mixed Tesla + other fleets are rare). Passed into
  `Prediction` like the other scalars, and into the C++ kernel.
- In the prediction loop, when a charge window is active, `set_reserve_enable` is on and the battery is being
  held at `reserve_expected = charge_limit_n` (soc >= limit), and the hold percent is above 80 and below
  `SIGNAL_HOLD_ROUND_UP_PERCENT` (97): take the energy the hold stops the battery supplying to the house this
  step (the part of `battery_draw` clamped off by `reserve_expected`), and add
  `blocked_kwh * (1 / round_trip - 1) * import_rate` to `metric_keep`, where `round_trip` is the
  grid-to-battery-to-house round-trip efficiency built from the loss factors the model already applies when
  charging and discharging (battery and inverter).
- Why: the model has the hold's house load imported directly (1 kWh). The device serves it from the battery
  and re-imports it on a top-up, which costs `1 / round_trip` kWh. The extra `1 / round_trip - 1` per kWh is
  the unmodelled cost, so the penalty scales with the house load (net of PV) during the hold. At ~90%
  round trip and a 30.8p day rate that is ~3.4p per kWh of house load. The 3% sawtooth amplitude does not
  enter: every kWh drained is refilled once, whatever the step size. When PV covers the load nothing is
  blocked and no penalty applies.
- `cost`, `import_kwh_*`, and the SoC trace are unchanged.
- Mirror in `prediction_kernel.cpp`; bump `KERNEL_PARITY_REVISION` and `PK_PARITY_REVISION`;
  `test_kernel_parity` must pass.

## Tests

- Plan: with a Tesla inverter definition, no export window shorter than 10 minutes is planned; a 5-minute
  high-rate slot is left unused; a GE site still plans a 5-minute export.
- Prediction: a 93% hold over a day-rate window adds the expected penalty to `metric_keep` and leaves `cost`
  equal; an 80% hold and a 97% hold add nothing; no penalty when the flag is off.
- Optimiser: a marginal 81-96% hold (import/export gap smaller than the losses) is no longer chosen on a
  Powerwall but still chosen on a GE inverter.
- Kernel parity for the new branch.

## Left to the builder

- Whether any post-search step (`discard_unused_export_slots`, `merge_export_staircase`, export clipping) can
  shrink a window back below the minimum, and if so apply the floor there too.
- Exact placement of the clamped-draw calculation relative to the existing `battery_draw` clamp.
