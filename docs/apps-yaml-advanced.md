# apps.yaml: advanced settings

`apps.yaml` settings most installations do not need: workarounds, restarts, battery curves, alerts and triggers. The general rules for editing `apps.yaml` are on [apps.yaml settings](apps-yaml.md).

## Watch List - automatically start Predbat execution

By default Predbat will run automatically every 5 minute and to execute the plan, and re-evaluate the plan automatically every 10 minutes.

You can manually force Predbat to start executing by turning **switch.predbat_active** on - see [Predbat's output data](output-data.md#basic-status).

Additionally Predbat can 'watch' a number of Home Assistant entities and if one of those changes, Predbat will automatically start executing.

This can be useful for EV owners such as to detect when you have plugged the EV in (for Predbat to stop the battery discharging), and with Intelligent Octopus Go if Octopus gives you additional charge slots.

In `apps.yaml`, uncomment (or add) the following lines, customising to the list of configuration items you have setup in `apps.yaml` and want Predbat to watch for changes for:

```yaml
  watch_list:
    - '{octopus_intelligent_slot}'
    - '{octopus_ready_time}'
    - '{octopus_charge_limit}'
    - '+[car_charging_planned]'
```

Note the notation for watch_list, a single value `apps.yaml` configuration item such as **octopus_intelligent_slot** is surrounded by curly bracket parenthesis {},
but for `apps.yaml` configuration items that can be a list such as **car_charging_planned** they are surrounded by +[ and ].

**car_charging_now** does not need to be in the watch list: Predbat already checks it every 15 seconds and re-plans as soon as the car starts or stops charging.

**octopus_saving_session** should not be in the watch list either: Predbat reads it on every update anyway, so watching it only adds extra re-plans that fall between the normal plan times.

**car_charging_soc** is best left out of the watch list too: Predbat reads it to plan the car's charge on every update, and a car SoC from a cloud integration changes while the car is out driving, so watching it re-plans for changes that do not matter.

## Config validation retries

`apps.yaml` is validated at startup, whenever its configuration changes, and on Predbat's periodic configuration refresh (every 8 hours).
If a sensor you've mapped isn't populated yet at that exact moment (e.g. a slower-starting integration during a Home Assistant restart), Predbat
reports a configuration error - correctly, at the time. If that sensor comes good on its own a few seconds later, Predbat automatically retries
validation a few times, so a self-healed condition clears its own error status rather than needing a manual restart.

If the error is still there once those quick retries are used up - for example a sensor that stays `unavailable` for several hours - Predbat keeps
re-checking at a slower pace: every 15 minutes for the first hour, then hourly, until validation passes. The warning then clears by itself within
an hour or so of the sensor recovering. Each re-check that still fails logs the validation errors again, so a sensor that stays broken adds a few
log lines an hour. Once validation passes, Predbat stops re-checking.

```yaml
  validate_config_retries: 2
  validate_config_retry_minutes: 1
```

**validate_config_retries** sets how many times to retry after an initial validation failure - the default is 2. **validate_config_retry_minutes**
sets how long to wait between each quick retry - the default is 1 minute. The slower 15-minute and hourly re-checks follow once the quick retries
are used up. Retries only happen after a validation failure; a clean `apps.yaml` is never re-checked early. Set **validate_config_retries** to 0
to disable retries entirely, including the slower re-checks (a failed validation then persists until the next restart, config change or
8-hour configuration refresh).

## Workarounds

There are a number of different configuration items in `apps.yaml` that can be used to tweak the way Predbat operates and workaround
weirdness you may have from your inverter and battery setup.

### Base load

Sometimes the load predictions can yield near zero data due to inaccuracy of data (e.g. a second PV system not tracked, car data being unreliable, poor sensors).
In order to not get unrealistically low values you can set a base load value (in watts) which Predbat will use as a minimum load for a slot duration.

To set a base load set **base_load** as an integer value in watts. The default is 100 watts if not specified.

```yaml
   base_load: 300
```

The above example load forecasts will now not fall below 300 watts which would be 0.15 kWh in a (default) 30-minute period.

### Clock skew

```yaml
  clock_skew: minutes
```

Skews the local (computer) time that Predbat uses (from the computer that Predbat is running on).<BR>
Set to 1 means add a minute to the Predbat computer time, set to -1 means take a minute off the Predbat computer time.
This clock adjustment will be used by Predbat when real-time actions happen e.g. triggering a charge or discharge.

If your inverter's time is different to the time on the computer running Home Assistant, you may need to skew the time settings made on the inverter when you trigger charging or discharging.
Again 1 means the inverter is 1 minute fast and -1 means the inverter is 1 minute slow.

Separate start and end options are applied to the start and end time windows, mostly as you want to start battery activity late (not early) and finish early (not late).

You can adjust the charge and discharge times written to the inverter by setting the following in `apps.yaml`:

```yaml
  inverter_clock_skew_start: minutes
  inverter_clock_skew_end: minutes
```

Skews the setting of the charge slot registers vs the predicted start time

```yaml
  inverter_clock_skew_discharge_start: minutes
  inverter_clock_skew_discharge_end: minutes
```

Skews the setting of the discharge slot registers vs the predicted start time

Predbat compares the inverter's own clock against the computer clock on every update and reports the result in the log
(`Inverter time ..., Predbat computer time ..., difference N minutes`). None of the `inverter_clock_skew_*` settings are
applied automatically, so if that difference is 5 minutes or more Predbat also logs a `Warn:` line, repeated at most once
an hour per inverter, reminding you to correct the inverter clock or to compensate for it with the settings above.
At 30 minutes or more the warning becomes an error and Predbat will trigger your `auto_restart` commands if configured.
An uncorrected skew shifts the start and end of every charge and export slot Predbat writes, which typically shows up as
unexpected grid import at the edges of each window.

### Battery size scaling

```yaml
  battery_scaling:
    - scale
```

Default value 1.0. Multiple battery size scales can be entered, one per inverter on separate lines.

This setting is used to scale the battery-reported SoC kWh to make it appear bigger or larger than it is.
With GivEnergy inverters (and possibly other inverters) they treat all batteries attached to an inverter as in effect one giant battery,
if you have multiple batteries on an inverter that need scaling you should enter a composite scaling value for all batteries attached to the inverter.

*TIP:* If you have a GivEnergy 2.6 or 5.2kWh battery then it will have an 80% depth of discharge but it will falsely report its capacity as being the 100% size,
so set battery_scaling to 0.8 to report the correct usable capacity figure to Predbat.

*TIP:* Likewise, if you have one or multiple GivEnergy All-in-Ones (AIOs),
it will incorrectly report the 13.5kWh usable capacity of each AIO as 15.9kWh, so set battery_scaling to 0.85 to correct this.
Divide 13.5 by the capacity your AIO actually reports, as some report a larger figure (around 16.8kWh, which needs 0.8).
If Predbat talks to GivTCP over REST, it recognises a directly connected AIO and scales it to 13.5kWh usable by itself
(see **givtcp_battery_dod**), so you can leave battery_scaling out or at 1.0. Any other battery_scaling you set is kept.

If you are going to chart your battery SoC in Home Assistant then you may want to use **predbat.soc_kw_h0** as your current SoC (as this will be scaled)
rather than the usual *givtcp_SERIAL_NUMBER_soc* GivTCP entity so everything lines up.

```yaml
  battery_scaling_auto: true|false
```

Default false. When set to true Predbat will automatically calculate `battery_scaling` based on historical charge data rather than using the static value above.

The calculation uses `find_battery_size()` to estimate the actual usable battery capacity from historical charging periods and
compares it to the nominal capacity (`soc_max`). A 7-day rolling history of daily estimates is stored in the sensor
`sensor.predbat_soc_max_calculated` (or `sensor.predbat_soc_max_calculated_N` for inverter N > 0).
The sensor state is the trimmed mean of the history (the highest and lowest samples are discarded when 3 or more data points exist,
giving a stable average that is robust to occasional outliers).

The calculation is performed at most once per calendar day to avoid wasting compute resources.
On subsequent Predbat cycles in the same day the stored sensor state is used instead.
If the day's calculation finds no usable charge (it runs just after midnight UTC, before an overnight charge), it is retried hourly
until it does, so that night's charge is used the same morning. The time of the last attempt is kept on the sensor as `last_attempt`.

Charge periods are found from the sign of `battery_power` (negative while charging). If that sensor reads the other way round,
discharges are mistaken for charges and every one is rejected because the SoC fell (`soc_change_too_small`); when the
SoC fell by 3% or more in most of the rejected periods (a point or two is treated as sensor jitter), the
`Unable to find any suitable charge periods` warning then says the sensor probably has the wrong sign and which
`battery_power_invert` value to try.

The resulting `battery_scaling` is clamped to the range [0.8, 1.0] if `soc_max` is configured.
If `soc_max` is not set the estimate is used directly and stays an estimate: it is never written back as `soc_max`,
so later days are measured afresh rather than held near the first figure.

This is useful for batteries that degrade over time — the scaling will gradually reduce as the measured capacity drifts
below the nominal figure, without needing any manual adjustment.

### Import export scaling

```yaml
  import_export_scaling: scale
```

Default value 1.0. Used to scale the import & export kWh data from GivTCP if the inverter information is incorrect.

### Inverter rate minimum

```yaml
  inverter_battery_rate_min: watts
```

Optional, set in Watts, when set models a "bug" in the inverter firmware
in some models where if charge or discharge rates are set to 0 you actually get a small amount of charge or discharge.
The recommended setting is 200 for Gen 1 hybrids with this issue.

The value is per inverter, and Predbat adds them up across inverters. A single value applies to each inverter. With more than one
inverter you can instead give one value per inverter as a list, which must have an entry for each inverter:

```yaml
  inverter_battery_rate_min:
    - 200
    - 100
```

### Inverter reserve maximum

```yaml
  inverter_reserve_max: percent
```

Global, sets the maximum reserve % that may be set to the inverter, the default is 100.
Some inverters refuse to be set to 100 (for example some GivEnergy Gen 2 & Gen 3 inverters and AIO firmware versions), so the GivTCP and Huawei templates set it to 98: comment the line out or set it to 100 if your inverter allows setting it to 100%.

A single value applies to every inverter. With more than one inverter you can instead give one value per inverter as a list,
which must have an entry for each inverter:

```yaml
  inverter_reserve_max:
    - 100
    - 98
```

When Predbat configures your inverters by [discovery](discovery-catalogue.md) and an inverter reports its own reserve
limit, that inverter gets the lower of its limit and your value. Other inverters keep your value.

### Savings Max Charge Slots

Every day Predbat calculates the [financial savings you have made by running Predbat](output-data.md#cost-saving-data) vs not using Predbat to automate your battery activity.

The are calculated by default by comparing Predbat's activity to you having one fixed nightly charge slot set to charge at the lowest import rate with a target of 100%.

You can change the number of simulated charge slots for this comparison by setting:

```yaml
  calculate_savings_max_charge_slots: 1
```

If set to 0 then Demand (Eco) mode will be used as the baseline, or if non-zero then the maximum number of charging slots can be set (e.g. 2).

## Automatic restarts

If the app that is providing the inverter control stops functioning it can prevent Predbat from functioning correctly.
In this case, you can tell Predbat how to restart the app using a service.

Right now only communication loss with GE inverters is detectable but in the future other systems will be supported.

When enabled if communication is lost then the service configured will be triggered and can cause a restart which may restart the connection.
This may be useful with GivTCP if you have time sync errors or lose the REST service every now and again.

The auto_restart itself is a list of commands to run to trigger a restart.

- The **shell** command will call a 'sh' shell and can be used to delete files and suchlike.
- The **service** command is used to call a service and can contain arguments of **app** (or legacy **addon**) and/or **entity_id**. The configuration below is for GivTCP v3.

```yaml
  auto_restart:
    - shell: 'rm -rf /homeassistant/GivTCP/*.pkl'
    - service: hassio/app_restart
      app: 533ea71a_givtcp
```

NB: If you are running GivTCP v2 then the line '533ea71a_givtcp' must be replaced with 'a6a2857d_givtcp'
as the slug-id (Home Assistant App identifier) is different between GivTCP v2 and v3.

## Battery rate grids

Batteries do not always charge or discharge at their full rated rate: most tail off their charge rate near full and their discharge rate near empty, and many limit charging (and sometimes discharging) when cold.
Predbat models this with two **rate grids**, one for charging and one for discharging: the rate the battery reaches, as a fraction of its rated rate, at each SoC (0-100%) and each battery temperature.
The grids only affect the accuracy of the plan - Predbat still instructs the inverter to charge or discharge at the rate the plan chooses.

Predbat learns both grids from your battery's own history, automatically, and falls back to the curves you set in `apps.yaml` (below) where it has no evidence. Learning is on by default:

- **battery_rate_grid_auto** - set to `False` to plan with your `apps.yaml` curves only. The evidence is still gathered, so you can compare your curves with it on the Curves page.
- **battery_rate_grid_history_days** - how many days of history the first scan reads (default 28). A long first read bypasses Predbat's history cache, so it does not keep that much history in memory afterwards.
- **battery_rate_grid_scan_days** - how many days each daily scan reads (default 2).

How the grids are learned:

- When Predbat starts it scans up to **battery_rate_grid_history_days** (default 28) days of your history - as much as Home Assistant has kept, as its recorder keeps 10 days unless you change `purge_keep_days` - then once a day the last **battery_rate_grid_scan_days** (default 2) days, more if it has not scanned for longer. A scan whose history read fails is tried again an hour later. Each scan looks for runs of 15 minutes or more where it was **Charging** (or, for the discharge grid, in a forced **Export**) with the rate set to its maximum - for charging the max charge rate (**inverter_limit_charge** when set), for a forced export the max export rate (**inverter_limit_export** when set).
  The first and last 5 minutes of each run are dropped (ramping up and down) and the rest is cut into 5-minute segments, each giving one point: SoC, battery temperature and the rate the battery reached.
- A minute where the battery did not actually charge (or discharge), or a forced export that did not reach the grid (from **grid_power**, when it has history), breaks the run: that is a control failure or the house using the power, not a battery limit.
  An export held back by **export_limit** (the grid export reached it) is still evidence: it shows the battery was not limited by its SoC or temperature, so it records no battery limit. The same goes for a forced export where the battery reached **inverter_limit_export**, which Predbat writes as its discharge rate. Discharge evidence needs **grid_power** history to tell these apart, so without it none is gathered.
  Whether the battery charged or discharged is read from the sign of **battery_power** (negative while charging). If a scan finds no segments, but in 15 or more full-rate minutes, more than it saw going the right way, **battery_power** showed the battery going the other way (discharging during a full-rate charge that drew from the grid, or charging during a forced export that reached it), the log warns that **battery_power** probably has the wrong sign: check **battery_power_invert**.
- A battery temperature reading of exactly 0 is treated as missing (several integrations report a missing reading as 0) and also breaks the run. If your temperature sensor only ever reads 0, or **battery_temperature_history** is not set, the grid has no temperature and is learned as a single SoC curve.
- The points are kept in Predbat's cache for a year, so last winter's cold-weather evidence is still there when the next cold spell arrives. Recent evidence counts for more: a point's weight halves every 90 days.
- The grid is fitted so the rate never rises as SoC rises (charge) or as SoC falls (discharge), and never rises as the temperature falls. A one-off reading that breaks that rule is averaged against its neighbours rather than followed.
  Values are capped at 1.2, as some systems run a little above their rated rate.
- A learned grid is used once it has at least 20 SoC x temperature cells from at least 3 different days. Until then the curves from `apps.yaml` are used, as they are wherever the evidence does not reach.
  Colder than any evidence, the coldest learned row is used, capped by your `battery_temperature_charge_curve` (or discharge curve) if you set one; Predbat never guesses a slower rate than it has seen.
  A grid learned without temperature (no **battery_temperature_history**) is capped by your temperature curve at every temperature.
- With more than one inverter the combined battery is learned from, as Predbat plans them as one (unless `fleet_power_curves_enable` is on, see [Fleet power curves](#fleet-power-curves), which holds the plan's rates under what each inverter can deliver).
- If you have set **input_number.battery_rate_max_scaling** (or **_discharge**), it is divided out of the evidence, as Predbat applies it on top of the grid.

How the plan uses them:

- For each step of the plan the grid row for that step's forecast battery temperature gives the battery's ceiling at each SoC, in kW (the grid value times your rated rate). A forecast temperature of exactly 0 is treated as missing and uses the 20 degree row of a learned grid. With `fleet_power_curves_enable` on, that ceiling is also held under what the inverters can deliver at that SoC for the step's part of the plan.
- On a path whose maximum is at or below your rated rate (AC charging, forced export) the ceiling is the same number of kW whichever path is used, so a cold battery limited to 1 kW is planned at 1 kW whether charging or exporting.
  On a path above your rated rate (a hybrid inverter's DC charging from PV) a learned grid scales with that path instead, as Predbat only ever sees the battery up to its rated rate; a temperature curve you set in `apps.yaml` stays an absolute limit there too.
  Before the rate grids, a `battery_charge_power_curve` or `battery_discharge_power_curve` was always a fraction of whichever maximum the path used, so on a path whose maximum differs from the rated rate the planned rate can now differ slightly.
- A rate below the ceiling is never scaled down.

### Checking the grids

Predbat publishes one binary sensor per grid:

- **binary_sensor.predbat_battery_charge_rate_grid**
- **binary_sensor.predbat_battery_discharge_rate_grid**

Each is **on** while a grid learned from your battery's history is in use, and **off** while your `apps.yaml` curves (or the full rated rate) are used. The attributes give:

- **source** - `learned`, `manual` (from your `apps.yaml` curves) or `default` (no curve set)
- **auto** - whether learning is on (**battery_rate_grid_auto**)
- **cells**, **segments** and **days** - how much evidence the learned grid has
- **temperature_range** - the coldest and warmest degree with evidence
- **updated** - when the learned grid last changed, and **last_scan** - when the history was last scanned
- **table** - the grid in use at every 10% SoC and 5 degrees

The **Curves** page in the web interface (Charts, then Curves) shows the status of both grids, each grid in 3D with the evidence from the last 90 days as dots, and a short table of each.

## Battery charge/discharge curves

These optional curves describe your battery in `apps.yaml`. With **battery_rate_grid_auto** on (the default) they are the fallback where the learned grids have no evidence;
with it off they are what Predbat plans with. Setting a curve no longer turns learning off.

- **battery_charge_power_curve** - a tail-off in charging at high SoC%.

Enter the charging curve as a series of steps of % of max charge rate for each SoC percentage.
The percentage steps can either be expressed as an integer number (e.g. 97) or as a string (e.g. "97"); the Percent symbol is not required (see example curve below).
A SoC percentage the curve does not set is full rate. **auto** (or leaving it unset) means no curve.

Modelling the charge curve becomes important if you have limited charging slots (e.g. only a few hours a night) or you wish to make accurate use of the
[low power charging mode](customisation.md#inverter-control-options) (**switch.predbat_set_charge_low_power**).
The YouTube video [charging curve and low power charging](https://youtu.be/L2vY_Vj6pQg) explains how the curve works.

If you pasted a curve logged by a Predbat version before the fix for [#6183](https://github.com/springfall2008/batpred/issues/6183) and you use **soc_percent** with a **battery_scaling** below 1.0,
it tapers too early (at battery_scaling 0.95, a taper that really starts at 91% was logged from about 87%): remove it and let the charge grid be learned.

Example charging curve from a GivEnergy 9.5kWh battery with the latest firmware and Gen 1 inverter:

```yaml
  battery_charge_power_curve:
    91 : 0.91
    92 : 0.81
    93 : 0.71
    94 : 0.62
    95 : 0.52
    96 : 0.43
    97 : 0.33
    98 : 0.24
    99 : 0.24
    100 : 0.24
```

- **battery_discharge_power_curve** - a tail-off in discharging at low SoC%, entered the same way as a series of steps of % of max discharge rate for each SoC percentage.

- **battery_charge_power_curve_default** / **battery_discharge_power_curve_default** - used in place of the curve above when that curve is not set.

Example:

```yaml
  battery_discharge_power_curve_default:
    10 : 0.85
    9 : 0.75
    8 : 0.65
    7 : 0.55
    6 : 0.45
    5 : 0.35
    4 : 0.25
    3 : 0.15
    2 : 0.10
    1 : 0.05
```

For Predbat to learn the grids it needs historical Home Assistant data for **status**, **charge_rate** (and **discharge_rate**), **battery_power** (one per inverter, or a [site-wide sensor on the first](apps-yaml-inverter.md#power-data)) and **soc_percent** or **soc_kw**,
plus **battery_temperature_history** for the temperature dimension and **grid_power** to spot exports that did not reach the grid.
If you have a GivEnergy inverter controlled through [GivTCP's REST API](apps-yaml-inverter.md#rest-interface-inverter-control) with `givtcp_automatic` on (the default),
Predbat points these at its own `predbat_givtcp_<n>_*` entities, which Home Assistant records, so there is nothing to add.
With `givtcp_automatic: false` set them in `apps.yaml` yourself, e.g. for the first inverter:

```yaml
  charge_rate:
    - number.predbat_givtcp_0_charge_rate
  discharge_rate:
    - number.predbat_givtcp_0_discharge_rate
  battery_power:
    - sensor.predbat_givtcp_0_battery_power
  soc_kw:
    - sensor.predbat_givtcp_0_soc_kw
```

## Fleet power curves

These two settings are for sites with more than one inverter. They go in `apps.yaml` like the other settings on this page.

- **fleet_power_curves_enable** - Multi-inverter sites only; has no impact on single-inverter sites. Default `False`. With this setting Off (False), Predbat plans a site with several inverters as one large site-wide battery. In practice the inverters don't run down or fill up together: an inverter with a smaller battery, a lower reserve, or a charge or discharge rate that you have overridden (for example held at zero) runs out, or fills, first. From that point the site can deliver only at the rate of the inverters that are left, and energy in an inverter that is held can't be delivered at all. Without this setting the plan keeps assuming the full rate from all inverters and counts that energy as available, so it can plan exports and avoid charges that the inverters can't deliver.<BR>
  With this setting On (True), Predbat works out how much the whole site can deliver at each level of overall charge, and plans within that. The charge and discharge limits are made separately for each part of the plan: from now to the end of the first charge window of an hour or more, then from there to the end of the next, and so on (consecutive slots count as one window). Discharge windows don't start a new part, because only a charge brings the inverters back to a known level. In the first part the limits start from each inverter's current SoC, so an inverter that fills up first stops taking charge when charging and one that has run down to its reserve stops delivering when discharging. After each window they start from where the inverters will be once they have charged for all the windows so far, at their own rates (the battery's slower charging near full is not allowed for), which is equally full if they all reach full and uneven if one runs out of time first.<BR>
  A charge window that is more than three plan intervals away (90 minutes at the default 30 minute slot size) is assumed to start from inverters that have run down to their reserve, because the house load will have reduced the inverter SoCs by then, and a charge window that is open or soon to open starts from the current SoC. An inverter drops out of a discharge when it reaches its own reserve (so an inverter with a higher reserve drops out first), and an inverter whose discharge rate is held at zero keeps its energy, which can't be delivered. Plans become more cautious about what the site can deliver and the plan's estimated cost can rise, because the plan is judged against what the inverters can actually deliver.<BR><BR>
  Limitations: the limits are built before Predbat has chosen the best plan, so they assume the plan charges as much as the charge windows allow. If the plan charges to a lower target, the inverters finish less full than assumed, and the plan can still count on a little more discharge than they can give. A charge or discharge rate override or reserve is assumed to last for the whole plan, so if you change one, Predbat picks it up when it next replans. Charge windows shorter than an hour are ignored when building the limits. With well-balanced inverters the setting makes no difference. The limits are for the live plan only: the replay of yesterday behind the savings sensors, the annual simulation and Compare tariff comparisons all use the single site-wide battery, as they model another day or other hardware.<BR><BR>
  What to expect: this setting helps Predbat to determine whether the plan can be carried out with your inverters, it is not about saving money. In a set of 96 test scenarios (six tariffs, summer and winter, four fleets, balanced and uneven starting charge, from one site's load and solar forecast) the plan with the setting Off counted on 34.5 kWh of forced charge and export that the inverters could not deliver, against 2.2 kWh with it On (1.9 kWh with `demand_discharge_sequence` set as well). In many test scenarios (56 of 96) nothing is gained as the plan was already deliverable. Where there is a gain it is typically around 0.7 kWh a day and at most about 5 kWh. The gain is largest in winter, with inverters/batteries of different sizes, with an uneven starting charge (one inverter much emptier than the others), and on Go, Cosy or Flux with Agile export. The setting had nil benefit for identical inverters and the smallest benefit on Agile import due to the 'choppy' nature of an Agile plan. A plan that charges to a low target with low power charge or low power export on can still be left up to a few kWh short.<BR><BR>
  When to use it: this setting helps most when the inverters are different (different battery sizes, reserves, rates or held rates), or are often at different levels of charge, and the plan has a few clear charge and discharge periods a day, as on Octopus Cosy, Go or Flux. It helps least, and can occasionally plan a little worse, when the inverters are well matched and run level, or when the tariff makes the plan charge and discharge many times in a day (for example Agile import with Agile export, or a very cheap overnight rate with Agile export), because the charge/discharge limits are made at the start of each plan cycle and can't follow repeated cycles. In those cases leave it off.

- **demand_discharge_sequence** - Multi-inverter sites with `fleet_power_curves_enable` On only. Default not set. When no battery is being force-exported, the house load is supplied from the batteries, but the inverters don't share it evenly: on some sites one inverter supplies house load first, and the others only take over once that one is empty. If you know that order, set it here and Predbat will allow for it when it works out what the site can deliver in a forced export that is some time away (a long wait gives the house time to run the first inverter down before the export). Each entry has `inverter_num` (the inverter, numbered from 0 as in the other `apps.yaml` lists), `sequence` (0 supplies the house first and the next number takes over once every inverter with the number before is at its reserve) and `weight` (the share of the load taken by each inverter that has the same sequence number, in proportion to the weights; default 100). If an inverter has run out, its share goes to the others with the same sequence number. Inverters you don't list come last and share the rest by their discharge rates. For example, inverter 2 first, then inverters 0 and 1 at a three to one ratio:<BR>

```yaml
demand_discharge_sequence:
  - inverter_num: 2
    sequence: 0
    weight: 100
  - inverter_num: 0
    sequence: 1
    weight: 75
  - inverter_num: 1
    sequence: 1
    weight: 25
```

  The sequence is a best guess: how inverters share a load can vary, so it will never be exact. The plan relies on the fleet total and on knowing whether an inverter is at its reserve, not on the exact split. Setting a sequence only changes the plan when an inverter runs down before the export, so with charging just before each export it makes no difference. It is worked out per slot from the predicted energy load, not the power, so it can't model a second inverter helping with house load above the first one's rate.

## Battery temperature curves

Your battery's maximum charge and discharge rate can be impacted by cold weather. The rate grids learn this from your history when **battery_temperature_history** is set;
you can also describe it in `apps.yaml`, as the fallback where there is no evidence (or what Predbat plans with when **battery_rate_grid_auto** is off).

- You must make sure battery_temperature is defined (one per inverter).
- Set **battery_temperature_history** to a sensor with history, this will be used to predict future temperatures based on past changes.
  With more than one inverter you can give a list of sensors, one per battery: Predbat plans with their average, minute by minute,
  leaving out any that read exactly 0 (a missing reading), and the rate grids learn from the same average
- Set **battery_temperature_charge_curve** to define the maximum charge rate in C which is a percentage of your battery capacity.
- Set **battery_temperature_discharge_curve** to define the maximum discharge rate in C which is a percentage of your battery capacity.

**GivTCP users:** GivTCP 3.6.13 renamed the battery stack temperature sensor from `sensor.givtcp_battery_stack_1_bms_temperature`
to `sensor.givtcp_battery_stack_1_battery_temperature`, and the old sensor now reads 0. If your `apps.yaml` still uses the old name,
Predbat predicts your battery at 0 °C and plans charging and discharging at the 0 °C rates in your temperature curves.
Check the sensor in Home Assistant and update **battery_temperature** and **battery_temperature_history** to the new name.
Predbat warns once (in the log and on its status) when the temperature history has read 0 for the last 24 hours.

If you control your inverter through Predbat's [GivTCP REST interface](apps-yaml-inverter.md#rest-interface-inverter-control) with **givtcp_automatic**
left on, you do not need to set either: Predbat points **battery_temperature** and **battery_temperature_history** at its own
`sensor.predbat_givtcp_<n>_battery_temperature`, read straight from GivTCP, and overrides any sensor you name for them.

An example for GivEnergy Gen2 battery is below.

*Note* You must adjust the curve for your system.
Degrees from -20 to 30 can be set; a reading warmer than 30 uses 30. A positive degree the curve does not set uses the 20 entry (or full rate if there is no 20 entry),
and gaps below 0 will use 0 degrees, or the coldest degree the curve sets if it has no 0 entry. Do not leave gaps in the curve between 20 and 0.
A reading of exactly 0 is treated as possibly missing (several integrations report a missing temperature as 0) and uses the 0 entry, or full rate if there is none;
any other reading between -1 and 1 degrees uses the 1 (or -1) degree entry, and if that is not set, the 0 entry (or the coldest degree set) as for any reading below 1 degree.

```yaml
  # Battery temperature charge adjustment curve
  # Specific in C which is a multiple of the battery capacity
  # e.g. 0.33 C is 33% of the battery capacity
  # values unspecified will be assumed to be 1.0 hence rate is capped by the max charge rate
  battery_temperature_history: sensor.givtcp_battery_stack_1_battery_temperature
  battery_temperature_charge_curve:
    20: 0.50
    19: 0.33
    18: 0.33
    17: 0.33
    16: 0.33
    15: 0.33
    14: 0.33
    13: 0.33
    12: 0.33
    11: 0.33
    10: 0.25
    9: 0.25
    8: 0.25
    7: 0.25
    6: 0.25
    5: 0.25
    4: 0.25
    3: 0.25
    2: 0.25
    1: 0.15
    0: 0.00
```

`battery_temperature_charge_curve_auto` has been replaced by the rate grids, which learn the charge and discharge rate by SoC and temperature together; remove it from `apps.yaml`.

## Weather Alert System

Predbat can take data directly from the Meteo-Alarm feed and use it to trigger keeping your battery charged so you have power in the event of a power cut.

Please look at the [Meteo Alarm](https://meteoalarm.org/) for more details. The `apps.yaml` must be configured to select the URL for your country and the events you want Predbat to retain your battery level for.``

```yaml
  # Alert feeds - customise to your country, the alert types, severity and keep value
  # Customise to your needs, delete the ones you don't want to trigger on - e.g. remove Amber, Moderate and Possible.
  alerts:
    url: "https://feeds.meteoalarm.org/feeds/meteoalarm-legacy-atom-united-kingdom"
    event: "(Amber|Yellow|Orange|Red).*(Wind|Snow|Fog|Rain|Thunderstorm|Avalanche|Frost|Heat|Coastal event|Flood|Forestfire|Ice|Low temperature|Storm|Tornado|Tsunami|Volcano|Wildfire)"
    severity: "Moderate|Severe|Extreme"
    certainty: "Possible|Likely|Expected"
    keep: 40
```

The event severity and certainty are all regular expressions and can be set to one or multiple values using regular expression syntax. Any unset values are ignored.

Your location (from Home Assistant) is used to filter alerts that apply only to your area. If this does not work or if you want to change the location,
you can also set **latitude** and **longitude** in the alerts section of the `apps.yaml`.

Events that match the given criteria will try to keep your battery at the percentage level specified by keep (default 100%) during the entire event period.
This works by using a much stronger version of best_soc_keep but only for that time period.

During an active weather alert, Predbat adds `[Alert]` to its status and shows a cloud with lightning (&#127785;) beside the battery state of charge in each affected HTML plan slot. The plan's History view shows it on past slots too.

Predbat records details of any weather alerts in the entity **sensor.predbat_alertfeed_status** which has a state value of the textual description of the alert.  The entity has two attributes:

- **keep** - set to the SoC keep percentage figure specified in `apps.yaml` (or the default 100) during the alert time period so can be used in an automation trigger if you want to take additional actions in Home Assistant
- **alerts** - set to a list of dictionaries of details of any current or future alert events that match your alert criteria in `apps.yaml`.  Each list entry contains event severity, certainty, urgency, area, time period, title, etc.

![image](https://github.com/user-attachments/assets/4d1e0a59-c6f8-4fb1-9c89-51aedfa77755)

## Triggers

- **export_triggers** - The export trigger feature is useful to help trigger your own automation based on Predbat predicting in the plan
that you will have spare solar energy that would be exported - this could happen if the battery is full or there is more predicted solar generation than can be charged into the battery.
You can use the trigger in an automation, for example, you could turn on an immersion heater or the washing machine to consume the excess solar power.

The triggers count export energy until the next active charge slot only.

For each trigger give a name, the minutes of export needed, and the energy required in that time.

Multiple triggers can be enabled by Predbat at once so in total you could use too much energy if multiple triggered automations all run.

Each trigger specified in `apps.yaml` will create a Home Assistant entity called 'binary_sensor.predbat_export_trigger_*name*'
which will be turned on when the predicted trigger conditions are valid.
Connect this binary sensor to your automation to start whatever you want to trigger.

Set the name for each trigger, the number of minutes of solar export you need, and the amount of energy in kWh you will need available during that period in apps.yaml:

For example:

```yaml
  export_triggers:
    - name: "large"
      minutes: 60
      energy: 1.0
    - name: "small"
      minutes: 15
      energy: 0.25
```

**Note:** Predbat will set an export trigger to On if in the plan it predicts that there will be more than the specified amount of excess solar energy over the specified time.<BR>
In the example above, the 'large' trigger will be set to On for the 1-hour period where Predbat predicts that there will be a *total* of 1kWh of excess solar generation *over that period*.
For clarity the trigger is not set based on actual excess solar generation or export.<BR>
It should also be recognised that this prediction could be wrong; there could be less solar generation or more house load than was predicted in the plan.

You can also trigger Home Assistant automations based on how Predbat is controlling the battery.

- **binary_sensor.predbat_charging** - Will be `On` when the home battery is inside a charge slot (either being charged or being held at a level).
Note that this does include charge freeze slots where the discharge rate is set to zero without charging the battery.

- **binary_sensor.predbat_exporting** - Will be `On` when Predbat is executing an export, including Freeze Export.
It is `Off` in read-only mode and during `Hold exporting`. Check battery power to see whether the battery is discharging.
