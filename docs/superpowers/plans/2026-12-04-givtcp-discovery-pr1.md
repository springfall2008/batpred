# GivTCP through discovery, PR 1: one source per inverter, local wins - Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** GivTCP opts in to the discovery coordinator as GE Cloud did in #6188, and when GivTCP and GE Cloud report the same inverter the coordinator configures one slot for it from the local source.

**Architecture:** Inverter records gain `connection` and `online`. `bindings.build_bindings()` groups driven records (and retained entries) that share a serial, chooses one active source per group (composition first, then local before cloud) and lists the rest as standby. GivTCP's `automatic_config()` is split like GE Cloud's into a pure `_legacy_bindings()`, an opt-in, and a logging checker. The coordinator stops owning `givtcp_rest`.

**Tech Stack:** Python 3, Predbat's own test runner (`coverage/run_all`), pre-commit (Black 256, Flake8 250, interrogate 100%, cSpell en-GB).

**Spec:** `docs/superpowers/specs/2026-12-04-givtcp-discovery-automatic-config-design.md` (approved 4 Dec 2026). Background: `docs/superpowers/specs/2026-11-14-discovery-automatic-inverter-config-design.md` (#6188).

**Not in this plan:** PR 2 (failover with the 10-minute rule, the coordinator treating a component that is not alive as offline, periodic re-evaluation). It gets its own plan once this lands. Here `online` is reported but nothing chooses by it.

**Branch:** `feat/givtcp-discovery`, stacked on `feat/discovery-automatic-config` (#6188). Worktree `.worktrees/givtcp-discovery`. Do not rebase onto main until #6188 merges.

## Global Constraints

- Every new function and class has a one-line docstring (interrogate 100%). Names are `lower_case_with_underscores`.
- Line length: 256 (Black), 250 (Flake8). British spelling; add real words cSpell rejects to `.cspell/custom-dictionary-workspace.txt`.
- New tests go in the existing modules named per task and are added to that module's `*_all` / suite function, which is already registered in `apps/predbat/unit_test.py` `TEST_REGISTRY`. Each test prints `PASS: ...` and returns 0, or asserts, in the style of the module it joins.
- Run tests from `coverage/`, always into a log file, then grep it: `cd coverage && ./run_all --test <name> > "$LOG" 2>&1; tail -5 "$LOG"`. Use `LOG=/private/tmp/claude-501/-Users-treforsouthwell-predbat-batpred/a2698df7-c27e-42b8-800c-3dcac2fbb1c4/scratchpad/gtd-<task>.log` (or any scratch path outside the repo).
- `connection` values are exactly `"local"` and `"cloud"`. `online` is a bool. Freshness window: 10 minutes (`ONLINE_MAX_AGE = timedelta(minutes=10)` in `coordinator.py`).
- The coordinator never writes `givtcp_rest`.
- A `direct` record never stands in for an `ems` or `gateway` record. Composition rank: `ems` 2, `gateway` 1, anything else 0.
- Log line texts given in this plan are exact; tests assert them.
- Before editing any existing function run GitNexus `impact` on it (CLAUDE.md); before each commit run `detect_changes`. GitNexus is stale on this branch: run `gitnexus analyze --index_only` once at setup.
- Commit messages end with `Co-Authored-By: Claude Opus 5.5 <noreply@anthropic.com>`.

## Review Focus

1. **Report order at startup.** GE Cloud reports and is placed first, then GivTCP reports the same serial: GivTCP must take the same slot index (serial stickiness), with no "moved" warning and no second slot. Pinned by `test_group_late_local_keeps_slot` (Task 4).
2. **Active source stops reporting driven records.** GivTCP active, then a GivTCP report with no driven record: its entries are retained, and GE Cloud's fresh records for those serials must stay standby, not take a second slot. Pinned by `test_group_retained_entry_still_groups` (Task 4).
3. **GivTCP record before its serial is known** (`givtcp:<url>`): placed alone, then joins the group when the serial arrives, keeping the group's slot and releasing its own. Pinned by `test_group_serial_arrives_joins_group` (Task 4).
4. **Serial case.** GE Cloud and GivTCP may report the same serial in different case; grouping is casefolded. Pinned by an assertion in `test_group_local_wins` (Task 4).
5. **REST-only template install.** `geserial` never resolves, so only the URL identifies the manual slot; the takeover must happen, `num_inverters` must stay 1, and settings the record does not bind at that slot are cleared exactly as for a GE Cloud takeover (the checker must classify what differs). Pinned by `test_accept_givtcp_template_rest_only` (Task 10).

---

### Task 1: `connection` and `online` in the record vocabulary

**Files:**
- Modify: `apps/predbat/coordinator.py` (`SECTION_SPEC`, `BOOL_STRUCTURAL`, `_validate_record`, `inverter_record`, new constants)
- Modify: `apps/predbat/tests/discovery_contract.py` (`validated_inverters`)
- Test: `apps/predbat/tests/test_coordinator.py`, `apps/predbat/tests/test_discovery_contract.py`

**Interfaces:**
- Produces: `coordinator.CONNECTION_VALUES = ("local", "cloud")`, `coordinator.ONLINE_MAX_AGE = timedelta(minutes=10)`, `inverter_record(..., connection=None, online=None, ...)` (keyword-only, placed after `hybrid`). Inverter structural fields now include `"connection"` and `"online"`; `online` is in `BOOL_STRUCTURAL["inverters"]`.

- [ ] **Step 1: Write the failing tests** in `test_coordinator.py`:

```python
def test_connection_kept_when_valid():
    """A record's connection survives validation when it is local or cloud."""
    logs = []
    cleaned = validate_report({"inverters": [inverter_record("a:1", inverter_type="GE", connection="local", online=True)]}, "a", logs.append)
    record = cleaned["inverters"][0]
    assert record["connection"] == "local" and record["online"] is True, record
    assert not logs, logs

def test_connection_invalid_dropped_and_logged():
    """Any other connection is dropped with one Warn line; the record is kept."""
    logs = []
    cleaned = validate_report({"inverters": [{"device_id": "a:1", "inverter_type": "GE", "connection": "lan"}]}, "a", logs.append)
    assert "connection" not in cleaned["inverters"][0]
    assert logs == ["Warn: Coordinator: a inverters connection 'lan' is not local or cloud - dropped"], logs

def test_online_must_be_bool():
    """online is a bool structural field: a string is dropped with the bool warning."""
    logs = []
    cleaned = validate_report({"inverters": [{"device_id": "a:1", "online": "yes"}]}, "a", logs.append)
    assert "online" not in cleaned["inverters"][0]
    assert logs == ["Warn: Coordinator: a inverters online is not a bool - dropped"], logs
```

and in `test_discovery_contract.py`:

```python
def test_driven_record_without_connection_fails():
    """validated_inverters() refuses a driven record with no connection, naming the device."""
    try:
        validated_inverters({"inverters": [{"device_id": "x:1", "inverter_type": "GE"}]})
    except AssertionError as error:
        assert "x:1" in str(error) and "connection" in str(error), error
    else:
        raise AssertionError("a record without connection passed")
```

Add each to its module's run function.

- [ ] **Step 2: Run them to verify they fail**

Run: `cd coverage && ./run_all --test coordinator --test discovery_contract > "$LOG" 2>&1; grep -E "FAIL|Error|PASS: .*connection|online" "$LOG" | head`
Expected: failures on all four (`inverter_record` has no `connection` keyword; the contract accepts the record).

- [ ] **Step 3: Implement** in `coordinator.py`: add the two constants; add `"connection", "online"` to the inverters structural tuple; add `"online"` to `BOOL_STRUCTURAL["inverters"]`; in `_validate_record`, a `connection` not in `CONNECTION_VALUES` is skipped with the exact log line above; add `connection` and `online` to `inverter_record()` (docstring: one sentence each) and to its `_record` field dict. In `discovery_contract.validated_inverters()`, assert every record with a non-empty `inverter_type` has `connection in CONNECTION_VALUES`, message `"{device_id} has no valid connection (local or cloud)"`.

- [ ] **Step 4: Run to verify they pass**

Run: the Step 2 command. Expected: the four new PASS lines. The reporter tests (Task 2) will now fail on the contract - that is expected and fixed next; do not commit until Task 2 passes.

### Task 2: Every inverter reporter sets `connection`

**Files:**
- Modify the `inverter_record(...)` calls in: `givtcp.py`, `gateway.py` (`"local"`); `alphaess.py`, `deye.py`, `enphase.py`, `fox.py`, `gecloud.py` (both calls: battery/gateway/EMS records and PV-only records), `growatt.py`, `hanchu.py`, `sigenergy.py`, `solis.py`, `solax.py`, `sunsynk.py`, `teslemetry.py` (`"cloud"`).
- Test: the existing reporter tests listed in `grep -l validated_inverters apps/predbat/tests/*.py`.

**Interfaces:**
- Consumes: Task 1's `connection` keyword.
- Produces: every reporter's records carry `connection`.

- [ ] **Step 1: Run the reporter tests to see them fail on the contract** (they are the failing tests for this task):

Run: `cd coverage && ./run_all -k alphaess -k deye -k enphase -k fox -k gateway -k growatt -k givtcp_component -k ge_cloud -k hanchu -k sunsynk -k sigenergy -k solis -k solax -k teslemetry > "$LOG" 2>&1; grep -c "has no valid connection" "$LOG"`
Expected: a count above 0.

- [ ] **Step 2: Add `connection=` to each call**, a constant per component as listed above. `gateway.py` has two calls; set it on both.

- [ ] **Step 3: Run Step 1's command plus Task 1's**

Expected: `grep -c "has no valid connection"` gives 0, and no FAIL lines.

- [ ] **Step 4: Document** the two fields in `docs/discovery-catalogue.md` (inverters structural fields table) and add a table "connection by reporter" with the 14 rows above.

- [ ] **Step 5: Commit**

```bash
git add apps/predbat/coordinator.py apps/predbat/tests/discovery_contract.py apps/predbat/tests/test_coordinator.py apps/predbat/tests/test_discovery_contract.py apps/predbat/*.py docs/discovery-catalogue.md
git commit -m "feat(discovery): connection and online on inverter records; every reporter says local or cloud"
```

### Task 3: The coordinator stops owning `givtcp_rest`

**Files:**
- Modify: `apps/predbat/bindings.py` (`BINDING_SETTINGS` loses `"givtcp_rest"`; its comment; `_has_control_method` is unchanged and keeps reading it)
- Modify: `apps/predbat/gecloud.py` (`GE_CLOUD_KNOWN_DIFFERENCES["givtcp_rest"]` text)
- Test: `apps/predbat/tests/test_bindings.py`, `apps/predbat/tests/test_discovery_automatic.py` (`test_accept_givtcp_rest_manual` is updated, not deleted)

**Interfaces:**
- Produces: `replay_bindings()` never writes `givtcp_rest`.

- [ ] **Step 1: Write the failing test** in `test_bindings.py`:

```python
def test_replay_never_writes_givtcp_rest():
    """A discovered record taking over a givtcp_rest slot leaves givtcp_rest exactly as args hold it."""
    apps_yaml = {"num_inverters": 1, "inverter_type": ["GE"], "givtcp_rest": ["http://h:6345"], "charge_rate": ["number.ab123456_charge_rate"]}
    args = copy.deepcopy(apps_yaml)
    record = {"device_id": "gecloud:AB123456", "inverter_type": "GEC", "connection": "cloud", "hardware_ids": {"serial": "AB123456"}, "entities": {"charge_rate": {"entity_id": "number.x"}}}
    bindings, _ = build_bindings(apps_yaml, args, [{"name": "gecloud", "records": [record]}], None)
    written = replay_bindings(bindings, apps_yaml, args, lambda arg, value, index=None: args.__setitem__(arg, value) if index is None else None)
    assert "givtcp_rest" not in [setting for setting, _ in written], written
    assert args["givtcp_rest"] == ["http://h:6345"]
```

Also update `test_accept_givtcp_rest_manual` so it asserts `givtcp_rest` is unchanged after the takeover (read the test first; keep its other assertions).

- [ ] **Step 2: Run to verify it fails**

Run: `cd coverage && ./run_all --test bindings --test discovery_automatic > "$LOG" 2>&1; grep -E "FAIL|Error" "$LOG" | head`
Expected: both tests fail (`givtcp_rest` is written as None).

- [ ] **Step 3: Implement**: remove `"givtcp_rest"` from `BINDING_SETTINGS` and rewrite the membership comment to say why (component startup and `components.restart()` read it from live args; clearing it disables or renumbers GivTCP). Change the GE Cloud known-difference text to `"the previous automatic configuration deletes the whole key, discovery never writes it (component startup and restart read it)"`. Grep for other uses of `"givtcp_rest"` in `bindings.py`, `coordinator.py`, `gecloud.py`, `tests/discovery_contract.py` and fix any that assumed ownership (`GE_CLOUD_DELETED_SETTINGS` stays: the checker still compares the legacy delete, now always a known difference).

- [ ] **Step 4: Run to verify they pass**, plus `--test ge_cloud`. Expected: no FAIL.

- [ ] **Step 5: Commit** `fix(discovery): never write givtcp_rest - restart reads it to start GivTCP`.

### Task 4: One device, one slot - grouping in `build_bindings`

**Files:**
- Modify: `apps/predbat/bindings.py` (`_discovered_entry`, `build_bindings`, new helpers and constants)
- Test: `apps/predbat/tests/test_bindings.py`

**Interfaces:**
- Consumes: records with `connection`, `composition`, `hardware_ids.serial`, `serials`.
- Produces:
  - `COMPOSITION_RANK = {"ems": 2, "gateway": 1}` (missing key -> 0), `CONNECTION_ORDER = {"local": 0, "cloud": 1}` (missing -> 2).
  - Discovered entries carry `"connection"` and `"composition"` (None when the record has none).
  - `bindings["standby"]`: a list, sorted by `(source, device_id)`, of `{"source", "device_id", "serials", "connection", "composition", "active_source", "active_composition", "shadows"}`; `shadows` is the lowest slot of a placed entry sharing a serial, None if that entry got no slot. Always present (empty list when no group has two sources).
  - `_group(items) -> list[list]` where an item is a fresh `(source, record)` or a retained entry; items sharing a casefolded serial are linked transitively; an item with no serial is its own group.

- [ ] **Step 1: Write the failing tests.** Helper at the top of the new block:

```python
def _rec(source_conn, device_id, serial, composition="direct", serials=None, entities=None):
    """A driven record for the grouping tests."""
    return {"device_id": device_id, "inverter_type": "GE", "connection": source_conn, "composition": composition, "hardware_ids": {"serial": serial} if serial else {}, "serials": serials or [], "entities": entities or {"charge_rate": {"entity_id": "number.{}_charge_rate".format(device_id.replace(":", "_"))}}}

def _src(name, *records):
    """One opted-in source."""
    return {"name": name, "records": list(records)}
```

Tests (assert exactly these):

```python
def test_group_local_wins():
    """GivTCP and GE Cloud report one inverter (serial case differs): one slot, from givtcp; gecloud standby shadowing slot 0."""
    sources = [_src("gecloud", _rec("cloud", "gecloud:AB123456", "AB123456")), _src("givtcp", _rec("local", "givtcp:ab123456", "ab123456"))]
    bindings, _ = build_bindings({}, {}, sources, None)
    assert [(e["slot"], e["source"]) for e in bindings["inverters"]] == [(0, "givtcp")]
    assert [(s["source"], s["active_source"], s["shadows"]) for s in bindings["standby"]] == [("gecloud", "givtcp", 0)]

def test_group_ems_stays_with_cloud():
    """A direct record never stands in for an ems one: gecloud ems active, givtcp direct standby."""
    sources = [_src("gecloud", _rec("cloud", "gecloud:AB123456", "AB123456", composition="ems")), _src("givtcp", _rec("local", "givtcp:AB123456", "AB123456"))]
    bindings, _ = build_bindings({}, {}, sources, None)
    assert [e["source"] for e in bindings["inverters"]] == ["gecloud"]
    assert bindings["standby"][0]["composition"] == "direct" and bindings["standby"][0]["active_composition"] == "ems"

def test_group_gateway_like_for_like():
    """GivTCP gateway (2 AIOs) and GE Cloud gateway: one slot from givtcp."""
    gw = ["AA111111", "BB222222"]
    sources = [_src("gecloud", _rec("cloud", "gecloud:GW000001", "GW000001", composition="gateway", serials=gw)), _src("givtcp", _rec("local", "givtcp:GW000001", "GW000001", composition="gateway", serials=gw))]
    bindings, _ = build_bindings({}, {}, sources, None)
    assert [e["source"] for e in bindings["inverters"]] == ["givtcp"]

def test_group_gateway_beats_own_aio_endpoint():
    """Within one source: a GivTCP AIO endpoint behind a GivTCP gateway endpoint is standby."""
    gw = ["AA111111", "BB222222"]
    sources = [_src("givtcp", _rec("local", "givtcp:GW000001", "GW000001", composition="gateway", serials=gw), _rec("local", "givtcp:AA111111", "AA111111"))]
    bindings, _ = build_bindings({}, {}, sources, None)
    assert [e["device_id"] for e in bindings["inverters"]] == ["givtcp:GW000001"]
    assert [s["device_id"] for s in bindings["standby"]] == ["givtcp:AA111111"]

def test_group_unrelated_records_untouched():
    """Records sharing no serial are placed exactly as before, in source then report order."""
    sources = [_src("gecloud", _rec("cloud", "gecloud:CC333333", "CC333333")), _src("givtcp", _rec("local", "givtcp:AB123456", "AB123456"))]
    bindings, _ = build_bindings({}, {}, sources, None)
    assert [e["device_id"] for e in bindings["inverters"]] == ["gecloud:CC333333", "givtcp:AB123456"] and bindings["standby"] == []

def test_group_late_local_keeps_slot():
    """GE Cloud placed alone first; GivTCP then reports the same serial: givtcp takes slot 0, no move warning."""
    first, _ = build_bindings({}, {}, [_src("gecloud", _rec("cloud", "gecloud:AB123456", "AB123456"))], None)
    second, warnings = build_bindings({}, {}, [_src("gecloud", _rec("cloud", "gecloud:AB123456", "AB123456")), _src("givtcp", _rec("local", "givtcp:AB123456", "AB123456"))], first)
    assert [(e["slot"], e["source"]) for e in second["inverters"]] == [(0, "givtcp")]
    assert not [w for w in warnings if "moved" in w], warnings

def test_group_retained_entry_still_groups():
    """GivTCP active, then reports no driven record: its slot is retained and gecloud stays standby (no second slot)."""
    first, _ = build_bindings({}, {}, [_src("gecloud", _rec("cloud", "gecloud:AB123456", "AB123456")), _src("givtcp", _rec("local", "givtcp:AB123456", "AB123456"))], None)
    second, _ = build_bindings({}, {}, [_src("gecloud", _rec("cloud", "gecloud:AB123456", "AB123456")), _src("givtcp")], first)
    assert [(e["slot"], e["source"]) for e in second["inverters"]] == [(0, "givtcp")]
    assert [s["source"] for s in second["standby"]] == ["gecloud"]

def test_group_serial_arrives_joins_group():
    """A GivTCP record with no serial is placed alone; when its serial arrives it joins the group, keeps slot 0 and releases slot 1."""
    first, _ = build_bindings({}, {}, [_src("gecloud", _rec("cloud", "gecloud:AB123456", "AB123456")), _src("givtcp", _rec("local", "givtcp:http://h:6345", None))], None)
    assert [e["source"] for e in first["inverters"]] == ["gecloud", "givtcp"]
    second, _ = build_bindings({}, {}, [_src("gecloud", _rec("cloud", "gecloud:AB123456", "AB123456")), _src("givtcp", _rec("local", "givtcp:AB123456", "AB123456"))], first)
    assert [(e["slot"], e["device_id"]) for e in second["inverters"]] == [(0, "givtcp:AB123456")]
```

- [ ] **Step 2: Run to verify they fail**

Run: `cd coverage && ./run_all --test bindings > "$LOG" 2>&1; grep -E "FAIL|Error|KeyError" "$LOG" | head`
Expected: failures (no `standby` key; two slots).

- [ ] **Step 3: Implement** in `bindings.py`. After `fresh` and `retained` are built and before `candidate_serials`:

1. `groups = _group(fresh items + retained entries)`.
2. For each group with more than one source: `top = max(rank)`; candidates are items with that rank; the active source is the candidate source with the smallest `(CONNECTION_ORDER.get(connection, 2), source name)`; items of the active source at rank `top` stay; every other item is standby. A group with one source applies only the rank rule (an item below `top` is standby; this is what puts a GivTCP AIO endpoint behind its own gateway endpoint on standby, and leaves GE Cloud-only groups as today since GE Cloud never reports a battery and its gateway together).
3. Standby fresh items are removed from `fresh`; standby retained entries are removed from `retained`.
4. Stickiness: keep `previous_slots` by device_id; add `previous_serial_slots = {serial: slot}` over every previous discovered entry. A fresh entry with no device_id match takes `min(previous_serial_slots[s] for s in its serials if s in previous_serial_slots)` as its sticky slot when there is one.
5. After `_compact`, compute `shadows` for each standby item and put the list on the bindings.

`_discovered_entry()` adds `"connection": record.get("connection")` and `"composition": record.get("composition")`. Update `build_bindings`'s docstring with the grouping rule (one paragraph).

- [ ] **Step 4: Run to verify they pass**, together with `--test discovery_automatic --test coordinator` (GE Cloud-only behaviour must not change). Expected: no FAIL.

- [ ] **Step 5: Commit** `feat(discovery): one slot per device - group records by serial, local wins like for like`.

### Task 5: The coordinator logs standby once and exposes it

**Files:**
- Modify: `apps/predbat/coordinator.py` (`_configure_pass`, new `_note_once`, new `standby_records`)
- Modify: `apps/predbat/component_base.py` (new `discovery_standby`)
- Test: `apps/predbat/tests/test_discovery_automatic.py`

**Interfaces:**
- Consumes: `bindings["standby"]` (Task 4).
- Produces: `Coordinator.standby_records(source) -> list[dict]` (deep copy of that source's standby entries from the last pass); `ComponentBase.discovery_standby() -> list[dict]` ([] with no coordinator). Info lines, each logged once per process (a set like `self.warned`):
  - same composition: `"Coordinator: inverter slot {slot}: {serial} is reported by {active} ({active_connection}) and {source} ({connection}) - configured from {active}"`
  - lower composition: `"Coordinator: inverter slot {slot}: {serial} is reported by {source} as {composition} but by {active} as {active_composition} - configured from {active}, {source} cannot drive it as {active_composition} yet"`
  - `{serial}` is the first of the standby item's serials that the active entry also has; `{slot}` is `shadows`, `-` when None.

- [ ] **Step 1: Write the failing tests** in `test_discovery_automatic.py`, using its `_setup()` / `_report()` helpers with a second source `givtcp` built the same way (`connection="local"`):
  - `test_standby_info_logged_once`: report gecloud then givtcp for one serial, then refile both unchanged reports; the first Info line above appears exactly once in the log and no `Warn:` line mentions the serial.
  - `test_standby_records_exposed`: after that, `coordinator.standby_records("gecloud")` has one entry with `active_source == "givtcp"` and `standby_records("givtcp") == []`.
  - `test_standby_ems_line`: gecloud `composition="ems"`, givtcp direct: the second template appears once, with `{source}` givtcp.

- [ ] **Step 2: Run to verify they fail.** `--test discovery_automatic`. Expected: AttributeError / missing lines.

- [ ] **Step 3: Implement.** In `_configure_pass`, after `self.bindings = bindings`, log each standby entry's line through `_note_once` (Info level: the `"Coordinator: "` prefix with no `Warn:`). Log these every pass (not only when `written`), since a standby change may write nothing. `standby_records` reads `self.bindings` under `self.lock`.

- [ ] **Step 4: Run to verify they pass.** Expected: no FAIL.

- [ ] **Step 5: Commit** `feat(discovery): say once which source configures a shared inverter`.

### Task 6: Manual GivTCP slots are taken over by URL

**Files:**
- Modify: `apps/predbat/bindings.py` (`_manual_entries`, `_allocate`, `_place`, new `_normalise_url`, new `_record_rest_url`)
- Test: `apps/predbat/tests/test_bindings.py`

**Interfaces:**
- Consumes: a record's `hardware_ids["rest_url"]` (set by GivTCP in Task 7).
- Produces: manual entries carry `"rest_url"` (the snapshot's `givtcp_rest` entry at that slot, normalised, or None); `_normalise_url(value) -> str | None` strips whitespace and one trailing `/`, None for a non-string or empty value. A manual slot matches an entry when they share a serial **or** both have the same `rest_url`. The takeover warning, when the match was by URL only: `"Inverter slot {slot}: {source} inverter at {url} is also configured manually in apps.yaml - discovery is taking over this slot"`; the serial wording is unchanged.

- [ ] **Step 1: Write the failing tests:**

```python
def test_manual_slot_taken_over_by_url():
    """A template slot naming no serial is taken over by the GivTCP record at its givtcp_rest URL; num_inverters stays 1."""
    apps_yaml = {"num_inverters": 1, "inverter_type": ["GE"], "givtcp_rest": ["http://h:6345/ "], "charge_rate": ["number.givtcp_{geserial}_charge_rate"]}
    record = _rec("local", "givtcp:AB123456", "AB123456")
    record["hardware_ids"]["rest_url"] = "http://h:6345"
    bindings, warnings = build_bindings(apps_yaml, copy.deepcopy(apps_yaml), [_src("givtcp", record)], None)
    assert [(e["slot"], e["origin"], e["source"]) for e in bindings["inverters"]] == [(0, "discovered", "givtcp")]
    assert "Inverter slot 0: givtcp inverter at http://h:6345 is also configured manually in apps.yaml - discovery is taking over this slot" in warnings, warnings

def test_manual_slot_other_url_untouched():
    """A manual slot with a different URL and no shared serial is never changed."""
    apps_yaml = {"num_inverters": 1, "inverter_type": ["GE"], "givtcp_rest": ["http://other:6345"], "charge_rate": ["number.x_charge_rate"]}
    record = _rec("local", "givtcp:AB123456", "AB123456")
    record["hardware_ids"]["rest_url"] = "http://h:6345"
    bindings, _ = build_bindings(apps_yaml, copy.deepcopy(apps_yaml), [_src("givtcp", record)], None)
    assert [(e["slot"], e["origin"]) for e in bindings["inverters"]] == [(0, "manual"), (1, "discovered")]
```

- [ ] **Step 2: Run to verify they fail.** `--test bindings`. Expected: the first test places the record at slot 1.

- [ ] **Step 3: Implement** as in Interfaces. `_record_rest_url(record)` returns the normalised `hardware_ids.rest_url` or None. In `_allocate` and `_place`, a match is serial-or-URL; `_place` picks the serial wording when a serial is shared, else the URL wording.

- [ ] **Step 4: Run to verify they pass**, plus `--test discovery_automatic`. Expected: no FAIL.

- [ ] **Step 5: Commit** `feat(discovery): a GivTCP record takes over the manual slot at its givtcp_rest URL`.

### Task 7: GivTCP's records - connection, online, URL and Gateways

**Files:**
- Modify: `apps/predbat/givtcp_rest.py` (new `last_updated()`, new `gateway_aio_serials()`)
- Modify: `apps/predbat/givtcp.py` (`build_discovery`, `run` keeps the set of endpoints that answered the last poll as `self.last_answered`)
- Test: `apps/predbat/tests/test_givtcp_rest.py`, `apps/predbat/tests/test_givtcp_component.py`

**Interfaces:**
- Consumes: `ONLINE_MAX_AGE`, `inverter_record(connection=, online=)`.
- Produces:
  - `GivTCPRest.last_updated() -> datetime | None`: `Stats.Last_Updated_Time` parsed as an aware datetime, None when absent or unparsable.
  - `GivTCPRest.gateway_aio_serials() -> list[str]`: when `inverter_type()` is `Gateway` (case-insensitive), the non-empty `Inverters.AIO_<n>.AIO_<n>_Serial_Number` values in AIO order; otherwise `[]`.
  - GivTCP records: `connection="local"`; `online = n in self.last_answered and (updated is None or now - updated <= ONLINE_MAX_AGE)` with `now` the component's `now_utc_exact`; `hardware_ids` gains `"rest_url": rest.inverter.rest_api`.
  - A Gateway endpoint with two or more AIOs: `composition="gateway"`, `serials=gateway_aio_serials()`, everything else as today.
  - A Gateway endpoint with fewer than two AIOs: `inverter_type=None`, `composition="gateway"`, `control=False`, `serials` the AIO serials, no `entities`. If no other discovered endpoint's serial (casefolded) is among those serials, log once per gateway URL: `"Warn: GivTCP: the Gateway at {url} has one AIO ({serial}) behind it and cannot control it - add the AIO's own GivTCP endpoint to givtcp_rest"` (`{serial}` `unknown` when the list is empty).

- [ ] **Step 1: Write the failing tests.** In `test_givtcp_rest.py`: `last_updated()` on `{"Stats": {"Last_Updated_Time": "2026-12-04T08:00:00+00:00"}}` equals that aware datetime, and is None for `{}` and for `"garbage"`; `gateway_aio_serials()` on a blob whose details say `Invertor_Type: "Gateway"` with `Inverters: {"AIO_1": {"AIO_1_Serial_Number": "AA111111"}, "AIO_2": {"AIO_2_Serial_Number": "BB222222"}}` gives `["AA111111", "BB222222"]`, and `[]` for an `All_in_one` blob. In `test_givtcp_component.py` (use `_make_component`, `_rest_data_blob`, `_mark_discovered`):
  - `_test_record_connection_online_url`: a discovered endpoint that answered, data 2 minutes old: `connection == "local"`, `online is True`, `hardware_ids["rest_url"] == "http://givtcp:6345"`.
  - `_test_record_offline_when_stale`: same with `Last_Updated_Time` 11 minutes old: `online is False`. Not in `last_answered`: `online is False`.
  - `_test_record_gateway_two_aios`: gateway blob with two AIOs: `composition == "gateway"`, `serials == ["AA111111", "BB222222"]`, `inverter_type == "GE"`.
  - `_test_record_gateway_one_aio_not_driven`: gateway blob with one AIO and no other endpoint: record has no `inverter_type`, `control is False`; the Warn line above appears once over two `build_discovery()` calls. With a second endpoint whose serial is that AIO's: no Warn.
  Record the data age with the component's clock, not the wall clock.

- [ ] **Step 2: Run to verify they fail.** `--test givtcp_rest --test givtcp_component`. Expected: AttributeError / missing fields.

- [ ] **Step 3: Implement** per Interfaces. `run()` sets `self.last_answered = set(answered)` after each poll (initialise to `set()` in `initialize`). Keep `build_discovery()`'s docstring accurate: add one paragraph on connection/online/rest_url and the Gateway rules.

- [ ] **Step 4: Run to verify they pass**, plus `--test discovery_contract`. Expected: no FAIL.

- [ ] **Step 5: Commit** `feat(givtcp): records say local, online, their URL and how a Gateway is wired`.

### Task 8: GE Cloud's records - online, and its checker knows standby

**Files:**
- Modify: `apps/predbat/gecloud.py` (`build_discovery`, `_check_automatic_config`, new pure `status_fresh`)
- Test: `apps/predbat/tests/test_ge_cloud.py`

**Interfaces:**
- Consumes: `ONLINE_MAX_AGE`, `ComponentBase.discovery_standby()` (Task 5).
- Produces:
  - `status_fresh(status, now) -> bool` (module level): True when `status["time"]` parses as an ISO time (a trailing `Z` accepted) no older than `ONLINE_MAX_AGE` before `now`; False otherwise, including a missing status.
  - Each battery, Gateway or EMS record gets `online=status_fresh(self.status.get(device), now)` for the device it controls (`controlled[index]`); PV-only records get none.
  - In the checker, a legacy logical inverter whose device's `device_id` is in `discovery_standby()` logs once at Info `"Info: GECloud: inverter {index} ({device}) is configured from {active_source}, which reports the same inverter"` instead of the "no slot" Warn, and its per-slot settings are not compared.

- [ ] **Step 1: Write the failing tests:** `_test_status_fresh` (`time` 5 minutes before `now` -> True; 11 minutes -> False; missing / unparsable -> False); `_test_discovery_online` (a record's `online` follows its device's status time); `_test_checker_standby_is_info` (stub `discovery_standby` to return the device's entry: the Info line appears, no Warn line, return value `[]`).

- [ ] **Step 2: Run to verify they fail.** `--test ge_cloud`.

- [ ] **Step 3: Implement** per Interfaces.

- [ ] **Step 4: Run to verify they pass.** Expected: no FAIL.

- [ ] **Step 5: Commit** `feat(gecloud): records say whether their status is fresh; the checker accepts standby inverters`.

### Task 9: GivTCP opts in - `_legacy_bindings`, opt-in and checker

**Files:**
- Modify: `apps/predbat/givtcp.py` (`automatic_config`, new `_legacy_bindings`, new `apply_givtcp_legacy_bindings`, new `check_automatic_config`, new `GIVTCP_KNOWN_DIFFERENCES`; `claimed_from` and its handback go)
- Test: `apps/predbat/tests/test_givtcp_component.py`

**Interfaces:**
- Consumes: `allow_automatic_config`, `refresh_discovery`, `discovery_slot_map`, `discovery_standby`.
- Produces:
  - `GivTCPComponent._legacy_bindings() -> dict`: today's body of `automatic_config()` from fleet sizing to the last `set_arg_auto`, synchronous and pure (no `set_arg`, `set_arg_auto` or `log`), returning `{setting: value}` for `inverter_type`, `num_inverters` and every claimed key with the value it would have written. A key that is not claimed is absent.
  - `apply_givtcp_legacy_bindings(bound, args, apps_yaml) -> dict` (module level, pure): a copy of args with `bound` applied, where a `GIVTCP_AUTO_CONFIG_USER_WINS_KEYS` setting is left alone when `apps_yaml` gives it a non-None value that differs (what `set_arg_auto(..., overwrite=False)` did).
  - `GIVTCP_KNOWN_DIFFERENCES = {setting: reason}` for `pause_mode`, `pause_start_time`, `pause_end_time`, `charge_limit_enable`, `battery_voltage`, `discharge_target_soc` (reason: `"the previous automatic configuration binds it only when every inverter supports it, discovery per inverter (spec D10)"`).
  - `automatic_config()`: with `self.automatic` false, the existing Info line and return. With nothing discovered, the existing Warn. Otherwise `self.log("GivTCP: discovery configures the inverters from this component's report")`, then `allow_automatic_config(skip_settings=<GIVTCP_AUTO_CONFIG_POWER_KEYS + GIVTCP_AUTO_CONFIG_VOLTAGE_KEYS when any discovered endpoint has givtcp_rest_power_ignore, else ()>, keep_user_settings=GIVTCP_AUTO_CONFIG_USER_WINS_KEYS, include_pv_only=False)`; on True `self.refresh_discovery()`, on False one Warn `"Warn: GivTCP: automatic configuration needs the discovery coordinator, which is not available - no inverter is configured"` (once). Keep the `givtcp_rest_power_ignore` Info line and `_note_export_limit_mismatch(claimed="export_limit" in self._legacy_bindings())`. For an endpoint in `self.rest` that has never answered, log once `"Warn: GivTCP: no inverter has answered yet at {url} - it is not configured until it answers"`. The per-key "leaving X to your apps.yaml config" lines go (discovery decides per inverter).
  - `check_automatic_config(slots) -> list[str]`: never raises (a failure is one Info line, returns []), logs each line once per process. For each discovered endpoint `n` with a driven record, find its slot by `discovery_slot_map().get(device_id(n))`. No slot and the record is standby or a not-driven Gateway: skip (the coordinator already said why). No slot otherwise: Warn `"Warn: GivTCP: discovery gave inverter {n} ({url}) no slot, the previous automatic configuration would configure it"`. Then compare legacy entry `[n]` with `args[setting][slot]` for per-slot settings, `SUMMED_SETTINGS` as an ordered subsequence (as GE Cloud), scalars and `SITE_SETTINGS` directly, `num_inverters` not at all, skipped settings never. A difference on a `GIVTCP_KNOWN_DIFFERENCES` key, or a user-wins key where `apps_yaml` gives the slot a value, is Info `"Info: GivTCP: discovery differs on {setting} ({reason}): {where} is {actual}, the previous automatic configuration would set {expected}"`; anything else Warn `"Warn: GivTCP: discovery set {where} to {actual}, the previous automatic configuration would set {expected}"`. With no Warn line, log once `"GivTCP: discovery configuration matches the previous automatic configuration"`. Returns the Warn lines. Same threading contract as GE Cloud's checker (synchronous, no I/O, no lock, never calls `refresh_discovery()` or `allow_automatic_config()`).

- [ ] **Step 1: Migrate the existing tests first.** Every existing test that awaited `automatic_config()` and then asserted on args now asserts on `apply_givtcp_legacy_bindings(component._legacy_bindings(), args, apps_yaml)` through one helper `_legacy_args(component)` added at the top of the file. Tests of the `claimed_from` handback are replaced by one test that a key whose gate fails is absent from `_legacy_bindings()`. Tests of the removed "leaving X" log lines are deleted. Write `_legacy_args` so it fails today (`_legacy_bindings` does not exist).

- [ ] **Step 2: Write the new failing tests:**
  - `_test_legacy_bindings_is_pure`: calling it twice leaves `args` unchanged and logs nothing.
  - `_test_automatic_opts_in`: with a recording stub coordinator (`allow_automatic`, `report`): `automatic_config()` calls `allow_automatic("givtcp", skip_settings=(), keep_user_settings=GIVTCP_AUTO_CONFIG_USER_WINS_KEYS, include_pv_only=False)` and files a report; with `givtcp_rest_power_ignore` set, `skip_settings` is the power plus voltage keys.
  - `_test_automatic_off_configures_nothing`: `automatic=False`: no `allow_automatic` call, the existing Info line.
  - `_test_no_coordinator_warns_once`: bare base: the Warn above once over two calls; args unchanged.
  - `_test_checker_known_difference_is_info`: legacy binds `pause_mode` to None (fleet gate fails), live args bind it at the slot: an Info line naming `pause_mode`, return `[]`.
  - `_test_checker_unexpected_is_warn`: live `charge_rate[slot]` changed to `number.other`: one Warn line returned.
  - `_test_checker_never_raises`: `_legacy_bindings` patched to raise: one Info line, `[]`.

- [ ] **Step 3: Run to verify they fail.** `--test givtcp_component`. Expected: AttributeError on `_legacy_bindings`.

- [ ] **Step 4: Implement** per Interfaces. Move the body, do not rewrite its logic: every gate and comment in today's `automatic_config()` stays in `_legacy_bindings()`.

- [ ] **Step 5: Run to verify they pass.** `--test givtcp_component --test discovery_automatic`. Expected: no FAIL.

- [ ] **Step 6: Commit** `feat(givtcp): configure inverters through discovery; the old configuration becomes a logging checker`.

### Task 10: Acceptance tests

**Files:**
- Test: `apps/predbat/tests/test_discovery_automatic.py` (new block, added to `test_discovery_automatic_all`)

**Interfaces:**
- Consumes: everything above. Drive a real coordinator with a real `GivTCPComponent` (built as `test_givtcp_component._make_component` builds it, its `base` the coordinator test base) and GE Cloud reports built with the module's existing `_record`/`_report` helpers plus `connection="cloud"`.

- [ ] **Step 1: Write the tests** (spec acceptance numbers in brackets). Each asserts the final args and the log:
  - `test_accept_givtcp_template_rest_only` [1]: template snapshot (`num_inverters: 1`, `inverter_type: ["GE"]`, `givtcp_rest: ["http://givtcp:6345"]`, `geserial` unresolved), one endpoint answering: `num_inverters == 1`, slot 0 bound to `givtcp_0` entities, `givtcp_rest` unchanged, the URL takeover warning once, and no `Warn: GivTCP:` checker line except known differences.
  - `test_accept_givtcp_two_endpoints` [2]: both answer: slots 0 and 1 in endpoint order.
  - `test_accept_givtcp_and_gecloud_direct` [3]: one slot, `givtcp_0` entities; the standby Info line once; no `Warn: GECloud:` line.
  - `test_accept_givtcp_automatic_off` [4]: nothing configured from givtcp; entities published.
  - `test_accept_givtcp_power_ignore` [5]: the four power keys and `battery_voltage` keep their apps.yaml values.
  - `test_accept_givtcp_user_load_today` [6]: a user `load_today` sensor is kept.
  - `test_accept_gecloud_ems_keeps_givtcp_standby` [10]: GE Cloud `ems` and GivTCP direct for the same serials: slots from GE Cloud as before this change, GivTCP standby, the EMS Info line once.
  - `test_accept_gateway_two_aios_local_wins` [12], `test_accept_gateway_beats_aio_endpoint` [13], `test_accept_gateway_one_aio_uses_aio` [14] (with and without GE Cloud: the slot is bound to the AIO endpoint's entities, the Gateway takes none), `test_accept_gateway_one_aio_no_endpoint` [15] (no GivTCP slot; the GivTCP Warn once).

- [ ] **Step 2: Run them.** `--test discovery_automatic`. Any failure is a defect in Tasks 3-9: fix it there (TDD in that task's test module) and rerun.

- [ ] **Step 3: Commit** `test(discovery): GivTCP acceptance tests`.

### Task 11: Documentation, full suite and pre-commit

**Files:**
- Modify: `docs/components.md` (GivTCP is configured by discovery; using GivTCP and GE Cloud together; EMS sites stay with GE Cloud; one-AIO Gateway needs the AIO endpoint), `docs/apps-yaml.md` (`givtcp_automatic`, and the Gateway/AIO tips at the "If you have multiple GivEnergy AIO's" section point to automatic handling), `docs/discovery-catalogue.md` (standby entries, `hardware_ids.rest_url`).

- [ ] **Step 1: Write the docs.** One release-note paragraph goes in the PR description, not the docs: the slot of an unanswered GivTCP endpoint is no longer held; GivTCP and GE Cloud together give one slot; `givtcp_rest` is no longer cleared by discovery.

- [ ] **Step 2: Full suite.** `cd coverage && ./run_all > "$LOG" 2>&1; grep -E "FAIL|Error|passed|failed" "$LOG" | tail`. Expected: all pass.

- [ ] **Step 3: Pre-commit.** `git add -A` the new files first (pre-commit skips untracked files), then from the worktree root `cd coverage && ./run_pre_commit > "$LOG" 2>&1; grep -v Passed "$LOG" | head -30`. Expected: every hook Passed. Re-stage `.cspell/custom-dictionary-workspace.txt` if it was re-sorted.

- [ ] **Step 4: `detect_changes({scope: "compare", base_ref: "feat/discovery-automatic-config"})`** and check only the expected symbols moved.

- [ ] **Step 5: Commit** `docs: GivTCP through discovery`.
