# Discovery automatic configuration: rollout roadmap

The checklist for moving automatic inverter configuration into the discovery coordinator. It lists what
is left, in the order we intend to do it. Each item becomes its own spec and plan when we start it; this
file is the index, and is ticked off as PRs merge.

State on `main` at 50b002c8 (5 Dec 2026).

## Done

- [x] Record vocabulary and the catalogue (#5228, #5917, #5924, #5928-#5936): 23 of 33 components report.
- [x] GE Cloud configured through discovery (#6188).
- [x] GivTCP configured through discovery; one source per inverter, ranked EMS > Gateway > direct, then
      local before cloud (#6514).
- [x] `inverter_hybrid` left alone when a GivEnergy model names neither hybrid nor AC (#6515).
- [x] Fox Cloud configured through discovery; `extra_entities` for metered third-party generation (#6517, #6518).
- [x] Solis Cloud configured through discovery; the coordinator writes the tuning a record reports, and
      the user's value wins (#6523).
- [x] The coordinator keeps the user's `apps.yaml` value for any per-inverter setting a record does not bind,
      and a component names only what it resets (`reset_settings`) (#6530). Converting a component no longer
      needs a per-component list of settings to keep.

## The conversion recipe

Every conversion so far has had the same shape. Each item in sections 1 and 3 is this recipe plus the
component's own exceptions.

1. Keep the old `automatic_config()` writes as `_legacy_bindings()`: the settings it would write, computed
   without writing them.
2. Opt in with `allow_automatic_config(...)` before the first report, passing `skip_settings`,
   `keep_user_settings`, `include_pv_only` and `reset_settings` where they apply.
3. A passive `check_automatic_config()` logs any difference between the coordinator's result and
   `_legacy_bindings()`, and never raises.
4. Acceptance tests run the real component through the real `Coordinator`, and assert that the new
   configuration equals the old one with the checker quiet. They cover single-inverter, multi-inverter and
   PV-only sites, and a site where the user has set values by hand.
5. Writes that are not bindings (`num_cars`, feature switches) stay in the component, unless the coordinator
   already owns them (`inverter_type`, `num_inverters`, `inverter_hybrid`).
6. Docs: the component's section in `components.md`, and the catalogue's list of converted components.
   If the component's entities are named by an account id rather than a serial (as SolaX's plant and Enphase's site
   are), opt in with `match_account_ids=True`: each id one record carries then takes over a hand-written slot whose
   entities name it as a whole word (`bindings.slot_account_ids()`). Check the ids are long enough not to be found by
   chance in another device's entity names. Without it (the default) a record's `account_ids` never take a slot over.
   If the entities carry no serial or account id at all (Teslemetry's `predbat_teslemetry_*`), opt in with
   `match_own_entities=True` instead: a hand-written slot whose per-inverter entry is exactly one of the record's own
   entity ids is taken over (`bindings.slot_own_entities()`).
7. predbat.com: roll out on the alpha ring and compare each site's configuration before and after.

## 1. Gateway (PredBat Hub, `gateway.py`), next

The Gateway has the biggest `automatic_config()` (about 300 lines, 38 bound settings). It already reports
records built from the same choice of units it configures (`build_discovery()` reads
`_inverter_slot_serials`), and `tests/test_gateway.py` checks that `_discovery_entities()` agrees with its
writes. Unlike the others it writes with plain `set_arg`, so it overwrites hand-set values today.

Questions to settle in the spec:

- [x] **Who wins when the user has set a value by hand.** Decided: `apps.yaml` wins for every inverter and site setting (spec D1). Today the Gateway overwrites every bound setting.
      Should it keep overwriting (`keep_user_settings=()`, the record wins), or let the user win for some
      settings, as GivTCP does with `givtcp_user_wins_keys()`?
- [x] **Which settings it resets.** Decided: none; with `apps.yaml` winning they would only clear empty settings (spec D2). Its `reset_settings` should be what it sets to `None` today:
      `idle_start_time`, `idle_end_time`, `charge_rate_percent`, `discharge_rate_percent`, `pause_mode`,
      `pause_start_time`, `pause_end_time`, `discharge_target_soc`. It also writes `soc_max` as `None` at a
      slot with no battery size. `givtcp_rest` is never written by discovery; check whether a stale value
      left over from GivTCP still needs clearing.
- [x] **Two sources for one serial.** Decided: the Hub drives it; pinned by a test (spec D7). Gateway and GivTCP are both `local`, so a tie at the same rank goes
      to the alphabetical source name, which picks `gateway`. Decide whether that is the rule we want, or
      whether the Hub should rank above GivTCP explicitly. Against GE Cloud the Hub wins as the local source.
- [x] **Writes that are not bindings.** Decided: `ge_cloud_*`, `givtcp_rest` and car registration stay in the Hub; `ems_total_*` dropped (spec D5, D6).
  - `ge_cloud_data` and `ge_cloud_direct` are set to False to stop double counting. Should they stay
    component writes, or be decided from the coordinator's view of which source drives the serial?
  - `ems_total_*` (six settings) are written but nothing outside `gateway.py` reads them. Drop them, or keep
    them as component writes?
  - Car registration (`_register_ev_car()`: `num_cars`, `car_charging_*`) stays in the component until
    section 4.
- [x] **When it re-configures.** Unchanged triggers; each ends in opt-in and `refresh_discovery()` (spec D8). `_needs_reconfigure()` (first telemetry, a new usable serial, a slot that
      gains a battery size, a new charger) becomes a `refresh_discovery()` call. Check how a deferred
      configuration (no battery telemetry yet, or a `gateway_inverter_serial` that matches nothing) maps to
      reporting no record.
- [x] **Startup with stored records.** Dropped (maintainer, 21 Dec 2026). `_load_discovery()` keeps each unit's record across restarts. The question was: should
      the Hub report from stored records before the first telemetry, so a restarted engine has
      `inverter_type` straight away instead of assuming GE? That would remove the "no inverter_type is set,
      so GivEnergy is assumed" warning after a restart while the hub is offline.
- [ ] Read the open draft #5526 ("Compose physical inverter mappings and fence selected gateway sinks")
      before starting, in case it overlaps.

Work:

- [x] Spec: `docs/superpowers/specs/2026-12-05-gateway-discovery-automatic-config-design.md`.
- [x] Split `automatic_config()` into choosing the units (it keeps setting `_inverter_slot_serials`,
      `_pv_only_serials`, `_suffix_to_serial`, `_configured_*`) and `_legacy_bindings()`.
- [x] Opt in, and add the checker. Also found and fixed: rate caps and commanded serials now follow the coordinator's slots.
- [x] Cases for acceptance tests:
  - one AIO;
  - two or more AIOs behind a Gateway (the Gateway drives them);
  - a Plant EMS;
  - a battery inverter plus a PV-only inverter, with and without `gateway_inverter_serial`;
  - `gateway_shared_ct`;
  - `gateway_integrate_power`;
  - a listed inverter the hub is not reading;
  - `gateway_display_only` (configures nothing);
  - the Hub plus GivTCP for the same serial;
  - the Hub plus GE Cloud for the same serial.
- [x] Docs: the catalogue's Automatic configuration section and `components.md`'s list of converted components.
- [ ] predbat.com alpha rollout. Hub sites include Gateway-plus-AIO and EMS layouts; compare the
      configuration before and after on each.

## 2. GivTCP part 2: switching to a backup source for one serial

Agreed as the follow-up to #6514, with no spec written yet.

Held until batch C (section 3) is done (maintainer, 21 Dec 2026). A Hub that has lost its cloud link runs its
last plan itself, so switching away from it could leave two controllers driving one inverter.

- [ ] Spec: switch from the active source when its records go `online: false`, waiting 10 minutes before
      switching either way.
- [ ] A liveness check in the coordinator, and re-evaluation on a timer as well as on a report.
- [ ] Test cases: a GivTCP outage moves control to GE Cloud and back, and a short drop does not switch.
      Once section 1 lands, also test the Hub against GivTCP.

## 3. The other cloud integrations

Each one already reports records and still writes `set_arg_auto` itself. The settings the coordinator
already binds are listed first, then each one's extras.

| Component | Bound settings | Extras the conversion has to place |
|-----------|---------------:|------------------------------------|
| AlphaESS | 24 | `car_charging_energy`/`car_charging_power` (a charger, section 4) |
| Deye | 22 | none; see 6(a) first |
| Sunsynk | 24 | `soc_max_fallback` (already in `WRITTEN_TUNING`) |
| Hanchu | 24 | `inverter_reserve_max`, which is not a binding setting (placed: a device limit, `LIMITED_SETTINGS`) |
| Growatt | 23 | none |
| Enphase | 23 | none |
| Sigenergy | 26 | `inverter_limit_charge`/`inverter_limit_discharge` (in `WRITTEN_TUNING`); `car_charging_energy` |
| SolaX | 27 | `battery_temperature_history` (a site setting, already handled) |
| Teslemetry | 23 | `battery_export_permitted` (in `WRITTEN_TUNING`); `battery_min_soc`/`soc_max` written with `overwrite` |
| `dummy_inverter` | - | test fixture; convert last or leave |

- [x] Batch A, closest in shape to Fox and Solis: SolaX (#6558), Enphase (#6560), Growatt (#6564); hand-written cloud slots
      named by an account id are taken over (#6561), for a component that opts in with `match_account_ids`.
- [x] Batch B, with tuning: Sigenergy, Teslemetry, Sunsynk (spec docs/superpowers/specs/2026-12-08-discovery-batch-b-design.md).
- [x] Batch C, after 6(a): Deye, AlphaESS, Hanchu (`inverter_reserve_max`: each inverter gets the lower of its own limit and the user's value; spec
      docs/superpowers/specs/2026-12-21-discovery-batch-c-design.md).
  - [x] Deye.
  - [x] AlphaESS.
  - [x] Hanchu.
- [ ] For each one: the recipe above, and a drift test deriving `reset_settings` (if any) from
      `_legacy_bindings()`.

## 4. Car chargers

Nothing here has been tried on real chargers yet. In particular, a home with both the Hub and GivEnergy Cloud is
needed to show that the Hub's charge point id is GivEnergy Cloud's serial, which is how one charger seen by both is
known to be one car.

- [x] Spec: the coordinator gives out car slots from `chargers`/`cars` records, as it does inverter slots
      (docs/superpowers/specs/2026-12-22-discovery-car-chargers-design.md).
- [x] Move car registration over from the Hub, GE Cloud EVC, myenergi, Wallbox, Hypervolt and Ohme, and the
      energy of the AlphaESS and Sigenergy chargers, which know nothing of a car.
- [ ] The Kraken SmartFlex and Octopus Intelligent cars still set `num_cars` and take the first car numbers themselves.
- [ ] Loose ends in the catalogue: `contested_car_slots` is silent for two charger integrations; the spec
      still lists `car_charging_now`.

Left for later by the spec:

- [ ] A setting to choose which car uses which charger.
- [ ] One charger serving several cars.
- [ ] Matching a charger enrolled with a supplier (Octopus Intelligent, Kraken) to the supplier's car.
- [ ] Saving the car numbers across restarts.

## 5. Devices read their configuration from discovery, not from args

Today the coordinator builds the bindings and then copies them back into args (`replay_bindings()`), and
`inverter.py` reads args: 137 `base.get_arg(..., index=self.id)` calls covering 67 settings. The aim is for
each inverter to read its own binding from the coordinator, so args stop being the way configuration
reaches a device. Cars and chargers then follow the same pattern. This is the "longer direction" from the
14 Nov 2026 design.

What exists to build on: the bindings already describe manual slots as well as discovered ones (built from
args), and each descriptor carries more than an arg does (`access`, `unit`, `format`, `invert`,
`step_percent_of_capacity`). What is missing:

- The coordinator builds bindings only once some component opts in (`Coordinator.configure()` does nothing
  until `allow_automatic()`), so a site configured entirely by hand has none.
- 22 of the 67 settings `inverter.py` reads are not binding settings. Some are per-inverter options
  (`inverter_limit_override`, `set_reserve_min`, `inverter_reserve_max`, `inverter_limit_export`,
  `inverter_limit_charge_dc`, `inverter_battery_rate_min`, `soc_max_nominal`, the update buttons,
  `energy_control_switch`, `mqtt_topic`, `device_id`, `solax_modbus_new`, `charge_time`/`discharge_time`).
  Some are site or global (`inverter_type`, `num_inverters`, `timezone`, `auto_restart`, `set_system_notify`,
  `battery_scaling_last_known`).
- `get_arg` does more than look a value up: entity indirection, attributes, `required_unit`, `{name}`
  templates, regex matches, and overrides from the Predbat UI (`can_override`). The binding reader has to do
  the same, or say which of these it drops.
- Other readers of the same args: `fetch.py` reads the site counters and power sums (`pv_today`,
  `load_today`, `import_today`, `export_today`, `pv_power`, ...), and the web config page, MCP tools and
  debug dumps show args.

TODOs:

- [x] Decided (maintainer, 6 Dec 2026): `apps.yaml` becomes a discovery source of its own. A built-in "manual"
      source files a record for each hand-configured inverter, so `inverter.py` has one route to every inverter's
      configuration, and cars and chargers follow the same pattern. Not a reader that falls back to args: that
      would keep two routes for good. Building the manual record takes over what `get_arg` does for hand
      configuration (entity indirection, templates, `re:` patterns, UI and API overrides).
- [ ] Spec: the reader interface. A proposal to settle in the spec: `base.binding(setting, inverter_id)`
      returns a descriptor, plus `read_binding(descriptor)` that resolves it to a value. Also decide where
      the per-inverter options that are not bindings live: as manual-only binding settings, or a separate
      per-slot options table.
- [ ] The coordinator always builds bindings at startup, from args alone when no component has opted in, so
      a site configured by hand gets the same structure.
- [ ] Move `inverter.py` over one group of settings at a time behind the new reader: live readings, then
      controls, then ratings and tuning. During the move, test that the binding read and the args read agree
      for every slot (a checker, as in the conversions).
- [ ] Use what the descriptors carry instead of guessing in `inverter.py`: units, time formats, invert flags,
      rate steps.
- [ ] Move the other readers over (`fetch.py` site counters and summed settings, `execute.py`), then stop
      replaying the bindings into args. Keep `apps.yaml` as the source of manual bindings.
- [ ] Debug dumps carry the bindings, and `--debug_file` replay rebuilds from them, so old and new dumps both
      replay. Check the `coverage/cases` golden runs still match.
- [ ] Web config page and MCP: show where each setting came from (discovered, manual, user value kept).
- [ ] Cars and chargers, once section 4 gives out car slots: the same reader for `car_charging_*`. `fetch.py`
      has about 27 car reads, with more in `car_charger_control.py`, `execute.py`, `plan.py` and
      `load_ml_component.py`.
- [ ] Then the same for the other per-device lists (iBoost, and any other indexed settings) if they gain
      records.

Order: the reader and "always build bindings" do not depend on sections 1-3, and can start any time.
Stopping the replay into args needs every reader moved first.

## 6. Questions about the record vocabulary

These carry over from #5228 and matter once the coordinator writes the settings.

- [x] (a) Deye and AlphaESS dropped their energy bindings when a poll came back incomplete, while Sunsynk keeps
      them once it has seen them. Under the coordinator that difference makes the configuration flip back
      and forth. Decided (21 Dec 2026): Sunsynk's rule. A total is kept once seen, and bound only when every
      inverter has reported it. Deye, AlphaESS and Hanchu follow it.
- [ ] (b) `inverter_definition` reads the battery level in kWh first (`soc_kw`), but `inverter.py` reads the
      percentage first (`soc_percent`). Make them agree.
- [ ] (c) Fox `export_limit`/`import_limit` ratings are numeric only, but live settings may return strings.

## 7. Clean-up once everything is converted

- [ ] Remove each component's `_legacy_bindings()` and checker once a release has run with the checker quiet
      on predbat.com.
- [x] Fix stale docs: `components.md` no longer says "GE Cloud is the only component converted so far".
- [ ] Remove the remaining `set_arg_auto` paths and the `*_automatic` switches that no longer gate anything.
      Keep the `apps.yaml` keys so manual configuration still works.
- [ ] Catalogue loose ends: a display-only Hub files no inverter records; GE Cloud reports `automatic: false`
      on installs with only a charger; reporters that are missing are invisible on the discovery page
      (`_can_report`).
