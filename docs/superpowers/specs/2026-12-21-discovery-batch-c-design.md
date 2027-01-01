# Deye, AlphaESS and Hanchu automatic configuration through discovery

Roadmap section 3, batch C (`docs/superpowers/plans/2026-12-05-discovery-rollout-roadmap.md`), with section 6(a). The
last three inverter components, apart from the `dummy_inverter` test fixture, to hand their configuration to the
discovery coordinator, after batch A (SolaX, Enphase, Growatt) and batch B (Teslemetry, Sigenergy, Sunsynk).

Status: approved by the maintainer, 21 Dec 2026.

## Why

Deye, AlphaESS and Hanchu already report discovery records that name the entities their `automatic_config()` writes.
They still write the args themselves, once, on the first cycle. So they overwrite inverters configured by hand, and an
energy total or rating that arrives a cycle late is never bound until a restart. Converting them leaves one place that
decides inverter configuration, which roadmap section 5 (devices read their bindings, not args) needs.

## Goal and non-goals

Goal: the coordinator configures each component's inverters from its records, and the result equals what
`automatic_config()` writes today, except for the deliberate changes below. A passive checker logs any other
difference.

Non-goals:

- Car settings. AlphaESS's `car_charging_energy` and `car_charging_power` stay with the component (roadmap section 4).
- Switching to a backup source when one goes offline (roadmap section 2, held back by the maintainer).
- How each component works out its ratings. Deye's battery size stays the estimate it is today.
- Account-id takeover. All three name their entities by serial, so the serial match already finds a hand-written slot.
  None passes `match_account_ids` or `match_own_entities`.

## Approaches

The batch A/B recipe is used unchanged for the three components; there was one sensible way. One PR for all three was
rejected, as before: each component's exceptions are independent, and three small reviews are easier than one.

For `inverter_reserve_max` four ways were considered:

| Approach | Result |
|---|---|
| **Per inverter, the lower of the device's own limit and the user's value** | Chosen (maintainer, 21 Dec 2026) |
| One value for every inverter, the lowest any of them asks for | Considered first, then dropped: execute does not need it, and it weakens the other inverters' holds (below) |
| The user's value wins, as for `WRITTEN_TUNING` | A copied 98 would drain a Hanchu battery (below) |
| Hanchu keeps writing it itself | It would still overwrite inverters configured by hand |

Delivery: one plan, three PRs, in the order Deye, AlphaESS, Hanchu, each branched from `main`. The
`inverter_reserve_max` rule ships in the Hanchu PR, as its only user.

## Common to all three (the batch A/B recipe)

- `_legacy_bindings()` keeps the old writes, computed without writing them. `check_automatic_config(slots)` compares
  it with args at each record's slot (by `device_id`) and logs Info or Warn lines once each, never raising.
- `automatic_config()` opts in with `allow_automatic_config(...)`, files the report at once (`refresh_discovery()`),
  and returns True. `run()` asks each cycle, from the point where it calls it today, until it has opted in. With no
  coordinator it logs one warning and configures nothing. It never raises.
- The start-up gate is unchanged: a first poll with no telemetry still returns False before `automatic_config()`.
- Nothing to drive is already an error in all three (`run()` returns False with an empty `device_list`). No new code.
- Inverter slots configured by hand in `apps.yaml` are kept. Today all three overwrite the whole `inverter_type` list
  and `num_inverters`. A hand slot of the component's own `inverter_type` (`DeyeCloud`, `AlphaESSCloud`,
  `HanchuCloud`) that no record took gets a Warn, which stays when the rest of the checker is retired.
- `*_automatic_ignore_pv` maps to `skip_settings` for `pv_today` and `pv_power`. The record still binds PV.
- No `reset_settings`: none of the three writes `None`. The drift test asserts it.

### Energy totals: section 6(a)

`load_today`, `import_today`, `export_today` and `pv_today` follow Sunsynk's rule in all three:

- **Kept once seen.** When an inverter has reported a total, its binding stays for as long as Predbat runs, even if a
  later poll leaves the field out. Today a Deye or AlphaESS record drops it on such a poll, and Hanchu's drops one that
  is missing from an otherwise good reply, so under the coordinator the configuration would flip back and forth. The
  sensor keeps its last published value meanwhile, as Sunsynk's does.
- **All or none.** A total is bound only when every inverter in `device_list` has reported it. The coordinator adds the
  inverters' totals together, so binding some of them would under-count the load history.
- **An incomplete total goes in `skip_settings`**, so that the coordinator leaves args alone instead of clearing the
  user's own value. Growatt's ordering applies: a skip is added before `refresh_discovery()` and removed after it.
- **An inverter found later is an exception** (my call, matching Sunsynk). If a total is already bound for the others
  when a new inverter joins without one, the skip leaves args as they are, so the total covers only the others until
  the new inverter reports it. If it never does, that lasts until a restart, which then leaves the total to the user.
  The Warn below tells them. Putting the user's value back would need the coordinator to undo an earlier write.
- Today's "must be set manually" Warn stays, logged once.

What has been seen is held in memory, not stored, as for Sunsynk. After a restart a total is bound again once every
inverter has reported it.

Restarting a single component keeps the coordinator, its opt-in and the previous instance's report. Before the new
instance files its first report it takes over the skips the coordinator holds, adds its own, and lifts none until it has
filed a report itself, so a total in `args` keeps its value until a filed report binds it for every inverter.

### Ratings

Ratings (`soc_max`, `battery_rate_max`, `inverter_limit`, and Deye's `battery_min_soc`) become per inverter, as the
maintainer decided for batch B. An inverter that reports one is bound; one that does not falls back to the user's value
at its slot. Today it is all or none across the fleet. The checker compares them only where the old rule bound them.

With neither, the entry is blank. Predbat then uses its default for that inverter, and `validate_config()` reports a
configuration error for the setting. That is kept (my call): the user does need to set the value, and the converted
components already behave this way. So `blank_entries` is not added to the ratings.

## Per component

**Deye** (`deye.py`)

- No `keep_user_settings`: today it overwrites everything it binds.
- It lower-cases the serial in entity names and in its `device_list` copy. Records keep the serial as Deye gives it,
  and the coordinator matches serials without regard to case.

**AlphaESS** (`alphaess.py`)

- No `keep_user_settings`.
- `car_charging_energy` and `car_charging_power` are still written by the component, but once opted in it works out the
  charger list every cycle and writes it when it changes. Writing only on opting in would leave the list behind
  `load_today`, which now follows the fleet, and Predbat subtracts the car energy from that load: an unbound system's
  charging would come off another's, and a late counter or system would be missed. A charger seen once is remembered; it
  is listed while its system is in `device_list` or `load_today` names its load sensor. An emptied list goes back to the
  `apps.yaml` value, or is removed; an instance that has written nothing clears nothing, and a setting something else
  has set since is left alone. `log_undecided_hybrid()` stays
  at the opt-in.
- The two "set `export_limit` yourself" and rating Warns stay, logged once.
- A system unbound with the unbind switch leaves `device_list`. With others still present, its slot is now released and
  `num_inverters` falls, where today args went on naming it. The log line telling the user to edit `apps.yaml` changes
  to match. If it was the only system there is no report to file, so the slot is retained, as today.
- If `apps.yaml` itself configures the unbound system, its slot becomes a hand-configured one again and stays, with
  `num_inverters` unchanged, because hand slots are always kept (my call). The log line covers both cases: it still
  tells the user to remove the system from `apps.yaml` if it is there.

**Hanchu** (`hanchu.py`)

- An energy total the user names in `apps.yaml` wins, as today (`overwrite=False`, #6149), and is theirs as a whole. It
  goes in `skip_settings`, not `keep_user_settings`, as GivTCP does: the kept rule works per slot and would add the
  second inverter's counter to a whole-house total (#6562).
- `inverter_reserve_max`: the record binds it as a value, this device's own limit. Today each record's rating carries
  the lowest across the fleet; it becomes the device's own too.
- The export limit Warn stays, logged once.

## `inverter_reserve_max`: a limit per inverter

Hanchu holds the battery with a reserve setting that normally goes no higher than 45%. Predbat decides whether it can
hold a charge level on the reserve by comparing that level with `inverter_reserve_max`. If the user has 98 there (the
GivTCP and Huawei templates set it), Predbat would hold 80% by writing a reserve of 81, the inverter would cap it at
45, and the battery would drain to 45%. So a higher user value must never win.

**Limits that differ between inverters are safe.** The plan does not read `inverter_reserve_max`: it gives one combined
target, which `adjust_battery_target_multi()` splits into a target per inverter, and `execute_plan()` compares each
target with that inverter's own `reserve_max`. The `test_execute.py` harness was run on 21 Dec 2026 with two inverters
at 98/45 and at 45/45, for a freeze charge, holds at and above the target, and a car hold. The targets and discharge
rates were the same in every case; only the way of holding differed (reserve, or the charge window left open at the
target). Forcing 45 onto the other inverter lowered its reserve backstop from 81% to 45% in a car hold without a timed
pause, and from 61% to 45% while a timed-pause inverter drained to a 60% target.

The rule, in `bindings.py`, for a new set of settings holding only `inverter_reserve_max`:

- It is decided only when the record of some inverter the coordinator configures binds it. Otherwise args are left
  exactly as they are, so no other site changes. A record on standby does not count.
- An inverter whose record binds a limit gets the lower of that limit and the user's value for it.
- Every other inverter, discovered or configured by hand, gets the user's value for it. With none it gets 100,
  Predbat's default, written out: `validate_config()` rejects a blank entry in an integer setting.
- The user's value for an inverter is the list entry at its slot, or a single value, which counts for every inverter
  as Predbat reads it today (`single_value_ok`). This differs from `WRITTEN_TUNING`, where a single value is the first
  inverter's only.
- The user's value is read from the `apps.yaml` snapshot, never from live args, so an earlier pass's result is not
  taken for the user's and an entry can rise again when a device's limit does.
- An `apps.yaml` value that is not a number cannot be compared: the device's own limit is used, with one Warn (my call).
- Once written it is not cleared if no record binds it any more, as for `WRITTEN_TUNING` (my call). A restart clears it.
- It stays out of `BINDING_SETTINGS`: it never marks a slot as configured by hand.
- A value set through the manual API still overrides it, as today.

One Info line names the inverter, the limit and the user's value when the limit lowers it.

Examples:

| Site | `apps.yaml` | Result |
|---|---|---|
| One Hanchu, limit 45 | none | `[45]` |
| One Hanchu, limit 45 | `98` | `[45]` |
| One Hanchu, limit 45 | `30` | `[30]` |
| Two Hanchus, limits 45 and 40 | none | `[45, 40]` |
| Hanchu (45), then a discovered GE Cloud inverter | `98` | `[45, 98]` |
| Hanchu (45), then a discovered GE Cloud inverter | none | `[45, 100]` |
| Hand-configured inverter in slot 0, Hanchu (45) in slot 1 | `98` | `[98, 45]` |
| Hand-configured inverter in slot 0, Hanchu (45) in slot 1 | `[90, 30]` | `[90, 30]` |
| No Hanchu | `98` | `98`, untouched |

## Behaviour changes (for the release note)

- Deye, AlphaESS, Hanchu: inverters you configured by hand in `apps.yaml` keep their slots.
- All three: an energy total or rating that arrives after start-up is configured without a restart, as is an inverter
  found later.
- All three: a rating one inverter reports is used even if another inverter does not report it.
- Hanchu: an `inverter_reserve_max` in `apps.yaml` lower than the inverter's limit is now used. A higher one is still
  reduced to the limit, but only for the Hanchu: other inverters keep yours, or the default.
- AlphaESS: a system you unbind is dropped from the plan while other systems remain, unless `apps.yaml` configures it.

## Testing

- The recipe's acceptance tests, per component, with the real component and coordinator and a quiet checker: one
  inverter, several, values set by hand, and an `apps.yaml` that already holds the whole old configuration.
- Energy totals: a field missing from one poll changes nothing; one inverter reporting a cycle late never gives a
  partial total; a total incomplete from the start leaves the user's value in place throughout; an inverter that joins
  later without a total leaves the others' total bound, and is added once it reports.
- Every row of the `inverter_reserve_max` table, plus a standby record, a limit that rises, a value that is not a
  number, and a second pass that writes nothing. Each result passes `validate_config()`.
- `execute_plan()` with limits that differ between two inverters, for the cases above (`reserve_max_array` in
  `test_execute.py`), so the claim this rule rests on stays true.
- AlphaESS: unbinding one of two discovered systems, one of two that `apps.yaml` configures, and the only system. Car settings written once, on opting in.

## Documentation

- `docs/components-inverters.md`: each component's section, and the list of converted components.
- `docs/discovery-catalogue.md`: the converted components, and the `inverter_reserve_max` rule beside "Tuning a record
  names".
- `docs/apps-yaml-advanced.md`: "Inverter reserve maximum" says discovery lowers it for an
  inverter with a lower limit of its own.
- The roadmap: batch C and 6(a) ticked as the PRs merge. The first PR also records two decisions of 21 Dec 2026: "Hub
  start-up from stored records" is dropped, and section 2 is held until batch C is done, with the finding that a Hub
  that has lost its cloud link runs its last plan itself.

## Rollout

predbat.com alpha ring per component, comparing each site's configuration and the checker's lines before and after.

## Left to the builder

- Whether the three components share helpers for the energy rule and checker. Seven copies already exist; a shared one
  is welcome in new code, but converting the older components is not part of this.
- Test fixtures, exact log wording, and how existing tests read the old configuration, all as in batch B.
- PR #6216 is open on `hanchu.py`. If it merges first, rebase onto it.
