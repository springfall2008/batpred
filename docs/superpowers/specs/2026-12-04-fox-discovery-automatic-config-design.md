# Fox Cloud: automatic configuration through discovery

Third slice of discovery-driven inverter configuration, after GE Cloud (#6188) and GivTCP (#6514).

## Why

Fox Cloud's `automatic_config()` still writes `apps.yaml` args itself, which is the pattern discovery is replacing. Fox already files a discovery record that names every entity `automatic_config()` binds, so the coordinator can configure from it the way it does for GE Cloud and GivTCP. That gives one configuration path and one catalogue that says what is driven and why.

## Goals

- Fox opts in to the discovery coordinator; `automatic_config()` writes no inverter args.
- Nothing a Fox site sees today is lost. In particular, a battery inverter with its own PV **and** a metered third-party generator (CT2) keeps both in `pv_today` / `pv_power`.
- The old configuration survives as a pure `_legacy_bindings()`. A passive checker compares discovery's result with it and logs (Info for expected differences, Warn otherwise), as GE Cloud and GivTCP do.

## Non-goals

- Failover between sources (discovery PR 2). No other component reports Fox inverters: the Fox Modbus route is HA templates, not a component.
- Changing which Fox devices are driven, or any entity Fox publishes.

## Anti-goals

- Generation counted twice, or dropped, on any site.
- A Fox site left unconfigured after the upgrade.

## What exists (verified against main at 61633ee7)

- `FoxAPI.build_discovery()` reports one record per device:
  - A driven record (hasBattery, a scheduler and capacity > 0) has `inverter_type: FoxCloud`, `connection: cloud` and `composition: direct`, plus every entity `automatic_config()` binds.
  - A PV-only device's record carries just `pv_today` and `pv_power`.
  - Tests run the real `automatic_config()` against the record (`assert_record_agrees`, `assert_record_binds_nothing_extra`).
- `automatic_config()` binds the following.
  - `pv_today`/`pv_power` are not indexed by inverter. They list:
    - the PV of every battery inverter that has PV;
    - then, only when fewer battery inverters have PV than there are battery inverters, every PV-only device;
    - then the third-party generation of every battery inverter that meters one.
  - A battery inverter with both PV and third-party generation therefore contributes two entries. Its record can hold only one, its own PV.
  - With no PV anywhere, `pv_today`/`pv_power` are `[0]`.
  - `fox_automatic_ignore_pv` leaves `pv_today`/`pv_power` alone.
  - It raises `ValueError` when no device qualifies as a battery inverter.
  - Every key is written with `set_arg` (overwrite); no apps.yaml value wins.
- In the coordinator, `pv_today`, `pv_power` and the energy totals are SUMMED_SETTINGS. `desired_args()` writes them as follows:
  - each slot's entry;
  - then the site extras: the user's apps.yaml entries past `num_inverters`, then PV-only devices' entities when the source opted in with `include_pv_only`.
  - A summed setting the source skips is left to the user entirely.

## Approaches to the extra generation (Trefor picked B, 4 Dec 2026)

- **A. Fox-only.** Accept the lost third-party generation as an expected difference. That is a regression for exactly the retrofit sites that have both.
- **B. Small coordinator extension.** A record can name extra entities for a summed setting. The coordinator adds them to that setting's list wherever the record drives a slot. Today's totals are unchanged, and any later vendor with a CT2-style meter can use it. **Picked.**

## Design

### Record: `extra_entities`

- **Shape.** A new inverters-section container, `extra_entities: {setting: [descriptor, ...]}`, with a matching `inverter_record(extra_entities=...)` keyword.
- **Keys.** A closed set: SUMMED_SETTINGS (`load_today`, `import_today`, `export_today`, `pv_today`, `pv_power`). Any other key is dropped with the coordinator's usual "not a recognised key" warning.
- **Entries.** Each is cleaned by `_clean_descriptor`, and must be an `entity_id` descriptor; a `value` stand-in adds nothing to a sum. A non-list value, an empty list, or any entry that fails drops the whole key, with the coordinator's usual "does not fit the container's type" warning. That is stricter than dropping entries one by one, and it means a half-valid list never adds part of a meter.
- **Same guards as `entities`.** The key is checked for credential-looking names, and the container is published to the catalogue as reported.
- **Meaning.** "Count these too, wherever this inverter is configured." It is a fact about what the inverter meters, so it travels with the record into its slot.

### Coordinator

- **Slot entry.** `_discovered_entry()` copies the record's `extra_entities` into the slot entry. A retained entry (the source sent no driven record this pass) keeps them, as it keeps its settings.
- **Writing the lists.** For each summed setting, `desired_args()` writes, in order:
  1. each slot's entry (as today);
  2. each discovered slot's extra entity ids, in slot order;
  3. the site extras (as today).
- **Exclusions.**
  - A record on standby contributes nothing: it has no slot.
  - A summed setting the source skips contributes nothing, extras included, as for the slot entries today.
- **No double counting.** An extra whose entity id is already in the list being built (the user listed it in apps.yaml, say) is not added a second time.
- **`pv_power`.** It stays slot-indexed for its first `num_inverters` entries, so the extras land after them, where Predbat already counts entries as extra PV.

### Fox's record

- For a driven device with its own PV and a third-party generator, `entities.pv_today`/`pv_power` stay its own PV. `extra_entities` adds `{"pv_today": [feedin2], "pv_power": [meterpower2]}`.
- A device with third-party generation and no PV of its own is unchanged: its `pv_*` are the third-party entities.
- No other device gets `extra_entities`.

### Fox opting in

- **When.** `run()` calls `automatic_config()` before the first `refresh_discovery()` when `fox_automatic` is on, as GivTCP does, so the coordinator configures from Fox's first report.
- **The call.** `automatic_config()` becomes `allow_automatic_config(skip_settings, keep_user_settings=(), include_pv_only=True)`, then `refresh_discovery()`:
  - `skip_settings` is `("pv_today", "pv_power")` when `fox_automatic_ignore_pv` is set, else `()`.
  - `keep_user_settings=()` matches today, where every key is overwritten.
  - `include_pv_only` follows the previous rule (#2943): true while some Fox battery inverter has no PV of its own, and also true when Fox drives no battery at all (Fox solar beside another manufacturer's battery). Fox re-sends its options whenever the devices change that answer. *Revised after the final review and confirmed by Trefor, 4 Dec 2026: the code before this change was right for a battery plus PV-only site, and with no Fox battery the PV-only device is kept. The first draft counted PV-only devices always.*
- **No coordinator** (a bare base): one Warn line, and nothing is configured.
- **No device qualifies** as a battery inverter: one Warn line saying so and why (no battery, no scheduler or no capacity), and no exception. The record refreshes every cycle, so a device whose detail arrives later is configured then. This replaces today's `ValueError`, which only made `run()` retry.
  - The failure belongs to Predbat as a whole, not to Fox (Trefor, 4 Dec 2026). With no inverter configured by anything, `Inverter` already stops with "inverter_type is not set yet - waiting for ... to configure this inverter" (`inverter.py`). A Fox solar-only site whose battery is another manufacturer's therefore runs. Its Fox PV is added to `pv_today`/`pv_power` (`include_pv_only`) when that battery is configured through discovery. When the battery is configured by hand in `apps.yaml`, the coordinator still decides `pv_today`/`pv_power`, and only those: the hand-written lists with the Fox PV added after them (Trefor, 4 Dec 2026, after the PR review: "if there isn't a fox battery then solar will be discovered").
- **`fox_automatic` off:** nothing changes. Fox publishes and reports, and configures nothing.

### Legacy plan and checker

- **`_legacy_bindings()`** is today's `automatic_config()` body returning `{setting: value}`. It is pure, and gives `{}` when no device qualifies. It exists only for the checker, to be deleted once the checker has been quiet on real installs.
- **`check_automatic_config(slots)`** follows GivTCP's:
  - It finds each driven device's slot through `discovery_slot_map()` and compares per-slot settings at that slot.
  - It compares summed settings by content, not order, since order does not change a sum and the coordinator's order differs from today's.
    - Every entity id the legacy list holds must be in the live list.
    - Zero stand-ins are ignored on both sides: today's single `[0]` and discovery's per-slot `0` both sum to 0.
    - Further live entries are not differences: the user's extras, or another source's inverters.
    - An entity id the live list holds twice is a Warn: generation counted twice.
  - It does not compare `num_inverters`.
  - It skips a skipped setting.
- **Any other difference** is a Warn line. The checker logs one "matches" line when there are no Warns. It is synchronous, does no I/O, never raises, and changes no configuration.

## Behaviour changes for the release note

- Fox Cloud configures through discovery. `apps.yaml` inverter entries are replaced from Fox's records, as with GE Cloud.
- A Fox PV-only device is counted in `pv_today`/`pv_power` as today (#2943), and also when Fox has no battery inverter at all, so Fox solar beside another manufacturer's battery is counted.
- An inverter configured by hand as `FoxESS`/`FoxCloud` beside discovery's Fox inverters is kept, and Predbat warns that it is probably the same inverter (today's configuration overwrote it).
- No battery inverter found is now a warning, not a component error.

## Testing

- **Coordinator:** `extra_entities` validation (closed keys, entity-id only, credential guard, non-list).
- **Bindings:**
  - extras appended after slot entries and before site extras;
  - not added for standby records or skipped settings;
  - deduplicated against the user's entries;
  - kept for a retained entry;
  - for `pv_power`, landing after the slot-indexed part.
- **Contract:** `assert_record_agrees` / `assert_record_binds_nothing_extra` understand `extra_entities`, so the existing Fox agreement test checks the both-PV-and-CT2 device's third-party entries. Today it passes that device only because it compares entry `index` of the PV lists and never reaches the second entry.
- **Fox:**
  - the record's `extra_entities`;
  - opt-in arguments, including `fox_automatic_ignore_pv`;
  - opting in before the first report;
  - no exception when nothing qualifies;
  - `_legacy_bindings()` equal to today's writes, by converting the existing `automatic_config()` tests;
  - the checker's Info and Warn lines.
- **Acceptance, with a real `FoxAPI` against the real `Coordinator`.** For each site below, discovery's args sum to the same `pv_today`/`pv_power` as `_legacy_bindings()`, and the checker logs no Warn:
  - one battery inverter with PV;
  - two battery inverters;
  - a battery inverter plus a PV-only device;
  - a battery inverter with PV and a CT2 generator;
  - a battery inverter whose only generation is CT2;
  - `fox_automatic_ignore_pv`;
  - nothing qualifying.

## Documentation

- `docs/discovery-catalogue.md`: the `extra_entities` container.
- `docs/components.md` (Fox): configured through discovery; the PV-only and no-battery behaviour changes.

## Left to the builder

- Exact log wording. It follows GE Cloud's and GivTCP's lines.
- Whether the multiset comparison is shared with GivTCP's checker or local to Fox.
