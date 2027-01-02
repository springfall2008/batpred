# apps.yaml: inverter settings

The `apps.yaml` settings that describe your inverter and how Predbat controls it. The general rules for editing `apps.yaml` are on [apps.yaml settings](apps-yaml.md).

## Inverter information

The template `apps.yaml` for each inverter type comes pre-configured with regular expressions that should auto-discover the Home Assistant entity names for that inverter type.

If you have more than one inverter or entity names are non-standard then you will need to edit `apps.yaml` for your inverter entities.

### GivEnergy Cloud Direct

Predbat now supports direct communication with the GivEnergy cloud services instead of local control via GivTCP to your inverter.

Log into the GivEnergy Portal web site and [create an API key](apps-yaml.md#givenergy-cloud-data) and copy it into the **ge_cloud_key** setting in `apps.yaml`.

If you set **ge_cloud_automatic** to true, the number of inverters and their settings will be configured automatically and any inverter/battery configuration in `apps.yaml` will be ignored.
Or, if you set **ge_cloud_automatic** to false then you configure your inverters in `apps.yaml` yourself.
**ge_cloud_serial** is now optional while GivEnergy Cloud Direct is running: GE Cloud Data takes the serial of the inverter GE Cloud finds (see [GivEnergy Cloud Data](apps-yaml.md#givenergy-cloud-data)).
Set it only to choose a different serial for the cloud data. A **ge_cloud_serial** you set in `apps.yaml` is also one of the ways discovery
recognises that the inverter you configured by hand in slot 0 is the one GE Cloud found, so with **ge_cloud_automatic** on it takes that slot over
rather than configuring the inverter twice (see [Takeover](discovery-catalogue.md#takeover)).

If you set **ge_cloud_data** to false then Predbat will use the local Home Assistant data for history rather than the cloud data;
you will need to wait until you have a few days of history established (at least **days_previous** days) before this will work correctly.

```yaml
  ge_cloud_direct: true
  ge_cloud_automatic: true
  ge_cloud_key: !secret ge_cloud_key
  ge_cloud_data: true
  ge_cloud_load_today_ignore: false
```

Keep `ge_cloud_key` in `secrets.yaml` rather than in `apps.yaml` - see [Storing secrets](apps-yaml.md#storing-secrets).

- **ge_cloud_load_today_ignore** - Optional, defaults to false. When set to `true`, Predbat will override the **ge_cloud_automatic** setting and use the **load_today** sensor configured in `apps.yaml`.
This can be useful if the **load_today** data in the GivEnergy Cloud does not accurately reflect your house load (e.g. multiple inverters that share load) and you want to use a custom load_today sensor.  All other sensors will use either the `apps.yaml` entries or the GivEnergy Cloud entities depending upon **ge_cloud_automatic**.

- **ge_cloud_automatic_shared_ct** - Optional, defaults to false. When set to `true`, Predbat will treat multiple inverters as sharing a single physical CT clamp for grid and load measurement.
In this mode only the first inverter's grid and load readings are used (the rest are zeroed out), preventing double-counting of grid import/export and house load.
Use this if you have two or more inverters connected to a single CT clamp and Predbat is not detecting the shared CT automatically (e.g. your inverters have no external dedicated meters, so the cloud API does not report duplicate meter serials).
See also **ge_cloud_automatic_split_ct** which takes priority over this setting if both are set.

- **ge_cloud_automatic_split_ct** - Optional, defaults to false. When set to `true`, Predbat will treat each inverter as having its own independent CT clamp, summing all inverters' grid and load readings.
Use this to override automatic shared-CT detection if Predbat incorrectly identifies your system as sharing a CT clamp (e.g. when duplicate meter serials are reported by the cloud API but the inverters actually have separate CT clamps).
This setting takes priority over **ge_cloud_automatic_shared_ct** if both are set.

- **gateway_display_only** - Optional, defaults to false. Set to `true` to send prices, costs and the plan timeline to a paired Hub while another integration controls the battery.
The Hub does not need a discovered inverter. This mode does not configure inverter or EV charger entities, change the selected inverter integration, or publish commands or executable schedules.
Keep the Hub in enforced standby (including passive mode on supported firmware) before enabling this option or handing control to another integration. The option only prevents this Predbat component from sending writes; it cannot stop an old schedule or autonomous fallback already running on the Hub.
The existing firmware still needs a local inverter connection for live power flow and battery readings; cloud-fed live readings and pairing without inverter discovery are separate changes.
This is a display option, not automatic backup switching.

- **gateway_shared_ct** - Optional, defaults to true. The equivalent of **ge_cloud_automatic_shared_ct** for inverters controlled through the Predbat Gateway.
When `true`, Predbat treats multiple inverters as sharing a single physical CT clamp for grid and load measurement,
so only the first inverter's grid and load power readings are used (the rest are zeroed out), preventing double-counting of grid import/export and house load.
The import, export and load energy for the day are likewise taken from the first inverter only.
Battery and solar readings are unaffected and are still taken from, and added up across, each inverter.
This is the usual arrangement for two or more inverters with no EMS or Gateway coordinating them. The Predbat Gateway cannot detect how the CT clamps are fitted, so
set this to `false` if each of your inverters has its own CT clamp measuring a separate supply; Predbat then adds up the grid and load power, and the import, export and load energy, of every inverter.
It has no effect with a single inverter.

- **gateway_integrate_power** - Optional, defaults to false. When set to `true`, Predbat works out today's import, export and house load itself from the power readings, rather than using the Predbat Gateway's energy counters.
Use this where the Gateway's daily import, export or load figures are wrong for your inverters. GivEnergy AC-coupled inverters sharing a single CT clamp are one known case, and there you would set this together with **gateway_shared_ct**.
Grid power is split into import and export and each is added up over the day, the battery power of every inverter is added up as charge and discharge in the same way, and the house load is then
solar + import - export + battery discharge - battery charge. Solar still comes from the Gateway's **pv_today** counters, added up across the inverters.
With **gateway_shared_ct** the grid power of the first inverter is used; without it the grid power of every inverter is added together.
These figures return to zero at midnight and also restart from zero if Predbat is restarted during the day.

The Predbat Gateway used to move only the displayed **switch.predbat_inverter_hybrid**; Predbat's discovery now sets the value the planner uses from the models the Gateway reports
(for example an All-in-One behind a hub turns it off) - see [The hybrid setting](discovery-catalogue.md#the-hybrid-setting). A value you set by hand is put back on the next changed report (including after every restart).

- **ge_cloud_automatic_split_pv** - Optional, defaults to false. When set to `true`, Predbat will also include any standalone PV-only inverters (e.g. a GivEnergy AC-coupled PV inverter with no battery attached) in **pv_today** and **pv_power**, in addition to the battery inverters.
Use this if you have a separate PV-only inverter alongside your battery inverter(s) and want its solar generation included in Predbat's totals. Leave this off (the default) if your battery inverters already report all of your solar generation, to avoid duplicating or including unwanted readings.

- **ge_cloud_automatic_evc** - Optional, defaults to false. When set to `true`, any GivEnergy EV charger on your account is wired into
Predbat's car planning, so **car_charging_energy**, **car_charging_planned** and **num_cars** need no `apps.yaml` entries of your own.
Your GivEnergy chargers are taken in serial number order, alongside any Ohme, GivEnergy Gateway, Hypervolt, myenergi and Wallbox chargers (the Ohme first, then the GivEnergy Gateway's, GivEnergy Cloud, Hypervolt, myenergi and Wallbox), and this happens whether or not you have a GivEnergy battery.
Everything else about your car - **car_charging_battery_size**, **car_charging_limit** and **car_charging_soc** - still comes from
`apps.yaml` as usual.
This is a separate setting from **ge_cloud_automatic** because it registers a car and changes **num_cars**, so turning on inverter
auto-configuration does not silently change your car setup. The charger's own entities are published either way.
See [Components - GivEnergy Cloud Direct](components-inverters.md#ev-chargers-gecloud) for the entities this publishes.

- **ge_cloud_evc_control** - Optional, defaults to false. When set to `true`, Predbat starts and stops your GivEnergy EV charger from its
car charging plan, in the same way it can drive a myenergi Zappi or an Ohme charger. Each charger follows its own car. Needs **ge_cloud_automatic_evc**,
since it is that setting which maps each charger to a car.
A `switch.predbat_gecloud_evc_control` entity appears when control is on, on by default, so you can hand the charger back without editing
`apps.yaml`; releasing sends a start command if Predbat had stopped the charger, so a car is never left unable to charge.
Read only mode releases the chargers in the same way.
See [Components - Charger control](components-inverters.md#charger-control-gecloud) for the details.

- **ge_cloud_inverter_control** - Optional, defaults to true. Set it to `false` to monitor your inverter through GE Cloud without
letting Predbat control it. Predbat still reads the inverters on your account and publishes their entities, but **ge_cloud_automatic**
is ignored (with a warning), so Predbat's inverter controls are not wired to GE Cloud, and Predbat writes no settings of its own: the
daily pass that sets the inverter's default options (SoC limits, power percentages, clearing charge and discharge slots 2 to 10) is
skipped. A change you make to one of the inverter's `_gecloud_` entities is still sent to the inverter.
The EV charger settings above are not affected.

- **ge_cloud_poll_settings** - Optional, defaults to false. GivEnergy limits how many API calls an account can make each day, and
reading the inverter's settings is done one register at a time, so Predbat reads them sparingly: the registers it controls at
startup and every 12 hours, and all the others only when it has no stored copy from the last 7 days. They are also re-read
straight away when Predbat leaves read only mode, and when a control failure shows the inverter is not doing what Predbat asked
(at most once every 4 hours, plus once more 30 minutes later if a slot is still failing). A setting you change in the GivEnergy app can therefore take up to 12 hours to be noticed. Set this
to `true` to read every register every 10 minutes instead, as older versions did, at the cost of many more API calls.

- **ge_cloud_status_poll_minutes** - Optional, defaults to 5. How often, in minutes, Predbat reads the inverter's live status
(SoC, battery, grid, load and solar power), its meter and the EV charger: one of 5, 10, 15 or 30, so that a reading is taken one
minute before every half-hour slot starts. GivEnergy gives each account a daily API allowance (see
[GivEnergy API allowance](components-inverters.md#givenergy-api-allowance-gecloud)) for personal API keys. **With a personal API key, set
this**: the default of 5 minutes (about 700 calls a day for one inverter) is about twice the paid allowance. Use 15 for a single
inverter (about 260-300 calls a day), or 30 (about 160-200) with **ge_cloud_data** (about 50 calls a day more), a GivEnergy EV
charger (three calls a poll, about 290 a day at 15 minutes), an EMS, more than one inverter, or other tools calling the
GivEnergy API with your key. A partner connection set up by Predbat.com does not use a personal key.

- **ge_cloud_evc_direct** - Optional, defaults to false. Set it to `true`, in place of **ge_cloud_direct**, when your inverter is
controlled by something else, such as GivTCP or the GivEnergy app, and you only want GE Cloud for your EV charger.
The inverters on your account are then never read, written to or reported; **ge_cloud_automatic_evc** and **ge_cloud_evc_control**
work as above. See [Components - Monitoring and control](components-inverters.md#monitoring-and-control-gecloud).

### SolaX Cloud Direct

Predbat supports direct communication with the SolaX Cloud API to control SolaX inverters and batteries without requiring local integrations.

#### Solax Cloud Setup

To use SolaX Cloud Direct, you need to obtain API credentials (client ID and client secret) from your SolaX Cloud account:

1. Log in to your SolaX Cloud account at:
   - EU: <https://www.solaxcloud.com>
   - US: <https://www.solaxcloud.us>
   - CN: <https://www.solaxcloud.com.cn>
2. Navigate to Settings → API Management (or Developer Settings)
3. Create a new API application or access existing credentials
4. Copy your **Client ID** and **Client Secret**
5. Add these to your `apps.yaml` configuration

If you set **solax_automatic** to `true`, Predbat will automatically discover your plants, inverters, and batteries, and configure all necessary entities without manual intervention.

```yaml
  solax_client_id: !secret solax_client_id
  solax_client_secret: !secret solax_client_secret
  solax_region: 'eu'  # Options: 'eu', 'us', or 'cn'
  solax_automatic: true
  solax_enable_controls: true
```

Keep `solax_client_id` and `solax_client_secret` in `secrets.yaml` rather than in `apps.yaml` - see [Storing secrets](apps-yaml.md#storing-secrets).

Set **solax_region** based on where your SolaX Cloud account is registered:

- `'eu'` - European region (default) - openapi-eu.solaxcloud.com
- `'us'` - United States region - openapi-us.solaxcloud.com
- `'cn'` - China region - openapi.solaxcloud.com

**solax_plant_id**: If you have multiple plants registered in your SolaX Cloud account but only want Predbat to control specific plants, you can restrict Predbat to only control specific plant IDs:

```yaml
  solax_plant_id: '1618699116555534337'
```

If not specified, Predbat will control all plants found in your account.

**solax_enable_controls**: Set to `false` to disable automatic inverter control (read-only mode). Useful for monitoring without control:

```yaml
  solax_enable_controls: false
```

When **solax_automatic** is set to `true`, Predbat will:

1. Discover all plants with inverters and batteries in your SolaX Cloud account
2. Give each plant an inverter slot of its own, with `inverter_type` `SolaxCloud`, after any inverters you configured by hand
   in `apps.yaml` (those keep their slots, and `num_inverters` counts both)
3. Create and configure all required entities including:
   - Battery power, SOC, capacity, and temperature sensors
   - Inverter and PV power sensors
   - Energy totals (yield, charged, discharged, imported, exported, load)
   - Charge/discharge schedule controls (start/end times, target SOC, rates)
   - Enable/disable switches for charge and export schedules
   - Reserve SOC setting

No manual entity configuration is required when using automatic mode. The configuration is done by Predbat's discovery
from what SolaX reports (see [Automatic configuration](discovery-catalogue.md#automatic-configuration)), so a plant that
appears later is configured without a restart. A hand-written `SolaxCloud` inverter whose entities name the plant id is
taken over, with a warning. Do not keep any other hand-written SolaX inverter (`SX4`, `SOLAX` or `SolaxCloud`) in
`apps.yaml` as well: it would be counted and controlled twice, and Predbat logs a warning naming that slot.
If no plant has both an inverter and a battery, SolaX reports an error and retries, waiting longer each time (up to about
two hours) until one does.

When SolaX Cloud is configured, Predbat creates the following entities for each plant ID:

**Sensors:**

- `sensor.predbat_solax_{plant_id}_battery_soc` - Battery state of charge (kWh)
- `sensor.predbat_solax_{plant_id}_battery_capacity` - Battery capacity (kWh)
- `sensor.predbat_solax_{plant_id}_battery_temperature` - Battery temperature (°C)
- `sensor.predbat_solax_{plant_id}_battery_max_power` - Battery maximum power (W)
- `sensor.predbat_solax_{plant_id}_inverter_max_power` - Inverter maximum power (W)
- `sensor.predbat_solax_{plant_id}_pv_capacity` - PV array capacity (kWp)
- `sensor.predbat_solax_{plant_id}_pv_power` - Current PV power (W), summed over the plant's inverters and used for **pv_power**
- `sensor.predbat_solax_{plant_id}_grid_power` - Current grid power (W), summed over the plant's inverters and used for **grid_power**
- `sensor.predbat_solax_{plant_id}_pv_yield` - Total PV generation (kWh), summed from the plant's inverters and used for **pv_today**. It reads 0 on a plant whose inverters have no PV inputs, such as a lone AC-coupled battery inverter; PV on a separate inverter that SolaX does not measure is not seen, so set **pv_today** from another source if you have one
- `sensor.predbat_solax_{plant_id}_total_yield` - Total yield as reported by SolaX for the plant (kWh); on a plant with an AC-coupled battery inverter this includes battery discharge
- `sensor.predbat_solax_{plant_id}_total_charged` - Total battery charged (kWh)
- `sensor.predbat_solax_{plant_id}_total_discharged` - Total battery discharged (kWh)
- `sensor.predbat_solax_{plant_id}_total_imported` - Total grid import (kWh)
- `sensor.predbat_solax_{plant_id}_total_exported` - Total grid export (kWh)
- `sensor.predbat_solax_{plant_id}_total_load` - Total load consumption (kWh, calculated)
- `sensor.predbat_solax_{plant_id}_total_earnings` - Total earnings from exports

**Control entities:**

- `number.predbat_solax_{plant_id}_setting_reserve` - Battery reserve SOC (%)
- `select.predbat_solax_{plant_id}_battery_schedule_charge_start_time` - Charge start time
- `select.predbat_solax_{plant_id}_battery_schedule_charge_end_time` - Charge end time
- `number.predbat_solax_{plant_id}_battery_schedule_charge_target_soc` - Charge target SOC (%)
- `number.predbat_solax_{plant_id}_battery_schedule_charge_rate` - Charge rate (W)
- `switch.predbat_solax_{plant_id}_battery_schedule_charge_enable` - Enable/disable charging
- `select.predbat_solax_{plant_id}_battery_schedule_export_start_time` - Export start time
- `select.predbat_solax_{plant_id}_battery_schedule_export_end_time` - Export end time
- `number.predbat_solax_{plant_id}_battery_schedule_export_target_soc` - Export target SOC (%)
- `number.predbat_solax_{plant_id}_battery_schedule_export_rate` - Export rate (W)
- `switch.predbat_solax_{plant_id}_battery_schedule_export_enable` - Enable/disable exporting

If you disable automatic configuration, you must manually configure inverter entities in `apps.yaml` similar to other inverter types. In this case, set:

```yaml
  solax_automatic: false
  num_inverters: 1
  inverter_type: 'SolaxCloud'
```

Then manually configure all required entities following the standard Predbat inverter configuration pattern.

#### Multi-inverter / Multi-plant setup

If you have multiple SolaX plants, automatic configuration will handle them automatically. Each plant will be treated as a separate inverter in Predbat's configuration, in the order SolaX lists them.

#### Supported inverter types (SolaX cloud)

SolaX Cloud API supports various SolaX inverter models including:

- X1 series (single-phase)
- X3 series (three-phase)
- X3-Hybrid series
- Other SolaX cloud-connected inverters

Both residential (business_type=1) and commercial (business_type=4) installations are supported.

#### Troubleshooting (SolaX cloud)

If you experience connection issues:

1. Verify your client ID and client secret are correct
2. Confirm you're using the correct region setting
3. Check that your SolaX Cloud account has API access enabled
4. Review Predbat logs for authentication errors
5. Test your API credentials using the standalone test:

```bash
cd /app_configs/6adb4f0d_predbat
python3 solax.py --client-id YOUR_CLIENT_ID --client-secret YOUR_CLIENT_SECRET --region eu
```

### Solis Cloud API

**EXPERIMENTAL:** This is a new integration and may have issues.

Predbat includes support for Solis inverters via the Solis Cloud API, allowing direct cloud-based monitoring and control of Solis hybrid inverters with battery storage.

#### Solis Cloud Configuration

Add the following to your `apps.yaml` to configure the Solis Cloud integration:

```yaml
  solis_api_key: !secret solis_api_key
  solis_api_secret: !secret solis_api_secret
  solis_automatic: true
  solis_control_enable: true
  solis_cloud_pv_load_ignore: false
```

Keep `solis_api_key` and `solis_api_secret` in `secrets.yaml` rather than in `apps.yaml` - see [Storing secrets](apps-yaml.md#storing-secrets).

**Configuration options:**

- `solis_api_key` - Your Solis Cloud API Key (KeyId) - obtain from Solis Cloud portal
- `solis_api_secret` - Your Solis Cloud API Secret (KeySecret) - obtain from Solis Cloud portal
- `solis_inverter_sn` - Default is all inverters on your account unless set. Can be a single string or a list for multiple inverters.
- `solis_automatic` - Set to `true` to automatically configure Predbat entities (recommended, default: `false`)
- `solis_base_url` - Solis Cloud API base URL (optional, auto-detects region)
- `solis_control_enable` - Enable/disable control commands (default: `true`, set to `false` for monitoring only)
- `solis_cloud_pv_load_ignore` - Optional, defaults to false. When set to `true`, Predbat will override the **solis_automatic** setting and use the **load_today**, **load_power**, **pv_today** and **pv_power** sensors configured in `apps.yaml`.<BR>
This can be useful if the Solis cloud data in the does not accurately reflect your house PV and load (e.g. multiple inverters that share load or PV inverter and micro-inverters) and you want to use a custom sensors.  All other sensors will use either the `apps.yaml` entries or the Solis Cloud entities depending upon **solis_automatic**.
- `solis_nominal_voltage` - Optional, your battery's nominal pack voltage (e.g. cell count x nominal cell voltage per cell - **not** the live/resting battery voltage reported by the inverter, which varies with charge state). The inverter stores its charge and discharge limits as currents, so this is the voltage Predbat uses to convert them to watts: it sets the `battery_capacity` sensor, the max charge/discharge power and slot power sensors, and hence `battery_rate_max`. Without it, Predbat infers the voltage instead: on an LV pack it classifies the pack from the BMS-requested charge voltage the inverter reports (48V below 55V, 51.2V at or above it), and on an HV pack it continues to use the live reading. The LV result is fixed across polls, so nothing drifts as the battery charges and discharges, but it is an inference rather than a stated figure, so `battery_capacity` is flagged unreliable (a `reliable: false` attribute, plus a log warning). Set this option for an accurate figure - and note that on an HV pack it is the only way to stop the derived watt values moving with state of charge. `soc_max` must still be set manually either way (see below), the `battery_capacity` sensor is informational only and is not auto-bound to it.
- `solis_parallel_slaves` - Optional, for inverters wired in parallel (master and slave) on one battery bank. Maps each master's serial number to its slave's serial number, or a list of them; quote serial numbers that are all digits. On such a pair the master's charge and discharge slot current is the whole group's, shared between the inverters, so when Predbat sets the master's slots it adds each slave's planned current for the same slot to the master's own. Every slave must also be one of the inverters Predbat controls (see `solis_inverter_sn`), and the shared slot current only applies in TOU V2 mode (inverters with six charge and discharge slots).<BR>
With `solis_automatic`, both inverters of a pair report the shared battery, so counting both would add the slave's partial battery power on top of the master's (which is already the whole group's) and count the bank's size and charge twice. Predbat therefore configures the **master alone** for the group: the slave is left out of every battery, grid, load, import/export and control setting and is never written to, and the master is planned at the group's slot current and sized with the group's combined inverter power. The slave's PV still counts towards the PV totals, and a slave with no battery of its own is not folded or added to the group's power. Set `soc_max` to the **whole shared bank** (one value, on the master). A slave whose master is not one of the inverters, or has no battery Predbat configures, keeps its own battery, and this is logged as a warning. In a hand-written `apps.yaml` (without `solis_automatic`) nothing is left out for you and each inverter you list is planned at its own rate.
- `solis_parallel_slot_current_max` - Optional, used with `solis_parallel_slaves`: the most, in amps, that the master's slot current may be set to for the whole group. Without it the master's slots stay capped at its own battery limit (CID 7224/7226), however many inverters share them, and without `solis_parallel_slaves` it does nothing. Set it from your **battery bank's** rated maximum continuous charge and discharge current, never from the sum of the inverters' ratings: two inverters can draw more than a shared bank can safely take. Predbat also checks the slot accepts it by probing, as it does for every inverter's slot current, and uses the lower figure.

```yaml
  solis_parallel_slaves:
    "MASTER_SERIAL": "SLAVE_SERIAL"
  solis_parallel_slot_current_max: 270
```

#### Important notes (Solis)

**IMPORTANT:** The Solis Cloud integration cannot automatically determine your battery size from the inverter. You have two options:

1. **Manual configuration (recommended):** Set `soc_max` in `apps.yaml` manually to your battery capacity in kWh:

```yaml
  soc_max:
    - 13.5
```

Replace `13.5` with your actual battery capacity in kWh.

2. **Automatic detection:** Leave `soc_max` unset or set to 0, and Predbat will attempt to automatically determine battery size by analyzing historical charging data. This requires:
   - At least several days of historical data from `soc_percent` and `battery_power` sensors
   - Charging periods with at least 15% SoC change
   - May take time to collect sufficient data

Manual configuration is recommended as it's immediate and more reliable.

#### Automatic configuration (solis_automatic: true)

When `automatic: true` (recommended), Predbat will automatically create and configure the following entities for each inverter:

**Sensors:**

- Battery SOC, capacity, voltage, current, power, and temperature
- PV power and total energy
- Grid power and import/export energy
- Load power and consumption
- Inverter status and product model

**Control entities:**

- Reserve SOC setting
- Charge/discharge slot times (6 slots supported)
- Charge/discharge target SOC per slot
- Charge/discharge power rates
- Charge/discharge enable switches per slot
- Storage mode selection
- Battery protection settings

No manual entity configuration is required when using automatic mode.

Automatic mode plans each direction at the most a charge or discharge slot can actually be set to. Some inverters refuse slot currents well below the maximum current they report, with no way to read the real limit. For example, a 3.6kW inverter reports 100A but only accepts 60A. So when Predbat first sees an inverter, it measures the ceiling itself. It writes test currents to one of slots 2-6 that is not in use: first the inverter's reported maximum charge or discharge current, then lower values until one is accepted. It then puts back the value that slot held. It saves the result, and checks it again at most once a day, starting from the saved value. Until an inverter has been measured, the current it can deliver at its rated power is used as an estimate. Once measured, the measured ceiling replaces that estimate, so a hybrid that can charge from PV above its AC rating is not held back. Predbat only uses slot 1 itself, so the test does not touch the schedule. The results are published as `sensor.predbat_solis_<serial>_slot_charge_power_max` and `..._slot_discharge_power_max`, and used for `inverter_limit_charge` and `inverter_limit_discharge`. `battery_rate_max` is set to the larger of the two, so a battery allowed to discharge faster than it charges is planned at both rates. An `inverter_limit_charge` or `inverter_limit_discharge` you set in `apps.yaml` takes precedence - use it to state a lower limit such as your inverter's AC rating.

#### Manual configuration (solis_automatic: false)

If you disable automatic configuration, you must manually configure inverter entities in `apps.yaml` similar to other inverter types. In this case, set:

```yaml
  solis_api_key: !secret solis_api_key
  solis_api_secret: !secret solis_api_secret
  solis_automatic: false
  solis_control_enable: true
  num_inverters: 1
  inverter_type: 'SolisCloud'
  soc_max:
    - 13.5
```

Then manually configure all required entities following the standard Predbat inverter configuration pattern.

#### Supported inverter types (Solis Cloud)

The Solis Cloud API supports various Solis hybrid inverter models with battery storage, including:

- RHI series (single-phase hybrid)
- RAI series (AC-coupled retrofit storage inverter)
- S5 series hybrid inverters
- Other Solis cloud-connected hybrid inverters

Both V1 (older firmware) and V2 (newer firmware) time window formats are automatically detected and supported.

#### Troubleshooting (Solis Cloud)

If you experience connection issues:

1. Verify your API key and secret are correct
2. Check your inverter serial number is exact (no spaces or extra characters)
3. Confirm your Solis Cloud account has API access enabled
4. Review Predbat logs for authentication errors
5. Ensure `soc_max` is set correctly in `apps.yaml` (battery capacity in kWh)
6. Check that `control_enable` is set appropriately for your needs

### DEYE Cloud API

**EXPERIMENTAL:** This is a new integration and may have issues.

Predbat includes support for DEYE (Sunsynk-family) hybrid inverters via the DeyeCloud OpenAPI, providing direct cloud-based monitoring and battery control - no local Modbus/RS485 access is required.

#### DEYE Cloud Configuration

Create a developer app at [developer.deyecloud.com](https://developer.deyecloud.com) to obtain an App ID and App Secret, then add the following to your `apps.yaml`:

```yaml
  deye_app_id: !secret deye_app_id
  deye_app_secret: !secret deye_app_secret
  deye_username: !secret deye_username
  deye_password: !secret deye_password
  deye_data_center: 'eu'
  deye_automatic: True
```

Keep `deye_app_id`, `deye_app_secret`, `deye_username` and `deye_password` in `secrets.yaml` rather than in `apps.yaml` - see [Storing secrets](apps-yaml.md#storing-secrets).

**Configuration options:**

- `deye_app_id` - Your DeyeCloud developer app's App ID (obtained from developer.deyecloud.com)
- `deye_app_secret` - Your DeyeCloud developer app's App Secret
- `deye_username` - Your DeyeCloud account e-mail address or username
- `deye_password` - Your DeyeCloud account password
- `deye_data_center` - The DeyeCloud region your account is registered in: `'eu'` (default), `'am'` or `'india'`
- `deye_company_id` - Optional, only needed for installer/business accounts
- `deye_inverter_sn` - Optional, restrict Predbat to specific inverter serial number(s) - a single string or a list. Default is all battery inverters found on the account
- `deye_automatic` - Set to `true` to automatically configure Predbat entities (recommended, default: `false`)
- `deye_automatic_ignore_pv` - Optional, defaults to `false`. When `automatic` is enabled, set to `true` to prevent DEYE Cloud from overwriting the `pv_power` config
- `deye_battery_nominal_voltage` - Optional, your battery's nominal voltage in volts (for example `51.2` for a typical 16-cell LiFePO4 pack). Predbat multiplies the Ah and amp figures DEYE Cloud reports by this voltage to work out the battery size and maximum charge rate.
  Normally Predbat works out the voltage from the charge voltage the battery reports, assuming LiFePO4 cells; set it if your battery uses a different chemistry, or if the log warns that kWh cannot be derived and asks you to set `deye_battery_nominal_voltage` (or set `soc_max` instead).

`deye_auth_method` defaults to `'app_credentials'` so the self-hosted add-on manages its own DeyeCloud token from the credentials above. On Predbat.com the token is injected and refreshed by the platform instead (`deye_auth_method: 'oauth'`) - self-hosted users should leave this at the default.

When **deye_automatic** is set to `true`, Predbat will discover every battery inverter registered against your DeyeCloud account and automatically create and configure all required sensors and schedule control entities for each one - no manual entity configuration is required.

See [Components - DEYE Cloud API](components-inverters.md#deye-cloud-api-deye) for full details.

### Sunsynk Cloud API

**EXPERIMENTAL:** Nobody on the Predbat project has a Sunsynk account, so this integration's wire format is inferred from third-party open-source clients rather than documented, and every request/response is traced to the log by default so a tester can capture evidence for an issue report.

Predbat includes support for Sunsynk (DEYE-family) hybrid inverters via the Sunsynk Connect cloud API, providing direct cloud-based monitoring and, once confirmed against your own hardware, battery control - no local Modbus/RS485 access is required.

#### Sunsynk Cloud Configuration

Add your Sunsynk Connect account e-mail and password (the same login used by the Sunsynk phone app) to your `apps.yaml`:

```yaml
  sunsynk_username: !secret sunsynk_username
  sunsynk_password: !secret sunsynk_password
  sunsynk_region: 'sunsynk'
  sunsynk_automatic: true
  sunsynk_control_enable: true
```

Keep your Sunsynk login in `secrets.yaml` rather than in `apps.yaml` - see [Storing secrets](apps-yaml.md#storing-secrets).

**Configuration options:**

- `sunsynk_username` - Your Sunsynk Connect account e-mail address
- `sunsynk_password` - Your Sunsynk Connect account password
- `sunsynk_region` - The API region your account is registered in: `'sunsynk'` (default, `api.sunsynk.net`) or `'inteless'` (`pv.inteless.com`)
- `sunsynk_auth_method` - The login flow: `'password'` (default, RSA-encrypted login), `'password_legacy'` (the pre-2025 plaintext login, opt-in for regions that still serve it) or `'oauth'` (Predbat.com injects and refreshes the token)
- `sunsynk_inverter_sn` - Optional, restrict Predbat to specific inverter serial number(s) - a single string or a list. Default is all inverters found on the account. For parallel inverters sharing one battery, list the master only - its slaves are included automatically and the group is controlled as one inverter
- `sunsynk_automatic` - Set to `true` to automatically configure Predbat entities (recommended, default: `false`)
- `sunsynk_automatic_ignore_pv` - Optional, defaults to `false`. When `automatic` is enabled, set to `true` to prevent Sunsynk Cloud from overwriting the `pv_power` config
- `sunsynk_control_enable` - Allow Predbat to write charge/export schedules to the inverter (default: `true`, set to `false` for monitoring only)
- `sunsynk_battery_nominal_voltage` - Optional override for the battery pack's nominal voltage, only needed if it cannot be inferred from the reported charge target

`sunsynk_auth_method: 'password'` never automatically falls back to `'password_legacy'` - if the RSA login fails, retry with `password_legacy` deliberately rather than have Predbat silently send your password in plaintext. `password_legacy` is still sent over TLS, but without the additional RSA encryption layer, so only choose it for a region whose API still serves the older login.

Settings changes reach the inverter via the dongle's next poll, typically one to five minutes after Predbat writes them. Using the Sunsynk phone app while Predbat is running can overwrite Predbat's settings, and vice versa - there is a single whole-object write endpoint, so the last writer wins.

When **sunsynk_automatic** is set to `true`, Predbat will discover every inverter registered against your Sunsynk Connect account and automatically create and configure all required sensors and schedule control entities for each one - no manual entity configuration is required.

See [Components - Sunsynk Cloud API](components-inverters.md#sunsynk-cloud-api-sunsynk) for full details, and [Sunsynk Cloud setup](inverter-sunsynk.md#sunsynk-cloud) for the diagnostics CLI walkthrough.

### AlphaESS Cloud API

**EXPERIMENTAL:** Nobody on the Predbat project has AlphaESS hardware, so this integration's wire behaviour is inferred from AlphaESS's published Open API documentation and from the Home Assistant AlphaESS integration, rather than confirmed against real inverters. Every request and response is traced to the log by default, so a tester's log is usable evidence for an issue report - please open one if anything here doesn't match what you see.

Predbat includes support for AlphaESS hybrid inverters via the AlphaESS Open API, providing direct cloud-based monitoring and timed charge control - no local Modbus/RS485 access is required. It **cannot** control export, see below.

#### AlphaESS cannot be used to control export

**The AlphaESS Open API has no way to export your battery to the grid, so Predbat cannot make it do so.** This is a limitation of the API rather than of Predbat - see [issue #4701](https://github.com/springfall2008/batpred/issues/4701) for the field report and the evidence behind this section.

The only battery controls the API offers are a grid-charge window with a target SoC (`updateChargeConfigInfo`) and a discharge window with an SoC floor (`updateDisChargeConfigInfo`), or both together on entitled systems (`setTimeChargeBySn`). There is no forced-export, working-mode or dispatch endpoint of any kind. In practice that means:

- **Force Export does nothing.** AlphaESS's own documentation describes the discharge window as a *permission* window rather than a forced export: during the window the system runs in self-consumption mode, and outside it the battery is only allowed to charge. A programmed export window therefore has the battery cover house load and export nothing beyond genuine solar surplus, which is exactly what testers see.
- **Freeze Export does nothing either.** Predbat implements Freeze Export by disabling charging while leaving the inverter in Demand mode, so that solar surplus reaches the grid instead of the battery. The API has no way to stop the battery charging from solar - `gridCharge` gates only *timed grid charging*, and with it off the system reverts to self-consumption, where surplus solar charges the battery as usual. The settings Predbat writes for Freeze Export come out identical to the ones it writes for Demand mode.

**So set `select.predbat_mode` to `Control charge` on an AlphaESS system.** Predbat then plans and writes no export windows at all, and the plan contains only what the inverter can actually deliver: charging from the grid at cheap rates, and covering house load the rest of the time. Left in `Control charge & discharge`, Predbat builds a plan around exports that never happen, and it also programs the discharge window up to `plan_interval_minutes` ahead of each planned export slot - which, on the permission-window semantics above, bars the battery from covering house load until that window opens, so a load spike is met from the grid instead. That side effect has been reported separately, on leaving an Axle VPP event, in [issue #4723](https://github.com/springfall2008/batpred/issues/4723).

Forced export *is* achievable on AlphaESS hardware over **local Modbus**, whose dispatch registers offer forced discharge, forced export and a solar-export-priority mode. None of that is reachable from the cloud API. If controlled export matters to you, a local Modbus integration feeding Predbat's standard inverter entities is the route to it, and the AlphaESS Cloud component is still useful for monitoring alongside.

#### AlphaESS Cloud Configuration

Register a developer application at [open.alphaess.com](https://open.alphaess.com/) to obtain an AppID and AppSecret, then add them to your `apps.yaml`:

```yaml
  alphaess_app_id: !secret alphaess_app_id
  alphaess_app_secret: !secret alphaess_app_secret
  alphaess_automatic: true
  alphaess_control_enable: true
```

Keep `alphaess_app_id` and `alphaess_app_secret` in `secrets.yaml` rather than in `apps.yaml` - see [Storing secrets](apps-yaml.md#storing-secrets).

**Configuration options:**

- `alphaess_app_id` - Your AlphaESS developer AppID, from <https://open.alphaess.com/>
- `alphaess_app_secret` - Your AlphaESS developer AppSecret
- `alphaess_inverter_sn` - Optional, restrict Predbat to specific system serial number(s) - a single string or a list. Default is every battery system found on the account
- `alphaess_automatic` - Set to `true` to automatically configure Predbat entities (recommended, default: `false`)
- `alphaess_automatic_ignore_pv` - Optional, defaults to `false`. When `automatic` is enabled, set to `true` to prevent AlphaESS Cloud from overwriting the `pv_power` config
- `alphaess_control_enable` - Allow Predbat to write charge/export schedules to the inverter. Defaults to **`true`** - an AlphaESS component that is configured but not writing to the inverter is not what most users expect, so set this to `false` explicitly if you only want monitoring
- `alphaess_battery_rate_max` - Optional override, in Watts, for the battery's maximum charge/discharge rate - see below
- `alphaess_api_delay` - Optional pacing between API calls, in seconds (default: `2`). AlphaESS advise a minimum 10-second polling interval between calls to the same endpoint
- `alphaess_min_write_interval` - Optional minimum spacing between writes to the same inverter, in seconds (default: `300`). Both write endpoints are documented as writable once per 24 hours, so this is the first line of defence against exhausting that budget. Predbat applies a schedule in stages (window, then enable, then target SoC), so for up to 60 seconds after a write it will still send a small number of corrections to the schedule it just sent - otherwise a half-applied schedule, such as a charge window carrying the previous cycle's target SoC, would sit on the inverter for the whole interval

Regardless of `alphaess_control_enable`, `switch.predbat_set_read_only` holds back Predbat's own automatic writes - **including Predbat's periodic re-apply** of a schedule it already believes is correct, not just new plan changes. It does **not** hold back a manual press of a schedule write button in Home Assistant - that matches Sunsynk's behaviour. A press is not forced, though: it applies the schedule through the same path Predbat's own cycle uses, so it sends nothing if the payload is unchanged since the last successful write, and is held until the next eligible cycle if it falls inside `alphaess_min_write_interval`. A press can therefore reach the inverter, but is not guaranteed to. If you want to be completely sure nothing is written, avoid pressing a write button while read-only is set, as well as checking the switch.

**An AlphaESS-connected EV charger is detected automatically.** `getLastPowerData` reports its per-charger power as `null` when no charger is fitted, which is the one documented signal that one physically exists. For a system that has one, Predbat publishes `ev_power` (W) and `ev_energy_today` (kWh) and, when `automatic` is enabled, adds the charger of every system that has one to `car_charging_energy` and `car_charging_power`, after any charger that has a car, in place of what `apps.yaml` gives. The settings follow the systems whose load is counted, and your own values come back when no charger is left. The charger does not add a car or raise `num_cars`, because AlphaESS does not say whether a car is plugged in. `car_charging_hold`, which is on by default, takes the charger energy out of the house load. Systems with no charger are left out, because their EV energy reads a permanent zero that is indistinguishable from a charger nobody uses. Controlling the charger is not supported

Settings changes do not reach the inverter immediately: they land on the AlphaESS cloud straight away, but the inverter only picks them up on its next poll of the cloud, typically one to five minutes after Predbat writes them. Reading the settings back immediately after a write showing the old values is expected during that window, not a failure.

AlphaESS's charge and discharge endpoints are whole-object replacements, and there is no locking between callers. Using the AlphaESS phone app while Predbat is running can overwrite Predbat's settings, and using Predbat can equally overwrite a change you just made in the app - the last writer wins either way.

Charge and discharge windows are snapped to the API's 15-minute grid (`:00`, `:15`, `:30`, `:45`) before being written. This is because off-grid values are accepted by the API without an error but then silently ignored by the device, which would otherwise look like a working configuration that quietly does nothing.

Charge/discharge rate handling differs by system entitlement. Systems entitled to AlphaESS's periodic schedule API get a genuine power setpoint alongside up to six windows; systems that are not fall back to the older two-window endpoints, which have no rate field at all, so a **non-zero** rate you configure is simply not honoured there - only the window times and the enable flag reach the inverter. A **zero** rate is meaningful on both paths, however, because there is no separate pause endpoint - Predbat signals a hold by writing a window with a zero rate, and both the legacy and periodic paths turn that into a held window (discharge time control on, with no permitted period) rather than an open one. That holds the battery out of *discharging*; nothing in the API can stop it charging from solar, which is why Freeze Export is not deliverable - see [AlphaESS cannot be used to control export](#alphaess-cannot-be-used-to-control-export).

`battery_rate_max` is not reported by the API at all, so Predbat estimates it from the inverter's nominal AC power (`poinv`) rather than leave it unset - an unset value would silently fall back to a generic 2600W internal default instead. On a well-matched AlphaESS package `poinv` is close to the real battery rate, but where it isn't, correct it either with `battery_rate_max_scaling` (Predbat will suggest a value in the log once it has measured your actual achieved rate) or by setting `alphaess_battery_rate_max` directly to your pack's real limit in Watts.

The API does not report a grid export limit either, and Predbat defaults `export_limit` to 99999W in its absence. If your site's grid connection is capped below the inverter's rating (a G98/G99 limitation notice), you **must** set `export_limit` by hand in `apps.yaml` - otherwise Predbat will plan exports your connection cannot actually deliver. With more than one inverter, give `export_limit` as a list with one entry per inverter adding up to your site's limit (see [export_limit](#export_limit)).

With `alphaess_automatic` on, discovery sets `switch.predbat_inverter_hybrid` from what each system reports (see [The hybrid setting](discovery-catalogue.md#the-hybrid-setting)). A system is reported as AC-coupled (switch off) only on agreeing evidence - no DC PV strings reported alongside PV energy with no PV nameplate rating - and as a hybrid (switch on) when it reports DC PV strings. Until either has been seen it reports neither, since most AlphaESS units are DC-coupled hybrids; once decided, the answer is kept (across restarts too) rather than dropped each night or on a reading that leaves the strings out. If you have retrofitted an AC-coupled AlphaESS battery onto an existing PV system, check this switch by hand rather than relying on automatic detection.

AlphaESS also sells plug-in solar products with no battery (the VT1000 family, for example). Systems that report no battery capacity are skipped by design during discovery - there is nothing for Predbat to control on them, and they will not appear as an inverter.

Not every system serves live power data (`getLastPowerData`). If a system doesn't, Predbat automatically falls back to five-minute history data (`getOneDayPowerBySn`) instead, so it keeps working with slightly coarser timing. It's re-probed for live data on every config refresh, so it moves back to live data by itself if the system starts serving it again - no configuration change is needed either way.

Unbinding a system (available via a per-serial `switch.predbat_alphaess_<serial>_unbind` entity) is **one-way** from Home Assistant: Predbat can ask AlphaESS to unbind a system, but it cannot bind one back. Re-binding needs a verification code emailed to the system's registered owner, and has to be done outside Predbat - either with the standalone CLI (`python3 alphaess.py --verify` to request the emailed code, then `python3 alphaess.py --bind` once you have it) or via the AlphaESS portal.

With `alphaess_automatic` on, discovery drops an unbound system from the plan while your other systems remain. If `apps.yaml` itself configures the unbound system, remove it there, as its slot is kept otherwise. If it was your only system, Predbat's configuration is left as it was.

When **alphaess_automatic** is set to `true`, Predbat will discover every battery system registered against your AppID and automatically create and configure all required sensors and schedule control entities for each one - no manual entity configuration is required.

See [AlphaESS Cloud setup](inverter-setup.md#alphaess-cloud) for the diagnostics CLI walkthrough.

### Growatt Cloud OpenAPI

Predbat.com completes Growatt's OAuth flow and injects the short-lived access token, its expiry, the refresh handle, regional API base and the customer's selected inverter serial. The normal SaaS configuration is therefore generated for the instance rather than copied into a user's `apps.yaml`:

```yaml
  growatt_key: !secret growatt_key
  growatt_auth_method: oauth
  growatt_token_expires_at: '2026-10-20T23:00:00Z'
  growatt_token_hash: !secret growatt_token_hash
  growatt_inverter_sn: SPH123456
  growatt_base_url: https://opencloud.growatt.com/prod-api
  growatt_automatic: true
  growatt_control_enable: true
```

The token and token hash are credentials and must stay in `secrets.yaml` on a self-hosted installation. A raw access token without the Predbat.com refresh route will stop working when it expires.

Configuration keys:

- `growatt_key`, `growatt_token_expires_at`, `growatt_token_hash` and `growatt_auth_method`: the OAuth state supplied by Predbat.com
- `growatt_inverter_sn`: one serial or a list of serials authorised for this token
- `growatt_base_url`: the OpenAPI base URL for the Growatt application registration, default `https://opencloud.growatt.com/prod-api`. It must include the `/prod-api` path, not just the host, because the endpoint paths (such as `/oauth2/getDeviceInfo`) are appended to it. A trailing slash is ignored
- `growatt_automatic`: automatically bind all monitoring and schedule entities (recommended)
- `growatt_automatic_ignore_pv`: preserve a manually configured `pv_power` and `pv_today` source
- `growatt_control_enable`: allow dispatch writes, default `true`; set false for monitoring only
- `growatt_battery_rate_max`: optional W override when the reported battery rating is wrong or absent
- `growatt_api_delay`: delay between different-device calls, default `0.2` seconds
- `growatt_min_write_interval`: dispatch pacing, default and minimum `6` seconds (Growatt's five-second limit plus a second of margin)

Growatt's public time-slot dispatch has no SoC field. Predbat still exposes its usual charge target and export floor entities, but enforces them from telemetry, which Growatt updates about every five minutes. When the charge target is reached the charge slot stays in place at 0% power, so the battery holds until the window ends (full power resumes if the charge level falls more than 1% below the target); when the export floor is reached the export command is stopped. The local inverter `dischargeCutOffSOC` is also included in the discharge floor. Expect up to one telemetry interval (about five minutes) of overshoot and confirm the behaviour on the target model before relying on it.

Growatt has no reserve Predbat can hold the battery with, so the reserve functions (`switch.predbat_set_reserve_enable` and the reserve-based holds) are turned off for this inverter. Outside a slot the inverter runs its own self-consumption down to its local minimum.

The slot table Predbat last wrote is saved across restarts, and the table the device actually holds is read back every 10 minutes into `sensor.predbat_growatt_<serial>_dispatch_slots` (UTC times, in its `slots` attribute). When **switch.predbat_set_read_only** is turned on, or `growatt_control_enable` is false, Predbat clears the slot table it wrote, handing control back to the inverter's own settings. The slot table only carries the charge window. An export is sent as Growatt's timed discharge command (`duration_and_power_charge_discharge`, `dischargeCommand` at the planned power), because an export time slot on a live SPH only let surplus out, while the timed command exported the battery at full power. The command runs for 10 minutes at a time and is renewed while the export window lasts, so if Predbat stops running the inverter stops exporting by itself within 10 minutes. It is stopped (`selfConsumptionCommand`) when the window ends early, and on read-only or `growatt_control_enable: false`, as it keeps running even after `enable_control` is turned off. Before the first export command, Predbat disables the inverter's OpenAPI export limit if it reads as enabled (see below).

The API times are UTC. Predbat converts the local planned windows on every apply, including the current daylight-saving offset, and splits a window that crosses UTC midnight.

Predbat reads the inverter's OpenAPI export limit (`readDeviceDispatch` `export_limit`) every eight hours. Growatt gives it as a percentage; Predbat takes that as a percentage of the inverter's rated output (`nominalPower`). On a live SPH, while the limit was enabled - at 0%, and again at 100% - no OpenAPI command exported the battery; once it was disabled the timed discharge command exported at full power. So, while it is in control, Predbat disables the limit before an export unless it already reads as disabled (reading it first if it has not been read yet), and leaves it disabled - it is not set back on release. Predbat does not change it while it is read-only. If the limit still reads as enabled after three attempts to disable it, Predbat takes it as locked (by your installer, say): it stops trying, logs a warning, and plans exports within it. A limit that only could not be read back is never taken as locked. The lock is saved across restarts and cleared when a later read finds the setting changed, so changing it in the Growatt app makes Predbat try again.

`export_limit` is bound to `sensor.predbat_growatt_<serial>_export_limit`, the limit Predbat plans with, in W: 99999 (no limit) while the inverter's limit is disabled, unknown, or about to be disabled before an export; the inverter's own limit once it is locked, or while Predbat is read-only or not in control, as nothing will change it then. The inverter's own setting is in the sensor's `enabled`, `percentage`, `device_limit_w` and `locked` attributes. If your grid connection is capped below the inverter's rating, set `export_limit` in `apps.yaml`: your value is kept rather than replaced.

The inverter's own SoC floors from the device information are published as `sensor.predbat_growatt_<serial>_discharge_cutoff_soc` (`dischargeCutOffSOC`) and `sensor.predbat_growatt_<serial>_backup_cutoff_soc` (`backupCutOffSOC`, the off-grid minimum). The discharge cut-off acts as the floor for forced export, not as a reserve. Predbat's export commands stop at it, so at 100% Predbat's exports do nothing. Neither value is used as Predbat's minimum reserve, and the OpenAPI cannot change either, so set them in the Growatt app.

See [Components - Growatt OpenAPI](components-inverters.md#growatt-openapi-growatt) and [Growatt Cloud setup](inverter-setup.md#growatt-cloud-openapi).

### Fox Cloud API

Predbat can talk to Fox ESS inverters directly through the Fox Cloud API, configured with `fox_key` and the other `fox_` settings in `apps.yaml`.
These include `fox_poll_seconds`, which sets how often the live data such as battery SoC is fetched (default `300`).
See [Components - Fox ESS API](components-inverters.md#fox-ess-api-fox) for the full list of settings and what each one does.

### num_inverters

The number of inverters you have. If you increase this above 1 you must provide multiple of each of the inverter entities

It can be left out when a component configures your inverters automatically, such as [givtcp_rest](#rest-interface-inverter-control) or **ge_cloud_automatic**: it is then set for you.

```yaml
  num_inverters: 1
```

### inverter_type

inverter_type must be set to one of the inverter types that are already pre-programmed into Predbat (or to your own custom type).
It has no default: it may be left out only when a component configures the inverter automatically (any `*_automatic` option, such as `ge_cloud_automatic`, or `givtcp_automatic`, which is on by default with `givtcp_rest`). With `givtcp_automatic: false` you configure the inverter yourself, `inverter_type` included.
Otherwise Predbat stops with the error `inverter_type is not set in apps.yaml`.

The pre-programmed types are:

- `AlphaESSCloud` - AlphaESS Cloud integration
- `DeyeCloud` - DEYE Cloud API integration (EXPERIMENTAL)
- `DUMMY` - Dummy (simulated) inverter, for testing
- `EnphaseCloud` - Enphase Cloud integration (EXPERIMENTAL)
- `FoxCloud` - Fox Cloud integration
- `FoxESS` - FoxESS via modbus
- `GE` - GivEnergy via GivTCP
- `GEC` - GivEnergy Cloud integration
- `GEE` - GivEnergy EMC
- `GrowattCloud` - Growatt public OpenAPI integration (EXPERIMENTAL)
- `GS` - Ginlong Solis
- `GS_fb00` - Ginlong Solis (FB00)
- `GWMQTT` - Predbat Gateway (ESP32 Gateway over MQTT)
- `HanchuCloud` - Hanchu ESS Cloud integration
- `HU` - Huawei Solar
- `SA` - Solar Assistant
- `SE` - SolarEdge
- `SF` - Sofar HYD
- `SFMB` - Sofar HYD with solarman modbus
- `SIG` - SigEnergy Sigenstor
- `SIGCLOUD` - Sigenergy Cloud integration
- `SK` - Sunsynk
- `SolaxCloud` - SolaX Cloud API integration (EXPERIMENTAL)
- `SolisCloud` - Solis Cloud API integration (EXPERIMENTAL)
- `SunsynkCloud` - Sunsynk Cloud integration
- `SX4` - Solax Gen4 (Modbus Power Control)
- `TESLA` - Tesla Powerwall (via Teslemetry)

If you have multiple inverters, then set inverter_type to a list of the inverter types.

If you have created a [custom inverter type](inverter-custom.md#i-want-to-add-an-unsupported-inverter-to-predbat) in `apps.yaml` then inverter_type **must** be set to the same code as has been used in the custom inverter definition.

### inverter_hybrid_override

`inverter_hybrid_override` sets **switch.predbat_inverter_hybrid** from `apps.yaml`, above what discovery reads from your inverters
(see [The hybrid setting](discovery-catalogue.md#the-hybrid-setting)). Without it, an inverter component with automatic configuration
on sets the switch from what the inverter reports, and a value you set by hand is put back on the next changed report (including after
every restart). It has two forms:

- **A single value** holds the switch at that value whatever the inverters report. Predbat writes it whenever the switch differs - at
  startup and on any changed report - and logs `Coordinator: inverter_hybrid set on - inverter_hybrid_override in apps.yaml` (or `off`):

```yaml
  inverter_hybrid_override: False   # AC coupled, whatever the inverters say
```

- **A list, one entry per inverter**, in the same order as `inverter_type`. A `True` or `False` entry replaces what discovery reports
  for that inverter, or, for an inverter you configured by hand in `apps.yaml`, gives it a say it would not otherwise have. A `null` (or
  `None`, or a missing) entry leaves that inverter to what it reports. The entries then go through the usual rule: any inverter not hybrid turns the
  switch off, otherwise any hybrid turns it on, otherwise it is left as it is:

```yaml
  inverter_hybrid_override:
    - True    # inverter 0 is a hybrid, whatever it reports
    - null    # inverter 1: as discovery reports it
```

The list follows Predbat's inverter slots, which discovery assigns only for components that hand their inverters to it (GE Cloud
with `ge_cloud_automatic`); an inverter from another component that configures itself is not matched to an entry, so for those use
the single value. A value that is not `True`, `False` (or `on`/`off`, `yes`/`no`), or a list of them and `null`, is ignored with a warning.
Teslemetry's own `teslemetry_hybrid` still sets what Teslemetry reports; `inverter_hybrid_override` sits above it.

### geserial

geserial is only needed when you point `apps.yaml` at GivTCP's own Home Assistant entities yourself - without [givtcp_rest](#rest-interface-inverter-control),
or with `givtcp_automatic: false`. With `givtcp_rest` and `givtcp_automatic` on (the default) Predbat configures your inverters from GivTCP's REST API,
so the GivTCP template does not set it.

Only for GE inverters, this is a helper regular expression to find your inverter serial number, if it doesn't work edit it manually or change individual entities to match.

If you  have more than one GivEnergy inverter you will need one per inverter to be used in the later configuration lines.  If you only have a single GivEnergy inverter then comment out all lines that refer to geserial2 in `apps.yaml`.

```yaml
  geserial: 're:sensor.givtcp_(.+)_soc_kwh'
  geserial2: 're:sensor.givtcp2_(.+)_soc_kwh'
```

If you are running GivTCP v3 and have an 'All-In-One' (AIO) or a 3-phase inverter then the helper regular expression will not correctly work
and you will need to manually set geserial in `apps.yaml` to your inverter serial number which must be entered in lower case, e.g.:

```yaml
  geserial: 'chNNNNgZZZ'
```

*TIP:* If you have a single GivEnergy AIO, all control is directly to the AIO and the gateway is not required.<BR>
Check the GivTCP configuration to determine whether inverter 1 (the 'givtcp' sensors) is the AIO or the gateway, or inverter 2 (the 'givtcp2' sensors) is the AIO or gateway.<BR>
Then in `apps.yaml` comment out the lines corresponding to the gateway, leaving just the givtcp or givtcp2 lines for the AIO.
Also, delete the [appropriate givtcp_rest inverter control line](#rest-interface-inverter-control) corresponding to the gateway so that Predbat controls the AIO directly.

*TIP2:* If you have multiple GivEnergy AIO's, all the AIO's are controlled by the AIO gateway and not controlled individually.<BR>
geserial should be manually configured to be your AIO gateway serial number 'gwNNNNgZZZ' and all the geserial2 lines should be commented out in `apps.yaml`.
You should also delete the [second givtcp_rest inverter control line](#rest-interface-inverter-control) so that Predbat controls the AIOs via the gateway.

With [`givtcp_automatic`](#rest-interface-inverter-control) on (the default) Predbat does both of these for you: an AIO behind a gateway
that fronts several AIOs is left to the gateway, and a gateway in front of a single AIO is left out in favour of the AIO's own endpoint.

GivTCP version 3 is required for multiple AIOs or a 3-phase inverter, but it should be noted that GivTCP there are still compatibility issues between GivTCP and the 3-phase inverters.

## Inverter control configurations

NB: literal numeric values for the power-limit settings below (`inverter_limit`, `pv_ac_limit`, `export_limit`, `inverter_limit_charge`, `inverter_limit_discharge`, `inverter_limit_export`, `inverter_limit_charge_dc`, `battery_rate_max`, `inverter_battery_rate_min`) must always be in **watts** — e.g. `7300` for a 7.3 kW inverter, never `7.3`. Predbat's unit auto-conversion only fires when the value is a sensor reference (it reads `unit_of_measurement` from the HA entity); for literal values there is no entity to read, so the raw number is taken as watts. A literal `inverter_limit: 7.3` will be interpreted as 7.3 W and clamp `battery_draw` to ~0.0006 kWh per 5-min step, producing a plan that looks like Predbat refuses to discharge the battery.

### **inverter_limit**

One per inverter.

Controls the way Predbat models your inverter, this does not change the way it is controlled.

When set, it defines the maximum AC output power in watts for your inverter.
This is used by Predbat in calculating the plan to emulate clipping that occurs in the inverter when your solar produces more than the inverter can handle,
but it won't be that accurate as the source of the data isn't minute-by-minute.

For a Hybrid inverter make sure the Hybrid Inverter toggle is on, you should set the inverter limit to be the maximum power of the inverter in Watts e.g. a 5kW inverter will have a limit of 5000.
If you have a separate Micro Inverter for your PV then you should add its power to the inverter limit

For an AC Coupled inverter make sure the Hybrid Inverter toggle is off and set this to the power of your AC Coupled inverter.
Do not add on separate Micro Inverters to the total power.

If you have multiple inverters then set the value of each one in a list format.

Example:

```yaml
  inverter_limit: 5000   # 5 kW — must be in watts when set as a literal
```

NB: inverter_limit is ONLY used by Predbat to improve the quality of the plan, any solar clipping is done by the inverter and is not controlled by Predbat.
See [Systems that clip](customisation.md#systems-that-clip) for how Predbat plans around clipping and the trade-offs involved.

### **pv_ac_limit**

Optional, applies to **non-hybrid (AC coupled) inverters only**.

Controls the way Predbat models the maximum AC output of your PV system.
This does not change the way the inverter is controlled.

When set, defines the maximum AC output power in watts for your PV system (e.g. microinverters).
This is used by Predbat to model clipping that occurs when your PV generation exceeds the AC output limit,
for example if you have microinverters with a rated maximum AC output.

This setting is ignored for hybrid inverters (`inverter_hybrid: true`) because in a hybrid system the PV
connects directly to the DC bus and clipping is already modelled via `inverter_limit`.

Example:

```yaml
  pv_ac_limit: 3600
```

NB: pv_ac_limit is ONLY used by Predbat to improve the quality of the plan, any solar clipping is done by the inverter and is not controlled by Predbat.
See [Systems that clip](customisation.md#systems-that-clip) for how Predbat plans around clipping and the trade-offs involved.

### **site_import_limit**

Optional, one value for the whole site.

Controls the way Predbat plans car and battery charging, this does not change the way anything is controlled.

When set, defines the maximum power in watts your whole site can import from the grid, for example the rating of your main fuse
or the import limit set in your inverter or load balancer (e.g. `14500` for a 16 kVA supply held at about 14.5 kW).
If you do not set it, or set it to 0, import is assumed to be unlimited and Predbat plans as before.

With it set, Predbat plans within the limit in every slot:

- **House load comes first and is never reduced.** If the house load alone is over the limit, no car or battery charging is planned in that slot.
- **The car comes next.** Each car slot is planned at **car_charging_rate**, reduced only if that plus the forecast house load would go over the limit.
The car planner then adds more cheap slots so the car still reaches its target. With more than one car, car 0 is planned first and each later car gets what the cars before it leave,
see [Multiple cars and a site import limit](car-charging.md#multiple-cars-and-a-site-import-limit).
- **The battery uses what is left.** Where there is not room to charge the battery at its full rate, Predbat plans it to charge more slowly there and moves battery charging into other cheap slots.

Example:

```yaml
  site_import_limit: 14500
```

It can also be an entity, such as an `input_number` or a power sensor in W or kW, if you want to change the limit yourself,
for example lowering it on cold nights when a heat pump takes much of one phase of a 3-phase supply:

```yaml
  site_import_limit: input_number.site_import_limit
```

Predbat reads the entity again every cycle, so a change to the entity takes effect on the next plan.
It is one value applied to every slot of the plan, so a lowered limit applies to the whole plan until you raise it again.
If the entity is unavailable, or not a number, Predbat plans with no limit.

NB: `site_import_limit` is ONLY used by Predbat to improve the quality of the plan. Predbat does not enforce it: it relies on your inverter's grid import limit,
your EV charger's load balancing or your own automations to keep the site under the limit.
Predbat does not throttle the car to make room for the battery - if the car is stopping the battery charging enough, reduce the car's rate with your charger's own controls
and set **input_number.predbat_car_charging_rate** to match.

The cars are planned around the same house load forecast the rest of the plan uses, including its in-day adjustment, so in every slot the cars Predbat plans plus the house stay within the limit (unless the house alone is over it).
A car whose slots Predbat cannot move, such as one on Octopus Intelligent or one charging outside its plan, keeps its slots, so the house plus that car can still go over the limit; making it car 0 only means the cars planned after it are capped around it.

### **export_limit**

One per inverter (optional).

Controls the way Predbat models your inverter, this does not change the way it is controlled.

When set defines the maximum watts of AC power your inverter can export to the grid at (e.g. 2500).
This is used by Predbat in calculating the plan to emulate your inverter's software export limit setting that you will have if your G98/G99
approval was lower than your maximum inverter power (check your install information for details).

If you do not set an export limit then it is assumed to be unlimited (and thus limited by your inverter or PV system).

With more than one inverter, give every one of them an entry. Predbat adds the entries together, so for a limit on your whole grid connection they must add up to it. For 3680 W across two inverters that is 1840 W each, not 3680 W each:

```yaml
  export_limit:
    - 1840
    - 1840
```

When [discovery](discovery-catalogue.md#automatic-configuration) configures more than one inverter, do not give your whole site's limit as a single value. With Fox, GE Cloud, GivTCP, Growatt, Sigenergy, Solis, Teslemetry and the PredBat Hub it counts once for every inverter, so two inverters with `export_limit: 3680` are planned as 7360 W. With SolaX, Enphase, Deye, AlphaESS and Hanchu it applies to the first inverter only, and unless its integration reports a limit (see below), an inverter left without an entry counts as unlimited, so the total is too. Sunsynk uses the inverter's own export setting instead of your value when it reports one (otherwise it behaves like SolaX).

When the limit is below the battery's export rate, the plan's explanation for an export slot shows both figures, for example "discharging at up to 10.00kW (grid export limited to 3.68kW)", so you can see that the grid export, not the battery, sets the pace.

With **givtcp_rest**, **ge_cloud** and some other integrations, Predbat reads the limit from the inverter itself when you do not set one - see the section for your integration.

See [Systems that clip](customisation.md#systems-that-clip) for how Predbat plans around clipping and the trade-offs involved.

### **battery_export_permitted**

One per inverter (optional), an entity whose state is `on` or `off`.

Set it to an entity that reads `off` when your site may export spare solar but not battery energy, for example a Tesla Powerwall whose
installer left its export permission at Solar Only. While any inverter reads `off`, Predbat stops planning export windows. The battery
still covers the house load and spare solar is still exported, so unlike setting `export_limit` to 0 the rest of the plan stays accurate.

A missing or unavailable entity is treated as `on`. The Teslemetry component sets this for you with `teslemetry_automatic` on.

### **inverter_limit_charge** and **inverter_limit_discharge**

An optional list of values with one entry per inverter.

e.g.

```yaml
  inverter_limit_charge:
    - 4200

  inverter_limit_discharge:
    - 3000
```

When set in Watts, overrides the maximum charge/discharge rate settings used when controlling the inverter.

This can be used if you need Predbat to cap your inverter battery rate (e.g. due to grid import/export limitations or to charge overnight at a slower rate to reduce inverter/battery heating).
By default Predbat will normally configure all timed charges or discharges to be at the inverter's maximum rate and these options enable you to reduce that maximum rate.
[Low rate charging](customisation.md#inverter-control-options) could also be used to slow down Predbat's charge rate whilst still meeting the battery plan.

Some cloud integrations set these for you from the inverter's own reported ratings: SolisCloud and Sigenergy Cloud in automatic mode both set `inverter_limit_charge` and `inverter_limit_discharge` separately, with `battery_rate_max` as the larger of the two, so a battery that discharges faster than it charges is planned at both rates. A value you set in `apps.yaml` takes precedence.

With more than one inverter, these rates also decide how the fleet's SoC target is shared between the inverters. Each inverter is given a share of the energy to charge in proportion to its charge rate, or of the energy to discharge in proportion to its discharge rate, so the inverters finish together.
An inverter that is full (or at its reserve) is held there and the others take its share. Forced exports are shared by **inverter_limit_export** instead, see below.

### **inverter_limit_export**

An optional list of values with one entry per inverter.

e.g.

```yaml
  inverter_limit_export:
    - 2000
```

When set in Watts, caps the maximum discharge rate used specifically during forced export windows, without affecting the ECO mode discharge rate.

This is useful when you want to limit how fast the battery discharges to the grid during forced export periods (e.g. to reduce battery wear or meet grid export limits)
while still allowing the battery to discharge at full rate during ECO mode to cover house load.

The discharge [rate grid](apps-yaml-advanced.md#battery-rate-grids) is learned from forced exports, so Predbat measures them against this cap. A minute where the battery reached the cap records no battery limit, as the cap rather than the battery held it back.
A minute where the battery stayed below the cap is recorded as a battery limit: it also caps the ECO mode discharge Predbat plans at that SoC, and it shows on the Curves page. If this is set to 0 there are no forced exports, so no discharge evidence is gathered.

If not set, the value defaults to `inverter_limit_discharge` (or the inverter maximum if that is also not set).
Predbat will also use this rate when modelling the plan so the prediction accurately reflects the capped export rate.

With more than one inverter, a forced export's fleet SoC target is shared between the inverters in proportion to this rate, so a lower limit on one inverter gives it less to export and a higher per-inverter target SoC.
An inverter that reaches its reserve stops there and the others export the rest.

### **inverter_limit_charge_dc**

An optional list of values with one entry per inverter. Only relevant for hybrid inverters (`inverter_hybrid: true`).

```yaml
  inverter_limit_charge_dc:
    - 9200
```

When set in Watts, overrides the maximum DC battery charge rate used in Predbat's prediction model when solar is available.
This does not change how the inverter is controlled.

On a hybrid inverter, solar panels connect directly to the DC bus. This means the battery can charge from solar at a rate higher than `inverter_limit` (the AC throughput ceiling)
because the energy never passes through the AC conversion stage.

By default Predbat uses the derived `battery_rate_max_charge` value (calculated from `battery_rate_max` and `inverter_limit_charge`) to cap all ECO-mode battery charging,
which can underestimate how fast the battery fills from solar if your battery can charge at a faster DC rate.

When `inverter_limit_charge_dc` is set, Predbat uses it as the ceiling for DC solar charging in ECO mode instead of `battery_rate_max`.
Set it to the maximum DC charge rate of your battery system in Watts if this rate is higher than the normal maximum AC charge rate.

Note that for hybrid inverters the `inverter_limit` only applies to AC charging (grid) and not DC charge (from solar).

### **inverter_can_charge_during_export**

Global setting, defaults to `true`.

Controls the way Predbat models your inverter, this does not change the way it is controlled.

During a force export **or freeze export** period, if the generated solar exceeds the inverter limit or the export limit then the inverter will scale back the export rate.
If this setting is `true` then the inverter is able to charge the battery from excess PV while still in Force Export or Freeze Export mode.
If this setting is `false` then the inverter will not charge the battery and the excess PV will be lost.

For Freeze Export specifically, this means that during a solar surplus the battery still holds its SoC flat while the export limit alone can absorb all that surplus - it only starts charging once solar genuinely exceeds what load and the export limit together can use.

Freeze Export recapture also depends on your inverter type, not just this setting. Most inverters implement Freeze Export by simply disabling charging, so PV beyond the export limit really is clipped and lost; only inverters with a genuine "Feed-in First" mode - which prioritises house load, then export, then the battery - recapture it. Today that means FoxESS and the Solis FB00 local Modbus inverter (`GS_fb00`, which selects "Feed-in priority - No Grid Charging"), plus the five cloud integrations that switch the inverter into an export-first work mode for the freeze: FoxCloud ("Feedin", written into the scheduler slots Predbat already programmes), SolisCloud ("Feed-in priority"), SolaxCloud ("Feed-in"), SunsynkCloud and DeyeCloud (both "Selling First"). Predbat knows which is which from your inverter type and models the two differently, so setting `inverter_can_charge_during_export` to `true` will not make a non-Feed-in-First inverter charge during Freeze Export. Force Export is unaffected and is still controlled by this setting alone.

### **inverter_freeze_export_discharge_rate**

Global setting, defaults to `0` (disabled).

Controls the way Predbat models your inverter, this does not change the way it is controlled.

Freeze Export disables charging but leaves the inverter in Demand mode, so by default Predbat models the battery as still discharging to cover house load whenever load exceeds solar - only charging is prevented.

Some inverters (observed on AlphaESS) do not behave that way: instead of covering house load they only leak a small fixed battery discharge during Freeze Export. If your inverter behaves this way, set this to the observed battery-side discharge rate in Watts so Predbat's prediction model matches reality.

This does not apply to the built-in [AlphaESS Cloud](#alphaess-cloud-api) component, which cannot deliver Freeze Export at all - the observation above is necessarily from an AlphaESS controlled by some other means, since the Open API cannot disable charging.

```yaml
  inverter_freeze_export_discharge_rate: 269
```

When set, Predbat feeds this rate into the normal AC balance during a Freeze Export period instead of the load-covering discharge: house load consumes it first, and any surplus may reach the grid, subject to the battery reserve and the physical export limit. Leave this at `0` (the default) if your inverter discharges to cover house load during Freeze Export.

## Controlling the Inverter

There are a few different ways to control your inverter:

- Home Assistant entity controls (standard)
- GivTCP REST Interface (GivEnergy Inverters only)
- Service API
- MQTT API

### Home Assistant entity inverter control

Predbat can control inverters by updating Home Assistant entities.

The template `apps.yaml` for is pre-configured with regular expressions for many configuration items, but some of them may need updating to match your system.

If you only have a single inverter then the second inverter lines can be commented out if so desired or left in place (as they are ignored).

The **givtcp_rest** line should be commented out/deleted on anything but GivTCP REST mode.

#### Charge/Discharge rate

- **charge_rate** - Battery charge rate entity in watts
- **discharge_rate** - Battery discharge rate entity in watts

or

- **charge_rate_percent** - Battery charge rate entity in percent of maximum battery charge rate (0-100)
- **discharge_rate_percent** - Battery discharge rate entity in percent of maximum battery discharge rate (0-100)

or

- **timed_charge_current** - Battery charge rate entity in amps
- **timed_discharge_current** - Battery discharge rate entity in amps

#### Battery Information

- **battery_voltage** - Nominal maximum battery voltage (not current battery voltage) - only needed for inverters controlled via Amps and used internally by Predbat to convert Watts to Amps to control the inverter.
- **battery_rate_max** - Sets the maximum battery charge/discharge rate in watts (e.g. 6000).  For GivEnergy inverters this can be determined from the inverter, but must be set for non-GivEnergy inverters or Predbat will default to 2600W.
Predbat also uses **battery_rate_max** when learning the [rate grids](apps-yaml-advanced.md#battery-rate-grids), looking for charging at 95% of the max charge rate (**inverter_limit_charge** when that is lower) and forced exports at 95% of the max export rate (**inverter_limit_export**, else **inverter_limit_discharge**, when lower).
Be careful of setting the rate at a value higher than your inverter can handle for grid charging in order for Predbat to be able to find the historical 'full rate' charging/discharging needed to learn them.
- **soc_max** - Entity name for the maximum charge level for the battery in kWh.
If not set or set to 0, Predbat will attempt to automatically determine the battery size by analyzing historical charging data from `soc_percent` and `battery_power` sensors.
This requires at least several days of historical data with charging periods of 15% or more SoC change. If automatic detection fails, you must manually set this value.
- **soc_max_fallback** - Optional. The battery size in kWh (or an entity giving it) to plan with while `soc_max` is unset and Predbat has not yet estimated the size from charge history - without it Predbat uses 8 kWh. Unlike `soc_max` it is never treated as the battery's nominal size, so it does not constrain the estimate: once one exists it is used instead, however far it is from the fallback.
Some inverter integrations (e.g. Sunsynk) set this automatically from a capacity the inverter reports but cannot be trusted.
- **battery_size_power** - Optional. A battery power sensor (W, same sign convention and `battery_power_invert` as `battery_power`) used only for estimating the battery size from charge history, in place of `battery_power`. Set it when a more accurate battery-side reading exists for sustained charging than the one used for live power - Sunsynk sets it automatically to the battery management system's own power.
- **battery_min_soc** - When set limits the target SoC% setting for charge and discharge to a minimum percentage value. Don't point it at the same entity as **reserve**: that entity holds whatever reserve Predbat last wrote, so Predbat ignores `battery_min_soc` in that case and logs a warning
- **reserve** - sensor name for the reserve SoC % setting. The reserve SoC is the lower limit target % to discharge the battery down to.
Can also be set to a fixed percentage rather than an entity name for inverters that have no reserve register to point at -
the supplied Huawei and Sofar templates do this. A fixed value tells Predbat what the inverter is set to so it can be modelled,
but Predbat cannot then change the reserve, so `switch.predbat_set_reserve_enable` has nothing to write to and Predbat logs a
warning if something tries. This is true of any setting given a fixed value in place of an entity name.
- **battery_temperature** - Defined the temperature of the battery in degrees C (default is 20 if not set).
- **givtcp_battery_dod** - Optional depth of discharge for a GivTCP (REST) battery, one per inverter.
GivTCP does not report DoD, so set this if your battery cannot use its full nameplate capacity (e.g. 0.8 for an 80% DoD
battery). It defaults to 1.0, except for a directly connected All-in-One (device type code 80xx), where it defaults to
13.5 divided by the capacity GivTCP reports, because GivTCP reports the AIO's gross capacity. Predbat publishes `battery_soh` (measured capacity / design capacity) and combines it with this value into
`battery_dod_soh`, which `battery_scaling` is pointed at - so the planned battery size is design capacity x SoH x DoD.
SoH comes from the per-module `Battery_Capacity` vs `Battery_Design_Capacity` the BMS reports under `Battery_Details`.
A `battery_scaling` you set in `apps.yaml` wins over this: Predbat then plans with your value and ignores the reported SoH and `givtcp_battery_dod`.
A `battery_scaling` of 1.0 (as older templates shipped) counts as not set, so discovery still applies.
- **battery_calibration** - Optional sensor name reporting whether the battery is currently being calibrated (`on`/`off`).
A calibration cycle deliberately drives the battery outside its normal SoC range, so while one is running any plan would be
wrong and Predbat disables itself for that inverter. Leave unset if your inverter does not report this - an absent sensor
means "never calibrating". Set automatically for GivTCP (REST) users.

#### Power Data

One entry per inverter:

- **battery_power** - Current battery power in W or kW

Battery power should be positive for discharge and negative for charge, if your sensor is the other way around then set **battery_power_invert** to `true`

- **pv_power** - Current PV power in W or kW
- **load_power** - Current load power in W or kW
- **grid_power** - Current grid power in W or kW

Grid power should be negative for import and positive for export, if your sensor is the other way around then set **grid_power_invert** to `true`

e.g:

```yaml
  battery_power:
    - sensor.givtcp_{geserial}_battery_power
  battery_power_invert:
    - false
  grid_power:
    - sensor.givtcp_{geserial}_grid_power
  grid_power_invert:
    - false
  pv_power:
    - sensor.givtcp_{geserial}_pv_power
  load_power:
    - sensor.givtcp_{geserial}_load_power
```

NB: If you have a GivEnergy inverter and have [configured REST inverter control](#rest-interface-inverter-control) then the above power data sensors configured in `apps.yaml` will be ignored in preference of using data retrieved from the inverter via REST API calls.  To override this behaviour and use the configured sensors, set **givtcp_rest_power_ignore** to `true`.

If you are using the LoadML feature of Predbat and have multiple inverters that share the load, you will need to create a template load power sensor in `configuration.yaml` (you can't currently configure time-pattern trigger templates in the UI):

```yaml
# Home consumption power sensor, updated every 5 minutes instead of the default of every sensor state change
- trigger:
    - platform: time_pattern
      minutes: "/5"
  sensor:
    - name: "House Load Power"
      unique_id: "house_load_power"
      unit_of_measurement: kW
      device_class: power
      state_class: measurement
      state: >
        {% set pv_xxx = states('sensor.givtcp_xxx_pv_power') %}
        {% set pv_yyy = states('sensor.givtcp2_yyy_pv_power') %}
        {% set bat_xxx = states('sensor.givtcp_xxx_battery_power') %}
        {% set bat_yyy = states('sensor.givtcp2_yyy_battery_power') %}
        {% set grid = states('sensor.givtcp_xxx_grid_power') %}
        {% if pv_xxx in ['unknown','unavailable'] or
              pv_yyy in ['unknown','unavailable'] or
              bat_xxx in ['unknown','unavailable'] or
              bat_yyy in ['unknown','unavailable'] or
              grid in ['unknown','unavailable'] %}
              {{ this.state }}
        {% else %}
          {{ (pv_xxx | float(0)
            + pv_yyy | float(0)
            + bat_xxx | float(0)
            + bat_yyy | float(0)
            - grid | float(0)) | round(2) }}
        {% endif %}
```

And configure your **load_power** entry in `apps.yaml` to use this sensor:

```yaml
  load_power:
  - sensor.house_load_power
  - 0
```

The dummy '0' entry is required to stop Predbat reporting an `apps.yaml` validation error from **load_power** as it is expecting one sensor per inverter.

If you have multiple GivEnergy inverters and are using REST mode, then you should set **givtcp_rest_power_ignore** to `true` in `apps.yaml` for both inverters so Predbat uses your custom load power sensor (and not the inverter sensors via REST which will be incorrect):

```yaml
  givtcp_rest_power_ignore:
    - true
    - true
```

If you have multiple inverters then you need to configure both battery and PV powers in `apps.yaml`, but only a single **grid_power** sensor with a dummy '0' value to prevent an `apps.yaml` validation error, e.g.:

```yaml
  battery_power:
    - sensor.givtcp_{geserial}_battery_power
    - sensor.givtcp2_{geserial2}_battery_power
  grid_power:
    - sensor.givtcp_{geserial}_grid_power
    - 0
  pv_power:
    - sensor.givtcp_{geserial}_pv_power
    - sensor.givtcp2_{geserial2}_pv_power
```

If a single sensor reports the battery power for the whole site (for example an EMS in front of several inverters, which GE Cloud configures for you),
put it on the first inverter and a dummy `0` on the others. Predbat then treats the first sensor as the total for every inverter, and the rate grids
learn it against the combined battery (every inverter's SoC and rated rate together) rather than against the first inverter alone:

```yaml
  battery_power:
    - sensor.ems_battery_power
    - 0
```

With that set up, the rate grids are only learned while every inverter's SoC and charge/discharge rate sensors have history; if one is missing they
keep the curves they have rather than learn from the first inverter alone.

#### Battery SoC

- **soc_kw** - Entity name of the battery SoC in kWh, should be the inverter one not an individual battery.
If this sensor stops reporting a number (it reads unknown or unavailable while the inverter integration reconnects, say), Predbat keeps using the last
reading and **predbat.status** shows `Warn: Inverter 0 battery SoC reads unknown, keeping the last reading`.
If there is no last reading yet, because Predbat has just started, Predbat neither plans nor controls the inverter that run:
**predbat.status** shows `Error: Failed to fetch inverter data, not able to compute a plan` and the log has
`Warn: Inverter 0 battery SoC reads unknown and there is no last reading, not using the inverter data this run`.
An entity name that is wrong never reports a number, so Predbat does not plan at all until it is corrected.

or

- **soc_percent** Entity name of the battery SoC in percent of the maximum battery size, should be the inverter one not an individual battery.
If this sensor stops reporting a number (it reads unknown or unavailable while the inverter integration reconnects, say), Predbat keeps using the last
reading and **predbat.status** shows `Warn: Inverter 0 battery SoC reads unknown, keeping the last reading`.
If there is no last reading yet, because Predbat has just started, Predbat neither plans nor controls the inverter that run:
**predbat.status** shows `Error: Failed to fetch inverter data, not able to compute a plan` and the log has
`Warn: Inverter 0 battery SoC reads unknown and there is no last reading, not using the inverter data this run`.
An entity name that is wrong never reports a number, so Predbat does not plan at all until it is corrected.

#### Inverter Info  

- **inverter_reserve_max** - When set defines the maximum reserve setting in % (default is 100)
- **inverter_mode** - Givenergy inverter mode control
- **inverter_time** - Inverter timestamp, used to track the last update of the inverter data
- **inverter_battery_rate_min** - Defines the minimum discharge/charge rate of the battery in watts (default is 0)

#### Schedule

- **charge_start_time** - Battery charge start time entity - can be a HA select entity in format HH:MM or HH:MM:SS or a HA time entity.
- **charge_end_time** - Battery charge end time entity - can be a HA select entity in format HH:MM or HH:MM:SS or a HA time entity.
- **discharge_start_time** - Battery discharge start time, same format as charge_start_time.
- **discharge_end_time** - Battery discharge end time, same format as charge_end_time.
- **charge_start_hour**, **charge_start_minute** - Battery charge start time for inverters with separate hour and minute control entities.
- **charge_end_hour**, **charge_end_minute** - Ditto for battery charge end time.
- **discharge_start_hour**,  **discharge_start_minute** - Ditto for battery discharge start time
- **discharge_end_hour** and **discharge_end_minute** - Ditto for battery discharge end time
- **charge_time** - Battery charge time entity for inverters that require a charge time expressed as a range in the format "*start hour*:*start minute*-*end hour*:*end minute*".
- **discharge_time** = Ditto battery discharge time expressed as a time range.
- **charge_limit** - Entity name for used to set the SoC target for the battery in percentage (AC charge target)
- **charge_limit_enable** - Optional switch entity that enables the AC charge upper percent limit. When set, Predbat will turn this switch on whenever it writes a new charge limit value. Used by inverters (such as GivEnergy via GE Cloud) that have a separate enable/disable control for the charge limit register.
- **scheduled_charge_enable** - Switch to enable/disable battery charge according to the charge start/end times defined above.
- **scheduled_discharge_enable** - Switch to enable/disable battery discharge according to the discharge start/end times defined above.
- **discharge_target_soc** - Set the battery target percent for timed exports, will be written to minimum by Predbat.
- **pause_mode** - GivEnergy pause mode register (if present)
- **pause_start_time** - scheduled pause start time (only if supported by your inverter)
- **pause_end_time** - scheduled pause start time (only if supported by your inverter)
- **idle_start_time** - start time for idle (Eco) mode, for an inverter with **has_idle_time** (no built-in inverter type uses it). For a GivEnergy EMS (**inverter_type** `GEE`) set up by hand, the start time of the EMS's discharge slot 1, which Predbat keeps at 00:00 while it is in control and not read only
- **idle_end_time** - end time for idle (Eco) mode, for an inverter with **has_idle_time** (no built-in inverter type uses it). For a GivEnergy EMS (**inverter_type** `GEE`) set up by hand, the end time of the EMS's discharge slot 1, which Predbat keeps at 23:59 while it is in control and not read only

If you are using REST control the configuration items should still be kept as not all controls work with REST.

**Warning - window times are set to 00:00:00 on inverters with no enable switch:** if your inverter type has
[has_discharge_enable_time](inverter-custom.md#has_discharge_enable_time) set to False, Predbat has no switch to turn timed discharge off,
so it disables the discharge window by writing 00:00:00 to both **discharge_start_time** and **discharge_end_time** instead.
In Control charge & discharge mode it sets them back to 00:00:00 whenever no export is planned or running, and in any mode it also does it
when the Predbat mode or the read-only switch is changed. Predbat also keeps writing its planned charge window to **charge_start_time** and **charge_end_time**,
and if [has_charge_enable_time](inverter-custom.md#has_charge_enable_time) is also False it turns the charge window off the same way, by writing 00:00:00 to both:
in Control charge and Control charge & discharge modes whenever no charge is planned or running (for example while it waits for the next planned charge),
and in any mode when the Predbat mode or the read-only switch is changed.

If your inverter is controlled through services or a script and its **charge_time_format** is not "HH:MM:SS" (for example the SolaX Gen4+ Mode 8
template), leave **charge_start_time**, **charge_end_time**, **discharge_start_time** and **discharge_end_time** out of `apps.yaml`.
Predbat then creates its own `sensor.predbat_<inverter type>_<inverter number>_...` entities for them, e.g. `sensor.predbat_SOLAX_0_discharge_end_time`, and
writes the window times there. If you point them at your inverter's real time entities, Predbat overwrites those instead, and the 00:00:00 write
closes any window you set on the inverter yourself - for example a SolaX discharge window kept at 00:00-23:59 so the battery supplies the house.
Adding `set_charge_window: false` or `set_discharge_window: false` to `apps.yaml` does not stop these writes, see [has_time_window](inverter-custom.md#has_time_window).

Some inverters require a "button press" to be triggered by Predbat to update the charge/discharge schedules in the inverter after the appropriate HA entities have been set.

If your inverter features a combined charge/discharge update button, the **charge_discharge_update_button** can be set to the button name. e.g.:

```yaml
charge_discharge_update_button:
  - button.solis_charge_discharge
```

If your inverter has separate buttons for setting charging and discharging schedules on the inverter, set both **charge_update_button** and **discharge_update_button**. e.g.:

```yaml
charge_update_button:
  - button.solis_charge
discharge_update_button:
  - button.solis_discharge
```

The Predbat Gateway (Hub) sets this up itself: automatic configuration binds **schedule_write_button** to `switch.predbat_gateway_<serial>_schedule_write`.
A change to a charge or export slot start or end time, and an enable switched alongside it, is held by the Gateway and shown straight away on its select or switch, but not sent to the inverter until the schedule write switch is turned on.
The Gateway then sends the complete window in one command, followed by the enable, and the switch returns to off.
If the inverter refuses the window, the selects go back to showing the inverter's own schedule and Predbat writes the window again on its next update.
If you change a slot time by hand, turn the schedule write switch on afterwards; a change that is never written goes back to the inverter's schedule after 10 minutes.

*TIP:* Some older GivEnergy inverters such as the Gen 1 hybrid and AC3 inverter that have had firmware upgrades to introduce battery pause functionality do not have sufficient memory on the inverter to provide control of battery pause start and end times.
GivTCP does not recognise this and so still provides the select.givtcp_xxxx_battery_pause_start_time_slot and end_time_slot controls, but they do not work.<BR>
Predbat can report an error trying to set them, or they revert back to 00:00:00 after being changed by Predbat and there will also be errors setting these controls reported in the GivTCP log.<BR>
For these inverters the pause_start_time and pause_end_time entries should be commented out in `apps.yaml` to stop Predbat trying to use them.

See [creating the battery charge power curve](apps-yaml-advanced.md#battery-chargedischarge-curves) on the advanced settings page.

### REST Interface inverter control

For GivEnergy inverters Predbat can control the inverter directly via REST instead of via the Home Assistant GivTCP inverter controls detailed above.

When configured in `apps.yaml`, control communication from Predbat to GivTCP is via REST which bypasses some issues with MQTT.

- **givtcp_rest** - One entry per Inverter, sets the GivTCP REST API URL ([http://homeassistant.local:6345](http://homeassistant.local:6345)
is the normal address and port for the first inverter, and the same address but ending :6346 if you have a second inverter - if you don't have a second inverter
(or if you have multiple AIO's that are controlled through the gateway), delete the second line.<BR>
If you are using Docker then change 'homeassistant.local' to the Docker IP address.

*TIP:* You can replace *homeassistant.local* with the IP address of your Home Assistant server if you have it set to a fixed IP address.
This may improve reliability of the REST connection as it doesn't need to lookup the HA server IP address each time.

To check your REST is working open up the readData API point in a Web browser e.g: [http://homeassistant.local:6345/readData](http://homeassistant.local:6345/readData)

If you get a bunch of inverter information back then it's working!

With **givtcp_rest** set, Predbat reads the GivTCP REST API itself and publishes what it finds as its own
entities (`sensor.predbat_givtcp_0_*` and friends), then points its own settings at them - including
**inverter_type**, **num_inverters**, the control entities, and whichever of the daily energy totals **load_today**,
**import_today**, **export_today** and **pv_today** your `apps.yaml` leaves out. You do not need to configure any of those by hand.

If part of your fleet is not on GivTCP - another vendor's inverter, or one you configure by hand -
keep **num_inverters** in `apps.yaml` set to the size of the whole fleet. Auto-configuration only ever
raises it, never lowers it: the inverters that answered on GivTCP take the first slots, and whatever you
configured for the inverters after them is left as you wrote it.

The four daily energy totals are the one exception to auto-configuration winning: if you name a sensor
of your own for **load_today**, **import_today**, **export_today** or **pv_today** in `apps.yaml`,
Predbat uses your list exactly as written, as the whole total, and adds no inverter's own counter to it -
so list every inverter you want counted (the shipped `apps.yaml` names none of the four, so Predbat sets them all). It reads days of recorded history back from these to build its load model, and
repointing them at a sensor it has only just created would throw that history away and leave it
planning with no load model until the days build back up. This applies per setting, so naming one of
the four by hand leaves the other three auto-configured. Everything else Predbat auto-configures here
is read as a current value rather than as history, and anything you set for those is still overridden.

**battery_temperature_history** is the exception to that exception: it is read as history, but it is
still pointed at the first answering inverter's `sensor.predbat_givtcp_<n>_battery_temperature`, the same sensor
**battery_temperature** reads. Predbat predicts the battery temperature forward from it, and a different
sensor - such as a GivTCP battery stack sensor that always reads 0 - would make it plan every charge at
your **battery_temperature_charge_curve**'s coldest rate. Only the last 24 hours are used, so switching
sensor costs at most a day of temperature trend.

**export_limit** is also left to you if you set it. Predbat publishes the inverter's own export limit
as `sensor.predbat_givtcp_<n>_export_limit` (from GivTCP's `Export_Limit`) and points
**export_limit** at it only when `apps.yaml` does not set one. An `Export_Limit` of 0 is published as
99999 W (no limit), because inverters reading 0 there still export. Before this was fixed it was read
as a zero-export limit, so if your site really may not export, set `export_limit` in `apps.yaml` to a list with one `0` per inverter, for example `export_limit: [0, 0]` for two inverters;
until you set one, the log says so after each restart. If your `apps.yaml` value differs from a
non-zero limit the inverter reports, the log says so once - delete the
`export_limit` line to use the inverter's figure instead. GivTCP v2 and three-phase inverters do not
report an export limit, so for those keep setting it by hand. If only some of your inverters report
one, Predbat leaves **export_limit** entirely to `apps.yaml` (deleting it would make every inverter
unlimited); the log still notes any inverter whose own figure differs, so you can correct its entry.

Predbat also publishes the battery flows and the lifetime counters -
`sensor.predbat_givtcp_<n>_battery_{charge,discharge}_today` and
`sensor.predbat_givtcp_<n>_{load,import,export,pv,battery_charge,battery_discharge}_total`. Nothing in
Predbat reads these - they are there for you, since on a REST-only setup (GivTCP's own Home Assistant
integration not installed) they are the only GivEnergy energy entities in Home Assistant, and grid
in/out, solar and battery in/out are the set its Energy Dashboard asks for.

- **givtcp_automatic** - Optional, defaults to `true`. Set to `false` to stop Predbat pointing its settings
at those entities, so you can configure `apps.yaml` yourself. The entities are still published either way,
so you can name them by hand - or point an individual setting at a sensor of your own.
With `givtcp_automatic` on (the default) Predbat's discovery also sets **switch.predbat_inverter_hybrid** from each inverter's
`Invertor_Type`: off for an AC-coupled or All-in-One model, on for a hybrid, and left alone when the type is unknown (see
[The hybrid setting](discovery-catalogue.md#the-hybrid-setting)). GivTCP did not set this switch before. A value you set by hand is put
back on the next changed report (including after every restart); set [`inverter_hybrid_override`](#inverter_hybrid_override) to manage the switch yourself.

With `givtcp_automatic` on, Predbat's discovery configures the inverters from what GivTCP reports, as it does for GivEnergy
Cloud (see [Automatic configuration](discovery-catalogue.md#automatic-configuration)):

- Each GivTCP endpoint that answers becomes a Predbat inverter, numbered in the order the endpoints answer. An endpoint that has
  not answered yet is not configured until it does, and Predbat says so once in the log.
- An inverter you configured by hand with a `givtcp_rest` entry (for example from the GivTCP template) is taken over by the GivTCP
  inverter at that URL, so it is not configured twice. `givtcp_rest` itself is never changed.
- `load_today`, `import_today`, `export_today`, `pv_today` and `export_limit` keep a value you set in `apps.yaml`. For the four
  daily totals your list is used exactly as you wrote it, as the whole total: one whole-house sensor on a two-inverter plant is
  not joined by the second inverter's own counter, so there is no need to pad the list with `0`. An inverter added later is not
  counted in a total you named until you add it yourself. A total you leave out of `apps.yaml` is set for you: `load_today`,
  `import_today` and `export_today` from the first inverter only, because inverters on one site share the grid CT and each
  would report the same figures, and `pv_today` from every inverter. The first inverter is the first `givtcp_rest` endpoint
  that reports the totals, so list the inverter on the grid CT first. If each inverter has its own CT (three phase, one
  inverter per phase), list your load, import and export sensors yourself: Predbat's own `sensor.predbat_givtcp_N_load_today`
  (and `_import_today`, `_export_today`) work for this, with N counting from 0 in `givtcp_rest` order.
- A setting GivTCP does not configure for an inverter, such as `battery_min_soc`, `battery_size_power`, or a pause control your
  inverter does not have, keeps the value you set in `apps.yaml` for that inverter.
- If you also use GivEnergy Cloud (`ge_cloud_automatic`) for the same inverter, Predbat configures it once, from GivTCP, and leaves
  GE Cloud running for its own data. Behind a GivEnergy EMS, GE Cloud configures the inverters instead unless the EMS's own GivTCP
  endpoint is in `givtcp_rest` (see below); the log then says `givtcp does not report the EMS itself`.
- A GivEnergy Gateway in front of two or more AIOs is configured as one inverter, through the Gateway, and an AIO endpoint behind it
  is left alone. A Gateway in front of a single AIO cannot control it: the AIO's own endpoint is used, and if you have not listed one
  in `givtcp_rest` Predbat warns you to add it.
- A GivEnergy EMS endpoint (GivTCP reports its `Invertor_Type` as `Ems`) is configured as one inverter of type `GEE` for the whole
  plant, and the battery inverters' own endpoints, if you list them too, are left alone. See [GivEnergy EMS through GivTCP](#givenergy-ems-through-givtcp).

#### GivEnergy EMS through GivTCP

Put the EMS's GivTCP REST URL in `givtcp_rest` (with the GivTCP add-on, the `/REST1`-style URL of the EMS). You can list the battery
inverters' own endpoints as well, or leave them out: either way Predbat drives the plant through the EMS, as one inverter, and the
EMS shares the work between the batteries.

- The charge window and **charge_limit** are the EMS's charge slot 1 and its target, and the export window is its export slot 1.
  They are published as `select.predbat_givtcp_<n>_charge_start_time`/`_end_time`, `number.predbat_givtcp_<n>_charge_limit`
  and `select.predbat_givtcp_<n>_export_start_time`/`_end_time`.
- **reserve** is the target of the EMS's discharge slot 1, the level the EMS discharges the batteries down to, published as
  `number.predbat_givtcp_<n>_reserve`, as GivEnergy Cloud does for an EMS. Writing it needs GivTCP 3.6.12 or later: with an older
  GivTCP Predbat logs a warning and keeps the reserve in that entity without sending it, so reserve hold and Freeze Charge
  have no effect until you upgrade.
- The EMS only lets the batteries cover the house inside its discharge slot 1, so Predbat keeps that slot's times at 00:00 to
  23:59.
- Predbat uses only slot 1, and the EMS would run any other slot that is set on its own schedule, whatever the plan. So Predbat
  turns off the EMS's charge, export and discharge slots 2 and 3 by setting their start and end times to 00:00. It logs the
  times each slot had, so note them if you may want them back. GivTCP has no control for slot 4: if your EMS has one, turn it
  off in the GivEnergy app or portal.
- Predbat checks these slots each time it reads the EMS (every minute) and puts them right if they have changed, while it is
  controlling the charge or export windows and is not read only. In Control charge mode it leaves the export slots to you. If
  the EMS does not take a change, Predbat logs a warning and tries again after an hour, then less often, up to once a day; set
  the slot by hand if the warning keeps coming back.
- **soc_kw** is the charge left across all the batteries (GivTCP's `Remaining_Battery_Wh`), and **battery_power**, **pv_power**,
  **grid_power** and **load_power** are the site's, from the EMS.
- **import_today**, **export_today** and **pv_today** are the EMS's own counters. The EMS has no house load counter, so
  `sensor.predbat_givtcp_<n>_load_today` is worked out from the others: import - export + solar + battery discharge - battery charge.
  Around midnight it reads 0 until all of the EMS's counters have reset, so a counter that resets late is not counted as load.
- An EMS does not report its battery size. Set **soc_max** in `apps.yaml` to the total of all the batteries behind it, and
  **battery_rate_max** if you want it: Predbat keeps what you set for the EMS's inverter. If **soc_max** is one battery
  inverter's own `battery_capacity_kwh` sensor, as in an `apps.yaml` made from an older GivTCP template, Predbat logs a
  warning asking you to change it.
- An EMS has no charge or discharge rate control. `number.predbat_givtcp_<n>_charge_rate` and `_discharge_rate` hold the
  rates Predbat sets without sending them anywhere, so the EMS does not limit a rate on Predbat's behalf. They start at,
  and are capped by, your **battery_rate_max**.
- With `givtcp_automatic` on (the default), Predbat binds **reserve**, **charge_rate** and **discharge_rate** to those
  entities and clears **charge_limit_enable** and **discharge_target_soc**, which the EMS does not have, so a value from an
  older template cannot drive a battery inverter behind the EMS.
- Leave each battery inverter's own slot 1 covering the whole day (00:00 to 23:59), as for GivEnergy Cloud, so that it never
  overrides the EMS.

This was built from one EMS's `/readData` capture and has not yet been tested on EMS hardware: please report how it behaves.

Note that Predbat will always retrieve inverter information via REST, this configuration only applies to how Predbat controls the inverter.

- **givtcp_rest_power_ignore** - Optional, defaults to false. When set to `true` for a given inverter, Predbat will use the configured sensor entities
(load_power, pv_power, grid_power, battery_power) instead of reading power values from the GivTCP REST API.
This can be useful if you want to use alternative sensors or if the REST API power readings are unreliable. Set this to false (or omit) to use REST API power readings (default behavior).

### Service API

Some inverters have the Service API enabled, this allows the configuration to call an arbitrary Home Assistant service to start/stop charging and discharging

- **charge_start_service** - Should be set to a service that is called when charging starts
- **charge_freeze_service** - If your inverter supports charge freeze set to a service that starts this mode
- **charge_stop_service** - Should be set to a service that is called when charging/charge freeze stops

- **discharge_start_service**  - Should be set to a service that is called when force export (discharge) starts
- **discharge_freeze_service** - If your inverter supports export freeze set to a service that starts this mode
- **discharge_stop_service** - Should be set to a service that is called when export/export freeze stops

Services that are not configuration will not be called.

Example service is below:

```yaml
  charge_start_service:
    service: switch.turn_off
    entity_id: "switch.sunsynk_inverter_use_timer"
```

See [Service API](inverter-custom.md#service-api) for details.

Note that **device_id** will be passed to the service automatically, or it can be set in `apps.yaml`.

### MQTT API

Some Inverters are enabled with an MQTT API, in this case certain MQTT messages are send via the HA MQTT service.

The **mqtt_topic** in `apps.yaml` set in the root of the MQTT topic (shown as **topic** below).

#### Set reserve

Called when the reserve (discharge-to %) is changed

topic: **topic**/set/reserve
payload: reserve

#### Set target soc

Called when the target (charge-to %) SoC is changed

topic: **topic**/set/target_soc
payload: soc

#### Set charge rate

Called to change the charge rate in Watts

topic: **topic**/set/charge_rate
payload: charge_rate

#### Set discharge rate

Called to change the discharge rate in Watts

topic: **topic**/set/discharge_rate
payload: discharge_rate

#### Set charge

Called when a charge is started

topic: **topic**/set/charge
payload: charge_rate

#### Set discharge

Called when a forced export (discharge) is started

topic: **topic**/set/discharge
payload: discharge_rate

#### Set auto

Called when a charge/discharge is cancelled and the inverter goes back to home demand mode.

topic: **topic**/set/auto
payload: true

## Balance Inverters

When you have two or more inverters it's possible they get out of sync so they are at different charge levels or they start to cross-charge (one discharges into another).
When enabled, balance inverters try to recover this situation by disabling either charging or discharging from one of the batteries until they re-align.

The Predbat configuration for balancing inverters is entirely through the
[Home Assistant controls for Balancing Inverters](customisation.md#balance-inverters); there is nothing to set
in `apps.yaml`.

Balancing used to have its own `balance_inverters_seconds` interval. It now runs as part of Predbat's normal
control cycle, so that setting has been removed - if it is still present in your `apps.yaml` it is ignored and
can be deleted.
