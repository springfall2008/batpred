# Customisation

This document describes the Predbat configuration items in Home Assistant that you can modify to customise Predbat to fit your needs.

All of these settings are entities that can be configured directly in Home Assistant (unlike the '[apps.yaml](apps-yaml.md)' configuration items that have to be edited with a file editor).

Note the default values of the settings inside Home Assistant are set inside Predbat, but the default can be overridden by setting its value in `apps.yaml` prior to starting Predbat for the first time.

See [Displaying output data](output-data.md)
for information on how to view and edit these entities within
Home Assistant.

## Saving and restoring Predbat settings

The selector **select.predbat_saverestore** can be used to save your current Predbat settings to a YAML file (kept in the directory `/config/predbat_save/`) and to
restore the settings from one of these files.

Selecting the selector option **save current** will cause the settings to be saved to a date/time-stamped file.
You can rename this file yourself in the Home Assistant filesystem to give it a more human-readable name or delete it if you no longer want to keep it.
This is normally best done in an SSH window or via a Samba mount.

Selecting the option **restore default** will put all your settings back to the Predbat defaults.
Before the restore, the current Predbat settings will be saved to the file **previous.yaml** - should you have made a mistake you can restore them quickly again.

Selecting any of the .yaml files you have created will restore your settings from this file.

![image](https://github.com/springfall2008/batpred/assets/48591903/209442c1-bd4d-4812-84e2-c5a81794bd1d)

## Predbat mode

The mode that Predbat operates in will change the operation, this can be configured with **select.predbat_mode** drop-down menu as follows:

- Monitor
- Control SoC only
- Control charge
- Control charge & discharge

If the **switch.predbat_set_read_only** is set to On then this prevents Predbat from making modifications to the inverter settings (regardless of the configuration).
Predbat will continue making and updating its prediction plan every 10 minutes (by default), but no inverter changes will be made.
This is useful if you want to override what Predbat is planning to do (e.g. your own automation), or whilst you are learning how Predbat works before turning it on 'in anger'.

**Note:** _Changing the Predbat mode or the read-only switch will cause Predbat to reset the inverter settings to default, this will disable both charge and discharge, reset charge and discharge rates to full power and reset the reserve to the default setting. This reset write happens even when you are turning read-only **on** - it's a deliberate one-off action to hand control back to the inverter's own native scheduling, not a violation of read-only mode. Depending on your inverter, actually reverting to native behaviour after this write can take some time, not necessarily immediately. If you've set inverter values manually (e.g. directly via your inverter's own app) that you want left alone, be aware this reset will overwrite them the moment you enable read-only._

![image](https://github.com/springfall2008/batpred/assets/48591903/43faa962-6b8a-495a-88f8-f762aa1d55b8)

### Predbat Monitor mode

In **Monitor** mode Predbat will not control or Plan any charging or discharging, inverter balancing will take place if enabled,
and the plan will show just what is expected based on the current inverter configuration alone.
When balancing holds an inverter's charge or discharge rate at zero in Monitor mode, Predbat does not set the rate back when the hold ends, because in this mode it has no rate of its own to restore, so the rate stays at zero until something else changes it.
If something else controls your inverters, such as your own automations, turn on **switch.predbat_set_read_only** instead, which stops balancing as well.

### Predbat Control SoC only mode

In **Control SoC only** mode Predbat will adjust the target charge percentage (SoC target) according to the Best plan, but the charge
window will not be modified.

This mode can be useful if you just have one fixed charge slot per day and you only want Predbat to control the percentage the battery is charged based on solar generation
and predicted house load.

_CAUTION: You must manually set any charging required on the inverter and if the charge window is disabled then no charging will take place._

While the inverter's own charge window is running with a target above the reserve, Predbat shows the status as Charging (Hold charging once the target is reached) and treats it as a charge in progress:
it keeps the target steady rather than changing it for a marginal gain, it does not reset the target to 100% (**switch.predbat_inverter_soc_reset**),
and it does not freeze export in Demand mode (**switch.predbat_set_freeze_export_during_demand**), which would pause the charge.

### Predbat Control charge mode

In **Control charge** mode Predbat will set the charge times and charge percentages according to the Best plan, charging can be enabled and disabled by Predbat.
Predbat will set the inverter into Eco mode when required to enable the battery to support house load, but it will not plan any forced discharging of the battery for export purposes.

This mode can be useful if you don't have an export rate, you have a 'no export' limitation from your electricity supplier, or if you want to preserve the battery for home demand.

### Predbat Control charge & discharge mode

In **Control charge & discharge** mode Predbat will set both charge and force export (discharge) times and control charge and force export percentages.

If you have set the **switch.predbat_set_export_freeze_only** set to On then forced export won't occur but Predbat can force the export of solar power to the grid when desired.

Similarly, if you have **switch.predbat_set_charge_freeze_only** set to On then the battery won't be charged from the grid, but Predbat can still freeze charge to hold the current battery level.

## Expert mode

Predbat has a toggle switch called **switch.predbat_expert_mode** which is set to Off by default for new installs (On by default for upgraded installs).
A lot of Predbat's more advanced configuration options will not be available unless expert mode is turned On.
It's recommended for new users to start without expert mode and then maybe turn it on later once you become more confident with the tool.

## Performance tweaks mode

Predbat has a second toggle switch called **switch.predbat_performance_tweaks** which is also Off by default.

Behind it sit the options that trade planning time for plan quality. They are all turned **On** by default, so out of the box Predbat
produces the best plan it can - you only need this toggle if your machine struggles to keep up. Turning it On reveals the switches so
you can turn individual features Off and buy back CPU time.

While the toggle is Off each hidden option runs at its default, so there is nothing to configure and nothing to go wrong. Note that a
hidden option is pinned to its default and cannot be overridden from `apps.yaml` - turn this toggle On if you need to hold one of them Off.

Currently behind this toggle:

- **switch.predbat_calculate_second_pass** - the full second-pass optimisation
- **switch.predbat_calculate_pv90_plan** - the optimistic (PV90%) scenario

## Performance related

Predbat controls the inverter every 5 minutes it runs, and by default, updates and recalculates the plan every 10 minutes.
This can however use a lot of CPU power especially on more complex tariffs like Agile when run on lower power machines such as Raspberry PIs and some thin clients.

You can tweak **input_number.predbat_calculate_plan_every** (_expert mode_) (default 10 minutes) to reduce the frequency of replanning while keeping the inverter control in the fixed 5-minute slots.
E.g. a value of 10 or 15 minutes should also give good results.

If you have performance problems, turn On **switch.predbat_performance_tweaks** to reveal the two switches that cost the most planning time. Both are On by
default because both improve the plan; turn them Off to buy the time back:

- **switch.predbat_calculate_pv90_plan** - simulating the third (optimistic) scenario is the larger of the two costs
- **switch.predbat_calculate_second_pass** - re-optimises every window in the plan rather than just the near-term ones

As a rough guide, on a 20-scenario benchmark of one-day plans, turning both Off returns planning time to about three quarters of what it takes with them On.
The second pass in particular gets more expensive the longer your plan is, so on a two-day horizon it costs proportionally more than that.

You can turn on **switch.predbat_combine_charge_slots** and **switch.predbat_combine_export_slots** (_expert mode_) to speed up planning.
Note: Combining export slots may prevent optimal forced export. Combining charge slots is usually fine for tariffs with longer periods of fixed rates but can limit the planning ability in some cases.

The number of CPU threads you use can change your performance, you can set **threads** in `apps.yaml` to 0 to disable threading if you don't have multiple CPUs available,
or set it to 'auto' (the default) to use one thread per CPU. It is recommended you don't set this to an odd number of threads.

Predbat has a compiled C++ prediction kernel that can give a significant speedup to planning with identical results.
It is On by default but if it fails to load on your architecture you may want to look at why.

See [prediction_kernel_enable](apps-yaml.md#prediction_kernel_enable) for details.

## Battery loss options

**input_number.predbat_battery_loss** is an assumed percentage figure for energy lost when charging the battery, the default 0.03 is 3%.

**input_number.predbat_battery_loss_discharge** is an assumed percentage figure for energy lost whilst discharging the battery, the default 0.03 is 3%.

**input_number.predbat_inverter_loss** is an assumed percentage figure for  energy lost during the conversion within the inverter from DC to AC or AC to DC, the default 0.04 is 4%.

_TIP:_ Make sure you set the losses correctly, they are decimal percentages, so don't set them to '4' thinking it'll be 4%, Predbat will take this as being 400% and your plan will be very strange!

**switch.predbat_inverter_hybrid** Set to On (the default) if you have a hybrid inverter so no inverter losses will be applied for DC charging from Solar generation.
You should set it to Off if you have an AC-coupled battery and inverter losses will be applied when the battery is charging from solar.
With an inverter component's automatic configuration on (for example `ge_cloud_automatic`, `givtcp_automatic`, `solis_automatic` or `alphaess_automatic`), Predbat's discovery may set this switch for you from what the inverter reports - see [The hybrid setting](discovery-catalogue.md#the-hybrid-setting).
With an automatic inverter component - which includes GivTCP REST, on by default - discovery sets the switch and a value set by hand is put back on the next changed report and after every restart; set [`inverter_hybrid_override`](apps-yaml-inverter.md#inverter_hybrid_override) to manage the switch yourself.
NB: This switch only applies when Predbat is modelling solar charging.
All grid charging (regardless of inverter type) has to undergo an AC to DC conversion so the inverter_loss % will be included in Predbat's model when charging from the grid.

**input_number.predbat_metric_battery_cycle** (_expert mode_) This sets a 'virtual cost' in currency minor unit (pence, cents, etc) per kWh on using your battery for charging and discharging.
Higher numbers will reduce battery cycles at the expense of using higher energy costs.<BR>
In theory, if you have a 9.5kWh battery and think it will last say 6000 complete cycles and it cost you £4000, then each full charge and discharge cycle is 19kWh
and so the cost per complete cycle is £4000 / 19 / 6000 = 3.5p.

Taking this full cycle example, if you set predbat_metric_battery_cycle to 3.5 then Predbat will apply the "virtual cost" of 3.5p
to every kWh of charge and discharge of the battery.
This cost will be included in Predbat's cost optimisation plan when it decides whether to charge, discharge the battery or let the house run on grid import.<BR>
_NB: For clarity and to re-emphasise, the "virtual cost" will be applied to BOTH the cost calculation for charging AND for discharging the battery._

If you configure this number higher then more expensive plans will be selected which avoids charging and discharging your battery as much.

Note that the cycle cost will not be included in the cost predictions that Predbat produces such as the Predbat HTML plan or Apex charts,
it's just a cost taken into account by Predbat at the planning stage when the plan is calculated.<BR>
_NB: Setting this to a non-zero value will increase your daily cost, but will reduce your home battery usage._

Figures of around 0p-2p are recommended, the default is 0p per kWh.

**input_number.predbat_metric_battery_value_scaling** (_expert mode_) A percentage value that can be used to scale the value of the energy in the battery at the end of the plan.
The battery value is accounted for in the optimisations at the lowest future import rate including charging and inverter losses.
A value of 1.0 (the default) means no change to this, while lower than 1.0 means to value future battery levels less,
greater than 1.0 will value it more (and hence hold more charge at the end of the plan).<BR>
_NB: Take care reducing this below 1.0 if your export rate is close to your cheapest import rate._ Predbat only holds charge rather than exporting it while
the stored energy is worth more than exporting it would earn. That margin is narrow on a flat export tariff - for example a 10.54p cheapest import against a
12p export leaves only about 1%, so any value below roughly 0.99 makes Predbat export the battery whenever it can, even though the round trip actually loses
money. If you see exports you cannot explain, check this setting is at its default before looking elsewhere (see issue #4840).

**input_number.predbat_metric_battery_value_export_scaling** (_expert mode_) Discounts that end-of-plan battery value when you would not be able to sell
the surplus for what it cost to buy. Valuing the battery at the lowest future import rate assumes the energy can always be redeployed, which holds while
surplus can be exported at a good price - but if your export rate is below your cheapest import rate, anything the house cannot use is only partly
recovered, so the stored energy is worth less than it cost.<BR>
Predbat scales the value by how much of the cheapest import price your export would actually recover: full value when your export rate matches or beats it,
falling to this setting when export is worth nothing. The default is 0.8, so a system that cannot export at all values leftover battery at 80% of the
replacement price, while a system exporting at 80% of its cheapest import rate takes only a 4% reduction.<BR>
Set it to 1.0 to switch this off entirely and value leftover battery at full replacement cost regardless of your export rate.
The effect is to make Predbat less willing to buy energy purely to carry it forward, which matters most on tariffs with no export payment at all,
where energy bought cheaply and then spilled to the grid is a complete loss.<BR>
The export rate used here is your tariff's own rate looking forward from the end of the plan, not the highest price on offer anywhere in the forecast.
A saving session paying well above your tariff does not count towards it - a one-off event says nothing about whether your surplus can be sold in general,
and letting it count would switch the discount off for a whole plan on a system that in fact cannot export at all.

**input_number.predbat_metric_self_sufficiency** (_expert mode_) A price in currency minor unit (pence, cents, etc) per kWh used to skew the calculations towards self-sufficiency. Defaults to 0.0p/kWh.
Effectively saying to Predbat to account for imports at a higher price than reality in the calculation and thus selecting plans with less import.
If you want to be as self-sufficient as possible then set this to the difference between your lowest import rate and the highest export rate to take exports that require additional import appear unprofitable.
This setting will not impact the real calculated costs and is only used for plan selection. Values of 5-10p may be worth trying if you prefer to avoid importing even if it saves you money.

## Scaling and weight options

### Expected, pessimistic and optimistic scenarios

Predbat doesn't plan against a single forecast. It simulates three futures and scores each candidate plan on a weighted blend of them:

| Scenario | Solar forecast | Household load | Weight |
|---|---|---|---|
| **Expected** (central) | the median (PV50) forecast | `load_scaling` | whatever the other two leave |
| **Pessimistic** | the 10% (PV10) forecast | `load_scaling10` | `pv_metric10_weight` (default 0.15) |
| **Optimistic** | the 90% (PV90) forecast | `load_scaling90` | `pv_metric90_weight` (default 0.15) |

The pessimistic scenario also charges the battery more slowly (`charge_scaling10`). The setting names keep the `10` and `90` they were introduced with,
after the solar percentiles, but each scenario covers load as well as solar: the pessimistic one is a cloudier day with a busier house, the optimistic one
a sunnier day with a quieter house. **After dark the solar forecasts are all zero, so the optimistic scenario differs from the expected one only in its load** -
overnight it simply means "the house uses less". The pessimistic scenario keeps two further differences after dark: it still charges more slowly, and its
forced exports are assumed to stop where the expected plan's exports end, rather than at the export target being tried.

The three load scalings are each applied to your historical load directly; they do not multiply each other. So if you raise `load_scaling` above its default,
consider raising `load_scaling90` (and `load_scaling10`) with it, to keep the gap between the scenarios about what the defaults give. With the defaults the
optimistic load is about 86% of the expected one (0.9 against 1.05). With `load_scaling` at 1.2 the same ratio means a `load_scaling90` of about 1.03, whereas
leaving it at 0.9, or the 0.7 it used to default to, makes the optimistic evening far quieter than the expected one. At 15% weight that can be enough to make
an evening export deeper or longer than the expected case alone justifies, with the extra imported back at the peak rate in the expected case (issues #5566, #5943).

### Scaling options

**switch.predbat_metric_dynamic_load_adjust** (default False) is a toggle that when enabled allows Predbat to take into account your energy consumption within the last 5 minutes.
If the load is above what your battery can deliver the plan is updated to predict this load will continue during the current slot, thus preventing forced export in the plan.
If the load remains high for two checks in a row, this prediction is extended into the following slot too, so the plan stays up to date across the slot boundary.
When **load_power** is set in apps.yaml, a high reading is only acted on if the live load power confirms it (at least 90% of the battery rate). Load energy sensors that only move in whole kWh, such as Solis, otherwise make each step look like a 12kW spike; the cost is that a genuine high load your load power sensor under-reads is ignored too. If the load power sensor has no reading, the energy sensor is used on its own as before.

Checking Octopus Intelligent slots against whether the car is actually charging is a separate switch, **switch.predbat_octopus_intelligent_dynamic** - see [Checking Intelligent dispatches against the car](car-charging.md#checking-intelligent-dispatches-against-the-car).<BR>
Whether or not this switch is On, if **car_charging_now** reports your car charging but no charging slot covers the current time, Predbat predicts the car's load at **input_number.predbat_car_charging_rate** until the end of the current slot, with the battery held for the car (unless **switch.predbat_car_charging_from_battery** is On) and no export planned over it. With the switch On, that load is also taken out of the recent-load reading above, so it is not counted twice.<BR>
This is used only for the plan; it is never added as a car charging slot, so it does not turn on **binary_sensor.predbat_car_charging_slot**.

**input_number.predbat_battery_rate_max_scaling** is a percentage factor to adjust your maximum charge rate from that reported by the inverter.
For example, a value of 0.95 would be 95% and indicate charging at 5% slower than reported.
For GivEnergy inverters the charge rate reports the max AC rate and thus needs to be reduced by inverter losses.
The [charge rate grid](apps-yaml-advanced.md#battery-rate-grids) divides this scaling out of what it learns, so changing it does not invalidate the learned grid.
The default is 1.0, i.e. no scaling.

**input_number.predbat_battery_rate_max_scaling_discharge** is a percentage factor to adjust your maximum discharge rate from that reported by the inverter.
The [discharge rate grid](apps-yaml-advanced.md#battery-rate-grids) divides this scaling out of what it learns.
The default is 1.05, i.e. battery discharges at 5% more power than the inverter reports.

**input_number.predbat_charge_scaling10** (_expert mode_) is a percentage factor applied to the battery charge rate specifically for the pessimistic (PV10%) scenario.
This allows the pessimistic prediction to model a slower battery charge rate to account for worst-case conditions (e.g. cold weather, battery degradation).
For example, a value of 0.8 (the default) means the pessimistic scenario assumes the battery will only charge at 80% of its normal rate.
This setting only affects the pessimistic scenario calculations and does not change the actual charge rate commands sent to your inverter.
Use a lower value to be more pessimistic about charging capability in the worst-case scenario. The valid range is 0.1 to 1.0.

**switch.predbat_battery_capacity_nominal** - When set to On, Predbat uses the reported battery size from the GivTCP 'Battery Nominal Capacity' field rather than from the normal GivTCP reported 'Battery Capacity kWh' size.
If your battery size is reported wrongly maybe try turning this on and see if it helps. Defaults to Off.

**input_number.predbat_load_scaling** is a percentage Scaling factor applied to the historical load, increase this if you want to be more pessimistic on future consumption.
Use 1.0 to use exactly the previous load data. A value of 1.1 for example would add 10% to the historical load. The default value is 1.05 to add 5% scaling.
The output data entity predbat.load_energy_h0 is not scaled; it reports today's load as measured.

**input_number.predbat_load_scaling10** is a percentage Scaling factor applied to historical load only for the pessimistic (PV10%) scenario.
Like `load_scaling90` below it is applied to the historical load directly, in place of `load_scaling` rather than on top of it.
This can be used to make the pessimistic scenario take into account extra load usage while leaving the expected scenario unchanged.
The default is 1.1, meaning the pessimistic scenario uses 110% of your historical load. This will only have an impact if the PV 10% weighting is non-zero.

**input_number.predbat_load_scaling90** (_expert mode_) is a percentage Scaling factor applied to historical load only for the optimistic (PV90%) scenario, exactly
like `load_scaling10` above but discounting the load instead of adding to it. It is an absolute multiplier of the historical load - it does not compose with
`load_scaling`. The default is 0.9, meaning the optimistic scenario uses 90% of your raw historical load regardless of what `load_scaling` itself is set to.
Overnight there is no solar, so the optimistic scenario differs from the expected one only in this lower load (see
[Expected, pessimistic and optimistic scenarios](#expected-pessimistic-and-optimistic-scenarios) for keeping it in step with `load_scaling`). A deeper discount (the default used to be 0.7)
made the plan sell the battery too early in the evening and then buy back at the peak rate before the off-peak period started (issue #5566).
Predbat stores this setting's value whenever expert mode is on and keeps a stored value over a new default, so an install that has had expert mode on
at any time before this change stays at 0.7 until you set it to 0.9 yourself.
This will only have an impact if the PV 90% weighting is non-zero (see `pv_metric90_weight` and `switch.predbat_calculate_pv90_plan` below).<BR>
Because the three load scalings are independent, some combinations would otherwise invert a scenario - a `load_scaling` set below `load_scaling90` would give
the PV90% case _more_ load than the central case, making it a second downside case rather than the intended upside one. To prevent that, Predbat clamps the
three values when it reads them, so that `load_scaling90` <= `load_scaling` <= `load_scaling10` always holds. The PV90% case can therefore never end up with
more load than the central case, and the PV10% case can never end up with less. If a clamp changes one of your configured values Predbat logs which value it
adjusted and to what; at the default settings nothing is clamped.

**input_number.predbat_load_scaling_saving** is a percentage Scaling factor applied to historical load only during Octopus Saving session or Axle export events.
This can be used to model your household cutting down on energy use inside a saving session (e.g. turning off a heat pump, deferring cooking until after the session, etc).
The default is 1.0, i.e. no change to load in saving sessions.

**input_number.predbat_load_scaling_free** is a percentage Scaling factor applied to historical load only during Free electricity sessions and Axle import events.
This can be used to model your household increasing house load in a free electricity session (e.g. extra washing, cooking, tumble dryer, etc).
The default is 1.2, i.e. 20% extra load in free electricity sessions.

## Solar PV adjustment options

See also [PV configuration options in apps.yaml](apps-yaml-forecasts.md#solcast-solar-forecast) including an explanation of PV10, PV50 and PV90 terminology.

**input_number.predbat_pv_scaling** is a percentage scaling factor applied to PV data, decrease this if you want to be more pessimistic on PV production vs Solcast.<BR>
Use 1.0 to accurately apply the Solcast forecast generation data. A value of 0.9, for instance, would reduce 10% from the Solcast generation forecast.

**input_number.predbat_pv_metric10_weight** is a weighting, expressed as a fraction between 0.0 and 1.0 (not a whole-number percentage), given to the pessimistic scenario, which uses the Solcast 10% PV forecast.
Use 0.0 to disable using the PV 10% in Predbat's forecast of solar generation.
A value of 0.1 assumes that 1 in every 10 times we will get the Solcast 10% scenario, and 9 in every 10 times we will get the 'median' Solcast forecast.<BR>
Predbat estimates solar generation for each half-hour slot to be a pv_metric10_weight weighting of the Solcast 10% PV forecast to the Solcast Median forecast.<BR>
A value of 0.15 (the default) is recommended. Do not enter a value above 1.0 (e.g. 30 for "30%") - Predbat will clamp it back into range and log a warning, but the resulting plan is likely to look very wrong in the meantime.

When Predbat scores a forced export in the PV10% scenario it assumes the export stops at the target it would send to your inverter - the battery
level the central forecast reaches by the end of that export - rather than draining the battery as far as the export rate allows.
This matches what really happens: if the battery is lower than planned when the export starts, it reaches its target sooner, and the next replan
shortens it. It lets Predbat keep some battery back from an evening export to cover a higher-load evening, where the central forecast alone would
have exported it all. The PV90% scenario is not limited this way, as on a sunnier day a replan would export more rather than less.

Charge slots that do nothing in the central forecast, for example because the sun is already expected to fill the battery, are left out of the future plan.
When such a slot becomes the current one, Predbat keeps it if it would really charge the battery in the PV10% or PV90% scenario and the blended score says it is worth having,
so a cheap slot is not missed on a dull day.
This means a charge can appear in the current slot on a sunny day that was not in the plan beforehand.

**switch.predbat_calculate_pv90_plan** (_performance tweaks_) enables the optimistic (PV90%) scenario described below - it is **On by default**.
Turn it Off (after turning on **switch.predbat_performance_tweaks** to reveal it) and the PV90% scenario is not simulated at all, saving that
planning time, regardless of what `pv_metric90_weight` is set to.
The two settings that tune it (`pv_metric90_weight` and `load_scaling90`) remain expert-mode only, so everyone running the PV90% scenario without expert
mode (and without setting them in `apps.yaml`) is using the shipped defaults and their results are comparable.

**input_number.predbat_pv_metric90_weight** (_expert mode_) is a weighting, expressed as a fraction between 0.0 and 1.0 (not a whole-number percentage), given to the optimistic scenario, which uses the Solcast 90% PV forecast.
It is the mirror of `pv_metric10_weight` above: where the pessimistic scenario models a cloudier, higher-load day, the optimistic scenario models a sunnier day
(the 90% PV forecast) combined with a lower household load (see `load_scaling90` above).
Predbat blends the three simulated futures into one metric, so a value of 0.1 assumes that 1 in every 10 times we will get the Solcast 90% scenario.

**The default is 0.15 and `switch.predbat_calculate_pv90_plan` above is On by default, so this weight is live.** Turning that switch Off forces the
running weight to 0.0 regardless of this setting, so no PV90% simulation is run and the plan is exactly as it would be without this setting. Giving weight to
the possibility of a better-than-forecast day makes Predbat somewhat less willing to charge from the grid, since it now prices in a chance of more free solar
than the central forecast predicts.
It does not plan a forced export on that chance alone: an export must also pay in the central forecast (see `metric_min_improvement_export`).
If `pv_metric10_weight` and `pv_metric90_weight` together exceed 1.0 they are scaled back proportionally so the central scenario is never given a negative weighting.
If your system clips on bright days, read [Systems that clip](#systems-that-clip) before raising this weight.

**switch.predbat_metric_pv_calibration_enable** When turned On (the default), Predbat will use your historical solar generation data to calibrate your PV production estimates on a slot duration (default 30 minute) basis.<BR>
This can be useful to adjust for your systems real performance.<BR>
Predbat keeps up to 28 days of evidence - each half hour's forecast and actual generation - in its cache, adding the latest days once a day, and calibrates from it:
a day factor (how much of the forecast your system really produces) and a half-hour shape (for example morning shading). Recent days count for more: a day's weight halves every 3.5 days.
Each factor only moves as far as the evidence supports. When your actual generation scatters either side of the forecast with no consistent direction, as it does when your forecast provider already calibrates for your site,
the factor stays close to 1 and the forecast is left almost alone. A consistent difference, such as shading, a misconfigured array or inverter losses, is corrected.
A few dull days in a row therefore no longer pull down the forecast for the next sunny day. The settings are described under PV calibration in [apps.yaml](apps-yaml-forecasts.md#pv-calibration), and the **PVCalibration** chart in the web interface shows the evidence against the calibration.<BR>
The comparison is made against the forecast your solar provider gave, recorded in `sensor.predbat_pv_forecast_h0_uncalibrated`, rather than against Predbat's own calibrated figure,
so the scaling factor settles on the measured ratio of actual to forecast generation.<BR>
Where that sensor's history does not reach back far enough, for example just after upgrading, the older days are read from `sensor.predbat_pv_forecast_h0` instead.<BR>
The history is scaled by `pv_scaling` before the comparison, so both sides are on the same basis - to sanity-check the calibration factor by hand, divide your actual generation by the raw provider forecast **multiplied by** `pv_scaling`
(equivalently, divide your actual-over-raw ratio by `pv_scaling`); comparing against the raw figure on its own leaves your answer out by a factor of `pv_scaling`.<BR>
When your forecast provider supplies its own 10% and 90% figures (Solcast, or Open-Meteo's ensemble), they are scaled by the same calibration as the central forecast, so they keep the provider's spread around it.<BR>
Do not use if you are using the [Solcast integration and have turned on the integration's auto dampening](https://github.com/BJReplay/ha-solcast-solar?tab=readme-ov-file#dampening-configuration).<BR>
PV production calibration relies upon your actual solar generation reflecting the maximum your panels could produce. If your inverter can curtail or clip your solar generation, either through export limits (including zero-export setups) where generation is throttled because your battery is full and there is nowhere for the excess to go, or under instruction from your electricity supplier in periods when there is excess electricity in the grid,
then you must turn PV calibration Off. Otherwise, Predbat will model the chopped solar generation as a PV calibration factor and will significantly reduce your forecast PV generation, leading to a very inaccurate plan.<BR>
Clipping at your inverter's own limit, where your panels can produce more than the inverter can pass, is handled automatically and does not need calibration turned off:
generation at the inverter limit (`inverter_limit` for a hybrid inverter, or `pv_ac_limit` for an AC-coupled system) under a higher forecast is taken as the forecast having been right, rather than as the forecast being too high,
so the forecast keeps the excess and Predbat can plan to make room in the battery for it. This relies on `inverter_limit` and `pv_ac_limit` being set correctly for your system.

Note: If you change the PV calibration enable switch (to On or Off), you will need to restart Predbat for the change to take effect.

### Curtailment on a negative export price

If your inverter or an automation curtails export when the export price goes negative (for example, setting the inverter export limit to zero whenever the export rate is below zero), Predbat can model this so that both the plan and the PV calibration match reality.
Predbat does not perform the curtailment itself, it only models it - the actual curtailment stays with your inverter or automation.

- **select.predbat_curtail_on_negative_export_price** (_expert mode_) Models curtailment of export during negative-price slots:
    - **off** (the default) - no curtailment is modelled.
    - **curtail_excess** - grid export is modelled as blocked whenever the export price is negative, while PV still charges the battery and supplies the house. Use this if your inverter or automation limits the export to zero.
    - **solar_production_off** - the PV is modelled as fully off whenever the export price is negative (no generation, so the battery is not charged from PV and the house is not supplied from PV). Use this if your inverter can only disable generation rather than limit export.
    - **curtail_excess_and_negative_buy** - as **curtail_excess**, and in addition the PV is modelled as off in any slot where the import price is negative and the plan has a charge window (charging the battery from the grid, or holding it once it reaches its charge target), so the house and the battery are paid to import instead of using free solar.
      The exception is a hybrid inverter whose DC charge limit is above its AC one, when the grid alone cannot reach the charge target before the window ends: the PV is then limited to that DC headroom rather than off, so it adds to the grid charge (`headroom` on [**sensor.predbat_curtail_solar**](#curtailment-control-sensors)).
      In a negative-import slot without a charge window the PV stays on and keeps charging the battery as normal. Use this if your automation turns the PV off when the import price is negative.

If you set **curtail_on_negative_export_price** in `apps.yaml` instead, `True` means **curtail_excess** and `False` (or `off`) means off.

When enabled, Predbat caps the modelled export during negative-price slots, so it no longer books a phantom export cost for energy you actually withhold.
It also excludes those curtailed slots from the PV calibration input (using the recorded history of the export rate sensor), so you can keep **metric_pv_calibration_enable** turned On - the deliberate curtailment is no longer mistaken for panel underperformance.
This needs the history of `predbat.rates_export` (and of `predbat.rates` for **curtail_excess_and_negative_buy**), so [keep both in your recorder](faq.md#predbat-is-causing-exceed-maximum-size-warning-messages-in-the-home-assistant-core-log). If Predbat can't read one it logs a warning, and the slots curtailed on that rate stay in the calibration.
This is particularly useful for Forecast.Solar users, who have no auto-dampening to fall back on.
Slots where solar is expected to be held back are shown in Lilac in the PV column of the Predbat plan (see [the plan card](predbat-plan-card.md#understanding-the-predbat-plan)).

See [curtailment on a negative export price](energy-rates.md#curtailment-on-a-negative-export-price) in the energy rates documentation for more background.

#### Curtailment control sensors

When **curtail_on_negative_export_price** is not **off**, Predbat publishes what its plan wants done with export and solar in the current slot. Predbat still does not curtail anything itself: an automation reads these sensors and writes to your inverter.

- **sensor.predbat_curtail_export**: `off`, `filling` or `block`.
    - **filling** only appears when **inverter_hybrid** is off (an AC-coupled battery). The plan has the battery still charging from PV (outside a charge window that is charging it, where the charge could be from the grid). The plan books no export here, as in `block`: the house and the battery take what they can and the rest is clipped. The only difference is that an AC-coupled export trim needs a small margin, or the battery sees no surplus to charge from (see below). Its `battery_charge_w` attribute is the planned charge for the slot.
    - **block** means hold export at zero: the plan has the battery full for this slot, a charge window is charging it, or the inverter is hybrid. Its `soc_full_at` attribute is the start of the first negative-export slot where the plan has the battery full (at 100% and no longer rising), or none if that doesn't happen in the next 24 hours.
- **sensor.predbat_curtail_solar**: `off`, `headroom` or `off_full`. Its `pv_limit_w` attribute is the PV limit to write: the DC charge limit minus the AC charge limit for `headroom`, or 0 for `off_full`.

Both sensors carry `rate_export`, `rate_import`, `next_change` and `planned` (the curtailed periods in the next 24 hours).
The rates are the ones Predbat makes its plan with. With **switch.predbat_octopus_event_baseline** On, they can differ from `predbat.rates` and `predbat.rates_export` during a joined Octopus event, because those two show the event at [the reward Predbat expects from it](energy-rates.md#predbats-power-down-baseline).

Keep the live price as your automation's trigger and fallback. Amber-style 5-minute prices can change part-way through an interval, before Predbat's next cycle. Use the sensor only when it is fresh (for example `last_updated` within the last 15 minutes), and fall back to a price-only rule otherwise, so a Predbat restart never leaves your solar off.

Convert prices with `| float` at the point where you compare them. Home Assistant keeps a variable such as `-1.06e-05` as text, so `fit < 0` raises an error on a template variable but `fit | float(0) < 0` works.

Both examples write limits in watts. Check the unit of your inverter's limit entity: if it takes kW or a percentage of the inverter's rating, convert the value before writing it (for example `target / 1000` for kW).

Example 1: export limit on a hybrid inverter. Replace `number.my_inverter_export_limit` and the price sensor with your own:

```yaml
alias: Predbat - export limit from curtail_export
triggers:
  - trigger: state
    entity_id:
      - sensor.predbat_curtail_export
      - sensor.my_feed_in_price
  - trigger: time_pattern
    minutes: /5
actions:
  - variables:
      feed_in: "{{ states('sensor.my_feed_in_price') | float(0) }}"
      fresh: "{{ has_value('sensor.predbat_curtail_export') and (now() - states.sensor.predbat_curtail_export.last_updated).total_seconds() < 900 }}"
      block: >-
        {% if fresh %}{{ is_state('sensor.predbat_curtail_export', 'block') and feed_in | float(0) < 0 }}
        {% else %}{{ feed_in | float(0) < 0 }}{% endif %}
      target: "{{ 0 if block else 10000 }}"
  - condition: template
    value_template: "{{ states('number.my_inverter_export_limit') | float(-1) != target | float }}"
  - action: number.set_value
    target:
      entity_id: number.my_inverter_export_limit
    data:
      value: "{{ target }}"
mode: single
```

Example 2: PV limit from curtail_solar:

```yaml
alias: Predbat - PV limit from curtail_solar
triggers:
  - trigger: state
    entity_id: sensor.predbat_curtail_solar
  - trigger: time_pattern
    minutes: /5
actions:
  - variables:
      fresh: "{{ has_value('sensor.predbat_curtail_solar') and (now() - states.sensor.predbat_curtail_solar.last_updated).total_seconds() < 900 }}"
      limit_w: >-
        {% if fresh and not is_state('sensor.predbat_curtail_solar', 'off') %}{{ state_attr('sensor.predbat_curtail_solar', 'pv_limit_w') | int(0) }}
        {% else %}{{ 30000 }}{% endif %}
  - condition: template
    value_template: "{{ states('number.my_inverter_pv_limit') | float(-1) != limit_w | float }}"
  - action: number.set_value
    target:
      entity_id: number.my_inverter_pv_limit
    data:
      value: "{{ limit_w }}"
mode: single
```

On an AC-coupled site the export automation usually trims a second inverter against the grid meter every minute. In `filling`, aim for a small export above the house load plus `battery_charge_w`. In `block`, aim for about zero.

## Historical load data

The historical load data is taken from the load sensor as configured in `apps.yaml` with the days are selected using **days_previous**, and weighted using **days_previous_weight** in `apps.yaml`.

**switch.predbat_load_filter_modal** (_expert mode_) when turned On (the default) will automatically discard the lowest daily consumption day from the list of days to use (provided you have more than 1 day selected in days_previous).
This can be used to ignore a single low usage day in your average calculation. By default is feature is On but can be turned Off only in expert mode.

**switch.predbat_predheat_enable** when turned On, uses the Predheat model to predict your home heating system. Outputs include predicted temperature and energy usage and costs.  See [Predheat documentation](predheat.md) for details. Off by default.

### Electric heating

**select.predbat_heat_pump** lets the load forecast follow the outside temperature in a home heated by electricity, such as with a heat pump.
Without it, the first cold days after a mild spell are forecast from the milder days before them, so the forecast is too low.

- **auto** (the default) - Predbat works out from your past load whether it rises on cold days. In this release it only reports what it finds, and does not change the forecast.
- **yes** - Your home is heated by electricity. Each day of the forecast is moved up or down with its forecast temperature, starting from a typical heat pump home and then learning how your own home behaves.
- **no** - Never change the forecast for temperature.

Change it in Home Assistant. A value in `apps.yaml`, such as `heat_pump: "yes"` (keep the quotes), only sets where it starts on a new install.

It needs all of these:

- The outside temperature, from the [Temperature API](components-energy.md#temperature-api-temperature). Choosing **yes** switches this on for you, unless `apps.yaml` has `temperature_enable: false`.
  For **auto** to find anything you must set `temperature_enable: true` in `apps.yaml`. Your home location is sent to Open-Meteo to get the forecast.
- The automatic load forecast (**days_previous_auto**, which is on by default). [LoadML](load-ml.md) and [Predheat](predheat.md) allow for the temperature themselves, so this is not used with them.
- **days_previous** reaching back at least 5 days. The default is 7.

Learning takes time: expect a few weeks of cold weather before **auto** can tell, and it learns nothing in weather too warm for heating.
Days in holiday mode are not changed and not learnt from.

If you already take your heat pump out of the load with **car_charging_energy** or **load_exclude_energy**, choose **no**, as the load that is left does not follow the temperature.

You can see what it is doing in [predbat.load_heating_adjustment](output-data.md).
If you choose **yes** and no temperatures arrive within 15 minutes, a warning with what to check is written to the Predbat log, and repeated once a day until they do.

## Car Charging

There are a number of configuration items in Home Assistant for Predbat to control your car charging.

These are described in detail in [Car Charging](car-charging.md) and are listed here just for completeness:

- **switch.predbat_car_energy_reported_load** - whether the car charger is inside the CT clamp (energy visible as house load)
- **switch.predbat_car_charging_hold** - remove the historical car charging load from the house load
- **input_number.predbat_car_charging_threshold** - power threshold above which Predbat assumes the car is being charged
- **input_number.predbat_car_charging_energy_scale** - used to scale the **car_charging_energy** sensor in `apps.yaml`
- **input_number.predbat_car_charging_rate** - car's charging rate in kW per hour
- **input_number.predbat_car_charging_loss** - percentage energy lost when charging the car
- **switch.predbat_octopus_intelligent_charging** - controls whether Octopus Intelligent (via the Octopus Energy integration) controls the car charging or Predbat plans the car charging
- **switch.predbat_octopus_intelligent_ignore_unplugged** (_expert mode_) - used with Octopus Intelligent to prevent Predbat from assuming the car will be charging when the car is unplugged
- **switch.predbat_octopus_intelligent_dynamic** (_expert mode_) - On by default: cancels Octopus Intelligent slots, and their cheap rate, while the car is in a dispatch but not charging (from **car_charging_now**, or the house load when the car is inside the CT clamp), see [Checking Intelligent dispatches against the car](car-charging.md#checking-intelligent-dispatches-against-the-car)
- **switch.predbat_octopus_intelligent_trust_slots** (_expert mode_) - when Off, Octopus Intelligent slots are assumed not to happen until the car is seen charging in one, see [Car charging](car-charging.md)
- **binary_sensor.predbat_car_charging_slot** - set to On by Predbat when the car should be charged (Predbat-led charging)
- **select.predbat_car_charging_plan_time** - the time you want the car to be charged by
- **switch.predbat_car_charging_plan_smart** - allows Predbat to allocate car charging slots to the cheapest times rather than all low-rate slots in time order (default On)
- **input_number.predbat_car_charging_plan_max_price** - maximum price per kWh to pay when charging your car
- **switch.predbat_car_charging_from_battery** - when On, allows the car to drain the home battery when charging; when Off (the default), Predbat holds the battery while the car charges
- **switch.predbat_car_charging_cancel_for_export** - when On, lets the plan export over a car charging slot, which cancels the slot, when the export is worth more than buying the car's energy back (default Off), see [Cancelling a car slot for an export](car-charging.md#cancelling-a-car-slot-for-an-export). A charger Predbat does not control must be held off by your own automation on **binary_sensor.predbat_car_charging_cancelled**, see [Holding the charger off](car-charging.md#holding-the-charger-off)
- **input_number.predbat_car_charging_cancel_export_rate** - the lowest export rate, in pence per kWh, at which a car slot may be cancelled; above 0 the car's energy is counted as bought back at about the car slots' own price (default 0, which keeps the peak-rate buy-back), see [Cancelling for a high export rate](car-charging.md#cancelling-for-a-high-export-rate)
- **switch.predbat_car_charging_manual_soc** - ignore the **car_charging_soc** car SoC sensor set in `apps.yaml` and use the manual SoC instead (car 0)
- **switch.predbat_car_charging_manual_soc_1/2/3** - ignore the **car_charging_soc** car SoC sensor for cars 1/2/3
- **input_number.predbat_car_charging_manual_soc_kwh** - manually maintained car SoC in kWh (car 0), used when the switch above is on, or when **car_charging_soc** is not set for the car and its charger has energy and plugged-in (**car_charging_plugged**) sensors. Otherwise, with a car SoC sensor, it shows the sensor's reading
- **input_number.predbat_car_charging_manual_soc_kwh_1/2/3** - manually maintained car SoC in kWh for cars 1/2/3

## Calculation options

See the Predbat mode setting above for basic calculation options

**input_number.predbat_forecast_plan_hours** is the minimum length of the Predbat charge plan, and is the number of hours _after_ the first charge slot to include in the plan.
The default of 24 hours is the recommended value (to match energy rate cycles). Note that the actual length of the Predbat plan will vary depending upon when the first charge slot is.
The plan stops just before the next repeat of the cheapest charge slot, which is left outside the plan and not scored, so every charge slot inside the plan is weighed against the load it has to cover.
While the cheapest charge slot is running, the plan already runs to the slot after the next one, so it is the same length just before that slot ends as just after it.
The plan never runs past the end of the forecast ([forecast_hours](apps-yaml.md#forecast_hours) in `apps.yaml`, 48 by default).

**switch.predbat_calculate_export_oncharge** (_expert mode_) When turned On, calculated export slots will disable or move charge slots, allowing them to intermix in the plan. When Off (the default) export slots will never be placed into charge slots.

**switch.predbat_calculate_export_on_pv** has been removed. Predbat always considers forced battery export slots during periods of predicted solar production, and scores them like any other export.
It only plans one when it is worth more than letting the solar export on its own, for example a better export price, a paid export event, or making room in the battery ahead of clipping or a negative export price.
Turning the switch Off used to add a penalty of five times the export rate on all the solar generated during a forced export. That stopped the battery exporting through paid export events and ahead of clipping, so the switch and its penalty have been removed.
If you want a more cautious plan around solar, use [input_number.predbat_pv_metric10_weight](#solar-pv-adjustment-options) to give more weight to the pessimistic solar forecast,
[input_number.predbat_metric_min_improvement_export](#battery-margins-and-metrics-options) to require a larger gain before a forced export, or [input_number.predbat_metric_battery_cycle](#battery-loss-options) to put a cost on battery cycling.
If the old `switch.predbat_calculate_export_on_pv` entity is still shown in Home Assistant, Predbat no longer reads or updates it, so whatever state it shows has no effect. It disappears the next time Home Assistant restarts.

**switch.predbat_set_discharge_during_charge** - When turned On the battery may discharge to cover the house during a charge slot while it is above the slot's target. When turned Off, discharge is disabled during charge slots, which is useful for multi-inverter setups to avoid cross-charging when batteries are out of balance. Default is On.

**switch.predbat_inverter_set_charge_before** - (_expert_mode_) When turned On (the default), charge slots will be programmed before their start time, when Off they will only be configured when the charging time starts.

**switch.predbat_calculate_second_pass** (_performance tweaks_) When turned On (the default) causes Predbat to perform a second pass optimisation across all the charge and export windows in time order.

Note: This feature is quite slow, so turn On **switch.predbat_performance_tweaks** and switch it Off if your machine is struggling.

This can help to slightly improve the plan for tariffs like Agile but can make it worse in some fixed rate tariffs in which you want to force export late.

**switch.predbat_calculate_import_low_export** (_expert_mode_) When turned On (the default), import slots of the same value are sorted by export price.
When turned Off they are sorted just by price and then time.

By default with this option turned On, if there are multiple charge slots of the same price Predbat will try to charge when the export rates are the lowest thus leaving the higher export slots available.

**switch.predbat_calculate_export_high_import** (_expert_mode_) When turned On (the default) export slots of the same value are sorted by import price (to avoid exporting in the low price import slots).

When Off export slots are sorted just by decreasing export price and then time (so high value exports are planned first).

By default with this option On the latest export slots of the same value will be picked, this is useful for fixed-price export tariffs where you want to export as late in the day as you can, thus preserving the battery for as long as possible.

**switch.predbat_export_more_solar** When turned On, late in the planning stage Predbat will try enabling Freeze Export on every otherwise Idle slot that has predicted solar generation. With Freeze Export the battery is not charged from the surplus solar, so that solar is exported to the grid instead.

This alternative plan is only kept if it does not increase the overall plan metric by more than **input_number.predbat_export_more_solar_threshold** (_expert mode_, default 1p), otherwise the original plan is restored. This lets you favour exporting solar over storing it when doing so is roughly cost-neutral. The feature relies on **switch.predbat_set_export_freeze** being enabled (and your inverter supporting export/discharge freeze); it is an optimiser-only setting and uses the existing Freeze Export execution behaviour. If you turn this on when it cannot have any effect - **switch.predbat_set_export_freeze** is off, your inverter does not support freeze export, or **select.predbat_mode** is not _Control charge & discharge_ - Predbat will log a warning saying so.

**switch.predbat_plan_daily_cost** (Reset plan cost at midnight) When turned On, the **Total** column of the plan table in the modern web interface shows the estimated cost since midnight of each day,
starting again from zero at each midnight, instead of one running total from midnight today. It only changes how the cost is displayed; the plan itself is unchanged. Off by default.

## Battery margins and metrics options

_Warning_: The money settings among the **input_number.predbat_metric_xxx** options (the **metric_min_improvement** family, **metric_battery_cycle**, **metric_self_sufficiency** and the **metric_future_rate_offset** pair) are expressed in currency minor unit (pence, cents, etc), and have default values scaled to be roughly suitable to a UK/European/American market. The scaling settings (**metric_battery_value_scaling**, **metric_battery_value_export_scaling** and **metric_inday_adjust_damping**) are plain multipliers, not money, and should be left alone.

If your minor unit is worth much less than a penny then these defaults will not be suitable, set [currency_scale](apps-yaml.md#currency_scale) in `apps.yaml` to widen their ranges and you will need to adjust the default values accordingly.
For example, there are roughly 9 Danish øre to the penny (as there are roughly 9 Danish Crowns to the pound), so the metric_min_improvements will need to be increased by a factor of 9 to give equivalent results for a Danish Predbat user.

**input_number.predbat_best_soc_keep** is the battery level in kWh that Predbat will try to keep the battery above in the plan.
This is a soft constraint: for each hour the planned SoC spends below it, the plan is charged the shortfall in kWh times the import rate at that time, scaled by **input_number.predbat_best_soc_keep_weight**. The plan only goes below it when doing so saves more than that.
It is an absolute level, not an amount above your reserve, so a value at or below your battery's reserve level (in kWh) has no effect.
The charge fades in over the first 4 hours of the plan, so the next few hours are planned mostly on cost. The exception is once a planned forced export has started - from then on it applies in full, which stops an evening export from taking the battery below this level.
As it is a soft constraint your SoC can still drop below it - use **input_number.predbat_best_soc_min** if you want to force all charges to be above a set level.

It's usually good to have best_soc_keep set to 0kWh to use your entire battery, values above zero will end up costing more money but will ensure you have some spare battery kept back for emergency use.
A value a little above your reserve (for example the reserve plus 0.3-0.5kWh) is usually enough to stop an evening export emptying the battery and leaving the house importing at the peak rate.

**input_number.predbat_best_soc_keep_weight** (_expert_mode_) Is used to tune how strongly you want the keep metric to apply.
A value of 0 would essentially ignore keep while higher values will make it more important to always stay above your keep threshold even if it costs
more money to do so.

The default is 0.5 - this is the recommended setting.

**input_number.predbat_best_soc_min** (_expert mode_) (default 0kWh) sets the minimum charge level (in kWh) for charging during each slot and the
minimum force export level also (set to 0 if you want to skip some slots).
If you set this to a non-zero value you will need to use the low rate threshold to control which slots you charge from or you may charge all the time.

**input_number.predbat_best_soc_max** (_expert mode_) sets the maximum charge level (in kWh) for charging during each slot.
A value of 0kWh (the default) disables this feature. Be careful setting this feature on as it will constrain charging in the Predbat plan and may result in charging or grid usage in expensive rate periods.

**input_number.predbat_combine_rate_threshold** (_expert mode_) sets a threshold (in currency minor unit - pence, cents, etc) to combine charge or export slots into a single larger average rate slot.
The default is 0p which disables this feature and all rate changes result in a new slot.
The exception is a manual override slot (for example a manual charge or export): it is always kept as one whole slot, even when the rate changes inside it, and is planned at the slot's average rate.

**switch.predbat_combine_charge_slots** Controls if charge slots of > the slot duration (default 30 minutes) can be combined. When turned Off (the default) they will be split up, increasing run times but potentially more accurate for planning.<BR>
Turn this On combines charge slots together into a single block, useful to dissuade Predbat from repeatedly charging and discharging the battery to maximise income when the export rate is higher than the import rate,
e.g. EV tariffs with a long overnight cheap rate.<BR>
Turn this Off if you want to enable ad-hoc import during long periods of higher rates but you wouldn't charge normally in that period (e.g. pre-charge at the day rate before
a saving session).

**switch.predbat_combine_export_slots** (_expert mode_) Controls if export slots of > the slot duration (default 30 minute) can be combined. When turned Off (the default) they will be split up, increasing run times but potentially more accurate for planning.

**input_number.predbat_metric_min_improvement** (_expert mode_) sets the minimum cost improvement in currency minor unit (pence, cents, etc) that it's worth lowering the battery SoC % for.
The default value is 0.0p which means this feature is disabled and the battery will be charged less if it's cost neutral.
If you use **input_number.predbat_pv_metric10_weight** then you probably don't need to use this as the 10% forecast does the same thing better
Do not use it if you have multiple charge windows in a given period as it won't lead to good results (e.g. Agile)
You could even go to something like -0.1 to say you would charge less even if it cost up to 0.1p more (best used with metric10).
While a charge is running, Predbat keeps its current target unless changing it is worth at least 0.5p (or this setting, if higher), so a near-tie does not move the target part way through a charge.
This also applies in Control SOC only mode, where the inverter runs its own charge window and Predbat only sets the target.

**input_number.predbat_metric_min_improvement_export** (_expert mode_) Sets how much a forced export has to earn, in currency minor unit (pence, cents, etc) per slot (30 minutes) of export time, scaled down for exports at lower power.
Every 5 minutes of a planned export has to earn its share of this, so an export is shortened, or dropped, where its later minutes would earn less than that.
For example at 0.5p each extra 5 minutes of export must earn about 0.08p, and at 3p about 0.5p.
A value of 0.1p is the default, which only removes export that earns almost nothing.

If you increase this value (e.g. you only want to force export if it is clearly profitable), then exports will become shorter and less common.
An export that is already running is not shortened by this setting.<BR>
An export also has to earn this in the central (nominal) forecast on its own, not just in the plan's blend of the central forecast with the PV10 and PV90 scenarios.
That is measured on the plan metric - cost, less the value of what is left in the battery, plus carbon, battery cycles and self sufficiency - but leaving out the `best_soc_keep` penalty,
which a slow or freeze export can lower without saving anything.
So an export that only pays if solar turns out much better (PV90) or worse (PV10) than forecast is not planned.

**input_number.predbat_metric_min_improvement_export_freeze** (_expert mode_) Sets the minimum improvement, in currency minor unit (pence, cents, etc), in the central forecast that it's worth doing an export freeze for.
A value of 0.1p is the default which prevents any marginal freezes as they must be worth at least 0.1 of your minor currency unit (pence, cents, etc) for a slot duration (less for shorter slots).
If you increase this value (e.g. you only want to freeze export if very profitable), then freeze exports will become less common.
The value is in currency minor unit (pence, cents, etc) per slot of export time.

**input_number.predbat_metric_min_improvement_plan** (_expert mode_) sets the minimum cost improvement in currency minor unit (pence, cents, etc) that a newly computed Predbat plan has to have over the current plan for that new plan to be adopted.
Every 10 minutes (by default) Predbat will re-calculate and optimise the full plan and calculate the cost of that new plan. The new plan cost will be compared to the current plan cost (`predbat.metric`) and the new plan adopted if it is better by the metric_min_improvement_plan amount.
The default value is 2.0p which means that a new plan normally has to be worth 2p more than the current Predbat plan for Predbat to adopt it, which stops the plan flipping back and forth between options that are almost equally good.
Within that 2p, a new plan that costs no more than the current one is still adopted if it splits its charge and export into fewer separate slots, so this setting limits how often the plan changes rather than stopping small changes altogether.
Also, on the first plan after a car starts charging in an Octopus Intelligent dispatch, a new plan that scores better and costs no more is adopted even if it is less than 2p better.
Set to 0p to disable this feature (so Predbat adopts the newly evaluated plan unless it is worse), or increase the value if you want Predbat to have more stability in the adopted plan. However, be careful of setting this to too high a value as Predbat can retain an older plan that is no longer optimal for your battery SoC, house load prediction, etc. The range is -50 to 250.

**input_number.predbat_metric_min_improvement_swap** (_expert mode_) Sets the minimum improvement in cost to swap an export slot to a later time in the day.
The default for this setting is -0.25p, meaning that export will be moved later even if it costs up to an extra 0.25p on the plan.
The advantage of having late exports means that you are less likely to run out of battery earlier in the day.
Values of between -1p and 0p would be recommended.

**input_number.predbat_rate_low_threshold** (_expert mode_) When set to 0 (the default) Predbat will automatically look at the future import rates in the plan
and determine the import rate threshold below which a slot will be considered to be a potential charging slot.<BR>
If rate_low_threshold is set to a non-zero value this will set the threshold below future average import rates as the minimum to consider for a charge window,
e.g. setting to 0.8 = 80% of the average rate.<BR>
If you set this too low you might not get enough charge slots. If it's too high you might get too many in the
24-hour period which makes optimisation harder.

**input_number.predbat_rate_high_threshold** (_expert mode_) When set to 0 (the default) every future export slot, the cheapest included, is a potential
exporting slot, and the optimiser decides which are worth using. The cheapest rate matters on a dual-rate export tariff with an export limit: a battery
still holding energy at dawn before a sunny day can export it at the night rate rather than have the solar that displaces it clipped later.
Predbat still works out a high-rate threshold automatically, and only the slots above it are published as high-rate export slots
(**predbat.high_rate_export_start** and the related entities).<BR>
If rate_high_threshold is set to a non-zero value this will set the threshold above future average export rates as the minimum export rate to consider exporting for,
e.g. setting to 1.2 = 20% above average rate.<BR>
If you set this too high you might not get any export slots. If it's too low you might get too many in the 24-hour period.

Both thresholds, automatic or set by you, ignore an event price that is above the tariff's own rate (an Octopus saving session
or Axle event reward): those slots count at the tariff's own rate when the thresholds are worked out, so the event does not
stretch the range and pull ordinary-price slots in or out. A free or discounted import session still counts as a cheap slot,
and a rate override you put on an event slot (rates_import_override, rates_export_override or a manual rate) is kept.
The event rates themselves are still used when planning.

In automatic mode (rate_low_threshold 0), when a saving session or Axle event pays more for export, or charges more for
import, than the tariff's most expensive import rate, the plan is also offered every import slot priced no higher than that
rate before the last such event starts. The battery can then be charged ahead of the event to export into it or to cover the
house through it. The low rate sensors (`binary_sensor.predbat_low_rate_slot` and the `predbat.low_rate_*` sensors) and
car charging plans still use only the tariff's own cheap slots.

Predbat does not widen a rate_low_threshold you set for an event. With a manual threshold it will not charge the battery
above that threshold ahead of an event, even when doing so would make money. Set rate_low_threshold to 0 (automatic) if
you want those pre-event charges.

**input_number.predbat_metric_future_rate_offset_import** (_expert mode_) Default 0p/kWh. Sets a currency minor unit (pence, cents, etc) per kWh offset to apply to future import energy rates that are
not yet published, best used for variable rate tariffs such as Agile import where the rates are not published until 4pm.
If you set this to a positive value then Predbat will assume unpublished import rates are higher by the given amount.

Setting this to 1 to 1.5p for example results in Predbat being a little more aggressive in the charging calculation for today -
Predbat will charge the battery to a higher percentage than it would otherwise as it expects a cost-benefit of using today's lower rates.
NB: this can lead to higher costs and to some export if solar generation is better than forecast.

**input_number.predbat_metric_future_rate_offset_export** (_expert mode_) Default 0p/kWh. Sets an offset to apply to future export energy rates that are
not yet published, best used for variable rate tariffs such as Agile export where the rates are not published until 4pm.
If you set this to a negative value then Predbat will assume unpublished export rates are lower by the given amount.

**switch.predbat_calculate_inday_adjustment** Set to On by default. When turned on, will calculate the difference between today's actual load and today's predicated load and adjust the rest of the day's usage prediction accordingly.
A scale factor can be set with **input_number.predbat_metric_inday_adjust_damping** (_expert mode_) (default 0.95) to either scale up or down the impact of the in-day adjustment (lower numbers scale down its impact).
The in-day adjustment factor can be seen in **predbat.load_inday_adjustment** and charted with the [In-Day Adjustment chart](creating-charts.md).
Part of the factor early in the day is yesterday's final adjustment, carried over until today's own load has been measured. That part fades out through the day,
so load later today is adjusted less by it than load in the next few hours. The published percentage is the factor for now.
The adjustment is carried across midnight into the plan for tomorrow rather than being reset, decaying from its full value
at midnight to no adjustment by the following midnight - the same curve Predbat itself applies when it seeds tomorrow's
adjustment from today's final value. This keeps the overnight charge sized against the load Predbat will actually predict
in the morning, which matters most when the divergence is systematic rather than a one-off (a holiday, for example).

**input_number.predbat_carbon_metric** (_carbon enable_) When Carbon footprint tracking is turned On (**switch.predbat_carbon_enable**) (Off by default),
you can specify a cost per kg of CO2 used to weight the selection of plans. Values of around 10-200 will give varying outcomes to trade off cost vs carbon footprint of your system.

_Note: Carbon footprint tracking can only be turned on if `apps.yaml` is configured to point to the correct [CO2 cost sensor](energy-rates.md#grid-carbon-intensity)_

## Notifications

Predbat can send mobile notifications for various events. You can control which types of notifications are sent using the following switches.
Set the list of [devices to notify](apps-yaml.md#notify_devices) in `apps.yaml`.

| Switch | Default | Controls |
| ------- | ------- | -------- |
| **switch.predbat_set_status_notify** | On | Notifications when Predbat operational status changes (e.g. Demand, Charging, Exporting) |
| **switch.predbat_set_inverter_notify** | Off | Notifications when inverter settings are changed (e.g. charge/discharge rates, reserve levels, time windows) |
| **switch.predbat_set_event_notify** | On | Notifications for energy market events (e.g. Octopus Saving Sessions joined, Axle VPP events scheduled) |
| **switch.predbat_set_system_notify** | On | Notifications for system events (e.g. auto-restart service, software updates, settings save/restore) |

## Inverter control options

**switch.predbat_set_charge_low_power** Enables low-power charging mode where the max charge rate will be automatically determined by Predbat to be the
lowest possible rate to meet the charge target. This is only really effective for charge windows longer than a single slot.
If this setting is turned on, it is strongly recommended that you create a [charge rate grid](apps-yaml-advanced.md#battery-rate-grids) (learned automatically, or set a battery_charge_power_curve in apps.yaml)
as otherwise the low power charge may not reach the charge target in time.
The minimum requested charge rate used in this mode is 400 watts (subject to inverter/battery minimum rate limits).
This setting is off by default.

Low-power charging is skipped for any charge window whose forecast solar production averages above **input_number.predbat_low_power_pv_threshold_w**,
the full charge rate is used instead. Throttling the charge rate while the sun is shining would cap how much solar reaches the battery, the surplus
would be exported at the export rate and the charge target then made up from grid import later, which costs more than the full rate charge Predbat
planned for. A long charge window is also split at dawn so its dark, PV-free portion stays on low power even if the window continues on into daylight.
This skipping can be turned off with **switch.predbat_set_charge_low_power_solar_full_rate** if it does not suit your tariff.

The YouTube video [low power charging and charging curve](https://youtu.be/L2vY_Vj6pQg?si=0ZiIVrDLHkeDCx7h)
explains how the low-power charging works and shows how Predbat automatically creates it.

**input_number.predbat_charge_low_power_margin** (requires **switch.predbat_set_charge_low_power** to be turned On) Controls how many minutes before the completion time to target finishing charging,
this defaults to 10 but can be changed between 0 and 60.

**input_number.predbat_low_power_pv_threshold_w** (requires **switch.predbat_set_charge_low_power** to be turned On) The average forecast solar power, in Watts,
above which a charge window (or the daylight portion of one split at dawn) is considered bright enough to abandon low-power charging for. This is an absolute
figure rather than a percentage of your system's forecast peak, since a heavily overcast day's own peak is much lower than a clear day's - a percentage would
make the threshold effectively different day to day. Defaults to 150W; increase it if low-power charging is being abandoned on days with only a trickle of solar,
decrease it if a genuinely sunny window is still being throttled.

**switch.predbat_set_charge_low_power_solar_full_rate** (requires **switch.predbat_set_charge_low_power** to be turned On) When turned On (the default) a charge
window with solar forecast above the threshold above charges at the full rate rather than a throttled one, so the solar goes into the battery instead of being
exported and bought back later. Turn it Off if you want low-power charging to apply during daylight anyway - worthwhile when the import in that window is free or
very cheap, since the solar the throttled rate spills then costs nothing to replace. Be aware that on a sunny day this can export or clip a significant amount of
solar, so leave it On unless you specifically want the slow charge.

**switch.predbat_set_export_low_power** Enables low-power exporting. When it is On, Predbat also considers each planned forced export at 70%, 50% and 30% of the battery's
maximum export rate as well as at full rate, and picks whichever option gives the lowest cost.

Predbat puts no value on a gentler discharge for its own sake, so a shorter export at full power is still chosen when that costs less. The reduced rates are fixed steps,
not a rate calculated to spread the export evenly across the whole window or to reach the export target exactly at its end.

While the export rate is reduced, the battery can only supply the house up to that lower rate, so if the house load goes above it the rest is imported from the grid.
This setting is off by default.

**switch.predbat_set_reserve_enable** (_expert_mode_) When turned On (the default) the battery reserve setting is used to hold the battery charge level
once it has been reached or to protect against discharging beyond the set limit.

**switch.predbat_set_charge_freeze** (_expert mode_) When turned On will allow Predbat to hold the current battery level while drawing from the grid/solar as an alternative to charging. On by default.

**switch.predbat_set_charge_freeze_only** (_expert mode_) When turned On charging the battery from the grid is prevented, but charge freeze can be used (if enabled) to hold the current battery
level rather than discharging it. This is useful if you don't want to import to fill the battery at all, for example on a flat tariff or where you only want the battery charged by solar. Off by default.

Note that if both this and **switch.predbat_set_charge_freeze** are turned Off, Predbat has no way to use a charge window at all and will leave the battery in demand mode throughout.

**switch.predbat_set_export_freeze** When turned On (the default) will allow Predbat to export Solar to the grid rather than charging the battery.
On most inverters Freeze Export works by disabling charging, so any solar beyond what your house load and export limit can together use is clipped rather than stored, and the plan already allows for that loss. Only inverters with a genuine "Feed-in First" mode put that surplus into the battery - see [inverter_can_charge_during_export](apps-yaml-inverter.md#inverter_can_charge_during_export) for which ones.

**switch.predbat_set_export_freeze_only** (_expert mode_) When turned On forced export is prevented, but export freeze can be used (if enabled) to export excess solar rather than charging the battery.
This is useful with tariffs that pay you for solar exports but don't allow forced export (brown energy).  Off by default.

**switch.predbat_set_export_block_cheap_import** (_expert mode_) When turned On Predbat won't plan an export (forced or freeze) in any slot where buying at that slot's import rate
and selling at its export rate would make a profit after losses, for example a 7p Intelligent Octopus slot against a 15p export rate.
Selling the battery in such a slot while the same slot sells you energy back cheaper is the kind of cycling some export tariffs don't intend.
The check is made slot by slot against that slot's own prices, so an export in a dearer slot just before a cheap one is not blocked.
The comparison uses the loss-adjusted rates shown in brackets in the plan's debug view: import / battery loss / inverter loss + **metric_battery_cycle**
against export x battery discharge loss x inverter loss - **metric_battery_cycle**, so a slot where import is only a little cheaper than export is not blocked.
Exporting energy charged overnight into a peak, where import costs more than export pays, is still allowed, and surplus solar is still exported once the battery is full.
Manual export slots are not affected. The blocked periods are logged as "Export blocked where import is cheaper than export after losses". Off by default.
The switch only has an effect in the 'Control charge & discharge' mode, the one where Predbat plans export windows itself; export windows set on the inverter by other means are not filtered.

If you have **switch.predbat_inverter_hybrid** set to Off then if **switch.predbat_inverter_soc_reset** (_expert mode_) is set to On then the
target SoC % will be reset to 100% outside of a charge window. This may be required for the AIO inverter to ensure it charges from solar. The default for
this switch is On but it can be disabled in expert mode if need be.

**input_number.predbat_set_reserve_min** Defines the battery reserve percentage for inverter 1, i.e. the minimum charge level that should be retained in the battery,
a value of 4 is the default and minimum value and is recommended to make use of the full battery.
When the battery level reaches the specified minimum level, your inverter will start importing from the grid to satisfy house load.
If you want to pre-prepare the battery to retain extra charge in the event of a high likelihood of a grid power outage such as storms predicted,
you can increase set_reserve_min to a higher value, and then change it back afterwards.<BR>
(Obviously this is only any use if your inverter is wired to act as an Emergency Power Supply or whole-home backup 'island mode' on the GivEnergy AIO).

**input_number.predbat_set_reserve_min_1** defines the same minimum battery reserve percentage for inverter 2. Likewise predbat_set_reserve_min_2 and set_reserve_min_3 are the reserve minimums for inverter 3 and 4.

The lowest value each of these entities offers (its `min`) follows that inverter's floor: the higher of `battery_min_soc` (from `apps.yaml` or set automatically by an integration) and the lowest value the inverter's own reserve register accepts.
The `min` moves back down when the floor is lowered, but Predbat never lowers the value itself: a value below the floor is raised to it, and stays there until you change it.
With no `battery_min_soc` set and no minimum on the reserve register, the `min` stays at 0, although Predbat still raises a value below 4 to 4.

Note that the **input_number.predbat_set_reserve_min**'s are used by Predbat to stop the battery SoC dropping below the specified level but are not used in planning battery charging.
i.e. if you change a reserve min to a level higher than the current battery SoC then Predbat will not plan charging activity to increase the SoC to that level; you should set [manual charges](#manual-control) to increase the SoC level.

**switch.predbat_inverter_soc_reset**  (_expert mode_) When set to On (the default), and **switch.predbat_inverter_hybrid** is Off, the target SoC for the inverter(s) will be reset to 100% when a charge slot is not active,
this can be used to workaround some firmware issues where the SoC target is used for solar charging as well as grid charging.
When disabled the SoC target % will not be changed after a charge slot.

**input_number.predbat_inverter_limit_override** When non-zero sets the maximum rate (in Watts) to set the battery charge or discharge rate to when in operation.
Useful to workaround bad installs that trip the fuse/breaker when operating at full power.
A value of 0 applies no limit.

## Balance Inverters

When you have two or more inverters it's possible they get out of sync so they are at different charge levels or they start to cross-charge (one discharges into another).
When enabled, balance inverters try to recover this situation by disabling either charging or discharging from one of the batteries until they re-align.

Balancing runs as part of Predbat's normal control cycle rather than on a timer of its own, and it adjusts
the charge and discharge rates Predbat was already going to set rather than overriding them afterwards.
Rate changes below 5% of the inverter's maximum are not written at all, so balancing only writes a register
when it genuinely changes what the inverter is doing.

If your inverter has a [limited life-span flash memory](caution.md#flash-memory) and the option is available,
you are still recommended to turn on "real time registers" using `switch.givtcp_xxxx_real_time_control` for
GivEnergy inverters controlled via GivTCP, or the equivalent for your inverter.

Turn On **switch.predbat_balance_inverters_enable** to enable this feature. It is Off by default. When turned on a number of other balance controls and configurations are made available:

- **switch.predbat_balance_inverters_crosscharge** - Toggles stopping one inverter charging from another when the fleet is in Eco/Demand mode. **On by default** - this is the case worth correcting, because that energy makes a round trip through two batteries for no benefit
- **switch.predbat_balance_inverters_charge** - Toggles balancing the batteries' SoC while they are charging. Off by default
- **switch.predbat_balance_inverters_discharge** - Toggles balancing the batteries' SoC while they are discharging. Off by default
- **input_number.predbat_balance_inverters_threshold_charge** - Sets the minimum percentage divergence of SoC during charge before balancing, default is 1%
- **input_number.predbat_balance_inverters_threshold_discharge** - Sets the minimum percentage divergence of SoC during discharge before balancing, default is 1%

Equal SoC across the batteries is not in itself worth much, which is why the two SoC balancing switches are
off by default. They remain fully functional if you want them.

Once the cross-charge correction has stopped a battery charging from the others, it keeps that battery's charge
held while the batteries are still discharging, so you may see its charge rate stay at 0 through the evening.
Releasing it every minute would only let the battery's own control loop wind straight back into charging from
its neighbours. The hold ends as soon as the batteries should be charging again (spare solar, or a charge slot) or
stop discharging. The same applies the other way round, while the batteries soak up a solar surplus of at least
1kW.

If you turn on either SoC balancing switch, leave **switch.predbat_balance_inverters_crosscharge** on as well. SoC
balancing holds one battery's charge (or discharge) back while the others carry on. Under broken cloud, when your
solar is close to your house load, the site keeps tipping between surplus and deficit faster than Predbat's
once-a-minute balancing pass. A battery held from charging then discharges into the others' charging whenever a
cloud passes. The cross-charge correction is what stops that.

Balancing only holds a battery back when the others can cover for it. It judges that from each inverter's
charge and discharge rate, but a battery can deliver much less than its rate: when it is cold, when its BMS
limits it, or when its inverter's AC limit is lower than Predbat was told. If a hold leaves the house importing
(or leaves PV surplus going to the grid while charging), the batteries still running must already be giving all
they can. Predbat records what each of them was delivering at that moment and uses it in place of its rate,
so it releases the hold on the next pass and does not take it again while that battery cannot cover the house.
A recorded limit is forgotten as soon as the battery delivers more, or after 30 minutes, so a battery that has
warmed up gets its full rate back.

## Freeze Export during Demand

An alternative to Predbat's full [inverter balancing](#balance-inverters) option if you have multiple inverters that can cross charge when the inverter is in Eco/Demand mode, is **switch.predbat_set_freeze_export_during_demand** (_expert mode_).

Typically overnight when there is no solar generation and inverters are just meeting house load (Demand mode),  multi-inverter setups will start cross charging from one inverter battery to another.

If you turn On **switch.predbat_set_freeze_export_during_demand** then when Predbat is not charging or discharging, i.e. would be in Demand mode,
then Predbat will override the normal Demand mode and set the inverters to Freeze Export mode which allows battery discharge, but not battery charging; thus preventing inverter cross-charging.

It is recommended that you control **switch.predbat_set_freeze_export_during_demand** via an automation, such as turning it Off at sunrise and On at sunset so that the batteries can charge normally via solar generation.

NB: Setting this switch to On has no affect on Predbat's planned Charging and Export activity, those will be executed normally, the switch only affects Demand mode.

When the Freeze Export override is active, [Predbat status](what-does-predbat-do.md#predbat-status) will have '[Freeze exporting]' appended to the status.

## Cloud coverage and load variance

By default Predbat tries to model passing clouds by modulating the PV forecast data on a 5-minute interval up and down while retaining the same predicted total over each half-hour.

Each scenario is modulated toward the next forecast percentile above it: the PV10% scenario reaches up toward PV50%, PV50% reaches up toward PV90%, and PV90% - having no percentile above it - reaches toward a continuation of its own band, capped at your DC array size (see [**pv_array_kwp**](apps-yaml-forecasts.md#pv_array_kwp)) plus 20% for cloud-edge enhancement.

How many of each half-hour's six 5-minute steps are raised rather than lowered follows the shape of your own forecast band. Solcast's downside is typically about twice its upside, giving four steps raised and two lowered, which lets the peaks reach PV90% while the troughs still fall far enough to matter. The PV10% scenario takes the opposite pattern, so it dips exactly where PV50% peaks and both directions are covered within the same 5 minutes.

If your forecast source publishes no PV90% data, Predbat falls back to the older model, which modulates by a single figure derived from the gap between the PV50% and PV10% forecasts.

You can disable this feature (_expert mode only_) using **switch.predbat_metric_cloud_enable**.

On a system whose solar can exceed its inverter or export limit, the raised steps are what produce most of the clipping in the plan; see [Systems that clip](#systems-that-clip).

By default Predbat tries to model changes in your household load by modulating the historical data on a 5-minute interval up and down while retaining the same predicted total.
The amount of modulation depends on the standard deviation of your load predictions over the coming period (currently 4 hours).

You can disable this feature (_expert mode only_) using **switch.predbat_metric_load_divergence_enable**.

## Systems that clip

If your array can produce more than your inverter can pass, or more than you are allowed to export, some solar is lost on bright days unless the battery has room for it.
Predbat models this, but there is no setting that removes the problem, and the settings that look like a fix for clipping change the rest of the plan too.

Some clipping cannot be avoided at all, however the plan is set:

- solar beyond the limit (what the inverter can pass, or the export limit plus the house load) and the fastest the battery can charge, which slows as the battery nears full;
- a battery too small to hold the solar above the limit across the clipping window, even starting the window at its reserve;
- on an AC-coupled system, the solar inverter's own clipping (`pv_ac_limit`), which the battery never sees.

The rest of this section is about the clipping that room in the battery, or extra load, can save.

### Where Predbat's clipping estimate comes from

Predbat works out clipping from your limits and the solar forecast:

- On a **hybrid** inverter, solar beyond `inverter_limit` can still charge the battery on the DC side. In normal running, solar is lost only when the battery is full, or already charging at its
  maximum rate, while the inverter's AC output is at its limit. Solar beyond the export limit and the house load is lost in the same way. During Freeze Export most inverters stop charging
  the battery, so solar beyond the export or inverter limit is lost even with room in the battery (see [inverter_can_charge_during_export](apps-yaml-inverter.md#inverter_can_charge_during_export)).
- On an **AC-coupled** system, room in the battery only helps with solar beyond the export limit and the house load, and only as fast as the battery inverter can charge.

Check the inputs first, as most surprises come from them:

- `inverter_limit` and `export_limit` must be known to Predbat: set them in [apps.yaml](apps-yaml-inverter.md#inverter_limit) unless your integration supplies them.
- Predbat can only see clipping in a forecast that is not already clipped at the inverter rating, so give it the unclipped Solcast forecast (see [Solar Forecast Install](install.md#solar-forecast-install)).
- If your export limit curtails your solar, turn PV calibration off (see **switch.predbat_metric_pv_calibration_enable** in [Solar PV adjustment options](#solar-pv-adjustment-options)).
  Otherwise the curtailed generation lowers the forecast, and the plan stops expecting the clipping.
- The PV90% scenario's raised steps (below) are capped at your DC array size plus 20%. Predbat cannot detect the array size from Solcast, or from any forecast read from Home Assistant sensors,
  so in those cases set **pv_array_kwp** in [apps.yaml](apps-yaml-forecasts.md#pv_array_kwp) to the DC array size, not the inverter rating. Without it the PV90% scenario can overstate clipping.

The forecast arrives as half-hour (or hourly) averages, which smooth out the short peaks.
The [cloud model](#cloud-coverage-and-load-variance) raises and lowers each 5-minute step while keeping the half-hour total, so its raised steps go over the limit and the plan expects some clipping on
days when the half-hour forecast fits underneath it. Turning **switch.predbat_metric_cloud_enable** (_expert mode_) off makes the plan expect less clipping; it does not make the inverter clip less.

With **switch.predbat_plan_debug** on, the **Clip kWh** column of the [plan](predbat-plan-card.md) shows the clipping Predbat expects in each slot of the expected scenario, after the battery has taken what it can.
The Power chart in the [web interface](web-interface.md#charts-view) shows the same clipping as a **pv forecast after clipping** line (**Solar after clipping** in the modern interface), with no debug setting needed.

**predbat.clip_exposure** (see [Clipping exposure data](output-data.md#clipping-exposure-data)) shows the clipping before the plan acts on it: how much solar between now and midnight
is over the limit in the pessimistic, expected and optimistic forecasts, how much of that the battery could save if it had room, and how much is lost whatever the battery does.
It works from the forecast alone, so it does not change when the plan does, and needs no debug setting.

### Making room is a trade-off

Making room in the battery before a bright spell means exporting, or not charging, earlier in the day. That room is refilled by the clipped solar only if the clipping is as large as forecast,
and the cloud model's figure is an estimate. Whether making room pays depends on what happens when it is not:

- **Solar after the clipping.** If the clipping is smaller than forecast, the rest of the room has to come from spare solar after the clipping ends. In summer the afternoon usually has plenty.
  On short winter days the sun sets soon after the midday peak, so there may be an hour or less of spare solar, and the shortfall is bought back from the grid in the evening.
- **A dull day.** If the solar does not come, the room you made is not refilled at all.
- **Export rates later in the day.** If your export rate is higher in the late afternoon or evening, being full for that window can be worth more than the solar clipped at midday. Predbat values these
  when it prices each plan, so some clipping in the plan can be the right answer.

The `refill` attributes of **predbat.clip_exposure** show the first of these for today: how much spare solar each scenario has after the clipping window, over how many hours,
and the best export rate after it. Comparing the PV10 figures with the PV50 ones shows how much room is likely to be refilled if the day turns out duller than expected.

### Using load instead of battery room

If it is the export limit that clips, extra load in the house during the clipping window uses solar that would otherwise be lost: charging a car, or heating water with a solar diverter
(see [iBoost](#iboost)). The load must be one the inverter sees, inside its CT clamp. That costs nothing in the battery and avoids the trade-offs above.
It cannot help when the inverter itself clips, because the house load is supplied from the inverter's AC output, so more load just means less export.
Predbat's plan may not show this exactly: with the iBoost solar-excess option, the **Clip kWh** column is not reduced by what the diverter takes (**switch.predbat_iboost_solar_excess**).

### A bigger battery

More battery capacity saves more of the clipping that room in the battery can save. Whether it pays for itself depends on how many days clip
across a year and on what else the extra capacity earns, such as storing cheap overnight import for the evening, so judge it over a year rather than on one bright day.
The [What If annual prediction](annual-prediction.md) plans sample days across a year with the Predbat planner, and can compare battery sizes, solar, inverter and export limits, and tariffs.
It works from hourly solar figures without the cloud model, so on a system that clips it understates the clipping and the share of it a bigger battery recovers: treat that part of its answer as a lower bound.

### pv_metric90_weight on a system that clips

Raising `pv_metric90_weight` (_expert mode_, see [Scaling and weight options](#scaling-and-weight-options)) gives more weight to a sunnier day when Predbat compares plans.
Mostly this makes it charge less from the grid, leaving more room for solar. Predbat only picks a forced export that also pays in the expected forecast, so the weight mostly makes an existing export
deeper or longer rather than adding one. The weight also changes every other decision:

- The weight applies to the whole plan, not just the hours around clipping. Predbat plans on solar refilling the battery, so on a day that turns out average or dull it can end the day with less in
  the battery, and import more in the evening, than it would with the default settings.
- If `pv_metric10_weight` and `pv_metric90_weight` add up to 1.0 or more, the expected scenario gets no weight in the score Predbat uses to compare plans; above 1.0 both are scaled back to total 1.0.
  With the default `pv_metric10_weight` of 0.15, that happens at any `pv_metric90_weight` of 0.85 or more. For example, 0.15 and 1.0 become 13% pessimistic and 87% optimistic.
- The optimistic scenario also has a quieter house (`load_scaling90`); after dark its load is the only input that differs from the expected one. A higher weight can therefore make an evening
  export deeper or longer than the expected forecast alone would justify. The extra earns its export rate for certain; if the evening load turns out as forecast, which is the likelier case,
  it is replaced from the grid at the import rate. Whether that is worth the risk depends on your rates: when the export rate is close to the import rate it costs little if it goes wrong,
  and when import is much dearer than export it does not (see [Expected, pessimistic and optimistic scenarios](#expected-pessimistic-and-optimistic-scenarios)).

The defaults are a compromise: some clipping on the brightest days in exchange for not being caught short on ordinary ones. Change them only after looking at the clipping across several days,
not on the strength of one.

## iBoost

Predbat has an 'iBoost model' that, instead of exporting excess solar to the grid, can divert power towards an external energy sink. Although Predbat refers to this feature as 'iBoost', the model can be used to control any resistive device. This is typically a water heater, via an iBoost, Fingerbot, MyEnergy Eddi, or any high-power smart switch, provided the device is ultimately controlled by a thermostat.

### iBoost basic configuration

- **switch.predbat_iboost_enable** Whether Predbat should use the model - default False.

- **input_number.predbat_iboost_max_energy** Sets the daily maximum energy in kWh that the solar diverter should consume before turning off - default 3.

- **input_number.predbat_iboost_max_power** Sets the maximum power in watts that the solar diverter will consume - default 2400.

- **input_number.predbat_iboost_min_power** Sets the minimum power in watts that the solar diverter will consume. Note that this should only differ from input_number.predbat_iboost_max_power if the heating load being controlled is analogue. If the heating load is purely off/on, as when controlled via a high-power smart switch, the two values should be identical - default 500.

- **input_number.predbat_iboost_value_scaling** Sets how to account for the value of iBoost energy. The value is multiplied by the lowest future import rate to determine the value of each kWh of diverted energy. A higher setting will generate plans with more solar diversion while a lower setting will generate less. A setting of 0 means units are assumed to have zero value, and all diverted energy should be ignored in planning - default 0.75.

- **switch.predbat_iboost_energy_subtract** Whether energy reported by the **iboost_energy_today** sensor (configured in `apps.yaml`) will be subtracted from historical load data to improve prediction accuracy. If using PredAI, this data should also be subtracted inside the PredAI configuration - default True.

- **switch.predbat_iboost_on_export** Whether iBoost will run when the battery is forced to export to the grid - default False.

- **switch.predbat_iboost_prevent_discharge** Stops the battery from discharging to the diverter when iBoost is active. Not recommended when iBoost solar mode is enabled as battery discharge will be prevented during excess solar periods. This could cause additional imports due to passing clouds. The hold does not apply while the battery is charging or exporting, so it does not stop a planned export window draining the battery, and it should not be combined with **switch.predbat_iboost_on_export** - default False.

- **switch.predbat_iboost_smart** Whether Predbat will pick the lowest import rate slots within the forecast horizon (48 hours by default) to achieve the desired energy for each day, as specified by **input_number.predbat_iboost_max_energy**. Can be combined with the Solar and Battery modes - default False.

- **input_number.predbat_iboost_smart_min_length** Sets the minimum iBoost duration in minutes. Must be a multiple of the slot duration. Increasing this slot size could increase costs, depending on tariff - default 30.

### iBoost modes

#### Solar

- **switch.predbat_iboost_solar** Whether Predbat assumes the diverter will use solar power - default True.

- **switch.predbat_iboost_solar_excess** Whether the diverter is restricted to excess solar power (power that would otherwise be exported). When False, any solar power may be diverted, not just excess - default False.

- **input_number.predbat_iboost_min_soc** Sets the minimum battery SoC (percentage) required for the solar diverter to turn on. If 0, diversion can occur regardless of battery level - default 0.

#### Battery

- **switch.predbat_iboost_charging** Whether the diverter will operate when the battery is charging. This can be combined with solar - default False.

#### Energy rates only

If **switch.predbat_iboost_enable** is True, but **switch.predbat_iboost_solar** and **switch.predbat_iboost_charging** are both False, then iBoost is solely based on energy rates.

### iBoost energy rate filtering

Import/export rate thresholds can be set to restrict slot selection.

- **input_number.predbat_iboost_rate_threshold** Sets the maximum import rate (in currency minor unit - pence, cents, etc) that the diverter will trigger on - default 100.

- **input_number.predbat_iboost_rate_threshold_export** Sets the maximum export rate (in currency minor unit - pence, cents, etc) that the diverter will trigger on - default 100.

Gas rates can be considered if iBoost is used for heating water, and the system has the option of using either a gas boiler or immersion heater to do so. Gas rates have to be configured in `apps.yaml` using either **metric_octopus_gas** or **rates_gas** depending upon whether the Octopus Integration is used.

- **switch.predbat_iboost_gas** Whether the diverter will only operate when electricity import rates are lower than gas rates - default False.

- **switch.predbat_iboost_gas_export** Whether the diverter will only operate when electricity export rates are lower than gas rates - default False.

- **input_number.predbat_iboost_gas_scale** Allows gas rates (set in `apps.yaml`) to be scaled before comparison with electric rates, to account for lower gas boiler efficiency. Should be set to the reciprocal of the boiler efficiency, i.e. 1.25 for an 80% efficient gas boiler - default 1.0.

### iBoost output data

When switch.predbat_iboost_enable is turned On, Predbat creates the configuration entities in the sections above. When it is turned Off, those entities are kept but their friendly names are prefixed with "[Disabled]" and they are omitted from the generated dashboard. The predbat.iboost_best and binary_sensor.predbat_iboost_active entities are published on every plan publish regardless of the switch, showing 0 kWh and off when iBoost is disabled. The iBoost column of the Predbat plan only appears when switch.predbat_iboost_enable is True.

- **predbat.iboost_best** The predicted output from the iBoost solar diverter model. Used to populate the 'iBoost' column of the [Predbat plan](predbat-plan-card.md).

- **input_number.predbat_iboost_today** Tracks the estimated kWh consumed by the solar diverter during the day. Resets at midnight unless an iboost_energy_today feedback sensor is configured, in which case it tracks that sensor and follows its reset behaviour.

- **binary_sensor.predbat_iboost_active** Whether the solar diverter should be active. Used to trigger automations for the heating load. The 'solar' attribute indicates solar diversion should be active, and the 'full' attribute indicates iBoost should run at maximum rate (could be during a charge cycle or grid import).

### Example solar diverter automation

```yaml
alias: Solar Diverter
description: "Start/stop solar diverter based on Predbat-determined slots"
trigger:
  - platform: state
    entity_id:
     - binary_sensor.predbat_iboost_active
action:
  - choose:
      - conditions:
          - condition: state
            entity_id: binary_sensor.predbat_iboost_active
            state: "True"
        sequence:
          <commands to turn on your solar diverter>
      - conditions:
          - condition: state
            entity_id: binary_sensor.predbat_iboost_active
            state: "False"
        sequence:
          <commands to turn off your solar diverter>
mode: single
```

### iBoost energy usage feedback

To make predictions more accurate, the **iboost_energy_today** sensor in `apps.yaml` can be set to an incrementing sensor that tracks solar diverter energy usage. It does not need to reset at midnight, but it may do so.

Optionally, also set **iboost_energy_scaling** if the sensor isn't in kWh (i.e. set to 0.001 to convert from Watts).

## Holiday mode

When you go away you are likely to use less electricity and so the previous load data will be quite pessimistic.

Using the Home Assistant entity **input_number.predbat_holiday_days_left** you can set the number of full days that you will be away (including today).
The number will count down by 1 day at midnight until it gets back to zero.
Whilst the holiday days left are non-zero, Predbat's 'holiday mode' is active.

When Predbat is in 'Demand' mode (i.e. not actively charging or discharging) and 'holiday mode' is active, Predbat's status will show as 'Demand (Holiday)'.

With `days_previous_auto` enabled (the default), holiday mode is accounted for automatically by the
[weighted-bucket forecast](apps-yaml.md#days_previous_auto-weighted-historical-load-forecast), which predicts each
day from historical days in the same holiday state - while you are away only your holiday days are used, and once
you are home only your non-holiday days are. The holiday state is worked out for each day of the plan separately,
so the day you travel home is already planned against your normal load.

For the first 24 hours of a holiday there is no holiday history to learn from yet. Until there is, Predbat scales
your normal predicted load by **input_number.predbat_holiday_load_scaling** (default 0.7, i.e. it assumes you will
use 70% of normal while away). Lower it if your house draws very little while you are away, raise it towards 1.0 if
your usage barely changes. The setting only applies while there is no matching holiday history for that time of day,
so it retires itself automatically once the first holiday day has been recorded.

Just set holiday mode for the days you are away and Predbat does the rest - **turn it off as soon as you are back**,
so that the plan switches straight back to your normal load history.

Holiday mode does not change [Predheat](predheat.md)'s heating forecast. If you use Predheat and turn the heating down while
you are away, see [Holidays and temporary schedule changes](predheat.md#holidays-and-temporary-schedule-changes).

### Holiday mode with days_previous_auto off

If [days_previous_auto](apps-yaml.md#days_previous_auto-weighted-historical-load-forecast) is disabled, when Predbat's 'holiday mode' is active the historical load data will be taken from yesterday's data (1 day ago) rather than from the **days_previous** setting in `apps.yaml`.
This means Predbat will adjust more quickly to the new usage pattern.

If you have been away for a longer period (more than your normal days_previous setting) then obviously it's going
to take longer for the historical data to catch up, you could then enable holiday mode for another 7 days after your return.

- For short holidays set holiday_days_left to the number of full days you are away, including today but excluding the return day
- For longer holidays set holiday_days_left to the number of days you are away plus another 7 days until the data catches back up

Note that this last piece of advice applies only when `days_previous_auto` is off. With it on (the default), leaving
holiday mode enabled after you get home would keep Predbat predicting from your holiday days and under-estimate your
load, so turn it off on your return instead.

## Manual Control

In some cases, you may want to override Predbat's planned behaviour and make a decision yourself. One way to achieve this is to put Predbat into read-only mode using **switch.predbat_set_read_only**.
When going to read-only mode the inverter will be put back to the default settings and you can then control it yourself using your inverter controls directly.

A better alternative in some cases is to tell Predbat what you want it to do in a particular time slot using the Manual Control feature.

Note that none of the manual control commands override the [Predbat mode](#predbat-mode) you have selected.
So if for example you want to force Predbat to charge then you need to be in either 'Control charge' or 'Control charge & discharge' mode, and if you want to force Predbat to export then you need to be in 'Control charge & discharge mode'.

You can force the battery to be charged within a single slot by using the **select.predbat_manual_charge** selector.
Pick the day and time slot you wish to charge in (up to 48 hours in advance), and Predbat will change the plan to charge in the selected slot. You can select multiple slots by using the drop-down menu more than once.

Selected slots will be shown in the list in square brackets, and you can cancel a Manual Control slot by selecting the slot time again.

When you use the Manual Control features you can select the day and time from the next 48 hours, the overrides will be removed once their time slot expires (they do not repeat).

The **off** option at the top of the list will cancel all selected force charges.

![image](images/manual_select.png)

When Predbat updates the plan you will see the slots that have been manually picked to be charging slots annotated in the [Predbat HTML plan](predbat-plan-card.md#displaying-the-predbat-plan) with an upside down 'F' symbol.

![image](https://github.com/springfall2008/batpred/assets/48591903/7e69730f-a379-483a-8281-f72de0cc6e97)

If you use the selector from an automation you can combine multiple time slots together, with times in the format HH:MM.
Entering the slot day is optional from an automation, and if you do not enter a day then the next slot with the matching time will be chosen.

For example, the following automation action will set Predbat to charge in the next 22:00, 22:30 and 23:00 slots:

```yaml
action: select.select_option
target:
  entity_id:
    - select.predbat_manual_charge
data:
  option: >-
    22:00,22:30,23:00
```

All the other **select.predbat_manual_XX** controls operate in a similar way.

**Note:**: once you select a day/time slot from any of the **select.predbat_manual_XX** selectors the selected time slot is immediately marked on the drop-down and you can then make another change.
Predbat still has to update the plan which it will be doing so in the background, and this can take a few minutes to run (depending on the speed and power of the device you are running Home Assistant on),
so don't be surprised why the [Predbat plan](predbat-plan-card.md) doesn't change immediately - remember you can see the date/time the plan was last updated on the first row of the plan.

As an alternative to selecting day/time slots from the **select.predbat_manual_xx** drop down lists, you can select a time slot then select the mode you want Predbat to be in from the [Predbat plan shown in the Web Console](web-interface.md#plan-view).
This might be easier to use than the selector controls.

_CAUTION: If you leave Predbat turned off for a long period of time then the override timeslots could end up repeating when you restart_

The **select.predbat_manual_export** selector can be used to manually force Predbat to export within a slot. If you set a force export then this takes priority over force charging.

The **select.predbat_manual_demand** selector is used to force Predbat to demand mode for a slot, this implies no forced grid charging or exporting of the battery.
House load will be supplied from solar, or the battery if there is insufficient solar, or grid import if there is insufficient battery charge.
This is described as 'Eco' Mode for GivEnergy inverters but other inverters use different terminology.

The **select.predbat_manual_freeze_charge** selector is used to force Predbat to freeze charge during a slot, this implies the battery will not discharge and will hold at the current level. The grid may be used if solar is not enough to cover the load.

The **select.predbat_manual_freeze_export** selector is used to force Predbat to freeze export during a slot, this implies the battery will not charge but will still discharge for the house load. Any solar will be exported to the grid.

The **select.predbat_manual_import_rates** selector is used to override the import rates for a slot, the rate selected will be that configured in **input_number.predbat_manual_import_value** (default 0p)
which can be adjusted prior to making a selection. As with the other selectors the selection can be cleared by selecting the option in square brackets or by using **off**

If this selector is used in an automation you can set the time and rate together by making a selection in the format HH:MM=rate e.g. 12:30=29.5

The **select.predbat_manual_export_rates** selector is used to override the export rates for a slot,
the rate selected will be that configured in **input_number.predbat_manual_export_value** (default 0p) which can be adjusted prior to making a selection.

Similar to manual_import_rates, if this selector is used in an automation you can set the time and rate together by making a selection in the format HH:MM=rate e.g. 12:30=29.5

The **select.predbat_manual_load_adjust** selector is used to make positive or negative adjustments to the predicted load in kWh for a slot, the load adjustment amount will be that configured in **input_number.predbat_manual_load_value** (default 0.5kWh)
which can be adjusted prior to making a selection.
Predbat will add the adjustment amount (which can be positive or negative) to the kWh predicted load for those slots.

If this selector is used in an automation you can set the time and kWh load adjustment amount together by making a selection in the format HH:MM=adjustment e.g. 12:30=0.5

The **select.predbat_manual_soc** selector is used to set a target State of Charge (SoC) percentage for a specific time.
This is useful when you know you need a certain battery level at a particular time, for example before peak rates start or when you expect higher than normal consumption.

The SoC target percentage will be that configured in **input_number.predbat_manual_soc_value** (default 100%) which can be adjusted prior to making a selection.

For example, if you want the battery to be at 100% by 05:30, select that time slot. Predbat will plan charging so the battery reaches the target SoC by that time.

The target applies for the whole of the slot you select, not just its end: 23:30=100 means the battery should be at 100% from 23:30 until 00:00, so Predbat finishes charging by 23:30 and then holds the battery there for the rest of the slot.
If you want the battery full at the end of a cheap window, select the last slot inside the window, not the first slot after it: selecting the first slot after the window also asks for 100% through that slot, which can make Predbat hold the battery at the higher rate there.

The target is weighed as a cost rather than enforced as a hard limit: for a 30-minute slot, missing it costs about five times what importing the shortfall would cost at that slot's import rate.
That rate is taken as at least 1 (1p or 1c - your currency's 1/100 unit) per kWh, so a target that falls in a free or negative-price slot still counts; the same applies to a [weather alert](apps-yaml-advanced.md#weather-alert-system) SoC target.
A high **metric_battery_cycle**, or a shortfall that could only be charged in dearer slots before a very cheap target slot, can still outweigh it - if your plan misses a target, add a [manual charge](#manual-control) slot before the target time.

Note that the manual SoC target is a _minimum_ SoC level for that time slot.
If based upon your predicted load, solar generation and energy costs Predbat determines that your battery needs to be charged to a higher SoC level to minimise your costs, Predbat will charge to that required level.

If this selector is used in an automation you can set the time and SoC together by making a selection in the format HH:MM=percentage e.g. 05:30=100

The manual SoC target works in conjunction with the [weather alert system](apps-yaml-advanced.md#weather-alert-system) - if both are active at the same time, the higher SoC target will be used.

The **select.predbat_manual_soc_max** selector is the opposite of **select.predbat_manual_soc**: it sets a _maximum_ SoC ceiling for a specific time instead of a minimum floor.
This is useful for a periodic calibration discharge - some batteries benefit from occasionally being run down close to empty just before a known cheap import slot (e.g. an Octopus Intelligent Go midnight slot), so the BMS can re-anchor its SoC estimate, and then Predbat can immediately recharge cheaply. See issue [#1578](https://github.com/springfall2008/batpred/issues/1578) for the discussion that led to this.

The SoC ceiling percentage will be that configured in **input_number.predbat_manual_soc_max_value** (default 0%) which can be adjusted prior to making a selection.
A ceiling of 0% is a real target meaning empty the battery as far as the reserve and the inverter allow, not 'no ceiling' - to remove a ceiling, clear the selection instead.

For example, to run the battery down to 4% by 00:00 (just ahead of a midnight cheap slot), set **input_number.predbat_manual_soc_max_value** to 4 and select the 00:00 slot on **select.predbat_manual_soc_max**. Predbat will plan discharging so the battery is at or below that ceiling by that time, preferring to use the energy against load or export rather than simply forcing a fixed-duration export block, so it stays coordinated with the rest of the plan (car charging, existing charge/export windows, etc).
Like the minimum target, the ceiling is weighed as a cost: for a 30-minute slot, about five times the slot's export rate per kWh held above it, with the rate taken as at least 1 per kWh so the ceiling still counts with no export tariff or at a negative export rate.
Holding the charge for a dearer import slot later, or a strongly negative export rate, can still outweigh it - if your plan keeps the battery above a ceiling, add a [manual export](#manual-control) slot before that time.

If a manual SoC target (floor) and a manual SoC maximum (ceiling) ever apply to the same time and the ceiling is below the floor, that is a contradiction - the floor wins and the conflicting ceiling is dropped, with a warning logged.

If this selector is used in an automation you can set the time and SoC together by making a selection in the format HH:MM=percentage e.g. 00:00=4

## Manual API

**select.predbat_manual_api** enables you to overwrite configuration entries normally set in `apps.yaml`, e.g. from an automation.

This is described in detail in [Manual API](manual-api.md) and is mentioned here just for completeness.

## Debug

### Sending debug information with a bug report

In the modern web interface, open [Log](web-interface.md#log-view). In the classic interface, use the **Debug** panel on the dashboard.
You can download all three files with debug mode off.

- **Download debug YAML** (classic: **Create** `predbat_debug.yaml`) saves your current Predbat configuration and state as `predbat_debug.yaml.txt`. Attach it to your GitHub issue so developers can replay your plan. Predbat removes sensitive information such as Solcast and GivEnergy Cloud API keys.
- **Download log** (classic: **Download** `predbat.log`) saves `predbat.log`. Attach the log covering the time of the problem.
- **Download debug history** (classic: **Download recent**) saves an archive of [recent snapshots](#debug-history). Attach it if the problem happened earlier.

**Note:** The **Create**/**Download** links on the web interface (including `predbat_debug.yaml`, `predbat.log`, and the debug history archive) only work from a web browser. The HA Companion app's built-in browser does not save files when you tap them - it just displays the raw content on screen instead. If you're on the Companion app, browse to the `debug/` folder under your Predbat config directory directly (e.g. with the File editor or Samba add-on) and pick the file up from there instead.

### Developer debug mode

**switch.predbat_debug_enable** (_expert mode_), shown as **Developer Debug Mode**, is a developer tool; you do not need it to report a problem, so leave it Off (the default). It is not on the web interface's dashboard, and while expert mode is Off it is hidden and has no effect, even if the switch is On. With it on, Predbat writes a lot of extra detail to `predbat.log`, so the log fills and rotates much faster, and writes a `debug/predbat_debug_HH_MM_SS.yaml` file every cycle. Predbat turns the switch back Off automatically after 2 hours to limit those disk writes.

**switch.predbat_plan_debug** (_expert mode_) when turned On adds some extra debug to the Predbat HTML plan - see [Predbat Plan debug mode](predbat-plan-card.md#debug-mode-for-predbat-plan) for more details. Off by default.

### Debug history

A `predbat_debug.yaml` shows Predbat's state at the moment you create it, which is not much help if you have already noticed a problem and want to see what Predbat was doing an hour or two ago. So Predbat also keeps a small rolling history of debug snapshots automatically, with no switch needed, so there is always some recent history to look back at:

- **switch.predbat_debug_history_enable** - turns the rolling history off entirely when off (default on). `debug_history_force_capture` still works even while this is off.
- **input_number.predbat_debug_history_count** - how many snapshots to retain (default 15, minimum 1 - use the enable switch above to turn the feature off, not a count of 0 - maximum 500).
- **input_number.predbat_debug_history_interval** - how many hours between automatic snapshots (default 3). With the defaults, 15 snapshots at 3-hourly intervals covers just under 48 hours.
- **switch.predbat_debug_history_force_capture** - turn this on to trigger an immediate snapshot rather than waiting for the next scheduled one, useful from an automation that has just spotted something worth investigating. Predbat resets the switch back off itself once the snapshot has been taken, and still takes the snapshot even if `debug_history_enable` is off.

The retained window is simply `debug_history_count` x `debug_history_interval`, so a longer window can be had either by keeping more snapshots or by spacing them further apart. If you are chasing something intermittent that only shows up on the odd night, 336 snapshots at a 1-hour interval covers a fortnight, and 112 snapshots at 3-hourly covers the same fortnight for a third of the disk space.

_CAUTION: each snapshot is a complete debug dump rather than a delta, roughly 2MB-5MB of YAML apiece depending on your system's configuration (so a 15-snapshot history measures around 30MB-75MB on disk), which puts the 500-snapshot maximum of the order of 1GB-2.5GB retained in the `debug/` folder. Raise the count only as far as the window you actually need, and put it back to the default once your investigation is finished - especially on an SD-card based install, where the write volume matters as much as the space._

The most recent 16 retained snapshots can be downloaded together as a single gzip tarball from the **Download recent** link on the web interface's dashboard **Debug** panel. That archive is built in memory, so it is deliberately capped rather than bundling the whole retained history - with the count raised for a long investigation, use the plan's **History** view to download individual snapshots, or copy them straight out of the `debug/` folder over a Samba share. It downloads as `predbat_debug_history.tgz.dmp` - open it with `tar xzf predbat_debug_history.tgz.dmp`; the contents are an ordinary gzip tarball, only the filename differs from a `.tgz`. The trailing `.dmp` is there because some browsers unpack downloads by extension, and a history that arrives unpacked is both too large for GitHub's 25MB attachment limit and a file type GitHub will not accept, where the archive itself compresses down a great deal. Individual snapshots can also be downloaded from the **Debug** column shown on the plan's **History** view (next to any time slot a snapshot was captured for exactly). An automation can also fetch the most recent snapshot directly without needing to know its exact timestamp, by calling `GET <predbat-url>/debug_history_download?id=latest` after turning `switch.predbat_debug_history_force_capture` on.

Each snapshot is written as a plain `predbat_debug_<timestamp>.yaml.txt` file into the `debug/` folder - useful in its own right (a full rolling history sitting on disk), and it's the way to get a snapshot to attach to a GitHub issue from the HA Companion app, where the archive/single-file download links above don't work (see the note above). The contents are ordinary YAML; the `.txt` on the end is there because GitHub refuses to accept a `.yaml` file as an issue attachment, so a snapshot picked up from `debug/` can be attached to a bug report as-is with no renaming. These files are pruned in step with the ring buffer itself, so there are never more of them on disk than `debug_history_count` snapshots. Snapshots written by a version before this naming change (`predbat_debug_<timestamp>.yaml`) still download and are still pruned normally, but they keep the old plain-`.yaml` name on disk until that happens, so they need renaming to `.yaml.txt` before GitHub will accept them as an attachment.

## Updating Predbat

You can either manually update Predbat to a new (or old) version or set Predbat to automatically update itself.

These are described in detail in [Updating Predbat](install.md#predbat-built-in-update) and are listed here just for completeness:

- **select.predbat_update** - List of Predbat software versions you can select to update Predbat to
- **switch.predbat_auto_update** - When On, Predbat will automatically update itself as new releases are published on GitHub.

Advanced: the `predbat_repository` and `predbat_branch` settings in `apps.yaml` change where **main** is downloaded from and add branches to this drop-down, to test a fork or a branch. See [predbat_repository](apps-yaml.md#predbat_repository) and [predbat_branch](apps-yaml.md#predbat_branch). Versioned release options still use the official upstream repository.
