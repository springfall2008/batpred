# Teslemetry, Sigenergy and Sunsynk automatic configuration through discovery

Roadmap section 3, batch B (`docs/superpowers/plans/2026-12-05-discovery-rollout-roadmap.md`). The ninth to eleventh
components to hand their inverter configuration to the discovery coordinator, after GE Cloud, GivTCP, Fox Cloud,
Solis Cloud, the PredBat Hub and batch A (SolaX #6558, Enphase #6560, Growatt #6561, follow-ups #6564 and #6586).
Design calls approved by the maintainer on 8 Dec 2026.

## Why

Each of the three already reports discovery records that name the entities its `automatic_config()` writes
(`tests/discovery_contract.py` `capture_automatic_config` pins the agreement). Converting them moves the site one step
nearer to a single place deciding the configuration, and towards devices reading their bindings instead of args
(roadmap section 5). Batch B is "with tuning": unlike batch A, these three write settings the user can override
today (`set_arg_auto(..., overwrite=False)`), and Teslemetry writes a tuning setting.

## Goal and non-goals

Goal: the coordinator configures each component's inverters from its records, and the result equals what
`automatic_config()` writes today, except for the deliberate changes below. A passive checker logs any other
difference.

Non-goals:

- Car settings. Sigenergy's `car_charging_energy` stays with the integration; cars are the next batch (roadmap
  section 4).
- Batch C (Deye, AlphaESS, Hanchu).
- Switching to a backup source.
- Account-id takeover: none of the three opts in to `match_account_ids` (#6586). Teslemetry reports
  `energy_site_id`, but its entities are `{prefix}_teslemetry_*` and do not carry it.
  _Superseded by #6762 (13 Dec 2026): Sigenergy now opts in, with the system slug its entity names carry as its account
  id._

## Approaches

The batch A recipe is used unchanged; there was one sensible way. Converting all three in one PR was rejected for the
same reason as in batch A: each component's exceptions are independent, and three small reviews are easier than one
large one. Moving the "your value wins" rules into the records (a per-binding flag) was rejected: the coordinator
already has `keep_user_settings` for exactly this, and Growatt uses it.

Delivery: one plan, three PRs, in the order Teslemetry, Sigenergy, Sunsynk, each branched from `main` after #6586
merges.

## Common to all three (the batch A recipe)

- `_legacy_bindings()` keeps the old writes, computed without writing them. `check_automatic_config(slots)` compares
  it with args at each record's slot (by `device_id`) and logs Info or Warn lines once each, never raising.
- `automatic_config()` opts in with `allow_automatic_config(...)`, files the report at once (`refresh_discovery()`),
  and returns True. `run()` asks each cycle, from the point where it calls `automatic_config()` today, until it has
  opted in, instead of only once. With no coordinator it logs one warning and configures nothing.
- `automatic_config()` never raises.
- **Nothing to drive is an error** (maintainer, 6 and 8 Dec 2026). A component with automatic configuration on and no
  inverter Predbat can drive logs one warning, still files its report, and `run()` returns False, so the component is
  unhealthy and retried. This is new only for Sunsynk (today: a Warn, and `run()` returns True). Sigenergy already
  behaves this way: `run()` returns False with no systems (`if not self.systems:`, around line 986) before it reaches
  `automatic_config()`, and needs no new code. Teslemetry has no such case: until the site and its battery size are
  known it is waiting, not failing, as today.
- Inverter slots configured by hand in `apps.yaml` are kept. Today all three overwrite the whole `inverter_type` list
  and `num_inverters`. Each lists its own `inverter_type` (`TESLA`, `SIGCLOUD`, `SunsynkCloud`) in the checker's
  hand-slot Warn, which stays when the rest of the checker is retired, as for Solis and SolaX.
- A hand-written slot is never taken over by matching `inverter_type` (maintainer, 8 Dec 2026). The realistic case is
  Teslemetry: a user who moved from `templates/tesla_powerwall.yaml` or `templates/teslemetry_local.yaml` to the
  built-in component may still have a `TESLA` slot. Today Teslemetry overwrites it; after this change it is kept
  beside the discovered Powerwall, so the battery is counted and driven twice until the user removes it. Neither set of
  entity names carries the serial or site id, so discovery cannot tell it is the same device. The hand-slot Warn is
  the only signal, so for Teslemetry it says plainly that a `TESLA` slot beside Teslemetry is almost certainly the same
  Powerwall and must be removed from `apps.yaml`. Rejected: a coordinator option for a source to take over hand slots
  of a named type, and refusing to opt in while such a slot exists.
  _Partly superseded by #6762 (13 Dec 2026): matching by `inverter_type` is still never done, but discovery can tell it
  is the same device. A Sigenergy slot is taken over by the system slug in its entity names (`match_account_ids`), and a
  Teslemetry slot by naming exactly one of the record's own entity ids (`match_own_entities`)._
- **Your values win where they do today.** Every setting written today with `overwrite=False` goes in
  `keep_user_settings`, unless it is a tuning setting (WRITTEN_TUNING), whose user value already wins. Every other
  setting follows the integration, as today.
- No `reset_settings`: none of the three writes `None`. The roadmap's drift test asserts that `_legacy_bindings()`
  produces no `None`, so a later change that adds one fails it.

## Per component

**Teslemetry** (`teslemetry.py`)

- Opt in once the site details are read and the battery size sensor (`soc_max`) is published: today's gate (around
  line 865), unchanged.
- `keep_user_settings=("soc_max", "battery_rate_max", "inverter_limit", "export_limit", "battery_min_soc")`.
  `inverter_limit_charge` is tuning and needs no entry.
- The four limits are bound only when `fetch_site_info()` published their sensor, as today. The record must bind
  exactly those, so a site without the fields gets no binding.
- `battery_min_soc` is the constant `TESLA_MIN_RESERVE` (0), not an entity: the record carries it as a value binding.
- `grid_power` keeps `invert=True` and `battery_power` `invert=False` in the record.
- **Behaviour change:** `battery_export_permitted` is tuning, so a value in `apps.yaml` now wins. Today Teslemetry
  overwrites it. The checker does not Warn when the user's value is kept; it logs one Info line.

**Sigenergy** (`sigenergy.py`)

- Opt in once it has at least one system: on the first run, as today, and on each later run until opted in.
- With no systems: `run()` already returns False before `automatic_config()` (see above); no change.
- `keep_user_settings=("export_limit", "battery_min_soc")`. `inverter_limit_charge` and `inverter_limit_discharge` are
  tuning and need no entry.
- `soc_max`, `battery_rate_max` and `inverter_limit` follow the integration, as today (plain `set_arg`).
- `pv_today` sums the native PV lifetime and the third-party PV lifetime of every system. The record carries the
  third-party one in `extra_entities["pv_today"]`, as Fox does for a metered generator. Today's list is all native then
  all third-party; the coordinator's order may differ. The checker compares summed settings as a multiset.
- `car_charging_energy` and `bind_car_charging_energy()` stay with the integration, called from where they are today,
  and on each later history refresh as now. `log_undecided_hybrid()` stays too.

**Sunsynk** (`sunsynk.py`)

- Opt in at the point `automatic_config()` runs today: after the first good live poll and after waiting for parallel
  slaves. Both start-up deferrals are unchanged.
- No inverter to drive (`inverter_list` empty, for example every unit a slave that could not be paired): the "nothing
  to drive" rule above.
- **Energy totals stay all-or-none** (maintainer, 7 Dec 2026). The record binds each of the six energy settings
  (`pv_today`, `import_today`, `export_today`, `load_today`, `battery_charge_today`, `battery_discharge_today`) only
  when every driven inverter reports it, as Growatt's does. A partial binding would let the coordinator add up a
  partial total and under-count the load history. Today's "must be set manually" Warn stays.
- Only the first four are summed settings (`SUMMED_SETTINGS`). Left unbound, the coordinator clears them unless the
  user set them. Follow Growatt's trap: a setting added to `skip_settings` goes in before `refresh_discovery()`, and one
  removed goes after it.
- `battery_charge_today` and `battery_discharge_today` stay per-inverter settings, and are not made summed (my call).
  Nothing in Predbat reads them (no `get_arg`, no `APPS_SCHEMA` entry), so the under-counting reason does not apply.
  Making them summed would change `SUMMED_SETTINGS` for every source and need a coordinator PR first. They are still
  bound all-or-none, to match today and keep the checker quiet. Update the comment at `bindings.py:57-58` to record
  this decision.
- **Ratings become per inverter** (maintainer, 8 Dec 2026): `soc_max_fallback`, `battery_size_power`,
  `battery_rate_max`, `inverter_limit`, `export_limit` and `battery_min_soc`. An inverter that reports one is bound,
  one that does not falls back to the user's value at its slot. Today it is all or none across the fleet. The checker
  compares them only where the old rule bound them. `battery_size_power` is read per inverter
  (`inverter.py`, `index=self.id`), so a mixed fleet is safe.
- `keep_user_settings=("battery_size_power",)`. `soc_max_fallback` is tuning and needs no entry.
- `sunsynk_automatic_ignore_pv` maps to `skip_settings=("pv_today", "pv_power")`: the record still binds PV.
- Bindings, once reported, stay reported (`_discovery_sensors`), as today.

## Behaviour changes (for the release note)

- Teslemetry, Sigenergy, Sunsynk: inverters you configured by hand in `apps.yaml` keep their slots.
- Teslemetry: if you moved from a Tesla `apps.yaml` template to the built-in Teslemetry integration and still have
  an `inverter_type: TESLA` inverter in `apps.yaml`, remove it. It was ignored before; now it is kept, and your
  Powerwall would be counted twice. A warning in the log names the slot.
- Teslemetry: a `battery_export_permitted` you set in `apps.yaml` is now used instead of Tesla's.
- Sunsynk: with automatic configuration on and no inverter to drive, the component now shows an error and is retried,
  instead of carrying on unconfigured.
- Sunsynk: a rating one inverter reports is used even if another inverter does not report it.
- Sunsynk: an inverter that appears after start-up is configured without a restart. (Sigenergy finds its systems
  only on the first run, so it still needs one.)

## Rollout

predbat.com alpha ring per component, comparing each site's configuration and the checker's lines before and after.

## Left to the builder

- Test fixtures, through `mock_base.CoordinatorHarness`, and acceptance tests using `_checker_warnings` from
  `tests/test_discovery_automatic.py`.
- Exact log wording, following the SolaX and Growatt checker lines.
- How each component's existing tests read the old configuration: through `_legacy_bindings()` applied by a test
  helper, as `test_solis.py` does.
