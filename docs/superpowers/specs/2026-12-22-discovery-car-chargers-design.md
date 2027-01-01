# Car chargers through discovery - design

Date: 22 December 2026. Roadmap section 4. Status: approved 22 December 2026, with every charger reporting, Sigenergy and GivEnergy included.

## What changes

Each charger integration writes its own chargers into Predbat's car lists starting at car 0, so with two brands the last to start replaces
the other, whose charger drops out of the plan. As with inverters, a home may have more than one. The discovery coordinator will
write the lists instead, and **add every charger**.

Each integration keeps its automatic configuration rules, and a home with one charger integration gets the settings it gets today, apart from
`num_cars` and hand-wired cars (rules 4 and 6).

## Rules

1. **Which chargers count.** The ones each integration configures today, behind the same switches (such as `ge_cloud_automatic_evc` and
   `myenergi_automatic_zappi`). Every one reports its chargers to discovery: Ohme, myenergi, Wallbox, Hypervolt, GivEnergy Cloud and the GivEnergy
   Hub do already, and Sigenergy and AlphaESS are added. The Hub still offers one charger for a car.
2. **Order.** Ohme first, then the other integrations by component name, each in its own order as today. Charger N is car N. Ohme goes first because its
   Intelligent slots, ready time, charge limit and car charge level are all written for car 0.
3. **The same charger reported twice** (same serial, such as a GivEnergy charger on both the Hub and GivEnergy Cloud) is added once, local before
   cloud, as for inverters. Charger records do not say whether they are local or cloud yet, so that field is added.
4. **`num_cars` is managed by discovery.** With none in `apps.yaml` it is set from the chargers found, and Octopus and Kraken go on raising it for
   their cars. With nothing found it is 0, except that one car is counted when `car_charging_planned`,
   `car_charging_now` or `octopus_intelligent_slot` names a sensor, as the shipped name patterns wire a Zappi or an Octopus Intelligent slot that no
   integration counts. A `num_cars` in `apps.yaml` is a minimum: discovery raises it, with a log line, and never
   lowers it. This replaces the Hub always setting 1 and myenergi never setting it.
5. **Values the user wrote** follow each integration's rule for that setting, below. Where two integrations differ, the user's value is
   kept only if every charger present would keep it.
6. **Cars wired by hand.** A minimum above the number of chargers normally means the user has wired another car. Its entries in the car lists
   are kept if they are there, at the numbers the user gave them. Today they are lost when a charger is found. Entries at a charger's number follow rule 5.

| Setting | Rule today, kept |
| --- | --- |
| `car_charging_planned`, `car_charging_plugged`, `car_charging_power` | Discovery wins |
| `car_charging_now` | The user's value wins, except on the Hub |
| `car_charging_energy` | Discovery wins, except that Ohme and Sigenergy leave a value the user wrote, if it resolves to one: an empty setting or a `re:` pattern that matches nothing is replaced. Ohme's power reading follows its energy |
| `car_charging_soc` | Ohme only, at car 0, unless the user set one |
| `octopus_intelligent_*`, `octopus_ready_time`, `octopus_charge_limit` | Not touched by the coordinator. Octopus, Kraken and Ohme go on writing them |

**Sigenergy and AlphaESS** know a charger's energy (and power, for AlphaESS) but not whether a car is plugged in, so there is nothing to plan a car from.
Their chargers are reported to discovery without a car, and their energy and power go after the entries of the cars, those wired up by hand included. As today, they do not
raise `num_cars`. Sigenergy reports its AC and DC chargers separately, each once it has recorded energy.

## Charger control

This has to change with the lists. Each integration's control assumes its first charger is car 0, so with two brands both would follow car 0's
plan. Control will ask the coordinator for each charger's car number instead: the shared `CarChargerControl` code, and the Hub's own
control and charge rate setting.

When a charger is given a number, control does not start or stop it until a plan made after that is ready. That covers a number that changes because a
second integration connects later, and the old plan still showing just after a restart.

## Known limits

- **Octopus or Kraken cars still take the first numbers.** With one such car and two chargers, Predbat treats the first charger in the order as that
  car's. If it is really the other one, the pairing is wrong (#5726).
- **#5848 and #5783 are not fixed.** A supplier's car and a single charger still share car 0, and a second car on one charger still has no
  plugged-in sensor.
- **Numbers can move after a restart** if an integration earlier in the order cannot connect. They move back when it does.
- **Rule 3 needs matching serials.** The Hub uses the charge point id as its serial. Whether that equals GivEnergy Cloud's serial needs checking on
  a real charger; if not, a home with both turned on would count that charger twice.
- **A hand-wired car must come after the chargers.** If the list in `apps.yaml` has the hand-wired car first and the discovered charger second,
  the charger's own old entry is kept as car 1 and counted twice. The log names each kept entry.
- **A charger without a car can stand in for a missing energy sensor.** Its energy goes after the cars' entries, so if a hand-wired or supplier's car
  has a plugged-in sensor but no energy or charge level sensor, Predbat can track that car's level from the wrong charger. Giving the car its own
  energy sensor avoids it.
- **A Zappi with `num_cars: 0`** now gets a car, as other chargers already do. Needs a release note.

## Templates

Templates that set `num_cars: 1`, and the `apps.yaml` Predbat ships with, have it commented out, as cars are counted. Those that set 0 keep it.

## Left for later

A setting to choose which car uses which charger, one charger serving several cars, matching enrolled chargers to suppliers' cars, and saving the
numbers across restarts. These were in the first draft of this design and are in its git history.

## Approaches considered

| Approach | Outcome |
| --- | --- |
| **The coordinator adds every charger, keeping today's rules** | Chosen by the maintainer: the smallest change, and the same shape as inverters |
| The coordinator with a pairing setting, shared chargers and saved numbers | Deferred. It fixes more homes, but changes how existing ones behave |
| A separate charger registry (#4928) | A second system beside the coordinator |

## Order of work

After batch C merges, as three PRs:

1. The coordinator's car lists and the control change, with Hypervolt and Wallbox.
2. myenergi and GivEnergy Cloud.
3. The Hub, Ohme, and AlphaESS and Sigenergy energy, then removing the old car writing code.

Until an integration is converted it writes the lists itself, so a home mixing converted and unconverted chargers can still lose one, as today.

## Testing

- For each integration alone: the settings equal what the old code writes, with and without the user's own values.
- For each pair: both chargers are in every list at the same number, whichever reports first.
- Two chargers with different plans: each is started and stopped by its own car's plan, and neither acts on a plan older than a number change.
- The same serial from two integrations gives one car.
- Not covered: real chargers.
