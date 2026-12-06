# SolaX, Enphase and Growatt automatic configuration through discovery

Roadmap section 3, batch A (`docs/superpowers/plans/2026-12-05-discovery-rollout-roadmap.md`). The sixth to eighth
components to hand their inverter configuration to the discovery coordinator, after GE Cloud (#6188), GivTCP
(#6514), Fox Cloud (#6517), Solis Cloud (#6523) and the PredBat Hub (#6535). Design approved by the maintainer on
6 Dec 2026.

## Why

Each of the three already reports discovery records that name the same entities its `automatic_config()` writes
(`tests/discovery_contract.py` `capture_automatic_config` pins the agreement). Converting them moves the site one
step nearer to a single place deciding the configuration, and towards devices reading their bindings instead of
args (roadmap section 5). Batch A goes first because these three are the closest in shape to Fox and Solis: none
writes `None`, none writes a tuning setting, and every setting they write is already a binding setting.

## Goal and non-goals

Goal: the coordinator configures each component's inverters from its records, and the result equals what
`automatic_config()` writes today, except for the deliberate changes below. A passive checker logs any other
difference.

Non-goals: car settings (none of the three writes any), the other batches, switching to a backup source.

## Approaches

The recipe in the roadmap was used unchanged; the alternative of converting all three in one PR was rejected
because each component's exceptions are independent and three small reviews are easier than one large one.
Delivery: one plan, three PRs, one per component, each from `main`.

## Common to all three (the recipe)

- `_legacy_bindings()` keeps the old writes, computed without writing them. `check_automatic_config(slots)` compares
  it with args at each record's slot (by `device_id`) and logs Info or Warn lines, never raising.
- `automatic_config()` opts in with `allow_automatic_config(...)`, files the report at once (`refresh_discovery()`),
  and returns True. `run()` asks each cycle until it has opted in, instead of only on the first cycle. With no
  coordinator it logs one warning and configures nothing.
- `automatic_config()` never raises. SolaX and Enphase raise today, which makes `run()` fail and retry with backoff.
  A component with automatic configuration on and no inverter Predbat can drive stays in error (maintainer, 6 Dec
  2026): `run()` logs the same warning once, still files its report, and returns False, so the component is
  unhealthy and retried, as today. Growatt never failed for this and still does not.
- Inverter slots configured by hand in `apps.yaml` are kept. Today all three overwrite the whole `inverter_type`
  list and `num_inverters`.
- No `reset_settings`: none of the three writes `None`.

## Per component

**SolaX** (`solax.py`)

- Opt in with every default: no skipped or kept settings, `include_pv_only=False` (a plant with no battery gets no
  record today, and still does not).
- The checker compares `battery_power_invert` as a bool: the old code wrote the string `"True"`, the coordinator
  writes the record's `invert=True`.
- The checker skips `battery_temperature_history` when another source holds a lower slot, as the Hub's does: the
  coordinator takes a site setting from the lowest discovered slot that carries it.
- A slot configured by hand as a SolaX inverter beside SolaX Cloud is a checker Warn: `inverter_type` `SX4` or `SOLAX`
  (from `templates/solax_sx4.yaml`), or `SolaxCloud` written by hand as `docs/apps-yaml.md` describes, whose entities
  name the plant id rather than the serial. Today the cloud overwrote it; now it is kept and would be counted and
  driven twice. Keep this warning when the rest of the checker is retired, as Solis does.
- Every component in this batch lists its own cloud `inverter_type` in that hand-slot check too (`EnphaseCloud`,
  `GrowattCloud`), as Fox and Solis do (final review of the SolaX branch, 6 Dec 2026).

**Enphase** (`enphase.py`)

- Opt in only once the site has a battery and both charge-from-grid (CFG) and discharge-to-grid (DTG) scheduling are
  known to be supported. Until then log today's warning once. The coordinator configures only opted-in components, so
  a site Predbat cannot drive stays unconfigured even though its record is reported.
- `enphase_automatic_ignore_pv` maps to `skip_settings=("pv_today", "pv_power")`.
- `export_limit` was never written; the coordinator keeps the user's value for it already (`USER_VALUE_SETTINGS`).

**Growatt** (`growatt.py`)

- The record binds the summed energy counters (`load_today`, `import_today`, `export_today`, `pv_today`) only when
  every device reports that counter, matching today's all-or-none rule. A per-device binding would let the
  coordinator add up a partial total and under-count load history.
- The ratings (`soc_max`, `inverter_limit`, `battery_rate_max`) become per device: a device that reports one is
  bound, one that does not falls back to the user's value at its slot. Today it is all or none. The checker compares
  them only where the old rule bound them.
- `export_limit` stays the user's when `apps.yaml` gives one: `keep_user_settings=("export_limit",)`.
- `growatt_automatic_ignore_pv` maps to `skip_settings=("pv_today", "pv_power")`.

## Behaviour changes (for the release note)

- SolaX, Enphase, Growatt: inverters you configured by hand in `apps.yaml` keep their slots.
- SolaX, Enphase: the grid and load power invert flags are now written `False` at the slot (Predbat publishes those
  sensors itself, so `False` is correct). A user value for them is replaced, with the coordinator's warning.
- SolaX, Growatt: an inverter that appears after start-up is configured without a restart. Growatt ratings or
  counters that were missing on the first poll are filled in when they arrive.

## Rollout

predbat.com alpha ring per component, comparing each site's configuration and the checker's lines before and after.

## Left to the builder

Test fixtures, exact log wording (following the Solis and Hub checker lines), and how each component's existing
tests read the old configuration (through `_legacy_bindings()` applied by a test helper, as `test_solis.py` does).
