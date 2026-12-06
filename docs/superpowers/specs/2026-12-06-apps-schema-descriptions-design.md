# apps.yaml setting descriptions live in APPS_SCHEMA

Follow-up to PR #5393 (modern web UI), which merged on 6 Dec 2026 as `67ef6180`. Branch `feat/apps-schema-descriptions`, cut from `main` at that commit.

## Why

#5393's `apps.yaml` editor shows a description for each setting. Most of that text lives in `web.py`:

- 163 entries in `APPS_SCHEMA_DESCRIPTIONS`
- 95 more built from `INTEGRATION_SETTING_DESCRIPTIONS` templates
- generic filler for the 76 keys that neither covers ("Configuration value used by Predbat for …")
- hand-written schema entries for 15 keys that are missing from `APPS_SCHEMA`

Someone adding a key to `APPS_SCHEMA` in `config.py` gets no prompt to describe it. The editor quietly shows filler text instead. `CONFIG_ITEMS` already keeps its descriptions in `config.py`, and `APPS_SCHEMA` should do the same.

## Goals

- Every `APPS_SCHEMA` entry in `config.py` carries its own literal `description` string.
- A test fails when any `APPS_SCHEMA` key has no description, or has an empty one.
- `web.py` keeps no description text for `apps.yaml` keys. `build_apps_json_schema` reads `spec["description"]` and nothing else.
- The 13 real `apps.yaml` keys the PR hand-writes in `web.py`, which are absent from `APPS_SCHEMA` and are read by engine code, are added to `APPS_SCHEMA`:
  - `grid_power`
  - `auto_restart`
  - `charge_limit_enable`
  - `discharge_target_soc`
  - `battery_temperature_history`
  - `battery_temperature_charge_curve`
  - `inverter_clock_skew_start`, `inverter_clock_skew_end`, `inverter_clock_skew_discharge_start`, `inverter_clock_skew_discharge_end`
  - `octopus_saving_session`
  - `octopus_free_session`
  - `metric_standing_charge`
- `geserial` and `geserial2` are also hand-written in `web.py`. No code reads them: they are substituted into entity names. They are added to `APPS_SCHEMA` as plain strings, unless the builder finds that validating a substitution placeholder is wrong. In that case they keep a `web.py` entry, the one exception, with a comment saying why.

## Non-goals

- Changing what any description says beyond moving it. The 163 table entries and the 95 expanded templates keep their current wording.
- The `CONFIG_ITEMS` descriptions, which are already in the right place.
- The other #5393 follow-ups: the stored `/ui/` preference, and the hand-written `module`, `class`, `dependencies`, `prefix`, `timezone` and `template` entries. Those six are AppDaemon and file-level keys, not Predbat settings, so they stay in `web.py`.

## Anti-goals

- **A new validation warning on a correctly configured install.** Each added key's `type`, `sensor_type`, `entries` and `modify` must match how the shipped `templates/*.yaml` use it and how the code reads it.
- **A schema flag whose only purpose is to skip validation.** Option C was rejected.

## Approaches considered

- **A, chosen:** add the 13 missing keys to `APPS_SCHEMA` in this PR, as their own commit, and say in the PR that startup validation now covers them. Nothing is left in `web.py`.
- **B:** move only the descriptions, and leave the 13 keys hand-written in `web.py` for a later PR. Rejected, because the descriptions would still live in two places.
- **C:** put the 13 keys in `config.py` with a skip-validation flag. Rejected, because it adds a schema option whose only job is to dodge validation.

## Design

1. **Move the descriptions.** For every `APPS_SCHEMA` key, write the description `_apps_schema_description()` returns today into `config.py` as a `"description"` field. Generate this mechanically from the running code, so the wording is preserved exactly. Integration templates are expanded into literal text.
2. **Replace the filler.** The 76 keys that get filler today get real descriptions, written from `docs/apps-yaml.md` and the code that reads each key. Each description is one or two sentences, in British English, in the style of the existing entries.
3. **Add the missing keys.** Add the 13 keys, plus `geserial` and `geserial2` (see Goals), to `APPS_SCHEMA`, with the hand-written `web.py` descriptions and types checked against the templates and the reading code. Run `validate_config` over every `templates/*.yaml` before and after. The added keys must produce no new warnings.
4. **Simplify `web.py`.**
   - Delete `APPS_SCHEMA_DESCRIPTIONS`, `INTEGRATION_SETTING_DESCRIPTIONS` and `_apps_schema_description`.
   - Delete the 15 hand-written key entries.
   - Keep `INTEGRATION_NAMES` only if something else uses it.
   - `build_apps_json_schema` sets `value_schema["description"] = spec["description"]`.
   - Un-nest the `CONFIG_ITEMS` loop, which is mis-indented inside the `APPS_SCHEMA` loop and so runs once per key (344 times).
5. **Tests.**
   - **Every key described:** every `APPS_SCHEMA` key has a non-empty string `description`.
   - **The editor schema matches:** `build_apps_json_schema()` gives every `APPS_SCHEMA` key the description from `config.py`.
   - **Validation is unchanged:** a `validate_config` regression over the shipped templates.

## Constraints

- Branch from `main` at `67ef6180`, which includes #5393. The PR targets `main`.
- `config.py` grows by about 350 short lines. Black's line length is 256, and long descriptions stay on one line.
- British English spelling, checked by cspell.

## Left to the builder

- The exact type for each added key, from the evidence in the templates and the code.
- The wording of the 76 new descriptions.
- Whether `INTEGRATION_NAMES` survives.
