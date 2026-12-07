# PredBat Hub (Gateway) automatic configuration through discovery

Roadmap section 1 (`docs/superpowers/plans/2026-12-05-discovery-rollout-roadmap.md`). The fifth component to hand its
inverter configuration to the discovery coordinator, after GE Cloud (#6188), GivTCP (#6514), Fox Cloud (#6517) and
Solis Cloud (#6523).

## Why

`GatewayMQTT.automatic_config()` writes 38 binding settings itself with plain `set_arg`, and so overwrites anything
`apps.yaml` gives. It already reports discovery records built from the same choice of units (`build_discovery()`
reads `_inverter_slot_serials`), so the coordinator can configure it from those records. This is also the step
towards devices reading their bindings instead of args (roadmap section 5): the bindings the Hub's records produce
are what the inverter will eventually read.

## Goal and non-goals

Goal: the coordinator configures the Hub's inverters from its records. The result equals what `automatic_config()`
writes today, except for the deliberate changes listed below, and a checker logs any other difference.

Non-goals:

- Reporting records from the stored discovery file before the first telemetry. This stays a roadmap item.
- Switching to a backup source when one goes offline (roadmap section 2).
- Car slots: `_register_ev_car()` keeps writing `num_cars` and `car_charging_*` itself (roadmap section 4).
- Any change to the Hub firmware or to predbat.com's instance configuration.

## Decisions

**D1. A value in `apps.yaml` wins over the Hub's.** On a Hub site the inverter settings are almost never set by
hand, so anything `apps.yaml` gives is a deliberate override (maintainer, 5 Dec 2026). predbat.com's
`get-instance-config` writes no per-inverter setting for a Hub site (only `gateway_device_id`, the MQTT host and
port, `gateway_inverter_serial` and the EV switches). The one way to set one there is
`instance_settings.overrides`, which the owner writes and which merges last. The Hub opts in with
`keep_user_settings = GATEWAY_KEEP_USER_SETTINGS`, which is every `BINDING_SETTINGS` member plus `SITE_SETTINGS`. It
covers the per-inverter, invert, summed and site settings, but not `inverter_type` or `num_inverters`: the coordinator
owns those, and a Hub inverter only works as `GWMQTT`. There are no Home Assistant setup docs for the Hub, so the risk
of an `apps.yaml` started from the GivTCP template is small. It is named under "Behaviour changes" anyway.

**D2. No `reset_settings`.** With `apps.yaml` winning everywhere, a reset could only clear a setting that has no user
value, and the coordinator already decides such an unbound setting as `None`. That is the same result as today's
explicit `None` writes (`idle_start_time`, `idle_end_time`, `charge_rate_percent`, `discharge_rate_percent`,
`pause_mode`, `pause_start_time`, `pause_end_time`, `discharge_target_soc`, and `soc_max` at a slot whose battery
size is unknown).

**D3. The coordinator lets a kept site setting yield to `apps.yaml`.** Today `bindings.desired_args()` writes every
site setting (`battery_temperature_history`) from the records whatever `keep_user_settings` says. With this change, a
site setting a discovered slot's source lists in `keep_user_settings`, and that `apps.yaml` gives a value, is left as
args hold it. Only the Hub lists a site setting, so no other component changes.

**D4. Without a coordinator the Hub configures nothing,** and logs one warning. This is the same as GE Cloud and GivTCP.
The engine always has a coordinator; only a bare test base does not.

**D5. What stays in the component.** `ge_cloud_data = False` and `ge_cloud_direct = False` (so GE Cloud does not count
the same energy twice), `givtcp_rest = None`, car registration, entity publishing and the `_suffix_to_serial` map. None
of these are binding settings. They are written whenever `automatic_config()` has chosen its units, as today.

**D6. Stop writing `ems_total_*`.** The six `ems_total_*` args are written but nothing outside `gateway.py` reads them.
The entities themselves are still published.

**D7. When the Hub and GivTCP report the same inverter, the Hub drives it.** Both report `connection: local`, so at the
same composition rank the coordinator picks the source whose name sorts first, and `gateway` sorts before `givtcp`. A
test pins this, so renaming a source cannot quietly change it. For the same device the local source wins: when the Hub and GE
Cloud both report the same EMS, Gateway or inverter, the Hub drives it. Where GE Cloud reports an EMS or Gateway and the Hub
only the inverters behind it, GE Cloud's EMS or Gateway drives them (maintainer, 5 Dec 2026). This is the coordinator's
existing rule (composition, then local before cloud); acceptance tests pin all three cases.

**D8. Choosing units is unchanged.** `automatic_config()` keeps every rule it has today: EMS, then a Gateway coordinating
two or more AIOs, then the primary AIOs with a battery; `gateway_inverter_serial`; PV-only inverters; the deferred and
aborted cases. It is split so that choosing the units is one method and the old writes are another
(`_legacy_bindings()`). Re-configuration triggers (`_needs_reconfigure()`) are unchanged; each one now ends in
`allow_automatic_config()` and `refresh_discovery()`.

**D9. Keep the old configuration for comparison.** `_legacy_bindings()` returns what the old code wrote, as
`{setting: value}`, without writing it. `check_automatic_config(slots)` compares it with args at each Hub record's slot
(matched by `device_id`, so slot order does not matter). It logs an Info line where the user's `apps.yaml` value is kept
or a difference is known, and a Warn line otherwise. Both are removed in roadmap section 7.

## Behaviour changes (for the release note)

- A per-inverter setting set in `apps.yaml` (or a predbat.com override) on a Hub site is now used instead of the
  Hub's value. Until now it was silently overwritten.
- The `ems_total_*` settings are no longer written.
- A new inverter that appears after start-up takes the next free inverter slot instead of re-sorting every slot by
  serial, and existing inverters keep their slots while Predbat runs. After a restart the slots follow serial order
  again (the coordinator starts with no previous slots), so a site that grew keeps one reordering, at the next restart
  instead of when the inverter appeared.
- An `apps.yaml` started from the GivTCP template and then pointed at the Hub keeps the template's entities: they now
  win over the Hub's (D1). The checker logs each such setting at Info. This is not a predbat.com case, where no per-inverter
  setting is written for a Hub site.

## Rollout

Before the alpha ring: list Hub instances whose `instance_settings.overrides` contain any
`GATEWAY_KEEP_USER_SETTINGS` key. Those overrides have been ignored until now and will take effect. Then roll out on
alpha and compare each Hub site's configuration and the checker's log lines before and after. Hub sites include
Gateway-plus-AIO and EMS layouts.

## Left to the builder

The test fixtures, the exact log wording (following GivTCP's checker lines), and how the existing `test_gateway.py`
tests read the old configuration (through `_legacy_bindings()`, as GivTCP's tests do).
