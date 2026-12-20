# Export rate threshold for cancelling a car slot

## Why

With `car_charging_cancel_for_export` on, the plan cancels a car slot only when the export over it is worth more than buying the car's energy back at 1.1 x the peak import rate. With a 30p peak and a 7p slot that needs about 26p per kWh the car gives up, so in practice only saving sessions cancel a slot.

Some users want a simpler rule: cancel the car slot when the export rate during it is high, for example 20p or more in the peak period. The car will normally recharge in its next cheap slot, so 1.1 x peak overstates what giving up the slot really costs them.

## Goals

- A new setting, `car_charging_cancel_export_rate` (p/kWh), defaulting to 0.
- 0 keeps today's behaviour exactly: no gate, buy-back at 1.1 x `rate_max_base`.
- Above 0, a slot can be cancelled only when the export rate during it reaches the threshold. The car's energy is then valued at about its own slot price, so the cancel itself costs little and the plan mainly weighs the export against keeping the battery.

## Non-goals and anti-goals

- No change to which cars or slots are cancellable otherwise (Predbat-led or force-holdable cars, `car_charging_now` slots, full cars, the 64-slot cap).
- No change to how a cancelled Intelligent dispatch reverts to the peak rate (`revert_rate`): that is real billing, not a choice.
- No C++ kernel ABI change.
- Anti-goal: a threshold that forces cancellation. The plan still decides. An export at 20p is still not planned if the battery is worth more covering the house later at peak.

## Approaches

1. **Export rate threshold (chosen).** A gate on the slot's export rate, plus a buy-back price derived from the threshold. It matches how users think about it ("cancel at 20p+").
2. **Configurable buy-back price.** Simpler and more honest, but the user has to work out the number (about 27p for a 20p trigger with a 7p slot). Not chosen.

## Design

**Setting.** `car_charging_cancel_export_rate` is an `input_number` in `config.py`, next to `car_charging_cancel_for_export`. It is in p/kWh, defaults to 0, runs from 0 to 100 in steps of 0.5, and is shown when `num_cars > 0`. Documented in `docs/customisation.md` and in "Cancelling a car slot for an export" in `docs/car-charging.md`.

The docs must explain:

- **What 0 means:** the current formula, buy-back at 1.1 x peak with no rate check.
- **A worked example:** with a 20p threshold and a 7p Intelligent rate, a slot under a 20p export may be cancelled. The car's energy is counted as bought back at 7p later, and the plan cancels when exporting the battery at 20p beats keeping the charge.
- **A setting is not a promise:** the plan still won't export if the battery is worth more covering the house later.
- **Why the setting can't go below 0:** a negative buy-back price would make cancelling a slot a gain in itself, and the plan would export over car slots just to cancel them.
- **What a set threshold assumes:** that the car can always charge again later at the cheapest rate. The warning goes with it: the car may miss charge it needs before it leaves. A small threshold such as 1p lets any export that pays cancel a slot.

**Gate (threshold > 0).** `PredBat.car_cancel_slots()` (plan.py) drops a non-forced slot when the highest `rate_export` over the slot's span is below the threshold.

- A forced slot (a charger already holding the car off) is kept whatever the rate, as today.
- The gate goes in `car_cancel_slots()`, not in the plan search, so the plan and `car_cancelled_for_export_windows()` (the published `cancelled_for_export` attribute) stay in agreement.
- A slot that fails the gate stays blocked, exactly like a slot of a car that cannot be cancelled: no export is planned over it.

**Buy-back price (threshold > 0).** In `build_car_cancel_table()` (car_cancel.py), `penalty_rate` becomes `max(rate_min_base, 0)`, the tariff's cheapest base import rate, instead of `rate_max_base * CAR_CANCEL_PENALTY_MARGIN`.

- The prediction never replans the car's later charge, so removing a cancelled slot's import, with nothing added back, is a phantom saving. Adding the energy back at the cheapest rate, where the car will recharge, nets a 7p slot to about zero.
- The cancel then rests on the rate check plus whether exporting the battery beats keeping its charge. The user's 20p export over a 7p slot cancels whenever the battery has charge to spare.
- The floor of 0 stops a negative (Agile) cheapest rate making a cancel a gain in itself.
- A slot dearer than the cheapest rate shows a real saving when cancelled.
- `floor_kw` still applies.
- It is still one scalar, so the kernel is unchanged.

**Revised after the final review:** the buy-back is `max(rate_min_base, dearest non-forced cancellable slot's import rate x CAR_CANCEL_PENALTY_MARGIN, 0)`, chosen by the maintainer as option A.

- With `rate_min_base` alone, a slot priced above it (Agile, or a Predbat slot outside the cheapest band) was a gain to cancel, and a token export cancelled it.
- Without the margin, a 30p slot under a 1p export was still cancelled, because the cancel frees the battery hold for the house.
- A per-slot buy-back price (option B) would be exact, but needs a kernel ABI change.

Also fixed in that pass:

- The gate scans from `max(slot.start, minutes_now)`.
- The threshold is read once per plan and passed to both functions.
- Compare sets `rate_min_base` and `rate_max_base` per tariff.

**Rejected during build:**

- **Penalty = threshold.** It was costed per car kWh while the export earns per exported kWh, less the battery refill cost. In the end-to-end test a 15p threshold cancelled only at 26p, and a 20p threshold never cancelled up to 30p.
- **Penalty = 0.** It would turn the removed import into a phantom saving, and the plan would put token exports over slots just to cancel them.

**Tests (test-first).**

- 0 keeps the current table and penalty (regression).
- Above 0, a slot whose export rate is below the threshold is not cancellable, and one at or above it is.
- A forced slot passes the gate whatever its rate.
- Above 0, `penalty_rate` equals `max(rate_min_base, 0)`.
- End to end: a 20p threshold cancels a 7p slot under a 20p export.
- Python and kernel predictions agree with the threshold set (the existing parity test pattern).

## Left to the builder

- How the slot's export rate is read: the highest `rate_export` across the slot's minutes, in `PREDICT_STEP`s.
- Whether the gate is a parameter passed into `cancellable_slots()` or a filter applied after it.
