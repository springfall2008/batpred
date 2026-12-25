# Debug journal

Notes distilled from maintainer debugging sessions and triage-bot runs on this repo (June–November 2026), for whoever is triaging an issue next.

Every entry is an observation from a past investigation, not a statement about current main. The code moves. Use these as "look here first", confirm against the working tree before you put anything in a comment, and say what you actually confirmed rather than what this file says.

Compacted 2026-11-05 from 730KB of per-issue detail, and consolidated again on 2026-11-23, 2026-11-27, 2026-11-30, 2026-12-01, 2026-12-05, 2026-12-06, 2026-12-09, 2026-12-12, 2026-12-19, 2026-12-22, 2026-12-23, 2026-12-24 and 2026-12-25 (the 2026-12-19 pass was a full fact-check against main that took it from 394KB to about 177KB). The story behind an entry is in the issue or PR it cites, and the last uncompacted version is `git show ea6ba38d:tools/debug-journal.md`.

## Replay the reporter's debug file

`predbat_debug.yaml` is a full state dump the harness replays against the current tree:

```bash
cd coverage
./run_all --debug_file <scratch>/predbat_debug.yaml > <scratch>/replay.log 2>&1
./run_all --debug_file <scratch>/predbat_debug.yaml --redo > <scratch>/replay-redo.log 2>&1
```

- `run_all` has no `#!` line: a shell runs it, Python's `subprocess` fails `OSError: [Errno 8] Exec format error`. Never `csh ./run_all`: csh cannot source the venv (`Badly placed ()'s`) and runs the system Python. Run it from `coverage/`.
- Grep the log first for the non-default block (`- <item> = <value> (default <value>)`). Output: `coverage/plan_orig.html`, `plan_final.json`, `<yaml>.actual.json`, overwritten each run.
- Without `--redo` you replay the dump's own rates, load model and Octopus slots. With `debug_enable` off (the default) the dump's `*_step` dicts are empty, so `KeyError: 0` means "add `--redo`" (GH#4853).
- A plain replay cannot reproduce live ML-forecast choices; a marginal ~10p mismatch is inconclusive (GH#5213). Grep the reporter's log for `Best export window` / `Best charge window`.
- Bot tooling: `tools/triage_test.sh <test>`, `tools/triage_replay.py`, or a temporary `TEST_REGISTRY` entry calling `run_single_debug(..., redo=True)`.
- **A replay cannot show what is rebuilt from entity history.** Under Load ML, `apply_load_ml_forecast_history()` backfills today from the ML sensor's `load_today_h1` history, which a dump lacks, so a Predicted line flat at zero since midnight is a replay artefact (GH#4523).
- **Forward replay** (`--replay_log`): re-plans through the log's later runs; `--override name=value`, `--replay_simulate`, `--replay_chart`/`--replay_json`. The log must run past the yaml, and most reporters take the yaml at the end (GH#6150): ask for an earlier History-view snapshot. `triage_replay.py` exits 3 when there is nothing to replay.
- `Replay input:` lines rebuild a cycle's inputs (formats pinned in `tests/test_log_replay_inputs.py`; unknown lines skipped). Those through `log_replay_changed()` repeat only on a change or a new day; `state`, load-forecast and `load divergence` lines come every cycle.
- **The replay runs on the dump's clock**: `read_debug_yaml()` restores `now_utc`/`midnight_utc`/`minutes_now`, and the harness never calls `update_time()` (`fetch_config_options()` is commented out in `run_single_debug()`), so date-valued state in a dump is evaluated against the dump's own day and never goes stale. Only values `fetch_config_options()`/`load_user_config()` rebuild are refreshed. Do not file "this dumped date is wall-clock dependent" without checking that path. (#3891 review)
- **PV outcome** (`--replay_pv_outcome pv10|pv50|pv90|actual|all`, PR #6448): the simulated battery gets the dump's forecast for that case while re-plans keep live forecasts. Needs `--replay_log`; the end SoC is credited at `battery_value_rate()`, so stop after the evening peak.

Loader failures before Predbat code runs:

- `could not determine a constructor for the tag '!secret'`: `DebugYamlLoader` has none (GH#5748); swap captured args for dummies in a copy.
- `DebugYamlLoader` is safe: it rebuilds only `DEBUG_YAML_OBJECT_CLASSES`, numeric arrays, numpy numeric scalars and tuples. `... object/apply:X` needs a numeric-only constructor, never a generic one; `Warn: ... load as plain dicts: X` means add the class, or `DEBUG_EXCLUDE_LIST` it if no replay reads it.

Normal lines, not the bug: `Prediction kernel stale binary ... - using Python engine` (plan still correct) and `Config item ... is below the minimum ... - clamping to ...`.

## Debug yaml can contain real secrets

Read dumps locally and never quote a raw block publicly unchecked.

- Dumps from before v8.54.3 can carry `args_from_apps_yaml` with resolved secrets; masked since PR #4910, so a current reporter need not rotate.
- `mask_secret_args()` is recursive and the one redaction path (`scrub_secrets()` delegates). `is_secret_key()` reads names only: `_key`/`password`/`secret`/`token`, plus components' `"secret": True` flags.
- **Entity attributes copied onto PredBat reach the dump verbatim**: `create_debug_yaml()` filters members by name, never value. A PredBat-level cache of attributes (`latitude`/`longitude`, calendar titles) needs a `DEBUG_EXCLUDE_LIST` entry (PR #6257 review).
- Discovery publishes identifiers by design (PR #5924): `Redactor` scrubs emails only, credentials are refused by field name. "My MPAN/serial is in discovery" is working as designed (`docs/discovery-catalogue.md`).
- `debug_history_enable` (default on) keeps 15 snapshots 3 h apart (~45 h) in `predbat_debug_history.tgz`, whatever `switch.predbat_debug_enable` says, downloadable from the History view (`/debug_history_download?id=`). For what Predbat commanded in a window, ask for HA recorder history: the control ledger keeps only the latest value (GH#5852).
- Logs are redacted at write time (`LogRedaction`). `!secret` resolves only through `secret_yaml_loader()`; a bare `yaml.load(x)` is ruamel.
- Issue line numbers may be against a PR branch. If `gh api .../pulls/<n>/comments` is denied, use `gh pr view --json`.

## Check configuration before code

Pull the non-default list first: `combine_export_slots`, `metric_min_improvement_export`/`_plan`, `best_soc_keep`, `metric_battery_value_scaling`, `metric_battery_value_export_scaling`, `metric_battery_cycle`, `metric_cloud_enable`, `load_scaling*`. "Configuration" is a legitimate outcome.

- Replay one setting change at a time and compare decisions, not the metric (an emptier final battery always looks cheaper).
- Read `optimise_all_windows()` end to end before calling a pass dead: the commented-out swap call is not the live one (GH#4478).
- End SoC is credited at `battery_value_rate()` (replacement cost), so near-parity export margins are ~1% and `metric_battery_value_scaling` just below 1 flips exports (GH#4840). Charge-to-export "loss" sums usually omit that credit (GH#5069).
- `battery_value_rate()` reads base-tariff terms built in `fetch_sensor_data()` before sessions; code installing rates elsewhere must rebuild them, and an old dump needs `--redo` (PR #5872). Its cap comes from `rate_max` alone, so a cost term added there is inert on a flat tariff: test flat and spread (PR #6209 review).
- Non-GBP tariffs (GH#3683, open): `currency_scale` (PR #6156) only widens the min/max of `input_number`s with unit exactly `p`, `p/kWh` or `p/kg`; calibrating planner heuristics is PR #6221 (open). `reset()` always sets `currency_scale`, so a `getattr(..., 1.0)` is a silent off-switch.
- Money-losing plans: grep `Previous plan best metric is ... and new plan best metric is ...`. Positive deltas under `metric_min_improvement_plan` are retention (GH#5616); negative every cycle is lock-in on stale windows (`should_replace_plan()`, GH#5686).
- `best_soc_keep` is a soft `metric_keep` penalty, never a reserve (GH#4961); only `set_reserve_enable` plus `reserve` is a hard floor. A manual SoC target in a 0p slot was inert until PR #6140 (2026-11-12).
- "No charge before an Axle/saving event" is usually config: manual `rate_low_threshold`, `combine_charge_slots`, `set_export_freeze_only` (GH#3994). A top-up is worth only `battery_value_rate()` minus the refill price (GH#5901).
- `HoldChrg` (within 1% of target, `set_discharge_during_charge`) is not `FrzChrg` (`is_freeze_charge()`). The hold band needs `inv_target_soc_percent < 100.0` (GH#2513); a 100% target flip-flopped until PR #6504 (2026-12-06).

`get_arg()`/validation traps:

- `key:` (null) defeats a bool, string or list default; int and float defaults fall back. A quoted `'1'`/`'y'` coerces to False.
- **A list read past its end returns `None`** (`Out of range index`), whatever the default. A bool read with `default=None` returns raw text (`bool("off")` is True): the default's type drives coercion (PR #6458).
- **`Warn: Return bad float value unavailable from <key>`** is a live read of a present but unparseable value, and sets `had_errors`; a missing entity takes the default quietly. Count `using default` lines in predbat.log: the History view carries one warning forward (GH#6449).
- A gated-off CONFIG_ITEM returns its declared default and is **never published as an entity**, so a doc that says "turn off `switch.predbat_x`" can name a switch the user cannot see, with the setting acting at its default: `inverter_set_charge_before` is `True` behind `expert_mode`, and `debug_enable` has been expert-gated since #6831. Check an item's `enable` and `default` before repeating an instruction, and note `balance_inverters_enable`'s switches default differently (`charge` Off, `crosscharge` On). Unknown apps.yaml keys are ignored silently (GH#4999, open). `validate_config()` enforces `"zero": False` only for `integer_list`, so treat a `sensor_list` 0 maximum as unset (PR #6247, PR #6315 review).
- **`TypeError: ... unhashable type: 'list'` from a history read**: a per-inverter list read without `index=` reached `get_history_wrapper()`. `minute_data_import_export()` sums a list, so two temperature sensors read ~2x (GH#6222).
- **`get_arg()` asks `get_ha_config()` before `self.args`** and returns that value raw (no entity resolution, no `required_unit`). For a name that *is* a CONFIG_ITEM it takes the item's saved `value` and never looks at `self.args`, so `self.args[name] = x` is invisible to later reads; only an `APPS_SCHEMA`-alone name falls through to `args` (`octopus_free_session`, `metric_octopus_*`, `pv_forecast_*`, `carbon_intensity`). Check which table the name is in before deciding which store to write. In tests, seeding `args` does not drive an entity-backed CONFIG_ITEM: seed HA state or shadow `get_arg` (PR #6578, PR #6300 review).
- `load_user_config()` and `expose_config()` write `default`/`value` into the instance's deep-copied `CONFIG_ITEMS`; a test re-running them must reset both, after `reset()` (PR #6098).
- **`get_arg(..., indirect=False)` returns the entity id, not the live value**: a cache key or change check built on it never moves (PR #6307 review).
- **Testing `temperature_enable` is not a test that the outdoor temperature feed runs** — the component is registered `required_true` with `default: True`, so unset is not "off". What decides is `heating_load.temperature_feed_wanted(enable, heat_pump)`: the setting when it is set, otherwise only `heat_pump == "yes"` (`auto` deliberately does not fetch, to avoid sending every home's location to Open-Meteo). `TemperatureAPI.feed_wanted()` combines that with the component's own enable. So `get_arg("temperature_enable", False)` answers False on a correctly configured heat-pump install; reuse the helper or read the temperature sensor's `results` attribute instead. (PR #6350 review, GH#6918. Suspected, unverified: a stopped feed returns early without republishing, so the last `results` lingers.)

## Test-order pollution (GH#5079)

- Since PR #5102 each registry test gets its own `create_predbat()`. Module- and class-level state can still leak (`PLOT_ENABLED`, `LogRedaction`'s lock).
- From `coverage/`: `./run_shuffle --hunt --quick` bisects to a (culprit, victim) repro. Also `--bisect <seed>`, `--campaign N`, `./run_all --shuffle`.
- `run_pre_commit` runs the quick suite only after the hooks pass, so a log ending at the hooks is not a green suite.

## Test registration and the coverage floor

- **Registration is not coverage.** An unregistered test file can run through another's import, a registered one can leave its module below floor, and a `TEST_REGISTRY` description is prose. Check function-level misses; the nightly `coverage-floor` job is the backstop (PRs #6579, #6639).
- **Never import generated `.py` fixtures from a `TemporaryDirectory()`**: once deleted, `coverage json`/`html` fail "No source for code". Use a per-PID directory cleared on entry, as `tests/test_web.py` does (PR #6579).
- **Weekday-name fixtures fail on some days**: `"Mon 03:00"` resolves to next Monday, past the plan handler's 48 h cap. Build it from the component's `now_utc` (PR #6627).
- **`TestHAInterface.get_state` returns `""` for a missing attribute** where the real one returns the default; drive sentinel fallbacks through an absent entity. Seeding an entity `"on"` flips a bool-default `get_arg` whose value is that entity id (PR #6637).

## The shared clock is rewound for ~0.8s every hour

`calculate_yesterday()` sets `midnight_utc` back a day and `minutes_now = 0` on the shared `PredBat`, unlocked, while other threads read it live.

- Off-thread readers are hit: manual overrides (GH#4900, fixed with `manual_time_origin()`) and component PV buckets (GH#4804). `ComponentBase` derives its clock from `now_utc`; `PredBat` mixins such as `Octopus` still read the fake.
- Code inside the fake must pass the real `minutes_now` to history indexing (GH#5004).
- On a "shifted by one day" report, check this first.

## Per-integration notes

Grep for the named symbol rather than trusting a line number.

### Fox (`fox.py`)

- Cloud errno 42015/44096 = setting unsupported (`FOX_SETTINGS_UNSUPPORTED_ERRNO`): marked unavailable, never polled or written again; Info for `/device/setting/` URLs (Warn before PR #5840).
- **`fox_automatic` is a discovery record apps.yaml cannot override**: it binds `soc_max`, `inverter_limit`, `battery_rate_max`, `reserve`, `battery_min_soc`, `export_limit` and the schedule controls; escape hatch `fox_automatic: false`. Device MaxSoc is not bound to the planner (GH#5395, open).
- `battery_min_soc` binds to `sensor.<prefix>_fox_<sn>_battery_reserve_min`, seeded from the scheduler's `properties.fdsoc.range.min` (10 if absent), so the plan floor is the device minimum. (GH#2004)
- With the Mode Scheduler disabled, `compute_schedule()` shows the charge window from the legacy `forceChargeTime` read, which Predbat cannot clear (`set_battery_charging_time()` has no production caller).
- `didn't complete got X` on Fox Cloud is a genuine failure, but the verify read is slow: old value at 3 s, new one after ~18 s.
- Reserve never reads back (GH#5821, open): "Current reserve is X%, already at target" echoes Predbat's own write. Fox accepts `minSocOnGrid: 100` yet still discharges.
- **Local `FoxESS` is template-only**: `templates/fox.yaml` drives `select.foxess_work_mode`, binds `reserve:` to `number.foxess_min_soc_on_grid` (100% stops grid-connected discharge), and the type has no time window, charge enable or idle time, so no scheduler is written (GH#4961). Reporter-reported: on H1-G2 the 48000 scheduler is cloud-only (GH#6342).
- Live data refresh is an age gate on the 60 s loop (`_needs_refresh("device_values", realtime_refresh_minutes)`, `fox_poll_seconds`, default 5 min); a failed poll retries next tick. "Up to 10 minutes stale" = one poll plus one plan interval. (GH#6138)
- Test trap: `MockFoxAPIWithRequests` never calls `initialize()`, so a new attribute set there fails run()-based tests as `ERROR: Fox API test failed with exception:` with an empty message. Seed it in the mock's `__init__`.
- `Fox: Has run out of API calls for today ...: sleeping...` (errno 40402) sleeps 5 minutes per call for the rest of the day; nothing latches it. A ~5-minute gap then a failed write is this. (GH#6282)
- Bank SoC averages `soc_1..soc_N` skipping entries not `> 0`, so a pack at 0% is skipped by design; a "multiply by 2" workaround is pre-PR #3770 arithmetic. (GH#3542)
- Tests: `./run_all --test fox_api --test fox_oauth`

### Solis (`solis.py`)

- CID 636 (`SOLIS_CID_STORAGE_MODE`, 43110) is a bit mask. On "4B and above" firmware (`is_tou_v2_mode()`) per-slot registers drive timed charging and TOU bit 1 is refused, so CID 636 verify warnings are that bit, not a failed write (GH#4707). Never infer V1/V2 from one read-back (GH#4774). No `setting storage mode to` lines = the HA select handler wrote it.
- TOU V2 keeps only one of a slot's charge/discharge enables on, and `read_and_write_cid()` verifies only the CID it wrote, so a dropped partner enable is invisible; resolve such conflicts on the write path. (GH#6210)
- PV-only detection: `_reports_no_battery()`, `SOLIS_GRID_TIED_MACHINE_PATTERN`; Cloud alternates `batteryType` `'0'`/`'0.0'`, so match by value (`_reads_zero()`).
- Discovery beats apps.yaml (grep `auto-discovery wins`) for `charge_limit`, `export_limit`, `battery_rate_max`, `battery_scaling`; only opt-out `solis_automatic: false`.
- Slot current cap (`slot_current_limits()`): CID 7224/7226, else 60 A (`SOLIS_SLOT_CURRENT_DEFAULT_AMPS`), unseen by the planner, so set `inverter_limit_discharge` (GH#5068). The entity republishes the clamped cache at live voltage (`didn't complete got 3094.0` each cycle); grep `CID 5967 ... is set to` for what reached the inverter (GH#4184). Tests: seed `cached_values`.
- API: `B0115` and `R0000` (daily allowance gone) are never retried; `_with_retry()` catches only `SolisAPIError`. `B0072`/`B0673` are unclassified; B0673 carries B0600's text, so classify by code.
- Open: one unreachable inverter holds the component in startup backoff (GH#5093; list working SNs in `solis_inverter_sn`). `"1234567890_00"` passes `parse_cid_int()` because `int()` accepts `_` (GH#5190).
- `reserve` is CID 157, a floor only while CID 636 bit 4 (`SOLIS_BIT_BACKUP_MODE`) is set, so the bit is always set. Non-slot events wait for the next `run()`.
- **SolisCloud oscillating at its hold level** (charge/discharge alternating, mode 19↔17): `hold_reserve_percent()` returns target+1 unless the type sets `reserve_above_soc_charges_from_grid` (only EnphaseCloud, TESLA), and this inverter imports to reach it. Predbat publishes `predbat_solis_<sn>_*`, not `inverter_control_<sn>_*`. (GH#6333, open)
- `H M` time types (`GS_fb00`, most cloud subtypes) rewrite time entities every cycle by design (#1529): first suspect for "hammers my Solis with writes". Test trap: `number_event_handler()` takes the SN from `parts[0]`; use underscore-free mock SNs.
- `charge_discharge_time_windows[sn]` is decoded once at startup, then plan-driven. A new `seconds % 300`/`% 3600` block in `run()` must be checked against the `run(first=False)` tests.
- `Warn: Solis handover unconfirmed` latches while `set_read_only` is on; `Schedule cleanup rejected for CID ...` is a refused write. Handover runs only for `inverter_needs_reset_force == "set_read_only"` with the switch `on` (`read_only_reset_authorised()`), so an automatic trigger using that sentinel writes nothing. A Demo entry costs ~8+4N of ~200 requests/day.
- First question on a hold report: which route — FB00 entities, the Solis Cloud component, or a third-party select. A user automation keyed on `predbat.status` can defeat any hold; landed `backup_soc` writes with the mode still Self-Use are not an enforced hold. (GH#5852)
- `has_reserve_soc: false` types (Ginlong custom types, `solis_rc` in `templates/solis_local.yaml`): a user `reserve:` is read once then replaced by a dummy; the floor is `max(set_reserve_min, battery_min_soc)`.
- Pho3niX90 `solis_modbus`: plain `Battery Power` is unsigned (sign in 33135), `Battery Power Net` signed, discharge positive; map `battery_power` to the net sensor without `battery_power_invert` (main's template maps the plain one; PR #6088 open). 43110 is shared by `select.*_storage_mode` and the grid-charge switch: write the select first. Modes: Self-Use 1, +Reserve 17, Feed-in 64, +Reserve 80.
- Tests: `./run_all --test solis`

### Solis Modbus (`GS`, `GS_fb00` in `inverter.py`)

- The Energy Storage Control Switch (43110, `energy_control_switch`) has two writers: `GS` via `mimic_target_soc()` → `alt_charge_discharge_enable()` (35/33); `GS_fb00` via `write_solis_energy_control()` from `adjust_charge_immediate()` (49, or 17 freeze/hold) and `adjust_export_immediate()` (49, or 64 freeze export). A third writer would flip it twice a cycle.
- `energy_control_switch` must be a select with the exact `SOLAX_SOLIS_MODES_FB00` option names; anything else falls through silently. Unset, nothing is written and `missing_warning` says what cannot be enforced (hourly Warn, PR #6305). Check the entity's `options` first. (GH#5834, GH#5852)
- Bit 4 (Battery Reserve) makes `backup_mode_soc` (43024) a discharge floor. FB00 plugin names differ (Self-Use is 33).
- `set_current_from_power()` re-asserts `timed_*_current` on every rate call; `inv_charge_discharge_with_rate` zeroes only the power register. Open: GH#3914, GH#3868 (HV amp conversion). The hold lever is only `timed_*_current`, so it is window-scoped (GH#5152, open).
- GS full-rate bursts during Hold/Freeze fixed in PR #6119 (2026-11-21, `current_holds`). GS logs `Inverter does not support charge freeze - disabled` yet shows `Freeze charging`: `is_freeze_charge()` keys on limit==reserve. (GH#5972)
- Test trap: a bare `GS` mock lacks `timed_charge_current`/`timed_discharge_current`/`energy_control_switch`, so writes log `No entity_id for ...` and no-op; seed them plus `battery_voltage`/`soc_percent`.
- Modbus-path types (`GS`, `GS_fb00`, `SX4`, Sofar) have no component: control args come only from the template and `create_missing_arg()` dummies the rest, so a missed `charge_limit` logs `No entity_id for charge_limit` every change (GH#5129).
- `adjust_force_export()` tests only `"discharge_start_time" in args` and never reads the `discharge_start_hour`/`_minute` its warning names, and the hour/minute writes sit inside that branch: `templates/ginlong_solis.yaml` ships only the hour/minute pairs, so nothing ever arms or disarms its timed export slot, and "disarm a stale slot by writing `00:00:00`" is a no-op there. (PR #5027 review, read on main)
- solax_modbus tables (`SOLAX_SOLIS_MODES`/`_NEW`) compute only 33/35, meaning different things in each; write the table name, never a number. `GS` has no feed-in priority.
- `GS` with the plain plugin on FB00 firmware writes 35, reads 33 and never exports: use `GS_fb00`. Cloud credentials without `solis_automatic: True` make `solis.py` fight the modbus path.
- Tests: `./run_all --test inverter` (`solis_fb00_*`, `solis_gs_*`)

### SolaX (`solax.py`)

- `10402` (token/auth) is retried in-request by `request_wrapper()`; every cycle while data flows suggests a second client on one `solax_client_id` (suspected). Count `error 10402` against `Fetched ... successfully`.
- Minimum SOC is clamped at 10% (`SOLAX_MIN_RESERVE_PERCENT`), so `battery_min_soc` is auto-configured.
- `No solar forecast data was returned from HA sensors` with the SolaX template = no PV forecast source configured.
- Plant `totalYield` includes inverter AC output, so `pv_today` uses `get_plant_pv_yield()`; device `dailyYield` reads 0 once asleep; third-party PV is invisible, so `total_load` under-reads. Lifetime counters can dip and recover (`hold_counter_dip()`, GH#5388 open).
- Realtime payloads carry explicit `null`s, so `dict.get(key, 0)` is inert: use `or 0`. `publish_plant_info()` runs first in `run()`, so a crash there skips the rest (GH#5893).
- `plant_inverters` is keyed by the raw plant ID; entity names lowercase it. With no battery `ratedPower`, `get_max_power_battery()` uses the inverter rating. Never infer a battery from model name or power.
- `SOLAX_COMMAND_STATUS` 3 is cloud issuance only, 4/5 device execution. `apply_controls()` re-sends the same mode every 15 min, faulted or not; `_device_status` covers batteries too (filter deviceType 1); a failed poll keeps stale values. (GH#5996)
- solax-modbus (HA) owns `write to register 0x56 was not confirmed and was queued for retry` and `stopping powercontrolmode8_trigger ... ['house_load_alt']` (a disabled-by-default sensor cancels Mode 8). Predbat logs success; read the integration log. (#6059)
- A synthetic `<inverter_sn>_battery` device has `registerNo: None` and its record carries the pack's own `deviceSn`, so a `deviceSn == key` check never matches it. (code-read)

### Sigenergy (`sigenergy.py`)

- Totals reset around EU midnight; `fetch_history_totals` clamps monotonically ("totals went backwards overnight").
- `SIG` is `has_reserve_soc: False`; `reserve_via_discharge_rate` (PR #6164) holds the floor with discharge rate 0 (within 1%, released above +2%), so a SIG battery 1–2% above `set_reserve_min` at rate 0 is working. `SIGCLOUD` is excluded (zero rate blocks PV charging): reserve is model-only there. (GH#4728)
- **A Sigenergy Cloud hold must be a 0 kW charge command, not self-consumption** — `selfConsumption` with `chargingPower 0` still served the whole house load from the battery (grid import ~0) on a live plant, so a planned freeze drained it and Predbat charged it back, alternating every 5–15 minutes. All three holds now send one charge command at 0 kW with PV priority, which lapses after 15 minutes unless resent. Reading `chargingPower` as bidirectional is the trap. (PR #6764, 2026-12-21)
- `Applying mode=eco ... duration=720min` comes only from the no-window fall-through. With `sigenergy_automatic: False` and no component control entity in apps.yaml, `_controls_bound()` blocks `apply_controls()` and warns once. `fetch_controls()` runs only when `first`.
- `ComponentBase` keeps `first = True` until `run()` returns truthy, so a backoff retry re-runs startup and `load_cached_data()` restores a cached `onboard_status`; save a status set on a failure path before returning. predbat-saas reads `onboard_status`, so a new value lags there. (GH#5844, code-read)
- Freeze/hold automations drive plant `..._charging_power` and inverter `..._charge_power` (GH#4911/#5459).
- Export limit: `antiReflux` off → 99999, on → `gridMaxBackfeedPowerW` (`overwrite=False`). MQTT 3.1.1 hides a refused `openapi/change` subscription.
- `backupCutOffSOC%` → `battery_min_soc` (plan floor), `dischargeCutOffSOC%` → reserve (execution only); the `set_reserve_min` self-heal follows the plant up, never down.
- Hold-band trap: `SIG` is `has_target_soc: False`, `SIGCLOUD` True; the ±1% band lives in the execute hold gate, the disarm branch and `prediction.py`'s mirror rule, which must move together.
- Operating-mode writes have no observed effect while onboarded (author-reported); only offboarding releases VPP.
- MQTT `period` data can lag ~2 h; freshness is `statisticsTime` (`mqtt_data_lag`); messages carry only changed fields. Never set `last_mqtt_update` from `statisticsTime`: `check_clock_skew()` would restart the app.
- DC car charge missing from load fixed in PR #6743 (2026-12-13); the `ev_power` display can still read 0 (MQTT `period` and `realtimeInfo` hardcode it). (GH#5915)
- Out of a window the rate entities are only mode signals, but `balance_inverters()`' out-of-window `intent[id]["discharge_rate"] = 0` (in `utils.py`) pins since #6047's Demand discharge hold: "a balancer hold that starts biting".
- Ceiling = sum of module `ratedChargePower`/`ratedDischargePower`, raised to the plant's MQTT maxima (`inverter_ceilings`, rejected above 1.5×). `inverter_limit` takes feed-in, so grid charge is clipped when absorption is higher. (GH#5784)
- Onboarding: 13001 → `invalid_system_id`; HTTP 403 on a device list = app key not authorised, and `onboard_systems()`'s `codeList` says why. `1201 Access restriction for /openapi/system` is a global 5-minute throttle shared by every instance on the key; with `system_id` set it is never read, and it must never fall through to onboarding.
- `ratedEnergy` is kWh (9.04 per module); values above 100 are treated as Ah (older responses).
- The battery heating pad is invisible (no register; Modbus preheat answers illegal-address): it shows only as an AC-balance surplus while charging cold. (GH#6349)
- Remote EMS automation doing nothing: `select.sigen_plant_remote_ems_control_mode` and the import-limit number ship registry-disabled; enabling needs a Remote EMS toggle or HA restart (docs PR #6359, #6357).
- `sigenergy_auth_method: oauth` cannot work self-hosted (token only from the host's refresh provider), looping on `The OAuth refresh service gave no fresh token`. Use `api_key`.
- Tests: `./run_all --test sigenergy`

### AlphaESS (`alphaess.py`)

- The Open API has no forced-export, working-mode or dispatch endpoint: Force Export exports only surplus, Freeze Export equals Demand. Use `Control charge`; forced export needs local Modbus.
- Once a discharge window is configured (`ctrDis=1`) firmware discharges only inside it; `execute.py` has no AlphaESS case, so an early window bars house load (GH#4723, open).
- `batUseCap` below 10 is rejected (errno `10001`); Predbat floors it at 10%.
- Hold is an enabled 10% target at 100 W, not zero rate; below 10% SoC that is a 100 W charge request (untested on hardware).
- Tests: `./run_all --test alphaess_control`

### Ohme (`ohme.py`)

- Vendored, pinned `dan-r/ohmepy` (`VERSION` in `ohme.py`, upstream in `ohme/const.py`). A `File "/config/ohme.py"` traceback is the vendored client.
- `/v1/chargeSessions/...` 404s: `No static resource` = withdrawn route (GH#4719); `ActiveChargeSessionDB ... not found` = no active session (GH#5444, open).
- Open (GH#4952): `slot_list()` energy is `watts * hours` with `watts` a per-slot cap (2.55x over); slots publish as `AT_HOME` dispatches without `source`, so `rate_add_io_slots()` prices them low.
- With `ohme_control` off, Ohme's own schedule is the car plan (`reprice_charger_schedule_slots()`); slot ownership checks live Intelligent devices (`is_ohme_charger()`). (PRs #5401/#5405)
- `CONNECTED_STATUSES` excludes FINISHED, so with `ohme_control: true` an idle car reads unplanned (GH#5444; workaround `ohme_control: false`). Car slots come from `allSessionSlots`, filled only once a session is live, in both modes.
- `car_charging_energy` bound to a car *battery level* sensor makes daylight blocks read exactly 0.0 load (`get_filtered_load_minute()` floors at zero); a car total above the house total is the tell. Use `sensor.ohme_session_energy`. (GH#3023)
- A car Ohme cannot read is published as a real 0% (`or 0`). Ohme's sensor counts as a configured `car_charging_soc`, which stands down `car_manual_soc_config()`'s tracking; a user's own sensor is kept since PR #6495 (2026-12-04). (GH#6475)
- Tests: `./run_all --test ohme`

### Solcast (`solcast.py`)

- `max_kwh` stays 9999 on the Solcast and HA-sensor paths, so "Raw forecast exceeds the array ceiling" never fires for Solcast (GH#4730, closed unfixed).
- Copy a `get_state()` attribute container before mutating it — it is the cache's own object (P10/P90 doubling each fetch, fixed in PR #6055). (GH#6049)
- `Replay input: PV forecast changed` rows log the post-calibration series. A ~30-minute step is Predbat's read cadence. `detailedForecast` is kW per slot: 30-minute values sum to 2× the day's kWh.
- `fetch_pv_forecast()` order: Forecast.Solar (with Open-Meteo first or as backup per `forecast_solar_open_meteo_first`/`_backup`) → `open_meteo_forecast` → Solcast direct → HA sensors. Either of the first two means Solcast is never used; `solcast_api_key` beats `pv_forecast_*` sensors.
- Solcast direct has no fallback source (GH#5545, open): a failed call returns the stale cache; key a backup off `solcast_last_success_timestamp`. The Solar component reports unhealthy on a stale refresh (PR #6554).
- **A failed Solcast poll retries every plan cycle** — `cache_get_url()` rate-limits only Forecast.Solar (a 429 sets `forecast_solar_rate_limit_until` 60–120 minutes ahead); the Solcast arm caches nothing on failure, and `download_solcast_data()` re-saves only the *parsed* forecast under `solcast_data`, so the `max_age` gate on the `solar` entry never advances. `solcast_poll_hours` therefore gates only *successful* polls, and `Warn: SolarAPI: Error downloading data from url ..., code 429` repeats every `plan_interval_minutes`. Not 429-specific: a 401 from a wrong key repeats at the same cadence. The plan is unharmed — the cached forecast is merged and the status says `<source> forecast not refreshed since <time>, using cached data` (`note_failed_forecast`) — so the cost is requests and log noise. A fix needs its own backoff: the Forecast.Solar hold would cost up to 2 h of recovery. (GH#4244, read on main 2026-12-25)
- `sensor.<prefix>_pv_forecast_h0` state is calibrated; raw is the `now` attribute, and calibration reads `..._pv_forecast_h0_uncalibrated`. `history_attribute(attributes=True)` drops points lacking the key unless `fallback_to_state=True`.
- `sensor.<prefix>_pv_forecast_raw` always carries `relative_time`; missing means no forecast source.
- Open-Meteo builds P10/P90 as ensemble ratios on P50, so `pv_estimate90` can spike, bounded by 1.2 × kWp.
- P10/P90 from a band-supplying provider are scaled by P50's factor (`calibrate_band`), so a cloudy week drags the band down; only Forecast.Solar uses `best_day_scaling`/`worst_day_scaling`. Guards: P10 ≤ P50 ≤ P90 ≤ 1.2 × kWp. (GH#6204)
- On "small values misbehaving", grep `dp2(`/`dp4(` in accumulation loops first.
- Calibration is a 28-day evidence store (`fit_pv_calibration()`): day factor and half-hour shape shrunk toward 1, 3.5-day half-life, 0-PV days excluded; under 3 days logs `Not enough valid days of evidence for calibration`. Band and peak use 7 days. Wiping `pv_calibration_evidence` re-derives the same answer.
- Open-Meteo has no `horizon` parameter; Predbat has only monthly `shading_factors`.
- Open-Meteo radiation is the mean over the preceding hour (read ~30 min late until PR #6237, 2026-11-21). Inside the solar fetch the `pv_forecast()` dict has negative minute keys in UTC, so code taking `min(keys)` sees yesterday.
- Test traps: the solar mock matches the first key that is a URL substring (`api.open-meteo.com` is inside `ensemble-api...`); patch `solcast.history_attribute_to_minute_data`; `now_utc_exact` is wall-clock while `minutes_now`/`midnight_utc` are frozen.
- Tests: `./run_all --test solcast`, plus `-k pv_calibration`.

### HA write/verify (`ha.py`, `inverter.py`)

- **A same-cycle re-read cannot confirm a device change**: `get_state(refresh=True)` re-reads only without an `ha_key`, so verify reads the websocket cache. Confirm on the next cycle or via `write_and_poll_*`, which sleep and retry.
- `write_and_poll_value()` POSTs `/api/states/` for `sensor.*`, so a control bound to a sensor "succeeds" with no device write. Compare the dump's `args` with `args_from_apps_yaml` (GH#4738).
- An `input_number` helper copied to the device by a user automation verifies against the helper, so a failed copy logs success and is never retried; the automation needs a time trigger. (GH#6314)
- A `select`/`number`/`switch` write to a Predbat-published control loops back to its own handler (PR #6230): no `call_service` event reaches HA, so user automations keyed on it see nothing.
- `call_service_template()` logs `was not accepted, it will be retried next cycle`; most `call_service_wrapper()` sites discard the result, and `adjust_*` writers notify/MQTT regardless (GH#4845, open).
- **A failed service call returns `None`, not `False`** — `HAInterface.call_service()` answers `True` on success and `None` for every failure (websocket error, HA-side error, the 2-minute timeout); only `call_service_wrapper`'s no-HA branch returns `False`. So `if result is False:` logs success on every real failure. Test doubles that fail with `return False` hide it; make them return `None`. (PR #5027 review)
- **Loopback mode (no websocket) can only answer for `EVENT_LISTEN_LIST`**: `call_service()` returns `trigger_callback()`'s answer, True only for a domain/service listed there (switch, button, number, select, update), so a standalone press of any third-party integration service reads as a failure with nothing wrong. (PR #5027 review)
- `write_and_poll_switch()` sends `<domain>/turn_on`, so a `select.*` retries every cycle (GH#5637). `write_and_poll_option()` never snaps to `options` (GH#4947) and strips seconds only from a healthy `HH:MM` state, so `unknown` gives `didn't complete got unknown`.
- Changing `charge_time_format` from `"HH:MM:SS"`, or a capability flag false, swaps controls for `sensor.predbat_*` dummies.
- `didn't complete got X`: stuck at the previous target = cache echo; moving = settling; stuck at the pre-write value = the service call failed (grep `Web Socket result failed`). Trace the value from the `adjust_*` caller. **If `got` is the value you asked for, rounded, the write landed and the check failed**: `write_and_poll_value()` compares exactly unless the caller passes a tolerance (`fuzzy` defaults to 0), so a watt or percent a device quantises never verifies — size it with `rate_tolerances()` (5% of the rate ceiling) as `adjust_discharge_rate()` does. (#5027 review)
- Without `discharge_stop_service`, `charge_stop_service` is sent with `domain="discharge"` (GH#5094, open); the idle-export branch can log stop → start → stop in one run (GH#6340, PR #6343 open), visible only with `repeat: true`.
- `adjust_reserve(0)` on `resetReserve` has no isCharging guard, so a hook using the reserve as its charge signal loses (GH#5300, open). Reserve 0 `already at target` = a dummy arg.
- Overshoot tries `charge_freeze_service` before `charge_stop_service`, so "Hold charging" either floors at the target (reserve-hold) or holds current SoC (mode-freeze). Missing service lines usually mean "previously called".
- `predbat.control_failures` (24h, `control_failures_total`, last 20 events) is the first read on "didn't charge/hold"; small 24h vs large total = chronic. It judges only Charging, Exporting and the freezes, and stops at the reported target. `restored` is also set by the publish path; use `restored_added`. (GH#5748)
- `measured_w` is inverted without `battery_power_invert`, so good charges flag as failures; check one reading against SoC direction (GH#6375).
- Exporting fails only below `FAIL_FRACTION` (0.25) of the deliverable rate, so load-following under a 1 kW house load passes a 2.5 kW request (GH#6421, open). Freeze tolerance is a hard-coded `FLOOR_W = 200`; `inverter_battery_rate_min` is not consulted (GH#6199).
- `charging at 4W vs 707W` near full: the expected rate is capped by the rate grid's top cell (`expected_battery_rates()`); check that cell first. (GH#6330) A **configured** curve was never the answer either — since PR #6818 `charge_taper_fraction()` tells `judge_reading()` how deep into the taper this SoC is, and at `TAPER_FRACTION` (0.5) or less only a stall below `TAPER_STALL_W` (50 W) fails, whatever the curve says in W. For an older log, a top cell of ~0.33 is 1980 W on a 6 kW battery, far above the old 200 W floor, which is why adding a curve did not silence it. (GH#6508, GH#2513)
- Nothing re-sends a failed command (writers skip "No write needed"); GE Cloud alone re-reads after a failure (PR #6397). `observe_control_failures()` also runs on the 60 s poll, outside `execute_plan()`. (GH#6344)
- `ControlMonitor` confirms after `CONFIRM_READINGS` (3) past a grace of the poll interval + 60 s, so slow-polled GE Cloud never confirms in a 30-minute slot; yet only `MIN_GAP_S` (30 s) filters repeats, so one stale value can confirm. (code-read)
- Sensors gone after an HA restart until Predbat restarted: the state cache is re-read again by PR #6464 (2026-12-06; `refresh_states_after_reconnect()` from the 15 s loop, waiting for HA to report RUNNING), older tell `Creating dummy entity` ten times in a second. (GH#6355) That half only *reads*: an entity published solely through `Output.dashboard_item()` (the ML load forecast, slow-cycle component sensors) is not reposted until its own cycle, which is the gap PR #6505's `republish_dashboard()` fills. (GH#6882)
- An entity removed from HA stays in the state cache (the `state_changed` handler ignores a falsy `new_state`) until `update_states()`, so a `get_state()` hit is not a liveness test. (code-read)
- `number_event: <entity> = X` means something outside Predbat set its helper; Predbat's own write-back logs none. (GH#3277)
- Tests: `./run_all --test inverter`

### GE Cloud (`gecloud.py`)

- Null cloud fields: `merge_non_null(fresh, previous)` keeps the last good value, so a failed poll feeds stale SoC/power. It always returns a copy, so object identity never detects a failed read; judge the raw response, as `meter_has_load_reading()` does. (GH#6476)
- Status `time` fields advance irregularly (10–25 minutes apart) and skew reaches ~112 s during export, so a freshness gate on them rejects ordinary frames; read `live_display_samples` first. (closed PR #5868)
- **GE Cloud goes quiet until midnight / HTTP 429**: a personal key has a daily allowance. A 429 is not retried: calls are held off to just after midnight UK time (else a minute doubling to an hour), shown in the status. `ge_cloud_status_poll_minutes` (5/10/15/30, default 5) sets the poll; one inverter uses ~260–300 calls a day at 15. Count with `./run_all --test gecloud_api_budget`. (GH#6471, PR #6476)
    - **Partner (OAuth) connections refused on and off every minute**: GivEnergy answers with `Retry-After` of a few seconds (a per-minute window), and the hold used to *be* that Retry-After, while one answered call reset the backoff, so the hold never grew and a pass of control reads was retried every minute. The log signature is "holding off ... for 8 seconds" alternating with "answering API calls again, after refusing them for 1 minutes". Retry-After is now only a floor, and a 429 within `RATE_LIMIT_COOLDOWN_SECONDS` of a hold ending carries on doubling from it. Seen across partner connections together, not on personal keys, so the limit looks shared by the partner client.
- At a slow poll the IOG low-load test is dated by `note_load_reading()`, only when `load_today` names a `_gecloud_` entity; `use_ge_cloud_data()` decides the source, and the history page may be 30 minutes old (`max_age_minutes`). A false `Control failure` at 15/30 minutes: the grace is `interval + 60` only for `GEC`/`GEE`, else `GRACE_S` (300 s); check `inverter_type`. (PR #6476)
- EV charger control ticks at each 5-minute clock mark (`charger_tick_due()`). A skipped start is recovered by `charger_control_drifted()`; a stop is re-sent every tick while the charger reports charging, so one that never lands means the tick never reached the send (`charger_control_state`, an early unplugged return). (#6076)
- Stale EVC power kept "Hold for car" on after a charger left Wi-Fi; fixed in PR #6458 (2026-11-30): `evc_data_stale()` publishes `unknown`. Check what a component publishes when its source goes quiet before using it as control input.
- `number_event` clamps to the register's `validation_rules` range silently, so a caller comparing with its pre-clamp target retries forever; only `adjust_reserve()` clamps first (GH#4831, open). A `writeonly` switch register rejects booleans with code -4: its rule is `exact:<value>`, supplied by `register_exact_value()` (PR #6396).
- Device codes: a 200 carrying -1/-2/-5/-6 is data to `async_get_inverter_data_retry()` (retries only `None`); settings calls log `Device <serial> Failed to read inverter setting id ...`. -1 is a server-side timeout; -3/-4/-7 never succeed; -2/-6/-7 hold that device off 5 minutes doubling to 30. Literal `{setting_id}` dates a log before PR #5800. (GH#5777)
- Every `/settings` entry becomes an entity, so a register missing from the dump was never listed (GH#5017). `python3 apps/predbat/gecloud.py --api-key <key> --write-entity number.probe_nothing 0` lists every register, writes nothing, and ends with a "Discovery review". `site/{uuid}` limits: only `enabled` restricts.
- Registers are read by purpose: `control_register_keys()` (scans args for gecloud entity ids) at startup and every 12 h, the rest every 7 days (log `Reading N control registers for <serial> (<reason>)`), so an app change can go unseen 12 h; `ge_cloud_poll_settings: true` restores the 10-minute sweep. v9.7.0–9.7.3 matched nothing (tell: milliseconds per register): delete the `gecloud` `settings_read` storage entry. (PR #6005, PR #6030)
- Discovery clears `GE_CLOUD_RESET_SETTINGS` (`pause_mode`, `discharge_target_soc`, rates, slots) at a slot whose record does not bind them, by design; `inverter_mode`/`export_limit` keep apps.yaml; `givtcp_rest` is never written. `battery_rate_max` binds only `max_charge_rate`.
- GIV-3HY: no eco register though `GEC` has `has_ge_eco_toggle` (warns once, PR #5647); `charge_power_rate` limits only grid charging, and a `grid_charge_only` attribute disables freeze export fleet-wide (GH#5082, open). `enable_default_options()` writes spare slots 2–10 as `00:00`, live for a minute at midnight there (GH#5371, open).
- **GivEnergy EMS**: Predbat drives the EMS (reserve → Discharge SOC % Limit 1, `discharge_target_soc` → Export, `charge_limit` → Charge, the `..._percent_limit_1` entities); battery inverters get rates only. `repair_ems_baseline()` keeps their eco off, limits at 100% and slot 1 of the EMS discharge and each charge/DC discharge at 00:00–23:59 (#3781). `adjust_force_export()` holds the export target at `int(reserve_percent)` but only where `discharge_target_soc` is in args, so a hand-written EMS config must bind the export slot's target as well as its times: unbound, the register keeps its old value and the plant drains below the reserve between cycles. (PR #6694, PR #6714; PR #6315 review)
- Behind a GivEnergy EMS, load history comes from `load_today` whatever `ge_cloud_data` says (`behind_ems()`; log `GE Cloud Data is not used behind a GivEnergy EMS`). EMS `load_today` read 30–200% high from `total.consumption`; fixed by `ems_load_balance()` in PR #6234 (2026-11-21).
- Tests: `./run_all --test ge_cloud`

### Teslemetry / Powerwall (`teslemetry.py`)

- Configured through the discovery coordinator with `keep_user_settings`, so hand settings and apps.yaml `battery_export_permitted` win; the old bindings are `_legacy_bindings()`, kept for comparison (PR #6659). The whole TOU schedule and `optimization_strategy` are pushed every cycle, so a Tesla-app edit reverts (GH#4600). Only `set_read_only` stops the scheduler. The tariff is never read back or in a debug yaml.
- **"Export overshoots" / "SoC above the Tesla app"**: `live_status` `percentage_charged` changes only every ~5 minutes and its `timestamp` is the request time. The component estimates SoC downward from `battery_power` between readings; `raw_percent`/`raw_age_seconds` hold Tesla's value. `tests/teslemetry_fake_cloud.py` is fresh every poll, unlike the cloud.
- TBC (`teslemetry_tbc_control`, default on) pushes `build_signal_tariff()` (buy 0/50/100p, sell 0/0/100p) in `autonomous`, so "app shows 0p/50p/100p" is normal; with no band in the tariff the mode is `self_consumption`. `MockTeslemetryAPI` defaults `tbc_control = False`.
- **Export band (TBC)**: `_export_band()` adds a discharge window only once it runs (earlier, Tesla holds the battery and the house imports; PR #5961) and at most 30 minutes ahead, stepped 20 minutes at a time on 5-minute edges (else Tesla defers a long flat band to its end; PR #6734, 2026-12-12). Clock-derived, so a restart rebuilds it. (GH#4887)
- Charge-window stall: since PR #6737 (2026-12-12) `run()` re-sends tuple and tariff once a committed charge sits under 200 W for 10 minutes, then every 30. `refresh_device_settings()` re-reads `site_info` hourly (PR #6511); `FORCED_ASSERT_SECONDS` (2 h) re-asserts all. (GH#5157)
- **Reserve, firmware 25.18.4**: only 0–80 and exactly 100 are honoured, and a reserve above SoC fills from the grid (~1.4 kW) even with grid charging off. `_settable_reserve()` holds 81–96 at 80, topping up with 100 when 3% below; 97+ sends 100. `inverter_reserve_full_only_above_80` costs top-ups into `metric_keep`, hence 98% holds. (GH#6046, PR #6437)
- A freeze arrives as reserve **floor(SoC)**, not SoC+1: `reserve_above_soc_charges_from_grid` caps `hold_reserve_percent()` (EnphaseCloud too, so Enphase "imports during a hold" is this); a car hold asks 100 above 80%. Freeze export is off (`support_discharge_freeze: False`, GH#5225). Replay: `--test teslemetry_sim`.
- `min_export_minutes` is 10 for TESLA (5 elsewhere); `drop_short_exports()` removes a shorter export, so an older "5-minute export did nothing" is this, not the export gate (GH#6434). TESLA/EnphaseCloud `can_span_midnight: False`: a window over midnight commits to 23:59 and re-commits (GH#5748).
- **`predbat_teslemetry_*` mode/reserve/export/grid-charging entities are intent, not readback**: `assert_device_state()` mirrors Predbat's writes; only mode and reserve take device values, hourly. `live_status` is ground truth and has no reserve. A flat SoC at 0 W idle is the device reserve as floor. (GH#6381, GH#6424, open)
- PW3 mode writes land then reverse (GH#5925, open): `backup` POSTed, `self_consumption` (~1.7 kW charge) read back; suspected Tesla self-scheduling, unestablished. `teslemetry_tbc_control: false` is no reliable workaround.
- **PW3 exports at nameplate for ~an hour with no export window planned** — a periodic Tesla self-calibration, every 30–90 days, which Tesla documents as ignoring grid-charging and export settings and discharging below the backup reserve. **There is no API marker for it**: `live_status` has no calibration field, and nothing in `teslemetry.py` mentions it, so it cannot be told from a genuine control failure by the data. Settings read back correctly, the SoC falls steeply and the episode stops near a scheduled write — check Tesla's Powerwall 3 calibration article before calling it a Predbat or Teslemetry bug. The GivEnergy-style calibration back-off cannot cover it either: `calibration_reported()` keys on an inverter-reported flag and a Powerwall reports none. (GH#6381, Tesla support confirmed 9–10 Dec 2026)
- `update_battery_export_permitted()`: `net_meter_mode` other than `battery_ok` = installer Solar Only, battery export planning off; `teslemetry_battery_export` overrides (GH#5710). A silent export and `battery_export_permitted` on has a second cause: the export rule and grid-charging flag *are* readable from `site_info`'s `components` (`customer_preferred_export_rule`, `disallow_charge_from_grid_with_solar_installed`), but `_last_sent` sets the write-dedupe cache from them, so a change made outside Predbat — the Tesla app, an automation, a second process during a rolling restart — is corrected within one recheck, not at once. `Warn: Teslemetry <setting> on the Powerwall is X but Predbat last set Y` reads as "the device disagrees" (it clamps, or something keeps changing it back), not as proof of an external edit. (PR #6511)
- `templates/tesla_powerwall.yaml` service hooks: a wrong-domain `charge_freeze_service` turns a hold into a grid charge (GH#5775); `charge_hold_service` does not exist (GH#6232).
- Test trap: TBC `sync_tariff()` tests are clock-flaky unless `get_minutes_now` is pinned inside the window; `build_*tariff()` calls are clock-free.
- Tests: `./run_all --test teslemetry`

### Sunsynk / DEYE (`sunsynk.py`, `deye.py`)

- Freeze export is gated by the per-slot power register (`sellTime{n}Pac`), hardware-confirmed; the energy mode alone does nothing. Every export writes `sysWorkMode=selling_first`; whether mode or slot flag governs is unsettled.
- Sunsynk mirrors the TOU block in `volt*`/`current*` fields: read them to prove a write landed, never write them (`SUNSYNK_SYSTEM_MODE_FIELDS`). A hold is the slot cap `SoC+1`; windows stop at 23:59 and re-roll.
- `control_active` ownership lasts 8 h: `(limit 480), requiring a fresh write` = expired. `has not applied Predbat's settings after N settings polls` = the cloud accepted it, the dongle never collected it. The "presses this on every cycle" comment is wrong; presses are change-gated.
- **Deye charges to 100% then drifts down under "Hold charging"**: `derive_control_state()` maps target == SoC to `hold_charge`, writing reserve to every slot SOC; the execute reserve hold needs `inv_target_soc_percent < 100.0`, so nothing holds at 100% (GH#6016, open).
- `totalPower` (`load_power`) can read 0–100 W in Selling First while `dailyUsed` counts (GH#5193, open).
- Sunsynk and Deye configure through discovery; `sunsynk_automatic`/`deye_automatic` opt out (PR #6661, PR #6900). `battery_rate_max()` derives watts from BMS current (280 A → 14.3 kW on an 8 kW unit) and `inverter_limit_charge`/`_discharge` are never set: set them in apps.yaml (GH#5238, open).
- Grid is the CT `limiterTotalPower`, `pac` the fallback when that is missing or 0 (`pac` overstates export by house load; PR #6072). Battery + = discharge. A repeating SoC is the 15-minute poll.
- Test trap: `DeyeAPI.run()` POSTs `config_tou` as well as `dynamic_control`; filter a `_post` stub on `endpoint_key`.
- Tests: `./run_all --test sunsynk_control --test deye_control`

### Grid sign / arrow direction

- `grid_power_invert` sits in the shared `base.args`, not per inverter type, so one integration's True (Teslemetry binds True) can invert another's arrows. Discovery sets `*_invert` per slot; DEYE writes explicit False. Check the dump's list slot by slot.

### Enphase (`enphase.py`)

- The Enlighten endpoints are unofficial. MFA accounts cannot log in; export control needs discharge-to-grid schedules; writes need a double-submit CSRF token or return 403; using the Enphase app concurrently can trip session limits.

### myenergi (`myenergi.py`)

- `myenergi_automatic_zappi` gates the Zappi half of automatic config; off, Zappis are monitor-only and `charger_control_active` is never set.
- A dead or removed Zappi took car 0: `update_device_liveness()` now carries an offline device 8 h (PR #6120, 2026-11-11). Entities are never removed (upsert only), so a switch a gate stops publishing stays frozen until HA restarts. `set_arg` values survive a component-only restart, so auto-wired `car_charging_*` args persist until the process restarts.
- Tests: `./run_all --test myenergi`

### Wallbox (`wallbox.py`)

- Sign-in works with `User-Agent: Predbat`; capture with `wallbox.py --username <email> --raw`. `GET v3/chargers/<id>/ocpp-configuration` returns the charge-point password: redact `--get` output.
- An OCPP-run charger (Octopus IOG) reports `operation_mode: "ocpp"` and sits in 209 Locked; unlock does nothing and pause/resume 403/409 even for a super-admin, so a 403 proves nothing about rights. `held_by_ocpp()` keeps control off it.
- `locked` is 1/0, `state_of_charge` always null; charger N is car N via append-only `car_order`. Status ids: 209 no car, 210 plugged in, 164/181 plugged in or full, 161 blips, 182 paused. 0 means off Wallbox's cloud, not unplugged. Records drop only on `EMPTY_STATUS_IDS`.
- Force hold over OCPP: Octopus SUSPEND does not stop it, so OCPP off, then pause once a read shows OCPP off; hand back with OCPP on and wait for `connectionStatus` 4 (~2.5 min), never resume. Status lags minutes (trust `last_sync`). Recover a killed `--force-hold` with `wallbox.py --ocpp on`.

### Hypervolt (`hypervolt.py`)

- V3 `get.session` pushes carry no `session` key and `watt_hours` drops to 0 when charging stops (fw 4009); `apply_session` resets session energy when it falls. After a restart mid-session it publishes `unavailable`, not 0, until a reading arrives (GH#6285).

### Charger control (`car_charger_control.py`, shared mixin)

- **A release that does not write still forgets the charger**: `charger_control_release_held()` forgets unconditionally after `release_one()`. To say "not yet", `raise ChargerControlDeferred`. myenergi's `charger_control_release()` clears all `control_saved_modes` after `super()`, losing a deferred charger's mode. (PR #6198 review)
- `charger_control_loaded` means nothing without storage (Hypervolt passes none). A device dropped from the account keeps its `charger_control_state` key: release walks only `charger_control_chargers()`. (PR #6276 review)
- With `<component>_control: true`, `charger_control_dispatch_active()` follows raw `octopus_intelligent_slot`, while planning reads `octopus_intelligent_planned_slot` (`car_planned_slot_entity()`), so a raw dispatch beats a filtered plan (GH#5807, open).
- `is_charger` comes only from Predbat's Octopus/Kraken components, which re-point `octopus_intelligent_slot` regardless of apps.yaml; elsewhere `_control: true` drives anyway, and `is_charger: false` skips `plan_car_charging()`, by design (GH#5848). First ask which sensor `octopus_intelligent_slot` names.
- Tests: `./run_all --test car_charger_control`

### Discovery catalogue (coordinator.py)

- Containers are type-checked, not coerced (`CONTAINER_SPEC`); boolean-style facts go in `flags`. Symptom `Coordinator: <component> <container>.<key> value does not fit the container's type - dropped`; an emptied container vanishes silently (GH#5849).
- A green contract test does not prove a constant binding is in `entities`: `assert_record_agrees()` falls back to `ratings`. Put a fixed stand-in in `entities` as `{"value": <n>, "access": "r"}`, as SolaX does (PR #6339).
- A record must describe the bindings actually made: a conditional `set_arg` needs the same condition in `build_discovery()`, and nothing fails on drift (Kraken's `export_rates_available` is the pattern).
- **"My inverter records vanished from the slots"**: `build_bindings()` groups records sharing a serial and ranks by `COMPOSITION_RANK` (ems 2, gateway 1, direct 0), so direct records behind an EMS/Gateway go on standby; `bindings["standby"]` names who drives each.
- `inverter_hybrid` is written by `Coordinator.apply_hybrid()`, scheduled off-loop, so a test reading the switch straight after `run_async(...)` sees the old value; assert on `hybrid_decision()`. `inv.model` off a Gateway hub can be a scanner label (`GivEnergy <dongle serial>`, `Solis Hybrid`) rather than a model class, so `givenergy_model_is_hybrid()` must tolerate that. An unknown verdict does not undo one already written: `apply_hybrid()` writes only a bool and its memory of the last bool starts empty each process, so a site an earlier bug flipped stays flipped until a record gives a bool or the user sets `inverter_hybrid_override`. (PR #6515)

### Hanchu Cloud (`hanchu.py`, `hanchu_const.py`)

- Largely unverified on hardware; GH#5664–#5668 come from one live-hardware reporter, so search them first. HC-HY-SL-*-G2 is missing from `HANCHU_MODELS` and takes the fallback.
- **"Won't write over 5000 W on a 10 kW unit"**: the planner's limits come from override, `HANCHU_MODELS`, then `ranges_for()`; the `CHG_PWR_LMT`/`DSCHG_PWR_LMT` write clamp is the cloud menu range or highest value seen held, with no apps.yaml override (GH#6044, open).
- `CHG_PWR_LMT` limits grid charging only, so no freeze export. Floors: `CHG_BAT_SOC_LMT` ≥ 50, `DTU_AC_CHG_SOC_LMT` ≥ 20, `DSCHG_BAT_SOC_LMT` ≤ 45; a 10% hold target stops at 21%, deliberately (GH#6133).
- One batched `iotSet` per change; overlapping writes fail with 300004. Presses are debounced (`hanchu_write_debounce`, 10 s; `hanchu_min_write_interval` 60 s), so expect two `iotSet`s a minute apart at a window start (GH#6190, open).
- Read-only is checked where a write is queued (`_reconcile_control()`), not in `_debounced_write()` → `apply_schedule()`, so a write armed before read-only can still fire (PR #6216 review).

### Growatt Cloud OpenAPI (`growatt.py`, `growatt_const.py`)

- Run `python3 growatt.py --config <apps.yaml> [--serial <sn>]` for a snapshot instead of guessing; `--write-test` near UTC midnight is `INCONCLUSIVE` by design. Slots never cross UTC midnight; an unused slot reads `00:00-00:00` (`GROWATT_UNUSED_SLOT`); `etoUserToday` feeds `load_today`; stale telemetry is silent.
- **"Exports only cover the house load"**: the export limit opens only when `exportLimitEnabled` is 0, and a slot export lets only surplus out, so exports are the timed `dischargeCommand`, renewed every few minutes (PR #6312); it outlives `enable_control` 0 (stop: `selfConsumptionCommand`). `getDeviceData` allows 1 request/min, so a parallel script gets 105.

### Gateway MQTT (`gateway.py`)

- Acks: `_subscribe_acks()` on `predbat/devices/<id>/ack/+`; with acks seen an identical command goes once per 30 s plus one re-send. Ids are `PBAT<n>`.
- Hub offline with broker refusal 134 after a pod restart (expired cached JWT); fixed in PR #6446 (2026-12-06).
- Empty-serial slots with battery telemetry are still bound, giving `select.predbat_gateway__...` entities and `dongle_serial required` rejects (GH#5227, open).
- A status with no inverters returns before `_inject_entities()` (unless `gateway_inverter_serial` is set), so EV sensors freeze though EV control still works. Probe trap: `battery.ByteSize() > 0` hides data-less slots from `automatic_config()`.
- Slot windows stage in `_staged` and commit via `schedule_write`; `not written to the Hub` is `_commit_failed()`. A disabled EMS slot still publishes its window. EV planning needs `_connected` plus an active OCPP state, so `Available` after a stop leaves later windows unplanned; EV control is car 1 only.
- Only a status with a readable slot stamps health, so an all-slots-unread hub can restart a SaaS pod about every 8 h. In display mode `/config` bypasses `_publish_raw()` on purpose; test fakes of it must return True.
- The export target reaches the hub only via `on_plan_executed`, clamped to `max(target, reserve, best_soc_min)`, so "battery below minimum after an export" is firmware per-slot floors (PR #5997).
- `set_read_only`: the hub publish is held while `inverter_needs_reset_force == "set_read_only"` (one 15 s cycle, PR #6187); an Axle-forced read-only (live attribute, not `get_arg`) is never sent (GH#6175).
- Tests: `./run_all --test gateway`

### Octopus (`octopus.py`, `fetch.py`)

- **"A cheap slot Octopus never offered"** — compare `rate_import_base` with `rate_import_no_io` at that minute: cheap in both = the integration's rate sensor; cheap only after `no_io` = `rate_add_io_slots()`. Neither proves what was billed (only Octopus's half-hourly view does), and `io_adjusted` cannot tell them apart. (GH#5012, GH#5663)
- **Slot cancellation: the verdict is `car_charging_now`** — with `octopus_intelligent_dynamic`, `dynamic_load_car_check()` cancels a dispatch the car is not seen charging in and re-prices it outside 23:30–05:30. Any car `charging` counts for every car; `eco`/`boost` never do, and `car_charging_energy` never feeds the verdict (since PR #6801 it can only confirm a half hour). With no `car_charging_now` the load fallback (only under `car_energy_reported_load`) needs `dynamic_load_classify()` "low": load under both 0.9 × `battery_rate_max_discharge` and 0.85 × `car_charging_threshold` (kWh/minute; `0.1` is 6 kW), and a configured live load agreeing — so a real dispatch is cancelled. (GH#5335, GH#6273, GH#5706 open)
- **Short dispatches** — confirming needs a reading `DYNAMIC_LOAD_CAR_CONFIRM_MINUTES` (2) into the half hour, so one covering only minutes 0–1 confirms neither way; under `OCTOPUS_SLOT_MIN_MINUTES` (5) it is cheap only once confirmed. A load-path cancel verdict needs a whole `PREDICT_STEP` inside the dispatch, so a short one cannot reach one at all and the battery charges through it at day rate. Since PR #6368 a charge seen to start confirms at once. (#6354, GH#5914 open)
- **`... dispatch was withdrawn before the car charged in it ...` for a dispatch that ran** — it started and ended between plan cycles. `octopus_charging_unlisted()` counts only `SMART_CONTROL_IN_PROGRESS` from the Octopus component's own dispatch sensor, never an Ohme slot. `... preferring battery charge in the run to ...` prints for any uncancelled dispatch: use `car_charging_now` history. (GH#6110, open)
- **Dispatch while away** — `dispatch_billed_off_peak()` prices a future dispatch cheap only when `location` is blank or `AT_HOME`, a completed one whatever its label. `load_octopus_slots()` makes no car slot for a future non-`AT_HOME` dispatch, so the not-charging cancel never runs. Billing evidence conflicts (#4946 vs #6280): use the supplier's half-hourly data, not History. (GH#6280)
- **Cheap rate outliving a withdrawn dispatch, or gone too early** — completed dispatches leave the feed and applied rates are not persisted (GH#5413), hence `octopus_held_*`, `octopus_dispatch_tail()` and `octopus_strip_withdrawn_feed_rates()`. `trim_started_dispatch()` re-prices a running dispatch's tail as a short one (GH#5702, open); if the car charged, `dynamic_load_car_strip_from()` keeps the rate to the half hour's end. Rule out, in order: held record, `rate_import_no_io`, poll-trim tail. Release needs `octopus_intelligent_dynamic` plus a definite not-charging read and logs nothing when gated out, so no `car_charging_now` means blocked and a load misread latches `seen charged`; a stripped minute resets to `rate_max_base`, so a cheap window can read peak for a few cycles. Keying trap: `dynamic_load_car_confirmed_periods` keys on the half hour's **end**, `octopus_slots_held`/`_charged` on its **start**. (GH#6253, GH#5884, GH#5962)
- **A provisional cheap window that reverts** — everything that distrusts a provisional discount keys on `octopus_slots` (`octopus_intelligent_trust_slots`, `octopus_strip_withdrawn_feed_rates()`, `build_car_cancel_table()`). With no `octopus_intelligent_slot` sensor a feed-only discount is trusted and no setting changes that. (GH#6416)
- **Per-cycle order** — `fetch_sensor_data_cars()` (builds `octopus_slots`, runs `octopus_held_dispatches()`) → `dynamic_load_car_check()` → `octopus_held_update()` → `rate_add_io_slots()`, which rounds out to whole half hours. Tariff-billed sources are listed twice (`OCTOPUS_MANUAL_DISPATCH_SOURCES`, and literals in `load_octopus_slots()`): change both. (PR #6051)
- **IOG cap** — `has_six_hour_cap()` matches `IOG-SMB` via `octopus_import_tariff_code()` (Direct, else the `metric_octopus_import` entity's `tariff`). Per account, midday-to-midday, earliest-first; counts minutes a car charged (`predbat.octopus_cap_used`). Over-cap minutes bill `rate_max_base` via `over_cap_premium()`, not in `cost_today_import`; `car_outside_clamp_energy()` is the meter view for a charger outside the CT clamp. In the cap logs `octopus_slot_max` is in 30-minute slots (12 for `IOG-SMB`), day indices re-index at midnight (day 0 becomes -1: shift the index, never match the label), `Intelligent slot minutes for day N: X of Y max` excludes idle minutes, and a finished zero-kWh dispatch counts nothing. (GH#6023, GH#6252)
- **API** — requests use `api.oegb-kraken.energy` but **saving sessions stay on `api.backend.octopus.energy`** (400 on the new one); both live with no redirect, so a bare curl proves nothing (GH#5786). Polls: tariffs 30 min, events/devices 10 min, dispatches 2 min. A 200 carrying `errors` is data (`null` = part failed). `/api/ping` 500 while rates keep arriving means `is_alive()` went False after the token mint was refused for `OCTOPUS_MINT_UNHEALTHY_AFTER_SECONDS` (1 h); status reads `sign-in rate limited by Octopus for Nh, retrying automatically` (or `blocked`). (GH#6029)
- An entity-sourced overlay prices only `completed_dispatches`/`planned_dispatches`; `started_dispatches` only render. A dump holds Predbat's parsed slots, not the entity's list. (GH#5773)
- An ended export/gas tariff kept its `metric_octopus_*` arg and stale rates until restart — fixed in PR #6804 (19 Dec 2026). (GH#6493)
- **`octopus_automatic: true` rebinds by `set_arg` whatever apps.yaml says** (the file is never edited, so it shows stale values): `metric_octopus_<tariff>`, standing charge, session entities, `octopus_intelligent_slot`, `octopus_intelligent_smart_control`, `num_cars` (raised only); `octopus_ready_time`/`octopus_charge_limit` only when no other `car_slot_owner`.
- **Charger or car?** — `intelligent_device_is_charger()` tries `is_charger`, `device_type`, then size attributes, but Octopus says `ELECTRIC_VEHICLES` for every SmartFlex device, so only `is_charger` makes it right; `charger_control_dispatch_is_charger()` reads `is_charger` alone. Change both together. Octopus-enrolled chargers are already polled: a `SmartFlexChargePoint` is flagged `is_charger`, wired to a car slot and its `currentState` republished every 2 minutes. (#6429, #6371)
- **One charger, several cars: every dispatch goes to car 0** — `fetch_sensor_data_cars()` pairs slot lists with cars by index, so `load_octopus_slots()` trims against car 0 (visible with `octopus_intelligent_consider_full`). (GH#6430, open)
- Community `ha-octopus-charge`'s live-power sensor holds its last non-zero reading after the cloud drops and reads 0 for up to a minute after a start — a poor `car_charging_now`. (Third-party, PR #6403 review)
- **Session entities ship disabled** — `events` (free), `joined_events`/`available_events` (saving) (GH#5370). Free electricity comes only from `customerFlexibilityCampaignEvents` (no fallback, GH#5614); `falling back to legacy query` = no saving events there. That feed has no `eventType`, so `async_get_saving_event_types()` looks the code up in the legacy feed; a miss prices it as a Power Down (PR #6472). A moved Happy Hour stays joined (GH#5778, open).
- **Power Down/Up pricing** — a joined Power Down adds the reward (`octopoints_per_penny`) to import, and to export only when `rate_export_max > 0`; Power Up (`TURN_UP`) subtracts it; a joined Happy Hour is a free import slot. The planner optimises at the full rate; PR #6802 adds a baseline (`predbat.octopus_event_baseline`), used in planning only with `octopus_event_baseline` on (default off). (GH#2090, GH#6151)
- A free session only overrides the import rate (`load_free_slot()`, `min(0p, base)`, tag `saving`); nothing caps session import (declined, GH#6296). `rate_*_saving_minutes` is exactly what the loaders tagged `saving`, frozen before `rates_*_override`; Compare rebuilds it separately. (GH#5180)
- "Session never detected": check the user's `octopus_saving_session`/`octopus_free_session` regexes first. Templates have no parity check — `grep -L octopus_free_session templates/*.yaml`; huawei, sofar_inverter, victron and teslemetry_local ship neither. (GH#5912)
- **Day/night products** — `async_get_day_night_rates()` votes the off-peak window from TOU labels on the meter's clock and prices via `_get_rate_for_time(..., now=...)`, which ignores future `valid_from` rows: an announced change waits for its date and `rate_replicate()` hides the gap. Never swap pytz `localize()` for `replace(tzinfo=...)`. **Their `standard-unit-rates/` answers 200-empty, or a 400 `This tariff has day and night rates, not standard.`** (Octopus vs EDF), and the URL path in `download_octopus_rates_func()` has no day/night fallback (PR #6479 unmerged on 2026-12-19); direct checks the rate link types first. (GH#4921, #2724, GH#5786)
- In `fetch_octopus_rates()` the last write wins, so after a switch a stale next-day event shadows today (GH#5503); dumps lack rate events, so use the `min/max/average` log lines.
- **Octopus `results` arrive newest first**, so `minute_data()` output steps back a block at a time; insertion-order tests (`next(iter(data))`) break silently, so use `min`/`max`. Ascending fixtures cannot reproduce it. (PR #6391)
- `filter_payment_method()` picks DIRECT_DEBIT and must keep null-method rows (GH#5144). `self.mpan` is the import MPAN only; meters use `self.tariffs[direction]["mpan"]`.
- Tests: `./run_all -k octopus_`, `./run_all -k saving_session`

### Kraken / EDF (`kraken.py`)

- EDF answers a day/night tariff on `standard-unit-rates/` with HTTP 400 (Octopus: 200 empty); `KRAKEN_REST_RATES_UNAVAILABLE_STATUSES` (400/404/410) trigger the GraphQL `applicableRates` fallback, standing charges only on 404/410. (GH#5166)
- `_fetch_rates_rest()` returns `(None, None)` on a network error, so `err is None` is not success. `async_graphql_query()` counts its own failures.
- REST rate windows start at local midnight, the GraphQL fallback at UTC midnight; check both edges on "rate missing at the window edge". REST rows are newest-first, so the 3-page cap drops the oldest. Standing charges: the payment method in force, the row covering now, compared with `datetime.now(timezone.utc)`.
- SmartFlex dispatches publish as `octopus_intelligent_slot`, so the Octopus dispatch rules apply (GH#5521); `intelligent_dispatch_billing` `auto` on eon makes every in-force half hour off-peak.
- Auth: `oauth_failed` latches on credential rejection until re-init; a WAF block backs off. E.ON rejects email/password mints with HTTP 400 (since ~16 Oct 2026): use `kraken_auth_method: api_key`.
- EDF Flextras: `ui/hours` (token, no Bearer prefix), every 30 min, UK wall-clock despite the UTC label, only `SELECTED` counts. Replay: `python3 kraken.py --flextras`.
- VAT: `applicableRates.value` is assumed exc-VAT (unchecked against a bill) and scaled by `standingCharge / preVatStandingCharge`; GB domestic electricity is zero-rated 1 Oct 2026 – 31 Mar 2027.
- Tests: `./run_all --test kraken`

### OAuth refresh (`oauth_mixin.py`)

- **`OAuth token refreshed` then more 401s** — the refresh service returns its stored token while unexpired; three same-token answers latch a healable `oauth_failed` (`oauth_failed_reason = "same_token"`), `needs_reauth` is permanent. `_do_refresh`'s SUPABASE/instance-id skip paths also count as same-token answers. `refresh_hook_kwargs()` passes `force` only to hooks that accept it. (GH#6284)
- **`Warn: Skipping <name> interface, missing required configuration: <key>` on a token-hash-only OAuth install** — `Components.initialize()` checks `"required": True` before `required_or`/`credentials_or`; gate with those instead (PR #6477 is the reference).

### Axle (`axle.py`)

- An export event boosts import as well as export, by design (PR #4520); `axle_pence_per_kwh` scales both.
- `load_axle_slot()` bounds only the event end, so a closed event writes keys at negative minutes; they are inert and do not explain GH#5036's phantom recurring Axle window (open), where they were found.
- Boosts run before `apply_rate_overrides()`, so a full-horizon `rates_export_override` rewrites event minutes as `user` (put the schedule in `rates_export` instead). `rate_*_replicated` `user` through the window = boost clobbered; no `saving` marks = it never ran. Saving, free and Axle sessions share the `saving` tag. (GH#6171)
- Tests: `./run_all --test axle`

### History fetch / memory (`ha.py`)

- History comes in `HISTORY_CHUNK_DAYS` (3, a constant; `chunk_days:` is silently ignored) chunks, enough REST calls to trip the startup API-error counter (see *Startup*). HA answers a bounded old window with `[]`: a short read cached as complete was fixed in PR #6463 (6 Dec; log `... came back empty for ... fetching the window in one request`). (GH#6240)
- An empty read is cached (`history_checked`) and rechecked every 30 minutes; a failed read caches nothing; an untracked read is uncached unless opted in with `allow_empty_cache()`. The db path is used only under `db_enable` + `db_primary`.
- **`get_history_wrapper(entity, days=N)` is a cache check, not a window** — a hit (`history_entities[entity] >= days`) returns every cached day; only a miss is bounded. A tracked read joins the 2-minute refresh for good at the largest `days` asked, so pass `tracked=False` for a one-off. (GH#6263)
- **An empty history read does not prove the recorder excluded the entity** — a missing/renamed entity, a new one, a window past HA's horizon, or `db_primary` all look the same; check current state and a short recent read. (GH#6288)
- `EntityHistory` attributes are `(keys, values)` pairs (`attribute_exceptions`), not dicts: use `dict(zip(*pair))` as `to_records()` does. (PR #6390)
- The largest memory peak is ML load-predictor training, not the plan.
- Tests: `./run_all --test history_chunking`

### Minute data (`utils.py`)

- `minute_data()`'s gap-fill writes `newest_state` beyond the data, which for `backwards=False` is the earliest sample's value, so deltas after the fill show a phantom step. Convert deltas per sensor before summing.
- **Reading per-minute deltas from a forward cumulative series** (`load_forecast`, an `iboost_forecast` sensor; `backwards=False, smoothing=True`) — the smoothing branch never writes `mdata[minutes_to]`; the final sample's value arrives from the tail fill, so a delta at `last_sample_minute - 1` is genuine and a tail guard written `offset + 1 >= last_minute` discards real energy. At the head there are no keys below the first sample, so the same lookup returns `first_value - 0` — the whole cumulative total — and that guard is essential, not symmetric with the tail one. `first_minute`/`last_minute` must be tracked from the *raw* timestamps: one junk-valued trailing point otherwise extends the extent past the usable data. `get_from_incrementing(..., backwards=False)` wraps only negative indices; the extent guards belong to the caller. (PR #4756, read on main 2026-12-25)
- **With `to_key=None`, `minute_data(..., backwards=True)` fills every minute of the window**, so only-`unavailable` history, or one record older than the window, gives an all-zero dict, not `{}`: a 0 can mean "no sample". (PR #6203 review)
- `get_from_incrementing()` wraps a negative index by 24×60, so a key below 0 reads another day's value; guard `minute - minutes_now`. `fetch.py`, `load_ml_component.py` and `predheat.py` each carry it. (GH#5760)
- **A catch-up jump is dropped only when samples are close** — `MAX_INCREMENT` (1.2 kWh/min) zeroes a faster rise, so +50 kWh between adjacent samples counts 0, but across a seven-hour gap is smeared in (load reads low). (GH#6258)
- **A 0 on a cumulative counter is counted as a reset** — `clean_incrementing_reverse()` restarts from any reading `<= 0`, so when the counter returns to its value the whole rise is counted again as new energy (unless it trips `MAX_INCREMENT`). A sensor should publish `unavailable`, not 0, when it has no reading (Hypervolt, GH#6285).
- Since PR #6649 (8 Dec) a `clean_increment` series spreads each rise back to the last change, so held republishes match a changes-only history; `spread_held=False` opts out where each record is a measurement (`fill_load_from_history()`).
- Test trap: a `minute_data(backwards=True, smoothing=True, clean_increment=True)` fixture whose records are not oldest-first makes `minutes_to` negative, so the reset branch's `while minute < minutes_to` padding runs zero times and the test passes without exercising the code it is about. Derive the previous sample's time from the reset, not from a hard-coded date. (PR #6519 review)
- Tests: `./run_all --test minute_data`

### Battery capacity estimation (`inverter.py` `find_battery_size()`)

- It applies `battery_loss × inverter_loss` to every sample, right only for an AC-side `battery_power`; DC-side it under-reads ~4%. Suspected, unverified: GivTCP's is DC-side. (GH#5831, open)
- **A huge invented battery and an OOM** — `minute_data()` padding opens a charge at a padded minute, and with `soc_max` unset the plausibility band had no ceiling, so one sample (15,567 kWh seen) was adopted and `optimise_charge_limit()` walked to it. An estimate above `BATTERY_SIZE_ESTIMATE_MAX_KWH` is now rejected and the optimiser's levels capped (PR #6864, 2026-12-20); older logs showing this are that bug. (GH#6454)
- The 0.65–1.20 band anchors on `nominal_capacity`, re-read from `soc_max` every cycle, so a wrong integration-bound capacity rejects every charge (`capacity_too_high`) for good. Sunsynk binds `soc_max_fallback`; DEYE still binds `soc_max`.
- **An All-in-One planned at its gross capacity (~16.8 kWh rather than 13.5 usable)** — `soc_max` is the design figure by design and the usable derate belongs in `battery_scaling`. GivTCP reports no depth of discharge anywhere in a `/readData` dump, so its `battery_dod_soh` is SoH × `givtcp_battery_dod`, else SoH × the DoD the model implies, else SoH × 1.0; a hand-set `battery_scaling` is not a user-wins key under discovery, so use `givtcp_battery_dod: 0.85`. GE Cloud reads `depth_of_discharge` from the device info and gets the AIO right without input, so the same site can be sized differently by source. Fixed for GivTCP in PR #6526 (2026-12-05). (GH#6520)
- `sensor.<prefix>_soc_max_calculated` is the 7-day trimmed mean only with a measured day, else the nominal (or `unknown`). The 80–100%-of-nominal clamp means `battery_scaling_auto` tracks only degradation.
- **`rejected samples {'soc_change_too_small': N}` and nothing accepted = inverted `battery_power`** — set `battery_power_invert` (works on recorded history; retries hourly). Newer builds warn `battery_power probably has the wrong sign`. `test_find_battery_size_inverted_power` only prints, so it cannot fail. (#6375)
- Tests: `./run_all --test find_battery_size`

### SoC sources (`inverter.py` `soc_percent`/`soc_kw` args)

- `soc_percent` wins everywhere; `soc_kw` is a fallback only when it is absent, so with both set the kWh sensor is inert. Neither configured gives a silent SoC of 0.0.
- `soc_kw` has an `APPS_SCHEMA` entry and `soc_percent` none; neither is a CONFIG_ITEM, so a compare `config:` block cannot override either. SIGCLOUD `automatic_config()` rebinds `soc_kw` with plain `set_arg`.

### Balancer (`utils.py` `balance_inverters()`)

- "Balancing holds the wrong battery" — check `build_inverter_snapshot()` first: units cross there and `balance_inverters()` trusts the key names it is fed. (GH#5835)
- `reserve_percent_current` = live percent, `reserve_current` = kWh, `reserve_percent` = planning floor. `adjust_reserve()` does not refresh `_current` (only `refresh_config()` does), so the snapshot can lag a cycle. Test trap: the execute fixture stores a percent in `reserve_current`.
- A peer claiming "charge" zeroes every measured discharger; holds are latched while the fleet discharges, and `sensor.<prefix>_balance_inverters` publishes each hold's reason. (PR #6194)

### Charge/discharge rate grid (`battery_rate_grid.py`, `battery_curve.py`, `inverter.py`)

- The plan's rate ceiling is a grid (101 SoC columns × temperature rows) from `rate_grid_curve()`/`rate_curves()`; a taper near ~93% is expected. Manual `battery_*_power_curve`/`battery_temperature_*_curve` form the base; `battery_rate_grid_auto` overlays learned cells once `BATTERY_RATE_GRID_MIN_CELLS` (20) over `BATTERY_RATE_GRID_MIN_DAYS` (3) days. Off, evidence is still gathered and saved.
- Evidence: runs ≥`BATTERY_RATE_GRID_RUN_MINUTES` (15) at full written rate, cut into 5-minute segments on noon-to-noon days (pin `now_utc` in tests), kept 365 days. The store carries no hardware identity, so after a battery/inverter swap the plan tapers to the old unit with no reset. (GH#6414, open)
- **"Battery temperature has no effect"** — `grid_temperature_index()` quantises, so compare grids, not forecasts. An exact 0 is "missing" (the grid's `zero_row`) but a real 0 on the manual-curve path; out-of-range readings clamp at `BATTERY_RATE_GRID_TEMP_MIN`/`_MAX`.
- **Finned discharge surface on the Curves page** — `get_curve_value()` defaults unset percentages to 1.0, so each percent a manual curve sets is a dip; give one entry per percent. (GH#6251)
- **All evidence at 20 °C, one `All` row** — `battery_temperature_history` unset or 0 (`BATTERY_RATE_GRID_UNKNOWN_TEMP`); set it and restart. (GH#6270)
- **Both grids empty (`source: default`), hundreds of "export-limited" minutes** — `grid_power` positive-on-import without `grid_power_invert` fails `find_rate_grid_samples()` both ways; `(no battery temperature)` is a red herring. (GH#6321)
- **`found 0 full-rate 5-minute segments` and no other warning** — can be inverted `battery_power`; newer builds warn `battery_power probably has the wrong sign`. (#6375)
- **A restart re-reads 28 days per direction** — `battery_rate_grid_last_success` is memory-only and the reads are untracked (PR #6307 unmerged; GH#6287, open). Likewise `Cannot gather battery discharge rate grid evidence, grid_power has no history ...` returns `None` and re-reads 28 days hourly; fix shape: return `{}` with `record_curve_scan_coverage(..., 0)`. (GH#6311, open)
- A grid value is a fraction of the rate the consumer asks against: export evidence is measured against `inverter_limit_export` (PR #6247), the per-inverter cap, not site `export_limit`.
- **`Cannot find battery charge rate grid (settings missing), charge_rate not set in apps.yaml`** — evidence only; nothing silences it. Adding rate entities hands them rate control (an idle helper at 0 sends `power: 0`), so on a service inverter use the manual power curves. (GH#6435, GH#6468)
- Learners read the whole fleet (`curve_fleet()`). A `0`/blank per-inverter entry is the site-total idiom: test with `counted_in_site_total()`, not truthiness. (GH#6226)
- `inverter_loss`/`battery_loss*` are global, `inverter_limit*` per inverter; power-dependent efficiency is not modelled. (GH#6224, open)
- `battery_temperature_*_curve` are apps.yaml-only (`validate_curve()`); `battery_*_power_curve` and `battery_rate_grid_*` are CONFIG_ITEMS. (GH#5630)
- Tests: `./run_all --test battery_rate_grid --test battery_rate_grid_scan --test battery_rate_grid_update --test battery_curve_keys`

### Inverter time string (`inverter.py`)

- `Warn: Inverter N unable to read inverter time string X` is a format gap in `Inverter.__init__`'s parse chain; read the string first. `unknown` is the unavailability path (GH#3599). A failed parse leaves `inverter_time` None, repeats each cycle and fires `auto_restart("Unable to read inverter time")`.
- Test trap: a stale-dated string parses, then trips `check_clock_skew` → `auto_restart`, which raises in the harness; probe with a near-`now_utc` string.
- On cloud/REST paths `check_clock_skew()` can measure data age, not skew. (GH#5562, open)

### Window times a day long (`execute.py` "avoid wrap")

- **`Inverter N Adjust idle time, charge 06:30:00-06:30:00`** — a day-long window written as equal times (no window) — fixed in PR #6298 (28 Nov). Any guard that shortens a window must keep the `max(0, skew_end − skew_start)` margin. Tests: `./run_all --test execute`.

### Sofar (`SF` MQTT, `SFMB` Modbus)

- **`SF` control is MQTT-only** — no target SoC, reserve or window, so `mimic_target_soc()` → `alt_charge_discharge_enable()` publishes `set/charge`/`set/discharge`/`set/auto` on `mqtt_topic` (default `Sofar2mqtt`) every cycle while below target. `SFMB` (`has_mqtt_api: False`) drives the `charge_start_service`/`discharge_start_service` automations. Neither writes a reserve. (GH#6375)
- On MQTT inverters "Wrote X successfully" is Predbat's own dummy entity, and `mqtt_message()` logs no result: ask for the broker side.
- **A night stalled at 0–40 W just under the inverter's reserve is a hold** — Predbat cannot lift that reserve (`Inverter does not support reserve - disabling reserve functions`); look for a load pulling SoC below it. (GH#6375)

### LuxPower (no code — `templates/luxpower.yaml` only)

- No code, `INVERTER_DEF` entry or component: template mapping only. The stock template targets LuxPython (`lux_*`); `lxp_*` entities come from the cloud integration (GH#5661).
- `adjust_battery_target()` floors every target-SoC write at the reserve, so 0% resets arrive at `set_reserve_min`, which LuxPower's per-register minimums can reject (GH#4831, open). Workaround: `set_reserve_min` at or above the device minimum.

### Huawei (no code — `templates/huawei.yaml` only)

- "Battery charges at the AC cap while solar exceeds it" is execution: `inverter_limit_charge_dc` is model-only and idle-cycle `reset_rates` rewrites the `charge_rate` entity to `battery_rate_max_charge`. The remedy was the inverter's own DC charging setting. (GH#5846)
- huawei_solar's "maximum charging power" is the battery's overall ceiling; the grid-only knob is "power of charge from grid".

### Anker SOLIX X1 (`templates/anker_x1.yaml` template family, no code)

- Custom type `AX1` over GE defaults with freeze unsupported; one HA script (`script.predbat_anker_x1_control`) writes a signed setpoint in VPP mode, so read its hold→auto conversion first.
- Integration afewyards/anker-x1-ha: power control needs ≥0.7.0; `grid_bought`/`grid_fed_in` are lifetime on firmware 1.0.19.16 but reset at midnight on 1.0.16.1.
- The X1 reports no house-load energy; `load_today` is a template balance of PV, battery and meter.

### Standalone / Docker (non-HA)

- Anything working under HA but not standalone: check the `ha.py` websocket and `userinterface.py` callback paths (GH#4601: a callback returning `None` instead of `True`).
- **Stopping a standalone container always ends in SIGKILL (exit 137)** — `apps/predbat` installs no SIGTERM handler or `atexit` hook, and `Hass.create_task`'s non-daemon threads would block exit anyway; the entrypoint lives in the packaging repos, so both halves must change together. (#6427, open)
- **`docker logs -f` goes quiet while `predbat.log` runs on** — `Hass.log()` flushes the file but stdout `print` is unflushed, so piped output block-buffers. Ask which log they read. (GH#6453)

### Holiday mode (`fetch.py`)

- Under `days_previous_auto` holiday mode lives entirely in `compute_load_forecast_history()`; the `days_previous = [1]` branch needs `days_previous_auto: False`. A slot without matching history falls back to `holiday_load_scaling` (0.7) (GH#4732).
- Load ML bypasses it: a non-empty ML forecast sets `load_forecast_only`. (GH#5523, open)
- Tests: `./run_all --test holiday_mode`

### Predheat (`predheat.py`)

- No control path: every outbound call is a read-only `return_response` service, and `plan.py` never sees a heat decision (GH#4848). `load_forecast: - predheat.heat_energy$external` feeds modelled heat as fixed load (GH#5483); in `gas` mode that is **gas** kWh read as electrical load — one fuel per run (GH#2099).
- Settings resolve only inside `predheat:` (GH#5002). `domain="predheat"` binds to the outer read only: the nested `get_arg("next_volume_temp", ...)` must keep no domain, or every cycle silently restarts from the current temperature. (PR #6038)
- Climate Scheduler (#6042) reads `climate_scheduler/get_schedule` and `get_settings` (keys exactly `"workdays"`, `"use_workday_integration"`; default Mon–Fri). HA's `workday/check_date` takes `check_date` (not `date`) and returns `{<entity id>: {"workday": bool}}`.
- Works in °C internally; °F entities are converted since PR #5958 (14 Nov). `hysteresis` (0.5 °C) is below target to turn on, `hysteresis_off` (0.1 °C) above to turn off. COP key `heating_cop` (`heat_cop` still read), default 0.9.
- Cost sensors are hard-coded `p`, ignoring `currency_symbols` (PR #6317, open). `heat_energy_hN`/`cost_hN` are today-so-far plus N hours, so they step down, not to zero, at midnight. (GH#6393, open)
- Traps: `run_simulation(save="best")` publishes HA entities, so a parameter sweep overwrites the sensors; Predheat reads `datetime.now(local_tz)`, so build history mocks against wall-clock time.

### Load ML (`load_ml_component.py`, `load_predictor.py`)

- `load_today` and `load_power` share `load_time` in `_fetch_load_data`. To catch a shifted power peak, advance the clock during the load read and supply varying watts; constant power hides the shift. The other channels and the later merge still read the live clock (GH#6238, PR #6837).
- The 2-hourly retrain is a 16–40 minute CPU spike (GH#3896, GH#5213). `threads` reaches only the C++ kernel; for BLAS idling see `OPENBLAS_THREAD_TIMEOUT` under *Run loop*.
- **Training is chaotic: "deterministic" is no evidence a rewrite is harmless.** Reproducibility is only `_initialize_weights()`'s `np.random.seed(42)` (so offline runs are identical unless redirected). Compare `np.ascontiguousarray(a).tobytes()` (plus dtype and shape) against a frozen copy; `np.allclose`'s default `rtol=1e-5` (as in `test_load_ml.py`) passes forecast-moving differences. Weights are float64, biases start float32. (PR #6405)
- **A forecast that moves ~0.01% across a restart is the float16 copy** — `release_training_state()` keeps `INFERENCE_DTYPE` weights between trainings (`Released training state until the next training, predicting from float16 weights`); `ml_model.npz` is the only full copy, guarded by size + mtime, so unsaved weight changes roll back silently (`has changed or gone since it was saved` is the other case). (PR #6407)
- `load_ml_enable`, `load_ml_source` and `load_ml_retrain_interval_hours` (default 2, clamped 1–48) are component args, not CONFIG_ITEMS. Past 48 h `is_valid()` returns `stale` and predictions go empty; it can also say "active" for a never-trained model (GH#5075; PR #5112 open).
- `PREDICT_HORIZON` is 48 h and plan load beyond it is exactly 0, as `load_forecast_only` skips the historical forecast (GH#5336, open).
- **The total jumps after a retrain** (GH#5561, open) — ML replaces the load forecast with no blend. A before/after pair is no A/B if `Training successful` falls between the two `Generated N predictions` lines; a step at an exact future time inside one forecast is a rate-feature boundary, not retrain variance (GH#6259).
- **ML load too low on charging nights: `car_subtraction()` does not conserve the car meter's energy** — it takes the largest smoothed car delta within ±2 steps that fits under the load, never reconciles the total, and otherwise removes `0.95 × load`. Fingerprint: ML "load so far today" a few kWh under the standard "car/iBoost excluded" figure, growing only while charging. `iboost_subtraction()` conserves and is the fix shape. (GH#6473, open)
- iBoost (PR #5829) and `load_exclude_energy` (PR #6801) reach ML through `iboost_subtraction()`; the car through `car_subtraction()` whenever `car_charging_hold` is on and the car series (`pad=False`) is non-empty, even if it covers only part of the window — nothing warns and the `car_charging_threshold` fallback is skipped. Saved rows are restored verbatim, so a prep change reaches only fresh minutes. (GH#6263, open)
- **A `pad=False` read keeps one day less than it asked for, and a 1-day `pad=False` read returns nothing** — `minute_data_load()` sets `age_days` from the *oldest record the read returned*, which always sits just inside the window, and `minute_data(..., days=0)` has a 0..0 minute window. On the fetch after a restart the load read is bounded by its own request, the car and iBoost reads are asked for exactly that day and come back empty, and an empty dict is not a failed read, so nothing warns. Tell: `Fetched N load data points, 0.0 days of history` with neither `Applying improved car charging subtraction` nor `Applying iBoost energy subtraction`; `minute_data_import_export()` uses `min(asked, age)` and does not show it. The "N days of history" there is the running `days_to_fetch`, not the load depth. (GH#6263; probe 2026-12-22: `days=0` → 1 key, `days=1` → 1441)
- **Spikes, deep flat sections, or a forecast stuck flat around a saving session / Axle event** — usually saved state: the old `rates` backfill (fixed by PR #6241, `pad=False`), unbounded rate features (`FEATURE_Z_LIMIT` ±5σ; `MODEL_VERSION` 11 discards older models), or dead ReLU units only a retrain clears. (#6147, #6208, #6259)
- Absent rate minutes reach the model as 0.0, not NaN (`_create_dataset` zero-fills), and `_merge_channel` rewrites only rows the recorder still holds, so old bad rows need the history npz deleted. (PR #6241)
- **A NaN is not a safe "missing" marker for a load step** — only `_chunk_energy_to_aligned()` drops a NaN chunk, so one in `energy_per_step` still reaches `_compute_daily_pattern()`'s plain `np.mean` (whose smoothing then spreads it to neighbouring slots) and `predict()`'s lookback, whose `.get(..., 0)` default covers an absent step but not a NaN one. Give the step a real value in `_fetch_load_data()`. (GH#1564, read on main 2026-12-25; the NaN output was inferred from the code, not run)
- **The forecast holds the long-run level through a cold snap** — by design: `predict()` blends toward a per-weekday pattern (`blend_floor = 0.5` at 48 h) and validation is teacher-forced. Check the temperature source has forward values (Open-Meteo's future arrive as negative keys). (GH#6157)
- Offline npz replay: `ml_history.npz` keys are 5-minute buckets (rebuild `{i*5: value}`); set `model_initialized` or `predict()` returns `{}`. Temperature keys are quoted ISO `+00:00`, rate keys `...+0000`. Match `pattern_mae`/`prev_energy`/`max_dow` with `Starting autoregressive`; without future channels the total still differs, so that gap is not a finding. (GH#6157)
- **Saved history drifts later with age (~9–10 min/day)** — the fetch reads the clock several times while the main thread can move `base.now_utc`, so keys land one step small; only the fetch window is rewritten. Check with a circular PV-weighted mean from `saved_utc`. (GH#6238, open)
- **`load_ml_stats` MAEs are training-only, and the 48 h "holdout" is not held out** — `_create_dataset()` keeps its validation window in the training set (and the time-decay weights make those hours the most likely drawn), so `val_mae` and `rollout_mae` fall with more epochs without the forecast improving; `docs/load-ml.md` calling that window "not used in training" is wrong, the predictor's own docstrings are right. `ml_validation_threshold` compares against 2.0 kWh per 5 minutes (~24 kW), so it cannot fire. A 2–3x-high forecast still reads 0.005–0.03; the only forecast-vs-actual figure is the unpublished `Today's load divergence N%` log line, and the in-day adjustment is off under ML (`apply_inday_adjustment`). (GH#6264, GH#6929; read on main 2026-12-24)
- **The invalid-model fallback does not engage mid-session** — `_get_predictions()` returns `{}` but `current_predictions` is still republished, and `fetch_ml_load_forecast()` checks only that `results` is non-empty, so the last good forecast is served under `fallback_<reason>` (PR #4216 open). (GH#6264)
- Tests: `./run_all --test ml_training_perf`

### Savings & metrics (`output.py`, `predbat.py`)

- `savings_total_predbat` accumulates the unadjusted `saving`, `savings_yesterday_predbat` publishes `saving_adjusted`; they can differ in sign (GH#3894).
- **`savings_total_pvbat` adds a battery level every day** — `savings_today_pvbat` is `saving_no_pvbat_adjusted`, i.e. `metric_no_pvbat_adjusted − cost_yesterday_adjusted`, and `cost_yesterday_adjusted` subtracts `battery_value_yesterday`, the *closing* value of the actual SoC. The no-PV/battery baseline runs at `soc_max = 0`, so nothing cancels that opening term: each day adds the real saving **plus** the day-end battery value. Fingerprint: the `Yesterday: No Battery/PV system cost predicted was £X (adjusted £X)` line repeats the same figure in both brackets, and `Y − Y' = S' − S` is that day's `actual_battery_value`. `savings_today_pvbat` also feeds the metrics card and the Prometheus gauge, so changing it moves those. (GH#6521, open; read on main 2026-12-25)
- **Every cumulative total reads 0 after a restart and stays there** — `update_savings_totals()` restores totals with `load_previous_value_from_ha()` (None in the warm-up after an abrupt HA restart or recorder outage); 0.0 is published and read back next cycle. The FAQ recorder example keeps only `savings_total_predbat`/`_pvbat`, so `_actual`, `_soc`, `cost_total_car` and `carbon_total` reset too. A manual reset must set `start_date` in the same edit. (GH#6487, GH#5450, open)
- **A new per-kWh planning price belongs in `compute_metric()`** — the kernel returns raw `cost`/`battery_cycle`, so a metric term needs no `KERNEL_PARITY_REVISION`/`PK_PARITY_REVISION` bump (a simulation change does). `import_kwh_battery` counts every grid import while a charge window is open. `sort_window_by_price_combined()` and the plan's "Import (w/loss)" add the same metric terms, so change them together. (GH#6207)

### Metrics dashboard (`predbat_metrics.py`, `web_metrics_dashboard.py`)

- "Card always shows 0": a gauge name that greps only to its `_gauge()` definition and `to_dict()` entry is dead. The `solcast_api_*` gauges have no set-site (GH#5638, open).
- **A card's money formatter must guard `NaN`/`Infinity`, and `savings_today_actual` is a cost** — the page is handed its data as an object literal (`var MD_DATA = <json>;`), so `json.dumps` emits bare `NaN`/`Infinity` and a `typeof v === 'number'` test passes them through to render `£NaN`; guard with `isFinite` and fall back to an em dash. `savings_today_actual` is `cost_yesterday` (green when negative), the opposite sign to `savings_today_pvbat`/`savings_today_predbat_adjusted` (baseline − cost, green when positive). (PR #6509)

### GivTCP REST (`givtcp.py`, `givtcp_rest.py`)

- `givtcp_rest` auto-configures the inverter, power, energy and discovery keys; `givtcp_automatic: False` opts out of all, `givtcp_rest_power_ignore` out of power/voltage (GH#4883). The GivEnergy templates rely on it since PR #6651.
- A mapping indented into the `givtcp_rest` list raises `TypeError: unsupported operand type(s) for +: 'dict' and 'str'` (no `InverterRestState` check); tell: no `discovered N inverter(s)` line (GH#5101).
- **Calibration** — while any inverter calibrates the plan is not executed (`in calibration mode, not executing plan`; full rates, target 100%, reserve 0; PR #5858). It keys only on the `battery_calibration` arg via `calibration_reported()` (`on`/`On`/`true`/`True` only); REST binds its own on/off sensor, so only a hand-built apps.yaml lacking the key never backs off. (GH#6330)
- GivTCP 3.6.13 renamed `..._battery_stack_1_bms_temperature` to `..._battery_stack_1_battery_temperature`; the old name reads 0, so Predbat plans every charge at the coldest curve rate. Docs fixed in PR #6203; `fetch_battery_temperature()` warns after a day of exact 0. (GH#6193)
- The force-export `discharge_target_soc` write is always `int(reserve_percent)`, a hardware backstop; first workaround: drop the key (GH#5132).
- Withholding an entity has two gates, publication and claim, which can disagree (PRs #5716/#5747); REST publishes its full surface regardless (GH#5178, open). `inverter_details()` returns `{}` on the Gateway/EMS shape, freezing `inverter_time` and faking a clock-skew alarm (GH#5334, open).
- Read-back tolerance is `write_tolerance_watts()/12` (charge) and `/25` (discharge) of the max rate (2600 W fallback); a larger miss never converges (#5324, #2882, #5386).
- **`didn't receive JSON response from REST GET <url>/readData` is not startup-only** — every 60 s poll's failed `read_data()` walks 20 s then 40 s retries before `unable to read REST data`, so a dead inverter logs it continuously; a never-answered URL gets one hourly `rediscover()` GET. "inverter N" is the 0-based `givtcp_rest` index. (GH#5950, GH#6313)
- **GivTCP 8899 hangs and its logs** — `log_inv_*`/`rest_log_inv_*` are GivTCP's: each accepted write is logged (`... was a success`), so `grep 'write .*\[INFO'` histograms what Predbat asked for; reads are not logged. `POST /setChargeSlot1` + `GET /runAll` every ~2 s is Predbat's bounded retry, not a runaway. A dump after the restart shows only the recovery; Predbat has no poll knob. (GH#6313)
- **An EMS behind `givtcp_rest` publishes no windows** — its `/readData` keys detail by the EMS serial, uses `Timeslots.EMS_*` slots, and `Grid_Power` is import-positive; `/setChargeTarget` raises `NotImplementedError` (send `chargeToPercent` on the slot write). Driven as one GEE inverter since PR #6614 (v10.1.0, `is_ems()`), so an older build showing this is that gap rather than config. (GH#6497)
- Tests: `./run_all --test inverter`

### Compare (`compare.py`)

- Hardware overrides need `battery_rate_max_export`, plus `override_inverter_limit_kw` for a bigger inverter (GH#4895). Negative "True cost" with zero import is the end battery credited at the import rate (GH#4881).
- All columns cover the run's `end_record` window, 24 h from the run (so a manual `compare_active` reaches into tomorrow); "Import/Export about double" is a pre-v8.48.0 build. `test_compare` stubs `run_scenario`, so nothing pins the window. (GH#2033, GH#3068)
- `include_manual_api=False`; a tariff's own rates replace live rates wholesale. An id with `/` is now slugged to a valid entity id, two ids that slug alike warn and skip rather than share one sensor and merge their history, and an entry removed from `compare_list` is pruned from `comparisons.yaml` (fixed in PR #5143, 2026-12-23). Stored keys are `valid_compare_list()`'s stripped ids, not raw `compare_list`. Test trap: `run_all()` snapshots every `COMPARE_RESTORED_*` name, so use the real `my_predbat` with stubs.
- **The compared cost excludes the standing charge** — the gate in `Prediction.run_prediction()` is `save in ["best","base","base10","best10","best90","test","yesterday","yesterday10"]`, and `"compare"` has never been in that list. Do not fix it by adding it: the same `save="compare"` call switches on `enable_save_stats` on the next line, which repopulates the `predict_*_best` series the Compare page renders each tariff's plan from, and the PV10 run passes no `save` at all, so `cost10` would still miss the charge. The exact place is one day's charge on the finished result in `Compare.run_single()` (`cost`, `cost10`, `metric`, `metric_real`), as the compared window crosses exactly one midnight. (GH#5452, open; read on main 2026-12-25)
- `config:` overrides only CONFIG_ITEMS (`Warn: Compare, config item X not found`; GH#5452, open) and never rebuilds the reserve floor (GH#2004).
- The chart reads each local day's first recorded `metric` of `predbat.compare_tariff_<id>`, so identical past bars are what was recorded (GH#5485). `7d avg` averages Cost, not True cost, over the previous 7 days (GH#2036).
- **Recorder trap: `include.entity_globs` or `include.domains` makes the recorder default-deny** for unmatched entities; `docs/faq.md` and `docs/compare.md` still use `entity_globs` (GH#5507, open; PR #6316 open). The FAQ example excludes the whole `predbat` domain, so every Predbat entity whose history is read must be named under `include.entities`: `load_energy_h0` (the load-history fill, on by default), `carbon_now`, `control_failures`/`control_failures_total` and `cost_today_import` are read but missing from it. Excluding Octopus/Kraken rate sensors is safe.
- **"The recorder test checks every entity Predbat reads history for" is bounded to literal-argument calls** — `test_faq_recorder_config` matches `get_history_wrapper(`/`get_history_with_now_attrs(` with a literal first argument and hand-lists only `.rates`/`.rates_export`. A read built from `entity_id = self.prefix + ".x"` (the load-history fill, the carbon fetch), a local alias (`read = self.load_previous_value_from_ha`, then `read(self.prefix + ".control_failures", attribute="events")`) or a suffix helper (`history_minute_data(".cost_today_import", days)`) is invisible, so a passing test does not prove the example complete. (PR #6316 review)
- Compare sensors hardcode `"p"` although Compare is not UK-only. Work inside `fetch_sensor_data()` runs once per tariff with that tariff's settings; gate it on `save` (#5320).
- Tests: `./run_all --test compare`

### Car charging (`plan.py`, `fetch.py`, `execute.py`)

- `car_charge_slot_kwh()` is raw slot kWh feeding the display while the prediction clamps: "car kWh shown, cost unmoved" is display vs model (GH#4888).
- With no `car_charging_soc` and no manual SoC, `car_soc` stays 0 against `car_charging_battery_size` (default 100 kWh), so the plan rebooks the full limit every cycle and pre-charges the house battery; `car_charging_rate` 0 suits a self-managed charger (GH#3762). Counter + plug sensor auto-track manual SoC (PR #5678; GH#4889).
- `update_car_charging_power()` sums every `car_charging_power` entity, so two templates on one charger double count (GH#4879).
- Car hold: the plan holds on `car_load_scale > 0 and not car_charging_from_battery and set_charge_window` with no live check, while execution needs an active slot with `kwh > 0` (GH#5146); the live hold is skipped only while that inverter exports (PR #5640).
- "Hold for car" only stops the battery feeding the car, never grid charging; nothing gates charging on EV SoC or price (GH#4572).
- `plan_car_charging()` runs before the battery plan, ranks by import price only (GH#5384, open) and feeds fixed load; deferrable appliances need a new search dimension (GH#6265). `car_charging_plan_time` caps only non-IOG cars (GH#3890). Charger index order is never joined across myenergi and Octopus (GH#5726, open).
- **Per-car settings**: a list splits across cars only when `car_list_families()` finds the `_1` sibling, else `is a list but is one setting for all cars - using the first entry`. `car_charging_plan_time`/`_plan_max_price` are shared (PR #6432 open). (GH#6428)
- **A per-car setting is ignored only on sites with `site_import_limit`** — `plan_car_charging()` is called from the fetch, from `Compare.recompute_car_charging()`, and from `recap_car_slots_for_site_import()` inside `calculate_plan()` (a fourth caller in `annual.py` sets its own per-car values first). The recap runs after the fetch and re-plans every car Predbat planned itself, so a change that reaches only the first two is silently undone wherever a site import limit is set. Its own tests start with the per-car window list empty, so the fallback to the shared `low_rates_tariff` hides the omission. Grep the function, never a count in a comment. (GH#5490, GH#6428; PR #6432 review)
- **Unplugged car reads "planned"** — `car_plugged_in_now()` is a membership test against `car_charging_planned_response`; a hand-written list replacing the default often includes `ev disconnected`/`fault` (GH#6178). A kWh counter in `car_charging_planned` never matches, silently (GH#6258).
- Cancelling a car slot for export (`car_charging_cancel_for_export`, off by default): each cancelled kWh pays a `metric_keep` penalty (`rate_max_base` × `CAR_CANCEL_PENALTY_MARGIN`, or the dearest cancellable slot's rate × margin once `car_charging_cancel_export_rate` is set), and a cancelled dispatch reverts to `rate_max_base` outside 23:30–05:30. Guest chargers are exempt (PR #6539).
- Car-cancel test trap: the car hold also protects an uncancellable slot, so a broken gate can look fine; test the gate directly (`test_gate_*` in `test_car_cancel.py`).
- Tests: `./run_all -k octopus_`, `./run_all -k car_`

### Excluded load (`fetch.py`, `web.py`)

- **Non-EV loads (heat pump, hot water) belong in `load_exclude_energy`** (PR #6801, 2026-12-19): a name → daily kWh sensor mapping removed from load history whatever `car_charging_hold`, in the standard forecast, Load ML and `load_last_period`. No history warns `load_exclude_energy is set (...) but no history could be loaded`; a sensor also in `car_charging_energy`/`iboost_energy_today` is removed once. (GH#6769)
- `car_charging_energy` is subtracted only under `car_charging_hold`, forced off when `car_energy_reported_load` is off. Other loads still listed there work, with an Info when the list exceeds `num_cars` and a named warning when a charger integration replaced the list (GH#5445).
- **A `car_charging_energy` series that stops advancing books the charge as house load, silently** — consumers difference the series, so a frozen tail is zero everywhere (Load kWh not Car kWh, `cost_total_car` 0.0, plan load doubled). `load_car_energy()` warns only when the summed series is empty, so a dead entry beside a live one is invisible; unsetting the key restores the threshold fallback. (GH#6258, open)
- The docs' "energy today" advice is guidance: a lifetime counter works, a sensor that dips mid-day does not. With a Utility Meter helper the counter, its live state and its recorded history can disagree, so never settle it from a screenshot. (GH#6258)

### Web, MCP and Chat (`web.py`, `web_mcp.py`, `chat.py`)

- **There are two web UIs and only one is rendered in Python** — the classic pages build their HTML in the web modules (the header icon is `get_battery_status_icon`), while the Modern UI is a React bundle that never reads `battery_html` (it appears only in a type declaration). A classic-only header element has no Modern UI counterpart and a fix to the Python renderer will not change what a Modern UI user sees: ask which page they were on before hunting for the bug. (PR #5131 review)
- **The Modern UI plan table renders a fixed `columnKeys` list**, with debug columns appended from their own flags, so a new plan-row field shows on the classic page and in the plan JSON and is silently absent in the new UI until the table and its row type name it — a report that the new UI does not show a new plan column is that design, not missing data. (PR #6350 review)
- **The Power Flow Refresh button cannot force a cloud poll** — the `/inverter_refresh` handler only clears `inverter_data_last_fetch`; the next `quick_inverter_data_update()` re-reads the inverter entities from Home Assistant and never calls a component, so it can only surface a value the component has already published. Best case one poll interval of freshness, and it cannot match the vendor's app, so "manual refresh does not work" on Fox/Solis/GE Cloud/Sigenergy is usually this rather than a fault. The Modern UI's own button (#6957) posts the same handler. For how stale a reading can be, see each integration's age gate. (GH#3743)
- **An Apps page cell comes back as plain text after an edit, not an entity link** — first load is server-side and links an entity id; every redraw after Edit/Apply/Cancel ends in `getDisplayValueEntity()`, which returns escaped text. The browser's `typeIsEntity` regex also lacks the server's `_`, so `input_number.*`/`binary_sensor.*` rows lose their state readout too and Edit opens a free-text box. Returning an anchor from `getDisplayValueEntity()` naively would navigate away and silently drop every unsaved `pendingChanges` (the Apps page has no unsaved-changes guard), so the durable shape is one shared renderer plus a guard. The web apps edit test asserts the current plain-text behaviour and moves with any fix. (GH#4008, read on main 2026-12-25; not reproduced in a browser)
- `html_plan_override` always answers success; `run_in_executor()` only logs an exception (GH#3078).
- **MCP auth** (PR #5992): public OAuth clients, `mcp_secret` as the all-scope legacy bearer, Storage-persisted JWT key, `mcp:read`/`write`/`control` scopes. A default or empty `mcp_secret` refuses to start (`Error: MCP: mcp_secret is not set...`), turning `predbat_components_healthy` off while planning continues. Defaults: off, binds `0.0.0.0`. (GH#5847)
- MCP: an unregistered method logs `MCP: Default route for <path> - 404 Not Found` without the method; CORS headers appear only on preflight and `/.well-known`, so a browser client's real response is blocked.
- **`401 Login required`** — `web_username` + `web_password` (PR #6104) gate non-GET requests and GETs under `WEB_AUTH_PROTECTED_PREFIXES`; data pages, read-only `/api/*`, `/charts`, `/entity` and `/` stay open. A new route is not gated automatically; one credential alone fails closed. (GH#6103)
- Still unescaped (GH#6353, open): `/entity`'s entity-map JSON in a `<script>` (copy the chart title's `.replace("<", "\\u003c")`) and `html_entity`'s `default_page` `href`; no CSP.
- Charts: `get_chart_series()` interpolates names unescaped (an apostrophe kills the chart) and writes `y: {value}`, so a Python `None` stops the whole script — emit `null` (GH#2804). The ApexCharts CDN is unpinned. A test showing only `<br><h2>Loading...</h2>` needs `.soc_kw_best` seeded in `dashboard_values` (PR #6485).
- **Power chart:** `pv` is the pre-clip forecast; clipping is only in `predict_clipped_best` (or `predbat.clip_exposure`, PR #6456) (GH#4112). Plan series start at now; `grid_power` and `grid_power_best` have opposite signs; `predict_iboost` is cumulative kWh. History lines ramp between change points under `prune_today(intermediate=False)` (GH#301).
- `set_state_wrapper()` entities (all of PredHeat's) never reach `dashboard_values` or the Entities view; read `results` with `get_state_wrapper()` (GH#2804).
- `web.annual_page`/`web.chat_page` are `LazyPage` proxies: attributes set on the proxy are invisible and `isinstance` fails; use `.get()` (PR #6384).
- Plan symbols differ by renderer: HTML marks ⚠/✎ only for keep `> 0`, the web card by membership, 0 included (#6037/#6039). XLoad kWh shows only under the Debug toggle (GH#6143).
- `p { white-space: nowrap }` in the shared header beats a container rule; override on the `<p>` itself (PR #6218). `body.dark-mode button` paints every button red with `!important`; WebKit clips fixed popups inside `.menu-bar` (PR #5585).
- "MCP/get_status reports X as null/0" is usually `get_ha_config()`, which knows only CONFIG_ITEMS (GH#5742).
- Chat `type: openai` with Gemini: parallel tool calls collapse onto slot 0 (`fragment.get("index", 0)`), giving `called a b c` then `Could not read the tool argument JSON` (GH#4904, open). `friendly()` says "OpenRouter" for every provider (GH#5074).
- **Chat token spend is tool-result replay**: results re-sent every round (`max_tool_rounds` 32) and, with `max_history: 0`, every turn; `get_config`/`get_apps_config` are large (GH#6351). No cached tokens: a non-zero `max_history` breaks the stable prefix; OpenRouter needs top-level `cache_control` plus `session_id` (PR #6425).
- Tests: `./run_all -k web_`, `./run_all --test web_mcp`, `./run_all --test web_chat`

### Plugins (`plugin_system.py`)

- "Plugin loaded but does nothing": `load_plugin()` takes the first name-sorted class ending `Plugin`, so the imported base `PredBatPlugin` can win (PR #4319 open). Nav entries come from `register_page()` (PRs #6556/#6570).

### Self-update (`github.py`, `download.py`)

- GitHub API calls are unauthenticated (60/hour/IP), so CGNAT/VPN users get 403s every cycle, visible only on stdout (GH#4886).
- Picking `main` or a branch and having the release reinstalled is `auto_update` comparing `THIS_VERSION`, not a bug.
- **"Update complete" means files were moved, not that new code runs** — `download_predbat_version()` sets `stop_thread` and returns after `predbat_update_move()`; the reload is the standalone wrapper's file-watcher; its startup line `Watching [<paths>] for changes` shows what is watched. The wrapper echoes only Info/Warn/Error lines, so `Update Predbat to version ...` never appears. The dropdown's release-name suffix defeats the same-version guard. (GH#6033, open)

### Cloud / divergence modelling (`fetch.py`, `plan.py`)

- **A sawtooth Power chart is expected** — `metric_load_divergence_enable` (8 h window; the docs say 4) and `metric_cloud_enable` raise alternate 5-minute steps and lower the next (GH#6010).

### Load forecast & scenario hedging (`fetch.py`, `plan.py`)

- Under `days_previous_auto` the forecast is `compute_load_forecast_history()`; `days_previous_weight` drives only the legacy path (GH#5198).
- The hedge is PV10's `load_scaling10`, blended by `pv_metric10_weight`/`pv_metric90_weight` (0.15 each); Load ML has no band.

### iBoost (`plan.py`)

- `iboost_smart` plans regardless of `iboost_solar`, with no PV input (GH#5454, open), over `forecast_hours` (48 h) against a per-24 h budget, so up to 2x the day budget can be planned (GH#5922, GH#5923). No plan path commands myenergi's `switch.<prefix>_boost`. Test trap: the smart tests use a flat rate.
- **The smart plan's duplicate-slot guard tests the wrong variable** — `plan_iboost_smart()` checks `if minute in used_slots` with a stale `minute`. With `iboost_smart_min_length > plan_interval_minutes` overlapping windows rebook the same minutes, so `kwh` hits `iboost_max_energy` with little coverage (GH#6309); once that far-end minute is booked every later candidate is refused, so an imminent slot vanishes (GH#3735). Live on main; fixes in open PRs #6336 and #4756.
- **Every slot is also gated on the export price**, so `iboost_gas_export` with export above gas empties the plan (GH#4473; PR #6306 open).
- **`iboost_solar_excess` plans clipping a real diverter would prevent** — the export-limit clip runs first and the excess diversion reads the pre-clip `diff`, so diverted energy comes out of export and the PV stays in `clipped_today` (flat test: 47.8 kWh clipped, 0 with plain `iboost_solar`). The kernel mirrors it, so a fix needs a parity bump. (GH#6310, open)
- Tests: `./run_all --test iboost_smart`

### Component auto-config gate (`components.py`)

- `Skipping <X> interface, missing required configuration` fires when any non-`shared_config` arg is set; `solar` warns on battery-only templates.
- `required_true_enabled()` honours `"default": True`; switching one off logs `Info: <name> interface disabled by <key>: false` (PR #6104).
- **"Did the user set this?" is two questions** — a keep-or-overwrite gate reads live `self.args`, but `set_arg_auto(..., overwrite=False)` judges from the `args_from_apps_yaml` snapshot taken before defaulting; they diverge once something writes the arg at runtime (PR #6495, GH#6475).
- **Startup order decides what a regex gate sees** — the non-final `auto_config()` pass runs between component phases 0 and 1, so a phase-1 `automatic_config()` sees an unmatched list entry as `None` but an unmatched *single string* still as literal `re:...`; handle both. An entity not yet published looks unmatched and is overwritten with no retry. (PR #6495 review)

### Component health (`components.py`, `component_base.py`)

- Health is `Components.is_alive(name)`: thread alive, the component's `is_alive()` (default `api_started`) and a success within 60 minutes. Stamping liveness on cache-only cycles hides a dead component, so override `is_alive()` (enphase, Kraken; GH#5582). `count_errors` is lifetime. Overriding a `@writes` method without re-marking it unmarks it (PR #5920).
- `record_status()` writes raw text as the HA state, rejected over 255 characters. A fault is invisible outside the component log unless it calls `record_status()` (`solax.py` never does; GH#5996, open), and under `had_errors` `update_pred()` skips `record_status()`.
- Blocking compute stalls only its own thread, and `run_timeout` never fires. `Components.start()` waits up to 10 minutes per component, serially, so restart delay ÷ 10 min ≈ dead components (GH#5580). Slow shutdown: find the `run()` that cannot return, load_ml first (PR #5112 open); `ComponentBase.stop()` only sets `api_stop` and sleeps 0.1 s (#6427).
- A `run()` exception skips the rest of that cycle and retries on backoff: report what was skipped, not a crash (GH#5584). `json.JSONDecodeError` and `response.text()`'s `UnicodeDecodeError` slip past `aiohttp.ClientError` handlers (Octopus guards in `async_read_response()`). On timeout `start()` cancels the task without `api_stop`, so a second run may start.
- Each component owns a clock (`monotonic()`/`wall_time()`, PR #5963): stamp elapsed-time windows on it, keep anything leaving the component on the wall clock, zero-guard stamps initialised to 0. `align_minute: True` runs at minute +1 s (PR #5976); `run()`'s `seconds` moves in whole minutes, so use relative deltas.
- **A graceful fetch failure never backs off**, so a one-shot `if first: automatic_config()` on empty data misses forever (Octopus fixed in PR #6080, others unaudited; GH#5994). Same when `run()` restores a poll-interval cache and skips the fetch (Sigenergy re-binds after each refresh, PR #6392).
- **`Complete run status ... with component errors: <every component>` after a mid-cycle restart** — the web Restart button sets `base.fatal_error`, ending every component loop while registry entries stay set; `record_final_run_status()` checks neither `fatal_error` nor `stop_thread`. Any fatal error in a cycle does this. (GH#6345, open)
- An every-cycle `failed to report discovery for the catalogue: <exc>` is `build_discovery()` raising; `refresh_discovery()` logs and swallows any exception (GH#5936).

### Run loop (`predbat.py`)

- The HA-interface guard is duplicated in `update_time_loop()`/`run_time_loop()`; `test_time_loop_guard.py` covers only `ha_interface is None`.
- **LoadML training burns idle CPU because OpenBLAS workers spin** — `predbat.py` sets `OPENBLAS_THREAD_TIMEOUT` to `4` with `os.environ.setdefault` above `import hass` (PR #6409, training CPU −43%). It is read once at load, so NumPy imported earlier misses it (`NumPy was loaded before predbat.py set OPENBLAS_THREAD_TIMEOUT`). A test spawning a fresh interpreter escapes `network_guard`.
- **`os.cpu_count()` over-subscribes a container** — a cgroup CPU limit is a quota, so the host's cores stay visible. `utils.available_cpu_count()` reads `cpu.max`/`cfs_quota_us`; `resolve_batch_threads()` and the LoadML optimiser use it, and so must any new pool (PR #6408).
- **A long cycle blocks the whole loop** — `timer_tick()` runs due callbacks inline and `update_pred()` is a plain `def`, so the 15 s poll and car dispatch checks wait. `run_async()` on a running loop joins its thread, so it cannot background work; `annual_job.py` is the pattern. Predheat shares `timer_tick`; ML retrains do not block. Measure cycle time before suspecting car code. (GH#6308)
- **`fetch_sensor_data()` runs before `fetch_inverter_data()`** in `update_pred()`, so it sees the previous cycle's `battery_rate_max_*`, `inverter_limit`, `export_limit`, `soc_max` and `reserve`, or the `reset()` defaults (~2 kW) on the first cycle. Gate on `inverter_data_last_fetch is not None` (PR #6350 review).

### HA websocket socketLoop (`ha.py`, `hass.py`)

- A handler awaiting a queued WS call deadlocked for 2 minutes until PR #6462 (2026-12-06); older-log signature: an all-None `Service call ... failed or timed out` after exactly 2:00 with no `Service call timeout for request id` line. The `state_changed` branch still awaits `trigger_watch_list` inline, so a watch callback making a service call would deadlock the same way. (GH#3460)

### Carbon intensity (`carbon.py`, `fetch.py`)

- The API publishes up to ~48 h ahead, often less, and `fetch_carbon_data()` refetches only data over 4 hours old, so coverage shrinks between polls; `carbon_replicate()` fills the tail from a day earlier (PR #4958). A fresh fetch short of `CARBON_FETCH_SHORT_HOURS` (47) is a real shortfall; the per-cycle `Carbon intensity forecast only covers X hours of the N hour plan` is a `Warn:` only below `CARBON_WARN_COVERAGE_HOURS` (24). (#5964)
- **Every carbon column in the plan is 0 while `sensor.<prefix>_carbon_intensity` has a forecast** — the plan reads it only via the `carbon_intensity` arg, which only `carbon_automatic: true` (default false) wires; `carbon_postcode` starts the component regardless (GH#5986).
- Tests: `./run_all --test carbon`

### Storage (`storage.py`)

- Expiry uses the real clock, so a `now_utc`-based expiry is born expired under replay.
- `Storage.save()` signals failure by returning `False`, not raising, so a `try/except`-wrapped write that ignores the return treats failure as success; grep `run_async(storage.save(`. `save_plan_if_changed()` retries a pending write (PR #6445).
- **`Storage: Error: Failed to write ... [Errno 36] File name too long`** — `<module>_<identifier>` is never length-limited, so the `.meta` sidecar fails too; fixed caller-side for solar only (`SolarAPI.solar_cache_key()` hashes, PR #6165).
- Tests: `./run_all --test plan_persistence`

### DB manager / DB engine (`db_manager.py`, `db_engine.py`)

- Opt-in paths. An hour-shifted mirror is `set_state_db()`'s old `utcoffset().seconds // 3600`, wrong for negative and half-hour offsets, fixed in PR #5698 (2026-12-15; GH#5693). `db_engine` lowercases ids on read only; the read-back key is `last_updated` with a trailing `Z`.
- **A command that raises in the DB thread posts no IPC result**, so `send_via_ipc()` waits `IPC_TIMEOUT` (60 s): `Error: No response received for command 'get_history'` with a 60-second hang, every cycle. A new DB command's engine call must not raise (PR #6062).
- A quick-suite worker stuck in `db_manager` until CI cancels at 30 minutes was a lost wakeup in `stop()`, fixed in PR #6494 (2026-12-04). Diagnose suite hangs by diffing `Running: <name>` against `<name>: PASSED`; a test ending in a bare `await task` hangs rather than fails, so wrap it in `asyncio.wait_for`.

### Manual override selects (`userinterface.py`)

- Option lists live in `manual_times()`, `manual_rates()` and `api_select_update()`; change all three.
- Past slots re-price at base (GH#5517, open); `"Thu 07:00"` earlier today decodes to the past (GH#5832, open).
- Manual slots split by a rate step were fixed in PR #6400 (GH#6399).
- `CONFIG_API_OVERRIDE` drifts from `docs/manual-api.md` (GH#5839).

### Marginal rate sensors (`marginal.py`)

- Plan-relative what-ifs (+1/2/4/8 kWh), refreshed only on plan publish, over `marginal_forecast_hours` (default 12, max 23; PR #6485). The cap is the `%H:%M` column labels, not the forecast. A window whose load ends past `end_record` is dropped, as the metric stops there. `marginal_plan_cost()` mirrors `compute_metric()`'s battery_value term, so edit both.
- `marginal_thresholds()`: cheap is `rate_min × 1.2`, or 5% of the range above a 0p/negative minimum, never below 0p (PR #6304, 2026-12-15; GH#5826). `rate_minmax()` seeds its min/max at ±inf since #6726 (2026-12-21), so an all-negative window no longer collapses moderate onto cheap, and a scan that finds no rates at all returns a 99999p minimum; bands cover `forecast_hours`, not the day.

### Manual rates (`fetch.py` `basic_rates()`/`rate_replicate()`)

- A rule ending `:59:59` leaves the last minute at 0p. Unmatched minutes take `metric_future_rate_offset_*`.

### Manual load adjust (`fetch.py` `step_data_history()`)

- `manual_load_adjust` (the manual select, kWh per plan slot) is still live: `step_data_history()` adds it to the forecast, floored so the slot's load never goes negative, and the plan HTML marks the slot `&#8526;`. Named additional load forecasts (PR #3885) sit beside it, not in place of it. Free-event load still enters history (GH#4942, open).

### Status health (`output.py`, `predbat.py`)

- False "(unhealthy)" on Python ≤3.10 is `fromisoformat()` rejecting `%z`; won't fix, supported installs run 3.11+ (GH#5181).

### Futurerate / AgilePredict (`futurerate.py`, `fetch.py`)

- `rate_replicate(use_future=True)` puts forecast fills into live rates and the `*_base` tables (PR #5738).
- AgilePredict: `GET https://prices.fly.dev/api/{REGION}/?days=N&high_low=false` (N ≤ 14; `&export=true` for export) returns half-hour `{date_time, agile_pred}` entries from the current half hour, with mixed timezones across DST; cached ~180 min. The post-April-2026 discount is applied before the 95.23p cap (100p with 5% VAT). (PR #6100)
- `futurerate_calibrate()` constants matter only beyond the fitted window.
- Tests: `./run_all --test futurerate`

## Symptom → first place to look

What a report or log shows, and where to start. Where a symptom belongs to one integration, the bullet points at that area's notes above.

### Startup, config and apps.yaml

- **`Error: No load data: load_today or load_forecast is not set ... Skipping this cycle`** (a `ValueError` traceback before PR #6101) — no load source yet; a cloud component sets `load_today` at runtime, so during its startup delay check the Components panel. (GH#5092)
- **`timer_tick caught exception`, "stopped planning"** — an exception escaped `update_pred()`; find the raiser from the payload. `ReadTimeout` is not a `ConnectionError` (PR #5801). (GH#5743)
- **`timer_tick caught exception: 'state'`** — a bare `KeyError` on `dashboard_values`. `dashboard_item()` builds each entry in three statements (empty dict, then `state`, then `attributes`), and components publish from their own OS threads, so a reader indexing `value["state"]` can catch it mid-build. `web.py` reads the same dict through `.get()` chains and is safe; assign the whole dict in one statement. (PR #6505 review)
- **`Too many API errors, stopping`, "stopped but running", or silence after an HA restart, on a build before PR #5449 (2026-11-21)** — the old 10-failure `fatal_error` latch, now a 15-minute outage timer; a rejected `ha_key` stops after ten 401s (`Too many rejected API calls, stopping`). (GH#5354, GH#5744, GH#5806)
- **predbat.log shows only `Loading apps.yaml` every ~20 s, never `Startup`** — apps.yaml failed to parse, usually an unknown tag (only `!secret` is registered); since PR #5642 the parse error is logged. (GH#5530)
- **`Invalid value None in element predheat.heat_energy$external`, no `Predheat:` lines** — `predheat:` is not nested under `pred_bat:`; see Predheat notes. (GH#5002)
- **A config item stays capped, or a slider value the engine reverts** — a `CONFIG_ITEMS`/`APPS_SCHEMA` `max` clamps every source, apps.yaml and `expose_config()` write-backs included, while entities do not clamp writes. Fix a too-small range, not the clamp. `load_user_config()` also clamps the value it restores from HA and reports it as `Warn: Config item ... is above the maximum ... - clamping to ...` with `had_errors`, so lowering a `max` in a release re-values every user above it: first thing to check when a setting moves by itself after an upgrade, and worth a release note. (GH#5070, GH#5995; PR #6236 review)
- **"Predbat reports a GivEnergy error but I use Solis / Fox"** — before PR #6188 (2026-12-04) `inverter_type` defaulted to `GE`. Now there is no default and the cycle stops with `inverter_type is not set yet - waiting for <component>` or `... not set in apps.yaml`. (GH#4990)
- **`Inverter N unable to read charge window time - no source is configured` every cycle** — no `charge_start_time` and `inverter_source_active()` False: the template's `inverter:` block flattened to `pred_bat:` level (dump `inv_charge_time_format` `HH:MM:SS` on non-GivEnergy; GH#6113), or an inverter component failed to start (grep `Error: Cannot initialise <name> interface`; reason in `component_errors`). (GH#5804, GH#6496)
- **`... <source> returned no data, check the <source> credentials ...` on an install with no vendor account** — `inverter_source_hint()` always appends it, naming `inverter_type`'s display name (`givtcp_rest` with `GE` reads "GivEnergy"). PR #6498 open. (GH#6496)
- **`apps.yaml has N errors` naming a `*_today` "not a valid type float", or `Warn: Validation of apps.yaml found ...` while it runs normally** — validation is warn-and-continue on live states, so an `unavailable` accumulator fails now and then; an unquoted all-digit value is the usual benign case. A *list* where the schema says `string` passes item by item. (PR #6104 review)
- **`Validation ... is not a list, but requires N entries based on num_inverters` plus `Return bad int value [<list>]`** — an `entries: num_inverters` arg read without `index=`; `single_value_ok` (PR #5651) lets it take one value, as for `inverter_battery_rate_min`/`inverter_reserve_max`. (GH#5369)
- **`Validation ... element <entity> which cannot be modified` while everything works** — `input_select`/`input_boolean` were false positives until PR #6335 (2026-12-15). On main a hit means a domain outside `validate_config()`'s writable list or a `sensor.` that is not a Predbat placeholder. (GH#5885)
- **An apps.yaml per-inverter setting overwritten or ignored after an upgrade, or an inverter drops out on a mixed fleet** — a setting the discovery record binds takes the discovered value (`... auto-discovery wins`); since PR #6530 one it does not bind keeps the user's value unless in the component's `reset_settings`. Opt out with `<component>_automatic: false`. (GH#5029, GH#5209)
- **"Predbat entities that won't go away" / a `[Disabled] ...` entity** — enable-gated config entities are never removed; disabling keeps the last state with a `[Disabled]` prefix. (GH#5922)
- **`Watched event: <entity> = {...} will trigger re-plan` every refresh** — `watch_event()` replans unconditionally and an `event.*` entity's state changes on every refire; drop it from `watch_list`. (GH#6105 open, PR #6257 open)
- **`watch_list` never fires on an attribute-only change, and logs nothing** — both gates before `trigger_watch_list()` compare the *state* (the websocket `state_changed` handler and `set_state_external()`), so the event is dropped. (GH#2773; PR #6257 review)
- **`watch_list` is not the plan's read set, but its entries are `{arg}`-templated** — `resolve_arg()` expands `{name}` against `args` on every read, so re-reading `watch_list` after a setting is resolved does refresh a `["{octopus_free_session}"]` entry, while on the stock unset list it is a no-op. It feeds only `trigger_watch_list()` and the debug dump, so "the recovered entity is not in `watch_list`" never explains a missed replan: look for `update_pending`. (PR #6300 review; an earlier review's "the re-read is dead code" was retracted)
- **`Warn: Regular expression argument: <arg> unable to match re:(...), now will disable` is permanent** — `auto_config(final=True)` moves the key from `self.args` to `unmatched_args`, so an entity appearing later never recovers (GH#6299; PR #4216 open). Normal on most installs (optional template `re:` entries such as `car_charging_planned`); a failed list/dict member is `None`, silently. (PR #6492 review)

### Plan: charging and holding

- **Hold or a dear import slot ahead of an Axle or saving event** — the event only offers pre-event import windows (`find_event_pre_charge()`); which to use is the optimiser's choice, and the hold level is usually `best_soc_keep`. `Import threshold used for optimisation was Xp` is the post-rescan threshold, not the candidate one. (GH#3188, GH#3712)
- **Battery charges, freezes or discharges when it shouldn't** — rule the plan out first: a planned freeze is a charge window whose limit equals the reserve %; on an all-loss tariff holding full is correct (GH#4890); an alert keep is a defended floor, not a hold (GH#3200); outside charge/export windows `predict()` models ECO (GH#5122).
- **`best_soc_max` does not cap PV charging** — it only clamps the charge-window search's top target, so surplus PV still fills to `soc_max` (the `best_soc_max` local in `prediction.py` is the alert-keep ceiling, unrelated). To export solar instead point at `export_more_solar` (needs `set_export_freeze`) or `set_freeze_export_during_demand`. (GH#2128)
- **A freeze-charge's predicted SoC is dead flat, ignoring `inverter_battery_rate_min`** — with `set_reserve_enable` on, `reserve_expected = max(charge_limit_n, reserve)` and a freeze sets the limit to the SoC, so the hold's leak is never spent; a sustained real drain across a hold is a freeze. Invisible at the default rate 0. Draft PR #6271 open. (GH#6269)
- **Plan drops SoC to the reserve in one row ("55% → 10% in 20 minutes"), `Battery has 0.0 hours left`** — `battery_loss`/`_discharge`/`inverter_loss` are *losses* (stored as `1 - setting`); typing the efficiency (0.97) models a 3%-efficient battery. Nothing warns on main. Under `dummy_inverter:` the same names are efficiencies. (GH#6235)
- **Battery full or pinned at 100% while the house imports, or a `Hold charging (SoC%-target%)` status at peak** — on a `FrzChrg`/`HoldChrg`/`FrzExp` row that is the hold working: check the State column, then the executor's `within charge freeze setting target SoC to SoC N` (an override made in Read Only reaches nothing: `Control ledger: dropping ownership ... read-only mode`). The high-price gate (`best_price_charge_level`) guards only windows whose limit is still 0, and without `set_reserve_hold` + `set_reserve_enable` (or `inv_has_timed_pause`) a hold is an armed window, so `not yet in charge freeze, holding target SoC at 100%` is a deliberate pre-window write. Status `Demand` with zero register writes and a flat SoC instead means something outside Predbat refused the discharge: check the integration's reserve/min-SoC binding. (GH#6357, GH#4961, GH#2716, GH#3553)
- **Keeps charging at a higher tariff inside one window, or charges the first slot of a long equal-price band and is full before it ends** — a window behaves as one block: contiguous equal-priced minutes merge into one window with one target, `clip_charge_slots()` raises a limit to full so windows merge, and `discard_unused_charge_slots()` merges same-limit neighbours with no price check unless `set_charge_low_power` is on, so nothing splits a window at a rate change. Placement is never free either: `optimise_swap_charge` keeps a move only on ≥ `metric_min_improvement_swap`. Check `charge_window_best` for one multi-hour window. (GH#6108, open; GH#3566)
- **`binary_sensor.predbat_charging` is on through holds and freezes** — deliberate since PR #3621, so automations keyed on it take the charging branch. Use `(state_attr('predbat.status', 'run_state') or '').startswith('Charging')` (`run_state` carries qualifiers that `==` misses). (GH#3619, PR #6577)
- **The % on a plan row or in the status is not the window's limit** — "The status says charging to X% but the plan row says Y%": `get_charge_export_text()` uses `charge_window_target_percent()` (the window's `target`, else `charge_limit_best`), while the executor's hold compares SoC with `charge_limit_best`, and `target` is stamped by `discard_unused_charge_slots()` so it can lag `predict_soc_best` (GH#5440). A row's target is the predicted end SoC when the window cannot reach its limit, so `HoldChrg -> N%` shows only where that target is at or below the modelled SoC, and since PR #6006 for the held span only. (GH#4445, GH#5889, GH#5902)
- **`set_reserve_min` 100 and it never charges — `Filtered charge windows []`** — the charge scan needs levels strictly above the reserve, so a reserve ≥ `soc_max` leaves only "off". (GH#4766)
- **First cheap window charges to 0% / the target lands later than the cheap band** — a metric tie: the SoC scan adopts on a non-strict `<=`, and with `metric_battery_cycle` at 0 a charged kWh scores as its stored credit. (GH#5069)
- **A candidate scored wholly past `end_record` looks free** — `run_prediction()` clears its `record` flag at `minute >= end_record` and only updates `final_metric` and friends while it is set, so a simulated extra load placed beyond it scores exactly the baseline and so beats every candidate that costs money. Anything that scores candidates across the horizon has to stop at the scored record, as the marginal-rate sensors do; `forecast_plan_hours` (24) sits well inside `forecast_hours` (48) by default. Check the bound before believing a stable, plainly-wrong preference. (PR #6326 review, 2026-12-23)
- **`Previous plan best metric is A (cost B) and new plan best metric is C (cost D)` with D < B is usually not a stale plan** — the incumbent is re-simulated under current rates. Score both with `run_prediction_metric()` and compare terms; the rest is `metric_keep`, itself several terms (keep floor, overshoot, IO credit, car-cancel), so attribute per term. With the kernel loaded these run in C++. (GH#6412) The incumbent genuinely winning every cycle after `cancelling its slots` / `removed the dispatch rate` was PR #6363 (2026-11-28, `plan_replace_forced`). (GH#6361)
- **`Will not recompute the plan, it is 5.0 minutes old and max age is 10 minutes` at a tariff boundary** — the gate is `plan_age_minutes + RUN_EVERY > calculate_plan_every` with a strict `>` on a 5-minute grid, so at the default 10 the run after a recompute never replans; a rate rollover is not a trigger. Workaround `calculate_plan_every: 5`. (GH#6102)
- **A near-tie flip adopts the cleaner plan with no cost check** — `should_replace_plan()`'s fragmentation branch takes any `improvement >= 0` with fewer segments, whatever its docstring says; `plan_fragmentation()` counts each night's charge window above the reserve. (GH#5991)
- **SoC oscillating across a hold target, Charge↔Hold or Freeze↔Charging every 5 minutes** — the hold gate `soc_percent >= inv_target_soc_percent` has no tolerance and the `- 1.0` hysteresis nested inside it is dead, so a 1% flip across the target rewrites every cycle (GH#5083, open); the 100%-target case, a battery sitting at 99.5%, was fixed in PR #6504 (2026-12-06, see #2513). (GH#6501)
- **Low power charging does nothing, charges at full rate, or changes rate several times** — `find_charge_rate()` uses max rate when the window's remaining PV forecast averages ≥ `low_power_pv_threshold_w` (150 W), and runs only in-window: `apply_rate_intent()` resets the rate in the lead-in (`set_window_minutes`), so a window opens at full rate briefly. **A lead-in rate is also overwritten later in the same pass**: `execute_plan()` carries one local `charge_rate` per inverter and only the last write reaches the hardware, and the freeze-export-during-demand block below the window blocks sets it to 0 on any type with `inv_charge_discharge_with_rate` or without `inv_has_timed_pause` (every HanchuCloud type), so a test asserting the final rate passes with or without a guard. The lead-in target must come from `adjust_battery_target_multi(..., check=True)`'s per-inverter split, not the fleet percentage × capacity, or a battery above the fleet average gets max rate. (GH#4577, GH#5241, GH#6190, PR #6249)
- **Every charge capped at a curve's coldest step, or "won't charge when cold", while the battery reads warm** — `predict_battery_temperature()` anchors on `history[0]`, so a history recording 0 (or all `unknown`, filled as 0) predicts 0 °C; only an empty history gets 20 °C. A `0.00` curve step is a real 0 kW cap. See the GivTCP renamed-sensor note. (GH#6193, GH#6459; heater model GH#5919)
- **`calc_dawn()`/`calc_pv_light_dark()` answer "before dawn", not "is it dark now"** — the light flag latches from the first forecast bucket ≥ 150 W until midnight (no dusk detector); since PR #5709 `find_charge_window()` splits only at dawn. (GH#5205, GH#6181)
- **Turning `debug_enable` on changes the plan** — deliberate: `kernel_supported()` refuses under `debug_enable`, and Python honours the coarse `enable_fast_mode_levels` step. (GH#5408, GH#4453)
- **Control SOC only (`set_charge_window` off): "why does the plan use these charge windows", and `best_keep {}kWh` in a plan log** — `calculate_plan()` starts from `self.charge_window`, which the executor fills from the first enabled inverter's own windows, so the tariff's never appear and a mixed fleet follows the first inverter (PR #6001). `best_keep {}kWh` is a penalty, not a planned level: `metric_keep` prices the deficit below `best_soc_keep` at the minute's import rate × weight × duration. (GH#5987)
- **A hold zeroes the modelled discharge rate** — `run_prediction()` sets `discharge_rate_now` to `battery_rate_min` (default 0) on every hold step, so a term built from `discharge_rate_now_curve_step` reads 0 there; compare against `battery_rate_max_discharge × step`. (PR #6437 review)
- **A no-reserve type silently overrides the user's `set_discharge_during_charge` Off** — the execute capability block forces it True for `has_reserve_soc: False` types after `calculate_plan()` optimised with False, and `log_option_best()` prints the internal value, so log and switch disagree. (GH#6362, open)
- **Predbat exceeded the site's import ceiling** — `site_import_limit` (watts, or a power entity; 0 or unset means no limit) is planned within but never enforced: cars are planned first, each slot capped to what the cheap window and the base house load leave, the battery takes the remainder per prediction step, house load is never reduced. The C++ kernel mirrors the clamp (`site_import_charge_max()`), so a run with it set no longer falls back to Python. Before PR #6809 (2026-12-20) there was no import clamp at all. (GH#5490)

### Plan: exporting

- **Exports happen at the wrong time** — `plan.py`'s export pass order, `combine_export_slots`, and `metric_min_improvement_export`, charged per 5 minutes of export still to come (PR #5874). Near-flat tariffs: see GH#4840 above.
- **An export that clears the threshold is not a finished-plan preference** — `export_setting_fails_gate()` judges a window against turning it off; moving it later is the swap pass (`metric_min_improvement_swap`, −0.25p). Test with `--override metric_min_improvement_swap=-3.0`. PR #6410 open. (GH#4292)
- **The swap pass's own score is not the published plan's score** — `calculate_plan()` runs `optimise_all_windows()` and then clips and discards (`clip_export_slots`, `clip_charge_slots`, `discard_unused_export_slots`) against the nominal SoC series, and `optimise_export_with_charge()` and `drop_short_exports()` run after the swaps inside it. So a small in-pass gain can vanish and a PV90 regression can appear after a swap has been kept; score a "the swap made it worse" report on the plan *after* clipping, not at the end of the pass. (PR #6410, read on main 2026-12-25)
- **No export in the profitable band late in the evening, while an earlier hour sold hard** — a joined Octopus saving session prices its hour in *both* tables (`Setting Octopus saving session in range ... export True rate X`, as well as `export False`), so that hour's export price reads base + session rate and the plan discharges to the reserve there; the later band then cannot be served, and is usually priced lower anyway. Read `Best charge window` and `Best export window` as a pair, and the SoC per plan row, before calling the window missed. (PR #6516)
- **No export in the tariff's cheapest export band** — fixed in PR #6332 (2026-11-26): `rate_export_candidate_threshold` now admits every export slot. A dump's `rate_export_cost_threshold` is the high-rate one, rewritten from the plan's own level, not the candidate threshold. (GH#6214, GH#5221)
- **`Best export window @ 0p` on a non-zero export tariff** — a stale discharge window read back from the inverter, used verbatim under `calculate_best_export: false`. (GH#5036)
- **"Predbat writes my minimum SoC as the forced-export cut-off"** — by design: `adjust_force_export()` writes `int(reserve_percent)`, and the 5-minute loop enforces the planned target; since PR #6541 `export_reserve_rate()` caps the rate to suit. Writing the target (GH#3101) was declined. (GH#6248, GH#6442)
- **"Charging and exporting in the same slot"** — two windows in one 30-minute row; `output.py` splits the State cell deliberately. (GH#4987)
- **`set_freeze_export_during_demand` writes only a zero charge rate on a service-template inverter** — the Demand block never calls `adjust_export_immediate(..., freeze=True)`; cloud components infer freeze from the zero rate, a generic `inverter_type` does not. (GH#3964, PR #6249 review)
- **An export window is in the plan but moves nothing** — limits 99.3/99.5/99.7 mean "Hold exporting" and 99.0 is the freeze sentinel (GH#4914); change both engines together (`test_kernel_parity.py`). A `FrzExp` slot at zero PV computes like Demand: the label is cosmetic. (GH#4124)
- **Plans exports the site may not make** — Teslemetry: see its notes (`update_battery_export_permitted()`); elsewhere neither `export_limit: 0` nor `battery_rate_max_discharge: 0` models it. (GH#5710)
- **A forced export that never reaches the grid — the meter keeps importing** — the export subtracts house load, so suspect the load *history*: a `load_power` reading below the site meter (and `Today's actual load so far` far below `load_today`) gives headroom that does not exist, and nothing checks the export leaves. (GH#3531, GH#5659)
- **Do not compare the plan table's two "(w/loss)" columns** — Import-(w/loss) is raw / losses + `metric_battery_cycle`, Export-(w/loss) raw × losses − `metric_battery_cycle`: sell vs re-buy. The `Export windows filtered [... @ N%]` percent is a SoC floor, not a price; the percent `window_as_text()` prints for a `Best export window` row is `export_limit_sort_key()` (`target + (1 − power)`), so `@ 48.25p 0.0%` is target 0 at full power and an idle window prints 100.0%. (GH#5999)
- **The export icon says off while the battery exports** — `isExporting` is not set by the demand-freeze block; read the status text. PR #5131 open. (GH#5125)
- **Every inverter takes the same export branch in one cycle** — the target-export and freeze-export tests in `execute_plan()` read fleet `soc_kw` and the mode of `export_limits_best[0]`, so "one inverter exporting to target while another freeze-exports" cannot occur; the only per-inverter divergence is an `export_cap` of 0 in a target window, which falls through to "Hold exporting". A test for the mixed fleet would pin dead code. (PR #5131 review)
- **An export inside a charge window although `calculate_export_oncharge` is off** — `hit_charge_window()` judges only the lowest-index overlapping window, and `set_window_start()` can move a start after the check. Since PR #6646 (v10.1.0) the optimiser prunes an export that overlaps a charge window when the switch is off, so a plan that still shows both is an older build; `hit_charge_window()` itself is unchanged, so a new caller needs its own overlap test. (GH#6324)
- **"Export planned inside a free / 0p import session"** — start at `load_free_slot()`/`load_scaling_free`, not the export gate: export windows are scanned from `rate_export` alone and nothing suppresses one in a 0p import window; only `calculate_export_oncharge` (off) drops an overlap with a charge window. Charge at 0p, export at 20p is real money. (GH#6202)
- **"Battery full before peak solar, then PV clipped"** — only grid charges are scheduled and nothing prices headroom against forecast PV (GH#4865, not planned); `run_prediction()` does not return its clipped total. A forced export at the PV peak cannot make headroom when `export_limit` equals the AC limit; PV flat at a round number is the cap. (GH#6431)
- **"Stop exporting below Xp" is a margin gate, not a price floor** — `metric_min_improvement_export` requires a window to beat not doing it per interval. `set_export_low_power` only adds candidate rungs (`LOW_EXPORT_POWER_LEVELS` 0.7/0.5/0.3), ranked on cost, so "low power is on but it exports at full power" is the ranking and a capped window imports house load above the cap. There is no price-linked rung choice. (GH#6172, GH#1015)
- **Exports at the peak then imports all evening** — the sell is weighed against the refill price, not the concurrent import price. Check `export_peak × (1 − discharge_loss) − import_peak`: positive means behaving as designed, so answer with `best_soc_keep`, `best_soc_keep_weight`, `metric_battery_cycle`. The one gate that compares those two rates is `set_export_block_cheap_import` (expert, default off; #6822, 2026-12-22), which drops every minute where buying at its import rate and selling at its export rate is a profit after losses, so check it before calling the plan wrong. (GH#5509, GH#5566)
- **A manual export is always a full-power discharge to 0%** — the override writes `EXPORT_MODE_TARGET` with target 0, the slot length capped at `plan_interval_minutes`. The row's **Limit %** is the simulated SoC, and the card's Minimum/Maximum SOC are keep penalties, not clamps. (GH#6360)

### Car charging and Intelligent dispatch

- **A withdrawn Intelligent dispatch discount that comes back after a half-hour boundary, or a hold lost when the dispatch sensor goes missing** — both were fixed by PR #6887 (2026-12-21), so a log older than that build is the bug rather than a config problem; the tell is a withdrawal cycle that alone shows the correct day rate, or pricing that disagrees between the list passed to `octopus_held_dispatches()` and the one `octopus_held_update()` reconciles. (GH#6876)
- **Replays, even `--redo`, reuse the dump's `rate_import`/`io_adjusted`** — settle an IOG pricing question by overlaying `rate_import_no_io`.
- **IOG: the battery charges at the back of a long, equally cheap dispatch, or the limit flaps** — placement is metric-neutral; `io_confirmed_credit_update()` adds a small score-only early credit in a confirmed run (PR #5635), and PV10's dispatch-gone hedge is skipped there (PR #5896). (GH#5330, GH#5344)
- **IOG: the battery charges cheaply for the first minutes of a dispatch published the moment it started** — `octopus_surplus_from()` withholds only from the next half hour. (GH#5424)
- **Plan won't use Intelligent dispatch windows, and `pv_metric10_weight` alone toggles it** — PV10's `dispatch_gone` rule prices `io_adjusted` minutes after the first 30 at `max(rate_max, import)`. Gate the kernel's `io_flag` too or `test_kernel_parity` fails. (GH#5540, open)
- **A charge window on a half hour the same run already dropped from the dispatch list** — nothing compares the rate entity with the dispatch list, so Predbat commits to the rate and later replans lose on plain cost; `plan_replace_forced` has no event to hook. (GH#3638, open)
- **`car 0 load last period X kW is low ..., live load Z kW - not charging`, then `cancelling its slots`, while the car charges** — with no `car_charging_now`, "low" is load under `0.9 × battery_rate_max_discharge` and 0.85 × `car_charging_threshold` (min 4 kW), so a 1–2 kW charge cannot be configured out: set `car_charging_now`. The cancel releases "Hold for car". (GH#6338; see Octopus notes)
- **Repeating `Warn: Out of range index N within item car_charging_planned`** — fewer charger entries than `num_cars`; keep a fix car-arg-scoped. PR #4928 open. (GH#5783)
- **Status flaps Demand ↔ "Hold for car" every few minutes** — `car_charging_now` wired to a *dispatching* sensor (EDF/Kraken `..._intelligent_dispatching` is on only in ~10-minute dispatch bursts). The hold lasts while the sensor is on and is discharge-only; the only lever is `car_charging_from_battery: on`. (GH#6150)
- **Too many inverter writes or replans while the car charges** — hour-bucket `grep "write_and_poll_value: Wrote"`. Causes: `Dynamic load adjustment changed, will recompute the plan`, `watch_event()` refires, low power rewrites. (GH#5434, open)
- **A dispatch stays cheap after the car is seen not charging, and the cancel never logs** — the check reads `car_charging_slots` (the car plan; `dynamic_load_car_dispatch()`, `dynamic_load_car_active()`) while `rate_add_io_slots()` prices from `octopus_slots`; with `octopus_intelligent_consider_full` and the car over its limit the car plan can hold only a zero-kWh placeholder. (GH#6474, open)
- **`Regular expression ... unable to match ... now will disable` on `octopus_ready_time` + `octopus_charge_limit` with Ohme** — correct: the Octopus integration creates no charge-target entity for an Ohme device. Route the car plan through `ohme_automatic_octopus_intelligent: true`. (GH#5933)

### Inverter control and writes

- **A calibration cycle stops the other inverters, not the calibrating one's own actuators** — every cancel (`disable_charge_window`, `adjust_charge_immediate(0)`, `adjust_pause_mode`, `adjust_force_export(False)`, `adjust_export_immediate(EXPORT_LIMIT_IDLE)`) sits under `if not inverter.in_calibration:`, the per-inverter loop is skipped outright (`for inverter in [] if calibrating else self.inverters`), and the end-of-cycle apply passes find empty intent dicts. Anything that is not a plain register write (a RAM dispatch block, a service-template mode) runs on until the device's own failsafe; any new per-inverter actuator needs its own stop here. (PR #5027 review, on main)
- **The 60-second balance poll re-applies rates only** — `rebalance_inverter_rates()` balances a copy of `inverter_rate_intent` and calls `apply_rate_intent()`, so a balancing hold reaches the rate register within a minute but any other actuator lags until the next plan run (up to `RUN_EVERY`). (PR #5027 review)
- **Monitor mode is not structurally "write nothing"** — with both windows off the loop still records an intent entry per inverter (`reset_rates` False) and only the window branches are skipped, so a writer gated on "is there an intent entry" writes anyway. Read-only is safe: it `continue`s before the intent is built, and it is a separate switch, so with `set_freeze_export_during_demand` Monitor still writes a pause plus rate 0. (PR #5027 review, GH#5856)
- **`charge_limit` reads 0 on a `has_target_soc: false` inverter during a hold** — not a hold value: the target-SoC write is 0 when neither charging nor exporting, clamped to the reserve by `adjust_battery_target()`. The hold's SoC goes as `target_soc` on `charge_freeze_service`, and a **dict** service template forwards only the keys it names, so `{service: script.turn_on, entity_id: script.x}` passes no data. (GH#6283)
- **A slow component handler stalls the cycle** — a write to a Predbat-published control runs the handler inline (`call_service_owned_control()`, capped by `HA_SERVICE_CALL_TIMEOUT`); the no-HA loopback (`trigger_callback()`) is uncapped and a raise escapes through `update_pred()`. Only GWMQTT sets `write_max_retry`/`write_backoff`. (GH#6282)
- **A parallel master/slave pair gets every control written twice** — nothing suppresses writes to a non-first unit. Silencing the slave alone halves power: use one virtual inverter (Sunsynk) or suppress the slave and write the group total to the master (Solis `solis_parallel_slaves`). (GH#6169)
- **"Predbat writes my timed entities although apps.yaml sets `set_charge_window: false`"** — that key, `set_discharge_window` and `has_time_window` are never read; runtime gates come from the mode select, and `*_service` paths are gated on `set_soc_enable`, so Control SOC still drives a service-controlled inverter. A mapped time entity is also written 00:00–00:00 with no window planned: with `has_charge_enable_time: false` the dummy `scheduled_charge_enable` defaults on, so `disable_charge_window()` writes a midnight–midnight window (export: `adjust_force_export(False)`), and on a real register that closes a standing window. (GH#6069, PR #6073)
- **Battery charges to 100%, or a hook's safe-state script runs, at startup, on a mode change or on `set_read_only`** — `reset_inverter()` writes `adjust_battery_target(100.0, False)` and calls both stop hooks unconditionally; the same `execute_plan()` then re-issues any planned charge. A charge that really started logs `Calling service charge_start_service`. (GH#6387)
- **Capability flags and mappings a custom `inverter:` block gets wrong** — `refresh_config()` copies `INVERTER_DEF["GE"]` and overlays the user's keys, so an omitted key takes GivEnergy's value and an unknown one (`has_service_api`, `has_rest_api`) is kept unread; the flags themselves are `INVERTER_DEF` keys, so one written at `pred_bat:` level is ignored (`Note: Inverter does not support charge freeze - disabled` despite the flag; `templates/tesla_powerwall.yaml` ships an inert `charge_control_immediate`, PR #6114 open would warn). It also assigns its dummies every cycle without the `user_configured_entity()` check, so a user-mapped `idle_start_time`/`idle_end_time` on a `has_idle_time: False` type is silently replaced and the idle-time warning cannot fire. Check `INVERTER_DEF`/`CONFIG_ITEMS`/`APPS_SCHEMA` then grep the engine. (GH#5203, GH#6113; PR #6315 review)
- **`No entity_id for scheduled_charge_enable to write ...`** — a capability flag with no bound entity; custom types inherit GE's `has_charge_enable_time` / `has_ge_inverter_mode`. (GH#5539)
- **`Increasing set_reserve_min from X% to battery_min_soc of Y%`, never coming back** — a one-way raise in `refresh_config()`; since PR #6137 a `battery_min_soc` naming a reserve entity counts as unset, but a raised value must be lowered by hand. (GH#4013) "Reserve always target + 1" is the hold-on-reserve path. (GH#5660)
- **The battery falls past a planned `battery_min_soc` floor with nothing in the log** — on a type with no reserve register the floor exists only in the plan. In Demand the only hold is a zero discharge rate, and that is gated on `reserve_via_discharge_rate`, which defaults False; without it the device's own self-consumption keeps serving the house down to its own cut-off. So a template or doc that treats `battery_min_soc` as a guarantee is wrong for these types (an Indra V2H template with `output_charge_control: none` and no rate entity is one). Check the flag before believing a template's "you always keep some range". (GH#5358; #5648 review, 2026-12-21)
- **`Config item set_reserve_min value X is below the minimum Y - clamping to Y`** — `expose_config_min()` publishes the bound `battery_min_soc` as the min, so binding it to `input_number.predbat_set_reserve_min` itself locks the floor. Config issue: bind a literal or another helper, then lower once by hand. (GH#6266)
- **Hundreds of `Trying to write N to X didn't complete got M` overnight** — `write_and_poll_value()` has no failure dedup outside `write_backoff` types, so a refused register repeats every cycle; see *HA write/verify*. SolarEdge `Connection to inverter ID N failed` is the HA integration. (GH#5073, GH#5324)
- **A "warn once" flag set in `refresh_config()` never works** — `Inverter` objects persist (rebuilt only when `num_inverters` changes) while `refresh_config()` runs every cycle; set it in `Inverter.__init__`. (PR #6305)
- **Every window runs ~N minutes late** — the inverter's clock; `check_clock_skew()` warns at ≥5 minutes, compensate with `inverter_clock_skew_*`. (GH#4927)
- **A FoxESS (HA path) forced export starts and ends late by a varying amount** — `execute_plan()` pre-arms only types with `has_discharge_enable_time`, so `select.foxess_work_mode` flips only once a cycle lands inside the window. (GH#3950)
- **`Sleeping (workaround) as start/end of discharge window was just adjusted` on every export start** — `adjust_inverter_mode()` sleeps whenever the window times changed, whatever the inverter type, delaying `discharge_start_service` too. Since PR #6337 (2026-12-22) that is the `inverter:` option `discharge_window_service_write_delay` (default 30 s, `0` skips it), so a service-API bridge that sequences its own writes turns it off; gating on `has_time_window` was rejected (PR #6491 closed). (GH#4180, GH#6490)
- **A template that binds `charge_rate_percent`/`discharge_rate_percent` must also set `battery_rate_max`** — `refresh_config()` takes `battery_rate_max_raw` from a bound `charge_rate`'s `max` attribute (GE/GEC/GEE only), else the `battery_rate_max` setting, else 2600 W, and writes the percentage as `min(int(new_rate / battery_rate_max_raw * 100), 100)`. With no `charge_rate` entity a 4 kW battery is driven ~50% harder than the plan and cost model assume, and the read-back is scaled the same way so nothing surfaces. (PR #6315 review)
- **Rate pinned low, or stuck at 0 after a freeze** — check the component's rate binding and `battery_rate_max_raw`/`soc_max` against the nameplate; only `battery_rate_max_scaling[_discharge]` raises (`inverter_limit_override` only caps, export too). Stuck at 0: an `inverter_limit_*` bound to a sensor Predbat writes reads back its own 0 W. (GH#5219, GH#6170)
- **Service calls stopped, or re-sent every cycle** — `Skipped service ... as it was previously called` is `call_service_template()`'s dedup. It was keyed by domain alone until PR #6835 (2026-12-22), so on an older build each inverter was judged against what the previous one had just sent: divergent start/freeze calls were re-sent every cycle and a stop already sent by another inverter skipped this one's, leaving it force charging. It is now keyed per inverter and domain (`service_hash_key()`). A freeze's `target_soc` is the live SoC, so each 1% re-sends; check the template for `repeat:`/`always:`. (GH#5627, GH#5021)
- **Solar Assistant Growatt SPH: charge windows ignored** — the work-mode select is the operative control; SA clears the TOU slots after a mode write and republishes them as `00:00`/`23:59`, which the read path takes as a full-day window. (GH#5951)
- **Sigenergy: MQTT `published` but commands do nothing** — run `sigenergy.py --command-test --command-mode idle`.

### Rates, costs and savings

- **"I set a different rate source and Predbat still reads Octopus"** — the import fetcher picks by **key presence** (`rates_import_octopus_url`, `metric_octopus_import`, other `metric_*`, `rates_import`), and most templates (28 of 37) and `apps/predbat/config/apps.yaml` ship `metric_octopus_import: 're:(...)'` uncommented; remove that line. (verified 2026-12-19)
- **`cost_today` steps up then back, or a running dispatch prices at peak** — see *Octopus*; `Octopus: Dispatch timeline car N @ ...` shows what the entity listed. (GH#5520, GH#5773)
- **Rates read zero, or `No Octopus data in sensor ... attribute 'rates' / 'raw_today' / 'prices'`** — `fetch_octopus_rates()` detects the layout from the **first** slot and the ×100 follows `start`/`end`, so `rate` + `start`/`end` is 100× out and a mismatched pair reads nothing. Read the first `raw_today` slot in Developer Tools. (GH#5676)
- **`rate_max`/`rate_average` stay high with a saving or Axle event ahead** — by design; `rate_minmax_excluding_saving()` keeps low-rate classification clear. (GH#5050)
- **`very expensive (48.7p) for the next 1 hour` above the tariff's peak, with a top-up before it** — a joined Power Down's reward is added to import and export, and `find_event_pre_charge()` then offers every earlier slot (`Low Import rate: N windows offered ...`); a non-zero `rate_low_threshold` disables that. (GH#6413)
- **Charge slots to 100% through the peak** — with `rate_low_threshold: 0`, `set_rate_thresholds()` uses `rate_max + 0.1` when export max beats import max (or with alerts), so every slot is "low". A `Chrg` label while holding at 100% was cosmetic, fixed in PR #6006 (2026-12-15). (GH#5990)
- **Today's cost double-counts the car** — with `car_energy_reported_load` off, `car_outside_clamp_energy()` already prices it, so an `import_today` that sees the car counts it twice. (PR #6149)
- **Import cost far above the bill on a 3-phase site with per-phase sensors** — `minute_data_import_export()` sums phases rather than netting; the plan is unaffected. (GH#5746)
- **`cost_yesterday` uses today's rates on a dynamic tariff** — `rate_replicate()` fills yesterday's missing minutes from today's. (GH#3267)
- **`low_rate_start`/`low_rate_end` point at the slot in progress** — they name tariff cheap windows; with `rate_low_threshold: 0` on a narrow spread nearly the whole day qualifies. (GH#3998)
- **History "(import, export not billed yet)" on an old day, or a Kraken re-rate missing** — billing re-reads a day once a day until `BILLING_SETTLE_DAYS` (5); `_parse_node()` drops half hours whose buckets miss the metered kWh. Predbat's own cost is unaffected. (GH#6009, PR #6275)
- **Billed/Diff columns vanish on `plan_interval_minutes: 15`** — `attach_billing()` returns early, silently, unless the interval is a multiple of 30. (PR #6116 review)
- **"How far does my meter read off?"** — `billing_summary` publishes `import_kwh`/`export_kwh` as `[Predbat, billed]` and `sensor.predbat_billing` per day; Kraken `measurements` has no read-quality flag. (GH#6278)
- **"I can only override one slot at a time"** — by design; use `rates_import_override`/`rates_export_override` or the manual API. (GH#5289)

### Sensors, history and load data

- **`No history data found for X` / `Failure to fetch history for X` every cycle, status `car_charging_energy entity has no data...`** — usually the recorder holds no rows (the FAQ's include list predates `sensor.predbat_*` charger entities); see *History fetch* for the other causes. (GH#6142)
- **Plan tab blank / no plan in HA** — `predbat.cost_today` missing from the recorder; see `docs/faq.md`. (GH#3936)
- **Energy totals jump, or a day counts a huge figure** — see *Minute data* and the SolaX counter-dip note. (GH#5388)
- **Plan too optimistic about solar on an AC-coupled site whose load reads ~0 in daylight** — the derived load is already net of PV and `get_diff()` subtracts it again. (GH#5552, open)
- **SoC reads too high, never falls, or is frozen** — check the sensor behind `soc_percent`/`soc_kw` (see *SoC sources*); `Inverter N SoC:` fixed while power moves is a frozen entity; `soc_max` bound to "kWh remaining" moves `nominal_capacity`. (GH#4884, GH#5522)
- **`Found N periods of zero load with power data, filling using power integration`** — `load_counter_quantum()` splits each flat stretch between counter and power; `load_power_fill_enable: false` turns it off. A flat run touching the oldest minute is never detected. Prediction, comparison and Load ML share reports by the oldest reading's absolute minute; N counts newly filled runs (up to five details, timestamp at the newer end), and growth alone, including a long outage, stays quiet. A late ML read, a partial sum or backfill alone cannot confirm recovery. With a daily reset, rounding can shift a start by a minute between the seven-day prediction and fourteen-day ML histories, and each view can then clear the other's report. (PR #5921, GH#5204)
- **Missing load meters and repeat warnings** — a partial sum can have a different start; Predbat remembers it until it ages out or a complete sum confirms it. `MinuteArray.copy()` carries `missing_load_sensor` through backfill and power integration; when all meters are missing, `fill_load_from_history()` builds a fresh array from `load_energy_h0` and must mark it explicitly, or the next complete read reports the same gap again. (PR #6837)
- **A model fitted on Predbat's own history reads a flat gap across a restart** — nothing updates `*_h0` sensors while Predbat is down; do not fit across the span, and read Predbat's sensors with `interpolate=False`. (PR #6350 review)
- **"Plan History" shows 0.01–0.02 overnight** — a still-ticking `*_today` sensor replayed by `calculate_yesterday()`; the empty glyph needs an exact 0. (GH#5904)
- **A plan screenshot, History or live, is not evidence of what the plan did** — the History and Yesterday tables do not draw the plan: `replay_history_day()` rebuilds the day from recorded state, so the **Limit %** cell is the *recorded* SoC at the window's end, an hour the recorder never captured draws as the last value held flat with a limit equal to it, and a `HoldChrg` State cell can be a charge that never happened (the window's target is set to the SoC actually reached, rendering `hold_charge_at_target`). Settle it from the log: `Export windows filtered`, `Best export window`, `Next export window ... at reserve (a, b, c)` and the `Inverter N SoC:` line per run, then `predbat.status` history and `predbat.control_failures` — a run of identical values in the dump's `soc_kwh_history` (keyed by minutes ago) against those SoC lines is the tell. An Axle-boosted export window at 142p holding flat at 85% and finishing at 51% was the plan working: one hour cannot deliver a 35% target at the rate limit. `status_warnings` (History only, not the live Plan tab) flags rows that ran alongside a warning or error. (GH#6507, GH#6375)
- **The Energy dashboard refuses a daily energy sensor** — a midnight-reset counter needs `state_class: total_increasing`; the gateway and GE Cloud `*_today` tables still ship `total`. (GH#6045)
- **`The unit of sensor.predbat_X (None) cannot be converted ...`** — HA restart noise before Predbat republishes; clears itself. (GH#6093)
- **`State attributes for predbat.X exceed maximum size of 16384 bytes`** — expected and in `docs/faq.md`: the recorder drops them, Predbat reads them live. Plan series carry one entry per 5-minute `PREDICT_STEP`, so ~19 KB is the floor. Point to GH#5982. (GH#5534)
- **A Predbat sensor with no unit or `state_class`** — usually a misspelt attribute key HA ignores; grep near-misses such as `unit _of_measurement`. `dashboard_attribute_keys` checks dict literals only. (GH#6388)
- **`last_changed` dates the latest change, not a transition** — HA's value on HA paths, the writer's last write under `db_primary`; it moves through `unavailable` and resets on HA restart, so use history. (#6365)

### Platform, web and updates

- **"I can't find or install HACS", or "my AppDaemon app stopped updating"** — HA 2026.11 built HACS in as **Marketplace**; downloads carry over, but AppDaemon apps and Python scripts are no longer updated and HA raises a repair. (GH#6040)
- **Works in HA, broken in Docker/standalone** — see *Standalone / Docker*.
- **Can't self-update, "unable to fetch", or a 403** — see *Self-update*. (GH#4886)
- **`update.predbat_version` in an "unknown" group** — a state-only entity with no device. (GH#5374) Skip works since PR #6411 (2026-11-28).
- **Memory high or RSS creeping** — measure on Linux, like with like (macOS RSS swings 40–140 MB). ~126 MB idle is an upper bound since PRs #6384–#6391; Load ML adds ~30 MB.
- **WhatIf (annual) sums per-inverter kW sensors raw** — `web_annual.py`'s `_arg()` passes no `required_unit`. (GH#4395)
- **Chart series or window-sensor attributes an hour out on a clock-change day** — `midnight_utc + timedelta(...)` labels keep midnight's offset. Plan table fixed in PR #6195 (2026-12-15); other sites remain. (GH#1566, GH#5749)
- **A display fix to the plan table** — per-step series come from the Python saving run, which the kernel refuses, so `kernel_parity` does not gate it. (GH#5854)
- **apps.yaml editor red lines** — fixed in PRs #6565/#6567. Trap: `@invopop/codemirror-json-schema` puts errors with no position at line 1 column 0; `parseAppsYamlState()` remaps them. Parse as YAML 1.1.
- **A `position: sticky` web UI element hides under the menu bar** — use `top: var(--plan-sticky-top, 65px)` (set by `updatePlanStickyTop()`). (PR #6447)

## Traps when investigating

### Versions, logs and attachments

- **Version drift.** Compare the log's version with `git tag --contains <sha>` (fetch tags first); many reports are fixed on main, and `v9.0.1` is the same commit as `v8.55.1`. Before accepting "broke on 9.y", `git show vX:<file>` (GH#5390).
- **Predbat never sorts version strings** (`latest` is the first non-prerelease in GitHub's order; all else is equality), so `v9.10.0` after `v9.9.0` is safe. In tooling use `git tag --sort=-v:refname` (PR #6320).
- **Tracebacks showing `/config/hass.py`**: the add-on flattens `apps/predbat/*` into `/config`, so line numbers match the released tag, not main (GH#5869).
- **A log line names `/config/...` and the user cannot find the file** — `config_root` is the path inside the container; `config_root_p` is the printable `/app_configs/<slug>` one, set in `reset()` and re-set once `get_slug()` is known, so a phase-0 component can still hold the unmapped root. Worse, `open()` and numpy exceptions embed the path they were given, so fixing only the success-path log still leaks it on every failure, which is when a user goes looking. (PR #6506 review)
- **A `predbat.log` spans versions and restarts.** Count restarts by `Loading .../apps.yaml` → `Predbat: Startup predbat`; one without `Predbat terminating` was an outside kill. The add-on wrapper logs `Shutdown, sleeping 20 seconds before restarting` (GH#5886).
- **`Best charge window` is the prefilled incumbent**; the optimised plan is the later `Raw/Filtered charge windows` lines.
- **Prove an attached dump is the reporter's own** (`soc_kw` and serials at its capture minute against their log); then it beats the issue prose. Numbered logs are overlapping snapshots, not rotation order.
- **Fetching evidence.** Google Drive cannot be fetched by tooling. `user-attachments/files/<id>` downloads with `curl -L`; for an image, WebFetch `user-attachments/assets/<id>`, WebFetch the signed URL it 302s to (~5 min life), then Read the saved `tool-results` file. A new attachment URL can 404 for 10+ minutes.
- **An emailed reply carries no attachment** — GitHub posts the mail body only (tell: a quoted `On <date> ... wrote:` trail). Ask for a browser reply naming the log window wanted (GH#6313).
- **HA history CSV exports cannot prove who wrote a value.** Match value and time against `Wrote X to Y successfully` / `Calling service` in `predbat.log` (GH#5951).
- **HA core's `Referenced entities ... are missing` on each control write** is noise on older builds; fixed in PR #6230 (2026-11-21).
- **Log severity has two readers**: the console prints a quiet line only if it *starts* with error/warn/info; `classify_log_line()` matches anywhere, so "warn" mid-line reaches the web Warnings tab. De-noise a repeating warn by making it Info.
- **"Predbat did not react until ..." usually quotes the latest repeat of a per-cycle line** (`Car N is charging now outside its plan`, `Current SoC X% is less than Target SoC Y`). Grep every occurrence and anchor on the first.
- **A unit test shows what the code does, not what the inverter did**; a flat SoC is not necessarily a stall (1% can be ~10 minutes at 2 kW).
- **Check the report's premise exists** — reports have cited AI-invented settings (GH#4918), unmerged features (GH#4917) and false "expert gated" claims (GH#5237). Grep `config.py`/`APPS_SCHEMA` and read each item's `enable:`.

### Replays and debug dumps

- **Copy `manifest.yaml` into a new worktree before running anything.** It is gitignored; without it `check_install()` fetches the release manifest, fails on any listed file main has dropped, downloads the release over tracked files and exits. Recover: `git checkout -- .`, `git clean -fd apps/predbat`. A/B versions by checking out the old tag in place.
- **Replay-probe pitfalls.** The window list holds both days in one minute-of-day frame (this evening is `1140 <= start < 1440`). `Prediction.__init__` copies ~200 attributes from `base`, so set them first or rebuild it.
- **Dump header traps**: `now_utc:` can carry a YAML anchor (`&id002`), so allow `&idNNN` in text regexes or use a loader, and check for `debug_schema_version` before deciding a file is not a dump. Log stamps are the host's naive local time while the dump's `now_utc` is aware in the configured `timezone`: compare the logged `minutes now`.
- **Dump keying (GH#5509)**: rates, windows and `pv_forecast_minute`/`10`/`90` use absolute minutes of the dump day; `*_step` series and `predict_*_best` minutes from now; `*_today` arrays minutes ago (index 0 = now). Mixing them samples the wrong time, and `.get(minute, 0.0)` hides it. `export_window_best[].target` is not the `export_limits_best[]` level: decode with `export_mode_of()`/`export_target_of()`.
- **A dump-restored inverter keeps attributes added since the dump** — `read_debug_yaml()` overlays the dump onto the live object, so a `getattr(obj, "x", default)` "for old dumps" is dead code (GH#6194).
- **`charge_rate_now`/`discharge_rate_now` are floored to `battery_rate_min`** in `update_status()`, so a nonzero `inverter_battery_rate_min` defeats the balancer's `== 0` held test (GH#5927).
- **Dating a frozen energy series**: the newest non-zero increment of a `*_today`/car array is the last minute it moved; subtract from `now_utc`, not the filename (`predbat_debug_<date>-<HHMM>` names the half-hour slot, ~25 minutes earlier). Two dumps with the same newest increment prove it frozen (GH#6258).
- **`load_forecast_array` / `ML load forecast changed` values are cumulative kWh since local midnight** — the top value is the day's total, not a spike (GH#6259).
- **Trial series**: `self.predict_soc` after a trial holds the nominal scenario, keys ending at `forecast_minutes − 5`; batched trials write neither it nor `car_charging_soc_next`/`iboost_next` (`shape_batch_result()` keeps `result[:11]`), and only a `save="best"` run sets the `predict_*_best` series, so ordering a harness's other runs around it changes only `predict_soc`. Simulated SoC RMS cannot tune battery settings: a changed loss or rate changes the plan. (PR #6410, PR #6329)
- **`prediction_cache`, `prediction_cache_export_end` and `trial_memo` are empty after a plan by design** — `calculate_plan()` ends with `release_caches()` (PR #6384).
- **Ad-hoc replay under the triage permission mode**: env-var prefixes break the allowlist, so add a temporary probe to `run_debug_cases()` gated on a marker file, and revert it.
- **When a golden plan moves**, regenerate `coverage/cases/*.expected.json` and `random_results.json` (`./run_random`) and put the compare table in the PR. `debug_cases` stops at the first failing case and compares only the window/limit arrays. `predbat_debug_agile1.yaml` (25 W rate min, charge freeze and reserve on) is also the random template, so hold/freeze/reserve changes move both (GH#6269).
- **A replay with `prediction_kernel_enable` off is not a neutral baseline**: same plan, but `>> Region optimisation pass width ...` lines differ widely. Compare final windows and metric.
- **A forward replay drifts from live** on logs without `Replay input:` lines and where live re-planned twice in a run. Multi-inverter SoC is the sum of each inverter's SoC line.
- **`Will recompute the plan as it is invalid` is logged on every recompute**; only `Recompute, previous plan is invalid...` means it was. The 8-hourly config refresh adds a run.
- **Dump layout (PR #6386)**: a long numeric series is one flow collection on one line, so never read "line N is minute N" — parse it. Rate tables sit back-to-back; grep each `^rate_` key's bounds.
- **Per-candidate export metrics**: a temporary `TEST_REGISTRY` entry calling `run_single_debug(..., debug=True, redo=True)` writes `Try optimising export window(s) N` lines to `coverage/predbat.log`. On a money-losing plan read the dump's `plan_preclip` first. `--redo` overwrites `high_export_rates` edits.
- **Replays read the flat sorted args below the rate tables** — edit those; CONFIG_ITEMS `value:` fields feed only the changed-items printout. `predbat.plan_html` in `dashboard_values` has the plan's Totals column.
- **A dump taken in Read Only records a working state, not the fault**, and holds only Predbat's own entities, never the helpers a service-template inverter is driven through: ask for HA history and a log with Read Only off.
- **Dump rate fields are kW per minute** (`watts / MINUTE_WATT`): `inverter_limit: 0.11` is 6.6 kW, `export_limit: 1.66665` is the 99999 W "no limit" default. `battery_rate_max_raw` is watts; `reserve`/`reserve_percent` are percentages (GH#3938).
- An attached `apps_live_masked.yaml.txt` is the `/debug_apps_live` dump: `self.args` as resolved, showing which entity each arg bound to.
- **A new object type held on PredBat needs an exact-type `DebugYamlDumper` representer**, or the `object` fallback pickles it into a `!!python/object` tag. Top-level values bypass the dumper, so test it nested (PR #6389).
- **Of the committed cases only `predbat_debug_combine_export1.yaml` carries `!!python` tags** (`MinuteArray`, `array.array`); test a loader change against a post-plan dump (PR #6291).
- **A PredBat attribute named with `_key` is silently left out of every dump** — `is_secret_key()` matches that substring. Rename it, or use `DEBUG_EXCLUDE_LIST` if hiding is intended.
- **A per-inverter helper that keeps a back-reference is absent from the dump by design** — `create_debug_yaml()` skips any inverter member whose `.base` is not None, because YAML walking it would serialise the whole PredBat graph (and write `ha_interface`'s token into a file users attach publicly). A new `Inverter.<helper>` is therefore never dumped and a replay cannot reproduce it; do not "fix" that with a `DEBUG_EXCLUDE_LIST` entry. Use the helper's own log lines and HA history instead. (PR #5027 review)

### Tests and the C++ kernel

- **Do not rebuild the kernel binaries while triaging**: they are committed and CI-built. A `scan_soc_range` count of 0 over a plan means the kernel served it. **A stale local `prediction_kernel_lib.so` does not drop to Python** — `load_kernel()` skips it and loads the committed per-platform `.so`, so a before/after run may compare the same engine. A local build whose ABI/parity match the source is a different matter: it comes first in `kernel_library_candidates()`, ahead of the committed binary. Locally `kernel_parity` prints "kernel tests SKIPPED" and passes; CI sets `PREDBAT_KERNEL_REQUIRED=1` (GH#6269).
- **A fork PR's kernel binaries are never CI-built** — `kernel-binaries` is gated on `head.repo.full_name == github.repository`, so nothing rebuilds the six `.so` files on a fork PR and a re-run never will. `pre-commit` builds a local library from the PR's source and runs the quick suite against that, while `verify_kernel_binary.py` pins the committed x86_64 file and runs only the suites it imports — on main just the parity edge-case and random sweeps. **Read the verifier's head before reporting**: a PR that adds its own suite there and forces the native path (`kernel_already_verified=True`) is verified for that feature on x86_64 when `pre-commit` is green; otherwise its new path is unverified even there, and aarch64, armv7l, i686 and both darwin always are. So say which of those it is, not "the binaries are unverified". Read the ABI/parity counters in the diff and recommend a same-repo branch, and name who built them — but **that `origin/main..HEAD` range is unreliable on a shallow clone** (this one is): grafted parents leave main's own commits inside it, and `--no-merges` hides the merge that wrote the file. Compare `git rev-parse HEAD:<path>` with `origin/main:<path>` and read `git log -3 --format='%h|%an|%s' HEAD -- <path>` with merges included. `github-actions[bot]` is fine, any other author is the finding; a fork PR that merges main rebuilds in the merge commit, which is normal. (PR #6209 review 2026-12-20; PR #5429, PR #4598, PR #5953 reviews)
- **Kernel ABI/parity counters collide on merge** — two PRs bumping N→N+1 must renumber to the next free value in both `prediction_kernel.cpp` and `.py`, take main's `.so` files and let `kernel-binaries` rebuild. Identical bumps auto-merge silently and accept a binary built for neither; check `origin/main`'s defines (ABI 16 / parity 28, confirmed 2026-12-23).
- **Python `struct`'s `@` format pads interior fields but not the tail** (`calcsize("@ic")` is 5, C has 8); `prediction_kernel.py` checks size and every field offset against ctypes (PR #6111).
- **A standalone `import config` dies with `cannot import name 'APPS_SCHEMA'`** (circular import); `import predbat` first.
- **New kernel context arrays need `ContextStore` copies**; a missing one gives wrong values, not a crash.
- **`TestHAInterface` implements `call_service` itself**, so only the `hainterface_*` tests run the real `HAInterface.call_service()`, against `tests/test_hainterface_common.MockBase`. Extend that double rather than adding `getattr` guards.
- **The mock returns `None` on its default path** (`service_store_enable` is off) and `call_service_template()` records `last_service_hash` only when every call was accepted, so on the default path no record is stored, each identical call is re-issued and the `Skipped service ... as it was previously called` branch is never reached — a repeated-service test proves nothing there. Turn `service_store_enable` on to assert call counts. (PR #5027 review)
- **A test that resets `base.last_service_hash` with `pop("charge")`/`pop("discharge")` resets nothing** — since #6835 it is keyed by `Inverter.service_hash_key(domain)`, so the second identical call is deduplicated and the expected stop goes missing with no merge conflict. Pop the keyed name or clear the dict. (PR #6343)
- **An `inverter:` block in a test mutates the module-level `INVERTER_DEF` row** and leaks into later tests. Use a unique custom type and `INVERTER_DEF.pop()` it in a `finally`, as `test_custom_inverter_def_drops_rate_step` does.
- **Kernel window clipping: use `run_multi_split_parity_tests`**; the older sweep only splits in two. `PkScratch` keeps capacity between jobs, so an overrun can pass on a second run — make the suspect case the first job on a fresh thread (PR #6352).
- **Kernel and Python can choose equal-scoring but different plans**; kernel scalars are pre-rounded to 4dp and it ignores the levels pass's coarse `step=30` mode.
- **Export instructions are `(mode, target, power)` tuples with a permanent legacy decode of bare numbers** (99.0 freeze, ≥100 idle); pin both forms in tests (GH#5997).
- **`--test`/`-k` resolve through `TEST_REGISTRY`**; an unknown name fails with `Test '<name>' not found`. A serial run stops at the first failure; under `--jobs` the failing worker stops, others continue, and unassigned tests are reported as `never ran`. So "passed N tests" in a PR does not mean the rest of the registry ran — check it and run the later ones by name, and when a change alters a helper's return contract grep the test tree for direct callers, since a registered module can still encode the old one. (PR #6300 review)
- **Slow CI: read step timings first** (`gh run view <id> --json jobs`). YAML costs ~1 s per MB; use `sys._getframe()`, not `inspect.stack()`.
- **A green test can be vacuous.** `tests/network_guard.py` fails any non-loopback connect; a WARN-and-return-False skip still counts as a pass (`run_nordpool_test()` on a failed download). Fixtures can encode the bug (flat rates, identical inverters, zero-iteration loops); a log-grep "not called" check is vacuous on a stub; window asserts must check `start < end`. So is a hand-built bindings test for a component's discovery opt-in — the machinery predates the opt-in, so drive it through the real component and `CoordinatorHarness`.
- **`test_plan_state_covered` scans `calculate_plan()` and the methods named `optimise*` only** — plan state assigned in any other helper is invisible to it and to `COMPARE_PLAN_STATE`, so a comparison or saving-plan run leaks it into the live plan while the test stays green. Publishing and selector writes from such a helper are worse, because `api_select_update()` persists them. (PR #6326 review, 2026-12-23)
- **Tests failing in one dev container only**: Sigenergy's `asyncio.all_tasks()` checks need Python ≥3.12, the owner-gate tests jq ≥1.7 (the devcontainer pins both).
- **A test that starts a real web component must stop it in a `finally`**, or the runner hangs (exit 143).
- **An `is_entity_id()` guard cannot be proved by return value** — `get_state_wrapper()` and the mock already return the default for a non-entity id. Assert on the `is a fixed value, not an entity id` warn (PR #6480).
- **Reading an entity's state proves nothing about publishing in a `run_<area>_tests()` loop** — `TestHAInterface.dummy_items` is never cleared between tests. Record `dashboard_item` calls (PR #6482).
- **`'TestMCPServer' object has no attribute 'api_started'` on an unrelated PR is a race** in the MCP auth test (fixed 50 ms sleep after `__new__` + `initialize()`). Re-run (PR #6479 CI).
- **A red run with the whole fix stashed proves only the first new case can fail** (modules stop at the first failure); re-apply the fix piece by piece (PR #6335).
- **Stub shapes.** Prefer `Cls.__new__` plus explicit `base`/`log`/`prefix`/`args` over `ComponentBase.__init__`, which aliases live `base.args`. A MagicMock `base` passes `getattr(base, hook, None) is not None`. An `Inverter.__new__` stub skips `refresh_config()`, so a new `inv_*` attribute needs a class-level default beside `inv_write_max_retry`.
- **A component writing a new `self.base.<attr>` breaks its standalone CLI silently** — add it to `mock_base.MockBase` too (PR #6476).
- **`self.base.set_read_only` is `True` until the first `update_pred()`**; read `get_arg("set_read_only")`. `gecloud.py` and `gateway.py` still read the attribute first.
- **`run_execute_test()` scenarios inherit fleet state**: `total_inverters` is the last scenario's, and `reserve=` is fleet kWh divided by it.
- **An execute test asserting a target write must check every write** — use `battery_target_calls` / `assert_battery_target_freeze=` (PR #6504). Only an in-window scenario such as `charge_freeze_no_pause` proves the freeze flag.
- **Car-slot dicts are mutated in place** by `yesterday_reconstruct_car_slots()` and `dynamic_load_car_check()`; the deep copy in `calculate_yesterday()` is a backup, not a shield.
- **A batched trial must own every window dict it moves** — the first `handle.get()` flushes the batch and only limits are copied at launch, so `optimise_swap_export` needs `clone_windows()` per trial (PR #6327).
- **A billing test on the real `my_predbat` must pin `plan_random_delay = 0`** (`coverage/apps.yaml` sets it), as `test_octopus_run_publishes_billing` does.
- **`reset_inverter()` (`tests/test_infra.py`) moves the test clock to noon** — set clocks after it.
- **`if 0:` blocks never count against coverage** (compiled away); don't write tests for them.

### Clocks and time

- **`midnight_utc` and `now_utc` are local time** (also in `ComponentBase` and `now_utc_exact`). Use `.astimezone(timezone.utc)` before a `Z` suffix or an API window; test with a BST date (GH#5572, GH#5693).
- **`midnight_utc` keeps the current UTC offset**, so on a clock-change day it is an hour off real local midnight (a local-midnight rate source lands at minute 60 on the spring day, GH#3688).
- **A "clock moved back" guard on `now_utc` deltas cannot fire on DST** — it only sees host clock jumps; a changeover shows as `minutes_now` disagreeing with elapsed time (PR #6233).
- **`HAInterface.get_history()` does not normalise its times** — a naive `now` from an injected clock raises `can't subtract offset-naive and offset-aware` and the history cache silently stops refreshing (PR #6481).
- **Build test dates from Predbat's clock** (`my_predbat.midnight_utc`) and pin both clocks; storage-cache expiry uses the real clock.
- **`create_predbat()` pins `now_utc` to noon of the real day** (`FIXTURE_MINUTES_NOW`) while `now_utc_real`/`midnight_utc` follow the host: a stub with absolute dates goes red from a fixed date, and wall clock minus `now_utc` is negative in the morning. Pin `now_utc` and restore it in a `finally` (PR #6245, PR #6674).
- **`minutes_now = 0` hides time-of-day bugs**.
- **`timedelta.seconds` wraps into [0, 86399]** — use `abs((a - b).total_seconds())`.
- **`strptime_aware()` raises on a string with no offset**, so naive handling after a `%z` parse is dead code.
- **`HAHistory` lags up to 2 minutes and smoothing back-fills the gap**; count only the uncounted delta.
- **A long cycle executes on its start clock** — `execute_plan()` uses the cycle's `minutes_now`, so a slot opening during a 10-minute cycle starts at the next 5-minute run. `now_utc` is rounded down to `PREDICT_STEP`, so `now 08:50` logged at 09:02 is not clock skew (GH#6358, draft PR #6461).

### Reading the code

- **`getattr(component, "x", default)` is justified only for an attribute set after construction** — `ComponentBase.__init__` calls `initialize()`.
- **`self.base.args` holds Predbat's own dummy entity ids.** Use `user_configured_entity()`. `refresh_config()` re-reads inverter config every cycle.
- **A `predbat_` entity id does not mean Predbat owns it** — the kostal/fronius/victron/anker_x1 templates bind user helpers. Match exact `config_index[name]["entity"]` ids (GH#6266).
- **`inverter_source_active()` is fleet-wide** (asks the component registry); `create_missing_arg()` pads other inverters' slots with `None`.
- **`re:` arg values are full-matched**; with a capture group the value becomes group 1 (hence `re:( ... )`). On a list or dict arg `matched` is always `True` (GH#5931).
- **`templates/solis_local.yaml`'s slug group `(_[a-z0-9]{2}[a-z0-9]{1,6})?` cannot match a name with `_`** (`sensor.solis_s6_eh1p_...`): `unable to match ... now will disable`, `load_today` disabled. Open PR #6088.
- **Sign conventions.** `grid_power` is negative on import; `battery_power` is positive while discharging.
- **`inverter_limit` is compared as DC-side throughput** in `get_total_inverted()`, despite the "AC limit" comment. Step series are keyed from `minutes_now`, `rate_*` dicts from midnight (PR #6456).
- **Component entity events run on the caller's loop** (plan thread, HA socket or web); anything bound to the component's loop must go through `ComponentBase.on_component_loop()`.
- **`set_arg(arg, None, index=i)` deletes the whole key.** Rewrite the list with that entry `None`.
- **`args_from_apps_yaml` holds the raw `re:` patterns**, before `auto_config()` resolves them.

### Docs

- **A docs caveat can outlive its bug** — `docs/output-data.md` still says `predbat.load_energy_predicted` is wrong under Load ML, fixed long ago by `apply_load_ml_forecast_history()`. `git blame` an NB before repeating it (GH#4523).
- **Docs yaml fences are unvalidated.** `yaml.safe_load` each one; mis-indented keys parse silently (GH#5479).
- **The kernel parity contract lives in `developing.md`, `apps-yaml.md` and the `kernel_parity` docstring.** `apps-yaml.md` still says "bit-for-bit identical"; the tests allow `1e-6` and one unit in the 4th decimal.
- **A setting can be documented twice** — a key bullet (e.g. `apps-yaml-inverter.md`) and a `### <Display Name>` section (e.g. `apps-yaml-advanced.md`).
- **Feed-in-first is a per-type opt-in** (`support_feedin_first`: seven `INVERTER_DEF` types plus the DEYE, Fox, SolaX, Solis and Sunsynk components); `test_support_feedin_first_is_opt_in` is canonical.
- **`binary_sensor.predbat_running` is HA Supervisor's per-add-on sensor**, disabled by default.
- **Inverter templates.** An unknown `inverter_type` needs no code. `battery_min_soc` reaches the plan only through the reserve chain. Without a freeze service a charge freeze falls back to `charge_stop_service`, an export freeze to `discharge_stop_service`. A `template:` sensor's id comes from `name:`.

### Reviewing PRs

- **A clean auto-merge can still be a semantic conflict** (main's import list with the branch's call sites; identical counter bumps). Run the full `run_pre_commit`, and check whether the fix is already on main.
- **A "convert every call site" PR can miss a site `main` added while it was open** — the branch's later merge of main pulls the new caller in unchanged, and because it runs later in the cycle it silently re-derives what the PR just made per-item. Grep every caller of the helper *after* merging main, not just the ones in the diff, and check what runs after it in the cycle. (PR #6432 review)
- **A `docs(debug-journal)` fold cut from an old base**: rebase and re-apply its bullets; never take the branch's file, which deletes everything merged since. The daemon archives queue candidates once the fold PR is open (PR #6334).
- **Check merge state before reviewing, and read the diff against the merge base** — the review checkout shows the PR's own tree, so a `CONFLICTING` PR looks clean in it: ask `gh pr view --json mergeable,mergeStateStatus`, then `git merge-base origin/main HEAD` on its own (it prints the SHA), `git diff <sha> origin/main --stat -- <the PR's paths>` for what main has moved, and `git show origin/main:<path>` for the exact hunk context. It doubles as the supersession check: the same lines may have landed on main through another PR.
- **A two-dot `git diff origin/main HEAD` on a PR that has merged main lists main's newest work as deletions** — the head is a merge whose second parent is main as it stood then, not today's, so the tree-to-tree diff also contains every commit main has gained since (38 files instead of 15 on #6317). Name that parent (`git log --format=%P -1 HEAD`) and diff against it before reporting "this PR reverts main"; `gh pr diff` already diffs against the merge base. Also read `origin/main`'s shared helpers before trusting a test the PR adds. (PR #6317 review, 2026-12-20)
- **A test file importing `pytest` breaks the whole suite** (not installed; the registry imports every module). In a module run directly, a mid-file `unittest.main()` hides the classes below it (PR #6419).
- **Stacked-PR squashes.** A stacked PR shows MERGED when squashed into its base: check `git merge-base --is-ancestor <mergeCommit> origin/main`. If cut before late fixes to its parent, `gh pr diff` shows them reversed (PR #6391).
- **A review's `commit_id` is the head at submission.** Compare with `headRefOid`. Bot reviews post as COMMENTED and satisfy no approval gate.
- **Fork PRs can carry pasted truncation banners**: `grep` the head tree for `truncated output`.
- **CI runs `--quick` with `PREDBAT_KERNEL_REQUIRED=1`**; its blind spot is the eight `[slow]` tests (`unit_test.py --list`). `run_pre_commit` runs `--quick` too, so marking a test slow drops it from both gates.
- **interrogate and flake8 run nowhere** (no hook, no CI step), whatever CLAUDE.md says; missing docstrings are not a finding.
- **GitNexus is indexed from main**: on a PR branch read `detect_changes()` as "which files". An `impact()` with an empty uid can inflate callers (158 for `find_battery_size`, one real); confirm by search.
- **Re-running `/pr-review` on an unchanged head duplicates the review**; post `comments: []` instead.
- **A closing keyword before a reference closes it on merge** (`(fix #4756)` in PR #6452's body). Backtick it; the daemon's `defuse_closing_keywords` covers the journal PR only (PR #6460).

### GitHub and tooling

- **`gh issue list --search` without `--repo` searches all of GitHub.** Pass `--repo springfall2008/batpred`, distrust an empty result, and search one plain keyword at a time.
- **`gh api` permission rules match literal prefixes**: put flags after the endpoint. Events come back oldest-first.
- **`\s` inside a bracket expression is not whitespace in grep** — `[\s,]` matches a backslash or `s`, so a Python-style pattern can return zero matches. Use `[[:space:]]`.
- **Triage permission-mode routes.** Read a branch file with `git fetch` plus `git show <branch>:<path>`. Plain `git` from the repo directory only (`-C` and `cd` elsewhere are refused), and the `cd` must be its own call: a `cd <dir> && git ...` compound is refused as a whole. If `git fetch` is denied, WebFetch `https://api.github.com/repos/<owner>/<repo>/commits/main`.
- **Kraken (EDF/E.ON) issues have no component label.** Do not guess `Octopus`.
- **`owner-gate` "Expected — Waiting" after it passed**: the gate posts an `owner-approval` commit status outside any check suite. Read `/commits/<sha>/statuses`; a new head or admin merge clears it.
- **`/commits/<sha>/check-runs` defaults to `filter=latest`** — pass `filter=all`. Rulesets are readable without admin: `gh api repos/springfall2008/batpred/rulesets`.

## What belongs here, and what does not

The journal is for what a future triage run would otherwise have to rediscover. Test every entry with one question: would it save time on a **different** issue?

- **Keep: techniques and traps.** How to replay a dump (`--redo`), test-order pollution, stale kernel binaries. These apply to every investigation.
- **Keep, tightly: durable facts about a device or API.** One line, no story.
- **Keep, short and dated: findings that explain a class of report.** Give the issue or PR number and the date, say how it was verified, and word it as "look here first", so the reader confirms it against the code.
- **Drop: per-issue narrative.** What was tried, what the fix was, why alternatives were rejected — that belongs in the PR and the issue.
- **Drop: file paths and line numbers.** They drift with every merge. Point at a function, a config item or a log line instead. Naming a file is fine when the file is the subject (`apps.yaml`, a template, a test to run).

Write each entry in the same shape: the **symptom** (the log line verbatim, or what the reporter sees), the **fact or mechanism**, and **where to start looking**. Then add the issue or PR number, and the date if it is a bug.

Entries go stale, so retire them:

- When the code an entry describes has changed, correct or delete it. Do not leave it marked as stale.
- Once a fix has shipped, cut the entry down to what a reader holding an older log needs ("fixed in PR #N"). After about six weeks, delete it unless the mechanism is still a trap.
- Prefer sharpening an existing entry over adding a second one.

Keep it small. Every triage, review and journal-update run reads this file end to end, and at 730KB it cost them most of their turns. One fact per bullet, a few hundred characters at most. If an area's notes grow past about 3KB, consolidate them rather than adding more.

A fold that only adds loses this race: the daily queue is 15 candidates, worth roughly 5–7KB, so every fold has to retire at least as much as it adds — merge bullets that describe the same mechanism, cut a fixed bug once its PR is about six weeks old, and drop the narrative of what was tried.

## Adding to this file

When an investigation turns up something that passes the test above, add a bullet under the right heading: the area under "Per-integration notes", or the topic under "Symptom → first place to look". Keep it short, name a function or config item rather than a file or line, and cite the issue number so the next reader can check the original.

If you are running under the triage bot you cannot edit this file directly — the clone is `reset --hard` before every flow. Write the finding as a single markdown file in the queue directory named in your system prompt instead; the `/journal-update` flow folds the queue in once a day, re-checking each candidate against current `main` first, and opens a PR for a maintainer to merge.

Whichever route you take, the bar is the same and it is not "interesting": record what you **verified**, say how you verified it, and keep anything you merely suspect explicitly marked as suspected. A wrong entry here is worse than a missing one — every later run trusts this file, so a confident mistake ends up in a comment posted to a real reporter. Correcting or deleting a stale entry counts as much as adding one.
