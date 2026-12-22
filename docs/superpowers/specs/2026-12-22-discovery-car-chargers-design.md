# Car chargers through discovery - design

Date: 22 December 2026. Roadmap section 4. Status: draft, waiting for approval.

## Why

Predbat has no idea of a charger. It has a numbered list of cars, and every charger integration writes its own chargers into that
list starting at car 0. The integrations mostly do not know about each other, so homes with two cars or two chargers go wrong:

| Home | What happens today | Issue |
| --- | --- | --- |
| Two charger brands | Each replaces the other's lists, so the last to start wins and the other's charger drops out of the plan | - |
| One charger, two cars on Octopus Intelligent | Only car 0 has a plugged-in sensor; car 1 always reads unplugged | #5783 |
| Two chargers, one Octopus car | Predbat may read the wrong charger for the Octopus car. A workaround stops it cancelling real cheap slots | #5726 |
| A car its supplier controls, and another on a charger Predbat controls | Both are car 0, so Predbat leaves the charger alone | #5848 |

## Goals

- One place, the discovery coordinator, decides which car each charger serves and writes the car settings.
- Charger control follows that same decision, so a charger can never be driven from another car's plan.
- The four homes above work, with one `apps.yaml` setting where Predbat cannot know the answer.
- A home with one charger and one car behaves as it does now.

## Not in this work

- Working out the pairing by watching which charger draws power during a dispatch (an idea in #5726).
- Choosing the car number of a supplier's car. Suppliers' cars keep the first numbers, as now, and chargers are moved to suit them.
- Telling which of two cars is on a shared charger.
- Trimming dispatches for a shared charger that is itself enrolled (#6430), and a setting for the enrolled device's type (#6429).
- `car_energy_reported_load` per charger. It stays one switch for the site, but nothing here should rule it out.
- More than one charger on a GivEnergy Hub. The Hub keeps driving one.
- Reading car settings from the bindings instead of args (roadmap section 5).

## The four rules (agreed 22 December)

1. A pairing written in `apps.yaml` always wins.
2. Otherwise a pairing the integration knows is used.
3. Otherwise a single charger serves every car.
4. Otherwise, with several chargers, they are numbered in a fixed order and a warning asks for the pairing.

## How car numbers are given out

Two lists are numbered separately, and they meet at the car number.

**Suppliers' cars** take cars 0, 1, ... in the order each component uses today, Kraken's before Octopus's if a home somehow has both. A car
also counts as a supplier's when `octopus_intelligent_slot` is set by hand or by the template, for example to the Octopus Energy
integration's sensor. An Ohme sensor in that setting does not count.

**Chargers** are then placed:

1. *Rule 1.* Each charger named in `car_charger` goes to that car.
2. *Rule 2.* A charger known to be a supplier's enrolled device goes to that device's car. Two things count as knowing: the Ohme recognising its
   own device, which it does already, or the supplier saying the device is a charger of a make that matches the only discovered charger of that make.
3. *Rule 3.* If only one charger is known and `car_charger` does not name it, it serves car 0, or its rule 2 car, and every other car too. Cars
   marked `none`, and cars after car 0 with their own sensors written in `apps.yaml`, are left out. What "serves" means for
   those other cars is limited: see "Planning a shared charger".
4. *Rule 4.* Any others take the lowest number no charger has, in order of component name and then that component's own order. Cars marked
   `none`, and cars after car 0 with their own sensors written in `apps.yaml`, are not available.

**The warning.** The pairing is a guess in two cases: rule 4 gives a charger a number that is also a supplier's car, or rule 3 shares one charger between a
supplier's car and a car that is not a supplier's. Each is warned about once, naming each charger's id and showing the `car_charger`
lines to copy. Otherwise the numbering is only logged as information.

**`num_cars`** becomes the larger of the `apps.yaml` value and the highest car number used plus one, up to the limit of 8. A charger
past the limit is not assigned and is warned about.

**Numbers stay put.** Per-car settings such as `car_charging_battery_size`, and `car_charger` itself, are matched by number, so a number must not
move. The coordinator saves the numbering of chargers and suppliers' cars through Storage, with each one's sensors.

- A saved number beats rules 3 and 4. Rules 1 and 2 beat a saved number.
- A charger or car that stops being reported keeps its number and its sensors for 7 days, and still counts as known. That covers a
  restart with one cloud down, a Zappi that is offline and a suspended Octopus device.
- If its component reports a new one in that time, the new one takes over the number. That covers a replaced charger or car.
- It is forgotten at once when its component is no longer set to configure chargers or cars.
- Gaps are not closed up. A charger that was serving every car keeps only its lowest number when a second charger appears, and one left on
  its own does not spread to other cars.
- Nothing is saved until every component set to configure chargers has reported once. Until then the numbers are provisional and worked
  out again as each reports, so the order they start in does not matter.

## The new setting: `car_charger`

One entry per car, like the other car lists.

```yaml
  num_cars: 2
  car_charger:
    - none         # car 0: the supplier controls it, on an ordinary socket
    - hypervolt    # car 1: the Hypervolt
```

- An entry can be the component's name, when it has one charger, or the charger's id from the discovery page (`wallbox:12345`).
- `none` means no charger Predbat knows about. A blank or missing entry leaves the choice to rules 2 to 4.
- The same charger may be given to more than one car, which makes it shared.
- An entry that matches nothing, or more than one charger, is warned about, and that car gets no charger. Until it is corrected, chargers
  not named are left unassigned and uncontrolled rather than guessed at. The check waits until its component has reported or start-up has finished.
- A charger not named, when every entry is good, is placed by the remaining rules. If every car is spoken for, it adds a car.

The coordinator writes the pairing it used back into the live `car_charger` setting, always as full ids. The planner and debug replays
read it from there. The user's own entries are always taken from `apps.yaml`, never from the live value.

## What the coordinator writes

| Settings | From | Shape |
| --- | --- | --- |
| `car_charging_planned`, `_plugged`, `_now` | the car's charger | one entry per car, repeated for a shared charger |
| `car_charging_energy`, `_power` | the car's charger | the same, then any charger with no car |
| `car_charging_soc` | the charger, where it knows it (Ohme) | one entry per car |
| `octopus_intelligent_slot`, `octopus_intelligent_smart_control`, `octopus_ready_time`, `octopus_charge_limit` | the supplier's car | one entry per car |
| The same settings and `octopus_intelligent_planned_slot` | Ohme, for the car it serves, in the cases where it supplies them today | that car's entry, over the supplier's |
| `num_cars`, `car_charger` | the numbering | |

**Energy and power are both per car and a site total.** Predbat reads entry N as car N's charger, and also adds the list up to take
car charging out of the house load. So a repeated sensor must be counted once in every sum: the load history, the power reading and
the machine learning load model. Empty entries must be skipped. Both changes go in first, on their own.

**The user's own entries**

- A car given a discovered charger, car 0 included: as now. Discovery's sensors win, even over ones the user wrote, except `car_charging_now` and `car_charging_soc`, where a value the
  user wrote wins. (The Hub replaces the user's `car_charging_now` today; it will follow the others.) Ohme also leaves a `car_charging_energy`
  the user wrote alone.
- A car with its own plugged-in or planned sensor written in `apps.yaml` (not an `re:` pattern) at a number no discovered charger
  takes: all its entries are kept. Today they are lost. To keep hand-written sensors on car 0 as well, mark it `none` in `car_charger`.
- Settings the coordinator has nothing for are left as they are.

**Chargers that only give an energy reading** (AlphaESS, Sigenergy) never take a car and do not count towards rule 3's "only one charger". They report a
charger marked energy only. With no other discovered charger their sensors are written as now, starting at car 0's entry; otherwise they
go after the car entries. Sigenergy still gives way to a `car_charging_energy` the user wrote. AlphaESS's rule that a charger counts only while
its system's load is counted moves to the coordinator.

## Planning a shared charger

Every car sharing a charger reads the same plugged-in, charging and energy sensors. Only one of them can be on it, and Predbat cannot tell which. If it
planned them all, then once car 0 reached its limit it would go on charging for car 1, and car 0 would be charged past its limit.
So how the sharing came about matters:

| Sharing | What Predbat plans |
| --- | --- |
| Assumed by rule 3 | Only the first car, as today. The others get the sensors, which is what suppliers' cars need (#5783), but no plan of their own |
| Written in `car_charger` | Each car in order, stopping at the first that needs charge. The docs say that this can overcharge the car that is plugged in |

- Cars on other chargers are still planned, unlike with `car_charging_exclusive`, which keeps its meaning.
- A supplier's car keeps its own dispatches. While a shared charger is left to the supplier, Predbat plans no other car on it, as nothing would start the charge.
- Users who can tell which car is on the charger can still use the sensors described in `car-charging.md`.

## Charger control

Control asks the coordinator which cars a charger serves instead of counting its position. In the shared `CarChargerControl` code
this covers planned charging, guest charging, export holds and release:

| Cars the charger serves | What control does |
| --- | --- |
| None | Leaves it alone, releasing it first if Predbat was holding it |
| One | As now, for that car |
| Several, and the supplier drives this charger for any of them | Hands it to the supplier, as now |
| Several, and it would be left alone for any of them | Leaves it alone |
| Several otherwise | Lets it charge while any of them has a slot |

- **Export holds on a shared charger** apply only when no car it serves should be charging at that time.
- **When a charger's cars change**, control starts and stops nothing until a plan made after the change has been published. Until then it may only release.
- **The Hub** has its own simpler control, which only follows car 0's plan. It will follow the plan of the car its charger serves, or of any of them
  if shared, and otherwise stays as it is: no guest charging, no export holds, no check for a supplier. It still picks one
  charger, and only that one is assigned. It stops forcing `num_cars` to 1.
- **Ohme's claim on car 0** becomes a claim on whichever car the Ohme serves.

## What users will notice

| Home | Change |
| --- | --- |
| One charger, one car | None |
| One charger, `num_cars: 2` in `apps.yaml` | Car 1 now reads plugged in when the charger is in use. The plan and the charger's behaviour do not change |
| Two charger brands | Both are planned and controlled. `num_cars` may rise |
| #5848 (a supplier's car and a Hypervolt) | A warning, and two lines in `car_charger` fix it |
| Two Octopus cars, one suspended or removed | The other keeps its number for 7 days instead of moving down at once |
| Two chargers and an Octopus car | A one-off warning asking for the pairing |
| Zappi with `num_cars: 0` | Rises to the number of Zappis, as other chargers already do |

These need release notes, and `car-charging.md`, `ev-chargers.md` and `apps-yaml.md` need updating with the integration they describe.

## Approaches considered

| Approach | For | Against |
| --- | --- | --- |
| **A. The coordinator numbers cars (chosen)** | Same design as inverters; the charger and car records already exist; one owner for the settings | Control code must change at the same time |
| B. A separate charger registry (#4928) | Written, and well tested | A second system beside the coordinator; adding a charger renumbers later ones; no pairing setting; now conflicts with `main` |
| C. A car number setting per integration (#6716, and its author's wider build) | Tried on real hardware | One setting per brand; no shared chargers; every integration still writes the lists |

## Work already in progress by others

- **#6341** (green) covers one enrolled device serving several cars. It does not clash and should go in first.
- **#6716** does two jobs. `car_charger` replaces its car number. Its fixes for who paused a charger are separate and worth keeping as their own PR.
- **Its author's multi-charger build** was offered on #5848 on 18 December, asking which direction maintainers want. It has had supervised
  testing with a Hypervolt and an EDF car. Nobody has answered yet.
- **#4928** covers the same ground as this design. Its test cases are a useful checklist.
- **#4598** (evcc) adds another charger component that writes the car lists itself. Whichever lands second has to move it onto this design.

## Order of work

Each step is its own PR and leaves `main` working. Batch C goes in first.

1. Planner groundwork: count a repeated sensor once, skip empty entries, the `car_charger` setting, and planning for a shared charger.
2. The numbering, in the coordinator, and charger control using it, with Hypervolt and Wallbox. Fixes #5848 for Hypervolt.
3. myenergi and GivEnergy Cloud.
4. Octopus and Kraken, with rule 2 for enrolled chargers.
5. The Hub.
6. Ohme, the most involved, because it also supplies slots.
7. AlphaESS and Sigenergy energy, and the clean-up: remove the old car writing code and update the discovery page's conflict report.

Until step 7, a home mixing converted and unconverted chargers can still lose one, as today, and a warning says so.
Before step 4 the coordinator takes all suppliers' cars from the live `octopus_intelligent_slot`, so their numbers are not yet held.

## Testing

- Every row of the first and last tables above, built from real component records through the coordinator to the settings, the plan and the command sent.
- A drift check per integration: with one charger and one car, the settings must equal what the old code wrote.
- Numbering: components reporting in any order give the same result; a restart with one component missing moves nothing; a component restart moves nothing.
- Safety: a charger whose cars change is never started or stopped from an old plan, and a car on a charger shared by rule 3 is never charged past its limit
  for another car.
- Rule 2 needs the makes Octopus and Kraken really send for enrolled chargers. One real example shows model `zappi (all models)`; the make is not
  confirmed. A make that is not recognised falls through to rules 3 and 4.
- Not covered: real chargers, other than any volunteers from #5848.

## Left to the builder

Names of functions and record fields, how the numbering is stored, and how control learns that a plan is newer than a change.
