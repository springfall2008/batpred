# Inverter cloud components

The components that connect Predbat directly to an inverter maker's cloud service. For what components are and how to manage them, see [Predbat Components](components.md).

## GivEnergy Cloud Direct (gecloud)

**Can be restarted:** Yes

### What it does (gecloud)

Connects directly to the GivEnergy Cloud to control your GivEnergy inverter and battery. This allows Predbat to automatically set charge/discharge times, power limits, and read real-time data from your inverter without relying on Home Assistant integrations.

### When to enable (gecloud)

- You have a GivEnergy inverter
- You want direct cloud-based control (more reliable than local control)
- You have your GivEnergy Cloud API key
- You want automatic control of your battery

### Important notes (gecloud)

- Requires a GivEnergy Cloud account and API key, or a GivEnergy partner connection set up by Predbat.com
- Can also control GivEnergy EV chargers and smart devices

### Configuration Options (gecloud)

| Option | Type | Required | Default | Config Key | Description |
| ------ | ---- | -------- | ------- | ---------- | ----------- |
| `ge_cloud_direct` | Boolean | One of | false | `ge_cloud_direct` | Set to `true` to enable GivEnergy Cloud for your inverter and EV charger — see [Monitoring and control](#monitoring-and-control-gecloud) |
| `evc_direct` | Boolean | One of | false | `ge_cloud_evc_direct` | Set to `true`, without `ge_cloud_direct`, to use GivEnergy Cloud for your EV charger only — the inverters are not read or written |
| `api_key` | String | Credentials | - | `ge_cloud_key` | Your GivEnergy Cloud API key. In OAuth mode (`ge_cloud_auth_method: oauth`) it instead holds the partner access token supplied by Predbat.com, and may be left out when `ge_cloud_token_hash` is set. Sensitive: keep it in `secrets.yaml` |
| `auth_method` | String | No | `api_key` | `ge_cloud_auth_method` | `oauth` for a GivEnergy partner connection supplied by Predbat.com; unset uses the personal API key in `ge_cloud_key` |
| `token_expires_at` | String | No | - | `ge_cloud_token_expires_at` | Partner access token expiry, supplied by Predbat.com |
| `token_hash` | String | Credentials | - | `ge_cloud_token_hash` | Partner token version supplied by Predbat.com for coordinating refreshes. Used in `oauth` mode. Treat it as sensitive |
| `automatic` | Boolean | No | false | `ge_cloud_automatic` | Set to `true` to automatically configured Predbat to use GivEnergy Cloud direct (no additional apps.yaml changes required). An inverter GivTCP also reports (`givtcp_automatic`) is configured from GivTCP, the local connection. Behind a GivEnergy EMS, the plant is configured from the EMS's own GivTCP endpoint when it is in `givtcp_rest` with `givtcp_automatic` on, and from GivEnergy Cloud otherwise |
| `automatic_evc` | Boolean | No | false | `ge_cloud_automatic_evc` | Set to `true` to wire your GivEnergy EV chargers into `car_charging_energy`, `car_charging_planned`, `car_charging_plugged`, `car_charging_now` and `num_cars` — see [EV chargers](#ev-chargers-gecloud). Separate from `ge_cloud_automatic` because it registers a car |
| `evc_control` | Boolean | No | false | `ge_cloud_evc_control` | Set to `true` to let Predbat start and stop your EV charger from its car charging plan — see [Charger control](#charger-control-gecloud). Needs `ge_cloud_automatic_evc` |
| `inverter_control` | Boolean | No | true | `ge_cloud_inverter_control` | Set to `false` to monitor the inverter without Predbat controlling it — see [Monitoring and control](#monitoring-and-control-gecloud). Predbat writes no default settings and `ge_cloud_automatic` is ignored; changes you make to the `_gecloud_` entities are still sent |
| `poll_settings` | Boolean | No | false | `ge_cloud_poll_settings` | Set to `true` to read every inverter register every 10 minutes. Off, the registers Predbat controls are read at startup and every 12 hours (and again on leaving read only mode, or after a control failure at most every 4 hours and once more 30 minutes later if a slot is still failing), and the rest only when there is no stored copy from the last 7 days — see [Register reads](#register-reads-gecloud) |
| `status_poll_minutes` | Integer | No | 5 | `ge_cloud_status_poll_minutes` | How often the inverter status, meter and EV charger data are read: 5, 10, 15 or 30 minutes, one minute before each interval boundary — see [GivEnergy API allowance](#givenergy-api-allowance-gecloud) |
| `load_today_ignore` | Boolean | No | false | `ge_cloud_load_today_ignore` | Set to `true` to ignore GE Cloud load_today data and use the `load_today` sensor from `apps.yaml` instead |
| `automatic_shared_ct` | Boolean | No | false | `ge_cloud_automatic_shared_ct` | Set to `true` to force shared CT clamp mode — only the first inverter's grid and load readings are used, preventing double-counting on multi-inverter systems with a single shared CT |
| `automatic_split_ct` | Boolean | No | false | `ge_cloud_automatic_split_ct` | Set to `true` to force split CT clamp mode — each inverter's readings are summed independently. Takes priority over `ge_cloud_automatic_shared_ct` if both are set |
| `automatic_split_pv` | Boolean | No | false | `ge_cloud_automatic_split_pv` | Set to `true` to also include standalone PV-only inverters' solar readings in `pv_today`/`pv_power`, in addition to battery inverters |

"One of" needs `ge_cloud_direct` or `ge_cloud_evc_direct` set. "Credentials" needs either `ge_cloud_key`, or `ge_cloud_auth_method: oauth`
with `ge_cloud_token_hash` - a Predbat.com partner connection can request an access token without a saved one. Both are
needed: credentials without either switch, or a switch without credentials, leave the component off. If GivEnergy refuses a
partner connection, the Predbat status asks you to reconnect GivEnergy in Predbat.com instead of checking an API key - see
[GivEnergy partner connection](apps-yaml.md#givenergy-partner-connection-predbatcom).

With `ge_cloud_automatic` on, GE Cloud hands its inverter configuration to Predbat's discovery rather than writing it itself: each
inverter it finds takes an inverter slot after any you configured by hand, keeps that slot while Predbat runs, and takes over a manual slot
that names the same serial (with a warning). The options above still apply - `ge_cloud_load_today_ignore` leaves `load_today` alone, your
own `inverter_mode` and `export_limit` are kept, and `ge_cloud_automatic_split_pv` adds the PV-only inverters - and GE Cloud logs whether
the result matches what its previous automatic configuration would have written. A value you set in `apps.yaml` for a setting GE Cloud
does not configure, such as `battery_size_power`, `battery_voltage`, `soc_kw` or `battery_min_soc`, is kept. A control your inverter
does not have (pause, say) is cleared, so an entity left over from the GivTCP template is not used. GE Cloud, GivTCP, Fox Cloud, Solis Cloud, the PredBat Hub, SolaX Cloud, Enphase, Growatt, Teslemetry, Sigenergy, Sunsynk, Deye, AlphaESS and Hanchu have been converted so far. See
[Automatic configuration](discovery-catalogue.md#automatic-configuration).

GE Cloud no longer sets `inverter_hybrid`, `ge_cloud_serial` or `ge_cloud_data` itself. With `ge_cloud_automatic` on, discovery sets
`inverter_hybrid` from each inverter's model (see [The hybrid setting](discovery-catalogue.md#the-hybrid-setting)). Whatever `ge_cloud_automatic`
is set to, GE Cloud Data finds its serial from GE Cloud's inverters and declines to run behind an EMS by itself (see [GE Cloud Data](#givenergy-cloud-data-gecloud_data)).
An `inverter_hybrid` value you set by hand is put back on the next changed report (including after every restart); set [`inverter_hybrid_override`](apps-yaml-inverter.md#inverter_hybrid_override) to manage it yourself.

### EMS house load (gecloud)

With an EMS, discovery sets `load_today` to `sensor.predbat_gecloud_<ems serial>_consumption_derived_today`.
This is the house load so far today, worked out from the EMS's daily counters by energy balance:
grid import − grid export + solar + battery discharge − battery charge.
The Predbat hub works out house load the same way.

Predbat does not use the EMS's own consumption counters, for two reasons:

- **`consumption_total`** counts battery charging from the grid as house load, so it reads well above the real load
  whenever the battery charges from the grid.
- **`consumption_today`** reads low and can fall during the day.

GivEnergy resets the five daily counters at slightly different moments around midnight. Each counter is therefore held
at its highest value of the day. Once a counter resets, the sensor reads 0 until they all have, for at most an hour.
A reset in progress is kept in storage, so it carries on through a restart.

**Upgrading from a version that used `consumption_total`.** The load history recorded before the change was measured
with the old counter and stays high until it ages out of `days_previous`; the new sensor has no history at first.
For the first few days the load forecast therefore still leans on the old, inflated figures. This corrects itself, and
needs no action.

### GivEnergy API allowance (gecloud)

Since 1 December 2026 GivEnergy gives the personal API keys on an account a daily allowance of calls, which resets at
midnight UK time:

- **Premium you pay for:** 10,000 calls a month, applied as about 333 a day.
- **Premium you get free** through a partner (such as Axle Energy): 1,440 a month, applied as 48 a day.

The allowance is shared by everything using the account's personal keys, including your own scripts or dashboards. A
GivEnergy partner connection set up by Predbat.com (`ge_cloud_auth_method: oauth`) does not use a personal key.

Measured for one inverter with no EMS, Predbat uses:

| `ge_cloud_status_poll_minutes` | One inverter | One inverter and a GivEnergy EV charger |
| ------------------------------ | ------------ | --------------------------------------- |
| 5 (the default) | about 700 - **over the paid allowance** | about 1,560 |
| 15 | about 260-300 | about 550-590 - **over the paid allowance** |
| 30 | about 160-200 | about 300-350 - at the limit |

**With a personal API key, set `ge_cloud_status_poll_minutes`.** The default of 5 minutes, which matches how often the plan
runs, uses about twice the paid allowance, so the allowance runs out during the afternoon and Predbat loses control of the
inverter until midnight. Use 15 minutes for a single inverter. A GivEnergy EV charger costs three calls a poll (about 290 a day
at 15 minutes), each extra inverter or an EMS adds its own status and meter reads, and `ge_cloud_data` adds about 50 a day for
the history download. With any of these, use 30 minutes, and with an EV charger as well consider whether you need Predbat to
read it through GE Cloud at all.

Behind a GivEnergy EMS Predbat takes the house load, import, export and solar from the EMS, so with a personal API key it skips
the meter read of each battery and PV inverter behind it: the EMS costs two calls a poll and each inverter one. An inverter's own
`*_today` and `*_total` energy sensors are then no longer published: after an upgrade Home Assistant keeps showing each one's last
reading (it does not go unavailable), so don't rely on them, and on a new install they are never created. They are still read if your `apps.yaml` names one of them, for a PV
inverter under `ge_cloud_automatic_split_pv`, and always with a Predbat.com GivEnergy connection, which is not held to the daily
allowance. At 30 minutes an EMS with two battery inverters then needs about 190 calls a day for its status reads, before
register reads and writes.

The [control failure](output-data.md#control-failure-data) check waits 5 minutes after a charge or export starts before judging
it, or one minute longer than `ge_cloud_status_poll_minutes` when that is longer than 5 minutes, so a reading from before the
change is not taken as a failure. A charge or export that ends before that wait is over is not checked at all: at 30 minutes
that is every one that lasts a single 30-minute slot, and at 15 minutes one that starts more than 14 minutes into its slot.

Predbat's GE Cloud control does not fit in the 48 calls a day of free Premium: even without any status reads its writes, register reads and
device checks need more. If your inverter allows local access, [GivTCP](inverter-setup.md) uses no GivEnergy API calls at all.

When the allowance is used up GivEnergy refuses calls with HTTP 429 until midnight UK time. Predbat then stops calling
the API until just after midnight, logs GivEnergy's message, and shows it in Predbat's status; the `ge_cloud_data` history
download stops too. While it waits it cannot read or control the inverter, and a setting it would have written is logged
and not sent. Any other HTTP 429, or one in the first hour after midnight, is treated as a short-term limit: Predbat pauses
its calls for a minute, doubling each time it is refused again up to an hour.

A restart does not start all this again. Predbat keeps the list of inverters and EV chargers, their device info, each
inverter's last status and any pause in its calls in storage, and starts from them:

- **It does not read the device list again.** Predbat checks the list every 6 hours, and straight after starting if the saved
  one is older than that, so an inverter or EV charger you have just added can take up to 6 hours to appear even if you restart.
- **It keeps to a pause that is still running.** Predbat makes no calls until the pause ends. Meanwhile it configures the
  inverter and plans from the last battery reading, as it would have if it had not been restarted.
- **It does not plan without a battery reading.** If GivEnergy refuses calls and the last reading is too old to use, Predbat
  waits and tries again rather than treating the battery as empty.

The saved details are only used with the GivEnergy key or connection they were saved with. If you change it, Predbat reads
everything again. Your key itself is not saved with them.

Predbat reads the inverter's status one minute before each `ge_cloud_status_poll_minutes` boundary, so a fresh reading is
in hand as each half-hour slot starts. EV charger control is still checked every 5 minutes.

On Intelligent Octopus Go, when Predbat judges whether the car is charging from the house load (the car is inside the
inverter's CT clamp and has no `car_charging_now` sensor) and `ge_cloud_status_poll_minutes` is longer than 5 minutes, it
waits for a GE Cloud reading taken after each 5-minute load window began before treating low load as "not charging". Otherwise the reading from before a dispatch started would look
like a car that is not charging, and Predbat would cancel the dispatch's cheap rate for a car that is charging. So a car
that really is not charging has its dispatch cancelled at the second poll that sees it idle, about 30 minutes into the
dispatch at a 15-minute poll. While GE Cloud is not delivering readings at all (an allowance hold, say), low
load is not taken as evidence either way. It costs no extra API calls. A `car_charging_now` sensor avoids the wait.

### Register reads (gecloud)

GivEnergy limits how many API calls an account can make each day, and the GE Cloud API reads an inverter's settings one
register at a time, so reading them all every 10 minutes used to be most of Predbat's calls. Predbat now reads them by what
they are for, for every device including an EMS or Gateway:

- **Control registers** — the ones Predbat drives, named in `apps.yaml` by `ge_cloud_automatic` or by hand, plus the AC
  charge gate it turns back on while force charging and, under an EMS, the battery inverters' slot 1 windows it watches.
  These are read at startup and every 12 hours.
- **All other registers** — read only when there is no full read in storage from the last 7 days, and straight away for
  a device the 6-hourly device check has just found. When Predbat restarts with an older stored copy it starts from that
  copy, so the inverter is configured and controlled straight away, and reads the rest within 10 minutes of starting.
- **Straight away** — the control registers are read again when Predbat leaves read only mode, and when a
  [control failure](output-data.md#control-failure-data) shows the inverter is not doing what Predbat asked (at most once every 4 hours).
  30 minutes after a control failure they are read once more if a slot is still failing, whatever the 4 hours, as a
  setting can revert after the first read; failures in between share that read. Predbat then rewrites anything that no
  longer matches its plan.

Predbat keeps its copy of each register up to date when it writes one, so its own changes need no re-read. If a read of a
register fails, Predbat keeps the value it last had but treats it as unconfirmed, and on its next cycle writes that value
back to the inverter once, so the two agree again. Only registers Predbat controls are written back, and nothing is written
while Predbat is in read only mode, with `ge_cloud_inverter_control` off, or while the inverter is held off after an error. A change made
elsewhere, such as in the GivEnergy app, can take up to 12 hours to be seen (7 days for a register Predbat does not control).
Set `ge_cloud_poll_settings: true` to go back to reading every register every 10 minutes.

Eco mode is left on during a force export for an inverter GE Cloud reports as discharging at full power in eco mode (its
`full-power-discharge-in-eco-mode` flag): `ge_cloud_automatic` gives it no `inverter_mode`, so Predbat never turns eco off and
an export costs no eco writes. Predbat turns eco back on if it finds it off, at startup, once a day and on leaving read only mode.
Other inverters still have eco turned off for an export.

The live data is budgeted the same way: the inverter status (power flows, SoC), meter totals and EV charger data are polled
every 5 minutes, in step with Predbat's 5 minute plan, and the device info (battery size, charge rate, model and battery
health) whenever the hardware changes and otherwise once a day, however often Predbat restarts.

The inverter's own status as GivEnergy reports it is published as `sensor.predbat_gecloud_<serial>_status`, e.g. `Normal`.
An inverter in `Error` can stop charging and discharging altogether, so if it stays at `Error` for 30 minutes the component
is reported unhealthy: `predbat.status` names the inverter and when Predbat first saw the error, rather than showing a plan
the inverter may not be carrying out, `binary_sensor.predbat_components_healthy` turns off and Predbat's `/api/ping` health
check fails. Check the inverter's display or the GivEnergy app for the fault. A status poll that reads `Unknown` (Gateway
systems answer some polls with no data) leaves the report as it is, when the error was first seen is kept across restarts,
and the report clears on the next status poll after the inverter returns to normal.

### Site export limits (gecloud)

Predbat reads your site's details from GivEnergy at startup, just after the device list,
and publishes any enforced grid export limit it finds as
`sensor.predbat_gecloud_<serial>_export_limit` alongside the other per-inverter sensors.
The API key needs site read permission for this optional lookup; without it the sensor is
simply not published and nothing else changes.

Only an export limit GivEnergy reports as enabled is applied. A site describes its
connection's declared capacity the same way it describes a curtailment, marked as
disabled, and that is no restriction on what you may export. A site with no limit at all
reports none rather than a zero, so an enforced zero is applied as a real zero-export
connection.

The site details are cached in Predbat's storage and re-read every 12 hours, so a restart
normally costs no extra API call and a limit changed in the GivEnergy portal is picked up
within half a day. A failed read retries after 30 minutes and keeps the cached value in
the meantime.

With `ge_cloud_automatic: true`, automatic configuration points `export_limit` at those
sensors when a limit was read. The site limit is divided between Predbat's logical
inverters so their total is the site limit, including the single logical controller a
Gateway presents. An `export_limit` you set in `apps.yaml` takes precedence, including a
zero limit, and a site with no limit leaves Predbat's unrestricted default in place.

Automatic detection requires all contributing inverters to belong to one known site;
otherwise configure `export_limit` explicitly.

This is the site's grid export limit, not its solar inverter rating. For an AC-coupled
solar inverter whose rating is not exposed by the API, configure `pv_ac_limit` separately
in watts. Neither limit changes the detected battery inverter power rating.

### EV chargers (gecloud)

Every GivEnergy EV charger on the account is polled alongside the inverters and publishes
its meter readings as `sensor.predbat_gecloud_<serial>_evc_*` entities, plus two entities
describing the charger itself:

| Entity | Description |
| ------ | ----------- |
| `sensor.predbat_gecloud_<serial>_evc_status` | The charger's status as GivEnergy reports it, e.g. `charging`, `idle`, `offline` |
| `binary_sensor.predbat_gecloud_<serial>_evc_car_connected` | `on` while a car is plugged in, from the status above |
| `binary_sensor.predbat_gecloud_<serial>_evc_car_plugged` | `on` while a car is plugged in, `off` only when the status is `available` or `idle`, and `unavailable` when the charger is offline, faulted or reports a status Predbat does not recognise |

Those entities are published whatever your settings say — they are new entities and
change nothing that already exists.

Setting `ge_cloud_automatic_evc` to `true` additionally wires the chargers into Predbat's
car planning, alongside any Ohme, GivEnergy Gateway, Hypervolt, myenergi and Wallbox chargers. They are numbered the Ohme first, then the GivEnergy Gateway's, GivEnergy Cloud, Hypervolt, myenergi and Wallbox, your GivEnergy chargers in serial number order, and the log says which car each charger is:

- **car_charging_energy** — each charger's `_evc_energy_active_import_register`, so
  `car_charging_hold` subtracts the car charging from house load precisely instead of
  falling back to the `car_charging_threshold` heuristic
- **car_charging_planned** — each charger's `_evc_car_connected`, so Predbat only plans
  car charging when there is actually a car on the cable
- **car_charging_plugged** — each charger's `_evc_car_plugged`, which resets the
  [manual car SoC](car-charging.md#predbat-led-charging) when the car is unplugged, and lets
  Predbat track the SoC of a car with no **car_charging_soc**. A charger going offline is no
  reading rather than an unplug, so it does not reset the car
- **car_charging_now** — each charger's `_evc_power_active_import`, so a car counts as
  charging while its charger draws power. Predbat uses it to hold the house battery while the
  car charges (with **switch.predbat_car_charging_from_battery** off, the default), whether or
  not the charge is in a Predbat plan. A charger whose last data point is more than 20 minutes old
  (offline, say) publishes its import power as `unknown` at the next 5 minute poll, so its last
  reading does not keep the battery held. If you have set `car_charging_now` yourself in `apps.yaml`, Predbat keeps yours
- **num_cars** — raised to the number of chargers if it is currently lower, never reduced. A value in `apps.yaml` is a minimum

This is deliberately a separate setting from `ge_cloud_automatic` rather than part of it:
it registers a car and moves `num_cars`, which would change the plan for existing users
who had only ever asked for their inverter to be configured. It runs whether or not a
GivEnergy battery is present, so a GivEnergy charger alongside another manufacturer's
battery is configured too. Everything else about the car —
**car_charging_battery_size**, **car_charging_limit** and **car_charging_soc** — still
comes from `apps.yaml` as usual.

`car_charging_planned` is wired to a binary sensor rather than to the status sensor on
purpose: it answers `on`, which the default **car_charging_planned_response** already
matches, so this works without you having to add GivEnergy's status words to that list.
If your charger reports a status Predbat does not recognise it is treated as no car
connected and logged once, so please report the value from the log so it can be added.

### Monitoring and control (gecloud)

GE Cloud Direct can serve your inverter, your EV charger, or both. Each has one setting to
monitor it and one to let Predbat control it:

| | Monitor | Control |
| - | ------- | ------- |
| Inverter | `ge_cloud_direct` | `ge_cloud_inverter_control` (default `true`) |
| EV charger | `ge_cloud_direct` or `ge_cloud_evc_direct` | `ge_cloud_evc_control` (default `false`) |

**EV charger only.** If your inverter is controlled by something else, such as GivTCP or the
GivEnergy app, leave `ge_cloud_direct` out and set `ge_cloud_evc_direct` instead. The
inverters on your account are then never read, written to or reported, and only the EV
charger is served:

```yaml
  ge_cloud_evc_direct: true
  ge_cloud_key: !secret ge_cloud_key
  ge_cloud_automatic_evc: true
  ge_cloud_evc_control: true
```

**Monitor the inverter without controlling it.** With `ge_cloud_direct: true` and
`ge_cloud_inverter_control: false`, the inverters are read and their `_gecloud_` entities
published, but Predbat does not control them: `ge_cloud_automatic` is ignored (with a warning
in the log), so Predbat's inverter controls are not wired to GE Cloud, and Predbat writes no
settings of its own. A change you make to one of the `_gecloud_` entities is still sent to
the inverter.

With it on, Predbat writes its default options to every inverter on the account once a day,
even with `ge_cloud_automatic` off: SoC limits to 4% and 100%, power percentages to 100%,
charge and discharge slots 2 to 10 cleared, and AC charge and real-time control turned on.
While a force charge is running it also turns the AC charge switch back on if something
else clears it.

### Charger control (gecloud)

With `ge_cloud_evc_control` set to `true`, Predbat drives each charger from its own car's plan: `start-charge` inside a planned charging window, `stop-charge` outside one. Each charger
follows the car the automatic configuration gave it, and one given a new number is not started
or stopped until Predbat has made a new plan.

`ge_cloud_automatic_evc` must also be on, since it is that configuration which establishes
the charger to car mapping. If you set `ge_cloud_evc_control: true` without it, Predbat says so
in the log and leaves control off rather than guessing. On Octopus Intelligent, see
[Octopus Intelligent and charger control](ev-chargers.md#octopus-intelligent-and-charger-control).

- A command is only sent when the wanted state actually changes, so a charger already
  charging inside a window is left alone rather than commanded every minute
- A charger whose car has paused its session (`SuspendedEV`: the car is full, or its own
  timer or charge limit is holding it) is left alone too, since GE Cloud rejects a start while
  the session is open. It is still stopped at the end of the window, and started if the
  session ends and the charger goes back to `Preparing`. `SuspendedEVSE`, a session paused at
  the charger end, is still sent `start-charge`
- A charger with no car plugged in is never commanded — Predbat waits for
  `_evc_car_connected` to go `on`
- Nothing is commanded until Predbat has published a car plan, so a restart cannot stop a
  charge that is already running

A `switch.predbat_gecloud_evc_control` entity appears when control is enabled, on by
default, so you can hand the charger back without editing `apps.yaml`. Turning it off — or
putting Predbat into read only mode — **releases** rather than just going quiet: if Predbat
had stopped the charger it sends `start-charge` once on the way out, so a car is never left
stranded by a charger Predbat walked away from. The switch state is saved, so an off
survives a restart.

Unlike a Zappi, there is no previous mode to restore on release: `start-charge` and
`stop-charge` are commands rather than modes, so your charger's own mode (Grid, Hybrid,
Solar) still decides what happens once Predbat lets go.

### How to get your API key (gecloud)

1. Log in to your GivEnergy account at <https://www.givenergy.cloud>
2. Go to Settings → API Keys
3. Generate a new API key
4. Copy the key into your `apps.yaml` configuration

---

## GivEnergy Cloud Data (gecloud_data)

**Can be restarted:** Yes

### What it does (gecloud_data)

Downloads historical energy data from GivEnergy Cloud including consumption, generation, battery usage, and grid import/export. This provides accurate historical data for Predbat's calculations and predictions.

### When to enable (gecloud_data)

- You have a GivEnergy system
- You want Predbat to use historical data from GivEnergy Cloud instead of from Home Assistant.

### Important notes (gecloud_data)

- With GE Cloud (`gecloud`) running you need not set `ge_cloud_serial`: GE Cloud Data takes the serial from the inverter GE Cloud found in the lowest slot, or the first one it reported when GE Cloud is not configuring the inverters (its first battery behind a Gateway). A `ge_cloud_serial` you set is always used instead
- When GivEnergy Cloud Direct (`gecloud`) reports a GivEnergy EMS, GE Cloud Data does not run: it logs that once and Predbat takes its load history from `load_today`, exactly as if
  `ge_cloud_data` were off. It resumes by itself if the EMS is no longer reported. Your `ge_cloud_data` setting is not changed
- See [GE Cloud Data and ge_cloud_serial](discovery-catalogue.md#ge-cloud-data-and-ge_cloud_serial)

### Configuration Options (gecloud_data)

| Option | Type | Required | Default | Config Key | Description |
| ------ | ---- | -------- | ------- | ---------- | ----------- |
| `ge_cloud_data` | Boolean | Yes | - | `ge_cloud_data` | Set to `true` to enable historical data download |
| `ge_cloud_key` | String | Credentials | - | `ge_cloud_key` | Your GivEnergy Cloud API key (same as Cloud Direct). In OAuth mode (`ge_cloud_auth_method: oauth`) it instead holds the partner access token supplied by Predbat.com, and may be left out when `ge_cloud_token_hash` is set. Sensitive: keep it in `secrets.yaml` |
| `ge_cloud_serial` | String | No | From GE Cloud | `ge_cloud_serial` | Your inverter serial number. Leave unset to take it from the GE Cloud component's inverters |
| `auth_method` | String | No | `api_key` | `ge_cloud_auth_method` | `oauth` for a GivEnergy partner connection supplied by Predbat.com (same as Cloud Direct) |
| `token_expires_at` | String | No | - | `ge_cloud_token_expires_at` | Partner access token expiry, supplied by Predbat.com |
| `token_hash` | String | Credentials | - | `ge_cloud_token_hash` | Partner token version supplied by Predbat.com for coordinating refreshes. Used in `oauth` mode. Treat it as sensitive |
| `days_previous` | List | No | [7] | `days_previous` | List of days to download data for, e.g., `[7]` for last week |

"Credentials" needs either `ge_cloud_key`, or `ge_cloud_auth_method: oauth` with `ge_cloud_token_hash`, as well as `ge_cloud_data: true`.
If a partner connection cannot be authorised, the history download is abandoned without replacing the last good history,
the component is reported unhealthy, and the status asks you to reconnect GivEnergy in Predbat.com.

---

## SolaX Cloud API (solax)

**Can be restarted:** Yes

### What it does (solax)

Connects directly to the SolaX Cloud API to control SolaX inverters and batteries.
This allows Predbat to automatically set charge/discharge schedules, power limits, target SOC, and read real-time data from your inverter without requiring local Home Assistant integrations.

The component polls your SolaX Cloud account every minute for real-time data and every 30 minutes for device and plant information.
It publishes comprehensive sensors for battery status, energy totals, and provides full control over charging and discharging schedules.

### When to enable (solax)

- You have a SolaX inverter (X1, X3, X3-Hybrid, or other cloud-connected models)
- You want cloud-based control without local integrations
- You have SolaX Cloud API credentials (client ID and secret)
- You want automatic battery charge/discharge optimisation
- You want Predbat to read historical energy data directly from SolaX Cloud

### Important notes (solax)

- Requires valid SolaX Cloud API credentials (client ID and client secret)
- Supports multiple plants/inverters with automatic discovery when `solax_automatic: true`
- With `solax_automatic: true` SolaX hands its inverter configuration to Predbat's discovery rather than writing it itself (see [Automatic configuration](discovery-catalogue.md#automatic-configuration)): each plant with an inverter and a battery takes an inverter slot after any you configured by hand, and a plant that appears later is configured without a restart. If no plant has both, SolaX logs a warning and reports an error until one does, retrying with a growing wait (up to about two hours). A `SolaxCloud` slot you configured by hand with entities named by the plant id is taken over by discovery, with a warning. Any other inverter slot you configured by hand as `SX4` or `SOLAX` (left over from the SolaX Modbus template), or as `SolaxCloud`, is now kept rather than overwritten, and SolaX warns about it: if it is the same inverter, remove it from `apps.yaml`, or it is counted and driven twice
- With `solax_automatic: true` the inverter's residential model code now sets Predbat's `inverter_hybrid`: off for an AC-coupled model (X1-AC, A1-AC-G2), on for a Hybrid model, and left alone for any other model or a commercial unit (see [The hybrid setting](discovery-catalogue.md#the-hybrid-setting)). A value you set by hand is put back on the next changed report (including after every restart); set [`inverter_hybrid_override`](apps-yaml-inverter.md#inverter_hybrid_override) to manage it yourself
- Region-specific API endpoints: EU, US, or CN
- Authentication tokens are automatically managed (30-day expiry with auto-refresh)
- Supports both residential and commercial installations
- Control commands use time-window based scheduling (similar to GivEnergy)
- Read-only mode available with `solax_enable_controls: false`
- Compatible with Predbat's standard optimisation algorithms

### Configuration Options (solax)

| Option | Type | Required | Default | Config Key | Description |
| ------ | ---- | -------- | ------- | ---------- | ----------- |
| `client_id` | String | Yes | - | `solax_client_id` | Your SolaX Cloud API client ID |
| `client_secret` | String | Yes | - | `solax_client_secret` | Your SolaX Cloud API client secret |
| `region` | String | No | 'eu' | `solax_region` | API region: 'eu', 'us', or 'cn' |
| `plant_id` | String | No | None | `solax_plant_id` | Optional: Filter to specific plant ID |
| `automatic` | Boolean | No | false | `solax_automatic` | Auto-configure all entities and inverters |
| `enable_controls` | Boolean | No | true | `solax_enable_controls` | Enable inverter control (false for read-only) |

**Security Note:** Store `solax_client_id` and especially `solax_client_secret` in `secrets.yaml`:

```yaml
solax_client_id: !secret solax_client_id
solax_client_secret: !secret solax_client_secret
```

### How to get your API credentials (solax)

1. Log in to your SolaX Cloud account:
   - EU: <https://www.solaxcloud.com>
   - US: <https://www.solaxcloud.us>
   - CN: <https://www.solaxcloud.com.cn>
2. Navigate to Settings → API Management (or Developer Settings)
3. Create a new API application
4. Copy your **Client ID** and **Client Secret**
5. Add to your `secrets.yaml` file
6. Reference in `apps.yaml` using `!secret` notation

*Note:* Do not configure Predbat to reuse existing Solax Cloud API credentials that are being used for any other purpose (e.g. with the SolaX Developer Integration) as this will cause token key expiry errors if both Predbat and another service are trying to use the same credentials at the same time.

### Published Entities (solax)

For each plant (replace `{plant_id}` with your actual plant ID), the component creates:

**Battery Sensors:**

- Battery SOC (kWh)
- Battery capacity (kWh)
- Battery temperature (°C)
- Battery max power (W)

Battery max power uses the battery's reported rated power when available. Otherwise it estimates
the limit from inverter ratings, excluding the residential X1-Boost/Air/Mini, X1-Boost-G4,
X1-Mini-G4, X1-MINI-G4 PLUS, X1-SMART-G2, X3-MIC/PRO-G2 and SolaX micro inverter PV-only
families. Missing or unrecognised model metadata retains the inverter fallback and can still
overestimate a mixed plant's battery capability. Use
`inverter_limit_charge` and `inverter_limit_discharge` to set known limits in that case. These can
only lower the estimate, not raise it. A fixed `battery_rate_max` in `apps.yaml` only takes effect
with `solax_automatic` off, as automatic configuration binds it to this sensor. This is
a rated-power estimate, not a measurement of the battery's DC limit. The inverter max power sensor
continues to include every inverter on the plant.

**System Sensors:**

- Inverter max power (W)
- PV capacity (kWp)
- Total PV yield (kWh)
- Total battery charged (kWh)
- Total battery discharged (kWh)
- Total grid imported (kWh)
- Total grid exported (kWh)
- Total load (kWh, calculated)
- Total earnings (currency)

**Power Sensors (per inverter):**

- Charge/discharge power (W)
- Grid power (W)
- PV power (W)
- AC load power (W)

**Control Entities:**

- Battery reserve SOC (number, %)
- Charge start/end times (select, HH:MM:SS format)
- Charge target SOC (number, %)
- Charge rate (number, W)
- Charge enable (switch)
- Export start/end times (select, HH:MM:SS format)
- Export target SOC (number, %)
- Export rate (number, W)
- Export enable (switch)

### Testing your configuration (solax)

You can test your SolaX Cloud API connection independently:

```bash
cd /app_configs/6adb4f0d_predbat
python3 solax.py --client-id YOUR_CLIENT_ID --client-secret YOUR_CLIENT_SECRET --region eu
```

This will authenticate, fetch all plants, devices, and real-time data, helping diagnose any connection or configuration issues.

---

## Fox ESS API (fox)

**Can be restarted:** Yes

### What it does (fox)

Integrates with Fox ESS inverters for monitoring and controlling Fox ESS battery systems. Similar to GivEnergy Cloud Direct, but for Fox ESS equipment.

### When to enable (fox)

- You have a Fox ESS inverter
- You want direct API control of your Fox system
- You have your Fox ESS API key

### Important notes (fox)

- Requires Fox ESS Cloud account and API key
- With `fox_automatic: true`, Fox configures its inverters through discovery, as GE Cloud does (see [Automatic configuration](discovery-catalogue.md#automatic-configuration)). Each Fox device with a battery, the scheduler and a capacity is one Predbat inverter. An inverter you configured by hand in `apps.yaml` keeps its slot: if you moved from the Fox Modbus template to Fox Cloud, remove the old `FoxESS` inverter from `apps.yaml`, or the same inverter is counted and driven twice. Predbat logs a warning naming that slot
- A Fox device with PV and no battery is counted in `pv_today` and `pv_power` when some Fox battery inverter has no PV of its own, or when Fox has no battery inverter at all (Fox solar beside another make's battery, whether discovery or `apps.yaml` configures that battery). A Fox battery inverter that sees its own PV usually meters such a PV inverter already, so it is not counted twice
- A third-party generator a Fox inverter meters (its CT2 readings) is counted alongside the inverter's own PV
- Your own `export_limit` in `apps.yaml` is used instead of the one read from the inverter. Predbat adds the inverters' limits together, so with more than one inverter give a list with one entry per inverter that adds up to your site's limit: for a 3600 W limit and two inverters give `[1800, 1800]`. A single `3600` counts once for each inverter, so Predbat would plan for 7200 W. The entries follow Predbat's inverter order, with any you configured by hand first
- Settings Fox does not configure, such as `battery_charge_today`, `battery_discharge_today` or `inverter_mode`, keep the value you set in `apps.yaml`. With more than one Fox inverter, give a list with one entry per inverter: a single value (not a list) is kept for the first inverter only, and the others fall back to Predbat's default (see [Settings a record does not bind](discovery-catalogue.md#automatic-configuration))
- When no Fox device has a battery, the scheduler and a capacity, Fox configures no inverter. If every Fox device is solar only, beside another make's battery, that is expected and logged as Info; otherwise Fox logs a warning. Predbat runs as long as another source, or `apps.yaml`, configures an inverter; otherwise it stops with its own "inverter_type is not set" error
- With `fox_automatic: true` the inverter's model now sets Predbat's `inverter_hybrid`: off for an AC1 or AC3, on for an H1, H3 or KH, and left alone for any other model or when the two model fields (`deviceType`, `productType`) disagree (see [The hybrid setting](discovery-catalogue.md#the-hybrid-setting)). A value you set by hand is put back on the next changed report (including after every restart); set [`inverter_hybrid_override`](apps-yaml-inverter.md#inverter_hybrid_override) to manage it yourself
- After each schedule change Predbat reads the Fox scheduler back to check the inverter took it, at most once an hour per inverter. If the read-back does not show the change, the Fox component is reported unhealthy, so the run status shows a component error naming the inverter, until a later change is read back. Fox accepts the change without an error in that case, so this is the only sign of it. The usual cause is another service holding control of the inverter: check Work Mode in the Fox app, which shows "VPP Controlled" and names the service while a virtual power plant has control

### Configuration Options (fox)

| Option | Type | Required | Default | Config Key | Description |
| ------ | ---- | -------- | ------- | ---------- | ----------- |
| `key` | String | Yes | - | `fox_key` | Your Fox ESS API key |
| `automatic` | Boolean | No | false | `fox_automatic` | Set to `true` to automatically configured Predbat to use the Fox inverter (no manual `apps.yaml` updates required) |
| `automatic_ignore_pv` | Boolean | No | false | `fox_automatic_ignore_pv` | When `automatic` is enabled, set to `true` to leave `pv_power` and `pv_today` exactly as `apps.yaml` has them: Fox adds none of its PV entities to them. Useful for AC-coupled setups where PV is measured independently and Fox Cloud reports zero/absent PV data |
| `poll_seconds` | Integer | No | `300` | `fox_poll_seconds` | How often to fetch live (real time) data such as battery SoC and power flows, in seconds, rounded to the nearest whole minute, minimum 60 and maximum 1800. See [Polling interval](#polling-interval-fox) |

### Polling interval (fox)

Predbat fetches the live data from Fox Cloud every 5 minutes by default. Fox Cloud itself only receives new data from the inverter about every 5 minutes, and the two cycles are not in step, so a reading can be close to 10 minutes old by the time Predbat uses it. On a large battery charging or discharging at high power that can put the reported SoC several percent behind the inverter. Setting `fox_poll_seconds` lower, for example to `120`, picks up each Fox Cloud update sooner:

```yaml
  fox_poll_seconds: 120
```

Only the live data follows this setting. Device settings and the scheduler are still read every hour, production totals every 15 minutes, and the device list and details once a day. The scheduler is also read back once after a schedule change, at most once an hour per inverter (see [Important notes](#important-notes-fox)).

Each live poll is one request per inverter, so 2-minute polling raises that from 12 to 30 requests per inverter per hour. Fox Cloud limits how many API calls an account can make, so check your own headroom before going lower, especially with several inverters. Predbat logs its own request rate every minute (`Fox: API usage: ...`) and stops retrying failed requests while that rate is above 60 an hour. Polling faster than once every 5 minutes cannot make the data any fresher than Fox Cloud's own upload interval.

---

## Tesla Powerwall Teslemetry API (teslemetry)

**Can be restarted:** Yes

!!! warning "Beta"
    This component is in **beta** and under active development. It is not yet recommended for general use - expect issues and please report them on GitHub. For a proven setup today, use the [manual Home Assistant integration](inverter-tesla.md#manual-configuration-via-home-assistant-integrations) instead.

### What it does (teslemetry)

Integrates a Tesla Powerwall via the [Teslemetry](https://teslemetry.com) REST API (which mirrors Tesla Fleet API paths, so a direct Fleet API connection works by changing the base URL). Publishes live power flows, SOC and daily energy sensors, and exposes fox-style charge/discharge window entities that Predbat programs directly. Because the Powerwall has no native scheduler, the component translates the programmed windows into operation mode, backup reserve, grid-charging and export-rule commands each cycle, including the export tariff-trick needed to force the Powerwall to export.

### When to enable (teslemetry)

- You have a Tesla Powerwall (developed against Powerwall 3)
- You want Predbat to control charging and export directly via the Tesla cloud
- You have a Teslemetry subscription and API token (or Tesla Fleet API access)

### Important notes (teslemetry)

- Export freeze is not supported by the Powerwall hardware and is disabled automatically
- The Powerwall has no charge/discharge rate control. With `automatic` on, the limits Predbat plans with come from the site's own `site_info`: the discharge rate and AC limit from the nameplate power, the export limit from the site's metered export limit (0 meaning no export), and the charge limit as 5 kW per battery unit, expansion packs included, capped at the nameplate power. A `soc_max`, `battery_rate_max`, `inverter_limit`, `inverter_limit_charge` or `export_limit` set in `apps.yaml` takes precedence over the value from the device
- With `teslemetry_automatic: true` Teslemetry hands its inverter configuration to Predbat's discovery rather than writing it itself (see [Automatic configuration](discovery-catalogue.md#automatic-configuration)), once `site_info` has been read and the battery size is known. The Powerwall takes an inverter slot after any you configured by hand. A limit `site_info` reports later (after a re-read) is picked up without a restart
- An inverter you configured by hand that uses Teslemetry's own `predbat_teslemetry_*` entities, such as the previous automatic configuration saved into `apps.yaml`, is taken over by discovery (with a warning) rather than added as a second inverter. Any other inverter you configured by hand as `TESLA` is now kept rather than overwritten. If you moved from a Tesla `apps.yaml` template (`tesla_powerwall.yaml`, `teslemetry_local.yaml`) to the built-in Teslemetry integration and still have that `inverter_type: TESLA` inverter in `apps.yaml`, remove it: it was ignored before, and now your Powerwall would be counted and driven twice. Predbat logs a warning naming the slot
- With `automatic` on, Predbat's discovery sets `inverter_hybrid` (see [The hybrid setting](discovery-catalogue.md#the-hybrid-setting)): on for a Powerwall 3, whose solar on its own DC inputs shares the Powerwall's AC nameplate with the battery, and off for a Powerwall 2, other AC-coupled Powerwall or a model it does not recognise, whose solar is inverted separately. The component no longer writes the switch itself. `site_info` cannot tell a Powerwall 3 with its own solar apart from one installed beside an existing solar inverter, so set `teslemetry_hybrid: false` in the second case (or `true` to force it on). A value you set by hand is put back on the next changed report (including after every restart); set `teslemetry_hybrid`, or [`inverter_hybrid_override`](apps-yaml-inverter.md#inverter_hybrid_override) above it, to manage it yourself
- With `automatic` on, `battery_min_soc` is set to 0%, the lowest backup reserve a Powerwall accepts (the percentage Tesla reports already hides the buffer it keeps below 0%). `input_number.predbat_set_reserve_min` keeps its 4% default, but you can now lower it to 0% without Predbat raising it straight back to 4%. A `battery_min_soc` you set yourself in `apps.yaml` is kept rather than replaced
- Tesla's installer-level export permission (Tesla One > Settings > Import & Export Limits) defaults to Solar Only and cannot be changed over the API. A Powerwall left at Solar Only accepts every export command and then only covers the house load. The component reads it from `site_info` (`components.net_meter_mode`, which reads `battery_ok` when battery export is allowed) and publishes `binary_sensor.predbat_teslemetry_battery_export_permitted`. With `automatic` on, Predbat stops planning export windows while it reads `off` and logs a warning saying what to ask the installer. The permission is re-read every hour, so the restriction lifts by itself once the installer sets it to "Solar and Battery". Tesla does not document the field, so set `teslemetry_battery_export: true` if your site does export battery energy despite the warning (or `false` to stop export planning). A `battery_export_permitted` you set in `apps.yaml` is now used instead of the Powerwall's reading
- When enabled (and Predbat is not read-only) the component owns the device tariff. By default (`tbc_control` on) it pushes a control-signal tariff over the committed charge window and the running part of the export window, at most 30 minutes ahead and extended 20 minutes at a time, so Tesla's Time-Based Control runs the charge at full rate and cannot leave a long export until the end. When neither window is in that tariff it is a flat 50p, which gives Time-Based Control no reason to cover house load, so the Powerwall is put in Self-Powered mode until a window is committed - expect the Tesla app to move between the two modes during the day. With `tbc_control` set to `false` it instead publishes Predbat's real import/export rates (quantised into a few time-of-use bands) so they show correctly in the Tesla app, with a synthetic high-price `ON_PEAK` band over the committed discharge window to drive export
- Export start/stop is driven each cycle by the operation-mode and export-rule commands; to conserve Teslemetry's monthly API-call budget the tariff is pushed only when it actually changes (the committed windows and, while an export runs, each 20-minute extension of the export band - about 10 pushes for a 3-hour export; or with `tbc_control` off the rates), plus once every two hours with the forced re-assert of the device state, so a tariff the Powerwall has silently dropped is put back
- The four diagnostic control entities (operation mode, backup reserve, grid charging, allow export) mirror the emulator's asserted state; any manual change made to them is re-asserted away within about a minute while Predbat is not read-only
- Changes to the charge and export windows and the reserve are sent to the Powerwall once Predbat has made none for 5 seconds. Predbat turns a charge window off before it moves it, and on its first cycle after a restart; sent straight away, that put the Powerwall in Self-Powered mode for a second or two, and it sometimes stayed there
- Every hour, once 5 minutes after Predbat starts, and about a minute after each change of operation mode, the component re-reads the Powerwall's own backup reserve, operation mode, export rule and grid-charging setting from `site_info`. If one differs from what Predbat last set - changed outside Predbat (in the Tesla app, by a home automation, or by a previous Predbat process still running while a new one starts), or not taken by the Powerwall - Predbat logs a warning and sets its own value again in the same cycle. A reserve left above the battery's charge would otherwise block every planned export until the two-hourly re-assert. If the Powerwall keeps reporting the same different value after Predbat has set it again, Predbat leaves it to that two-hourly re-assert rather than sending the command every hour

### Configuration Options (teslemetry)

| Option | Type | Required | Default | Config Key | Description |
| ------ | ---- | -------- | ------- | ---------- | ----------- |
| `key` | String | Yes | - | `teslemetry_key` | Bearer token. In `api_key` mode this is your static Teslemetry token; in `oauth` mode it is the Tesla Fleet API access token (refreshed automatically) |
| `site_id` | String or String List | No | First account site | `teslemetry_site_id` | Optional Tesla energy site id (or list of ids) to filter the sites discovered from the account; leave unset to use the first site on the account automatically |
| `base_url` | String | No | `https://api.teslemetry.com` | `teslemetry_base_url` | REST base URL; for direct Fleet API set this to your regional Fleet endpoint (e.g. `https://fleet-api.prd.eu.vn.cloud.tesla.com`) |
| `automatic` | Boolean | No | false | `teslemetry_automatic` | Set to `true` to automatically configure Predbat to use the Powerwall (no manual apps.yaml inverter settings required) |
| `tbc_control` | Boolean | No | true | `teslemetry_tbc_control` | Drive the Powerwall through Tesla's Time-Based Control with a control-signal tariff (full-rate charging); set to `false` for the real-rate tariff and reserve-driven charging - see [Teslemetry component (beta)](inverter-tesla.md#teslemetry-component-beta) for what it does and its known limitation |
| `hybrid` | Boolean | No | unset (auto) | `teslemetry_hybrid` | Override Predbat's `inverter_hybrid` setting with `automatic` on. Leave unset to have it on for a Powerwall 3 and off otherwise; set `false` for a Powerwall 3 whose solar is on a separate inverter |
| `battery_export` | Boolean | No | unset (auto) | `teslemetry_battery_export` | Override whether the Powerwall is treated as permitted to export battery energy. Leave unset to decide from `site_info`'s `net_meter_mode`; set `true` if your site exports battery energy although Predbat warns that it is not permitted |
| `auth_method` | String | No | `api_key` | `teslemetry_auth_method` | `api_key` (static Teslemetry token) or `oauth` (direct Tesla Fleet API). In `oauth` mode the OAuth flow and token refresh are handled for you by predbat.com - the same way the Fox integration works - so `oauth` requires connecting via predbat.com; self-hosted users use `api_key` |

---

## Enphase API (enphase)

**Can be restarted:** Yes

### What it does (enphase)

Connects Predbat to the Enphase Enlighten cloud for monitoring and battery control of Enphase IQ Battery systems, with no local hardware access required. Predbat logs in through the same web endpoints used by the Enlighten app/web site, publishes monitoring sensors, and can write battery schedules to control charging and discharging.

### When to enable (enphase)

- You have an Enphase IQ Battery system managed through the Enlighten app
- You want cloud-based monitoring and control without any local integration
- Your Enphase account does not have multi-factor authentication (MFA) enabled

### Important notes (enphase)

- **EXPERIMENTAL**: this uses the unofficial Enlighten web-app API - there is no official Enphase API with battery control, and Enphase may change it without notice
- Accounts with multi-factor authentication (MFA) enabled are **not supported** - disable MFA on the Enphase account before use
- Predbat controls the battery by writing Enphase schedules: charge windows become charge-from-grid (CFG) schedules with a target SOC, export windows become discharge-to-grid (DTG) schedules, freeze-export windows use restrict-battery-discharge (RBD) schedules, and the reserve is set through the battery profile. Automatic configuration requires a battery and both CFG and DTG support: until the site has them, Enphase logs why and reports an error, retrying with a growing wait (up to about two hours)
- On a successful write, Predbat optimistically updates its local cache and moves on rather than waiting to re-read the cloud - the periodic schedule/profile re-read (every 30 minutes) corrects the cache later if a write didn't actually land
- The PV, grid, battery and load power sensors come from the Enlighten livestream: once per cycle Predbat connects to Enphase's AWS IoT broker over MQTT, takes one measured reading and disconnects. These are separately metered channels, so they are instantaneous and the house load is a real measurement rather than a calculation
- A livestream reading stays in use for up to 15 minutes, so a single failed connection does not disturb the sensors. Past that they fall back rather than keep presenting an old measurement as current, and readings are never carried across a restart
- In that fallback, all four come from the same 15-minute energy bucket of the cloud's intra-day data, so they still agree with each other and a power-flow display still balances. The cloud keeps back-filling a bucket for several minutes after it closes, so Predbat reads a bucket that has settled - which means the fallback values lag real time by roughly 15 to 30 minutes
- In that fallback, load power is the energy-balance residual (PV + grid + battery), which is how the Enphase cloud derives its own consumption figure. Because it is a small difference between much larger numbers, it becomes unreliable while the battery is charging or discharging hard - it is clamped at zero so it can never show a negative house load, but treat it as indicative only during battery activity. The energy (`*_today`) sensors are unaffected either way and remain accurate
- **Predbat owns the battery schedules**: it drives exactly one window per direction, so unless it is in read-only mode it deletes any other CFG/DTG/RBD schedule it finds on the site, including ones you created in the Enlighten app. Do not add your own battery schedules while Predbat is in write mode - the Enphase cloud rejects any overlapping schedule with an HTTP 409 conflict, which would stop Predbat from controlling the battery. Set Predbat to read-only mode if you want to manage schedules yourself
- A window that is no longer needed is deleted rather than disabled, because the Enphase cloud ignores a request to disable a schedule (it reports success but keeps enforcing the window)
- Repeated login failures back off automatically to protect the Enphase account from lockout: a 5 minute cooldown after each rejection, rising to a 24 hour suspension after 3 consecutive rejections, each logged once with the time it ends. If the login fails while Predbat is starting, the component reports an error and retries with a growing wait (up to about two hours) until a login succeeds, even when it has sites cached from an earlier run
- A request that Enphase rate-limits (HTTP 429), or that fails every retry with a server error (HTTP 5xx) or no response, pauses that one endpoint: a rate limit is not retried at once, the pause starts at 5 minutes and doubles for each consecutive failure up to 60 minutes, and it is logged once as a `Warn:` line naming the endpoint and the time the pause ends. Other endpoints and the login keep running, and the first success clears the pause. While an endpoint is paused its sensors keep the last good values and are not marked stale - for example, if `battery_status` is rate-limited the SOC, available energy and inverter time stay frozen until it answers again. Writes are paused the same way: if a schedule, reserve or battery-mode request is paused, Predbat's charge, export and reserve changes are not applied until the pause ends, because the 5-minute schedule sync fails at once rather than retrying, so a short write failure can take from 5 minutes up to an hour to clear. `binary_sensor.predbat_enphase_<site>_schedule_write_ok` turns off while this happens
- With `enphase_automatic: true` Enphase hands its inverter configuration to Predbat's discovery rather than writing it itself (see [Automatic configuration](discovery-catalogue.md#automatic-configuration)), once the site has a battery and both CFG and DTG scheduling. The site takes an inverter slot after any you configured by hand, `enphase_automatic_ignore_pv` still leaves `pv_today` and `pv_power` to you, and `export_limit` is never set. An `EnphaseCloud` slot you configured by hand with entities named by the site id (such as the old automatic configuration saved into `apps.yaml`) is taken over by discovery, with a warning. Any other inverter slot you configured by hand as `EnphaseCloud` is now kept rather than overwritten, and Enphase warns about it: if it is the same system, remove it from `apps.yaml`, or it is counted and driven twice
- With `enphase_automatic: true` a site that reports AC batteries (IQ Battery) now turns Predbat's `inverter_hybrid` off (see [The hybrid setting](discovery-catalogue.md#the-hybrid-setting)); otherwise the switch is left alone. A value you set by hand is put back on the next changed report (including after every restart); set [`inverter_hybrid_override`](apps-yaml-inverter.md#inverter_hybrid_override) to manage it yourself

### Configuration Options (enphase)

| Option | Type | Required | Default | Config Key | Description |
| ------ | ---- | -------- | ------- | ---------- | ----------- |
| `username` | String | Yes | - | `enphase_username` | Your Enphase Enlighten account e-mail address |
| `password` | String | Yes | - | `enphase_password` | Your Enphase Enlighten account password |
| `site_id` | String | No | First site found | `enphase_site_id` | Restrict Predbat to a single Enlighten site id |
| `automatic` | Boolean | No | false | `enphase_automatic` | Set to `true` to automatically configure Predbat to use the Enphase inverter (no manual apps.yaml sensor updates required) |
| `automatic_ignore_pv` | Boolean | No | false | `enphase_automatic_ignore_pv` | When `automatic` is enabled, set to `true` to prevent Enphase Cloud from overwriting `pv_power` and `pv_today` config |

### Published Entities (enphase)

For each site (`{site_id}` in the entity names), the component creates:

**Battery Sensors:**

- Battery SOC (%)
- Battery available energy (kWh)
- Battery capacity (kWh)
- Battery max rate (W)
- Battery status
- Battery profile
- Battery reserve (%)
- Battery reserve minimum (%)

**Energy Sensors:**

- PV/load/import/export today (kWh)
- Battery charge/discharge today (kWh)

**Power Sensors (derived from the most recent completed 15-minute energy bucket):**

- PV power, grid power, battery power, load power (W)

**Control Entities (per site):**

- Battery schedule reserve (number, %) - written to Enphase immediately on change, like Fox
- Charge/export start and end time (select, HH:MM:SS format)
- Charge/export target SOC (number, %)
- Charge/export enable (switch)
- Charge/export write (switch) - triggers the cloud write for that schedule

A configured site always supports both charge and export control - `automatic_config` requires both
the charge-from-grid (CFG) and discharge-to-grid (DTG) schedule families to be available, so both sets
of controls are always published. There is no separate freeze control: freeze-export is derived
automatically (and written as a restrict-battery-discharge schedule) whenever the export target SOC is
set to exactly 99%; 100% already means export is disabled.

---

## Solis Cloud API (solis)

**Can be restarted:** Yes

### What it does (solis)

Integrates with Solis inverters for monitoring and controlling Solis battery systems via the Solis Cloud API. Provides direct control of charge/discharge schedules, storage modes, and battery parameters.

### When to enable (solis)

- You have a Solis hybrid inverter with battery storage
- You want direct API control of your Solis system
- You have your Solis Cloud API credentials

### Important notes (solis)

- **EXPERIMENTAL**: This is a new integration and may have issues
- Requires Solis Cloud account with API access
- **Battery size configuration**: The Solis Cloud integration cannot automatically determine your battery size from the inverter. You can either:
    - Manually set `soc_max` in `apps.yaml` with your battery capacity in kWh, as a list with one entry per inverter (recommended), or
    - Leave `soc_max` unset and allow Predbat to automatically detect battery size from historical charging data (requires several days of data)
- Supports both V1 (older firmware) and V2 (newer firmware) time window formats
- **One direction per slot on V2 firmware**: Predbat programmes its charge and its export into slot 1, and a V2 inverter keeps only one of a slot's charge and discharge enables on - switching one on turns the other off. Predbat normally programmes the next window up to 30 minutes before it starts, but while a charge or export is running in slot 1 it leaves the next one off the inverter until the running window ends, then programmes it on the hand-over, which adds about a minute of cloud writes to its start. Otherwise slot 1 goes to whichever window starts first. While this happens the log shows `Solis API: Holding back discharge slot 1 (...) ... until the charge window (...) is over` (or the same for a charge waiting on an export). That is expected, and the Predbat plan and its slot controls still show both windows as planned
- **Reserve and holds**: Predbat's reserve is the inverter's **Battery Reserve SOC**, and Predbat keeps the inverter's Battery Reserve switched on so that SOC is always honoured as a discharge floor. With **switch.predbat_set_reserve_enable** on, Predbat sets it to `set_reserve_min`, and leaves it there during a hold, as the inverter charges from the grid when the reserve is at or above its SoC. Instead, Predbat holds the battery (at the charge target, for a freeze charge, or while a car or iBoost charges) with a charge slot that covers the current time and has a charge rate of 0, so expect to see a charge slot set while nothing is charging. A car or iBoost hold with no charge planned gets a slot of its own, up to an hour long, which Predbat extends for as long as the hold lasts. With it off, Predbat leaves the Battery Reserve SOC as you set it and plans against it
- **Manual configuration** (`solis_automatic: false`): bind `reserve` to `number.predbat_solis_<serial>_reserve_soc`, not the over-discharge SOC. Predbat warns at startup if `reserve` still points at `..._over_discharge_soc`, as it would otherwise raise that safety floor to hold the battery. `inverter_mode` is `select.predbat_solis_<serial>_inverter_mode` (see **Inverter mode** below). You do not have to add it: Predbat uses that select for each inverter whose `charge_rate` is one of this component's slots
- **Inverter mode**: `select.predbat_solis_<serial>_inverter_mode` shows what Predbat has asked the inverter to do, and the inverter's storage mode is chosen from it, never from the charge current. Predbat sets it, so do not change it by hand:
    - `Demand`, `Charging` and `Exporting`: `Self-Use`
    - `Hold` (charge target reached, freeze charging, or a car or iBoost hold): the charge slot at 0A with `Self-Use - No Grid Charging`. The slot keeps the battery from supplying the house, and its 0A current keeps it from charging from the grid. The storage mode does not do that, despite its name: in a test on a V1 inverter, a slot at 10A still charged from the grid. On V2 firmware this has the same register value as `Self-Use - No Timed Charge/Discharge`, which is how the storage mode select shows it when `solis_keep_grid_charging` is off
    - `Freeze Export`: `Feed-in priority`, so solar covers the house and then exports. If the car or iBoost needs a hold at the same time, Freeze Export still wins, and the hold's 0A charge slot is kept open as well to keep the battery out of the car

    Outside a slot, the `No Timed Charge/Discharge` version of the same storage mode is used.

    With [`solis_keep_grid_charging`](apps-yaml-inverter.md#solis-cloud-api) on (by default on TOU V2 firmware), Predbat keeps Allow Grid Charging set in a hold and outside a slot, so the storage mode select shows these as `Self-Use` (register 49, or 51 on V1) or `Feed-in priority` (112). That is expected, and the log says so; the charge slot at 0A is still what holds the battery
- **Slow battery drain during a hold (V2 firmware)**: with Allow Grid Charging off, a hold stops the battery supplying the house, but on V2 firmware the inverter's own standby power still comes from the battery. It measured about 70-80W on one inverter, whatever the house was using, and took a 3.15kWh battery from 27% to 13%, below its 15% Battery Reserve, in about six hours ([#7061](https://github.com/springfall2008/batpred/issues/7061)). A V1 inverter measured 0W. With `solis_keep_grid_charging` on (the default on V2) the same V2 inverter took its standby power from the grid instead: holds of over five hours read 0W and the battery stayed level. Idle at its Battery Reserve the battery still supplied about 35W of standby. In a test with the reserve raised to 97%, the inverter then imported by itself once the battery was 3% below the reserve, at about 0.75kW, up to 2% above it. At the usual 15% reserve it went 53 minutes without importing or falling below 15%; 3% below a 15% reserve is under that inverter's 13% Force Charge SOC, so it may behave differently there. If you turn `solis_keep_grid_charging` off, have Predbat plan for the drain by setting [`inverter_battery_rate_min`](apps-yaml-advanced.md#inverter-rate-minimum) in `apps.yaml` to about what your battery loses during a hold, in watts:

    ```yaml
      inverter_battery_rate_min: 80
    ```

- **Solar during a hold**: solar does not charge the battery during a hold or freeze charge, as the 0A charge slot stops solar as well as the grid. This was measured on a V1 inverter on 29 December 2026: the battery charged from solar before and after a hold, and read 0W during it. Predbat plans for solar to cover the house, and the rest to be exported, or lost if it is above your export limit. If you see your battery charging from solar during a hold, turn [`hold_blocks_solar`](inverter-custom.md#hold_blocks_solar) off in `apps.yaml` so the plan expects it. It changes the plan only, not how the battery is held:

    ```yaml
      inverter:
        hold_blocks_solar: False
    ```

- With `solis_automatic: true`, Solis configures its inverters through discovery, as GE Cloud and Fox do (see [Automatic configuration](discovery-catalogue.md#automatic-configuration)). Each Solis inverter with a battery is one Predbat inverter, and every inverter's PV counts in `pv_today` and `pv_power`, battery or not. An inverter joins the configuration once Solis Cloud has returned its details, which can be a cycle or two after start-up; until then the log says `Info: Solis API: inverter details not read yet`
- Settings Solis does not configure keep the value you set in `apps.yaml`, `soc_max` above all: leave it unset for Predbat to calculate each battery's size, or give a list with one entry per inverter (a single value applies to the first inverter only). The slot power caps Solis reports (`inverter_limit_charge`, `inverter_limit_discharge`) are written only where `apps.yaml` gives that inverter none, so a cap you state (an AC rating, a DNO limit) still wins
- Your own `export_limit` in `apps.yaml` is used instead of the one read from the inverter. Predbat adds the inverters' limits together, so with more than one inverter give a list with one entry per inverter that adds up to your site's limit: for a 3600 W limit and two inverters give `[1800, 1800]`. A single `3600` counts once for each inverter, so Predbat would plan for 7200 W. The entries follow Predbat's inverter order, with any you configured by hand first; a Solis inverter with no battery has no entry, and nor does a parallel slave that Predbat folds into its master
- An inverter you configured by hand in `apps.yaml` keeps its slot: if you moved from a Solis Modbus template (`GS`, `GS_fb00`, `solis_rc`) to Solis Cloud, remove the old inverter from `apps.yaml`, or the same inverter is counted and driven twice. Predbat logs a warning naming that slot
- With `solis_automatic: true` the inverter's model now sets Predbat's `inverter_hybrid`: on for the EH and RHI ranges, off for the AC-coupled EA and RAI ranges, and left alone for any other model (see [The hybrid setting](discovery-catalogue.md#the-hybrid-setting)). A value you set by hand is put back on the next changed report (including after every restart); set [`inverter_hybrid_override`](apps-yaml-inverter.md#inverter_hybrid_override) to manage it yourself
- **Turning on read-only mode writes to the inverter once**: when **switch.predbat_set_read_only** is switched on (with `solis_control_enable` left on), Predbat hands the inverter back by switching off every timed charge/discharge slot (V2), or blanking the charge/discharge schedule (V1), and moving the storage mode to Self-Use, keeping your reserve, grid-charge permission and battery protection limits. Each change is confirmed by reading the register back, so a fully-programmed schedule can take a minute or two and uses around four Solis Cloud API requests per enabled slot from the daily allowance. Nothing is written again while read-only stays on, so a schedule you set by hand afterwards is left alone. If the cleanup cannot be confirmed, the Predbat status shows `Warn: Solis handover unconfirmed` until read-only is turned off again - check the inverter's schedule by hand, as it may still be charging or exporting on Predbat's last plan. A monitor-only setup (`solis_control_enable: false`) never wrote a schedule, so nothing is written or confirmed
- **PV-only inverters**: an inverter Solis Cloud reports as having no battery is never managed as a battery inverter and is never written to, but its generation is still included in `pv_today` and `pv_power` so the array total covers the whole roof. Its load and grid readings are left out, as those registers can overlap with the battery inverter's on a shared-CT installation - set `pv_today`/`pv_power`/`load_today` manually with `solis_cloud_pv_load_ignore: true` if you need something different
- **Inverter timezone must match Predbat's `timezone` setting**: charge/discharge slot times are written to the inverter as plain `HH:MM` values with no timezone attached. The inverter interprets these using its own configured timezone, not Predbat's. If your inverter's timezone is set to UTC (or anything other than Predbat's `timezone`, `Europe/London` by default), the resulting charge/discharge windows will be offset by the difference - for example, a full hour out whenever British Summer Time is in effect. Set the inverter's own timezone to match Predbat's `timezone` setting to avoid this.

### Configuration Options (solis)

| Option | Type | Required | Default | Config Key | Description |
| ------ | ---- | -------- | ------- | ---------- | ----------- |
| `api_key` | String | Yes | - | `solis_api_key` | Your Solis Cloud API Key (KeyId) |
| `api_secret` | String | Yes | - | `solis_api_secret` | Your Solis Cloud API Secret (KeySecret) |
| `inverter_sn` | String/List | No | - | `solis_inverter_sn` | Inverter serial number(s) - Leave unset to see all. Single string or list of strings for multiple inverters |
| `automatic` | Boolean | No | false | `solis_automatic` | Set to `true` to automatically configure Predbat to use the Solis inverter (no manual `apps.yaml` sensor updates required) |
| `base_url` | String | No | Auto-detected | `solis_base_url` | Solis Cloud API base URL (automatically selects correct region) |
| `control_enable` | Boolean | No | true | `solis_control_enable` | Enable/disable control commands (set to false for monitoring only) |
| `parallel_slaves` | Dict | No | - | `solis_parallel_slaves` | For inverters in parallel on one battery bank: each master's serial number mapped to its slave serial number(s). The master's slot current is written with the whole group's planned current, and with `solis_automatic` the slave's share of the battery is not counted twice: the master alone is configured for the group (set `soc_max` to the whole bank) - see [apps.yaml](apps-yaml-inverter.md#solis-cloud-api) |
| `parallel_slot_current_max` | Float | No | - | `solis_parallel_slot_current_max` | The most, in amps, a parallel master's slot current may be set to for the whole group, from the battery bank's rating. Without it the master's own battery limit applies - see [apps.yaml](apps-yaml-inverter.md#solis-cloud-api) |
| `nominal_voltage` | Float | No | - | `solis_nominal_voltage` | Your battery's nominal pack voltage (e.g. cell count x nominal cell voltage), used to convert the inverter's amp-based limits to watts - the capacity sensor, the max charge/discharge power sensors and `battery_rate_max`. Not the same as the live measured battery voltage. Without it, Predbat infers it - on an LV pack from the BMS-requested charge voltage, on an HV pack from the live reading - and the capacity sensor is flagged unreliable - see [apps.yaml](apps-yaml-inverter.md#solis-cloud-api) |
| `keep_grid_charging` | Boolean | No | on for TOU V2, off for V1 | `solis_keep_grid_charging` | Keep Allow Grid Charging on while idle and during a hold, so the Battery Reserve can import if standby drain takes the battery to it. `true` or `false` applies to every inverter; `false` restores the previous storage modes, though V1 firmware may still import at the reserve - see [apps.yaml](apps-yaml-inverter.md#solis-cloud-api) |

---

## Sigenergy Cloud API (sigenergy)

**Can be restarted:** Yes

### What it does (sigenergy)

Integrates with Sigenergy (SigenStor) inverter and battery systems via the Sigenergy OpenAPI (REST) and MQTT broker.
No local Home Assistant integration is required — Predbat connects directly to the Sigenergy cloud, publishes all needed sensor entities, and can automatically wire itself to use them.

Supports real-time monitoring (SOC, power flows, operational mode) and full charge/discharge control including reserve, charge target, and export target SoC.

### When to enable (sigenergy)

- You have a Sigenergy (SigenStor) inverter with battery storage
- You want cloud-based control without a local modbus

### Important notes (sigenergy)

- **EXPERIMENTAL**: This is a new integration and may have issues
- The Sigenergy Developer Portal application must have **VPP Mode** enabled or charge/discharge commands will be rejected
- On first startup Sigenergy sends an **onboarding approval email** — you must click the approval link before live MQTT data starts flowing
- MQTT certificates (CA, client cert, client key) are required for TLS-authenticated connections to the broker
- With `automatic: true` Predbat models your grid export limit from `sensor.predbat_sigenergy_<system>_export_limit`: the plant's grid max backfeed power while export limiting (`antiReflux`) is on, including 0 W for zero export, and 99999 W (no limit) while it is off. Sigenergy only reports these when the plant's configuration changes, so the last reported values are cached across restarts; a plant that has never reported reads 99999 W and exports are capped by the inverter limit alone. An `export_limit` you set yourself in `apps.yaml` is kept rather than replaced
- With `automatic: true` Predbat takes the battery's minimum state of charge (`battery_min_soc`) from `sensor.predbat_sigenergy_<system>_battery_reserve_min`, the plant's backup cut-off SoC, its hard low limit. A plant set to 0% can therefore be planned down to 0% rather than Predbat's 4% default. As with the export limit it is only reported when the plant's configuration changes and is cached across restarts; until a plant has reported it the sensor is absent and the 4% default applies. A `battery_min_soc` you set yourself in `apps.yaml` is kept rather than replaced. Predbat raises `set_reserve_min` to match when the backup cut-off goes up, but never lowers it: if you later lower the Backup SOC on the plant, lower `set_reserve_min` as well or Predbat keeps planning to the old floor. The lowest value the `set_reserve_min` slider offers does follow the backup cut-off down, so you can lower it to the new cut-off
- With `automatic: true` Predbat plans charging and discharging at the battery's own rating for each direction. A Sigenergy battery module is often rated to discharge faster than it charges (an 8 kWh module is 4.2 kW charge and 4.8 kW discharge). The combined ratings, each capped at the inverter's maximum power in that direction, are published as `sensor.predbat_sigenergy_<system>_battery_charge_rate_max` and `..._battery_discharge_rate_max` and used for `inverter_limit_charge` and `inverter_limit_discharge`. `sensor.predbat_sigenergy_<system>_battery_rate_max` (`battery_rate_max`) is the larger of the two. An `inverter_limit_charge` or `inverter_limit_discharge` you set in `apps.yaml` is kept rather than replaced. If you bind the entities yourself (`sigenergy_automatic: false`) and set only `battery_rate_max`, set `inverter_limit_charge` to the charge rating as well, or Predbat plans charging at the higher discharge rating
- The inverter's maximum power (`sensor.predbat_sigenergy_<system>_inverter_limit`, used for `inverter_limit`) is its rated power from the device list, unless the plant reports a higher maximum feed-in or absorption power over MQTT. Some inverters deliver more than their rating, for example 6.6 kW from a 6.0 kW EC 6.0 SP. The reported figure is then used: the feed-in maximum for `inverter_limit` and when exporting, and the absorption maximum when charging. A reported figure lower than the rating, or more than one and a half times it, is ignored, as are the reports from a system whose device list gives no inverter rating. The reported figures are kept across restarts; until the plant has reported them, the rating applies
- Predbat's plan reaches the plant only through the component's own control entities (`switch.predbat_sigenergy_<system>_charge_enable`, `..._export_enable` and the matching start/end time selects, target SoC and rate numbers). `automatic: true` points the inverter controls at them for you. With `automatic: false` and controls enabled, your `apps.yaml` inverter controls must name them; if none does, the component logs a warning and sends no battery commands, rather than holding the plant in self-consumption while the plan's commands go elsewhere. Only `apps.yaml` counts: a Home Assistant automation that copies Predbat's plan entities into the component's controls is not seen, so name at least one of the component's entities in `apps.yaml` if you bridge the plan that way. It still keeps the plant in VPP mode (so does `enable_controls: false`); to hand the plant to another controller, turn on `switch.predbat_sigenergy_<system>_offboard`
- `number.predbat_sigenergy_<system>_reserve` shows the plant's discharge cut-off SoC, the floor for discharging to the grid. It is read-only: Predbat does not write the reserve on Sigenergy, and the value comes from the plant. Forced exports stop at the higher of Predbat's export target, the discharge cut-off and the backup cut-off
- With `sigenergy_automatic: true` Sigenergy hands its inverter configuration to Predbat's discovery rather than writing it itself (see [Automatic configuration](discovery-catalogue.md#automatic-configuration)). Each system takes an inverter slot after any you configured by hand, and its third-party PV lifetime is still counted in `pv_today`. An `export_limit` or `battery_min_soc` you set in `apps.yaml` is kept, as before. An `inverter_limit_charge` or `inverter_limit_discharge` you set is kept too, but a single value now applies to the first system only: with more than one system, give a list with one entry per system. The systems are found on the first run, so a system added to the account later needs a restart
- An inverter you configured by hand whose entities name a system's id as Sigenergy's own entities do (`predbat_sigenergy_<system>_*`, such as the previous automatic configuration saved into `apps.yaml`) is taken over by discovery, with a warning. Any other inverter you configured by hand as `SIG` (the Sigenergy Modbus template) or `SIGCLOUD` is now kept rather than overwritten, and Sigenergy warns about it: if it is the same system, remove it from `apps.yaml`, or it is counted and driven twice
- Its EV chargers (below, AC and DC) are handed over the same way
- With `automatic: true` discovery sets `switch.predbat_inverter_hybrid` from what each system reports (see [The hybrid setting](discovery-catalogue.md#the-hybrid-setting)). A system is reported as AC-coupled (switch off) when its lifetime totals show PV from a third-party inverter (for example a SolarEdge array beside the battery) and no PV on the Sigenergy inverter's own strings, and as a hybrid (switch on) when they show any native PV, even if a third-party inverter is fitted as well. A system with no PV history yet reports neither. If you turn the switch back by hand, the next change in a report sets it again
- The Sigenergy REST energy-flow reading leaves out third-party PV, although its grid and load figures include it. On a system with a third-party inverter, Predbat works the PV power out from the balance of load, EV charger, battery and grid instead, so `sensor.predbat_sigenergy_<system>_pv_power` no longer drops to 0 between MQTT updates
- A Sigen EV AC charger's lifetime energy is published as `sensor.predbat_sigenergy_<system>_ac_ev_charge_lifetime`, and a Sigen DC charger's as `sensor.predbat_sigenergy_<system>_dc_ev_charge_lifetime` (`..._ev_charge_lifetime` carries the same DC total under its older name). Sigenergy counts both apart from the house load, although your grid import and the live load power include them, so `sensor.predbat_sigenergy_<system>_load_lifetime` (`load_today`) and `..._load_power` are the house load plus the chargers, which keeps the load history in step with them. With `automatic: true`, once a system's charger has recorded energy in its lifetime totals, it is handed to [discovery](discovery-catalogue.md#chargers) and Predbat adds its lifetime energy to `car_charging_energy`, after any charger that has a car, so with `car_charging_hold` on the car's charging is taken out of the load history exactly rather than estimated from `car_charging_threshold`. This is checked at startup and again each time the lifetime totals are refreshed, so a new charger is picked up after its first charge without a restart. Leave `switch.predbat_car_energy_reported_load` on for a Sigen charger. The charger does not add a car or raise `num_cars`, because Sigenergy does not say whether a car is plugged in. A `car_charging_energy` you set yourself in `apps.yaml` is kept rather than replaced, unless another charger integration sets it for you, but the Sigen chargers are still counted in `load_today`, so add their `..._ac_ev_charge_lifetime` / `..._dc_ev_charge_lifetime` sensors to your `car_charging_energy` list next to your own entries, or their energy stays in the load history (Predbat logs a reminder when it finds a charger). A setting that is empty, or is a `re:` pattern that matches no sensor (like the one in the Sigenergy template on a home with no Zappi or Wallbox), counts as not set, so the Sigen chargers are added.

### Configuration Options (sigenergy)

| Option | Type | Required | Default | Config Key | Description |
| ------ | ---- | -------- | ------- | ---------- | ----------- |
| `app_key` | String | Yes | - | `sigenergy_app_key` | Your Sigenergy Application Key from the Developer Portal |
| `app_secret` | String | Yes, with `api_key` | - | `sigenergy_app_secret` | Your Sigenergy Application Secret. Self-hosted users always need it, as `oauth` is only available via predbat.com |
| `auth_method` | String | No | api_key | `sigenergy_auth_method` | `api_key` logs in with the app key and secret. `oauth` never logs in: predbat.com supplies and refreshes the access token, sharing one token between many installations of the same app key. `oauth` requires connecting via predbat.com; self-hosted users use `api_key` |
| `ca_cert` | String | No | System CAs | `sigenergy_ca_pem` | PEM text of the CA certificate for TLS verification |
| `client_cert` | String | No | - | `sigenergy_client_pem` | PEM text of the client certificate for mutual TLS |
| `client_key` | String | No | - | `sigenergy_client_key` | PEM text of the client private key for mutual TLS |
| `system_id` | String/List | Yes | n/a | `sigenergy_system_id` | Must be set to onboard systems. Find your System ID in the SigEnergy app under **Settings → System Settings → About → System ID** (tap to copy) |
| `automatic` | Boolean | No | false | `sigenergy_automatic` | Set to `true` to automatically configure Predbat sensors and controls (recommended) |
| `enable_controls` | Boolean | No | true | `sigenergy_enable_controls` | Set to `false` for monitoring only — no charge/discharge commands will be sent |
| `base_url` | String | No | EU endpoint | `sigenergy_base_url` | Override the REST API base URL (e.g. for non-EU regions) |
| `mqtt_host` | String | No | Derived from base_url | `sigenergy_mqtt_host` | Override the MQTT broker hostname |

### Configuration example (sigenergy)

In `apps.yaml`:

```yaml
  sigenergy_app_key: !secret sigenergy_app_key
  sigenergy_app_secret: !secret sigenergy_app_secret
  sigenergy_ca_pem: !secret sigenergy_ca_pem
  sigenergy_client_pem: !secret sigenergy_client_pem
  sigenergy_client_key: !secret sigenergy_client_key
  sigenergy_automatic: true
  sigenergy_system_id: MY_SYSTEM_ID
```

In `secrets.yaml` (certificates use YAML literal block scalars — every line of the PEM must be indented):

```yaml
sigenergy_app_key: "your-app-key-here"
sigenergy_app_secret: "your-app-secret-here"

sigenergy_ca_pem: |
  -----BEGIN CERTIFICATE-----
  ... note entire key must be indented 2 spaces
  -----END CERTIFICATE-----

sigenergy_client_pem: |
  -----BEGIN CERTIFICATE-----
  ... note entire key must be indented 2 spaces
  -----END CERTIFICATE-----

sigenergy_client_key: |
  -----BEGIN RSA PRIVATE KEY-----
  ... note entire key must be indented 2 spaces
  -----END RSA PRIVATE KEY-----
```

See [Sigenergy Cloud setup](inverter-sigenergy.md#sigenergy-cloud) for the full credential-acquisition walkthrough.

---

## DEYE Cloud API (deye)

**Can be restarted:** Yes

### What it does (deye)

Integrates with DEYE (Sunsynk-family) hybrid inverters via the DeyeCloud OpenAPI, providing direct cloud-based monitoring and battery control - no local Modbus/RS485 access is required. Predbat discovers every battery inverter registered against the account, publishes monitoring sensors, and writes Fox-style schedule control entities that are combined into a single `strategy_dynamic_control` command each cycle.

### When to enable (deye)

- You have a DEYE (or Sunsynk-family) hybrid inverter with battery storage registered on DeyeCloud
- You want direct cloud-based monitoring and control without local hardware access
- You have created a DeyeCloud developer app (App ID/Secret), or you are using Predbat.com

### Important notes (deye)

- **EXPERIMENTAL**: This is a new integration and may have issues
- Two deployment modes are supported: the self-hosted Home Assistant add-on manages its own DeyeCloud token from developer app credentials (`deye_auth_method: 'app_credentials'`, the default), while Predbat.com injects and refreshes the token for you (`deye_auth_method: 'oauth'`)
- DEYE is mode-less like Enphase/Tesla: Predbat only owns the charge window, export window, reserve and target SOCs - the component derives the internal DEYE work mode (`SELLING_FIRST` for export, `ZERO_EXPORT_TO_CT` for charge/hold/idle) automatically from that intent. `ZERO_EXPORT_TO_CT` measures at the grid CT, so the battery serves the whole house without exporting; the stricter `ZERO_EXPORT_TO_LOAD` measures at the inverter's own output and would stop the battery serving anything not wired to it
- Solar Sell is always left on. It governs whether surplus PV reaches the grid, not what the battery does, so turning it off outside export windows would curtail spare solar for most daylight hours - export windows are driven by the work mode and the slot SOC targets instead
- Predbat never enables charging from an external generator. The per-slot generator flag is the owner's setting, not Predbat's: it is read from the inverter and carried through unchanged when Predbat rewrites the programme, and left off when it cannot be read
- Self-use TOU slots are written at the inverter's rated power. Zero slot power is how DEYE expresses a freeze (the battery neither charges nor discharges), so it is used only for freeze-charge and freeze-export; if neither the inverter rating nor the battery config is known, Predbat skips the control write rather than send a slot power it cannot justify
- Freeze-charge is implemented via the reserve, and freeze-export is signalled by setting the export target SOC to 99% (100% already means export is disabled)
- Writes are combined into one atomic `strategy_dynamic_control` call per cycle with change detection (no write when the payload is unchanged), and the resulting `orderId` is polled asynchronously until success
- The reserve control entity writes to DeyeCloud immediately on change, like Fox and Enphase
- With `deye_automatic: true` DEYE hands its inverter configuration to Predbat's discovery rather than writing it itself (see [Automatic configuration](discovery-catalogue.md#automatic-configuration)), once the first telemetry poll has succeeded. Each inverter takes an inverter slot after any you configured by hand, and an inverter found later is configured without a restart
- A rating (battery size, charge rate, inverter limit, minimum SoC) is used for each inverter that reports it, even if another inverter does not. An inverter that does not report one keeps your `apps.yaml` value. With more than one inverter of any kind, give a list with one entry per inverter (a single value applies to the first inverter only). For `export_limit`, give a list with one entry per inverter adding up to your site's limit (see [export_limit](apps-yaml-inverter.md#export_limit))
- The daily energy totals are configured only when every inverter reports them, so a partial total never reaches the load history and a total you set in `apps.yaml` is kept until then. Once reported, a total stays configured if a later poll leaves it out. An inverter added later that does not yet report a total leaves the earlier inverters' total in place until it does
- An inverter you configured by hand as `DeyeCloud` with entities that name no inverter serial is kept rather than overwritten, and DEYE warns about it: if it is the same inverter, remove it from `apps.yaml`, or it is counted and driven twice. A slot whose entities name the serial, such as the old automatic configuration saved into `apps.yaml`, is taken over by discovery

### Configuration Options (deye)

| Option | Type | Required | Default | Config Key | Description |
| ------ | ---- | -------- | ------- | ---------- | ----------- |
| `app_id` | String | No | - | `deye_app_id` | Your DeyeCloud developer app's App ID (self-hosted add-on only) |
| `app_secret` | String | No | - | `deye_app_secret` | Your DeyeCloud developer app's App Secret (self-hosted add-on only) |
| `username` | String | No | - | `deye_username` | Your DeyeCloud account e-mail address or username (self-hosted add-on only) |
| `password` | String | No | - | `deye_password` | Your DeyeCloud account password (self-hosted add-on only) |
| `data_center` | String | No | `eu` | `deye_data_center` | DeyeCloud region: `eu`, `am` or `india` |
| `company_id` | String | No | - | `deye_company_id` | Optional, only needed for installer/business accounts |
| `auth_method` | String | No | `app_credentials` | `deye_auth_method` | `app_credentials` (self-managed token, HA add-on) or `oauth` (token injected and refreshed by Predbat.com) |
| `inverter_sn` | String/List | No | All found | `deye_inverter_sn` | Restrict Predbat to specific inverter serial number(s) - single string or list |
| `automatic` | Boolean | No | false | `deye_automatic` | Set to `true` to automatically configure Predbat to use the discovered DEYE inverter(s) (no manual apps.yaml sensor updates required) |
| `automatic_ignore_pv` | Boolean | No | false | `deye_automatic_ignore_pv` | When `automatic` is enabled, set to `true` to prevent DEYE Cloud from overwriting the `pv_power` config |

See [DEYE Cloud setup](inverter-setup.md#deye-cloud) for the full credential-acquisition walkthrough.

---

## Sunsynk Cloud API (sunsynk)

**Can be restarted:** Yes

### What it does (sunsynk)

Integrates with Sunsynk (DEYE-family) hybrid inverters via the Sunsynk Connect cloud API, providing cloud-based monitoring and, once confirmed against your own hardware, battery control - no local Modbus/RS485 access is required. Predbat discovers every inverter registered against the account, publishes monitoring sensors and derived battery ratings, and writes DEYE-style schedule control entities that are combined into a single settings write each cycle.

### When to enable (sunsynk)

- You have a Sunsynk hybrid inverter with battery storage registered on Sunsynk Connect (the same account used by the Sunsynk phone app)
- You want cloud-based monitoring, with optional battery control, and no local hardware or Modbus dongle access
- You have your Sunsynk Connect account e-mail and password, or you are using Predbat.com

### Important notes (sunsynk)

- **EXPERIMENTAL:** nobody on the Predbat project has a Sunsynk account, so the wire format is inferred from third-party open-source clients rather than from documentation. Every request and response is traced to the log (`api_debug`, on by default) with credentials redacted, so a tester can capture evidence for an issue report
- **Control is on by default**, the same as `solis_control_enable`. Set `sunsynk_control_enable: false` for monitoring only - Predbat then reads telemetry and settings but never writes to the inverter. Because the write format is inferred rather than documented, it is worth running the [diagnostics CLI](inverter-sunsynk.md#sunsynk-cloud) against your own inverter first to confirm the settings layout, and switching control off if anything looks wrong
- **Three login methods.** `sunsynk_auth_method` selects `password` (RSA-encrypted login, the default), `password_legacy` (the pre-2025 plaintext login, opt-in) or `oauth` (Predbat.com injects and refreshes the token). `password` never falls back to `password_legacy` automatically - choosing the plaintext login is a deliberate decision by the user, not something Predbat does for you. `password_legacy` is still sent over TLS, but without the additional RSA encryption layer, so it exists only for regions whose API still serves the older login
- Sunsynk is mode-less like DEYE/Enphase: Predbat only owns the charge window, export window, reserve and target SOCs - the component derives the internal Sunsynk work mode automatically from that intent
- There is a single whole-object settings endpoint, so every write is a read-modify-write of the entire settings object rather than a partial update. Predbat re-reads the settings immediately before every write to keep the race window as small as possible, and logs when a field it does not own has changed since the last read
- Using the Sunsynk phone app while Predbat is running can overwrite Predbat's settings, and vice versa - there is one whole-object write endpoint, so the last writer wins
- A write reaching the cloud does not mean the inverter has applied it: the dongle collects new settings on its next poll, typically one to five minutes later. Predbat tolerates a few cycles of divergence before warning
- **Battery size is measured, not taken from the inverter.** Sunsynk reports capacity as the inverter's *Batt Capacity* setting (Ah), which is typed in at commissioning and is often wrong - for example a ~280Ah bank left set to 150Ah. Predbat therefore does not bind it to `soc_max`. It is bound to `soc_max_fallback` instead (as `sensor.predbat_sunsynk_<serial>_battery_capacity`), which Predbat plans with only until it has estimated the real size from charge history (see [battery_scaling_auto](apps-yaml-advanced.md#battery-size-scaling)), usually after the first night's charge. The estimate is made from the battery management system's own power (`sensor.predbat_sunsynk_<serial>_battery_power_bms`, bound as `battery_size_power`) rather than the inverter's battery power, whose current reads several percent high. To use a known size straight away, set `soc_max` in `apps.yaml` - it always wins. The estimate is published as `sensor.predbat_soc_max_calculated`; if it is far from the `battery_capacity` sensor, the Batt Capacity setting on your inverter is likely wrong
- **Parallel inverters (master + slaves on one shared battery)** are detected from the Sunsynk inverter list and modelled as **one** Predbat inverter, driven through the master. Predbat writes only to the master (it passes its settings on to the slaves), takes the battery SoC, capacity and limits from the master once, reads battery power for the whole bank from the master's battery-management link, and adds up the grid, PV and load power and daily energy of every unit in the group. The exception is daily export on a site with a grid CT: the CT already measures the whole site, so it is integrated once for the group (see [Sunsynk Cloud automatic configuration](inverter-sunsynk.md#sunsynk-cloud-automatic-configuration)) rather than summing each unit's counter. Configuring just the master's serial in `sunsynk_inverter_sn` is enough - its slaves are polled automatically. Each slave's own readings are still published as `sensor.predbat_sunsynk_<serial>_*` for diagnosis, but nothing is bound to them. A slave that reports its own battery-management link is treated as a separate inverter with its own battery
- With `sunsynk_automatic: true` Sunsynk hands its inverter configuration to Predbat's discovery rather than writing it itself (see [Automatic configuration](discovery-catalogue.md#automatic-configuration)), once the first telemetry poll has succeeded and any parallel slaves have been read. Each inverter (a parallel group as one) takes an inverter slot after any you configured by hand, and an inverter found later is configured without a restart
- A rating (battery size fallback, charge rate, inverter limit, export limit, minimum SoC, BMS power) is now used for each inverter that reports it, even if another inverter does not; an inverter that does not report one keeps your `apps.yaml` value. The daily energy totals are still bound only when every inverter reports them, so at start-up a partial total never reaches the load history and a total you set in `apps.yaml` is kept until then. An inverter added later that does not yet report a total leaves the earlier inverters' total in place until it does. A `battery_size_power` you set in `apps.yaml` is kept, as before
- With `sunsynk_automatic: true` and no inverter Predbat can drive (for example every unit is a parallel slave that cannot be paired), the component now reports an error and retries, instead of carrying on unconfigured
- An inverter you configured by hand as `SK` (the Home Assistant Sunsynk template) or `SunsynkCloud` with entities that name no inverter serial is now kept rather than overwritten, and Sunsynk warns about it: if it is the same inverter, remove it from `apps.yaml`, or it is counted and driven twice. A slot whose entities name the serial, such as the old automatic configuration saved into `apps.yaml`, is taken over by discovery

### Configuration Options (sunsynk)

| Option | Type | Required | Default | Config Key | Description |
| ------ | ---- | -------- | ------- | ---------- | ----------- |
| `username` | String | No | - | `sunsynk_username` | Your Sunsynk Connect account e-mail address (self-hosted add-on only) |
| `password` | String | No | - | `sunsynk_password` | Your Sunsynk Connect account password (self-hosted add-on only) |
| `key` | String | No | - | `sunsynk_key` | Injected OAuth access token (Predbat.com SaaS mode only) |
| `region` | String | No | `sunsynk` | `sunsynk_region` | API region: `sunsynk` (`api.sunsynk.net`) or `inteless` (`pv.inteless.com`) |
| `auth_method` | String | No | `password` | `sunsynk_auth_method` | `password` (RSA-encrypted login), `password_legacy` (pre-2025 plaintext login) or `oauth` (token injected by Predbat.com) |
| `token_expires_at` | String | No | - | `sunsynk_token_expires_at` | Injected OAuth token expiry timestamp (Predbat.com SaaS mode only) |
| `token_hash` | String | No | - | `sunsynk_token_hash` | Injected OAuth token refresh dedup handle (Predbat.com SaaS mode only) |
| `inverter_sn` | String/List | No | All found | `sunsynk_inverter_sn` | Restrict Predbat to specific inverter serial number(s) - single string or list |
| `automatic` | Boolean | No | false | `sunsynk_automatic` | Set to `true` to automatically configure Predbat to use the discovered Sunsynk inverter(s) (no manual apps.yaml sensor updates required) |
| `automatic_ignore_pv` | Boolean | No | false | `sunsynk_automatic_ignore_pv` | When `automatic` is enabled, set to `true` to prevent Sunsynk Cloud from overwriting the `pv_power` config |
| `control_enable` | Boolean | No | true | `sunsynk_control_enable` | Allow Predbat to write charge/export schedules to the inverter. Set to `false` for monitoring only |
| `battery_nominal_voltage` | Float | No | - | `sunsynk_battery_nominal_voltage` | Override for the battery pack's nominal voltage, only needed if it cannot be inferred from the reported charge target |

See [Sunsynk Cloud setup](inverter-sunsynk.md#sunsynk-cloud) for the full walkthrough, including how to run the standalone diagnostics CLI.

---

## AlphaESS Cloud API (alphaess)

**Can be restarted:** Yes

### What it does (alphaess)

Integrates with AlphaESS SMILE/Storion hybrid inverters via the AlphaESS Open API, providing cloud-based monitoring and timed charge control - no local Modbus/RS485 access is required. It cannot control export, see the notes below. Predbat discovers every battery system bound to the developer AppID, publishes monitoring sensors and derived ratings (including EV charger power and energy where one is fitted), and writes schedule control entities that map directly onto the AlphaESS charge and discharge schedule fields.

### When to enable (alphaess)

- You have an AlphaESS hybrid inverter with battery storage registered on the AlphaESS cloud
- You want cloud-based monitoring, with optional battery control, and no local hardware access
- You have registered a developer account at <https://open.alphaess.com/> and have an AppID and AppSecret

### Important notes (alphaess)

- **EXPERIMENTAL:** nobody on the Predbat project has AlphaESS hardware, so behaviour is inferred from AlphaESS's published Open API documentation and the Home Assistant AlphaESS integration rather than confirmed against real inverters. Every request and response is traced to the log (`api_debug`, on by default) with credentials redacted, so a tester can capture evidence for an issue report. Run the [diagnostics CLI](inverter-setup.md#alphaess-cloud) against your own system before trusting Predbat with control
- **Control is on by default**, the same as `sunsynk_control_enable`. Set `alphaess_control_enable: false` for monitoring only. `switch.predbat_set_read_only` additionally holds back Predbat's own automatic writes, including its periodic re-apply
- **Both write endpoints are documented as writable once per 24 hours.** Predbat therefore only writes when the payload actually changes, gates charge and discharge independently so one does not consume the other's budget, and paces writes with `alphaess_min_write_interval`
A schedule is committed in stages (window, then enable, then target SoC), so a small, capped number of corrections is allowed through within 60 seconds of a successful write - without it the inverter would run a schedule Predbat had already superseded until the interval expired
- **Export cannot be controlled at all.** The Open API has no forced-export, working-mode or dispatch endpoint, and AlphaESS document the discharge window as a *permission* window - during it the system runs in self-consumption, outside it the battery may only charge - so Force Export exports nothing beyond genuine solar surplus. Freeze Export is equally undeliverable, because nothing in the API stops the battery charging from solar. Set `select.predbat_mode` to `Control charge` on these systems, and see [AlphaESS cannot be used to control export](apps-yaml-inverter.md#alphaess-cannot-be-used-to-control-export)
- Predbat's controls map straight onto the schedule fields and the inverter does the timing. `batUseCap` carries the export target while an export window is programmed and the reserve otherwise, because the API has only one field for the discharge floor. The API rejects a floor below 10%, so a lower reserve or export target is written as 10%: set **input_number.predbat_set_reserve_min** to at least 10 so the plan doesn't count on discharging below where the inverter stops. A **zero** charge or discharge rate is how Predbat signals a freeze, since AlphaESS has no pause endpoint
- Times sit on a **15-minute grid** (`00:00` to `23:45`). Off-grid values are accepted by the API and then silently ignored by the inverter, so Predbat snaps windows inward and disables any window that snapping collapses
- Newer systems may be entitled to the periodic scheduling API (six windows a day, with a power setpoint per window). Predbat probes this once per system; a `6017` response means the account or hardware is not entitled and Predbat falls back to the universally available two-window endpoints. On that legacy path a non-zero charge rate is not honoured by the hardware
- **The API does not report a grid export limit.** On a G98/G99-capped site you must set `export_limit` in `apps.yaml` yourself, or Predbat will plan exports the connection clips. With more than one inverter, give `export_limit` as a list with one entry per inverter adding up to your site's limit (see [export_limit](apps-yaml-inverter.md#export_limit)). `battery_rate_max` is likewise not reported and is estimated from the inverter's nominal power - correct it with `battery_rate_max_scaling` or `alphaess_battery_rate_max`
- **An AlphaESS-connected EV charger is detected automatically.** `getLastPowerData` reports its per-charger power as `null` when no charger is fitted, which is the one documented signal that one physically exists. For a system that has one, Predbat publishes `ev_power` (W) and `ev_energy_today` (kWh) and, when `automatic` is enabled, hands the charger to [discovery](discovery-catalogue.md#chargers), which adds it to `car_charging_energy` and `car_charging_power`, after any charger that has a car, in place of what `apps.yaml` gives. It does not add a car or raise `num_cars`, because AlphaESS does not say whether a car is plugged in. The setting follows the systems whose load is counted: a charger found later, or whose energy counter arrives late, is added, and an unbound system's charger is dropped once `load_today` no longer names that system. With no charger left, your `apps.yaml` values come back, or the settings are removed. `car_charging_hold`, which is on by default, takes the charger energy out of the house load. Systems with no charger are left out, because their EV energy reads a permanent zero that is indistinguishable from a charger nobody uses. Controlling the charger is not supported
- Systems reporting no battery capacity (plug-in solar, such as the VT1000 family) are skipped by design - there is nothing for Predbat to control
- A system that does not serve live power data automatically falls back to five-minute history data and re-probes itself back to live if it recovers
- Using the AlphaESS phone app while Predbat is running can overwrite Predbat's settings, and vice versa - the charge and discharge endpoints are whole-object replacements, so the last writer wins. Predbat logs when a field it owns has changed since its last write
- A write reaching the cloud does not mean the inverter has applied it: it collects new settings on its next poll, typically one to five minutes later
- With `alphaess_automatic: true` discovery sets Predbat's `inverter_hybrid` from each system's AC-coupled detection (see [The hybrid setting](discovery-catalogue.md#the-hybrid-setting)): off when a system is AC coupled, on when it is a hybrid. An undecided reading keeps the last decided verdict, which is kept across restarts; a system never decided leaves the switch alone. The component no longer writes the switch itself. A value you set by hand is put back on the next changed report (including after every restart); set [`inverter_hybrid_override`](apps-yaml-inverter.md#inverter_hybrid_override) to manage it yourself
- With `alphaess_automatic: true` AlphaESS hands its inverter configuration to Predbat's discovery rather than writing it itself (see [Automatic configuration](discovery-catalogue.md#automatic-configuration)), once the first telemetry poll has succeeded. Each system takes an inverter slot after any you configured by hand, and a system found later is configured without a restart. Its EV chargers are handed over the same way, as above
- A rating (battery size, charge rate, inverter limit) is used for each inverter that has a figure for it, even if another inverter does not. An inverter without one keeps your `apps.yaml` value. With more than one inverter of any kind, give a list with one entry per inverter (a single value applies to the first inverter only)
- The daily energy totals are configured only when every inverter reports them, so a partial total never reaches the load history and a total you set in `apps.yaml` is kept until then. Once reported, a total stays configured if a later poll leaves it out. An inverter added later that does not yet report a total leaves the earlier inverters' total in place until it does
- An inverter you configured by hand as `AlphaESSCloud` with entities that name no inverter serial is kept rather than overwritten, and AlphaESS warns about it: if it is the same inverter, remove it from `apps.yaml`, or it is counted and driven twice. A slot whose entities name the serial, such as the old automatic configuration saved into `apps.yaml`, is taken over by discovery
- With `alphaess_automatic: true`, what [unbinding a system](apps-yaml-inverter.md#alphaess-cloud-api) does to the configuration depends on what is left. While other systems remain, discovery drops the unbound one from the plan. If `apps.yaml` itself configures the unbound system, its slot stays, as one you configured by hand, and `num_inverters` does not change: remove it from `apps.yaml`. If it was your only system, the configuration is left as it was, naming a system Predbat can no longer reach

### Configuration Options (alphaess)

| Option | Type | Required | Default | Config Key | Description |
| ------ | ---- | -------- | ------- | ---------- | ----------- |
| `app_id` | String | Yes | - | `alphaess_app_id` | Your AlphaESS developer AppID from <https://open.alphaess.com/> |
| `app_secret` | String | Yes | - | `alphaess_app_secret` | Your AlphaESS developer AppSecret |
| `inverter_sn` | String/List | No | All found | `alphaess_inverter_sn` | Restrict Predbat to specific system serial number(s) - single string or list |
| `automatic` | Boolean | No | false | `alphaess_automatic` | Set to `true` to automatically configure Predbat to use the discovered AlphaESS system(s) (no manual apps.yaml sensor updates required) |
| `automatic_ignore_pv` | Boolean | No | false | `alphaess_automatic_ignore_pv` | When `automatic` is enabled, set to `true` to prevent AlphaESS Cloud from overwriting the `pv_power` config |
| `control_enable` | Boolean | No | true | `alphaess_control_enable` | Allow Predbat to write charge/export schedules to the inverter. Set to `false` for monitoring only |
| `battery_rate_max` | Float | No | - | `alphaess_battery_rate_max` | Override, in Watts, for the battery's maximum charge/discharge rate. The API does not report one, so Predbat otherwise estimates it from the inverter's nominal power |
| `api_delay` | Float | No | 2 | `alphaess_api_delay` | Seconds to wait between API calls. AlphaESS advise a minimum 10-second polling interval |
| `min_write_interval` | Integer | No | 300 | `alphaess_min_write_interval` | Minimum spacing, in seconds, between writes to the same inverter and direction |

See [AlphaESS Cloud setup](inverter-setup.md#alphaess-cloud) for the full walkthrough, including how to run the standalone diagnostics CLI and how to bind or unbind a system.

---

## Growatt OpenAPI (growatt)

**Can be restarted:** Yes

### What it does (growatt)

Connects to Growatt's public OAuth OpenAPI, discovers the inverter authorised during Predbat.com setup, publishes battery, grid, PV, load and daily-energy sensors, writes UTC charge time slots and sends timed export commands. No local dongle or Modbus connection is required.

### When to enable (growatt)

- The customer has connected a Growatt account through the Predbat.com OAuth setup
- The selected inverter reports a battery through `getDeviceInfo`
- Cloud control is acceptable for this installation

### Important notes (growatt)

- **EXPERIMENTAL:** the request shapes follow Growatt's published OpenAPI. On a live SPH 3600TL a charge slot charged the battery from the grid at the slot's power and stopped when the slot ended. An export time slot only let surplus out, the battery covering the house load, so Predbat exports with Growatt's timed discharge command instead: once the OpenAPI export limit was disabled, a `dischargeCommand` at 100% exported at the inverter's full 3.68 kW. While the export limit was enabled (`{"percentage": 0, "exportLimitEnabled": 1}`, and also at 100%) nothing was exported. If Predbat's export windows do nothing, check the discharge cut-off SoC sensor - it is the floor for forced export, so at 100% nothing is exported. API requests and responses are logged with credentials redacted while it beds in
- Growatt accepts charge/discharge power as a percentage of the reported battery rating. Predbat converts its watt targets before dispatch
- Growatt documents schedule times in UTC. Predbat converts its local `HH:MM:SS` controls to UTC and splits a window at UTC midnight rather than relying on undocumented wrap-around behaviour
- Telemetry is polled every two minutes. Growatt allows one `getDeviceData` request a minute per inverter, and its datalogger only uploads about every five minutes, so polling faster would only risk `TOO_MANY_REQUEST` (105) answers
- The public dispatch API has **no writable SoC target or reserve field**. Predbat keeps the charge target and export floor locally. When its telemetry, which Growatt updates about every five minutes, sees the charge target reached, the charge slot stays in place at 0% power so the battery holds (full power resumes if the charge level falls more than 1% below the target); when it sees the export floor reached, the export command is stopped. This is software enforcement and can react up to one telemetry interval (about five minutes) late. The inverter's own `dischargeCutOffSOC`, the floor for forced export, is never lowered by Predbat
- No reserve is claimed, so Predbat's reserve functions (Set Reserve Enable and the reserve-based holds) are off for this inverter: outside a slot the inverter's own self-consumption runs to its local minimum
- The OpenAPI export limit is read every eight hours (every 10 minutes after a failed read) - Growatt's percentage taken of the rated output (`nominalPower`). Before the first export command, Predbat claims control (`enable_control` 1), then disables the limit unless it already reads as disabled - reading it first if it has not been read yet - confirmed by read-back, and logs a warning saying so. It is left disabled: not set back on release or in read-only mode. A change that cannot be confirmed is retried after 10 minutes; after three attempts that read the limit back still enabled it is taken as locked, and Predbat stops trying and plans within it until a later read finds the setting changed. It is not changed while Predbat is read-only. Predbat's `export_limit` is bound to `sensor.predbat_growatt_<serial>_export_limit`, the limit it plans with: 99999 W while the inverter's limit is disabled, unknown or about to be disabled, and the inverter's own limit once it is locked or while Predbat is read-only. An `export_limit` set in `apps.yaml` is kept - set one if your grid connection is capped
- The inverter's discharge cut-off SoC (`dischargeCutOffSOC`) and backup cut-off SoC (`backupCutOffSOC`) are published as `sensor.predbat_growatt_<serial>_discharge_cutoff_soc` and `sensor.predbat_growatt_<serial>_backup_cutoff_soc`. The discharge cut-off is the floor for forced export (not a reserve), so Predbat's export commands stop at it; neither is used as Predbat's minimum reserve, and the OpenAPI cannot change them
- The control state is saved across restarts: the slot table last written, whether Predbat holds OpenAPI control and has confirmed `enable_control`, an unconfirmed write and its back-off, the export limit last read and whether it is locked, and the release and export-limit retry clocks. The device's own table is read back every 10 minutes into `sensor.predbat_growatt_<serial>_dispatch_slots`, and a table that differs from Predbat's plan is rewritten
- An export window is sent as a timed `dischargeCommand` (`duration_and_power_charge_discharge`) at the planned power, 10 minutes at a time, renewed about four minutes before it runs out while the window lasts, and stopped with a `selfConsumptionCommand` when the window ends early or its SoC floor is reached. If Predbat stops running, the inverter stops exporting by itself within 10 minutes. The running command is saved across restarts
- While `switch.predbat_set_read_only` is on, or `growatt_control_enable` is false, Predbat releases OpenAPI control by stopping a running export command - it keeps running even after `enable_control` 0 - and clearing the slot table it wrote, so the inverter follows its own settings. It does not send `enable_control` 0: a live SPH refused slot commands while it was 0 and switched itself back to 1 within minutes. A release that cannot be confirmed is retried every 10 minutes
- Growatt often answers a write with an error, or times out, yet applies it, and reads fail while the device is busy, so every write is judged by reading it back. When the read-back fails the write is treated as unknown and the next attempt reads first, writing again only if the device does not hold the table. A table that cannot be confirmed is retried after 1, 2, 4, 8 and then every 10 minutes; a changed plan is written straight away. A `TOO_MANY_REQUEST` (105) answer is retried once after the wait Growatt gives, when that wait is ten seconds or less
- If telemetry stops updating for more than twelve minutes - two missed uploads - (device offline, or Growatt repeating the same sample), Predbat can no longer enforce those SoC limits, so it withholds the charge slot and the export command until fresh telemetry returns
- Freeze Charge and Freeze Export are not advertised as capabilities. A zero percentage only applies inside a configured slot and cannot hold the battery in ordinary self-consumption
- Device dispatch is limited to one request per five seconds per device. Predbat changes only a differing slot table and keeps six seconds between requests
- `getDeviceData`'s endpoint page says one request per minute, while the rate-limit appendix says one per ten seconds. Predbat polls every two minutes, since a live SPH's datalogger uploads a new sample only about every five minutes
- The API reports the inverter and battery ratings, but not the site's grid export cap. Set `export_limit` manually when the DNO limit is below the inverter rating
- With `growatt_automatic: true` Growatt hands its inverter configuration to Predbat's discovery rather than writing it itself (see [Automatic configuration](discovery-catalogue.md#automatic-configuration)): each inverter takes a slot after any you configured by hand, and one found later is configured without a restart. An energy total (`load_today`, `import_today`, `export_today`, `pv_today`) is set only when every inverter reports it, so Predbat never adds up a partial total; until then it is left as you set it in `apps.yaml`, and a total already set is kept through a poll where one inverter leaves it out. The battery size and power limits are set for each inverter that reports them; one that does not keeps your `apps.yaml` value for that inverter, and without one Predbat estimates the battery size from charge history. An `export_limit` you set in `apps.yaml` still wins, and `growatt_automatic_ignore_pv` still leaves `pv_today` and `pv_power` to you. A slot you configured by hand whose entities name the inverter's serial is taken over; any other `GrowattCloud` slot you configured by hand is kept and warned about
- With `growatt_automatic: true` the inverter's model now sets Predbat's `inverter_hybrid`: on for an SPH, off for an SPA, and left alone for any other model (see [The hybrid setting](discovery-catalogue.md#the-hybrid-setting)). A value you set by hand is put back on the next changed report (including after every restart); set [`inverter_hybrid_override`](apps-yaml-inverter.md#inverter_hybrid_override) to manage it yourself

### Configuration Options (growatt)

| Option | Type | Required | Default | Config Key | Description |
| ------ | ---- | -------- | ------- | ---------- | ----------- |
| `key` | String | No | - | `growatt_key` | OAuth access token injected by Predbat.com |
| `auth_method` | String | No | `oauth` | `growatt_auth_method` | Authentication mode, currently `oauth` |
| `token_expires_at` | String | No | - | `growatt_token_expires_at` | OAuth token expiry injected by Predbat.com |
| `token_hash` | String | No | - | `growatt_token_hash` | OAuth refresh dedup handle injected by Predbat.com |
| `inverter_sn` | String/List | No | All authorised | `growatt_inverter_sn` | Restrict discovery to the inverter selected during setup |
| `automatic` | Boolean | No | false | `growatt_automatic` | Automatically configure Predbat's monitoring and control entities |
| `automatic_ignore_pv` | Boolean | No | false | `growatt_automatic_ignore_pv` | Keep an existing `pv_power` and `pv_today` configuration when automatic setup is enabled |
| `control_enable` | Boolean | No | true | `growatt_control_enable` | Permit time-slot dispatch. Set false for monitoring only |
| `base_url` | String | No | `https://opencloud.growatt.com/prod-api` | `growatt_base_url` | OpenAPI base URL for the Growatt application registration. Must include the `/prod-api` path, not just the host; a trailing slash is ignored |
| `battery_rate_max` | Float | No | Reported rating | `growatt_battery_rate_max` | Optional battery charge/discharge rating override in W |
| `api_delay` | Float | No | 0.2 | `growatt_api_delay` | Courtesy pause between calls for different devices |
| `min_write_interval` | Integer | No | 6 | `growatt_min_write_interval` | Minimum seconds between dispatch requests for one inverter, never below 6 - Growatt's five-second limit plus a second of margin |

For a read-only check from the command line, `python3 growatt.py --config apps.yaml` (run from `apps/predbat`) runs one cycle with automatic configuration on and prints what it found. See [Growatt Cloud setup](inverter-setup.md#growatt-cloud-openapi) for the command-line options, setup and field-testing notes.

---

## Predbat Gateway (gateway)

**Can be restarted:** Yes

### What it does (gateway)

Connects to a Predbat Gateway (called the Hub in some pages; its entities are named `predbat_gateway_*`), a device that reads and controls your inverter locally, through the MQTT broker (TLS) that the Gateway reports to. It publishes the inverters' battery, solar, grid and load readings as `predbat_gateway_*` entities, sends Predbat's charge and export plan back to the Gateway, and can show prices, costs and the plan on the Gateway's display.
For setting one up, see [Predbat Gateway](inverter-setup.md#predbat-gateway).
Predbat's [automatic configuration](discovery-catalogue.md#automatic-configuration) sets up each inverter the Gateway reports (or those listed in `gateway_inverter_serial`) as inverter type `GWMQTT`, unless `gateway_display_only` is on.
Per-inverter and site settings you give in `apps.yaml` are kept, except `inverter_type` and `num_inverters`, which automatic configuration always sets.
When it configures the inverters, it also clears `givtcp_rest` and turns off `ge_cloud_data` and `ge_cloud_direct`, so the same energy is not counted twice through GivTCP or GivEnergy Cloud. In display-only mode it configures nothing, so these settings stay as you set them.

### When to enable (gateway)

- You use Predbat.com with a Predbat Gateway. The Gateway is for Predbat.com users: pairing it there supplies the device ID, MQTT host and access token

### Configuration Options (gateway)

| Option | Type | Required | Default | Config Key | Description |
| ------ | ---- | -------- | ------- | ---------- | ----------- |
| `gateway_device_id` | String | Yes | - | `gateway_device_id` | The Gateway's device ID, supplied at pairing (secret) |
| `mqtt_host` | String | Yes | - | `gateway_mqtt_host` | MQTT broker host, supplied at pairing |
| `mqtt_port` | Integer | No | 8883 | `gateway_mqtt_port` | MQTT broker port (TLS) |
| `mqtt_token` | String | Yes | - | `gateway_mqtt_token` | MQTT access token, supplied at pairing (secret) |
| `gateway_inverter_serial` | String/List | No | All | `gateway_inverter_serial` | Only configure the inverters with these serial numbers |
| `gateway_shared_ct` | Boolean | No | true | `gateway_shared_ct` | Several inverters share one grid CT clamp; see **gateway_shared_ct** in [GivEnergy Cloud Direct](apps-yaml-inverter.md#givenergy-cloud-direct) |
| `gateway_integrate_power` | Boolean | No | false | `gateway_integrate_power` | Work out today's import, export and load from power readings; see **gateway_integrate_power** in [GivEnergy Cloud Direct](apps-yaml-inverter.md#givenergy-cloud-direct) |
| `gateway_display_only` | Boolean | No | false | `gateway_display_only` | Only send prices, costs and the plan to the display while another integration controls the battery; turns off automatic configuration; see **gateway_display_only** in [GivEnergy Cloud Direct](apps-yaml-inverter.md#givenergy-cloud-direct) |
| `gateway_display_enabled` | Boolean | No | true | `gateway_display_enabled` | In display-only mode, whether to send display data to the Gateway; `false` turns the screen off and stops the live display |
| `gateway_live_display` | Boolean | No | false | `gateway_live_display` | Live power display; only takes effect with `gateway_display_only` and `gateway_display_enabled` on, `gateway_inverter_serial` set to the inverters shown (not left at its default, all), and a display binding issued by Predbat.com. The readings come from Predbat's GivEnergy Cloud component (`gecloud`), so it must be the only other inverter component, `gateway_inverter_serial` must list exactly the battery serials it reports for the site, and a site with a GivEnergy EMS, Gateway or PV device in GivEnergy Cloud is not supported |
| `gateway_display_visibility` | - | No | - | `gateway_display_visibility` | Set by Predbat.com; leave unset |
| `gateway_live_display_binding` | - | No | - | `gateway_live_display_binding` | Set by Predbat.com; leave unset |
| `gateway_evc_automatic` | Boolean | No | false | `gateway_evc_automatic` | Add an EV charger connected to the Predbat Gateway as a car, alongside any other chargers Predbat adds; see [the Gateway's OCPP EV charger, titled "GivEnergy Gateway OCPP EV charger"](ev-chargers.md#givenergy-gateway-ocpp-ev-charger) |
| `gateway_evc_control` | Boolean | No | false | `gateway_evc_control` | Let Predbat start and stop that charger (needs `gateway_evc_automatic`) |

---
