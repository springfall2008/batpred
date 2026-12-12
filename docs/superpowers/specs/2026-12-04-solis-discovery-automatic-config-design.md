# Solis Cloud: automatic configuration through discovery

Fourth slice of discovery-driven inverter configuration, after GE Cloud (#6188), GivTCP (#6514) and Fox Cloud (#6517).

## Why

Solis Cloud's `automatic_config()` still writes `apps.yaml` args itself, which is the pattern discovery is replacing. Solis already files a discovery record that names every entity `automatic_config()` binds, so the coordinator can configure from it, as it does for GE Cloud, GivTCP and Fox. That gives one configuration path and one catalogue that says what is driven and why.

## Goals

- Solis opts in to the discovery coordinator; `automatic_config()` writes no inverter args.
- Nothing a Solis site gets today is lost, including:
  - the per-direction slot power caps (`inverter_limit_charge`, `inverter_limit_discharge`; GH#4940, #5187);
  - every inverter's PV in the PV totals (#4922);
  - the parallel-slave fold, which counts a shared battery bank once (`solis_parallel_slaves`).
- The old configuration survives as a pure `_legacy_bindings()`, with a passive checker, as for the other three.

## Non-goals

- Failover between sources (discovery PR 2). No other component reports Solis inverters: Solis Modbus is HA templates, not a component.
- Changing which Solis inverters are driven or folded, or any entity Solis publishes.
- Binding `soc_max` or `battery_temperature`, which Solis does not bind today.

## Anti-goals

- A slot power cap lost, so Predbat plans a charge or discharge faster than the inverter allows.
- A parallel group's battery counted twice, or the control path and the configuration disagreeing about which slave is folded.
- A Solis site left unconfigured after the upgrade.

## What exists (verified against main at ccc7f2be)

- **`SolisAPI.build_discovery()`** reports one record per inverter:
  - `connection: cloud` and `composition: direct`.
  - A driven record has `inverter_type: SolisCloud` and every entity `automatic_config()` binds, using `drives_battery()`'s test. That includes `inverter_limit_charge` and `inverter_limit_discharge`, and `battery_power` with `invert`.
  - An inverter whose detail has been read but that is not driven (PV-only, a declined battery, or a folded parallel slave) carries just `pv_today`/`pv_power`.
  - An unread inverter carries none.
  - The record follows `parallel_fold()`.
- **`automatic_config()`** runs from `run_cycle()` until it returns True. It returns False to be retried while details are unread, or while a parallel master's detail is unread when it decides a fold.
  - It binds the battery inverters (minus folded slaves) with `set_arg_auto`, so every key overwrites, except `inverter_limit_charge`/`_discharge` (`overwrite=False`: a value in `apps.yaml` wins).
  - It puts every inverter in `pv_today`/`pv_power`, PV-only and folded slaves included.
  - It skips `load_today`, `pv_today`, `load_power` and `pv_power` under `solis_cloud_pv_load_ignore`.
  - It then latches the fold (`latch_parallel_fold()`). From then on the control path uses the latched fold, so a later detail poll cannot change it.
- **The coordinator writes only `BINDING_SETTINGS`.** User tuning (`inverter_limit_charge`, `inverter_limit_discharge`, `battery_export_permitted`, `soc_max_fallback`) is deliberately left out of it. Records may still name these (`REPORTED_TUNING` in `tests/discovery_contract.py`). The discovery design deferred whether the coordinator writes them "when one of those components is converted". Solis is the first.
- **Without `inverter_limit_charge`/`_discharge`,** `inverter.py` falls back to `battery_rate_max`, which Solis binds to the larger of the two caps.

## Approaches to the tuning caps (Trefor picked A, 4 Dec 2026)

- **A. The coordinator writes reported tuning, user wins.** Generic; Tesla, Sigenergy and Sunsynk records already name some of these. **Picked.**
- **B. Solis writes the two caps itself at its own slots** after the coordinator configures. Smaller now, but it puts a second writer on lists the coordinator compacts, and every later conversion would repeat it.

## Design

### Coordinator: written tuning

- **The set.** A new constant in `bindings.py`, `WRITTEN_TUNING`: `inverter_limit_charge`, `inverter_limit_discharge`, `battery_export_permitted` and `soc_max_fallback` (today's `REPORTED_TUNING`).
  - They stay out of `BINDING_SETTINGS`, so manual-slot detection and serial scanning are unchanged.
  - `REPORTED_TUNING` in the contract becomes this constant.
- **When one is decided.** Only when some discovered slot's record binds it (its `entities` names it). Otherwise it is not decided at all: never read, written or cleared, as today.
- **The user always wins.**
  - A list value in `apps.yaml` keeps the user's entry at every slot that has one.
  - A single value in `apps.yaml` (not a list) is inverter 0's, as for the fallback settings below (Trefor, 4 Dec 2026).
- **Per slot:**
  - A discovered slot takes its record's entity (or value) where the user gives none.
  - A manual slot keeps its live entry.
  - A discovered slot whose record does not bind it gets nothing (None).
- **This is exactly the existing `keep_user_settings` rule,** applied to every source for these settings, so it reuses `_discovered_value()`'s kept-setting path.
- **Compaction.** A moved inverter takes its record's cap to its new slot, which is the point of binding it from the record.
- **Never cleared.** When no record binds a tuning setting any more, it is not decided, and args keep whatever they hold.

### Settings Solis does not bind keep the user's value

- **The problem, verified.** At a discovered slot the coordinator clears every `BINDING_SETTINGS` member the record does not bind. Solis binds no `soc_max`, and the Solis Cloud template (`templates/solis_cloud.yaml`) and docs tell the user to set `soc_max` by hand (`soc_max: 7.5`). With Solis opted in, `desired_args()` decides `soc_max` as None, so replay would delete it. The same holds for any other setting Solis does not bind that a user set. Today's Solis configuration never touched these.
- **The fix.** Solis passes `fallback_user_settings`: every `BINDING_SETTINGS` member its driven record does not bind. That is the option GivTCP uses, and with it the coordinator keeps the user's own value at that slot instead of clearing it.
  - The set is a module constant, `SOLIS_FALLBACK_USER_SETTINGS`, derived from `_discovery_entities()`'s keys, so a setting the record starts binding drops out of it.
  - A test asserts it covers `soc_max`, and that the record and the constant never overlap.
- **Fox had the same gap** after #6517, fixed first in #6518 (Trefor, 4 Dec 2026) with `FOX_FALLBACK_USER_SETTINGS`. Solis builds on that branch.
- **A single value is inverter 0's.** A single `apps.yaml` value (the template's `soc_max: 7.5`) is kept at slot 0, as Predbat reads it; there is no whole-key special case (Trefor, 4 Dec 2026).

### Leftover Solis Modbus slots

- The Solis Modbus templates (`GS`, `GS_fb00`, `solis_rc`) never name the serial in their entities, so discovery cannot take such a slot over, as with Fox Modbus.
- Solis's checker warns about a slot configured by hand with one of those types, or `SolisCloud`, beside the discovered Solis inverters. The warning is kept when the rest of the checker is retired.

### Solis's record

- Unchanged. It already binds both caps and follows the fold.

### Solis opting in

- **When.** On the first cycle with `solis_automatic`, before the cycle's `refresh_discovery()`, so the coordinator configures from Solis's first report. `automatic_config()` becomes:
  - `allow_automatic_config(skip_settings, keep_user_settings=(), include_pv_only=True)`, then `refresh_discovery()`;
  - `skip_settings` is `("load_today", "pv_today", "load_power", "pv_power")` under `solis_cloud_pv_load_ignore`, else `()`;
  - `keep_user_settings=()` matches today's overwrite; the caps' "user wins" is now the coordinator's tuning rule;
  - `fallback_user_settings=SOLIS_FALLBACK_USER_SETTINGS` (above);
  - `include_pv_only=True` matches #4922: every non-driven inverter's PV counts, folded slaves included.
- **No retry loop.** An unread inverter files no entities, and its record fills in on a later cycle, which the coordinator configures from. `automatic_config_done` no longer gates configuration.
- **No coordinator** (a bare base): one Warn line, and nothing is configured, as for Fox.
- **No battery inverter found:**
  - Once every inverter's detail is read: one Warn line, as today's "No inverters with batteries found".
  - While details are unread: one Info line saying configuration waits for them.
  - Never an exception.
- **The fold latch stays Solis's own.** It is control-path state, not an arg. Each cycle until it has latched, Solis latches when today's conditions hold:
  1. at least one battery inverter is driven;
  2. every parallel master that decides a fold has its detail read.

  It uses the same `latch_parallel_fold(self.folded_parallel_slaves())`. The record and the control path both read `parallel_fold()`, so they agree before and after the latch.

### Legacy plan and checker

- **`_legacy_bindings()`** is today's `automatic_config()` body returning `{setting: value}`:
  - pure, with no latch and no logging;
  - `{}` where today returns False or binds nothing;
  - the two caps included, as `set_arg_auto(..., overwrite=False)` would apply them.
- **`check_automatic_config(slots)`** follows Fox's:
  - per-slot settings at the device's slot via `discovery_slot_map()`;
  - summed settings by content, and an entity listed twice is a Warn;
  - `num_inverters` not compared; skipped settings not compared;
  - the caps compared only where `apps.yaml` gives that slot no value;
  - `battery_power_invert` compared as a bool, since today's `"True"` string becomes the record's `invert: true`.
- **Expected differences (Info):** an inverter whose detail is unread is in today's PV lists, but its record carries none yet.
- **Anything else** is a Warn. With no Warn it logs one "matches" line.

## Behaviour changes for the release note

- Solis Cloud configures through discovery; `apps.yaml` inverter entries are replaced from Solis's records, as with GE Cloud and Fox.
- An inverter's PV joins the totals once its detail is read, rather than when the whole configuration first succeeds.
- A Solis inverter configured by hand in `apps.yaml` beside the discovered ones is kept, not overwritten, and a leftover Solis Modbus slot is warned about.

## Testing

- **Bindings:**
  - a tuning setting is written at a discovered slot only where a record binds it and the user gives none;
  - a scalar or per-slot user value wins;
  - a manual slot keeps its live entry;
  - nothing is decided when no record binds it;
  - a compacted inverter carries its cap.
- **Contract:** `REPORTED_TUNING` aliases `WRITTEN_TUNING`; existing checks are unchanged.
- **Solis:**
  - a hand-set `soc_max` (scalar, as the template writes it) survives configuration;
  - `_legacy_bindings()` equals today's writes (convert the existing `automatic_config()` tests);
  - the opt-in arguments, including `solis_cloud_pv_load_ignore`;
  - opting in before the first report;
  - no exception, and Warn or Info as above;
  - the fold latch timing;
  - the checker's lines.
- **Acceptance, a real `SolisAPI` through the real `Coordinator`.** Discovery's args equal `_legacy_bindings()`'s applied with today's rules, and the checker is quiet, for:
  - one battery inverter;
  - two;
  - a battery inverter plus a PV-only inverter;
  - a parallel master and slave (folded);
  - `solis_cloud_pv_load_ignore`;
  - a user `inverter_limit_charge` in `apps.yaml`;
  - details unread on the first cycle;
  - no battery at all.

## Documentation

- `docs/discovery-catalogue.md`: the written-tuning rule, and Solis in the list of components that configure through discovery.
- `docs/components.md` (Solis): configured through discovery; the behaviour changes above.

## Left to the builder

- Exact log wording, following Fox's.
- Whether the checker's per-slot comparison is shared with Fox's.
