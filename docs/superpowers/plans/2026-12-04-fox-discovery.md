# Fox Cloud automatic configuration through discovery: implementation plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Fox Cloud configures its inverters through the discovery coordinator, losing no generation. A record can name extra entities for the summed settings, so a battery inverter's metered third-party generator (CT2) is still counted.

**Architecture:**
- A new record container, `extra_entities`, is validated in `coordinator.py`.
- `bindings.py` carries it into the slot entry, and `desired_args()` appends it to the summed lists.
- `FoxAPI` reports it, and opts in through `allow_automatic_config()`. Its old `automatic_config()` body survives as a pure `_legacy_bindings()`, which a passive `check_automatic_config()` compares against. This is the shape GE Cloud (#6188) and GivTCP (#6514) already use.

**Tech Stack:** Python 3; Predbat's own test runner (`coverage/run_all`).

**Spec:** `docs/superpowers/specs/2026-12-04-fox-discovery-automatic-config-design.md`

## Global Constraints

- Run tests from `coverage/` with `./run_all --test <name>`. Save the output to a file in the scratchpad, then read the file: never pipe it to grep.
- Every new function and class has a docstring (interrogate 100%). Names are `lower_case_with_underscores`. Black line length is 256. Spelling is British English; add new words to `.cspell/custom-dictionary-workspace.txt`.
- **Valid keys for `extra_entities`:** exactly `SUMMED_SETTINGS` (`load_today`, `import_today`, `export_today`, `pv_today`, `pv_power`).
- **Order of a summed list:** the slot entries; then each discovered slot's extra entity ids, in slot order; then the site extras (the user's apps.yaml extras, then PV-only devices). An extra already present anywhere in that list is not added.
- **Fox opt-in arguments:**
  - `skip_settings=("pv_today", "pv_power")` when `self.automatic_ignore_pv`, else `()`;
  - `keep_user_settings=()`;
  - `include_pv_only=True`.
- When no Fox device qualifies as a battery inverter, Fox logs a Warn line and raises nothing.
- Commit messages end with `Co-Authored-By: Claude Opus 5.5 <noreply@anthropic.com>`.
- Before editing a symbol, run GitNexus `impact`, falling back to grep for callers when the index is stale. Run `detect_changes` before each commit.

## Review Focus

1. **A user's apps.yaml already lists the CT2 sensor** (`feedin2`) as a `pv_today` extra. It must be counted once. Covered by Task 2's dedupe test.
2. **`fox_automatic_ignore_pv` on a CT2 site.** No extras are added, and `pv_today`/`pv_power` stay exactly as apps.yaml has them. Covered by Task 2's skip test and Task 8.
3. **First run with `device_list` read but `device_detail` still empty.** No driven device yet, so Warn only. When detail arrives on a later cycle, the coordinator configures the inverter without a restart. Covered by Task 6.
4. **An existing install with a hand-written FoxCloud slot** whose entities name the serial (for example `sensor.predbat_fox_<sn>_soc`). Discovery takes the slot over; it does not add a second inverter. Covered by Task 8.
5. **Fox PV-only device plus another manufacturer's battery configured by discovery** (a GE Cloud record). The Fox PV lands in `pv_today`/`pv_power` as a site extra, and nothing raises. Covered by Task 8.

---

### Task 1: `extra_entities` in the record schema

**Files:**
- Modify: `apps/predbat/coordinator.py`: `CONTAINER_SPEC`, `CONTAINER_KEYS`, a new cleaner, `inverter_record()`
- Modify: `apps/predbat/web.py:219`: `DISCOVERY_FOLDED_CONTAINERS`
- Modify: `docs/discovery-catalogue.md`: "For developers: the report schema"
- Test: `apps/predbat/tests/test_coordinator.py` (register each new test in `test_coordinator_all`)

**Interfaces:**
- Produces:
  - `_clean_extra_descriptors(value) -> list[dict] | None`;
  - `inverter_record(..., entities=None, extra_entities=None)`;
  - a validated record's `extra_entities`, shaped `{setting: [{"entity_id": str, "access": "r"|"rw", ...}, ...]}`.

- [ ] **Step 1: Write the failing tests**
  - `test_extra_entities_kept_for_summed_settings`: `validate_report` keeps `{"pv_today": [{"entity_id": "sensor.a_feedin2", "access": "r"}]}` unchanged.
  - `test_extra_entities_unknown_key_dropped`: key `charge_rate` is dropped, and the log holds `"extra_entities.charge_rate is not a recognised key - dropped"`.
  - `test_extra_entities_bad_entries_drop_the_key`. Each of the following drops the key, with a log line containing `"extra_entities.pv_today value does not fit the container's type - dropped"`:
    - a value stand-in `[{"value": 0, "access": "r"}]`;
    - a mixed list where one entry lacks `access`;
    - a non-list `{"entity_id": ..., "access": "r"}`;
    - an empty list `[]`.
  - `test_inverter_record_passes_extra_entities`: `inverter_record("fox:X", extra_entities={"pv_power": [d]})["extra_entities"] == {"pv_power": [d]}`. It is omitted when `None` or `{}`.
- [ ] **Step 2: Run and see them fail.** Run `./run_all --test coordinator > $SCRATCH/t1.log`. Expected: the new tests fail. `inverter_record` raises TypeError for an unexpected keyword, and validation drops the unknown container.
- [ ] **Step 3: Implement**
  - `_clean_extra_descriptors`: `None` unless the value is a non-empty list in which every entry passes `_clean_descriptor` and carries `entity_id`. Otherwise it returns the cleaned list.
  - Register it as `CONTAINER_SPEC["extra_entities"]` and set `CONTAINER_KEYS["extra_entities"] = SUMMED_SETTINGS`.
  - Add the `extra_entities` keyword to `inverter_record()` straight after `entities`, with one docstring line.
  - Add `"extra_entities"` to `DISCOVERY_FOLDED_CONTAINERS`.
- [ ] **Step 4: Run** `./run_all --test coordinator` and `./run_all --test web_discovery`. Expected: all pass. `test_component_discovery_places_every_container` fails before the `web.py` line is added and passes after it.
- [ ] **Step 5: Document the container.** In `docs/discovery-catalogue.md`, under the report schema's container model, describe `extra_entities` in a few lines: what it is for, its keys, entity-id only, and "added to the summed list wherever the inverter has a slot".
- [ ] **Step 6: Commit**: `feat(discovery): extra_entities record container for summed settings`.

### Task 2: The coordinator adds a slot's extra entities to the summed lists

**Files:**
- Modify: `apps/predbat/bindings.py`: `_discovered_entry()` and `desired_args()`, plus the `build_bindings()` docstring
- Modify: `docs/discovery-catalogue.md`: "Automatic configuration", where the summed settings are described
- Test: `apps/predbat/tests/test_bindings.py`, using the existing `_rec`, `_src`, `_bind`, `_apply`, `_ro`. Register each test in `test_bindings_all`.

**Interfaces:**
- Consumes: Task 1's record shape.
- Produces: a discovered bindings entry gains `"extra_entities": {setting: [entity_id, ...]}`, present only when the record has a valid one.

- [ ] **Step 1: Write the failing tests**
  - `test_build_extra_entities_on_entry`. A record with `extra_entities={"pv_today": [_ro("sensor.a_feedin2")]}` gives its entry `extra_entities == {"pv_today": ["sensor.a_feedin2"]}`. A record without one has no such key, so the existing exact-shape asserts stay valid.
  - `test_replay_extra_entities_order`. Set up:
    - record `a11111` with `pv_today` `sensor.a_pv_today` and extras `["sensor.a_feedin2"]`;
    - PV-only record `pv1111`;
    - `include_pv_only=True`;
    - apps.yaml extra `sensor.extra_pv_today`, with a manual slot so the apps.yaml extras exist.

    Expected: `args["pv_today"] == [<manual entry>, "sensor.a_pv_today", "sensor.a_feedin2", "sensor.extra_pv_today", "sensor.pv1111_pv_today"]`.
  - `test_replay_extra_entities_pv_power_after_slots`. Two discovered slots. Slot 0 has extras `pv_power: ["sensor.a_meterpower2"]`. Expected: `args["pv_power"] == ["sensor.a_pv_power", "sensor.b_pv_power", "sensor.a_meterpower2"]`.
  - `test_replay_extra_entities_deduplicated`. apps.yaml already lists `sensor.a_feedin2` as a `pv_today` extra. Expected: it appears exactly once in `args["pv_today"]` (Review Focus 1).
  - `test_replay_extra_entities_skipped`. With `skip_settings={"pv_today", "pv_power"}`, `desired_args` decides neither key, so args keep the apps.yaml value (Review Focus 2).
  - `test_build_extra_entities_standby_and_retained`:
    - When the record loses to a local record for the same serial (it is on standby), its extras are absent from the lists.
    - When its source reports no driven record on the next pass (a retained entry), the extras are still written.
- [ ] **Step 2: Run** `./run_all --test bindings`. Expected: the new tests fail, because `extra_entities` is missing from the entry and from the lists.
- [ ] **Step 3: Implement**
  - `_discovered_entry()` sets `entry["extra_entities"]` from the record's `extra_entities`. It keeps only `SUMMED_SETTINGS` keys and each descriptor's `entity_id`, and omits the key when nothing is left.
  - In `desired_args()`, for each summed setting not in `user_owned`, build the list in this order:
    1. the slot values;
    2. the discovered entries' extras, in entry order;
    3. the site extras.

    An extra already present in the slot values, the site extras, or the extras added so far is skipped.
  - Add one docstring sentence to each of the two functions.
- [ ] **Step 4: Run** `./run_all --test bindings`, `./run_all --test coordinator` and `./run_all --test discovery_automatic`. Expected: all pass.
- [ ] **Step 5: Document.** In `docs/discovery-catalogue.md`, extend the summed-settings paragraph under Automatic configuration with the order rule (Global Constraints) and the dedupe.
- [ ] **Step 6: Commit**: `feat(discovery): add a slot's extra_entities to the summed settings`.

### Task 3: Contract check for summed settings

**Files:**
- Modify: `apps/predbat/tests/discovery_contract.py`
- Test: `apps/predbat/tests/test_discovery_contract.py`, registered in `run_discovery_contract_tests`

**Interfaces:**
- Produces: `assert_summed_settings_agree(records, captured, settings=SUMMED_SETTINGS)`. It fails unless, for each setting `captured` binds, the multiset of the captured list's entity ids equals the multiset of:
  - each driven record's `entities[setting].entity_id`;
  - plus its `extra_entities[setting]` ids;
  - plus each PV-only record's `entities[setting].entity_id`.

  Non-entity values (`0`) are ignored on both sides. `records` are validated records in report order.

- [ ] **Step 1: Write the failing tests**
  - `test_summed_agree_counts_extras`: a record with own PV plus an extra, against `captured={"pv_today": [own, extra]}`, passes. Against `[own]` it fails, with a message naming `pv_today` and the extra id.
  - `test_summed_agree_ignores_zero_stand_ins`: captured `[0]` against a record whose `pv_today` is `{"value": 0}` passes.
- [ ] **Step 2: Run** `./run_all --test discovery_contract`. Expected: FAIL (ImportError).
- [ ] **Step 3: Implement** `assert_summed_settings_agree` with a one-paragraph docstring.
- [ ] **Step 4: Run** `./run_all --test discovery_contract`. Expected: PASS.
- [ ] **Step 5: Commit**: `test(discovery): contract check for summed settings and extra_entities`.

### Task 4: Fox reports the CT2 generation as `extra_entities`

**Files:**
- Modify: `apps/predbat/fox.py`: `build_discovery()` and a new `_discovery_extra_entities()`
- Test: `apps/predbat/tests/test_fox_api.py`, registered in `run_fox_api_tests`

**Interfaces:**
- Consumes: Task 1's `inverter_record(extra_entities=...)` and Task 3's `assert_summed_settings_agree`.
- Produces: `FoxAPI._discovery_extra_entities(serial, has_pv, third_party) -> dict | None`.
  - When `has_pv and third_party`, it returns `{"pv_today": [self._fox_entity(serial, "sensor", "feedin2")], "pv_power": [self._fox_entity(serial, "sensor", "meterpower2")]}`.
  - Otherwise it returns `None`.

- [ ] **Step 1: Write the failing tests**
  - `test_fox_build_discovery_reports_ct2_generation_as_extra_entities`. A driven device with `hasPV` and `thirdPartyGen` has `record["extra_entities"]` with exactly those two ids, and `entities.pv_today` is still `pvenergytotal_today`. A device with only one of the two has no `extra_entities`, and neither does a PV-only device.
  - Extend `test_fox_build_discovery_record_agrees_with_automatic_config`: for every fixture, also call `assert_summed_settings_agree(validated_inverters(report), captured)`. Before the fix, the "third-party generator and own pv" fixture must fail it.
- [ ] **Step 2: Run** `./run_all --test fox_api`. Expected: the new test and the "own pv + CT2" fixture fail.
- [ ] **Step 3: Implement** `_discovery_extra_entities`. Pass its result as `extra_entities=` for driven devices only. Add a docstring line to `build_discovery()`.
- [ ] **Step 4: Run** `./run_all --test fox_api`. Expected: PASS.
- [ ] **Step 5: Commit**: `feat(fox): report a metered third-party generator as extra_entities`.

### Task 5: `_legacy_bindings()`: today's configuration as a pure function

**Files:**
- Modify: `apps/predbat/fox.py`: `automatic_config()`, and new `_legacy_bindings()` and `_driven_serials()`
- Test: `apps/predbat/tests/test_fox_api.py`

**Interfaces:**
- Produces:
  - `FoxAPI._legacy_bindings() -> dict`. Today's `automatic_config()` body, returning `{setting: value}` in place of each `set_arg` call. Pure. Returns `{}` where today raises `ValueError`.
  - `FoxAPI._driven_serials() -> list[str]`. The serials, in original case and `device_list` order, that `build_discovery()` gives `inverter_type: FoxCloud`. It is the predicate `build_discovery()` uses, factored out, and `build_discovery()` calls it.
  - Test helper `_run_legacy(fox)` in `test_fox_api.py`: `fox.args_set.update(fox._legacy_bindings())`.

- [ ] **Step 1: Convert the tests first.**
  - **The ~51 call sites that run `automatic_config()` and then read `fox.args_set`:** replace `run_async(fox.automatic_config())` with `_run_legacy(fox)`.
  - **A test that expects `ValueError`:** assert `fox._legacy_bindings() == {}` instead.
  - **Agreement tests that use `capture_automatic_config(fox)`:** capture `dict(fox._legacy_bindings())` instead, as `test_givtcp_component._capture_legacy` does.
  - **New test `test_fox_driven_serials_match_the_legacy_batteries`:** over the agreement fixtures, `[s.lower() for s in fox._driven_serials()]` equals the `<sn>` order inside `_legacy_bindings()["soc_percent"]`.
- [ ] **Step 2: Run** `./run_all --test fox_api`. Expected: FAIL (`_legacy_bindings` not defined).
- [ ] **Step 3: Implement.**
  - Move the body into `_legacy_bindings()`, verbatim apart from returning a dict.
  - For now, `automatic_config()` becomes `for k, v in self._legacy_bindings().items(): self.set_arg(k, v)`, still raising `ValueError` on `{}`, so behaviour is unchanged this task.
  - Add `_driven_serials()`.
- [ ] **Step 4: Run** `./run_all --test fox_api`. Expected: PASS, with the same test count as before plus one.
- [ ] **Step 5: Commit**: `refactor(fox): previous automatic configuration as pure _legacy_bindings()`.

### Task 6: Fox opts in to the coordinator

**Files:**
- Modify: `apps/predbat/fox.py`: `automatic_config()`, `run()` (the block at about lines 662-679) and `initialize()` (new flags)
- Modify: `docs/components.md`: the Fox section's "Important notes"
- Test: `apps/predbat/tests/test_fox_api.py`

**Interfaces:**
- Consumes: `ComponentBase.allow_automatic_config(skip_settings, keep_user_settings, include_pv_only)`, `refresh_discovery()`, Task 5's `_driven_serials()`.
- Produces: `self.automatic_unavailable_warned: bool` and `self.automatic_check_logged: set[str]`, both set in `initialize()`. Task 7 uses the second.

- [ ] **Step 1: Write the failing tests.** Each test replaces `allow_automatic_config` on the instance with a recorder returning True.
  - `test_fox_automatic_config_opts_in`: it records `(skip_settings=(), keep_user_settings=(), include_pv_only=True)`, `refresh_discovery` is called once, and `set_arg` is never called.
  - `test_fox_automatic_config_ignore_pv_skips_pv`: with `automatic_ignore_pv=True`, `skip_settings == ("pv_today", "pv_power")`.
  - `test_fox_automatic_config_nothing_qualifies_warns`:
    - A device with `hasBattery` and no scheduler raises nothing.
    - It logs exactly one line beginning `"Warn: Fox API: no device is a battery inverter Predbat can drive"`.
    - It still opts in.
  - `test_fox_automatic_config_without_coordinator`: the recorder returns False. One line `"Warn: Fox API: automatic configuration needs the discovery coordinator, which is not available - no inverter is configured"` is logged, only once across two calls.
  - `test_fox_run_opts_in_before_first_report`: in `MockFoxAPIWithRunTracking`, `run(0, first=True)` gives a method-call order in which `automatic_config` comes before the first `refresh_discovery`. Update `test_run_with_automatic_config` to match.
  - `test_fox_detail_arrives_after_first_run` (Review Focus 3): uses a real `CoordinatorHarness` (`from mock_base import CoordinatorHarness, MockBase`).
    1. First run: `device_detail` is empty. The log has the Warn and `inverter_type` is not set.
    2. Second run (`first=False`): detail is filled. `base.args["inverter_type"] == ["FoxCloud"]`.
- [ ] **Step 2: Run** `./run_all --test fox_api`. Expected: the new tests fail.
- [ ] **Step 3: Implement.**
  - **`automatic_config()`:**
    1. Return if `not self.automatic`.
    2. Log the Warn above, with its reason ("it needs a battery, the scheduler and a capacity"), when `_driven_serials()` is empty.
    3. Call `allow_automatic_config(...)` with the Global Constraints arguments. If it returns True, call `self.refresh_discovery()`; otherwise log the one-time Warn.
    4. Log `"Fox API: discovery configures the inverters from this component's report"`.
  - **`run()`:** move `if first and self.automatic: await self.automatic_config()` above the unconditional `self.refresh_discovery()`. Rewrite the comment block, which currently explains the old order, to say why the opt-in comes first: the coordinator configures from the first report.
- [ ] **Step 4: Run** `./run_all --test fox_api` and `./run_all --test fox_oauth`. Expected: PASS.
- [ ] **Step 5: Document.** In the Fox section of `docs/components.md`, add these notes:
  - Fox configures through discovery, and its `apps.yaml` inverter entries are replaced (link to the discovery-catalogue "Automatic configuration" section).
  - A PV-only Fox device is always counted.
  - A metered third-party generator is counted alongside the inverter's own PV.
  - No battery inverter found is a warning. Predbat itself stops only when no source configures any inverter.
  - Update the `automatic_ignore_pv` row to say discovery leaves `pv_power`/`pv_today` to `apps.yaml`.
- [ ] **Step 6: Commit**: `feat(fox): configure through the discovery coordinator`.

### Task 7: The passive checker

**Files:**
- Modify: `apps/predbat/fox.py`: new `check_automatic_config()`, `_check_automatic_config()`, `_log_check_once()`
- Modify: `docs/discovery-catalogue.md`: "Checking it against the old configuration" now names Fox too
- Test: `apps/predbat/tests/test_fox_api.py`

**Interfaces:**
- Consumes: Task 5's `_legacy_bindings()` and `_driven_serials()`; `discovery_slot_map()`, `discovery_standby()`, `self.base.args`; `SITE_SETTINGS`, `SUMMED_SETTINGS` and `slot_value` from `bindings`.
- Produces: `FoxAPI.check_automatic_config(slots) -> list[str]`, the Warn lines. Its contract is GivTCP's (`givtcp.py` `check_automatic_config`): synchronous, no I/O, never raises, and each line logged once per process.

- [ ] **Step 1: Write the failing tests.** Build each with a real `CoordinatorHarness` and a Fox component configured through it, as in Task 6.
  - `test_fox_checker_quiet_on_a_matching_site`. Use a one-battery site with own PV and CT2. The checker returns `[]` and logs exactly one line starting `"Fox API: discovery configuration matches the previous automatic configuration"`.
  - `test_fox_checker_warns_on_a_changed_slot_setting`. Set `base.args["soc_percent"] = ["sensor.other"]` after configuring. The returned list holds `"Warn: Fox API: discovery set soc_percent[0] to sensor.other, the previous automatic configuration would set sensor.predbat_fox_<sn>_soc"`.
  - `test_fox_checker_warns_on_missing_generation`. Remove `sensor.predbat_fox_<sn>_feedin2` from `base.args["pv_today"]`. There is a Warn naming `pv_today` and that entity.
  - `test_fox_checker_warns_on_double_counting`. Append a second copy of `sensor.predbat_fox_<sn>_pvenergytotal_today`. There is a Warn containing `"counted twice"`.
  - `test_fox_checker_ignores_extra_pv_and_zero_stand_ins`:
    - A site where every battery has PV, plus a PV-only device: no Warn.
    - A site with no PV at all: no Warn (legacy `[0]` against discovery's per-slot `0`).
  - `test_fox_checker_never_raises`: with `_legacy_bindings` replaced by a function that raises, the result is `[]` and one Info line is logged.
- [ ] **Step 2: Run** `./run_all --test fox_api`. Expected: FAIL (no `check_automatic_config`).
- [ ] **Step 3: Implement** to the spec's "Legacy plan and checker" section.
  - Legacy index `i` is device `"fox:" + _driven_serials()[i]`. Its slot comes from `discovery_slot_map()`.
  - A device that has no slot and is not on standby gives one Warn.
  - Per-slot settings: compare `slot_value(legacy[setting], i)` with `slot_value(args[setting], slot)`. Scalars and `SITE_SETTINGS` are compared directly.
  - `SUMMED_SETTINGS`: every legacy entity id must be in the live list, ignoring zero values. A live entity id present twice is a Warn.
  - Skip `num_inverters`, and skip `pv_today`/`pv_power` when `automatic_ignore_pv`.
  - When there is no Warn, log the "matches" line once.
- [ ] **Step 4: Run** `./run_all --test fox_api`. Expected: PASS.
- [ ] **Step 5: Document.** One line in "Checking it against the old configuration": Fox does the same.
- [ ] **Step 6: Commit**: `feat(fox): checker comparing discovery with the previous automatic configuration`.

### Task 8: Acceptance tests with a real FoxAPI and a real Coordinator

**Files:**
- Test: `apps/predbat/tests/test_discovery_automatic.py`. Add a `_fox_site()` helper and tests, and register them in `test_discovery_automatic_all`.

**Interfaces:**
- Consumes: everything above.
- Produces: `_fox_site(devices, settings=None, apps_yaml=None, ignore_pv=False, gecloud_records=None) -> (base, fox, log_lines)`. It is modelled on `_givtcp_site`:
  - a `MockBase` with a `CoordinatorHarness`;
  - a real `FoxAPI(base, key="k", automatic=True, automatic_ignore_pv=ignore_pv)`, with `component_name="fox"`, registered with the harness;
  - `device_list`, `device_detail` and `device_settings` filled from `devices`/`settings`;
  - the network replaced so `run()` reads only those (stub the fetch methods with `AsyncMock`);
  - then `run_async(fox.run(0, first=True))`.

  `gecloud_records`, when given, are filed first as an opted-in `gecloud` report.

- [ ] **Step 1: Write the tests.** In each one, the summed `pv_today`/`pv_power` entity ids in `base.args` equal, as multisets, those in `_legacy_bindings()`, ignoring zeros, except where a test says otherwise. Each also asserts that `_checker_warnings(lines, "Fox API")` is empty.
  - `test_accept_fox_one_battery_with_pv`: `inverter_type == ["FoxCloud"]` and `num_inverters == 1`.
  - `test_accept_fox_two_batteries`: slots follow `device_list` order.
  - `test_accept_fox_battery_plus_pv_only`: the PV-only device's ids are in the lists.
  - `test_accept_fox_battery_with_pv_and_ct2`: both own PV and `feedin2`/`meterpower2` are present.
  - `test_accept_fox_ct2_only`: `feedin2` is the slot's own `pv_today`.
  - `test_accept_fox_ignore_pv`: `pv_today`/`pv_power` equal the apps.yaml values exactly.
  - `test_accept_fox_nothing_qualifies`: no `inverter_type` is written, the Warn is logged, and nothing raises.
  - `test_accept_fox_manual_slot_taken_over` (Review Focus 4): apps.yaml has `num_inverters: 1`, `inverter_type: ["FoxCloud"]` and `soc_percent: ["sensor.predbat_fox_<sn>_soc"]`. Expected: one slot, taken over, `num_inverters == 1`.
  - `test_accept_fox_pv_only_with_gecloud_battery` (Review Focus 5): the GE Cloud record has slot 0, and the Fox PV-only ids are site extras in `pv_today`/`pv_power`.
- [ ] **Step 2: Run** `./run_all --test discovery_automatic`. Expected: PASS. Any failure here is a finding against Tasks 2, 6 and 7: fix it at its source, under TDD.
- [ ] **Step 3: Run the whole suite:** `./run_all > $SCRATCH/all.log`, then read the tail. Expected: no failures.
- [ ] **Step 4: Run the quality gate:** `./run_pre_commit` from `coverage/`. Expected: all hooks pass, then re-stage anything the hooks rewrote.
- [ ] **Step 5: Commit**: `test(discovery): Fox Cloud acceptance through the real coordinator`.
