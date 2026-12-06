# apps.yaml setting descriptions in APPS_SCHEMA: implementation plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Every `apps.yaml` setting's editor description lives on its `APPS_SCHEMA` entry in `config.py`, and a test catches a key added without one.

**Architecture:**
- `build_apps_json_schema()` in `web.py` stops inventing text. It reads `spec["description"]` from `APPS_SCHEMA`.
- The 15 keys `web.py` hand-writes today join `APPS_SCHEMA`, so startup validation now covers them.
- Descriptions are moved into `config.py` by a one-off script. The script is not committed, and it preserves the current wording exactly.

**Tech stack:** Python 3, Predbat's own test runner (`unit_test.py` `TEST_REGISTRY`), black (line length 256), cspell (en-GB).

**Spec:** `docs/superpowers/specs/2026-12-06-apps-schema-descriptions-design.md`

**Branch:** `feat/apps-schema-descriptions`, in the worktree `/Users/treforsouthwell/batpred2-apps-schema-desc`. It is cut from `main` at `67ef6180`, the #5393 merge. Tests run from `coverage/`, with the venv at `/Users/treforsouthwell/batpred2/coverage/venv` (symlink it as `coverage/venv` and remove the link before committing). Save test output to a file, then grep the file.

## Global constraints

- **Wording:** keep the existing description text word for word. New text is only for the 76 keys that get filler today.
- **Spelling and style:** British English, one or two sentences, in the style of the existing entries.
- **Docstrings:** 100% coverage. Every new function and test gets one.
- **Line length:** black 256 and flake8 250. A long description stays on one line.
- **Out of scope:** `CONFIG_ITEMS` descriptions, the six AppDaemon and file-level keys in `web.py` (`module`, `class`, `dependencies`, `prefix`, `timezone`, `template`), and the stored `/ui/` preference.
- **Before editing a symbol:** run GitNexus `impact` on it. Before committing, run `detect_changes`. The index predates #5393, so `build_apps_json_schema` may be missing from it. If so, say so and use `grep` for callers.

## Review focus

1. **An install whose `re:` lookup for `octopus_saving_session`, `octopus_free_session` or `metric_standing_charge` matches nothing.** Most users have no Octopus integration. `resolve_arg_re` deletes unmatched args before validation (`userinterface.py:1934`), so no warning is expected. Task 1 pins this.
2. **A user who sets `metric_standing_charge` to a plain number, such as `0.45`, instead of an entity.** The code reads it with `get_arg`, so a number must stay valid. Task 1 pins this.
3. **An offline Octopus event entity whose state is `unknown`.** It must not warn, so the Octopus and standing-charge keys use `transient_ok`. Task 1 pins this.
4. **A single-inverter GivTCP user with one entry for `charge_limit_enable` and `discharge_target_soc`, and a two-inverter user with only one.** The second case must not warn, so both keys use `optional_entries`. Task 1's template test covers the first case. Step 1 below adds the second.
5. **`inverter_limit_override`, the one key in both `APPS_SCHEMA` and `CONFIG_ITEMS`.** The `CONFIG_ITEMS` description wins in the editor, as it does today. Task 3 pins this.

---

### Task 1: Add the 15 hand-written keys to APPS_SCHEMA

**Files:**
- Modify: `apps/predbat/config.py`, the `APPS_SCHEMA` dict, which starts at about line 2967. Put each key next to its relatives: `grid_power` near `load_power`, the clock skews together, the Octopus keys near `octopus_intelligent_slot`.
- Create: `apps/predbat/tests/test_apps_schema_descriptions.py`
- Modify: `apps/predbat/unit_test.py`. Add the import and a `TEST_REGISTRY` row next to `("validate_config", ...)`.

**Interfaces:**
- Produces: `ADDED_KEYS`, a tuple of the 15 names, at module level in the test file, and `run_apps_schema_descriptions_tests(my_predbat) -> int`, which returns the number of failures. Tasks 2 and 3 add sub-tests to this file and call them from the same `run_` function.
- Registry row: `("apps_schema_descriptions", run_apps_schema_descriptions_tests, "APPS_SCHEMA descriptions and added-key validation", False)`

Each key's spec is below. Check every one against the code that reads the key before you commit (`grep -n '"<key>"' apps/predbat/*.py`). If the code contradicts a type, follow the code and say so in the commit message. Each description is the hand-written text currently in `build_apps_json_schema()` in `web.py`, copied verbatim.

| Key | Spec (plus `"description"`) |
|---|---|
| `grid_power` | `{"type": "sensor\|sensor_list", "sensor_type": "float", "transient_ok": True}` |
| `auto_restart` | `{"type": "dict_list"}`. Check that `docs/apps-yaml.md:3147`'s example passes. If a single dict is also accepted at runtime, use `"dict\|dict_list"`. |
| `charge_limit_enable` | `{"type": "sensor_list", "sensor_type": "boolean", "modify": True, "entries": "num_inverters", "optional_entries": True}` |
| `discharge_target_soc` | `{"type": "sensor_list", "sensor_type": "float", "modify": True, "entries": "num_inverters", "optional_entries": True}` |
| `battery_temperature_history` | `{"type": "sensor\|sensor_list", "sensor_type": "float", "transient_ok": True}` |
| `battery_temperature_charge_curve` | `{"type": "int_float_dict"}` |
| `inverter_clock_skew_start`, `_end`, `_discharge_start`, `_discharge_end` | `{"type": "integer"}` |
| `octopus_saving_session`, `octopus_free_session` | `{"type": "sensor", "sensor_type": "string", "transient_ok": True}` |
| `metric_standing_charge` | `{"type": "sensor", "sensor_type": "float", "transient_ok": True}` |
| `geserial`, `geserial2` | `{"type": "string"}` |

- [ ] **Step 1: Write the failing tests in `test_apps_schema_descriptions.py`**
  - `test_added_keys_in_schema()`: every name in `ADDED_KEYS` is in `APPS_SCHEMA`.
  - `test_templates_validate_added_keys(my_predbat)`, which covers every shipped template:
    - Load each `templates/*.yaml` with a `yaml.SafeLoader` subclass that maps any `!tag` to `None`.
    - For each app dict and each `ADDED_KEYS` key it sets, seed `ha_interface.dummy_items` for every string element containing a `.`. Use a state that is valid for the first token of the key's `sensor_type`: `float` → `"1.5"`, `integer` → `"1"`, `boolean` → `"on"`, `string` → `"on"`.
    - Then run `validate_config()` with that key, plus the template's `num_inverters` and `num_cars` (default 1), and expect the key to be absent from `arg_errors`.
    - Restore args and states the way `_run()` in `tests/test_validate_config.py` does: in place, never by reassigning `args`.
  - `test_added_keys_edge_cases(my_predbat)`, one case for each review-focus item:
    - an unmatched `re:` value for `octopus_saving_session`, resolved through `resolve_arg_re`, leaves the key out of `args` and out of `arg_errors`;
    - `metric_standing_charge: 0.45` is clean;
    - `octopus_saving_session` pointing at an entity whose state is `"unknown"` is clean;
    - `num_inverters: 2` with a one-entry `charge_limit_enable` is clean;
    - `inverter_clock_skew_start: "abc"` is in `arg_errors`, which proves validation now runs for these keys.

- [ ] **Step 2: Run the tests and see them fail**
  Run: `cd coverage && ./run_all --test apps_schema_descriptions > /tmp/t1.log 2>&1; grep -n "ERROR\|PASSED\|FAILED" /tmp/t1.log`
  Expected: FAILED, with `test_added_keys_in_schema` reporting the 15 missing keys.

- [ ] **Step 3: Add the 15 entries to `APPS_SCHEMA`**, with the specs and descriptions from the table above.

- [ ] **Step 4: Run the tests and the existing validator tests**
  Run: `./run_all --test apps_schema_descriptions --test validate_config --test validate_config_retry --test web_power_flow > /tmp/t1.log 2>&1; grep -n "ERROR\|PASSED\|FAILED" /tmp/t1.log`
  Expected: all PASSED. If a template fails, fix the spec, not the test, unless the template itself is wrong. Report any template you change.

- [ ] **Step 5: Commit**
  Message: `feat(config): add 15 apps.yaml keys the editor described but APPS_SCHEMA lacked`. The body should say that startup validation now covers these keys.

### Task 2: Move every description into APPS_SCHEMA

**Files:**
- Modify: `apps/predbat/config.py` (`APPS_SCHEMA` entries)
- Modify: `apps/predbat/tests/test_apps_schema_descriptions.py`
- Scratch, not committed: `/private/tmp/claude-501/s/938569851470/scratchpad/apps_desc_snapshot.json` and the codemod script

**Interfaces:**
- Consumes: `ADDED_KEYS` and the registry row from Task 1.
- Produces: `APPS_SCHEMA[name]["description"]`, a non-empty `str`, for every key. Task 3 reads only this field.

- [ ] **Step 1: Write the failing tests**
  - `test_every_key_described()`: every `APPS_SCHEMA` spec has a `description` that is a `str` of at least 24 characters after stripping.
  - `test_no_filler_descriptions()`: no description starts with any of the five filler openings `_apps_schema_description` produces today:
    - `"Home Assistant entity or list of entities supplying "`
    - `"Controls whether Predbat uses the "`
    - `"Structured apps.yaml configuration for "`
    - `"Ordered apps.yaml values for "`
    - `"Configuration value used by Predbat for "`

- [ ] **Step 2: Run them and see them fail**
  Same command as Task 1, Step 2. Expected: FAILED, listing about 330 undescribed keys.

- [ ] **Step 3: Snapshot today's text**
  With the Task 1 tree, import `web` and write `{name: web._apps_schema_description(name, spec) for name, spec in APPS_SCHEMA.items() if not spec.get("description")}` to the snapshot JSON. Record which names came back starting with a filler opening. There should be about 76.

- [ ] **Step 4: Codemod the snapshot into `config.py`**
  - Use `ast` to find each key's value `Dict` node inside the `APPS_SCHEMA` assignment.
  - Working from the last node to the first, insert `"description": <json.dumps(text, ensure_ascii=False)>` before the dict's closing brace. Add a separating `, ` when the dict is non-empty.
  - Then run black on `config.py`.
  - Check: `git diff --stat` shows only `config.py`, and re-importing `config` gives the same keys and the same non-description fields as before. Compare the dicts with `description` removed.

- [ ] **Step 5: Replace the filler**
  For each filler name, write a real description from `docs/apps-yaml.md` and the code that reads the key.

- [ ] **Step 6: Run the tests**
  Run: `./run_all --test apps_schema_descriptions --test web_power_flow --test web_functions > /tmp/t2.log 2>&1; grep -n "ERROR\|PASSED\|FAILED" /tmp/t2.log`
  Expected: all PASSED.

- [ ] **Step 7: Check spelling, then commit**
  Run `pre-commit run cspell --files apps/predbat/config.py`. Add genuine product or vendor words to `.cspell/custom-dictionary-workspace.txt`. Commit with the message `refactor(config): every APPS_SCHEMA entry carries its own description`.

### Task 3: Make `build_apps_json_schema` read only the schema

**Files:**
- Modify: `apps/predbat/web.py`:
  - delete `APPS_SCHEMA_DESCRIPTIONS` (about line 267), `INTEGRATION_SETTING_DESCRIPTIONS` (about line 448) and `_apps_schema_description` (about line 493);
  - delete `INTEGRATION_NAMES` (about line 434) if `grep -n INTEGRATION_NAMES apps/predbat/*.py` shows no other user;
  - rework `build_apps_json_schema` (about line 521).
- Modify: `apps/predbat/tests/test_apps_schema_descriptions.py`
- Modify: `docs/developing.md:643`. Add to the `config.py` row that each `APPS_SCHEMA` entry carries the `description` shown in the `apps.yaml` editor, and that a test requires one.

**Interfaces:**
- Consumes: `APPS_SCHEMA[name]["description"]` from Task 2.
- Produces: `build_apps_json_schema() -> dict`, with an unchanged return shape.

- [ ] **Step 1: Write the failing tests**
  - `test_editor_schema_uses_config_descriptions()`: for every `APPS_SCHEMA` name, `build_apps_json_schema()["$defs"]["predbatApp"]["properties"][name]["description"]` equals `APPS_SCHEMA[name]["description"]`. The exception is a name that is also a `CONFIG_ITEMS` item with its own `description`, today only `inverter_limit_override`, where it equals the `CONFIG_ITEMS` text.
  - `test_web_holds_no_apps_descriptions()`: `web` has none of the attributes `APPS_SCHEMA_DESCRIPTIONS`, `INTEGRATION_SETTING_DESCRIPTIONS` or `_apps_schema_description`.

- [ ] **Step 2: Run them and see them fail**
  Expected: FAILED on `test_web_holds_no_apps_descriptions`. The first test may already pass.

- [ ] **Step 3: Rework `build_apps_json_schema`**
  - The hand-written `properties` dict keeps only `module`, `class`, `dependencies`, `prefix`, `timezone` and `template`.
  - The `APPS_SCHEMA` loop sets `value_schema["description"] = spec["description"]`.
  - Move the `for name, item in config_by_name.items():` loop out to function level, after the `APPS_SCHEMA` loop finishes. It is mis-indented inside that loop today, and the CONFIG_ITEMS values it writes stay the same.
  - Delete the three description helpers, and `INTEGRATION_NAMES` if unused.

- [ ] **Step 4: Check the editor schema is otherwise unchanged**
  - Before Step 3, dump `json.dumps(build_apps_json_schema(), sort_keys=True)` to scratch from the Task 2 tree. Dump it again after.
  - Diff the two after removing every `description` field.
  - Expected: no differences. The descriptions themselves should differ only for the 15 added keys, which now come from `config.py` with the same text, so no differences there either.

- [ ] **Step 5: Run the tests**
  Run: `./run_all --test apps_schema_descriptions --test web_power_flow --test web_functions --test web_apps_edit > /tmp/t3.log 2>&1; grep -n "ERROR\|PASSED\|FAILED" /tmp/t3.log`
  Expected: all PASSED.

- [ ] **Step 6: Commit**
  Message: `refactor(web): build the apps.yaml editor schema from APPS_SCHEMA descriptions only`. Include the `docs/developing.md` change.

### Task 4: Verify, push and open the PR

- [ ] **Step 1: Run the quick suite**
  Run: `cd coverage && ./run_all --quick > /tmp/quick.log 2>&1; tail -3 /tmp/quick.log`
  Expected: `All tests passed`.

- [ ] **Step 2: Run pre-commit over the changed files**
  Run: `pre-commit run --files $(git diff --name-only 67ef6180...HEAD)`
  Expected: every hook passes. Re-stage anything the dictionary sorter reorders.

- [ ] **Step 3: Check the scope**
  Run `detect_changes`, comparing against `main`. The affected symbols should be only `APPS_SCHEMA`, `build_apps_json_schema` and the removed helpers.

- [ ] **Step 4: Push and open the PR**
  - Push with `git push -u origin feat/apps-schema-descriptions`.
  - Open a PR against `main` titled `config: apps.yaml descriptions live in APPS_SCHEMA`.
  - The body says:
    - it follows up #5393;
    - the 15 keys newly validated, and the evidence used for each type;
    - the 76 newly written descriptions.
  - End the body with the Claude Code attribution line.

- [ ] **Step 5: Record the work in shared memory**
  - Store a `predbat-devs` memory tagged `repo:batpred`, `status:in-review` and `pr:<n>`.
  - Link it `relates-to` #5393's memory (`42cbf774-06bd-43ff-8039-0df3f61989c8`).
  - The next action: owner review.
