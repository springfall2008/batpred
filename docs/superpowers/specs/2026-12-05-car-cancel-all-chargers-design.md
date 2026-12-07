# Cancel car slots for every charger, with a sensor for automations

Stacked on PR #6538 (`car_charging_cancel_export_rate`).

## Why

`car_charging_cancel_for_export` can only cancel the slots of:

- a Predbat-led car;
- a car whose charger Predbat can hold off, which today means a Wallbox only.

An Octopus-led car on an Ohme, Hypervolt, Zappi or GivEnergy charger, or on any charger Predbat does not control, keeps its slots, so no export is planned over them. The maintainer wants:

- every Predbat charger integration to hold its car off;
- users with other chargers to write their own automation from a sensor.

## Goals

- **Every car's slots are cancellable** with the switch on.
  - Excluded, as today: a car already at its charge limit.
  - Newly excluded: a car whose charger integration has guest charging on.
- **A new sensor** per car, `binary_sensor.predbat_car_charging_cancelled` (plus `_1`, `_2`…), for automations.
- **A force hold for each of Ohme, Hypervolt and myenergi Zappi**, through the existing hooks.
- **Not GivEnergy chargers.** A hold is only needed when Octopus Intelligent drives the charger, and GivEnergy chargers are not supported by Intelligent Octopus (maintainer). Their Predbat-led slots already cancel by being left out of the plan.
- **Docs that state which combinations of charger and driver are untested** on real hardware.

## Non-goals and anti-goals

- No toggle to opt a car into cancellation (maintainer's decision). With the switch on, a charger Predbat does not control only gets the sensor, and the user must add the automation.
- No change to the threshold or buy-back price from #6538.
- No change to how Wallbox holds.
- Anti-goal: a hold that leaves a charger unable to charge afterwards. Each hand-back undoes only what the hold did.

## Approaches

Only one sensible approach: implement the five existing hooks per component. The alternative, a sensor-only approach for every charger, was not chosen: the maintainer wants Predbat-controlled chargers held by Predbat. The opt-in toggle was rejected by the maintainer.

## Design

**Cancellable cars (plan.py).**

- `car_cancellable_cars()` returns every car `0..num_cars-1` when the switch is on, minus `car_charging_guest`.
- The full-car exclusion in `car_cancel_slots()` is unchanged.
- `car_force_holdable` no longer gates cancellation, so it was removed (PR review): `charger_control_publish_holdable()` became `charger_control_publish_guest_cars()`, which publishes only the guest map.

**Guest cars.**

- `charger_control_publish_guest_cars()` publishes a car-to-owner map, `base.car_charging_guest`, under the force hold lock.
- It lists the cars a component serves while its guest charging is on, and removes them when guest charging goes off or the car is no longer served.
- `PredBat` initialises it to `{}`, as it does `car_force_hold_until`.

**Sensor (output.py, `publish_car_plan()`).** Published for every car on each publish, as `binary_sensor.<prefix>_car_charging_cancelled<postfix>`.

- State: `on` while the minute now falls inside one of the car's cancelled windows (`car_cancelled_for_export`), otherwise `off`.
- Attributes:
  - `cancelled_for_export`: the same list as on the slot sensor;
  - `next_start` and `next_end`: the next or current cancelled window as `time_abs_str`, or None;
  - `friendly_name` "Predbat car charging cancelled" plus the postfix;
  - an icon.
- With the switch off: `off` with an empty list.

**Force holds per component.** Each hook keeps the Wallbox contract in `car_charger_control.py`:

- `force_pause(handle, saved)` takes one step and returns a JSON-safe `saved`;
- `force_stopped`;
- `force_resume`;
- `force_handed_back`.

`can_force_hold` is True only when the component's charger-N-is-car-N mapping is in force (see "Left to the builder"):

- Ohme always serves car 0.
- Hypervolt and Zappi need their automatic configuration on, as Wallbox does.

| Charger | First pause call records | Pause | Stopped when | Resume (only what the hold did) | Handed back when |
|---|---|---|---|---|---|
| Ohme | whether `charger_mode()` was already PAUSED | `async_pause_charge()` | mode is PAUSED, or status is UNPLUGGED/FINISHED | `async_resume_charge()` if the hold paused it | mode is not PAUSED, or the hold never paused it |
| Hypervolt | `release_state` | `release_command(False)` unless already `released` | `release_state == "released"` | `release_command(True)` if the hold stopped it | `release_state == "default"`, or nothing to undo |
| myenergi Zappi | `device.mode` | `set_mode(Stopped)` | `mode == Stopped` | `set_mode(saved mode)`, but Eco+ in place of Fast | mode is not Stopped |

- **Why the hold is only for Octopus-led cars:** a Predbat-led car's cancelled slot is left out of its plan, so Predbat-led control, or the user's own automation on the slot sensor, stops it. Car slots come only from Predbat's car plan, Octopus dispatches or `car_charging_now`, and the last of these is never cancelled.
- **Stale or unreadable charger:** a step on a charger whose state is not known this cycle raises `ChargerControlDeferred`, as Wallbox's does.
- **Predbat-led control on the same charger:** the shared loop already skips Predbat-led driving for a force-held charger (`charger_control_drive_one()`), so the two cannot fight.

**Docs.**

- **docs/car-charging.md, "Cancelling a car slot for an export":**
  - "Which slots can be cancelled" becomes every car, with the two exclusions.
  - A new subsection, "Holding the charger off", with a table of charger against who drives it (Predbat / Octopus / own automation), saying what Predbat does in each case and whether that is tested on real hardware.
  - Tested today: Wallbox under Octopus (OCPP) and the Predbat-led route. Everything else new is marked untested.
  - It says plainly what happens with no automation: the car charges anyway and the battery exports.
  - The new sensor, with an example automation.
- **docs/components.md:** each charger's section gets a short "Holding a charger off for an export" note, like Wallbox's.
- **docs/customisation.md:** the switch's line mentions the sensor.

**Release note (behaviour change).** With the switch on, an Octopus-led car on a charger Predbat cannot hold now has its slots cancelled. The user needs an automation on the new sensor, or must turn the switch off.

**Tests.**

- **plan:** every car is cancellable; a guest car and a full car are not.
- **output:** the sensor's state and attributes at times inside and outside a window, for car 0 and car 1, and with the switch off.
- **Each component:** pause, stopped, resume and handed-back against its fake transport. This covers:
  - a charger the user had paused or stopped stays so after the hand-back;
  - the Zappi never comes back in Fast;
  - GivEnergy re-sends stop if the charger restarts;
  - a stale charger defers.
- **`charger_control_publish_guest_cars()`** publishes and clears `car_charging_guest`.

## Left to the builder

- **How each component decides its mapping is in force:**
  - Ohme: always.
  - Hypervolt: `self.automatic` and a non-empty `car_order`.
  - myenergi: `self.automatic and self.automatic_zappi`.
- How each component's tests fake its transport, following the existing tests for that component.
