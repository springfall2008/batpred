# Writing a discovery reporter

This page is for developers adding discovery to a component. What the
[discovery catalogue](discovery-catalogue.md) is, and how to read it, is on its own page.

## The report schema

A component describes what it found by implementing `build_discovery()`, returning a plain dict:

```python
def build_discovery(self):
    return {
        "automatic": self.automatic,   # whether THIS component wired apps.yaml to what it found
        "automatic_chargers": False,   # only with car chargers: False when discovery sets them up - see below
        "inverters": [...],            # any section keys you have records for - omit the rest
    }
```

and reporting it - typically once per `run()` cycle - via the base class helper:

```python
self.report_discovery(report)
```

which routes to `Coordinator.report(component_name, report)` if a coordinator is running, and is a
safe no-op otherwise (the standalone CLI harnesses have no registry at all). The coordinator
validates the report - see the container model below - keyed on `component_name`
(`ComponentBase` sets this to your registry key automatically), and a later `report()` call for the
same component fully replaces its previous one; there is no need to compute a diff yourself.

`automatic_chargers` says whether your component writes the car settings (`car_charging_planned` and the rest) for its
chargers *itself*. A new integration should not: it hands its chargers to the coordinator with
`allow_automatic_charger_config()`, and then always reports `False`, whether its automatic setting is on or off. The
report can reach the coordinator before the opt-in does, and any other value would have the coordinator warn the user
that the charger "sets up its car charger itself and is not yet handled by discovery". Only an integration that still
writes those settings itself gives its own switch here. Left out, `automatic` is used in its place.

A record needs a `device_id` (a string, unique within your component - anything else is dropped
with a warning) plus whichever *structural* fields that section defines (`inverter_type`,
`direction`, `serves_cars`, ...) and *containers* you have facts for.

### The container model, and why it is typed

Rather than trying to name every field a future reporter might need, the schema instead defines a
small set of **containers**, each declaring the *type* of value it accepts:

| Container | Accepts |
| --------- | ------- |
| `hardware_ids` | Short strings |
| `info` | Short strings, no `@` |
| `ratings` | Numbers and booleans, keyed by Predbat's setting name where one exists (`inverter_limit`, `export_limit`, `import_limit`, `battery_rate_max`, `soc_max`, `battery_min_soc`) |
| `coverage` | A number/boolean, or a list of lowercase tokens |
| `entities` | An entity descriptor: `access` (`rw` or `r`, required), exactly one of `entity_id` or a fixed `value`, and typed fields such as `domain`, `unit`, `format`, `min`/`max`, `invert` |
| `extra_entities` | Inverter records only. For a summed setting (`load_today`, `import_today`, `export_today`, `pv_today`, `pv_power`), a list of entity descriptors, each with an `entity_id`: more entities to count in that setting wherever the inverter is configured, beside the one `entities` binds. Fox uses it for a third-party generator the inverter meters. A list with any entry that does not fit is dropped whole |
| `capabilities` | `true`/`false` for the seven behaviour keys of an inverter definition (`support_charge_freeze`, `support_discharge_freeze`, `support_feedin_first`, `can_span_midnight`, `charge_discharge_with_rate`, `charge_control_immediate`, `target_soc_used_for_discharge`) and the optional `reserve_above_soc_charges_from_grid`, `reserve_full_only_above_80` and `reserve_via_discharge_rate`; a positive whole number of minutes for `min_export_minutes`; and a positive whole number of percent for `reserve_hold_below_soc_percent` |
| `account_ids` | Any scalar: an identifier that names your account or site rather than hardware (an MPAN, an account number, a site id) |
| `functions` / `flags` / `effects` | Lists of short lowercase tokens |

A value that does not fit its container's declared type is silently **dropped**, not coerced and
not raised as an error - a string offered to `ratings`, or free text over 64 characters offered to
`info`, simply never reaches the assembled catalogue. The only keys typed differently inside their container are
`min_export_minutes` and `reserve_hold_below_soc_percent` in `capabilities`: they take a positive whole number, and `true`/`false` or any other value is
dropped the same way. This is the actual safety property the design
rests on: it does not depend on enumerating every dangerous field name a component might one day
introduce, because a container that only accepts numbers structurally cannot carry a name, an
address or a pasted credential, however the schema grows. Choose whichever container matches the
*kind* of fact you are reporting, not the one that happens to accept the value you have.

### Inverter records and inverter definitions

An inverter record holds enough to rebuild that inverter's definition - the per-type table
(`INVERTER_DEF`) that tells Predbat how to drive it. `capabilities` carries its behaviour; whether it
has a reserve, a target SoC, charge/discharge enable switches, idle times or a timed pause follows
from which settings `entities` binds to a writable (`rw`) entity; and protocol detail such as the time
format or whether the charge rate is set in watts or amps is read from those entities' descriptors.
A setting Predbat replaces with a placeholder for this inverter type - the Solis Modbus (`GS`) type's
`reserve`, say - is left out of `entities`.

The structural field `hybrid` says whether the inverter is a hybrid: `true` (PV on its own DC inputs),
`false` (AC coupled, or a battery-only unit), or left out when the component cannot tell. It must be a
bool - anything else is dropped with a warning - and `false` is a fact, kept like any other value. It
feeds the `inverter_hybrid` rule (see [The hybrid setting](discovery-catalogue.md#the-hybrid-setting)); pass it to
`inverter_record(..., hybrid=...)`. See the [design](https://github.com/springfall2008/batpred/blob/main/docs/superpowers/specs/2026-09-24-discovery-inverter-record-vocabulary-design.md).

The structural field `connection` says how the component reaches the device: `local` (its own
connection on your network) or `cloud` (a vendor's cloud API). Every inverter record Predbat drives
must carry it; any other value is dropped with a warning. When two components report the same inverter,
discovery configures it from one of them and prefers the local one (see the [design](https://github.com/springfall2008/batpred/blob/main/docs/superpowers/specs/2026-12-04-givtcp-discovery-automatic-config-design.md)). Pass it to
`inverter_record(..., connection=...)`; it is a constant per component:

| Component | `connection` |
| --------- | ------------ |
| GivTCP, Gateway | `local` |
| AlphaESS, Deye, Enphase, Fox, GE Cloud, Growatt, Hanchu, Sigenergy, Solis, SolaX, Sunsynk, Teslemetry | `cloud` |

The structural field `online` says whether the component currently holds fresh data for the device: its
last read succeeded and the data is no more than 10 minutes old. It must be a bool, and is left out by a
component that does not say. GivTCP and GE Cloud report it.

### Writing a reporter

A component reports by defining **`build_discovery()`**, returning its report dict - or `None` when
it has not discovered enough to describe yet (no serial, no account) - and calling
**`self.refresh_discovery()`** once per `run()` cycle, unconditionally. That is the whole contract.
`ComponentBase.refresh_discovery()` owns the reporting loop itself, and with it three rules the
first five reporters each had to remember, and between them got wrong more than once:

- **A report is rebuilt and compared in full on every call**, never keyed on a hand-maintained
  snapshot of whatever `build_discovery()` reads. Such a key has to be kept in step with the build
  by hand, and when it drifts the report freezes in its first, incomplete state for the life of the
  process. Comparing the built report cannot drift, and needs no completeness check either: a
  report that fills in later simply differs from the stored one and replaces it. Builds are dict
  work over data already in hand, so rebuilding to compare costs nothing measurable, and nothing is
  filed unless something actually moved.
- **The marker only advances after a report is filed**, never on the failure path, so a transient
  failure is retried next cycle. This is why the call must sit *outside* any one-shot `if first:`
  gate: `first` flips to False forever the instant `run()` returns True, so a single failed cycle
  inside it could never be retried.
- **A failure is caught and logged, never raised.** An observer must not be able to degrade the
  health of the component it observes - an exception escaping `run()` withholds the success
  timestamp and eventually pushes a healthy component toward unhealthy. It is logged only, never
  through `non_fatal_error_occurred()`, which would set `had_errors` and suppress `record_status()`.

Two rules remain yours to follow:

1. **Report only entities that actually exist in the state store, never every entry in a static
   table.** An entity spec describes what a component *can* publish, not what it *has* published on
   this particular install with this particular firmware version. Pass your descriptors through
   `self.discovery_entities(descriptors)`, which keeps only those Home Assistant has actually seen -
   claiming an entity exists that Home Assistant has never seen is worse than omitting it.
   The exception is the car settings of a charger handed to the coordinator (GivEnergy Cloud, Hypervolt, myenergi, Ohme, the PredBat Hub and Wallbox): their
   names are fixed before they are published, and a charger missing one is not given a car, so they are all reported.

2. **Never invent a record to resolve a cross-link - a dangling one is fine.** A device can point at
   another with a cross-link field (`measures_meter`, `charged_by`, ...) without the thing on the
   other end existing as a record in its own right. GE Cloud's CT-clamp cross-link is the clearest
   example: a battery can report which meter serial its own clamp measures without a `meters`
   section record ever being fabricated for that clamp, because a CT clamp is not itself a billing
   supply point. Resolving a dangling cross-link against a genuine record reported by another
   component is exactly what `observations` is for - it is not this reporter's job to guess one into
   existence.

For the `inverters` section, build each record with `inverter_record()` from `coordinator.py`
rather than assembling the dict by hand. It takes the section's fields as keyword-only parameters and
omits whatever is unset or empty, so a reporter can pass everything it gathered without writing
its own `if info: record["info"] = info` ladder. A mistyped field name is a `TypeError` at the
call site rather than a key silently dropped from a user's dump.

For `chargers` and `cars`, use `charger_record()` and `car_record()` the same way. A charger with
no vehicle data at all can use `charger_with_stub_car()`, which returns the charger and its stub
car already cross-linked (`serves_cars` / `charged_by`). A charger that cannot say whether a car is
plugged in (AlphaESS, Sigenergy) is a `charger_record()` with no `serves_cars`: the coordinator adds
its energy and power sensors after the cars and does not count it in `num_cars`.
