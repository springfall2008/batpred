# GivTCP automatic inverter configuration through discovery, and one source per inverter

Status: draft for Trefor's approval, 4 Dec 2026 (revised the same day: EMS sites stay with GE Cloud, GivTCP driving an EMS is a separate change; GivTCP reports its Gateway endpoints as a gateway).

Builds on PR #6188 (`docs/superpowers/specs/2026-11-14-discovery-automatic-inverter-config-design.md`, "piece 3,
first slice"), which moved GE Cloud's automatic inverter configuration into the discovery coordinator. This is
the second slice: GivTCP moves the same way, and the coordinator learns to choose one source when two
components report the same inverter. It depends on #6188 being merged.

## Why

Each component that configures inverters still writes `apps.yaml` args itself, except GE Cloud since #6188.
The direction (Trefor, 14 Nov and 4 Dec 2026) is that the coordinator owns inverter configuration for every
source, and that when more than one source can drive the same inverter, Predbat uses the one that is
working: a local connection when it is healthy, the cloud when it is not. Eventually this applies to every
inverter integration, not only GivEnergy.

GivTCP is the next component because it is GivEnergy's local connection, so with GE Cloud it forms the first
local/cloud pair for the same hardware.

## Goals

1. GivTCP opts in to coordinator configuration, as GE Cloud does after #6188. Its `automatic_config()` stops
   writing inverter bindings and becomes a checker that only logs differences.
2. Inverter records gain two fields, so the coordinator can choose between sources (Trefor picked this,
   approach B below):
   - `connection`: `"local"` or `"cloud"`, how this component reaches the device.
   - `online`: whether this component can currently read the device.
3. When two opted-in components report the same inverter (a shared serial), the coordinator configures one
   slot for it, bound to one source.
   - **PR 1:** local wins.
   - **PR 2:** the source that is online wins, with local preferred when both are. A switch happens only
     after the preferred source has been offline for 10 minutes, and back only after it has been online for
     10 minutes (Trefor, 4 Dec 2026).
4. A manual slot from the GivTCP template is taken over by the GivTCP inverter at that endpoint, so a
   REST-only install is not configured twice.

## Non-goals

- Converting any component other than GivTCP. Others keep their own `automatic_config()`.
- Deleting GivTCP's old automatic configuration code. It stays as the checker until the checker has been
  quiet on real installs, as with GE Cloud.
- Keeping Predbat inverter *n* tied to `givtcp_rest[n]` when an endpoint has not answered (Trefor, 4 Dec
  2026: discovery numbers GivTCP inverters the way it numbers GE Cloud's). See "Numbering" below for why the
  order still holds in practice.
- Filling `online` for every reporter in PR 1. GivTCP and GE Cloud fill it; the rest follow when each gains
  a counterpart source.
- Chargers, cars, meters, and GE Cloud's EV charger.
- GivTCP driving a GivEnergy EMS. The end goal is that GivTCP wins there too, configured as GE Cloud
  configures it, but that is a separate change (Trefor, 4 Dec 2026). This piece only makes sure GivTCP never
  takes over an EMS site in the meantime (see "One device, one slot").
- Persisting slots or source choice across restarts.

## Anti-goals

- An install with `givtcp_automatic: false` must behave as today: GivTCP publishes its entities and
  configures nothing.
- A manual inverter that shares neither a serial nor a GivTCP endpoint with a discovered one must never be
  changed.
- The same physical inverter must never occupy two slots because two components report it.
- A switch between sources must not move the inverter to a different slot.
- Predbat must never drive the inverters behind an EMS or Gateway directly, whichever source is active.
- The checker must never change configuration or component health; it only logs.

## What exists (verified against main + #6188, 4 Dec 2026)

- `Coordinator.allow_automatic(name, skip_settings, keep_user_settings, include_pv_only)` opts a component in;
  `report()` re-runs `configure()` (build bindings, replay into args, run checkers) whenever an opted-in
  component's cleaned report changes. `ComponentBase.allow_automatic_config()` wraps it.
- `bindings.build_bindings()` places records into slots. It treats two records as one device only when they
  share a `device_id`. GivTCP's `device_id` is `givtcp:<serial>` (or `givtcp:<url>` before a serial is known);
  GE Cloud's differs, so the same inverter reported by both gets two slots today.
- A manual slot is one whose `apps.yaml` snapshot has `inverter_type` and a control method (a writable entity,
  a `givtcp_rest` URL or a control service). A discovered record takes it over only when one of its serials
  appears in the slot's bound strings (`slot_serials()`).
- `ComponentBase.refresh_discovery()` rebuilds the report every cycle and files it only when it differs in
  full from the last one filed.
- GivTCP (`givtcp.py`):
  - `build_discovery()` reports one record per answered endpoint, with `entities` built from
    `GIVTCP_RECORD_KEYS` and `hybrid` from the model (#6188).
  - `automatic_config()` writes the bindings itself. It gates several keys fleet-wide (pause, charge-limit
    enable and battery voltage only when every managed inverter supports them), binds
    `battery_temperature` site-wide to the lowest answered endpoint, keeps the user's value for
    `GIVTCP_AUTO_CONFIG_USER_WINS_KEYS` (the four energy-today keys and `export_limit`), skips the power keys
    when `givtcp_rest_power_ignore` is set, and notes an `export_limit` that disagrees with the inverter.
  - It keeps a slot for an endpoint that has not answered (`_per_endpoint_values()`, #5209).
- GE Cloud behind an EMS (`composition="ems"`) reports one record per battery inverter, serial = that
  inverter's, type `GEE`. The control settings are bound to the EMS's own slot registers (charge slot 1,
  discharge slot 1 as idle, export slot 1, charge SoC limit 1), and the site totals and powers are bound to
  the EMS on slot 0 and to 0 on the rest. Behind a Gateway fronting more than one battery it reports one
  record for the Gateway, type `GEC`, with the fronted battery serials in `serials`.
- Predbat's GivTCP component reports one `direct` record of type `GE` per endpoint. It cannot read an EMS
  endpoint. A Gateway endpoint already works: GivTCP serves it in the inverter layout (`processGatewayInfo()`
  in the add-on: power, energy today including load, rates, reserve, target SoC, timeslots, capacity), and
  the docs tell multi-AIO users to point `givtcp_rest` at the Gateway alone so Predbat drives the AIOs through
  it. The Gateway's `Inverters` section lists the AIO serials behind it (`AIO_<n>_Serial_Number`).
- The GivTCP template (`templates/givenergy_givtcp.yaml`) sets `inverter_type`, `num_inverters: 1` and
  `givtcp_rest`, and names entities through `geserial: 're:sensor.givtcp_(.+)_soc_kwh'`, which only resolves
  when GivTCP's own HA integration is installed.

## Approaches to choosing a source (Trefor picked B, 4 Dec 2026)

- **A. The component declares a priority when it opts in.** Small and confined to `bindings.py`, but the
  priority is a component-wide setting rather than a fact in the catalogue.
- **B. Each record says how it connects and whether it is online** (chosen). A vocabulary change touching
  every reporter, the contract tests and the catalogue docs, but the catalogue then shows why a source was
  chosen, and the same rule serves every future local/cloud pair.
- **C. GE Cloud skips devices GivTCP reports.** GivTCP-specific and dependent on component start order.

## Design

### Vocabulary

Two new structural fields on inverter records, added to `inverter_record()`, `validate_report()` and
`docs/discovery-catalogue.md`:

- `connection`: `"local"` or `"cloud"`. Any other value is dropped by validation with a log line. Every
  inverter reporter sets it in PR 1; it is a constant per component (for example GivTCP and the Gateway
  local, GE Cloud and Teslemetry cloud). The builder lists every reporter's value in the docs table.
- `online`: a bool, whether this component holds **fresh** data for this device: its most recent read
  succeeded and the data's own timestamp, where the source gives one, is no older than 10 minutes
  (GivTCP's `Last_Updated_Time`, GE Cloud's status time). A cached reply from GivTCP's REST server or GE
  Cloud's last known status after the device has dropped therefore reads as offline (my call). Absent
  means unknown, and unknown is treated as online.

The coordinator also treats every record of a component that is not alive (`is_alive()` false, or no report
filed for 15 minutes while the component is meant to be running) as offline, whatever its last report said,
because a stopped or crashed component files no further report to say so (my call).

`online` is a bool rather than a "last seen" timestamp (my call): `refresh_discovery()` refiles a report
whenever it differs, so a timestamp would refile every cycle and re-run `configure()` every cycle. A bool
changes only on a transition, and the coordinator records when each transition happened.

The contract tests (`tests/discovery_contract.py`) gain a check that every inverter record carries a valid
`connection`.

### One device, one slot

`build_bindings()` groups driven records from all opted-in sources by shared serial (casefolded, the same
serial set `_record_serials()` already computes, which includes a Gateway record's fronted `serials`). A
group is every record linked by a shared serial, so it can hold several records from one source: a GE Cloud
Gateway record and the GivTCP records of each battery behind it form one group. A group with records from
one source is placed exactly as today. For a group with records from two or more sources:

- One **source** is active: its records in the group are placed as today and their settings are bound.
- The other sources' records are **standby**: not placed and bound to nothing. Each is listed in the bindings
  with the slot it shadows, so the catalogue and the log can say why it is not configured.
- A source may only be chosen if its records describe the hardware the way the group's most complete
  description does: a `direct` record cannot stand in for an `ems` or `gateway` one, because direct control of
  the inverters behind an EMS or Gateway fights it. GivTCP reports its Gateway endpoints as `gateway` (below),
  so local wins there as anywhere else. It cannot report an EMS until the separate EMS change, so GE Cloud
  stays active behind an EMS and GivTCP's records there are standby, with an Info line saying GivTCP cannot
  drive the EMS yet (my call).
- Within one source the same rule applies: a GivTCP endpoint for an AIO behind a GivTCP Gateway endpoint that
  fronts two or more AIOs is standby, because the Gateway drives it. A Gateway with one AIO is never driven
  (see "GivTCP's records"), so there the AIO's endpoint is the one used. That is what the docs already tell users to set up by hand (my
  call).
- Among the sources allowed, PR 1 picks by `connection`: local before cloud, then by source name for a stable
  result.
- The slots belong to the group, not to one record: stickiness is keyed by each record's serials, so when the
  active source changes, a device keeps its slot index and only its settings are replayed. Where the two
  sources describe the same hardware with the same composition they report the same number of records, so
  the slot count does not change on a switch.
- One Info line per group when it forms: `Inverter slot N: <serial> is reported by givtcp (local) and gecloud
  (cloud) - configured from givtcp`.

A record with no serial (GivTCP reports `givtcp:<url>` until it has read one) is placed on its own and never
grouped. GivTCP reads the serial with its first data, so this only lasts until the next report; when the
serial arrives the record joins its group and, if it was placed separately, its slot is released and the
group's slot is kept (my call).

The checker of a standby component skips its standby records and logs one Info line saying which source
configures them, instead of warnings for every setting.

`inverter_hybrid`'s any-false-wins rule is unchanged and still reads every record, active or standby.

### Failover (PR 2)

The coordinator keeps, per source and device, the time `online` last changed (from the reports it receives).
The active record of a group is chosen as:

1. Among records that have been online for at least 10 minutes (or are online with no recorded transition,
   such as at startup), local before cloud.
2. If none qualifies, the current active record stays active while it is online. Otherwise the record that
   has been online longest becomes active.
3. The current active record is replaced only when it has been offline for 10 minutes and another record
   in the group is online.

Only sources allowed by the composition rule above take part, so behind an EMS GivTCP is never a failover
target in this piece; behind a Gateway the failover is Gateway to Gateway.

So a source that blinks for under 10 minutes causes no switch, and the preferred local source takes the slot
back only after 10 minutes of being online again. Each switch logs one Warn line naming the inverter, the
slot and both sources.

`configure()` only runs when a report changes, so the 10-minute timers need a regular trigger: the
coordinator re-evaluates groups from Predbat's main loop at least every 5 minutes. The builder chooses the
call site, which must not replay anything when no choice changed.

Neither threshold is configurable in this piece.

### GivTCP's records

`build_discovery()` additionally sets `connection="local"` and `online`, true when that endpoint's last
poll returned data. GivTCP keeps reporting a record for an endpoint that answered earlier and has since
stopped, with `online` false, so the slot is kept and PR 2 can fail over. It reports nothing for an
endpoint that has never answered (unchanged).

A Gateway endpoint (`Invertor_Type` `Gateway`) fronting two or more AIOs is reported as GE Cloud reports a
Gateway: `composition="gateway"`, the AIO serials behind it in `serials`, `hybrid` left out (its own type says
nothing about the AIOs, as today). Its entities are unchanged.

A Gateway with one AIO behind it cannot control it: the AIO must be driven directly (Trefor, 4 Dec 2026), as
`docs/apps-yaml.md` already tells users. GivTCP still reports that Gateway in the catalogue, but as a record
that is never driven: it takes no slot, binds nothing and never joins a group as a candidate. The AIO's own
endpoint is reported as `direct`, as today, and groups with GE Cloud's `direct` record for the same AIO (GE
Cloud also polls the battery, not the Gateway, in this case). If no GivTCP endpoint answers for the AIO, GivTCP
logs one Warn naming the Gateway and saying to add the AIO's endpoint to `givtcp_rest`; GE Cloud, if
configured, drives the AIO meanwhile. The builder chooses how a record is marked as not driven.

Each record also carries the endpoint's `givtcp_rest` URL as a match key for manual slots (next section).
The builder chooses where the URL sits in the record. It must not be published where the catalogue's
redaction would treat it as a credential.

### `givtcp_rest` is configuration, not a binding

The coordinator never writes `givtcp_rest`, at any slot (my call; this amends #6188's replay rule, which clears it
at every discovered slot). `inverter.py` no longer reads it; what reads it is component startup and
`components.restart()`, from the live args, to enable GivTCP and number its endpoints. Clearing it would
disable GivTCP or renumber its endpoints (`givtcp_<n>` entity names) on the next restart, and after a PR 2
failover to GE Cloud it would stop GivTCP ever taking the slot back. It is removed from the replay's owned
settings and kept in the manual-slot control-method test.

### Manual GivTCP slots

A manual slot is taken over by a GivTCP record when the slot's `givtcp_rest` entry in the `apps.yaml` snapshot
equals that record's endpoint URL (compared after trimming whitespace and a trailing slash), as well as by
the existing serial rule. This covers the template on a REST-only install, where `geserial` never resolves
and no serial appears in the slot. The takeover warning names the URL when that was the match.

### Numbering

With the decision above, GivTCP inverters take the lowest free slot in the order GivTCP files them, which is
endpoint order, and keep it for the life of the process. In practice the numbering only differs from
`givtcp_rest` order when an endpoint has not answered at startup, and only until a restart with all
endpoints answering. A template install with one manual slot per URL keeps the URL order through the
takeover rule above. The `#5209` behaviour that bound an unanswered endpoint's future entities to its
index goes away; the slot of an unanswered endpoint in a template install stays as the user's manual slot
until the endpoint answers.

### GivTCP opting in

`automatic_config()` is split as GE Cloud's was:

- `_legacy_bindings()`: today's body from the fleet sizing down to the last `set_arg_auto`, made synchronous
  and pure, returning `{setting: value}`. It reads nothing it does not read today.
- The live part, when `self.automatic` is set: `allow_automatic_config()` with
  - `keep_user_settings=GIVTCP_AUTO_CONFIG_USER_WINS_KEYS`,
  - `skip_settings` = the power keys when `givtcp_rest_power_ignore` is set,
  - `include_pv_only=False`,
  then file the report at once (`refresh_discovery()`), as GE Cloud does, so args are bound before the cycle
  reads its entities.
- What is not an inverter binding stays live: the `export_limit` mismatch note and the log lines.
- With `self.automatic` false: no opt-in, no writes, the existing Info line.

`check_automatic_config(slots)` recomputes `_legacy_bindings()` and compares, per logical inverter, with the
slot the coordinator gave it, as GE Cloud's checker does. A `GIVTCP_KNOWN_DIFFERENCES` table, each entry with
its reason, logs at Info instead of Warn:

- `pause_mode`, `pause_start_time`, `pause_end_time`, `charge_limit_enable`, `battery_voltage`,
  `discharge_target_soc`: the legacy code gates them on every inverter in the fleet, the record on this
  device (spec D10). The record is right.
- `inverter_type`/`num_inverters` and per-slot settings at an unanswered endpoint's index: the legacy code
  kept that slot; discovery does not (Numbering).
- Settings in `skip_settings`.

Anything else is a finding and stays a Warn until the record builder or the coordinator is fixed.

### GE Cloud

GE Cloud's records gain `connection="cloud"` and `online`, true when the device's last status read
succeeded. Nothing else in GE Cloud changes. When GivTCP is active for the same inverter, GE Cloud stays
running (history, EV charger, its own entities) and its records are standby.

### Errors

As #6188: `configure()` never raises, a failed pass is logged and undone. A record with an invalid
`connection` is still placed, as if it had none, and sorts after local and cloud.

## Testing

Unit tests for the vocabulary, grouping and failover rules in `tests/test_bindings.py` and
`tests/test_coordinator.py`, and the GivTCP split and checker in `tests/test_givtcp_component.py`.

### Acceptance tests

1. GivTCP template, REST-only, one inverter: slot 0 is taken over by URL, `num_inverters` is 1, and the
   checker logs only known differences.
2. Two GivTCP endpoints both answering: slots 0 and 1 in endpoint order.
3. GivTCP and GE Cloud direct both automatic for the same inverter: one slot, bound to GivTCP's entities;
   GE Cloud's record is standby; one Info line; GE Cloud's checker logs no warnings.
4. `givtcp_automatic: false`: the coordinator configures nothing for GivTCP and entities are published.
5. `givtcp_rest_power_ignore: true`: the power keys are untouched.
6. A user-named `load_today` sensor in `apps.yaml` is kept.
7. Every inverter reporter's record carries a valid `connection` (contract test).
8. PR 2: GivTCP offline for 10 minutes with GE Cloud online: the slot rebinds to GE Cloud's entities at the
   same index, with one Warn. GivTCP back online for 10 minutes: it rebinds to GivTCP. Offline for 9 minutes:
   no switch.
9. PR 2: both offline: the active record stays, no switch, no warning beyond the component's own.
10. PR 1: GivTCP `direct` records and GE Cloud `ems` records for the same inverters: GE Cloud is active and
    configures the slots as today, GivTCP's records are standby, one Info line.
11. PR 2: in test 10, GE Cloud offline for 10 minutes: no switch to GivTCP.
12. PR 1: a GivTCP Gateway endpoint fronting two AIOs and GE Cloud's Gateway record for the same site: one
    slot, bound to GivTCP's Gateway entities; GE Cloud standby.
13. PR 1: a GivTCP Gateway endpoint fronting two AIOs plus a GivTCP endpoint for one of them: one slot, from
    the Gateway; the AIO endpoint's record is standby.
14. PR 1: a GivTCP Gateway endpoint fronting one AIO plus the AIO's endpoint: one slot, bound to the AIO's
    entities; the Gateway takes no slot. With GE Cloud also configured: still the AIO through GivTCP.
15. PR 1: a GivTCP Gateway endpoint fronting one AIO and no AIO endpoint: no GivTCP slot, one Warn naming the
    Gateway.

## Delivery

- **PR 1:** vocabulary (`connection` for every reporter, `online` for GivTCP and GE Cloud), grouping with
  local-wins, the manual GivTCP slot rule, GivTCP opt-in and checker, docs.
- **PR 2:** failover with the 10-minute rule and its periodic re-evaluation.

## Documentation

`docs/discovery-catalogue.md` (the two fields, the per-reporter `connection` table, standby records),
`docs/components.md` (GivTCP is configured by discovery; using GivTCP and GE Cloud together),
`docs/apps-yaml.md` (`givtcp_automatic`), and a release-note line that the slot of an unanswered GivTCP
endpoint is no longer held.

## Left to the builder

- Where the endpoint URL sits in the record, and the private helper names.
- The call site for the periodic re-evaluation in PR 2.
- Each reporter's `connection` value, listed in the docs.
- Task order. Suggested: vocabulary and contract test; grouping; manual URL takeover; GivTCP split, opt-in
  and checker; acceptance tests; docs; then PR 2.

## Open follow-ups, not in this piece

- GivTCP driving an EMS, so it wins there too. The GivTCP add-on already serves and writes an
  EMS (`read.py` `processEMSInfo()`, `write.py`, checked at b6a3ba8); what needs a real site is how load today
  is derived, whether each inverter behind the EMS also has its own GivTCP endpoint, and the value formats.
- `online` for the other reporters, as each gains a local/cloud counterpart (Gateway with GE Cloud, Fox
  local with Fox Cloud, Solis, and so on).
- Making the 10-minute thresholds configurable, if real installs need it.
- Persisting the slot map and source choice across restarts.
