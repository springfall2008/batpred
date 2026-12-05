# Export rate threshold for cancelling a car slot

## Why

With `car_charging_cancel_for_export` on, the plan cancels a car slot only when the export over it is worth more than buying the car's energy back at 1.1 x the peak import rate. With a 30p peak and a 7p slot that needs about 26p per kWh the car gives up, so in practice only saving sessions cancel a slot.

Some users want a simpler rule: cancel the car slot when the export rate during it is high, for example 20p or more in the peak period. The car will normally recharge in its next cheap slot, so 1.1 x peak overstates what giving up the slot really costs them.

## Goals

- A new setting, `car_charging_cancel_export_rate` (p/kWh), defaulting to 0.
- 0 keeps today's behaviour exactly: no gate, buy-back at 1.1 x `rate_max_base`.
- Above 0, a slot can be cancelled only when the export rate during it reaches the threshold, and an export at about that rate is enough to make the cancel pay.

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
- **A worked example:** a 20p threshold with a 7p slot costs 13p for each kWh the car gives up, so cancelling starts at an export of about 20p.
- **A setting is not a promise:** the plan still won't export if the battery is worth more covering the house later.
- **Why the setting can't go below 0:** a negative buy-back price would make cancelling a slot a gain in itself, and the plan would export over car slots just to cancel them.
- **How to get "cancel whenever the export pays":** use a small threshold such as 1p. The warning goes with it: the car may then miss charge it needs, because the plan assumes it can always charge again later.

**Gate (threshold > 0).** `PredBat.car_cancel_slots()` (plan.py) drops a non-forced slot when the highest `rate_export` over the slot's span is below the threshold.

- A forced slot (a charger already holding the car off) is kept whatever the rate, as today.
- The gate goes in `car_cancel_slots()`, not in the plan search, so the plan and `car_cancelled_for_export_windows()` (the published `cancelled_for_export` attribute) stay in agreement.
- A slot that fails the gate stays blocked, exactly like a slot of a car that cannot be cancelled: no export is planned over it.

**Buy-back price (threshold > 0).** In `build_car_cancel_table()` (car_cancel.py), `penalty_rate` becomes the threshold itself instead of `rate_max_base * CAR_CANCEL_PENALTY_MARGIN`.

- The plan then counts each kWh the car gives up as costing (threshold - slot rate). With a 20p threshold and a 7p slot that is 13p.
- The minimum (`floor_kw`) still charges at least the car's full charge rate. With a 7.4kW car and a 5kW battery export, this works out to cancelling at about 19p.
- Together with the gate, cancelling happens at an export of roughly the threshold, and never below it.
- The threshold is one number, so it fits the existing single `cancel_penalty_rate` in the kernel.

**Tests (test-first).**

- 0 keeps the current table and penalty (regression).
- Above 0, a slot whose export rate is below the threshold is not cancellable, and one at or above it is.
- A forced slot passes the gate whatever its rate.
- Above 0, `penalty_rate` equals the threshold.
- Python and kernel predictions agree with the threshold set (the existing parity test pattern).

## Left to the builder

- How the slot's export rate is read: the highest `rate_export` across the slot's minutes, in `PREDICT_STEP`s.
- Whether the gate is a parameter passed into `cancellable_slots()` or a filter applied after it.
