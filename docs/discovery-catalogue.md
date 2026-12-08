# Discovery Catalogue

## What it is

The discovery catalogue is a single document describing the hardware and accounts Predbat's
components have actually found on your installation - inverters, EV chargers, cars, electricity
meters and solar forecast providers - built once at startup from what each component reports about
itself.

It exists because a real installation is rarely as simple as one inverter and one tariff: several
components can each see part of the same physical setup (a GivEnergy inverter visible through both
GivTCP and GE Cloud, say), or claim the same car slot, and today those situations are resolved
silently by whichever component happens to run first. The catalogue does not change that behaviour

- **nothing about it writes to your configuration, or changes anything Predbat does**, except for the
inverters of a component that hands their configuration to it (see [Automatic configuration](#automatic-configuration)). It only
makes what was already happening visible, so a maintainer reading a bug report can see the whole
picture at a glance instead of reconstructing it from log lines, and so a genuine ambiguity (two
components both claiming the same inverter) is recorded as an observation rather than staying an
invisible coincidence of startup order.

## Where to find it

**The Discovery page in the web UI.** The quickest way to look: open **Discovery** in the Predbat
web interface. It shows the per-section record counts, any conflicts, a status for every component,
and a card per record, with the entity map collapsed behind a toggle and the whole document
available at the bottom in the same YAML form a debug dump carries.

**The Components page.** To look at one component, click the ⓘ button on its card (or its
**Discovery** line). The pop-up shows an at-a-glance summary of each device that component
reported, with the full record folded beneath it. The summary is built from the record's own
fields, so anything a reporter adds later appears there without a change to the page.

The page shows **what a bug report would contain** by default: everything the components reported,
with email addresses removed. "Show raw values" (`?raw=1`) switches to the document as reported, email addresses included. The
raw view is labelled on screen and is **not safe to share**: Predbat's web interface has no
authentication of its own, so treat raw mode the way you already treat the Apps page.

**A debug dump.** Every `predbat_debug.yaml` (written to `debug/` when
`switch.predbat_debug_enable` is on, and what you normally attach to a bug report) carries the full
catalogue under a top-level `discovery:` key. This is the complete document, in the form described
below: no passwords, keys or email addresses, but every identifier readable.

**`sensor.predbat_discovery`.** This entity carries a summary rather than the full document: its
state is the total number of records found, and its attributes carry `schema_version`, `generated`,
a per-section count, a status for every component Predbat knows about, and any conflicts observed
(see below). The full per-section data - which inverter has which entities, and so on - is
deliberately **not** in the entity's attributes; Home Assistant's recorder writes every attribute
change to disk, and the full catalogue is tens of kilobytes even on a modest install. Read the debug
dump for the complete picture.

The latest report from each component is kept - a new one replaces that component's previous
report rather than adding to it - and the catalogue is re-assembled fresh each time
it is actually read. A debug dump always reflects the latest state, including anything reported
*after* Predbat started - a rediscovered inverter, a changed tariff, a newly-discovered forecast
site, a retry that succeeded on a later cycle - not only what was known at the "discovery barrier"
(the point straight after every component has started or timed out). `sensor.predbat_discovery` is
different: its summary is *published* only once, at that same discovery barrier, and does not
refresh itself afterwards even though the underlying document it was built from keeps moving -
restart Predbat, or read a fresh debug dump, to see anything reported later than startup.

## What each section describes

| Section | What it holds |
| ------- | -------------- |
| `inverters` | Battery inverters and PV-only devices - type, composition (direct/gateway/EMS), which functions it serves (`solar`, `battery`), its behaviour (`capabilities`), its fixed ratings under Predbat's own setting names, and every setting Predbat's automatic configuration binds for it (`entities`) |
| `chargers` | EV chargers, cross-linked to the cars they serve |
| `cars` | Electric vehicles, cross-linked to the charger that charges them |
| `meters` | Electricity (and gas) supply points, each with a direction (`import`/`export`) and, where known, a nested tariff record |
| `forecasts` | Forecast services and what each one covers: solar providers (Solcast, forecast.solar, Open-Meteo, or your own HA sensors), the carbon intensity forecast for your postcode district, and the Open-Meteo temperature forecast the ML load model reads |
| `programmes` | Flexibility enrolments (a VPP, a saving session, a free-electricity event) that emit events and may constrain Predbat, cross-linked to the meter they apply to |

Deye and Sunsynk cannot tell a PV-only inverter from a hybrid: their APIs give no signal, and
their automatic configuration treats every discovered inverter as a battery inverter. Their
records follow that configuration - `solar` and `battery` on every inverter - rather than
evidence about the hardware, and Solis's `solar` works the same way, since every Solis inverter
is configured as a PV source. A PV-only unit that has been configured as a battery inverter will
usually show it in its record: `battery` among its functions, but no `battery_capacity_ah` rating
and no `soc_max` entity.

Three reporters populate `programmes`. Octopus reports a joined Saving Sessions campaign as a
`saving_session` programme, and a `free_electricity` programme once the account has had a Free
Electricity session (that campaign has no joined flag, so a session is the only evidence). Kraken
reports an EDF account enrolled in Flextras as a `free_electricity` programme. Each of these links
its `meter` to the account's import meter. Axle reports its VPP enrolment
as a `vpp` programme with the effects it has on Predbat: `rate_override` always, plus
`forces_read_only` when `axle_control` is on. Axle cannot tell which supply point it is enrolled on,
so its record names no `meter`. On other installs the section is present as an empty list rather
than missing from the document.

A charger integration that knows nothing about the vehicle it charges still reports a car, marked
`flags: ["stub"]`, because Predbat indexes cars rather than chargers. A car without that flag is a
vehicle the integration actually described (Ohme can, when the account names one).

Every record carries a `source` field naming the component that reported it, a `device_id` unique
within that component, and whichever typed containers below the component chose to populate. Two
extra top-level sections describe the fleet as a whole rather than any one device:

- **`components`** - a status (`ok`, `no_report`, `not_started` or `load_error`) for each component
  that either reported, or was expected to and did not. A component that should be describing your
  hardware but is not shows up as clearly as one that is. `load_error` says only *that* the
  component failed to start; the reason is an arbitrary exception message, which is free text this
  document deliberately does not carry - look in the Predbat log, which records it in full
  alongside a traceback.

    Two kinds of component are deliberately left out, because their silence carries no
    information: one you never configured (its absence is its status - the full registry is in
    `components.py`), and one that is running fine but has no reporter at all. Most components are
    in that second group - `web`, `ha`, `chat` and the rest are not
    hardware sources and will never report. Listing them all made the map thirty-odd entries of
    which a handful said anything, and buried the case that matters: a component that *can* report
    and did not
- **`observations`** - things noticed about the assembled picture rather than about any one
  component: `conflicts` (see below), `resulting_config`, the handful of apps.yaml keys
  (`num_inverters`, `num_cars`, `inverter_type`) discovery can be compared against, and, once
  automatic configuration has run, `bindings` (see
  [Automatic configuration](#automatic-configuration))

### Conflicts

`observations.conflicts` records situations that today resolve silently by whichever component
happened to run first - the catalogue observes them, it does not resolve them:

| Kind | Fires when |
| ---- | ---------- |
| `duplicate_serial` | Two components claim the same hardware serial - including a serial a gateway record fronts on behalf of the batteries behind it, not only the serial identifying the record itself |
| `multiple_inverter_sources` | More than one component reports an inverter record at all (e.g. both GivTCP and GE Cloud) |
| `multiple_import_meters` | More than one component reports an import meter |
| `contested_car_slots` | A car is reported by a component that reports no charger, alongside a component that reports both a charger and a car - two components with a different idea of what should occupy a car slot |

## Automatic configuration

Discovery is more than an observer for the components that hand their inverter configuration to it:
it configures their inverters from their inverter records. **GE Cloud** (`ge_cloud_automatic`),
**GivTCP** (`givtcp_automatic`), **Fox Cloud** (`fox_automatic`), **Solis Cloud** (`solis_automatic`), the **PredBat Hub**
(unless `gateway_display_only` is set), **SolaX Cloud** (`solax_automatic`), **Enphase** (`enphase_automatic`, once the site
has a battery and both charge and export scheduling), **Growatt** (`growatt_automatic`) and **Teslemetry** (`teslemetry_automatic`) do so far, and none of them writes any inverter setting itself. Every other component with an
automatic option still configures itself as before, and running one of them alongside one of these is not
supported - Predbat now always logs a warning naming both when they run together. Until a component hands its configuration over, nothing
here runs, except the site-wide `inverter_hybrid` rule (see [The hybrid setting](#the-hybrid-setting)).

### Slots

Each inverter Predbat drives is a **slot**: index `N` of every per-inverter list in `apps.yaml`
(`inverter_type`, `charge_rate`, `soc_percent`, ...). Slots are given out in this order:

1. **Manual slots first.** For each index below the `num_inverters` you wrote in `apps.yaml`
   (default 1), the slot is yours when `apps.yaml` gives it both an `inverter_type` and a way to
   control it (an entity on a setting Predbat writes, a `givtcp_rest` URL, or a control service).
   Discovery never writes to a manual slot, unless it takes it over, or clears it because it names
   the same serial as another manual slot discovery took over (see Takeover below).
2. **Then the discovered inverters**, components in name order and records in report order, each
   taking the lowest free slot.
3. **At most four slots.** An inverter with no slot left is not configured, and a warning says so.

A slot is **sticky**: once an inverter has one it keeps it while the fleet stays the same, so a second
inverter found later is added in the next free slot and the first is not rewritten. A slot is released
only when its component reports again, still with at least one inverter, but no longer with that one; a
component that stops, or reports no inverter at all, keeps its inverters configured - though they can
still move down when an inverter below them is released.

When an inverter is released the slots **compact**: each discovered inverter above the gap moves down,
keeping its order, so no empty slot is left below one in use, and each move is logged as `Warn:
Coordinator: Inverter slot N moved to slot M: <component> inverter <device_id> closes the gap left by a
device that is no longer reported`. A slot you configured by hand is **pinned**: it never moves, and
neither does a discovered inverter that took one over by serial; the moving inverters fill in around
them. Per-inverter tuning lists that discovery does not write (such as `inverter_battery_rate_min`, or
`inverter_limit_charge` where no record names it) stay at their indexes, so an inverter that moves down picks up the entry of the one that has gone - as the old
automatic configuration, which always rebuilt from slot 0, did. The same holds for a kept setting's
`apps.yaml` entries (`inverter_mode` and `export_limit`): they stay at their indexes, so an inverter that
moves down takes the entry you wrote for the inverter that was in its new slot, as the old automatic
configuration did when it kept your whole value.

Within its slot an inverter's bindings follow every change in its component's report, so a register that
appears or disappears rebinds that slot while Predbat runs, where the old automatic configuration bound
once. Only differences are written: a pass with nothing new writes nothing and logs nothing, and each slot
it does change is logged as `Coordinator: inverter slot N configured from <component> (<device_id>)`.

Where a setting is not tied to one inverter the lists are written the way the old automatic
configuration wrote them. `load_today`, `import_today`, `export_today` and `pv_today` are summed
whatever their length, so they hold each slot's entry in slot order with unbound slots left out
(one entry on a shared CT clamp or behind an EMS). `pv_power` stays indexed by slot, with `0` for a
slot that binds nothing. An inverter whose record names more entities for one of these
(`extra_entities`, such as a third-party generator it meters) has them added straight after the
slots' entries, in slot order. Entries you put past your own `num_inverters` in any of these are your
extras and are kept after those; the PV-only devices' entries follow them, for a component that
counts PV-only devices (GE Cloud with `ge_cloud_automatic_split_pv`). An entity already in the list,
because you listed it yourself, say, is not added a second time. `battery_temperature_history` is set once, from the lowest-numbered
discovered slot.

### Options a component passes

- **Skipped settings** are left exactly as `apps.yaml` has them: GE Cloud skips `load_today` when
  `ge_cloud_load_today_ignore` is set, Fox skips `pv_today` and `pv_power` when `fox_automatic_ignore_pv`
  is set, and Solis skips `load_today`, `pv_today`, `load_power` and `pv_power` when
  `solis_cloud_pv_load_ignore` is set. A skipped summed setting such as `load_today` is left alone as a
  whole - no slot's entry, extra or PV-only device is added to it, whatever your `num_inverters`.
- **Kept settings** yield to a value you wrote in `apps.yaml` for that slot: for GE Cloud,
  `inverter_mode` and `export_limit`, the same keys the old configuration never overwrote. A single value
  (not a list) for one of them in `apps.yaml` is kept as it is, for every inverter.
  The PredBat Hub keeps every inverter setting and `battery_temperature_history`: its inverters are almost
  never configured by hand, so a value in `apps.yaml` (or a predbat.com override) is a deliberate override
  and wins over the hub's own entity. `inverter_type` and `num_inverters` are never kept. A kept site setting
  such as `battery_temperature_history` yields to your value the same way.
- **Settings a record does not bind** keep the value you wrote in `apps.yaml` for that slot, for every
  component: `battery_size_power`, `battery_voltage`, `soc_kw` or `battery_min_soc` for GE Cloud, say, or
  `soc_max` for Solis. A single value (not a list) is inverter 0's, so it is kept at slot 0, and a value is
  placed by its position: an inverter that lands on a slot your `apps.yaml` wrote for another one takes that
  slot's value. With no value of yours the setting is left unset. The exception is GE Cloud, which clears
  the controls its old configuration wrote wherever a device lacks the register: pause, discharge target,
  the charge and discharge rates (power or percentage), reserve, the charge limit and its switch, and the
  charge and discharge schedule switches. That way a GivTCP template's entity for a control the device
  does not have does not stay bound.
- **PV-only devices** contribute their `pv_power` and `pv_today` only when the component counts them:
  GE Cloud when `ge_cloud_automatic_split_pv` is on; Solis always (an inverter with no battery, or a folded
  parallel slave); Fox when some Fox battery inverter has no PV of its
  own, or when Fox has no battery inverter at all. One you already list yourself is counted once, and
  a component that skips `pv_today`/`pv_power` adds none. When every inverter is configured by hand
  (Fox solar beside another make's battery in `apps.yaml`), these are the only settings discovery
  writes: your own `pv_today` and `pv_power` lists, with the PV-only devices added after them. If their component then reports no devices at all, those entries
  drop out until its next good report; the inverter slots are kept.

### Tuning a record names

Some records name an inverter's own limits as well as its entities: Solis Cloud's give each inverter's
charge and discharge power caps (`inverter_limit_charge`, `inverter_limit_discharge`), and others may
give `battery_export_permitted` or `soc_max_fallback`. Discovery writes one of these only where some
record names it, and only at a slot you gave no value for it in `apps.yaml`: your own value always wins
(a single value counts as the first inverter's), and a slot you configured by hand keeps what it has. It
is never cleared: when no record names it any more, it stays as it is. A cap discovery wrote moves with its
inverter when the slots compact.

### Takeover

A manual slot whose entities name a discovered inverter's serial (casefolded, six characters or more,
found in any per-inverter entry of that slot, or in `ge_cloud_serial` for slot 0) is the same
inverter configured twice. Entries are read as Predbat reads them, with `{geserial}`-style templates
filled in from your other settings, so the template's `sensor.ge_inverter_{geserial}_...` entities name
the serial you set in `geserial`. A template naming a `re:` pattern that has not matched yet when
discovery first runs is not filled in. Your settings are read only that once, so it cannot name a serial
until Predbat next starts with the pattern already matched. Discovery takes the slot over and says so:

```text
Warn: Coordinator: Inverter slot 0: gecloud inverter ce1234g567 is also configured manually in apps.yaml - discovery is taking over this slot
```

A GivTCP inverter also takes over the manual slot whose `givtcp_rest` entry is its own endpoint URL (compared without
surrounding spaces or a trailing `/`). On a REST-only install the template's `{geserial}` entities never resolve, so the URL is
the only thing naming the inverter:

```text
Warn: Coordinator: Inverter slot 0: givtcp inverter at http://192.168.1.10:6345 is also configured manually in apps.yaml - discovery is taking over this slot
```

A cloud inverter whose own entities are named by its account rather than a serial (SolaX Cloud's plant id, Enphase's
site id) also takes over the manual slot whose entities name that account id, looked for much as a serial is
(casefolded, six characters or more, in a per-inverter entry) but only as a whole word, so `220712` is not found inside
another inverter's serial `2207120345`. This is how an older hand-written or saved copy of the
cloud configuration is recognised. An account id counts only when exactly one discovered inverter reports it, so an
account covering several devices never takes a slot over. Only the integrations whose entities are named this way use it
(SolaX Cloud and Enphase today); another integration's account or station id never takes a slot over:

```text
Warn: Coordinator: Inverter slot 0: enphase account id 4815162 is also configured manually in apps.yaml - discovery is taking over this slot
```

So an install still carrying the `givenergy_cloud.yaml` template bindings for its own serial ends up
configured exactly as one with no template at all - except for a kept setting such as
`inverter_mode`, where your value stays. Any other manual slot naming the same serial (or account id) is cleared,
with its own warning. The serials are looked for in your settings as they were before discovery first
wrote anything, so a slot taken over or cleared stays that way on every later pass. A manual inverter
that shares no serial, URL or account id with a discovered one is never changed.

### A slot with no inverter_type

A slot with controls but no `inverter_type` is not a manual slot: it is free, and a discovered
inverter can take it. If one is left empty below a configured inverter, the coordinator warns:

```text
Warn: Coordinator: Inverter slot 1 is empty below a configured inverter - it has no inverter_type and Predbat will stop on it
```

Predbat no longer assumes `GE` for a missing `inverter_type`, so that slot stops the cycle with
`inverter_type is not set in apps.yaml`, or, while an inverter component is still starting,
`inverter_type is not set yet - waiting for <component> to configure this inverter`.

When a device that held a slot is no longer reported - for example GE Cloud dropping a device that has
been silent for more than five days - the slots compact (see Slots above), so discovery leaves no hole of
its own. The one empty slot that can remain is your own: an `apps.yaml` slot with no `inverter_type`
below a slot you configured by hand, once the inverter discovery placed there has gone. It gets the
warning and errors above; give it an `inverter_type` or remove it.

### One inverter, two components

When two components that discovery configures report the same inverter - records sharing a serial, or a Gateway record and the
inverters behind it - discovery configures it once, from one of them:

- A record that describes how the hardware is driven more completely wins: an EMS record over a Gateway record over a plain
  inverter record, since driving the inverters behind an EMS or Gateway directly would fight it.
- Then the local connection (`connection: local`, GivTCP) over the cloud (GE Cloud).
- A GivEnergy EMS or Gateway record is taken to front every GivEnergy inverter on the site (a GivEnergy inverter beside an EMS
  but not behind it is not supported automatically), and never an inverter of another brand: a Fox or Solis inverter on the
  same site is configured by its own component.

The other records wait on standby: they are not configured, and they are listed under `observations.bindings.standby` with the
source configuring that inverter instead and the slot it uses. The log says so once:

```text
Coordinator: inverter slot 0: ce1234g567 is reported by givtcp (local) and gecloud (cloud) - configured from givtcp
Coordinator: inverter slot 0: ce1234g567 is reported by givtcp as direct but by gecloud as ems - configured from gecloud, givtcp cannot drive it as ems yet
```

An inverter keeps its slot when the source configuring it changes. GivTCP records carry their endpoint URL as
`hardware_ids.rest_url`, which is how a manual `givtcp_rest` slot is matched.

### The bindings in the catalogue

The result of each pass is in the catalogue as `observations.bindings`, and every inverter record that
has a slot carries a `slot` field (abridged here):

```yaml
observations:
  bindings:
    inverters:                  # the index in this list is the slot
      - slot: 0
        origin: manual          # manual | discovered | free
        inverter_type: SolisCloud
        settings: {charge_rate: {entity_id: number.solis_charge}}
      - slot: 1
        origin: discovered
        source: gecloud
        device_id: gecloud:ce1234g567
        inverter_type: GEC
        serials: [ce1234g567]
        settings: {charge_rate: {entity_id: number.predbat_gecloud_ce1234g567_battery_charge_power, access: rw}}
    site:
      settings: {battery_temperature_history: {entity_id: sensor.predbat_gecloud_ce1234g567_battery_temperature, access: r}}
      extras: {}                # summed-setting entries that belong to no slot
```

### The hybrid setting

Predbat's `inverter_hybrid` switch says whether your inverters are hybrids (PV on the inverter's own DC
inputs) rather than AC coupled. Discovery sets it from the inverter records' `hybrid` field, counting
only components whose automatic configuration is on (their report carries `automatic: true`) and only
the inverters they drive (records with an `inverter_type`; PV-only devices do not count):

- any inverter reported as not hybrid (`hybrid: false`) turns the switch **off**;
- otherwise, any inverter reported as hybrid (`hybrid: true`) turns it **on**;
- otherwise, when no inverter says either way, the switch is left as it is.

[`inverter_hybrid_override`](apps-yaml.md#inverter_hybrid_override) in `apps.yaml` comes first: a single value holds the switch
at that value and the records are not read, and a per-inverter list replaces the verdict of the inverter in each slot it gives
`true` or `false` for (named `inverter_hybrid_override[<slot>]` in the log), including an inverter you configured by hand, before
the rule above runs.

The rule runs whenever a component's report changes, whether or not that component hands its slots to
discovery, and it writes only when the switch differs from its result. A change is logged once, naming
the inverters that decided it:

```text
Coordinator: inverter_hybrid set off - gecloud:fd2445g166 reports it is not a hybrid inverter
```

If you turn the switch back yourself, the next change in a report sets it again (including after every restart,
since each restart files a fresh report).
An inverter whose report stops giving `hybrid` keeps the last value it gave while its component still reports it,
so a reply that briefly lacks the model does not flip the switch; an inverter that leaves the report no longer counts.
A write that fails is logged as `Warn: Coordinator: could not set inverter_hybrid: <reason>` and tried again on the next
change.

Discovery is the only writer: the components that used to set `inverter_hybrid` themselves (GE Cloud,
Gateway, AlphaESS, Sigenergy and Teslemetry) no longer do. Each component reports `hybrid` only from
evidence it has:

| Component | Evidence | `hybrid` |
| --- | --- | --- |
| GE Cloud, GivTCP, Gateway | the GivEnergy model name (GE Cloud's device model, GivTCP's `Invertor_Type`, the Gateway's `inv.model`). An `ems` or `gateway` record - GE Cloud's or the Gateway hub's - is always `false`, since a GivEnergy Gateway fronts All-in-Ones or AC3s and an EMS AC-coupled inverters; a directly connected unit is judged from its own model | `true` for a model containing `hybrid` (checked first); otherwise `false` for a model containing `ac` or `aio`, or any spelling of all-in-one, and `true` for an `HY` model token such as `GIV-HY5.0`, `GIV-3HY-11` or `ALPS HY-6.0-GL`; unknown otherwise - no model, a coordinator's own model (`gateway`, or `ems` as a whole word), a PV-only unit, a Polar (not supported), or a name that is not a model class (for example a Gateway hub reporting its network-scan name, `GivEnergy WJ2330G027`), so the switch keeps your value |
| AlphaESS | its AC-coupled detection, per serial | `false` when AC coupled, `true` when hybrid; the last decided verdict is held (and cached with the ratings), so an undecided reading never changes it |
| Sigenergy | its AC-coupled detection from the lifetime totals, per system | `false` when they show PV only from a third-party inverter, `true` when they show PV on the Sigenergy inverter's own strings; unknown while undecided (no PV history yet) |
| Teslemetry | `teslemetry_hybrid`, then the model | your `teslemetry_hybrid` when set; otherwise `true` for a Powerwall 3 and `false` for anything else, including an unknown model |
| Hanchu | the AC-coupled field (`bypMeterSwitch`) | `false` when it says AC coupled, else `true` when the field is present |
| Enphase | AC batteries | `false` when the site reports AC batteries (`hasEncharge` / `hasAcb`); unknown otherwise |
| SolaX | the residential model code (a commercial unit's code says nothing) | `false` for the AC models (X1-AC, A1-AC-G2), `true` for the Hybrid models; unknown otherwise |
| Solis | the `machine` range | `true` for EH and RHI, `false` for EA and RAI; unknown otherwise |
| Fox | `deviceType` / `productType` | `false` for AC1 and AC3, `true` for H1, H3 and KH; unknown otherwise, or when the two disagree |
| Growatt | the device model | `true` for SPH, `false` for SPA; unknown otherwise |
| Deye, Sunsynk | none - their APIs give no signal | unknown |

A component counts only while its automatic configuration is on, so with GE Cloud, GivTCP, Hanchu,
Enphase, SolaX, Solis, Fox or Growatt in automatic mode, or the Predbat Gateway (unless `gateway_display_only` is set),
the inverter now sets `inverter_hybrid` - from its model, or for Hanchu its AC-coupled field. GivTCP's automatic configuration (`givtcp_automatic`) is on by
default, so a GivTCP install now has the switch set from its `Invertor_Type`. A value you set by hand is put
back on the next changed report (including after every restart); set [`inverter_hybrid_override`](apps-yaml.md#inverter_hybrid_override) to manage the switch
yourself - a single value holds it, a per-inverter list stands in for what chosen inverters report.

### The invert settings

`battery_power_invert`, `grid_power_invert` and `load_power_invert` tell Predbat to flip the sign of
the matching power sensor. For every discovered slot discovery writes each one from that slot's
record: `true` where the record marks the `battery_power`, `grid_power` or `load_power` entity
`invert: true`, otherwise `false`. They are lists indexed by slot, like the other per-inverter settings.
GE Cloud marks nothing inverted, so it now writes an explicit `false` per slot where the old
configuration left these keys unset - which Predbat reads the same way, and which the comparison with
the old configuration treats as matching.

Discovery owns these settings on its slots, so a value you set in `apps.yaml` is replaced there: a
single value counts for every slot, a list entry for its own slot. When your value differs from what
discovery writes, it says so once:

```text
Warn: Coordinator: Inverter slot 0: grid_power_invert is True in apps.yaml but gecloud inverter gecloud:ce1234g567 needs False - discovery sets it; remove it from apps.yaml
```

If you also have a manual inverter and gave a single value, that value is your manual inverter's
too, so removing it would flip that inverter's sign. The warning then tells you to give the setting as a
list with one entry per inverter instead, such as `grid_power_invert: [true, false]`, keeping your
manual inverter's value at its slot.

Manual slots keep what `apps.yaml` gives them. A single value (not a list), as some templates write
it, still applies to every manual inverter. An invert setting also follows the setting it describes:
where `battery_power`, `grid_power` or `load_power` is skipped, or kept with your own `apps.yaml` value
for that slot, the entity is yours, so its invert setting keeps your entry rather than the record's.

### GE Cloud Data and `ge_cloud_serial`

GE Cloud no longer sets `ge_cloud_serial` or changes `ge_cloud_data`. The GE Cloud Data component
(`ge_cloud_data`) works out for itself what to download:

- **Its serial** is your `ge_cloud_serial` when you set one; otherwise it takes it from GE Cloud's
  inverter records - the record in the lowest slot, or the first reported when GE Cloud is not
  configuring the inverters, using its first battery when it is a gateway and its own serial otherwise,
  which is the battery the old configuration chose. It looks the serial up
  before each download, so a GE Cloud report that arrives after GE Cloud Data starts is still used.
  Only when there is neither your setting nor a serial from GE Cloud after its first ten minutes does
  it log `GE Cloud Data has no serial to download history for`.
- **When GivEnergy Cloud Direct reports a GivEnergy EMS** (a GE Cloud record with `composition: ems`) it
  declines to run, logging
  `GECloud: GE Cloud Data is not used behind a GivEnergy EMS - skipping the history download` once,
  and Predbat takes its load history from `load_today`, exactly as if `ge_cloud_data` were off. It
  resumes by itself when the EMS is no longer reported. Your `ge_cloud_data` setting is never changed.

### Checking it against the old configuration

After a pass that changed one of its slots, GE Cloud compares what discovery wrote with what its old
automatic configuration would have written, and logs `Info: GECloud: discovery configuration matches
the previous automatic configuration` when they agree. A difference it expects is logged at `Info`
with its reason: the pause and discharge-target controls, which discovery binds only for an inverter
that has the register while the old code bound them for every inverter when any had it; `givtcp_rest`,
which the old code deleted outright and discovery clears only in its own slots; and a user-kept or
(behind an EMS) placeholder setting. A skipped setting is not compared at all. An inverter the old
configuration would have configured but discovery gave no slot is a `Warn: GECloud: discovery gave
inverter N (<serial>) no slot ...` line. Anything else is a `Warn: GECloud: discovery set ...`
line, and worth a bug report.

Fox Cloud does the same, logging `Fox API: discovery configuration matches the previous automatic
configuration` when they agree and a `Warn: Fox API: discovery ...` line for each difference. It
compares `pv_today`, `pv_power` and the energy totals by what they count rather than their order:
everything the old configuration counted must still be there, and an entity listed twice is a
warning because it would be counted twice. Entries beyond the old configuration's, such as your own
extras or another component's inverters, are not differences. It also warns about an inverter you
configured by hand as `FoxESS` or `FoxCloud` beside the ones discovery configures, which is usually
the same inverter left over from the Fox Modbus template.

Solis Cloud does the same again, logging `Solis API: discovery configuration matches the previous
automatic configuration` or a `Warn: Solis API: discovery ...` line per difference. A slot power cap
you set in `apps.yaml` is yours and is not compared; `battery_power_invert` is compared as on or off,
as the old configuration wrote the text `True`. An inverter whose details Solis Cloud has not returned
yet is one `Info` line, since it joins the PV totals once they are read. It warns about an inverter
you configured by hand as `GS`, `GS_fb00`, `solis_rc` or `SolisCloud` beside the ones discovery
configures, usually the same inverter left over from a Solis Modbus template.

The PredBat Hub does the same, logging `GatewayMQTT: discovery configuration matches the previous automatic
configuration` or a `Warn: GatewayMQTT: discovery ...` line per difference. A value of yours that was kept
is an `Info` line, and the energy totals and `pv_power` are compared by what they count rather than their
order. A unit the hub starts reading later takes the next free slot while Predbat runs, where the old
configuration re-sorted every slot by serial at once; after a restart the hub's units are placed in serial
order again, so a per-slot list in `apps.yaml` applies to the restart's order. The hub finds each unit's slot
from discovery, so its rate caps and the inverters it tells the hub Predbat drives follow the unit. The `ems_total_*` settings are no longer written, as nothing
reads them; the sensors are still published.

SolaX Cloud does the same, logging `SolaX API: discovery configuration matches the previous automatic
configuration` or a `Warn: SolaX API: discovery ...` line per difference. `battery_power_invert` is compared as on
or off, as the old configuration wrote the text `True`, and `battery_temperature_history` only when SolaX holds the
lowest discovered slot. A hand-written `SolaxCloud` slot whose entities name the plant id is taken over (see
Takeover above). It warns about any other inverter you configured by hand as `SX4`, `SOLAX` or `SolaxCloud` beside
the plants discovery configures, usually the same inverter left over from the SolaX Modbus template.

Enphase does the same, logging `Enphase: discovery configuration matches the previous automatic configuration` or a
`Warn: Enphase: discovery ...` line per difference. `pv_today` and `pv_power` are not compared under
`enphase_automatic_ignore_pv`. A hand-written `EnphaseCloud` slot whose entities name the site id, such as an older
automatic configuration saved into `apps.yaml`, is taken over (see Takeover above). It warns about any other inverter
you configured by hand as `EnphaseCloud` beside the site discovery configures: if it is the same system, remove it,
or it is counted and driven twice. A battery site without charge-from-grid or discharge-to-grid scheduling is still reported to discovery, but
Enphase does not hand it over, so nothing is configured for it.

Growatt does the same, logging `Growatt: discovery configuration matches the previous automatic configuration` or a
`Warn: Growatt: discovery ...` line per difference. An `export_limit` you set in `apps.yaml` is yours and is an `Info`
line, and the energy totals are compared by what they count. A hand-written slot whose entities name an inverter's
serial is taken over; it warns about any other inverter you configured by hand as `GrowattCloud`.

Teslemetry does the same, logging `Teslemetry: discovery configuration matches the previous automatic configuration`
or a `Warn: Teslemetry: discovery ...` line per difference. A `soc_max`, `battery_rate_max`, `inverter_limit`,
`export_limit` or `battery_min_soc` you set in `apps.yaml` is yours, as before, and so is `battery_export_permitted`
now: each is an `Info` line. No Tesla entity names the Powerwall's serial or site id, so a slot you configured by hand
as `TESLA` is never taken over, even one naming Teslemetry's own `predbat_teslemetry_*` entities. It warns about each:
Teslemetry drives one site, so that slot is almost certainly the same Powerwall, counted and driven twice until you
remove it from `apps.yaml`.

## What is, and is not, redacted

Only **credentials and email addresses** are kept out of the catalogue. Everything else a component
reports is published exactly as reported (maintainer decision, 2 Nov 2026):

- **Never included:** a password, an API key, a token or any other field whose name reads as a
  credential (`api_key`, `password`, `token`, ...). Validation refuses such a field outright,
  wherever it is nested, so it never reaches the assembled catalogue.
- **Removed:** an email address, wherever a component put it - a value, an entity id, a dict key -
  is replaced with `<email>` in the debug dump, the web page and `sensor.predbat_discovery`. Only
  the raw web view (`?raw=1`) shows it.
- **Readable:** every identifier - hardware serials, MPANs, account numbers, site, plant and system
  ids, charger ids, Intelligent device ids - along with location fields, firmware, models, tariff
  and product codes, and entity ids. Identifiers are what make a record useful: they let you match
  it to your own hardware and dashboard, and they are what anything configuring Predbat from the
  catalogue needs to re-bind an entity. Earlier versions replaced account identifiers with `#`
  tokens; they no longer do.

Bear that in mind before attaching a dump to a public issue: it carries your serial numbers, MPAN
and account ids.

## For developers: the report schema

A component describes what it found by implementing `build_discovery()`, returning a plain dict:

```python
def build_discovery(self):
    return {
        "automatic": self.automatic,   # whether THIS component wired apps.yaml to what it found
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
| `capabilities` | `true`/`false` for the seven behaviour keys of an inverter definition (`support_charge_freeze`, `support_discharge_freeze`, `support_feedin_first`, `can_span_midnight`, `charge_discharge_with_rate`, `charge_control_immediate`, `target_soc_used_for_discharge`) and the optional `reserve_above_soc_charges_from_grid`, `reserve_full_only_above_80` and `reserve_via_discharge_rate`; and a positive whole number of minutes for `min_export_minutes` |
| `account_ids` | Any scalar: an identifier that names your account or site rather than hardware (an MPAN, an account number, a site id) |
| `functions` / `flags` / `effects` | Lists of short lowercase tokens |

A value that does not fit its container's declared type is silently **dropped**, not coerced and
not raised as an error - a string offered to `ratings`, or free text over 64 characters offered to
`info`, simply never reaches the assembled catalogue. The one key typed differently inside its container is
`min_export_minutes` in `capabilities`: it takes a positive whole number, and `true`/`false` or any other value is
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
feeds the `inverter_hybrid` rule (see [The hybrid setting](#the-hybrid-setting)); pass it to
`inverter_record(..., hybrid=...)`. See the design in
`docs/superpowers/specs/2026-09-24-discovery-inverter-record-vocabulary-design.md`.

The structural field `connection` says how the component reaches the device: `local` (its own
connection on your network) or `cloud` (a vendor's cloud API). Every inverter record Predbat drives
must carry it; any other value is dropped with a warning. When two components report the same inverter,
discovery configures it from one of them and prefers the local one (see the design in
`docs/superpowers/specs/2026-12-04-givtcp-discovery-automatic-config-design.md`). Pass it to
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
car already cross-linked (`serves_cars` / `charged_by`).
