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
7. predbat.com: roll out on the alpha ring and compare each site's configuration before and after.

## 1. Gateway (PredBat Hub, `gateway.py`), next

The Gateway has the biggest `automatic_config()` (about 300 lines, 38 bound settings). It already reports
records built from the same choice of units it configures (`build_discovery()` reads
`_inverter_slot_serials`), and `tests/test_gateway.py` checks that `_discovery_entities()` agrees with its
writes. Unlike the others it writes with plain `set_arg`, so it overwrites hand-set values today.

Questions to settle in the spec:

- [ ] **Who wins when the user has set a value by hand.** Today the Gateway overwrites every bound setting.
      Should it keep overwriting (`keep_user_settings=()`, the record wins), or let the user win for some
      settings, as GivTCP does with `givtcp_user_wins_keys()`?
- [ ] **Which settings it resets.** Its `reset_settings` should be what it sets to `None` today:
      `idle_start_time`, `idle_end_time`, `charge_rate_percent`, `discharge_rate_percent`, `pause_mode`,
      `pause_start_time`, `pause_end_time`, `discharge_target_soc`. It also writes `soc_max` as `None` at a
      slot with no battery size. `givtcp_rest` is never written by discovery; check whether a stale value
      left over from GivTCP still needs clearing.
- [ ] **Two sources for one serial.** Gateway and GivTCP are both `local`, so a tie at the same rank goes
      to the alphabetical source name, which picks `gateway`. Decide whether that is the rule we want, or
      whether the Hub should rank above GivTCP explicitly. Against GE Cloud the Hub wins as the local source.
- [ ] **Writes that are not bindings.**
  - `ge_cloud_data` and `ge_cloud_direct` are set to False to stop double counting. Should they stay
    component writes, or be decided from the coordinator's view of which source drives the serial?
  - `ems_total_*` (six settings) are written but nothing outside `gateway.py` reads them. Drop them, or keep
    them as component writes?
  - Car registration (`_register_ev_car()`: `num_cars`, `car_charging_*`) stays in the component until
    section 4.
- [ ] **When it re-configures.** `_needs_reconfigure()` (first telemetry, a new usable serial, a slot that
      gains a battery size, a new charger) becomes a `refresh_discovery()` call. Check how a deferred
      configuration (no battery telemetry yet, or a `gateway_inverter_serial` that matches nothing) maps to
      reporting no record.
- [ ] **Startup with stored records.** `_load_discovery()` keeps each unit's record across restarts. Should
      the Hub report from stored records before the first telemetry, so a restarted engine has
      `inverter_type` straight away instead of assuming GE? That would remove the "no inverter_type is set,
      so GivEnergy is assumed" warning after a restart while the hub is offline.
- [ ] Read the open draft #5526 ("Compose physical inverter mappings and fence selected gateway sinks")
      before starting, in case it overlaps.

Work:

- [ ] Spec: `docs/superpowers/specs/2026-12-xx-gateway-discovery-automatic-config-design.md`.
- [ ] Split `automatic_config()` into choosing the units (it keeps setting `_inverter_slot_serials`,
      `_pv_only_serials`, `_suffix_to_serial`, `_configured_*`) and `_legacy_bindings()`.
- [ ] Opt in, and add the checker.
- [ ] Cases for acceptance tests:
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
- [ ] Docs: the Gateway section of `components.md`, and the catalogue's list of converted components.
- [ ] predbat.com alpha rollout. Hub sites include Gateway-plus-AIO and EMS layouts; compare the
      configuration before and after on each.

## 2. GivTCP part 2: switching to a backup source for one serial

Agreed as the follow-up to #6514, with no spec written yet.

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
| Deye | 22 | none; see 5(a) first |
| Sunsynk | 24 | `soc_max_fallback` (already in `WRITTEN_TUNING`) |
| Hanchu | 24 | `inverter_reserve_max`, which is not a binding setting |
| Growatt | 23 | none |
| Enphase | 23 | none |
| Sigenergy | 26 | `inverter_limit_charge`/`inverter_limit_discharge` (in `WRITTEN_TUNING`); `car_charging_energy` |
| SolaX | 27 | `battery_temperature_history` (a site setting, already handled) |
| Teslemetry | 23 | `battery_export_permitted` (in `WRITTEN_TUNING`); `battery_min_soc`/`soc_max` written with `overwrite` |
| `dummy_inverter` | - | test fixture; convert last or leave |

- [ ] Batch A, closest in shape to Fox and Solis: SolaX, Enphase, Growatt.
- [ ] Batch B, with tuning: Sigenergy, Teslemetry, Sunsynk.
- [ ] Batch C, after 5(a): Deye, AlphaESS, Hanchu (decide where `inverter_reserve_max` belongs).
- [ ] For each one: the recipe above, and a drift test deriving `reset_settings` (if any) from
      `_legacy_bindings()`.

## 4. Car chargers

- [ ] Spec: the coordinator gives out car slots from `chargers`/`cars` records, as it does inverter slots
      (part of the original coordinator design, not started).
- [ ] Move car registration over from the Hub, GE Cloud EVC, myenergi, Wallbox, Hypervolt, Ohme and the
      Kraken SmartFlex cars.
- [ ] Loose ends in the catalogue: `contested_car_slots` is silent for two charger integrations; the spec
      still lists `car_charging_now`.

## 5. Questions about the record vocabulary

These carry over from #5228 and matter once the coordinator writes the settings.

- [ ] (a) Deye and AlphaESS drop their energy bindings when a poll comes back incomplete, while Sunsynk keeps
      them once it has seen them. Under the coordinator that difference makes the configuration flip back
      and forth. Pick one rule (probably Sunsynk's) before batch C.
- [ ] (b) `inverter_definition` reads the battery level in kWh first (`soc_kw`), but `inverter.py` reads the
      percentage first (`soc_percent`). Make them agree.
- [ ] (c) Fox `export_limit`/`import_limit` ratings are numeric only, but live settings may return strings.

## 6. Clean-up once everything is converted

- [ ] Remove each component's `_legacy_bindings()` and checker once a release has run with the checker quiet
      on predbat.com.
- [ ] Fix stale docs: `components.md` still says "GE Cloud is the only component converted so far".
- [ ] Remove the remaining `set_arg_auto` paths and the `*_automatic` switches that no longer gate anything.
      Keep the `apps.yaml` keys so manual configuration still works.
- [ ] Longer direction (14 Nov 2026 design): `inverter.py` reads the bindings directly instead of replayed args.
- [ ] Catalogue loose ends: a display-only Hub files no inverter records; GE Cloud reports `automatic: false`
      on installs with only a charger; reporters that are missing are invisible on the discovery page
      (`_can_report`).
