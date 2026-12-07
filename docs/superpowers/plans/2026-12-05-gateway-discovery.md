# PredBat Hub (Gateway) automatic configuration through discovery: implementation plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** The discovery coordinator configures the PredBat Hub's inverters from `GatewayMQTT.build_discovery()`'s
records, with a value in `apps.yaml` winning over the Hub's, and a checker comparing the result with the old
`automatic_config()` writes.

**Architecture:** `automatic_config()` is split into choosing the units (unchanged rules) and `_legacy_bindings()` (the
old writes, computed but not written). It then opts in with `allow_automatic_config(keep_user_settings=GATEWAY_KEEP_USER_SETTINGS, include_pv_only=True)`
and files its report. One coordinator change lets a kept site setting yield to `apps.yaml`. `check_automatic_config()`
logs any difference from the old configuration.

**Tech Stack:** Python 3, Predbat's own test runner (`coverage/run_all`), protobuf status messages (`gateway_status_pb2` as `pb`).

**Spec:** `docs/superpowers/specs/2026-12-05-gateway-discovery-automatic-config-design.md` (decisions D1-D9)

## Global Constraints

- Line length 256 (Black), 250 (Flake8); a docstring on every new function and class (`interrogate` 100%); British
  English in comments, docs and log lines; `lower_case_with_underscores` names.
- Tests run from `coverage/`: `./run_all --test <name>`. Save output to a file and read it, never pipe to grep only.
- `GATEWAY_KEEP_USER_SETTINGS = tuple(sorted(BINDING_SETTINGS | SITE_SETTINGS))`; it never contains `inverter_type` or `num_inverters`.
- No `reset_settings` for the Hub (D2).
- `ge_cloud_data = False`, `ge_cloud_direct = False`, `givtcp_rest = None` and `_register_ev_car()` stay component writes (D5).
- `ems_total_*` are no longer written (D6).
- Without a coordinator, `automatic_config()` writes no binding setting and logs one Warn line per process (D4).
- New `test_gateway.py` test classes must be added to `test_classes` in `run_gateway_tests()`; new `test_discovery_automatic.py`
  and `test_bindings.py` functions must be added to `test_discovery_automatic_all()` / `test_bindings_all()`.
- `git add` new files before running pre-commit (it skips untracked files).
- Commits end with `Co-Authored-By: Claude Opus 5.5 <noreply@anthropic.com>`.

## Review Focus

1. A listed inverter (`gateway_inverter_serial`) the hub is not reading after a restart: its record is built from the
   stored discovery record, and it must keep its slot and entities through the coordinator. Pinned in Task 5.
2. A PV-only inverter the hub starts reading after start-up (one that powers off at night): the re-run must add its
   `pv_power`, and its `pv_today` only when counted (`_pv_only_counters`). Pinned in Task 5.
3. A slot with no battery size yet (`soc_max` unbound, then bound when it reports one): no stale `soc_max` left at the
   slot, and the re-run binds it. Pinned in Task 5.
4. An `apps.yaml` single value (not a list) for a kept per-inverter setting on a two-inverter Hub: the coordinator treats
   it as the user's for every slot (the existing kept-scalar rule), and the checker says so at Info. Pinned in Task 4.
5. The deferred case (no battery telemetry yet) after a successful configuration: the records and slots from the earlier
   success stay; nothing is cleared. Pinned in Task 5.

---

### Task 1: A kept site setting yields to apps.yaml

**Files:**
- Modify: `apps/predbat/bindings.py` (`desired_args()`, the site-settings loop near line 879)
- Test: `apps/predbat/tests/test_bindings.py`

**Interfaces:**
- Produces: `desired_args()` leaves out a `SITE_SETTINGS` member that a discovered slot's `keep_user_settings` lists and
  that `apps_yaml` gives a value (not None). It is then not written, so args keep the user's value. Unchanged for every
  other case.

- [ ] **Step 1: Write the failing tests** in `test_bindings.py`, using the file's existing `_src` and record helpers:
  - `test_kept_site_setting_yields_to_apps_yaml`: source with `keep_user_settings=("battery_temperature_history",)`, a record
    whose entities include `battery_temperature_history` (`sensor.rec_temp`), `apps_yaml = {"battery_temperature_history": "sensor.mine"}`.
    Assert `"battery_temperature_history" not in desired_args(bindings, apps_yaml, args)`.
  - `test_site_setting_written_when_not_kept`: the same without `keep_user_settings`. Assert
    `desired_args(...)["battery_temperature_history"] == "sensor.rec_temp"`.
  - `test_kept_site_setting_written_when_apps_yaml_has_none`: kept, with `apps_yaml = {}`. Assert the value is `"sensor.rec_temp"`.
  Add all three to `test_bindings_all()`.
- [ ] **Step 2: Run and see the first fail.** `cd coverage && ./run_all --test bindings > /tmp/t1.log 2>&1`; the kept test fails (the value is written).
- [ ] **Step 3: Implement** in `desired_args()`: skip a site setting `name` when `name in kept and apps_yaml.get(name) is not None`. `kept` is already computed there. Update the docstring.
- [ ] **Step 4: Run** `./run_all --test bindings --test discovery_automatic`; expect all pass.
- [ ] **Step 5: Commit** `fix(discovery): a kept site setting yields to the user's apps.yaml value`.

### Task 2: Split choosing units from the old writes (no behaviour change)

**Files:**
- Modify: `apps/predbat/gateway.py` (`automatic_config()`, lines 2493-2796)
- Test: `apps/predbat/tests/test_gateway.py`

**Interfaces:**
- Produces:
  - `GatewayMQTT._choose_units(self) -> bool`: every rule in today's `automatic_config()` up to and including setting
    `_inverter_slot_serials`, `_pv_only_serials`, `_pv_only_counters`, `_suffix_to_serial` and the slots without a battery
    size. It returns False on the deferred and aborted paths, logging and setting `_auto_configured = False` exactly as today.
  - `GatewayMQTT._legacy_bindings(self) -> dict`: pure; `{setting: value}` for every binding, site, `inverter_type` and
    `num_inverters` write the old code made, with the same values and list order. It covers the `None` writes listed in
    spec D2, but not `ems_total_*`, `ge_cloud_*`, `givtcp_rest` or the car settings. It returns `{}` when `_inverter_slot_serials` is empty. Units
    come from `_discovery_unit(serial, units)`, so a listed inverter the hub is not reporting is included.
  - `automatic_config()` in this task: `_choose_units()`, then `set_arg` for each `_legacy_bindings()` item, then the D5
    writes and the `ems_total_*` writes as today, then `_register_ev_car()` and the state updates. The output is identical to today.

- [ ] **Step 1: Write the failing test** `TestLegacyBindings` in `test_gateway.py`, added to `run_gateway_tests()`. For each
      fixture (single AIO; Gateway + two AIOs; Plant EMS; battery inverter + PV-only without a serial list; the same with
      `gateway_inverter_serial`; `gateway_shared_ct` with two inverters; `gateway_integrate_power`; a slot without a battery
      size), build the gateway with the existing `TestAutomaticConfig._make_gateway()` helpers. Run `automatic_config()`
      capturing `set_arg`, and assert that `gw._legacy_bindings()` equals the captured writes restricted to its keys, and
      that every captured binding/site/`inverter_type`/`num_inverters` key is in it.
- [ ] **Step 2: Run** `./run_all --test gateway > /tmp/t2.log 2>&1`; fails with `AttributeError: _legacy_bindings`.
- [ ] **Step 3: Implement** the split as in Interfaces. Move code; do not change any rule.
- [ ] **Step 4: Run** `./run_all --test gateway --test discovery_contract`; all pass, including every existing automatic config test.
- [ ] **Step 5: Commit** `refactor(gateway): choose units separately from the configuration they produce`.

### Task 3: The Hub opts in to the coordinator

**Files:**
- Modify: `apps/predbat/gateway.py` (`automatic_config()`, module constants, imports from `bindings`)
- Modify: `apps/predbat/tests/test_gateway.py` (test helpers, `TestBuildDiscovery._configured`)
- Test: `apps/predbat/tests/test_gateway.py`

**Interfaces:**
- Consumes: `_choose_units()`, `_legacy_bindings()` (Task 2).
- Produces:
  - `GATEWAY_KEEP_USER_SETTINGS` (module constant, Global Constraints).
  - `automatic_config()`: `_choose_units()`; if False, return as today. Otherwise write the D5 settings, then
    `allow_automatic_config(keep_user_settings=GATEWAY_KEEP_USER_SETTINGS, include_pv_only=True)`. If True, call
    `refresh_discovery()`. If False, log `Warn: GatewayMQTT: automatic configuration needs the discovery coordinator, which is not available - no inverter is configured`
    once per process (`self._automatic_unavailable_warned`). Then `_register_ev_car()` and the state updates. It no longer
    writes `_legacy_bindings()` or `ems_total_*`.
  - Test helper `_run_automatic_config(gw)` in `test_gateway.py`: `result = gw.automatic_config(); gw._args.update(gw._legacy_bindings()); return result`.

- [ ] **Step 1: Write the failing tests** in a new `TestDiscoveryOptIn` class (added to `run_gateway_tests()`):
  - `test_opts_in_with_keep_user_settings`: base whose coordinator is a recording stub; after `automatic_config()`, the stub
    saw `component_name == "gateway"`, `keep_user_settings == GATEWAY_KEEP_USER_SETTINGS`, `include_pv_only is True`,
    `skip_settings == ()` and `reset_settings == ()`.
  - `test_writes_no_binding_setting`: captured `set_arg` keys are exactly `{"ge_cloud_data", "ge_cloud_direct", "givtcp_rest"}`
    (with `gateway_evc_automatic` off).
  - `test_ems_total_not_written`: the EMS fixture writes no `ems_total_*` key.
  - `test_no_coordinator_configures_nothing`: `gw.base.components = None`; no binding key is written, the Warn line is logged
    once across two calls, and `_auto_configured` is True.
  - `test_keep_user_settings_has_no_coordinator_owned_keys`: `"inverter_type"` and `"num_inverters"` are not in `GATEWAY_KEEP_USER_SETTINGS`,
    and `"battery_temperature_history"` is.
- [ ] **Step 2: Run** `./run_all --test gateway`; the new tests fail.
- [ ] **Step 3: Implement** as in Interfaces.
- [ ] **Step 4: Migrate the existing tests.** Replace each `gw.automatic_config()` whose test reads `gw._args` with
      `_run_automatic_config(gw)`. Make `TestBuildDiscovery._configured` capture with `_run_automatic_config` instead of
      `capture_automatic_config`. Delete or rewrite any test asserting `ems_total_*` writes as a test of their absence. No
      other assertion changes; a test that needs any other change is a finding to report, not to silence.
- [ ] **Step 5: Run** `./run_all --test gateway --test discovery_contract --test discovery_automatic`; all pass.
- [ ] **Step 6: Commit** `feat(gateway): the PredBat Hub configures its inverters through discovery`.

### Task 4: The checker

**Files:**
- Modify: `apps/predbat/gateway.py`
- Test: `apps/predbat/tests/test_gateway.py`

**Interfaces:**
- Consumes: `_legacy_bindings()`, `discovery_slot_map()`, `discovery_standby()`, `apps_yaml_value()`.
- Produces:
  - `GATEWAY_KNOWN_DIFFERENCES: dict[str, str]`: setting to reason, logged at Info. It starts empty; add an entry only for a
    difference a Task 5 test proves is intended, with the reason.
  - `GatewayMQTT.check_automatic_config(self, slots) -> list[str]`: the Warn lines, following GivTCP's
    `check_automatic_config()` contract. It is synchronous, has no I/O, never raises (a failure is one Info line and `[]`),
    and logs each line once per process. Each driven serial's record `gateway:{serial}` is found in `discovery_slot_map()`.
    Legacy entry n is compared with args at that slot. `SUMMED_SETTINGS` are compared as an ordered subsequence, and
    `SITE_SETTINGS` and scalars directly. `num_inverters` is never compared. A record on standby is skipped, as are
    the site and summed settings while any record is on standby. A difference is Info with the reason
    `the user's apps.yaml value for the slot is kept` where `apps_yaml_value(setting)` gives the slot a value (or is a
    single value); Info for a `GATEWAY_KNOWN_DIFFERENCES` key; Warn otherwise.

- [ ] **Step 1: Write the failing tests** in `TestCheckAutomaticConfig` (added to `run_gateway_tests()`):
  - `test_quiet_when_args_match`: args equal to `_legacy_bindings()` at a slot map `{"gateway:<serial>": 0}` → `[]` and no log lines.
  - `test_warns_on_difference`: `args["charge_rate"][0]` changed → one Warn line naming `charge_rate`.
  - `test_user_value_is_info`: the same with `apps.yaml` giving `charge_rate: ["number.mine"]` → `[]` and one Info line with the reason.
  - `test_scalar_user_value_is_info_on_two_inverters` (Review Focus 4): two inverters, `apps.yaml` `inverter_limit: 3600` → `[]`, Info lines.
  - `test_never_raises`: `_legacy_bindings` raising → `[]` and one Info line.
- [ ] **Step 2: Run** `./run_all --test gateway`; the new tests fail.
- [ ] **Step 3: Implement** as in Interfaces.
- [ ] **Step 4: Run** `./run_all --test gateway`; all pass.
- [ ] **Step 5: Commit** `feat(gateway): compare the discovery configuration with the previous automatic configuration`.

### Task 5: Acceptance through the real coordinator

**Files:**
- Test: `apps/predbat/tests/test_discovery_automatic.py`

**Interfaces:**
- Consumes: everything above.
- Produces: test helper `_gateway_site(status, apps_yaml=None, gecloud_records=None, givtcp_blobs=None, **attrs) -> (base, gw, log_lines)`.
  A `GatewayMQTT` built as `TestAutomaticConfig._make_gateway()` builds it, but on a `MockBase` with a `CoordinatorHarness`,
  `component_name = "gateway"`, registered with the harness, `base.args_from_apps_yaml` and `base.args` set from `apps_yaml`.
  It optionally files GE Cloud records first (as `_givtcp_site` does), or runs a real GivTCP component for `givtcp_blobs`.
  It sets `gw._last_status = status` and runs `automatic_config()`.

- [ ] **Step 1: Write the tests** (each asserts `base.args` equals `_legacy_bindings()` for the binding settings, apart from
      the stated differences, and that no `Warn: GatewayMQTT: discovery` line is logged). Add them to `test_discovery_automatic_all()`:
  - `test_accept_gateway_single_aio`
  - `test_accept_gateway_two_aios_behind_gateway` (one slot: the Gateway's)
  - `test_accept_gateway_ems`
  - `test_accept_gateway_pv_only` and `test_accept_gateway_pv_only_listed` (with `gateway_inverter_serial`)
  - `test_accept_gateway_pv_only_appears_later` (Review Focus 2: a second status adds it; `pv_today` only when counted)
  - `test_accept_gateway_shared_ct` and `test_accept_gateway_integrate_power`
  - `test_accept_gateway_listed_inverter_unread` (Review Focus 1)
  - `test_accept_gateway_battery_size_arrives_later` (Review Focus 3)
  - `test_accept_gateway_deferred_keeps_slots` (Review Focus 5)
  - `test_accept_gateway_new_inverter_keeps_existing_slots`: a second status adds an AIO whose serial sorts first; the
    existing AIO keeps slot 0 and the new one takes slot 1. This is the spec's slot-order behaviour change, so it is the
    one place the result may differ from `_legacy_bindings()` order; the checker stays quiet because it matches by `device_id`.
  - `test_accept_gateway_display_only` (configures nothing; no opt-in)
  - `test_accept_gateway_user_override_wins`: `apps.yaml` gives `inverter_limit: ["sensor.mine"]` and `battery_temperature_history: "sensor.mine_temp"`;
    both stay; Info lines, no Warn.
  - `test_accept_gateway_beats_givtcp_same_serial` (D7): the Hub drives, and GivTCP's record is on standby.
  - `test_accept_gateway_beats_gecloud_same_serial`
- [ ] **Step 2: Run** `./run_all --test discovery_automatic > /tmp/t5.log 2>&1`. Any failure is either a bug in Tasks 1-4 (fix
      it there, with its own failing test first) or an intended difference (add it to `GATEWAY_KNOWN_DIFFERENCES` with its reason, and say so in the PR).
- [ ] **Step 3: Commit** `test(discovery): PredBat Hub acceptance through the real coordinator`.

### Task 6: Docs and roadmap

**Files:**
- Modify: `docs/components.md` (the converted-components text near line 576), `docs/discovery-catalogue.md` (Automatic configuration's list of converted components), `docs/superpowers/plans/2026-12-05-discovery-rollout-roadmap.md`

- [ ] **Step 1:** In `components.md`, replace "GE Cloud is the only component converted so far" with the current list
      (GE Cloud, GivTCP, Fox Cloud, Solis Cloud, the PredBat Hub). Add a short Hub paragraph: discovery configures it; a
      value in `apps.yaml` (or a predbat.com override) wins for every inverter setting; `ems_total_*` are no longer written.
- [ ] **Step 2:** Add the Hub to the catalogue's converted list, with the D3 rule for kept site settings.
- [ ] **Step 3:** Tick roadmap section 1's settled questions, naming the decisions.
- [ ] **Step 4: Run** `cd coverage && ./run_pre_commit` (the full quick suite and the checks); all pass.
- [ ] **Step 5: Commit** `docs(discovery): the PredBat Hub is configured through discovery`.
