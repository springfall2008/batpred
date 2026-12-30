# FAQ

## I've installed Predbat but I don't see the correct entities

- First look at **predbat.status** in Home Assistant and the Predbat App log (which can be found in the list of log files in the System/Log area of the GUI).
See if any errors are warnings are found. If you see an error something is likely configured incorrectly,
check your entity settings are correct.
- Make sure a Solar Forecast is installed and it's auto-updated at least a couple of times a day (see the [Solar Forecast instructions](install.md#solar-forecast-install)).
If you are using the Solcast Integration then the default Solcast sensor names may be wrong, you might need to update the `apps.yaml` config to match your own names
(some people don't have the solcast_ bit in their entity names).

## Predbat is failing with Warn: Service call select/select_option data failed

Here's an example error message:

```text
2026-01-14 15:10:43.706153: Warn: Service call select/select_option data
{'option': '17:00:00', 'entity_id':
'select.predbat_fox_603j303046yp036_battery_schedule_charge_end_time'}
failed
```

This will happen if you have no actual selectors provided by integrations in Home Assistant before Predbat starts. You can workaround this by adding a
dummy selector to `configuration.yaml` and restarting HA e.g:

```yaml
template:
  - select:
      - name: "simple_select"
        state: "{{ states('input_select.my_input') }}"  # Current value
        options: "{{ ['Option 1', 'Option 2', 'Option 3'] }}"  # Available options
        select_option:
          - service: input_select.select_option
            target:
              entity_id: input_select.my_input
            data:
              option: "{{ option }}"
```

## Predbat is running but not producing a plan

There are a number of things to work through if Predbat isn't producing a plan:

- Check the [Predbat web console Log view](web-interface.md#log-view) and see if there are any warnings or errors. If there are you need to investigate and resolve those
- Check the [Web Console Apps view](web-interface.md#apps-view) to see if there are any errors with the `apps.yaml` configuration. Again these need to be resolved
- Check **predbat.status** in the [Web Console Dash view](web-interface.md#dash-view) - does it indicate there is a problem. See [Predbat status](what-does-predbat-do.md#predbat-status)
- Also in the Dash view, check what [Predbat mode](what-does-predbat-do.md#predbat-modes) is set. If you want Predbat to control your battery charging it must be set to 'Control charge', if you also want Predbat to be able to force export your battery, it must be set to 'Control charge & discharge'. In 'Monitor' mode Predbat monitors what the inverter is already planned to do, it does not produce a plan of its own
- In the Dash view, check that **switch.predbat_set_read_only** is not turned on, putting Predbat in [Read-only mode](what-does-predbat-do.md#predbat-modes) where Predbat will plan but not control your inverter.

## Why is my house load lower than expected, or zero?

If your house load is unusually low in the Predbat plan, then its often due to Predbat excluding some of your house load.

- Are your **load_today**, **import_today**, **export_today** and **pv_today** entries in `apps.yaml` correctly configured and pointing to the right inverter/Home Assistant entities?
- Check the history of these entities, are there gaps in them or do the entities go down during the day rather than continually increment - these need to be resolved if they do not increment continually over the day and reset at midnight.
- Have you accidentally used a power sensor (W or kW) rather than a daily energy sensor (Wh or kWh)?
- In the logfile do you see car/iBoost energy being excluded, e.g. "Today's predicted so far 19.0kWh with 3.2kWh car/iBoost/excluded load removed"? That figure includes any **load_exclude_energy** loads.
- If energy is being excluded and you have an EV/iBoost, have you configured the correct **car_charging_energy** energy sensor(s) to [filter car charging energy](car-charging.md#filtering-car-charging-energy-from-house-load) in `apps.yaml`?
- Are the sensors in [**load_exclude_energy**](apps-yaml.md#excluding-other-loads), if you have set it, the right ones? Everything they record is taken out of the house load.
- Do these sensors increment over the day or are there gaps or resets back to zero during the day?  Use a daily utility meter to wrap around your EV charger sensor to provide Predbat with a sensor that doesn't do this.
- Depending on the wiring of your EV charger and inverter, the inverter may not 'see' the EV charging energy.
If you configure car_charging_energy in `apps.yaml` then Predbat will be calculating an artificially low house load - turn **switch.predbat_car_charging_hold** off to stop this.
(That switch does not affect **load_exclude_energy**, so loads you exclude there stay excluded.)
- If you don't have a sensor that provides car charging energy then Predbat will use **input_number.predbat_car_charging_threshold** as the
[threshold to detect car charging](car-charging.md#filtering-car-charging-energy-from-house-load) - adjust as necessary for your EV charger.
- If you don't have an EV charger then turn **switch.predbat_car_charging_hold** off as Predbat will still use **input_number.predbat_car_charging_threshold** and assume any house load above this is EV charging.

## Why is my predicted charge % higher or lower than I might expect?

- Predbat is based on cost, so it will try to save you money. If you have the PV 10% option enabled it will also
take into account the worst-case scenario and how often it might happen, so if the forecast is a bit unreliable
it's better to charge more and not risk getting stung importing.
- Have you checked your energy rates for import and export are correct, maybe check the rates graph and confirm.
If you do something like have export>import then Predbat will try to export as much as possible.
- Have you tuned Solcast to match your output accurately?
- Have you tuned **predbat_best_soc_keep settings**?
- Do you have predicted car charging during the time period?
- You can also tune **predbat_load_scaling** and **predbat_pv_scaling** to adjust predictions up and down a bit

## Why didn't the slot get configured?

- Are you in read-only mode?

## My plan doesn't include any charging?

- Do you have the predbat_mode set to Control charge (or Control charge & discharge)?

## The charge limit keeps increasing/decreasing in the charge window or is unstable

- Check you don't have any other automations running that adjust GivTCP settings during this time. Some people had
a script that changes the reserve %, this will cause problems - please disable other automations and retry.

## I changed a config item but it made no difference?

- You might have to wait a few minutes until the next update cycle. Depending on the speed of the computer that Predbat is running on, it can take 1-5 minutes for Predbat to run through.
You can see the date/time that Predbat last completed a run at the start of the [Predbat HTML plan](predbat-plan-card.md).

## It's all running but I'm not getting very good results

- You might want to tune **input_number.predbat_best_soc_keep** to set a minimum target battery level, e.g. I use 2.0 (for 2kWh, which is just over 20% on a 9.5kWh battery).
If you set **input_number.predbat_best_soc_keep** too high then Predbat could need to charge the battery at unfavourable import rates, so try to set it to a fairly low value,
especially if you have a small battery. If you set it to zero then Predbat may not charge at all, so use 0.1 as a minimum.
- Have a read of the [energy rates configuration guide](energy-rates.md) as depending on your tariff different settings may be required
- Check your solar production is well calibrated (you can compare Solcast vs actually in the Home Assistant energy tab or on the GivEnergy portal)
- Make sure your inverter max AC rate has been set correctly
- If you have an EV that you charge then you will want some sort of car charging sensor or use the basic car charging hold feature or your load predictions may be unreliable - see
[Car charging](car-charging.md)
- Do you have a solar diverter? If so maybe you want to try using the [iBoost model settings](customisation.md#iboost).
- Perhaps set up the calibration chart and let it run for 24 hours to see how things line up
- If your export slots are too small compared to expected check your inverter_limit is set correctly (see below)

## In the power flow diagram my grid power is flowing in the wrong direction

To reverse the direction of your [grid power entity](apps-yaml-inverter.md#power-data) in the Predbat web console, you may need to set '**grid_power_invert** to true if your **grid_power** is positive when importing.

## In the power flow diagram the grid always shows 0W even though I'm clearly exporting (or importing)

**grid_power** must be a single signed sensor - negative while importing, positive while exporting (or the reverse, corrected with **grid_power_invert**). Some meter/CT-clamp integrations instead expose two separate sensors that are always zero or positive - one for import, one for export - rather than one signed sensor. If **grid_power** is pointed at one of these (e.g. the import-only sensor), it will correctly read 0 whenever you're exporting (and vice versa), because that sensor structurally cannot represent flow in the other direction - Predbat is displaying it faithfully, it just isn't the right sensor for this field.

If this is your situation, create a template sensor in Home Assistant that combines the two into one signed value (e.g. `export - import`, or `-import` when only importing) and point **grid_power** at that combined template instead of either sensor directly.

## Why does Predbat warn about periods of zero load with power data?

You may see a message such as `Warn: Found 1 periods of zero load with power data, filling using power integration`.

**You can normally leave the default settings alone.** This warning is expected if your **load_today** energy counter updates infrequently or in large steps.
For example, a counter that moves in 0.1 kWh steps can stay flat for 30 to 40 minutes at low load, even while **load_power** shows that the house is using electricity.
With **load_power_fill_enable** enabled (the default), Predbat automatically reconstructs the load history on each read.

If you have just set up a counter, its history can show a long stretch of `0.0` before it started recording.
Predbat can fill older days from its own recorded load history where available. As the counter builds up enough history for **days_previous**, the earlier stretch drops out of the prediction window.

If the counter stays flat while you are using electricity, check that **load_today** and **load_power** are updating in Home Assistant.
Predbat normally reports a stretch only once, even during a long outage, so a quiet log does not guarantee that a sensor has recovered.

The counter can be above zero when it stops changing. The threshold for a gap is **load_filter_threshold**, which defaults to **plan_interval_minutes** (normally 30 minutes).

Predbat estimates the size of the counter's steps from its history. When the counter starts moving again, Predbat compares the energy measured by **load_power** during the gap with that step size.

- For up to about two steps' worth of energy, Predbat spreads the next step back over the gap. The counter determines how much energy was used and the power readings show when it was used. This avoids counting the same energy twice.
- For a larger gap, Predbat allows for any energy the counter caught up with afterwards and uses **load_power** to estimate the shortfall. A power sensor that reads more than about twice the actual load can make readings look lost.

If the stretch continues to the present, Predbat uses **load_power** to estimate consumption since the last step.

Predictions, tariff comparisons and Load ML can all find these stretches. The warning counts newly reported stretches and lists up to five.
A coarse counter can produce several warnings a day as each new stretch starts.
The detail line labelled `Zero load period starting at` shows the **more recent end** of the stretch. Use its duration to look back through the history.

A warning can repeat after a restart or if a gap clears and returns.
For a meter that resets daily, rounding can also shift the apparent start by a minute between prediction and Load ML when they read different lengths of history.

If you still want fewer warnings, you can increase **load_filter_threshold** or set `load_power_fill_enable: false` in `apps.yaml`.
Both options change the reconstructed load history and may leave genuine gaps unfilled.
See [load filtering in apps.yaml](apps-yaml.md#load-filtering).

## I have a second solar array that Predbat doesn't manage as an inverter - how do I include its generation?

The [Power Data](apps-yaml-inverter.md#power-data) **pv_power**/**pv_today** lists take one entry per inverter Predbat is actually configured to manage (`num_inverters`) - you can't just add an extra line for a second array that has no corresponding managed inverter (e.g. a separate FIT-metered string, or a second hybrid system Predbat isn't controlling), Predbat will still only look for as many sensors as it has inverters defined.

Instead, create a template sensor in Home Assistant that adds the extra array's generation into the same total, and point your managed inverter's **pv_power**/**pv_today** entry at that combined sensor instead of the raw inverter sensor. For example, combining a managed inverter's PV power with a separate FIT array's:

```yaml
# Combined PV power sensor, updated every 5 minutes instead of the default of every sensor state change
- trigger:
    - platform: time_pattern
      minutes: "/5"
  sensor:
    - name: "Combined PV Power"
      unique_id: "combined_pv_power"
      unit_of_measurement: W
      device_class: power
      state_class: measurement
      state: >
        {{ (states('sensor.givtcp_xxx_pv_power') | float(0)
          + states('sensor.fit_array_pv_power') | float(0)) | round(0) }}
```

Use a `time_pattern` trigger template (rather than a plain templated sensor in the UI) so it updates on a fixed schedule instead of firing on every state change of either underlying sensor, which generates unnecessary extra state history. The same pattern works for **pv_today** (summing the two daily energy totals instead of instantaneous power).

## My plan is freeze charging or holding at 100% battery a lot

**Round trip losses**

Round trip losses for charging the battery and then using it for your home are:

**charge loss** x **inverter loss** x **inverter loss** x **discharge loss**

The default is therefore: $0.97 * 0.96 * 0.96 * 0.97 \approx 0.87$ (13%)

If you freeze charge or hold at 100% then you will be using the grid which is 13% cheaper than using the battery at the same import rate.
If you start increasing these losses to say 5% and 6% then you are getting to around 20% round trip losses.
This means charging the battery at 20p is the same cost as using the grid at 25p.

However, if you start setting **metric_self_sufficiency** then you are telling Predbat to try to import *less* when possible.
If your round trip losses are 20% then using the grid directly will import 20% less energy than charging your battery.
Therefore a 5p metric self-sufficiency will effectively add another 1p to this difference i.e. using the grid at 26p is now the same as charging the battery at 20p!

If you set **metric_battery_cycle** to say 2p then that would add another 4p to using the battery so now charging at 20p would equate to using the grid at 30p!

*Bottom line, be careful how you configure things.*

## My solar was clipped - why didn't Predbat make room in the battery?

If your array can produce more than your inverter can pass, or more than you may export, some solar is lost on bright days.
First check that Predbat knows your `inverter_limit` and `export_limit` (from `apps.yaml` or your integration), that Predbat has the unclipped Solcast forecast, and, if your export limit curtails your solar, that PV calibration is off.

Some clipping cannot be avoided by any plan. The rest is a trade-off: room made in the battery is only refilled by the clipped solar if the clipping is as large as forecast, and on a short winter day, or a day that
turns out duller than forecast, the shortfall is bought back from the grid. Raising `pv_metric90_weight` (*expert mode*) to make more room also changes the rest of the plan, including evening exports.

See [Systems that clip](customisation.md#systems-that-clip) for how Predbat estimates clipping, what helps (including using extra load such as car charging when it is the export limit that clips),
and the settings involved.

## When my battery is charging to 100% it fluctuates between 98% and 100%, and/or gives an error setting reserve

Some inverters e.g. GE AIO inverter won't allow the reserve to be set to 100, in which case set in apps.yaml

```yaml
  inverter_reserve_max : 98
```

And this should prevent the issue

## The plan doesn't charge or discharge when I expect it to

Predbat can only work on the information it's given, although it does run every 5 minutes to execute the plan, and updates and re-evaluates the plan every 10 minutes, adjusting if necessary.

The plan Predbat produces assumes that your average load and PV forecasts are accurate and Predbat will aim to give you the maximum return.

Make sure you have set up your [Solar forecast correctly](install.md#solar-forecast-install) with the number of panels, orientation, output, etc.

Projected daily load is determined from historical load information so make sure you have set [days_previous and days_previous_weight in apps.yaml](apps-yaml.md#basics)
to give appropriately representative load history to Predbat, and read the [longer explanation of how days_previous works](apps-yaml.md#understanding-how-days_previous-works).

You could adjust **input_number.predbat_load_scaling** to 1.2 so the plan will incorporate 20% more expected load if you want to be more pessimistic about historical load,
and **input_number.predbat_pv_scaling** to similarly adjust the PV forecast - these and other adjustment options are described in the [Scaling and Weight options](customisation.md#scaling-and-weight-options).

It is very important to correctly set Predbat's [Battery Loss Options](customisation.md#battery-loss-options)
and [Battery Margins](customisation.md#battery-margins-and-metrics-options) as these can have a huge and critical impact on the plan that Predbat generates.

Predbat's default configuration values are the recommended starting values for most users but there is no single right set of configuration values for every user of Predbat,
it depends on many factors and your personal preferences. Many users will need to customise and tweak their [Predbat configuration](customisation.md) to suit their needs.

The SoC level that Predbat aims to keep in the battery **input_number.predbat_best_soc_keep**
and the absolute minimum SoC level **input_number.predbat_best_soc_min** are the first things to check.
If these are set too high then Predbat will charge at unfavourable rates to maintain the battery SoC.
Conversely, if you find Predbat is letting the battery exhaust too early, set predbat_best_soc_keep to 1.0 so Predbat will aim to keep 1kWh available for unexpected load.

Predbat performs a lowest-cost battery optimisation so a key part of deciding whether to charge, discharge or feed the house from the battery are the loss rates
**input_number.predbat_battery_loss**, **input_number.predbat_battery_loss_discharge** and **input_number.predbat_inverter_loss**.
These are entered as decimal fractions, not whole percentages: typical values could be 0.04, 0.04, 0.04 (a 4% loss each) or 0.05, 0.05, 0.05 (5% each).
Don't enter 4 meaning 4%: Predbat reads that as a 400% loss and the plan will be badly wrong.
It is tempting to set these inverter loss figures lower to encourage Predbat to use the battery more,
but this should be resisted as experience from the GivEnergy community forum suggests total energy conversion losses are in the range of 10-20%.

Putting these losses into context and assuming you have an AC-coupled battery and have set all three losses to 0.04 (4%);
then for every kWh charged from the grid, you will only get 0.92kWh stored in the battery (4% charge + 4% inverter conversion loss)
and similarly when that 0.92kWh is discharged to the home you will only receive 0.85kWh (0.92 x 0.92).

These loss percentages also impact the Predbat plan. Consider an import rate of 20p/kWh; after conversion losses are considered,
each 1kWh of stored battery charge will in effect have cost 21.7p (20 / 0.92) to import.

Then for discharging, the same applies. Each kWh of stored battery charge (that costs 21.7p to charge) will in effect have cost 23.6p (21.7 / 0.92) to discharge.
Predbat makes cost optimisation decisions so unless the current import rate is more than 23.6p, it will be cheaper to let the home run off grid import rather than to discharge the battery.

If you turn [debug mode on for the Predbat plan](predbat-plan-card.md#debug-mode-for-predbat-plan) then you can see the
effective import and export rates after losses that Predbat calculates in the Predbat plan.

Predbat also uses **input_number.predbat_metric_battery_cycle** (*expert mode* setting) to apply a 'virtual cost' in currency minor unit (pence, cents, etc) per kWh for charging and discharging the battery.
The default value is 0 (feature disabled), but it can be set to a value such as 1p to recognise the 'cost of using the battery'.

So if the metric battery cycle is set to 1p, and continuing the example above, each kWh of battery charge will be costed at 22.7p (21.7p + 1p battery metric to charge),
and the battery will not be discharged to support the home unless the current import rate is more than 25.6p (23.6p + 1p cost of charging + 1p cost to discharge).

**input_number.predbat_metric_min_improvement** and **input_number.predbat_metric_min_improvement_export** (both *expert mode* settings) also affect Predbat's cost optimisation decisions
as to [whether it is cost beneficial to charge or discharge the battery](customisation.md#battery-margins-and-metrics-options)
so could be tweaked if you feel Predbat is charging or discharging with marginal benefits. The defaults (0p and 0.1p respectively) should however give good results for most users.

Finally, it could be worth considering adding [import or export rate increments](energy-rates.md#manually-over-riding-energy-rates) to `apps.yaml` if you want to direct Predbat
to avoid or encourage charging or discharging in certain time periods - e.g. avoiding exporting in the time period saving sessions normally fall in,
or to encourage discharging just before import rates fall overnight.

## Predbat is causing 'exceed maximum size' warning messages in the Home Assistant Core log

You may see warning messages in the Home Assistant Core log about the size of a number of Predbat entities, the message will be "State attributes for predbat.*XXXX* exceed maximum size of 16384 bytes".

This is just a warning from the Home Assistant recorder, but note that Predbat entity attributes are stored in the recorder database and can take up a significant amount of space.
The history of most of Predbat's entities isn't needed so to limit the size of the recorder database the following filters can be added to `configuration.yaml`, and note that you will need to add the entity ids for the compare tariffs configured in `apps.yaml`.

Pay attention to the [order in which inclusion and exclusion rules are applied](https://www.home-assistant.io/integrations/recorder/#configure-filter) if you have existing filters:

```yaml
recorder:
  exclude:
    domains:
      - predbat
      - predheat
    entity_globs:
      # Exclude Octopus Integration Octoplus, Octopus rate and Predbat Kraken sensors, Predbat only needs the current record
      - sensor.octopus_energy_*_octoplus_points
      - sensor.octopus_energy_*_next_rate
      - sensor.octopus_energy_*_previous_rate
      - sensor.predbat_octopus_*
      - sensor.predbat_kraken_*
      - binary_sensor.predbat_kraken_*
    entities:
      - sensor.predbat_load_ml_forecast
      - sensor.predbat_pv_d2
      - sensor.predbat_pv_d3
      - sensor.predbat_pv_forecast_raw
      - sensor.predbat_pv_tomorrow
      - sensor.predbat_temperature
  include:
    entities:
      # The history of these entities is used by Predbat & Predheat
      - predbat.battery_power
      - predbat.car_charging_power
      - predbat.carbon_now
      - predbat.carbon_today
      - predbat.cost_today
      - predbat.cost_today_car
      - predbat.cost_today_import
      - predbat.cost_yesterday
      - predbat.cost_yesterday_car
      - predbat.grid_power
      - predbat.inverter_register_writes
      - predbat.load_power
      - predbat.load_energy_actual
      - predbat.load_energy_predicted
      - predbat.load_energy_adjusted
      - predbat.load_energy_h0
      - predbat.load_inday_adjustment
      - predbat.ppkwh_today
      - predbat.ppkwh_hour
      - predbat.pv_energy_h0
      - predbat.pv_power
      - predbat.rates
      - predbat.rates_export
      - predbat.soc_kw_best
      - predbat.soc_kw_h0
      - predbat.savings_yesterday_predbat
      - predbat.savings_yesterday_pvbat
      - predbat.status
      - predbat.savings_total_predbat
      - predbat.savings_total_pvbat
      - predbat.savings_total_actual
      - predbat.savings_total_soc
      - predbat.cost_total_car
      - predbat.carbon_total
      - predbat.control_conflicts
      - predbat.control_failures
      - predbat.control_failures_total
      - predheat.external_temperature
      - predheat.heating_energy
      - predheat.internal_temperature
      - predheat.target_temperature
      - sensor.predbat_load_ml_stats
      # The history of these entities is used by Predbat's Compare tab (list the actual entity IDs from Developer Tools > States, filter "predbat.compare_tariff")
      - predbat.compare_tariff_current
      - predbat.compare_tariff_<name1>
      - predbat.compare_tariff_<name2>
```

Things to be careful of if you adapt the example above:

- Don't drop entries from the `include` list without checking what reads them. Predbat needs the recorded history of
every entity listed there and quietly loses a feature for each one it can no longer read - `predbat.cost_today`, for
instance, is what the Plan tab's *History* and *Yesterday Without Predbat* views are built from, and the Power chart's actual lines are
read from `predbat.battery_power`, `predbat.pv_power`, `predbat.grid_power` and `predbat.load_power`. Likewise the `predbat.compare_tariff_<name>`
sensors are what the [Compare tab](compare.md) builds its day-by-day history from; without them it only ever shows the latest run.
- Don't add further Predbat sensors to the `exclude` list for the same reason. `sensor.predbat_pv_forecast_h0`,
`sensor.predbat_pv_forecast_h0_uncalibrated` and `sensor.predbat_pv_today` are deliberately left out of it because PV
calibration, the PV chart and the PV accuracy chart compare against their history. An entity named under `include` is
always recorded, whether it is excluded by *domain* (here `predbat`), by `entity_globs` or by name in `exclude.entities`,
which is how the `predbat.*` entities above are kept
- If you exclude Predbat's `sensor.` entities as well, for example with an `entity_globs` entry of `sensor.predbat_*` (not in the example above),
add the battery charge and discharge rate sensors that `charge_rate` and `discharge_rate` point to under `include: entities:`.
On many inverter types these are Predbat's own sensors, such as `sensor.predbat_sk_0_charge_rate` and `sensor.predbat_sk_0_discharge_rate`
(in Developer Tools / States, filter on `sensor.predbat_` and `_rate`), and the [battery rate grids](apps-yaml-advanced.md#battery-rate-grids) are learned
from their history. Without it Predbat logs "Cannot find battery charge rate grid (missing history)" every hour and plans with your `apps.yaml` or default curves
- Do not be tempted to use a `domains` or an `entity_globs` configuration on the `include` list as this will flip the whole config into allowlist mode.
  All sensors that are not explicitly listed in the recorder configuration (e.g. inverter data) then won't match any include rule, so they're excluded, along with nearly everything else.

When the serialized attributes payload for a Predbat entity state exceeds 16384 bytes, the recorder will not store any attributes for that state (only the state value itself is stored). States whose serialized attributes payload is below this limit are stored normally.
You can suppress these warnings by adding the following to your `configuration.yaml` file:

```yaml
# Filter out 'message too large' warnings from Predbat entities
logger:
  default: warning
  filters:
    homeassistant.components.recorder.db_schema:
      - "State attributes for predbat.cost_yesterday exceed maximum size of 16384 bytes. This can cause database performance issues; Attributes will not be stored"
      - "State attributes for predbat.savings_yesterday_predbat exceed maximum size of 16384 bytes. This can cause database performance issues; Attributes will not be stored"
      - "State attributes for predbat.soc_kw_best exceed maximum size of 16384 bytes. This can cause database performance issues; Attributes will not be stored"
```

## Error - metric_octopus_import not set correctly in apps.yaml, or no energy rates can be read

If you get this error in the Predbat log file it is telling you that Predbat can't find your energy rates from your `apps.yaml` [Energy rate configuration](energy-rates.md).

Check your `apps.yaml` configuration and that the entities you have specified as energy rates have got data in them ('Settings' / 'Developer Tools' / 'States', filtering on the entity name).

If you are using the Octopus integration to provide your rates to Predbat then there are some specific requirements Predbat has:

- Check that the Octopus integration is working and that **event.octopus_energy_electricity_METER_NUMBER_current_day_rates**
and **sensor.octopus_electricity_energy_METER_NUMBER_current_rate** are both populated by the integration.
- Ensure that you have followed the [Octopus Integration Installation instructions](energy-rates.md#octopus-energy-home-assistant-integration), including enabling the Octopus Integration events.
- If you have been using an older version of the Octopus integration and have upgraded to version 9 or above, then you may find that your energy sensors are named **sensor.electricity_METER_NUMBER_current_rate**
(i.e. no 'octopus_energy_' prefix) but the 'event' entities have the 'octopus_energy' prefix.<BR>
If the 'event' and 'sensor' entities are not consistently named then Predbat will not be able to find the event entities if the sensor names don't match what's expected.<BR>
To fix this, uninstall the Octopus integration, reboot Home Assistant,
delete all the old Octopus sensors, and [re-install the Octopus Integration](energy-rates.md#octopus-energy-home-assistant-integration).

## Warn: No solar data has been configured

If you get this warning message in the Predbat log file or you see that the 'PV kWh' column in the [Predbat plan card](predbat-plan-card.md) is completely blank:

- Ensure that you have [installed and configured a Solar Forecast correctly](install.md#solar-forecast-install)
- Check the Solcast integration in Home Assistant is configured and enabled (go to Settings / Integrations / Solcast)
- Check that there are no errors relating to Solcast in the Home Assistant log (go to Settings / System / Logs and view the 'Home Assistant Core' log).
If you see an error 429 message in the log then this is as a result of  Solcast's rate limiting for Hobbyist accounts.
The only fix is to wait for the next scheduled Solcast update and hope Solcast isn't as busy then.
- Verify the solar forecast has been populated in Home Assistant by going to 'Settings' / 'Developer Tools' / 'States', filtering on 'solcast',
and check that you can see the half-hourly solar forecasts in the Solcast entities
- If you can see the Solcast entities but there are no forecast PV figures, try running the 'Solcast update' automation you created, and check again the Solcast entities
- If the Solcast entities are still not populated, try reloading the Solcast integration (go to System / Devices & Services / Integrations tab, click on 'Solcast PV Forecast',
click the three vertical dots beside 'Configure' and choose 'Reload' from the dropdown menu)
- Check **sensor.solcast_pv_api_limit** (it's normally 10 for new Solcast accounts) meaning you can call the Solcast API 10 times a day
(but if you have two solar arrays, e.g. East/West) then retrieving the forecast will count as two API calls.<BR>
Compare this to **sensor.solcast_pv_api_used** to see how many Solcast API calls you have made today
(alternatively, you can confirm how many API calls you have made today by logging into your Solcast account).<BR>
If you've run out of API calls you will have to wait until midnight GMT for the API count to reset.
It's recommended that you don't include the Solcast forecast within your GivEnergy portal to avoid running out of API calls.
- Check the [Solcast server API status](https://status.solcast.com/) is OK

## Warn: Cannot find battery charge rate grid

If you get one of these messages in the logfile then Predbat is trying to learn the battery charge (or discharge) [rate grid](apps-yaml-advanced.md#battery-rate-grids) but does not have access to the required history information in Home Assistant:

- "Warn: Inverter 0 Cannot find battery charge rate grid (settings missing), soc_kw, charge_rate not set in apps.yaml" - the settings listed are not configured in `apps.yaml`
- "Warn: Inverter 0 Cannot find battery charge rate grid (missing history), no history found for battery_power (sensor.givtcp_xxxx_battery_power) - check the entity name in apps.yaml and that Home Assistant is recording its history" - the settings are configured,
but the entities listed in brackets returned no history. It is followed by a "Sensor history record counts" line giving the number of history records found for each setting

**Note:** In Read Only mode Predbat does not charge or export, so no new evidence for the rate grids is gathered; the `apps.yaml` curves (or what was learned earlier) are used meanwhile.

[The battery rate grids](apps-yaml-advanced.md#battery-rate-grids) are described in the `apps.yaml` document.

One cause of the "settings missing" message appearing in the logfile is that you are controlling a GivEnergy inverter through GivTCP's REST API
with `givtcp_automatic: false` but have not set the following entities in `apps.yaml` that Predbat needs to obtain history from to create the battery charge curve
(with `givtcp_automatic` on, the default, Predbat sets them itself):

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

The "missing history" message means one or more of the entities that Predbat is trying to use to create the charge curve does not have any history - check the entity named in the message exists in Home Assistant and is not excluded from the recorder.
Even with history present, you should check the history on the entities Predbat highlights that it is using, and that the charging/discharging goes to full/empty as described in the battery curve documentation.
If the charging/discharging is not at near full rate, or doesn't go to near full/empty then Predbat will be unable to create the curves.

## WARN: Inverter is in calibration mode

If you see the message "WARN: Inverter is in calibration mode, Predbat will not function correctly and will be disabled" in the logfile,
then Predbat has identified that your inverter is currently calibrating your battery. Predbat's status will also be set to 'Calibration'.

Predbat will set the inverter charge and discharge rates to maximum (if they are not already), SoC target to 100% and battery reserve to minimum (usually 4%), and will not execute the plan, nor enable battery charge or discharge.

If you wish to take manual control of the inverter whilst the calibration is running, such as to vary battery charge or discharge rates to better fit the calibration into cheap energy rate periods, simply set Predbat to [read-only mode](customisation.md#predbat-mode) and you will be able to use the normal inverter controls without interference from Predbat.

Once the inverter finishes calibrating the battery, Predbat will resume normal operations.<BR>Remember to turn read-only mode off if you had turned it on whilst the calibration was running.

## Inverter time is xxx, Predbat computer time is xxx, this is xxx minutes skewed, Predbat may not function correctly

If the **predbat.status** gives a warning error about the inverter time:

![IMAGE](images/Inverter-time-warning.png)

Then it indicates that there is a mismatch between the clock that Predbat is using and the inverter time clock, and clearly with a clock mismatch,
charging and discharging your battery at specific times may not work as expected.

There are several potential causes of this problem:

- Check that the inverter time is correctly set, especially that it is set to GMT (even if it's summertime).
In the GivEnergy portal, go to My Inverters / Remote Control (cog symbol) / click SEND next to 'Set Date and Time'
- Check that the [timezone in apps.yaml](apps-yaml.md#basics) is correctly set for your location (e.g. Europe/London)
- Finally, check how often your inverter integration is polling your inverter for new data. For [GivTCP the Self Run Loop Timer](apps-yaml-inverter.md#rest-interface-inverter-control)
is recommended to be set to a value of between 20 and 60 seconds.

If you have checked the above and keep getting “time is skewed” warnings then it means Home Assistant/Predbat isn’t getting the same time from the inverter as it is expecting.
Either GivTCP has lost communications with the inverter or the inverter has stopped talking to the world.

If you look at the Logbook in Home Assistant you should see a steady stream of entities changing in HA.
In particular, you will see the GivTCP inverter time entity changing every polling period, e.g. every 20 seconds.

Possible fixes:

- restart the GivTCP app
- restart Home Assistant (although usually restarting GivTCP is enough)
- power the inverter off, turn off the panels and battery first, then the inverter, then follow the reverse sequence to power the inverter back on again.
This forces the inverter to reconnect to your wifi
- do a ‘reset to defaults’ in the portal

If you keep getting the warning message, even sporadically, then this points to an underlying issue in your home network between Home Assistant and the inverter.
You may need to add a Wi-Fi repeater or ideally a fixed Ethernet connection to your inverter to improve signal strength if this keeps happening.

There is a [Home Assistant automation that will alert you if GivTCP stops sending data to predbat](output-data.md#automated-monitoring-that-predbat-and-givtcp-are-running-ok).

## I have another problem not listed above

If you are still having trouble feel free to raise a [GitHub ticket](https://github.com/springfall2008/batpred/issues) for support
