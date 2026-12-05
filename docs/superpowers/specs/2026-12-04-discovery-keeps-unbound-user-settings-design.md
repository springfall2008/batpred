# Discovery keeps the user's value for settings a record does not bind

A small change to the discovery coordinator (`bindings.py`), following GE Cloud (#6188), GivTCP (#6514), Fox (#6517, #6518) and Solis (#6523).

## Why

At a discovered slot, the coordinator decides every per-inverter `BINDING_SETTINGS` member. Today, what happens to one the slot's record does not bind depends on the component:

| Component | Unbound setting | How |
|-----------|-----------------|-----|
| GE Cloud | cleared | no option passed |
| GivTCP | kept for six named settings, cleared otherwise | `GIVTCP_FALLBACK_USER_SETTINGS`, a literal list |
| Fox (#6518) | kept | `FOX_FALLBACK_USER_SETTINGS`, derived from `BINDING_SETTINGS` |
| Solis | kept | `SOLIS_FALLBACK_USER_SETTINGS`, derived from `BINDING_SETTINGS` |

Two problems follow.

- **GE Cloud and GivTCP clear more than their old configurations did** (verified 4 Dec 2026 against `_legacy_bindings()`):
  - A full GE Cloud record never binds `battery_calibration`, `battery_charge_today`, `battery_discharge_today`, `battery_min_soc`, `battery_size_power`, `battery_voltage`, `idle_start_time`, `idle_end_time`, `schedule_write_button` or `soc_kw`. The old configuration never touched any of them. Since #6188 a value the user set for one is deleted. (`export_limit` is unbound too, but GE Cloud's `keep_user_settings` already keeps it.)
  - The old GivTCP configuration set nothing to `None`. The coordinator clears every setting its record does not bind outside the six.
  - This is the gap #6518 fixed for Fox and #6523 avoided for Solis.
- **A new `BINDING_SETTINGS` member silently means "cleared" for GE Cloud and GivTCP and "kept" for Fox and Solis.** #6524 (`battery_size_power_source_is_dc`) shows it: a GE Cloud user's hand-set value is deleted on replay, while a Solis user's list is kept.

The design's original reason for clearing ("the coordinator owns the whole inverter configuration and clears whatever no report binds") came from resetting another integration's leftovers. The old GE Cloud configuration did that for exactly the settings it wrote (verified 5 Dec 2026 against `_legacy_bindings()`): it assigned every one of them, so a device without the register got `None` (`build_entities()` returns `None` when no device has it, and a `None` entry for a device that lacks it), and a GivTCP template's entity for a control the device lacks did not stay bound. That covers the pause and discharge-target controls it sets to `None` explicitly, the percentage rates, and also `charge_rate`, `discharge_rate`, `reserve`, `charge_limit`, `charge_limit_enable` and the two `scheduled_*_enable` switches. It never wrote the 11 settings above, so it never cleared them. `givtcp_rest` is outside `BINDING_SETTINGS` and handled separately. The old GivTCP configuration cleared nothing: `_per_endpoint_values()` keeps every other slot's value.

## Goals

- One rule for every component: at a discovered slot, a per-inverter setting the record does not bind keeps the user's own `apps.yaml` value for that slot.
- A component names only the settings it resets, which are the ones its old configuration wrote (and so cleared where a device lacked them).
- Restore what each old configuration did. Nothing a site has today is lost that the old configuration kept.

## Non-goals

- Changing what any record binds, the keep (`keep_user_settings`), skip or summed-setting rules, or `WRITTEN_TUNING`.
- Changing how a single (non-list) value is read: it stays inverter 0's (Trefor, 4 Dec 2026).
- Where #6524's new setting belongs. That PR is reviewed separately; `WRITTEN_TUNING` is still the better home.

## Anti-goals

- A GivTCP template's entity for a control a GE Cloud device lacks staying bound (pause, discharge target, a rate, the charge-limit switch). GE Cloud's resets must still clear it.
- A checker that newly warns. `check_automatic_config()` compares only what the old configuration bound, and a kept value is one it never bound.
- A component that clears a hand-set value its old configuration kept.

## Approaches

- **A. Keep is the coordinator's default; a component names what it resets.** *(Recommended.)* One rule, and a new setting is kept everywhere unless a component says otherwise. GE Cloud passes its resets. GivTCP, Fox and Solis pass nothing.
- **B. GE Cloud and GivTCP derive a fallback set as Fox and Solis do.** Smallest diff, but the rule stays per component, and the next converted component has to remember to opt in.
- **C. Leave it.** GE Cloud and GivTCP keep deleting hand-set values, and #6524 lands with the inconsistency.

## Design (approach A)

- **The rule** (`desired_args()`): at a discovered slot, for a per-inverter `BINDING_SETTINGS` member the record does not bind, and that is not skipped or reset by its source:
  - the user's value from the baseline (`scan_args`) at that slot is kept, as `_fill_user_fallbacks()` does today;
  - with no user value, the setting is unbound (`None`), and an all-`None` list is deleted, as today.
- **Out of scope for the rule:** invert settings, which follow the setting they describe; site settings; summed settings; `inverter_type`.
- **Resets:** a new source option, `reset_settings`. A setting the record does not bind is decided `None` at the slot, whatever `apps.yaml` holds. That is today's behaviour, now opt-in.
  - GE Cloud passes `GE_CLOUD_RESET_SETTINGS`: every per-inverter `BINDING_SETTINGS` member `_legacy_bindings()` writes, less its keep settings (`inverter_mode`, `export_limit`, whose keep rule already gives the same result), the summed settings and `inverter_type`. That is `battery_power`, `battery_rate_max`, `battery_scaling`, `battery_temperature`, `charge_end_time`, `charge_limit`, `charge_limit_enable`, `charge_rate`, `charge_rate_percent`, `charge_start_time`, `discharge_end_time`, `discharge_rate`, `discharge_rate_percent`, `discharge_start_time`, `discharge_target_soc`, `grid_power`, `inverter_limit`, `inverter_time`, `load_power`, `pause_end_time`, `pause_mode`, `pause_start_time`, `reserve`, `scheduled_charge_enable`, `scheduled_discharge_enable`, `soc_max` and `soc_percent`. A test derives the set from `_legacy_bindings()` on a full-register device, so the two cannot drift.
  - Where GE Cloud's record binds one of them for a device, the record's entity wins, as today.
  - One small difference from the old configuration stays: with pause but no pause start-time register, the old one left `pause_start_time`/`pause_end_time` alone; discovery clears them, as it does today.
- **Removed:** the `fallback_user_settings` option, through `allow_automatic_config()`, `Coordinator.allow_automatic()`, the binding entry and `_fill_user_fallbacks()`'s list, along with `GIVTCP_FALLBACK_USER_SETTINGS`, `FOX_FALLBACK_USER_SETTINGS` and `SOLIS_FALLBACK_USER_SETTINGS`.
  - Their tests become tests of the default: a hand-set value the record does not bind survives.
  - The catalogue's "Fallback settings" bullet becomes the default rule plus the reset option.
- **A user value is still placed by slot index**, as the fallback does today. A discovered inverter that lands on a slot whose `apps.yaml` entry was written for another inverter takes that entry. This is unchanged and noted in the catalogue.

## Behaviour changes for the release note

- **GE Cloud:** a value you set in `apps.yaml` for a setting GE Cloud does not configure is kept again instead of deleted. That covers `battery_size_power`, `battery_voltage`, `battery_min_soc`, `soc_kw`, `battery_charge_today`/`battery_discharge_today`, `battery_calibration` and the idle times. A control the device lacks (pause, discharge target, a rate, the charge-limit switch) is still cleared, as before.
- **GivTCP:** the same, for every setting GivTCP does not configure.
- **Fox and Solis:** no change.

## Sequencing

- #6518 merged on 4 Dec 2026, so this change removes `FOX_FALLBACK_USER_SETTINGS` along with the others.

## Testing

- **Bindings:**
  - an unbound per-inverter setting keeps a list entry per slot, and a single value at slot 0, with no source option;
  - a `reset_settings` member is cleared whatever `apps.yaml` holds, but still takes a record's entity where one binds it;
  - a slot with no user value stays unbound;
  - a property test over every per-inverter `BINDING_SETTINGS` member, so a newly added key is kept by default.
- **Acceptance (real components through the real `Coordinator`):**
  - GE Cloud keeps hand-set `battery_size_power`, `battery_voltage` and `soc_kw`;
  - a GivTCP template's `pause_mode` and `charge_limit_enable` on a GE Cloud device without those registers are still cleared;
  - GivTCP keeps a hand-set `battery_min_soc` and `battery_size_power`;
  - Fox and Solis acceptance tests unchanged;
  - every component's checker stays quiet in all of these.

## Documentation

- `docs/discovery-catalogue.md`: "Fallback settings" becomes the default rule and the reset option, with GE Cloud's resets described.
- `docs/components.md` (GE Cloud) and `docs/apps-yaml.md` (GivTCP): hand-set values for settings they do not configure are kept.

## Left to the builder

- Exact names (`reset_settings`, the GE Cloud constant).
- Whether `_fill_user_fallbacks()` is renamed now that it applies to every source.
