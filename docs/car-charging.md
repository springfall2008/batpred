# Car charging

As a bare minimum, a HA-controllable smart plug with a granny charger could be used,
but do consider there could be an electrical spike to the car if the smart plug is turned off when the car is charging. A proper car charger and HA integration are preferable.

You will first need to have installed the appropriate Home Assistant integration for your car charger.  Details of existing Car charging configurations can be found in the [Devices](devices.md) section.

If you have the Intelligent Octopus tariff, have completed enrollment of your car/charger to Intelligent Octopus (requires a compatible charger or car), and want to take advantage of Octopus planning your charging via the Octopus app, then Predbat will obtain the Octopus charging information through the [Octopus direct connection](energy-rates.md#octopus-energy-direct) (recommended) or the [Octopus Energy integration](energy-rates.md#octopus-energy-home-assistant-integration) in Home Assistant. Predbat will plan your home battery charging around the Intelligent Octopus slots.

This is referred to as 'Octopus led' charging in this documentation.

Alternatively, Predbat can plan your car charging based upon your energy rates, this is known as 'Predbat led' charging'.

There are different configuration options that have to be set in Predbat depending upon whether you are using Octopus-led or Predbat-led car charging.  Note that if you are on the Intelligent Octopus tariff then you can still have Predbat plan your car charging, not Octopus, in which case you need to follow the Predbat-led configuration steps.

## Configure apps.yaml for your car charging

Start by configuring the car charging settings in `apps.yaml` with the following car-charging related configuration items:

- **num_cars** should be set in `apps.yaml` to the number of cars you want Predbat to plan for.
Set to 0 if you don't have an EV or don't want Predbat to plan for your EV charging (and the remaining car sensors in `apps.yaml` can safely be commented out or deleted as they won't be required).<BR>
NB: num_cars must be set correctly regardless of whether you are using Octopus Intelligent Go to control your EV charging or Predbat to control the charging;
or else Predbat could start discharging your battery when the EV is charging.

- **car_charging_exclusive** should be set to `true` for each car in `apps.yaml` if you have multiple cars configured in Predbat, but only one car charger.
This indicates that only one car may charge at once (the first car reporting as plugged in will be considered as charging).
If you set this to `false` for each car then it is assumed that the cars can charge independently, and hence two or more cars could charge at once. One entry per car.

```yaml
  car_charging_exclusive:
    - true
    - true
```

### Turning off Predbat's car planning

- **car_charging_plan_enable** defaults to `true`. Set it to `false` when nothing will start your charger from Predbat's plan:
for example your charger integration is connected for monitoring only, with its control switched off, and the car charges on the charger's own schedule.

A charger integration tells Predbat when the car is plugged in, and Predbat then plans car charging slots.
With **switch.predbat_car_charging_from_battery** off, Predbat holds the battery during a planned slot so the car is not charged from it.
If nothing actually starts the charger in that slot, the battery is held for a charge that never comes and the house imports from the grid instead.

With **car_charging_plan_enable** set to `false` Predbat plans no car charging slots, so there is no hold for a planned slot.
Predbat still holds the battery while the car is seen to be charging (from **car_charging_now**), so the battery is not discharged into the car.
Octopus Intelligent Go cars are planned by Octopus, not Predbat, and are not affected.

One value applies to every car, or give one entry per car:

```yaml
  car_charging_plan_enable: false
```

### Filtering Car Charging Energy from house load

Depending upon how the CT clamps and your inverter and electric car charger have been wired, your inverter may 'see' your EV charging as being part of the house load.  This means your house load is artificially raised whenever you charge your car.
In this circumstance you might want to remove your electric car charging data from the historical house load data so as to not bias the calculations, otherwise you will get
high battery charge levels when the car was charged previously (e.g. last week).

*TIP:* Check the house load being reported by your inverter when your car is charging. If it doesn't include the car charging load then there is no need to follow these steps below (and if you do, you'll artificially deflate your house load).

- **switch.predbat_car_energy_reported_load** - A switch (default On) that tells Predbat whether your EV charger is on the **house-load side of the CT clamp** (i.e. the inverter 'sees' the car charging as part of house load).

    - **On (default)** - The car charger is inside the CT clamp and its energy is reported as part of the house load. Predbat will attempt to strip car charging energy from historical load data (via **switch.predbat_car_charging_hold**) and will prevent the battery from discharging into the car when **switch.predbat_car_charging_from_battery** is Off.
    - **Off** - The car charger is wired outside the CT clamp (e.g. directly to the grid connection). The inverter cannot see the car charging load directly. In this case Predbat will:
        - Automatically disable **switch.predbat_car_charging_hold** (no need to strip car data from house load, as it was never included).
        - Automatically set **switch.predbat_car_charging_from_battery** to On in the model (the battery cannot discharge into the car anyway as it is on a separate circuit).
        - Model that any export from the battery/PV may flow into the car rather than the grid, and so conservatively not credit that energy with export income.
        - Add the car's energy, from **car_charging_energy** in `apps.yaml`, to today's cost (**predbat.cost_today**) and to the History view's import and export kWh, since your supplier's meter bills it even though the inverter never sees it. Energy the inverter counts as export goes into the car first and is not credited; the rest is costed as import at that time's rate - on Octopus Intelligent the rate your dispatches gave it, or the peak rate for car charging beyond the 6-hour daily cap.

        This assumes **import_today** and **export_today** come from your inverter's CT clamp, as they are meant to. If yours come from a smart meter (for example a Glow or Octopus Home Mini sensor), the meter already sees the car, so it would be counted twice - use your inverter's import and export sensors instead.

- **switch.predbat_car_charging_hold** - A switch that when turned On (the default) tells Predbat to remove car charging data from your historical house load so that Predbat's battery prediction plan is not distorted by previous car charging. This switch is automatically overridden to Off when **switch.predbat_car_energy_reported_load** is Off, since the car load is not in the house load data.

If you are getting [erroneous house load predictions in your plan](faq.md#why-is-my-house-load-lower-than-expected-or-zero) then check this setting and **car_charging_energy** or **input_number.predbat_car_charging_threshold** are set correctly.

If you don't have an EV then turn **switch.predbat_car_charging_hold** Off as Predbat will by default still consider any house load in excess of **input_number.predbat_car_charging_threshold** to be car charging activity and will exclude it.

Turning **switch.predbat_car_charging_hold** Off with the charger inside the CT clamp is the alternative approach: the
car charging energy is left **in** the historical house load, and the load forecast supplies the car demand instead of
Predbat's car plan. The two are an either/or, because the history and the plan are forecasts of the *same* kWh, and
Predbat follows whichever one you have chosen without a switch of its own:

- **car_charging_hold On** (the default) - the car energy is stripped from the history, and Predbat's own car plan
  supplies the demand at the planned time.
- **car_charging_hold Off** (with **switch.predbat_car_energy_reported_load** On) - the car energy stays in the history,
  and the load forecast (or the [load ML model](load-ml.md), which can then learn your charging pattern by day and time)
  supplies it. Predbat's planned car slots then add no extra load on top, so the same energy is never counted twice.

With **switch.predbat_car_energy_reported_load** Off the car energy was never in the house load to begin with, so
**car_charging_hold** is forced Off and the car plan always supplies the demand.

- **car_charging_energy** - Set in `apps.yaml` to point to an entity which is the daily incrementing kWh data for the car charger.
This has been pre-defined as a regular expression that should auto-detect the appropriate Wallbox and Zappi car charger sensors,
or edit as necessary in `apps.yaml` for your charger sensor.<BR>
Note that this must be configured to point to an 'energy today' sensor in kWh not an instantaneous power sensor (in kW) from the car charger.<BR><BR>
*IMPORTANT:* Predbat will subtract all car_charging_energy from your historic house load so if car_charging_energy is not configured with the correct sensor,
your car charging energy sensor does not accurately report your car charging data (e.g. it falsely reports charging data when not actually charging), or your house load sensor already excludes car charging,
then this will really mess up your Predbat plan as Predbat will exclude all car_charging_energy from your load predictions and you could end up with erroneous or zero house load predictions.  Do check the entity!<BR><BR>
*NOTE:* The car charging energy sensor must be a daily incrementing kWh sensor. Check the history of your sensor in Home Assistant, that it increments through the day when your car is charging, resets to zero at midnight,
and does not dip down in value or reset to zero other than at midnight. Some car charger energy sensors do not behave as Predbat requires them to do; for example, they may show cumulative energy per charge, not cumulative charge energy today.<BR>
You may need to wrap the car charger energy sensor into a daily resetting utility meter to create a sensor that increments through the day and only changes to zero at midnight.<BR><BR>

*NOTE:* A charger that reports 'unavailable' or 'unknown' when the car isn't plugged in needs no special handling. Predbat skips those readings when it loads the sensor history,
and does not treat them as a configuration error, so the sensor can be used exactly as it is.<BR>
Do **not** wrap such a sensor in a template that substitutes zero (for example `| float(0)`). For a daily incrementing sensor, a zero part way through the day looks exactly like the midnight reset,
so Predbat starts counting the day's energy again from that point and the charging before it is counted twice.

car_charging_energy can be set to a list of energy sensors, one per line, if you have more than one EV charger, e.g.:

```yaml
  car_charging_energy:
    - sensor.myenergi_zappi_12345678_charge_added_session
    - sensor.wallbox_portal_added_energy
```

*TIP:* To remove other loads, such as a heat pump or a hot water tank, from the data Predbat forecasts from, use [**load_exclude_energy**](apps-yaml.md#excluding-other-loads), not **car_charging_energy**.
If you listed other loads in **car_charging_energy** before, [check whether you need to move them](apps-yaml.md#do-i-need-to-set-load_exclude_energy).

- **input_number.predbat_car_charging_energy_scale** - Used to define a scaling factor (in the range of 0 to 1.0)
to multiply the **car_charging_energy** sensor data by if required (e.g. set to 0.001 to convert Wh to kWh). Default 1.0, i.e. no scaling.

- **car_charging_power** - Set in `apps.yaml` to point to an entity giving the **live charging power** of your car charger (in Watts, or any unit Predbat can convert such as kW).
This has been pre-defined as a regular expression that should auto-detect the appropriate Wallbox and Zappi car charger sensors, or edit as necessary in `apps.yaml` for your charger sensor.<BR>
Unlike **car_charging_energy** this is display only - it has no effect at all on the Predbat plan. When it is set:

- the [web interface](web-interface.md) power flow diagram gains a Car showing what the charger is drawing.
What the Car is drawn as being fed from follows **switch.predbat_car_energy_reported_load**: with it on (the default) your charger sits inside the house CT clamp,
so the Car hangs off the House and its power is subtracted from the House figure to stop the car being counted twice;
with it off the charger is outside the clamp and was never part of your house load, so the Car hangs off the Grid instead and the House figure is left alone
- Predbat publishes a **predbat.car_charging_power** sensor (in kW) which you can graph or use in your own automations

Like car_charging_energy it can be a list of sensors, one per line per car charger, if you have more than one charger - they are added together in Predbat:

```yaml
  car_charging_power:
    - sensor.zappi_charge_power
    - sensor.wallbox_charging_power
```

If you have multiple cars sharing one charger, then only include a single entry for the charger.

If your car charger has no live power sensor, leave **car_charging_power** commented out in `apps.yaml`; the power flow diagram then shows the same four items it always has, and no **predbat.car_charging_power** sensor is published.<BR>
If you use one of the supported charger integrations (Ohme, myenergi Zappi, Wallbox, Hypervolt, GivEnergy EV charger, AlphaESS EV charger or the Predbat gateway with `gateway_evc_automatic`) then this is configured automatically and you do not need an `apps.yaml` entry of your own.

If you do not have a suitable car charging energy kWh sensor in Home Assistant then comment the **car_charging_energy** line out of `apps.yaml` and configure **input_number.predbat_car_charging_threshold**

- **input_number.predbat_car_charging_threshold** (default 6 = 6kW)- Sets the kW power threshold above which home consumption is assumed to be car charging
and **input_number.predbat_car_charging_rate** (in kW) will be subtracted from the historical load data.

Used to 'detect' EV charging if you have an EV charger but it does not have an energy today sensor that you can use.  If **car_charging_energy** is set in `apps.yaml` then **input_number.predbat_car_charging_threshold** is ignored.

If you do not have an EV charger then ensure you set **switch.predbat_car_charging_hold** to Off otherwise Predbat will assume any house load in excess of car_charging_threshold is EV charging and remove it from your house load predictions!

### Planned Car Charging

These features allow Predbat to know when you plan to charge your car.

If you are on the Octopus Intelligent Tariff set the following entries in `apps.yaml`:

- **octopus_slot_low_rate** - Default is `true`, meaning any Octopus Intelligent Slot reported will be at the lowest rate if at home. If `false` the existing rates only will be used which is only suitable for tariffs other than IOG.

- **octopus_slot_max** - Sets the maximum cheap rate dispatch time per midday-to-midday period, in 30-minute slots (12 is 6 hours). Octopus measures it from midday to midday, so last night's dispatches use the same allowance as this morning's.
It is counted in the minutes of each dispatch as Octopus reports them, so a 10-minute dispatch uses 10 minutes of it. Octopus counts the time the car actually charges for, but reports a finished dispatch in whole half hours, so a minute that has passed in which no car was charging uses none of the limit.
Predbat records that itself from **car_charging_now**, every 15 seconds and on every plan cycle: a minute uses none of the limit only when every car with Intelligent dispatches read not charging through it, and none read charging. Anything else counts: a car with dispatches but no **car_charging_now** sensor,
a reading that is unknown or unavailable, the 10 minutes before each charge (a charger can report it late), the last 10 minutes before now, and any gap of more than 5 minutes in the readings, such as while Predbat is restarting or stopped, along with the 10 minutes before it.
With `intelligent_dispatch_billing: window` every dispatch minute counts. With more than one car on Intelligent Octopus the limit is shared between them (see [Multiple cars with Octopus Intelligent Go](#multiple-cars-with-octopus-intelligent-go-iog)).
Dispatches beyond this limit will use standard rates.
If unset, Predbat defaults this to 12 (6 hours) automatically for tariffs that Octopus enforces the 6-hour Intelligent cap on (tariff codes containing `IOG-SMB`), and to 48 (disabled) for other tariffs such as the older `INTELLI-VAR`. Set this explicitly to override the automatic default in either direction.
The tariff code is read from the Octopus Direct API when `octopus_api_key` is set, otherwise from the `tariff` (or `tariff_code`) attribute of the **metric_octopus_import** entity, as the Octopus Energy integration provides. Set this explicitly to override the automatic default in either direction.

- **intelligent_dispatch_billing** - How your supplier bills the half hours of a planned smart-charging dispatch. `octopus` bills a half hour at the cheap rate only when the car charges in it, as Octopus Intelligent does: Predbat keeps an elapsed half hour cheap until Octopus lists it as a completed dispatch, and stops treating a dispatch as cheap once it sees the car is not charging in it. `window` bills every half hour a planned dispatch was in force at the cheap rate, whether or not the car drew any power, as E.ON Next Drive Smart has been seen to do: Predbat keeps each of those half hours cheap for the rest of the day and never removes the cheap rate because the car is not charging. The default, `auto`, uses `window` when the [Kraken component](components-energy.md#kraken-energy-kraken) is running with `kraken_provider: eon` and `octopus` otherwise. Set it explicitly if your supplier bills the other way.

The [Octopus direct connection](energy-rates.md#octopus-energy-direct) is the recommended way to get Intelligent Octopus slots into Predbat; its setup is described after the integration setup below, which is for when you can't use it.

If you are using Octopus-led charging with the [Octopus Energy integration](energy-rates.md#octopus-energy-home-assistant-integration):

The following `apps.yaml` configuration items are pre-defined with regular expressions to point to appropriate sensors in the Octopus Energy integration. You should not normally need to change these if you have the Octopus Intelligent tariff:

```yaml
  octopus_intelligent_slot: 're:(binary_sensor.octopus_energy([0-9a-z_]+|)_intelligent_dispatching)'
  octopus_intelligent_smart_control: 're:(switch.octopus_energy([0-9a-z_]+|)_intelligent_smart_charge)'
  octopus_ready_time: 're:((select|time).octopus_energy_([0-9a-z_]+|)_intelligent_target_time)'
  octopus_charge_limit: 're:(number.octopus_energy([0-9a-z_]+|)_intelligent_charge_target)'
```

*Note:* if your Octopus Intelligent device is an **Ohme charger**, these defaults won't work. For Ohme devices the Octopus Energy integration does not create the
[charge target or target time entities](https://bottlecapdave.github.io/HomeAssistant-OctopusEnergy/entities/intelligent/), and its 'intelligent dispatching' sensor never turns on.
Predbat then logs `Regular expression argument: octopus_ready_time unable to match ..., now will disable` (and the same for `octopus_charge_limit`) and has no Octopus slots,
ready time or charge limit for the car. Remove these three entries from `apps.yaml` and use the [Ohme car charger direct integration](ev-chargers.md#ohme-car-charger-direct-integration) instead,
with `ohme_automatic_octopus_intelligent: true` if Predbat has no [Octopus direct connection](energy-rates.md#octopus-energy-direct) of its own to detect your tariff from.
Alternatively, let Predbat plan the charging itself (Predbat-led) using the Home Assistant Ohme integration's sensors - see [Ohme HA in-built integration](devices.md#ohme-ha-in-built-integration).

- **octopus_intelligent_slot** - Points to the Octopus Energy integration 'intelligent dispatching' sensor in the Octopus Energy integration that indicates
whether you are within an Octopus Energy "smart charge" slot, and provides the list of future planned charging activity.
For **multiple IOG-enrolled vehicles**, set this to a list with one sensor per car (see [Multiple Electric Cars](#multiple-electric-cars)).

- **octopus_intelligent_smart_control** - Points to the Octopus Energy integration 'intelligent smart charge' switch (`switch.octopus_energy_{{DEVICE_ID}}_intelligent_smart_charge`),
which is on while Octopus Smart Control is on for the car. Octopus keeps reporting the charging plan it had already made after you switch Smart Control off, so while this switch is `off`
Predbat ignores the *planned* Octopus slots (including any bonus slots) as they will not happen, bump/boost charges included; slots already delivered still count.
It holds the entity ID of the switch, not a value, so Predbat follows the switch live, however it is turned off (the Octopus app, Home Assistant or an automation).
If you set up `apps.yaml` before this item existed, add it to pick up the change. If the switch cannot be found, planned slots are used as normal.
If `octopus_intelligent_slot` points at your charger's own integration (for example Ohme) rather than the Octopus Energy integration, comment out `octopus_intelligent_smart_control`,
otherwise the charger's own planned slots are ignored whenever Octopus Smart Control is off.
Planned slots taken from **octopus_intelligent_planned_slot** are the charger's own plan rather than Octopus's, so they are still used while Smart Control is off, but as car charging at your normal rate rather than as cheap Octopus slots.
For **multiple IOG-enrolled vehicles**, set this to a list with one switch per car.

- **octopus_intelligent_planned_slot** - Optional, see [Taking planned slots from another sensor](#taking-planned-slots-from-another-sensor).

- **octopus_ready_time** - Points to the Octopus Energy integration sensor that details when the car charging will be completed.<BR>
*Note:* the Octopus Integration now provides [Octopus Intelligent target time](https://bottlecapdave.github.io/HomeAssistant-OctopusEnergy/entities/intelligent/#target-time-time) in two formats, either a 'select' entity or a 'time' entity.
Predbat uses the time entity (time.octopus_energy_{{DEVICE_ID}}_intelligent_target_time) which is disabled by default, so you will need to enable the time entity and disable the matching select entity.
For **multiple IOG-enrolled vehicles**, set this to a list with one sensor per car.

- **octopus_charge_limit** - Points to the Octopus Energy integration sensor that provides the car charging limit you want the car to charge to.
For **multiple IOG-enrolled vehicles**, set this to a list with one sensor per car.
When Octopus is linked to your charger rather than your car, Octopus's target is how much charge to add, not the level to charge to.
Predbat detects this from the Octopus dispatch sensor (from Predbat's own Octopus component, or from which of the charge point power and the battery size the Octopus Energy integration fills in), and adds the target to the car's SoC when it was plugged in, still capped by **car_charging_limit**. It also reads a `device_type` attribute on the charge target entity you set as **octopus_charge_limit**, should the integration add one.
If neither says which is linked (for example a charger model Octopus does not list), the target is read as the level to charge to.

If you are using Octopus-led charging with the [Octopus direct connection](energy-rates.md#octopus-energy-direct) method (recommended):

- Predbat gets its Octopus charging slot information direct from the Octopus API, so comment out or delete octopus_intelligent_slot, octopus_intelligent_smart_control, octopus_ready_time and octopus_charge_limit from `apps.yaml`.
- Predbat publishes a `switch.predbat_octopus_{account}_intelligent_smart_charge_{n}` switch for each Intelligent device, which is on while Octopus Smart Control is on. Turning it off or on in Home Assistant sends SUSPEND / UNSUSPEND to Octopus on Predbat's next Octopus update, the same as the Smart Control toggle in the Octopus app. The switch shows the change once Octopus has accepted it, and stays as it was if Octopus rejects it. It is also shown for a device that is suspended, so that you can turn Smart Control back on. A suspended device is no longer wired into Predbat, so while Smart Control is off Predbat plans that car's charging as it would without Intelligent Octopus, until Smart Control is turned back on.

- Predbat also looks up your enrolled charger's power, or your enrolled car's battery size, in Octopus's catalogue of chargers and cars, by make and model.
A battery size found there is used in place of **car_charging_battery_size**, so that setting can't change it.
A charger power found there is used if it is higher than **input_number.predbat_car_charging_rate** (or **input_number.predbat_car_charging_rate_1** etc. for further cars), but never to lower it. It can never raise it above the car's own maximum, **car_charging_max_rate**, if you set that (see below).
Some makes and models are listed more than once with different values (myenergi's "zappi (all models)" is listed at both 7.4 and 22 kW), and the name alone can't tell them apart.
For those, Predbat takes the lowest of the charger powers listed and the largest of the battery sizes, and logs a warning naming the values the catalogue gave.
As the car is planned at whichever is higher of that charger power and **input_number.predbat_car_charging_rate**, set **input_number.predbat_car_charging_rate** to your charger's rate.

If you are using Predbat-led charging:

The following entries are pre-configured in the `apps.yaml` template:

```yaml
  car_charging_planned:
    - 're:(sensor.wallbox_portal_status_description|sensor.myenergi_zappi_[0-9a-z]+_plug_status)'

  car_charging_planned_response:
    - 'yes'
    - 'on'
    - 'true'
    - 'connected'
    - 'ev connected'
    - 'charging'
    - 'paused'
    - 'waiting for car demand'
    - 'waiting for ev'
    - 'scheduled'
    - 'enabled'
    - 'latched'
    - 'locked'
    - 'plugged in'
    - 'waiting'

  #car_charging_now:
  #  - off

  # Positive responses for car_charging_now
  car_charging_now_response:
    - 'yes'
    - 'on'
    - 'true'
    - 'charging'
```

- **car_charging_planned** - Optional, can be set to a Home Assistant sensor (e.g. from your car charger integration) which lets Predbat know the car is plugged in and planned to charge during low-rate slots.
Or manually set it to 'false' to disable this feature, or 'true' to always enable it.<BR>
The `apps.yaml` template supplied with Predbat comes pre-configured with a regular expression that should automatically match Zappi or Wallbox car chargers.
If you have a [different type of EV charger](devices.md) you will need to configure it manually.

- **car_charging_planned_response** - An array of values for the above car_charging_planned sensor which indicate that the car is plugged in and will charge in the next low rate slot.
The template `apps.yaml` comes with a set of pre-defined sensor values that should match most EV chargers.
Customise for your car charger sensor if it sets sensor values that are not in the list.

- **car_charging_plugged** - Optional, a Home Assistant sensor that says only whether the car is plugged in, whether or not it still wants charge. It is matched against **car_charging_planned_response** in the same way.
It is used to reset the [manual car SoC](#predbat-led-charging) when the car is unplugged, and a car with no SoC sensor needs it (with **car_charging_energy**) for its SoC to be tracked automatically.
**car_charging_planned** is not used in its place, as many chargers turn it off when a charge finishes with the car still plugged in. As with **car_charging_planned**, use a list with one entry per car if you have more than one.
Predbat's own Ohme, myenergi, Wallbox, Hypervolt, GivEnergy Cloud EV charger and GivEnergy Gateway components set it for you.

- **car_charging_now** - Optional, can be set to a Home Assistant sensor that tells Predbat the car is charging right now (e.g. from your car charger integration).
This can be an on/off sensor, matched against **car_charging_now_response**, or - for chargers that have no "charging" sensor - a charging power sensor in W or kW, where 500W or more counts as charging (e.g. `sensor.wallbox_portal_charging_power` for a Wallbox).<BR>
While it reports the car charging, Predbat holds the house battery for the car ("Hold for car") so the battery does not discharge into it, unless **switch.predbat_car_charging_from_battery** is On.
The hold starts and stops within about 15 seconds of the sensor changing, rather than at the next 5-minute plan update.
It also counts as the car being plugged in, so Predbat-led charging will plan for the car.<BR>
car_charging_now never adds a charging slot of its own: slots come only from the Predbat car planner or from Octopus Intelligent dispatches.
So it does not turn on **binary_sensor.predbat_car_charging_slot**, and an automation that starts the charger from that sensor cannot keep a charge going through it.
With Octopus Intelligent charging a charge outside a dispatch does not get the cheap rate either.<BR>
A car charging outside any charging slot is also modelled in the plan at **input_number.predbat_car_charging_rate** until the end of the current plan slot (**plan_interval_minutes**, 30 minutes by default), so no export is planned over it. With **switch.predbat_metric_dynamic_load_adjust** On its load is also taken out of the recent-load estimate, so it is not counted twice - see [Dynamic Load Adjust](customisation.md#scaling-and-weight-options).<BR>
Leave it commented out if you have no sensor that reports the car actually drawing power.
The Ohme (`ohme_automatic`), myenergi Zappi (`myenergi_automatic`), Wallbox (`wallbox_automatic`) and Hypervolt (`hypervolt_automatic`) integrations set it for you, unless you have set it yourself in `apps.yaml`. The [GivEnergy Gateway](ev-chargers.md#givenergy-gateway-ocpp-ev-charger) integration (`gateway_evc_automatic`) sets it too, replacing any value of your own.

- **car_charging_now_response** - Set to the range of positive responses for car_charging_now to indicate that the car is charging. Useful if you have a sensor for your car charger that isn't binary.
The sensor's state must match one of these exactly (ignoring case). If unset it defaults to `yes`, `on`, `enable`, `true` and `charging`, which covers on/off sensors and chargers whose status reads `Charging`, such as a myenergi Zappi's plug status.
If your charger reports something else while charging, add that value here. Otherwise Predbat never sees the car charging, and with Octopus Intelligent it [cancels the car's dispatches](#checking-intelligent-dispatches-against-the-car).

To make Predbat-led car charging more accurate, additionally you can configure the following items in `apps.yaml`:

```yaml
  #car_charging_battery_size:
  #  - 75
  #car_charging_limit:
  #  - 're:number.tsunami_charge_limit'
  #car_charging_soc:
  #  - 're:sensor.tsunami_battery'
```

- **car_charging_battery_size** - Set this value in `apps.yaml` to the car's battery size in kWh, as a list with one entry per car:

```yaml
  car_charging_battery_size:
    - 75
```

Writing the number on the same line as the key (`car_charging_battery_size: 75`) fails Predbat's `apps.yaml` validation
with *"is not of type 'sensor'"*, so use the list form above. A whole number is fine - a decimal place is not required.
If not set, Predbat defaults to 100.0kWh. This will be used to predict when Predbat will stop car charging.

- **car_charging_limit** - You should configure this to point to a sensor that specifies the % limit the car is set to charge to.
This could be a sensor on the EV charger integration or a Home Assistant helper entity you can set as you wish.
If you don't specify a sensor Predbat will default to 100% - i.e. fill the car to full.

- **car_charging_soc** - You should configure this to point to a sensor (on the HA integration for your EV charger) that specifies the car's current charge level
expressed as a percentage - it must NOT be set to a sensor that gives the car's current kWh value as this will cause Predbat to charge the car to an incorrect level.
If you don't specify a sensor, Predbat will default to 0%.

- **car_charging_max_rate** - Optional, the car's own maximum charge rate in kW, as a list with one entry per car.
The car charging rate (**input_number.predbat_car_charging_rate**, a charger integration's reported power, or the Octopus Intelligent charger power) is only what the charger can deliver.
Many cars, particularly plug-in hybrids, have an on-board charger that takes less (for example 3.6 kW on a 7.4 kW charger), and Predbat would then plan too short a charge.
With this set, each car is planned at whichever is lower, its charging rate or its own maximum. It applies to every charger integration, and Octopus's charger power can not raise the rate back above it:

```yaml
  car_charging_max_rate:
    - 3.6
    - sensor.second_car_max_charge_kw
```

Each entry is either a number or a sensor holding the car's rate (in kW, or in W with a `W` unit), and is read again every plan cycle, so a change of car takes effect without a restart.
A blank entry, 0, or leaving a car off the end of the list means no cap for that car.
If the sensor is briefly `unknown`, `unavailable` or `none`, for example while Home Assistant restarts, Predbat keeps the last cap it read for that car rather than dropping it. The last cap is saved, so this holds across a restart of Predbat too.
Any other reading that is not a number also keeps the last cap, with a warning logged once.
A sensor that does not exist is reported by `apps.yaml` validation and logged once as a warning, and that car is then not capped.
As with **car_charging_battery_size**, write it as a list: a number on the same line as the key fails `apps.yaml` validation.
A single sensor on the same line as the key (`car_charging_max_rate: sensor.my_car_max_charge_kw`) is accepted, but applies that one sensor to every car; with more than one car, use the list form so each car has its own entry.

If you have [multiple electric cars](#multiple-electric-cars) then car_charging_soc should be set to a list of sensors, e.g.:

```yaml
  car_charging_soc:
    - 'sensor.tsunami_battery'
    - 'sensor.toyota_XXX_battery_level'
```

#### Taking planned slots from another sensor

**octopus_intelligent_planned_slot** is optional. It names a second sensor, per car, that Predbat takes the planned charging slots from, while **octopus_intelligent_slot**
goes on supplying the completed ones.

It is for a charger that knows the charge still to come better than Octopus reports it, but keeps no lasting record of the slots already used.
The [Ohme direct integration](ev-chargers.md#ohme-car-charger-direct-integration) sets it for you; you would only set it by hand for another charger whose sensor has a `planned_dispatches` attribute:

```yaml
  octopus_intelligent_slot: 're:(binary_sensor.octopus_energy([0-9a-z_]+|)_intelligent_dispatching)'
  octopus_intelligent_planned_slot: 'binary_sensor.my_charger_slots'
```

With it set:

- Completed slots, which decide the off-peak rate shown for charging already done, come from **octopus_intelligent_slot**.
- Planned slots come from **octopus_intelligent_planned_slot**. Any planned slots on **octopus_intelligent_slot** are ignored for that car.
- Slots the planned sensor reports as already finished are also used, until **octopus_intelligent_slot** lists them as completed.

It is only read for a car that also has **octopus_intelligent_slot** set, and not when `octopus_intelligent_slot_action_config` is in use.
For multiple cars, set it to a list with one sensor per car.

### Multiple Electric Cars

Multiple cars can be planned with Predbat, in which case you should set **num_cars** in `apps.yaml` to the number of cars you want to plan.

- **car_charging_limit**, **car_charging_planned**, **car_charging_battery_size** and **car_charging_soc** must then be a list of values (i.e. 2 entries for 2 cars), and so should **car_charging_now** if you set it

- Each car will have its own Home Assistant slot sensor created e.g. **binary_sensor.predbat_car_charging_slot_1**,
SoC planning sensor e.g **predbat.car_soc_1** and **predbat.car_soc_best_1** for car 1

- **select.predbat_car_charging_plan_time**, **switch.predbat_car_charging_plan_smart** and **input_number.predbat_car_charging_plan_max_price** are single settings shared by all cars, so every car is planned to be ready by the same time and with the same price limit.
The exception is a car with Octopus Intelligent charging on: its ready time comes from **octopus_ready_time** if that is set for the car, and its charge limit is capped by **octopus_charge_limit** if that is set (see [Octopus-led charging](#octopus-led-charging)).

You can optionally name cars in the modern Overview's EV card using **car_names** in `apps.yaml`, in the same order as the other car lists. Leave a name empty or omit trailing entries to use the default label, such as `Car 2`. The Overview counts from 1 while Predbat's car entities count from 0, so `Car 2` is car 1 (for example `predbat.car_soc_1` and `car_charging_soc(1)`). For example:

```yaml
  car_names:
    - 'Family car'
    - ''
    - 'Family EV'
```

#### Multiple cars and a site import limit

With [site_import_limit](apps-yaml-inverter.md#site_import_limit) set, the cars share what the house load leaves under the limit in car-number order:

- Car 0 is planned first, at its **car_charging_rate** wherever there is room.
- Car 1 is then planned against whatever car 0 leaves in each slot: where there is not enough room it is planned at a lower rate or moves into other cheap slots.

Later cars follow the same way, and the battery charges with what is left after all of them.

You choose the priority by which car you configure as car 0. A car on Octopus Intelligent, whose slots Predbat cannot move, is usually best as car 0, so the cars after it are planned around it. Its own slots are not capped, so the house plus that car can still go over the limit.

Predbat does not enforce the limit or split the power between the cars itself - your chargers' load balancing or your own automations decide that,
so on nights when more than one car charges the real split may differ from the plan.

#### One charger shared by more than one car

A single charger sensor listed for both cars shows both cars as plugged in (in **car_charging_planned**) or charging (in **car_charging_now**) whenever either one is.
With **car_charging_exclusive** set to `true` Predbat then plans only one of them, but it goes through the cars in order, so it plans car 0 whenever car 0 has charging to plan, whichever car is actually on the charger.

This applies to a charger whose car settings you set yourself in `apps.yaml` - not one set up by Predbat's own charger integrations (Ohme, myenergi, Wallbox, Hypervolt, GivEnergy Gateway or GivEnergy Cloud EV charger), whose automatic setup and charger control assume one car per charger.
To use it with a Zappi on Predbat's own myenergi integration, set **myenergi_automatic_zappi** to `false` so the integration leaves your Zappi's car settings to you. That includes **car_charging_energy** (and **car_charging_power**), which you then set yourself to the Zappi's `sensor.predbat_myenergi_zappi_<serial>_session_energy` (still published) so its energy is still taken out of your house load. Zappi charger control then stays off, as it needs that setting on.

To fix it, tell Predbat which car is on the charger, and give each car its own sensors that follow the charger only while that car is the one on it (keep **car_charging_exclusive** set to `true` as well).
For example, with an `input_select` helper of your own, with options `Car 0`, `Car 1` and `None`, which you or an automation set to the car on the charger:

```yaml
template:
  - sensor:
      # Use the same unit as your charger's power sensor: "kW" if it is in kW, which Predbat converts
      - name: "Car 0 charging power"
        unit_of_measurement: "W"
        device_class: power
        availability: "{{ has_value('input_select.car_on_charger') and (not is_state('input_select.car_on_charger', 'Car 0') or has_value('sensor.your_charger_power')) }}"
        state: "{{ states('sensor.your_charger_power') if is_state('input_select.car_on_charger', 'Car 0') else 0 }}"
      - name: "Car 1 charging power"
        unit_of_measurement: "W"
        device_class: power
        availability: "{{ has_value('input_select.car_on_charger') and (not is_state('input_select.car_on_charger', 'Car 1') or has_value('sensor.your_charger_power')) }}"
        state: "{{ states('sensor.your_charger_power') if is_state('input_select.car_on_charger', 'Car 1') else 0 }}"
  - binary_sensor:
      # Use your charger's plugged-in sensor; with a status sensor instead, test for its exact "no car" state,
      # e.g. for a Zappi's plug status: has_value('sensor.your_charger_status') and not is_state('sensor.your_charger_status', 'EV Disconnected')
      - name: "Car 0 plugged in"
        state: "{{ is_state('input_select.car_on_charger', 'Car 0') and is_state('binary_sensor.your_charger_plugged_in', 'on') }}"
      - name: "Car 1 plugged in"
        state: "{{ is_state('input_select.car_on_charger', 'Car 1') and is_state('binary_sensor.your_charger_plugged_in', 'on') }}"
```

```yaml
  car_charging_now:
    - sensor.car_0_charging_power
    - sensor.car_1_charging_power
  car_charging_planned:
    - binary_sensor.car_0_plugged_in
    - binary_sensor.car_1_plugged_in
  car_charging_exclusive:
    - true
    - true
```

The `availability` lines matter with Octopus Intelligent: the [dispatch check](#checking-intelligent-dispatches-against-the-car) treats an unavailable sensor as no evidence, but a definite 0W as the car not charging.

With Octopus Intelligent, this works when each car is enrolled separately with its own **octopus_intelligent_slot** entry, and **octopus_intelligent_planned_slot** entry if you use one (see [below](#multiple-cars-with-octopus-intelligent-go-iog)).
With **octopus_automatic**, suspending or removing a car can move the other car to a different index (see [how Predbat picks which car goes in which slot](#how-predbat-picks-which-car-goes-in-which-slot-octopus_automatic)), so check that your `input_select` options still name the right car afterwards.
When only the charger is enrolled, its dispatches belong to the car whose **octopus_intelligent_slot** entry it is, normally car 0. While the other car is selected, the enrolled car reads 0W, so Predbat can cancel the dispatch - and with **switch.predbat_octopus_intelligent_ignore_unplugged** On it also reads as unplugged, so the dispatch is ignored. This recipe does not suit that setup.

### Multiple cars with Octopus Intelligent Go (IOG)

If you have **two or more EVs enrolled in Octopus Intelligent Go**, Predbat can track the scheduled dispatch slots for each car independently.

The recommended way is the [Octopus Energy direct](energy-rates.md#octopus-energy-direct) connection inside Predbat with **octopus_automatic** on (the default), which configures the IOG cars for you.
The direct connection also reads from your Octopus account whether each enrolled device is a car or a charger. That matters because the charge target means "charge to X%" for a car but "add X%" for a charger.
With the Octopus Energy integration, Predbat has to infer this from the attributes the integration provides.

Otherwise if using Bottle Cap Dave's Octopus integration then set **octopus_intelligent_slot**, **octopus_intelligent_smart_control**, **octopus_ready_time** and **octopus_charge_limit**
to lists with one entry per car in `apps.yaml`:

```yaml
  num_cars: 2

  car_charging_exclusive:
    - True
    - True

  octopus_intelligent_slot:
    - 'binary_sensor.octopus_energy_{{DEVICE_ID_CAR1}}_intelligent_dispatching'
    - 'binary_sensor.octopus_energy_{{DEVICE_ID_CAR2}}_intelligent_dispatching'

  octopus_intelligent_smart_control:
    - 'switch.octopus_energy_{{DEVICE_ID_CAR1}}_intelligent_smart_charge'
    - 'switch.octopus_energy_{{DEVICE_ID_CAR2}}_intelligent_smart_charge'

  octopus_ready_time:
    - 'time.octopus_energy_{{DEVICE_ID_CAR1}}_intelligent_target_time'
    - 'time.octopus_energy_{{DEVICE_ID_CAR2}}_intelligent_target_time'

  octopus_charge_limit:
    - 'number.octopus_energy_{{DEVICE_ID_CAR1}}_intelligent_charge_target'
    - 'number.octopus_energy_{{DEVICE_ID_CAR2}}_intelligent_charge_target'
```

Replace `{{DEVICE_ID_CAR1}}` and `{{DEVICE_ID_CAR2}}` with the actual device IDs shown in your Octopus Energy integration.
Each entry in the list corresponds to the matching car index (car 0, car 1, …).

**Only one car on IOG?** If you have `num_cars: 2` but only car 0 is enrolled in Octopus Intelligent Go, you do not need to provide a list.
Just keep the single-sensor config (or provide a one-entry list) and car 1 will be managed by Predbat-led charging instead:

```yaml
  num_cars: 2

  # Only car 0 uses IOG - a single entry is sufficient
  octopus_intelligent_slot: 'binary_sensor.octopus_energy_{{DEVICE_ID_CAR1}}_intelligent_dispatching'
  octopus_intelligent_smart_control: 'switch.octopus_energy_{{DEVICE_ID_CAR1}}_intelligent_smart_charge'
  octopus_ready_time: 'time.octopus_energy_{{DEVICE_ID_CAR1}}_intelligent_target_time'
  octopus_charge_limit: 'number.octopus_energy_{{DEVICE_ID_CAR1}}_intelligent_charge_target'
```

*Note:* The `octopus_slot_max` limit applies per Octopus account, not per car, so with two cars on IOG they share one daily allowance between them. Predbat shares it between all the cars with an `octopus_intelligent_slot` entry, so they are taken to be on the one account. It is used up by the cars' dispatches in time order, earliest first, whichever car each one is for, and counted in clock time: two cars given dispatches together from 13:00 to 16:00 use 3 hours of it, not 6.

#### How Predbat picks which car goes in which slot (octopus_automatic)

With **octopus_automatic** set to True, Predbat wires the car slots itself from the devices your Octopus account
reports as live. Devices that Octopus reports as suspended are skipped, and the remaining devices are assigned to
car slots in a fixed order, so the same set of cars always produces the same car indexes.

Slots are re-packed when a car goes away, so removing or suspending a car can move the cars after it up an index -
for example if car 0 is removed, the car that was car 1 becomes car 0. `num_cars` is never reduced automatically, so
the now-unused slot at the end simply falls back to Predbat-led charging. If you set per-car options in `apps.yaml`
(**car_charging_battery_size**, **car_charging_limit**, **car_charging_exclusive**) or use manual SoC entry, check
they still line up after adding or removing a car.

Predbat re-checks this on every device poll (roughly every 2 minutes) and re-wires the slots if the set of live,
non-suspended devices changes - for example when you enrol a second EV, remove one, or suspend one car in favour of
another. You do not need to restart Predbat for a change made in the Octopus app to be picked up. Each re-wire is
logged as:

```text
OctopusAPI: Live intelligent devices changed from [...] to [...], reconfiguring car slots
OctopusAPI: Car slots wired to intelligent devices [...]
```

To confirm which car slot is actually following IOG, look for the per-car lines from the plan cycle:

```text
Car 0 using Octopus Intelligent, charging planned - charging limit ..., ready time ...
Car 0 using Octopus Intelligent, no charging is planned
```

The earlier `Cars {n} charging from battery ... smart ... max_price ...` line is **not** the IOG state. It is printed
during configuration read, before any Octopus dispatch data is merged, and reports the Predbat-led car charging
settings (`car_charging_plan_smart`, `car_charging_plan_max_price`). It shows those settings as configured (for example `max_price: 0.0p`)
even when IOG is working correctly, so do not use it to diagnose IOG linkage.

An excellent [worked example of setting up multiple car charging with Predbat](https://github.com/springfall2008/batpred/discussions/3001) is in the 'Show and tell' part of Predbat's GitHub.

## EV chargers

<a id="ohme-car-charger-direct-integration"></a>
<a id="completed-slots-on-octopus-intelligent"></a>
<a id="which-car-charging-plan-predbat-shows"></a>
<a id="predbat-led-ohme-charging"></a>
<a id="ohme-charge-energy"></a>
<a id="wallbox-car-charger-direct-integration"></a>
<a id="hypervolt-car-charger-direct-integration"></a>
<a id="myenergi-zappi-direct-integration"></a>
<a id="givenergy-ev-charger-direct-integration"></a>
<a id="octopus-charge"></a>
<a id="givenergy-gateway-ocpp-ev-charger"></a>
<a id="predbat-starting-and-stopping-your-charger"></a>
<a id="octopus-intelligent-and-charger-control"></a>
<a id="restarts-and-charger-control"></a>
<a id="guest-charging"></a>

These sections have moved to their own page, [EV chargers](ev-chargers.md):

- [Ohme car charger direct integration](ev-chargers.md#ohme-car-charger-direct-integration)
- [Wallbox car charger direct integration](ev-chargers.md#wallbox-car-charger-direct-integration)
- [Hypervolt car charger direct integration](ev-chargers.md#hypervolt-car-charger-direct-integration)
- [myenergi Zappi direct integration](ev-chargers.md#myenergi-zappi-direct-integration)
- [GivEnergy EV charger direct integration](ev-chargers.md#givenergy-ev-charger-direct-integration)
- [Octopus Charge](ev-chargers.md#octopus-charge)
- [GivEnergy Gateway OCPP EV charger](ev-chargers.md#givenergy-gateway-ocpp-ev-charger)
- [Predbat starting and stopping your charger](ev-chargers.md#predbat-starting-and-stopping-your-charger)

## Car Charging Planning

There are two ways that Predbat can plan the slots for charging your car:

### Octopus-led charging

- **switch.predbat_octopus_intelligent_charging** - Turn this Home Assistant switch to On and Predbat will plan charging around the Intelligent Octopus slots, taking it into account for battery load and generating the slot information

- You should set the car's current SoC sensor, **car_charging_soc** in `apps.yaml` to point to a Home Assistant sensor that specifies the car's current % charge level to have accurate detection of when the car charging will be complete.
This should normally be a sensor provided by your car charger.
If you don't have this available for your charger then Predbat will assume the car's current charge level is 0%.

- If you set **car_charging_limit** in `apps.yaml` then Predbat can also know if the car's limit is set lower than in Intelligent Octopus.
If you don't set this Predbat will default to 100%.

- **octopus_charge_limit** and **octopus_ready_time** in `apps.yaml` are pre-configured with regular expressions to point to the appropriate sensors for your EV charger in the Octopus Energy integration.
These retrieve details of the charge limit and when the car will finish charging from your Octopus app settings.
Again, if you are using the Octopus Energy direct method for Predbat then these configuration lines are not required and should be commented out of `apps.yaml`.

- You can configure **car_charging_now** in `apps.yaml` to point to a Home Assistant sensor that indicates that the car is currently charging - an on/off sensor, or a charging power sensor.
Predbat then holds the house battery for the car while it charges, and checks the car really is charging during each dispatch - see [Checking Intelligent dispatches against the car](#checking-intelligent-dispatches-against-the-car).
It does not add an Intelligent slot or its cheap rate for a charge the Intelligent API hasn't reported - those come only from Octopus's dispatches.

- The switch **switch.predbat_octopus_intelligent_consider_full** (*expert mode*)
(default is Off) when turned On will cause Predbat to predict when your car battery is full and assume no further charging will occur.
This can be useful if Octopus does not know your car battery's state of charge but you have a sensor setup in Predbat (**car_charging_soc**) which does know the current charge level.
Slots your car won't need are also not trusted as low rate for the house battery: Octopus only bills a slot at the low rate when the car charges in it, so once Predbat expects the car to be full, the rest of that dispatch and any later daytime slots are planned at the normal rate.
The half hour in which the car is expected to finish stays low rate, as does any slot another car still needs and the overnight 23:30-05:30 rate, which is part of the tariff.

- The switch **switch.predbat_octopus_intelligent_ignore_unplugged** (*expert mode*) (default value is Off) can be used to prevent Predbat from assuming the car will be charging or that future extra low-rate slots apply when the car is unplugged.
This will only work correctly if **car_charging_planned** is set correctly in `apps.yaml` to detect your car being plugged in

- The switch **switch.predbat_octopus_intelligent_dynamic** (*expert mode*) (default value is On) checks each dispatch against whether your car is actually charging, and cancels the car's slots and the dispatch's cheap rate when it is not - see [Checking Intelligent dispatches against the car](#checking-intelligent-dispatches-against-the-car).
It is independent of **switch.predbat_metric_dynamic_load_adjust**.

- The switch **switch.predbat_octopus_intelligent_trust_slots** (*expert mode*) (default value is On) controls whether Predbat believes an Intelligent charging slot will happen before your car has actually been seen charging in it.
When On, every slot is trusted until the car is seen not charging in one (see [Checking Intelligent dispatches against the car](#checking-intelligent-dispatches-against-the-car)).
When Off, Intelligent slots are assumed not to happen: the car's charging is not predicted and a daytime slot's low rate is not used for the house battery, until the car is seen charging inside a slot.
From then on that slot and the later ones are trusted, until the car stops charging or the slot ends, after which the next slot has to be confirmed again.
The overnight 23:30-05:30 rate stays low either way, as that is part of the tariff.
Whether the car is charging is judged the same way as for **switch.predbat_octopus_intelligent_dynamic**. With neither **car_charging_now** nor the car inside the CT clamp, the car's slots can never be confirmed, and Predbat logs a warning.
It needs **switch.predbat_octopus_intelligent_dynamic** On, which does the checking; with that Off this switch has no effect and Predbat logs a warning.
It only applies when **switch.predbat_octopus_intelligent_charging** is On, as it acts on the car plan that Octopus Intelligent charging builds. With that Off, the Intelligent dispatch rates are used as before and Predbat logs a warning.

- Octopus often moves or withdraws a dispatch before it starts, so Predbat plans for that in its pessimistic PV10% scenario (weighted by **input_number.predbat_pv_metric10_weight**).
In that scenario, any part of a dispatch more than 30 minutes ahead that is cheap only because of the dispatch - not the fixed 23:30-05:30 off-peak - is assumed to go away.
The rest of the house then pays the peak rate for those minutes, and the battery is not held for the car, although the car's own charging is still costed at the dispatch rate so the two scenarios stay comparable.
The effect is that with a low battery Predbat may top it up in the first half hour of a dispatch, which is treated as certain, so that it can carry the house through to the fixed off-peak window if the rest of the dispatch disappears.
Once your car is charging in the dispatch (see **Charging the battery while the car is charging** below), the rest of that dispatch is no longer assumed to go away: if it did, Predbat would notice within a cycle (5 minutes).
Instead the house and battery pay the peak rate for 5 minutes of each half hour of it, and the car's own charging pays none of that, as the car stops with its dispatch.
This applies whether the dispatches come from the Octopus Energy integration or from Predbat's own Octopus connection.

- When a dispatch is withdrawn, the Octopus Energy integration's import rate sensor can keep showing its cheap rate for a while. Predbat puts those minutes back to your normal rate once no dispatch covers them, as long as it saw a dispatch covering them before.
Nothing is changed while a car is charging, as Octopus briefly lists no dispatches while it re-plans a running charge. With **switch.predbat_octopus_intelligent_dynamic** Off the half hour in progress is left alone too, as the car may have charged in it before the dispatch was withdrawn.

- Let the Octopus app control when your car charges.

#### Checking Intelligent dispatches against the car

Octopus Intelligent tells Predbat when it plans to charge your car (its *dispatches*), and Predbat treats those times as cheap for the house battery too - it may charge the battery then, or hold it back for the car.
But a dispatch does not always happen: the car may be full, asleep or unplugged, or Octopus may change its plan. Octopus may also bill a dispatch the car does not use at the full rate.
**switch.predbat_octopus_intelligent_dynamic** (*expert mode*, On by default) makes Predbat check that the car really is charging during a dispatch, and stop relying on the dispatch when it is not.
It only applies to Octopus Intelligent charging (**switch.predbat_octopus_intelligent_charging** On); slots Predbat plans itself (Predbat-led charging) are never checked.

Octopus only confirms a dispatch as completed some time after it has run, typically 15 to 60 minutes later.
Until then Predbat keeps the dispatch rate on each half hour the dispatch ran in, unless the check above cancelled it, so today's cost does not jump up after each half hour of charging and fall back later.
A half hour Octopus has still not confirmed after 90 minutes goes back to your normal rate.
If Octopus withdraws a dispatch in the half hour it started in, before the car has been seen charging in it, that half hour goes back to your normal rate at the next update once the car shows it is not charging (**car_charging_now**, or the house load when the car is inside the CT clamp), as Octopus will not bill it cheap.
With the house load from GE Cloud and `ge_cloud_status_poll_minutes` above 5, this waits for a load reading taken after the car stopped, so it can take up to one poll interval longer.
At 30 minutes the reading falls in the next half hour, so without a **car_charging_now** sensor the withdrawn half hour stays at the dispatch rate until the 90-minute limit above.

With the Octopus component, Predbat also reads what Octopus says the device is doing:

- **Smart charge in progress**: if the car is charging (from **car_charging_now**) in a half hour Octopus has no dispatch listed for, that half hour is kept at the dispatch rate as well.
  Octopus starts charging as soon as the car is plugged in, but only lists that first half hour once it has completed, an hour or so later.
  Octopus also answers with no planned dispatches for a few minutes while it re-plans a charge in progress, so Predbat keeps the last plan it had for up to 10 minutes.
- **Unplugged, or smart control off**: Octopus is not dispatching anything, so Predbat ignores any planned dispatches Octopus still lists.
- **Boosting**: a boost is billed at the full rate and Octopus lists it as a boost, so it is never treated as cheap.

**Setting it up**

Point **car_charging_now** in `apps.yaml` at a sensor that shows the car charging.
If you use `ohme_automatic`, `myenergi_automatic`, `wallbox_automatic` or the Predbat gateway with `gateway_evc_automatic`, this is already done for you.
It can be an on/off sensor (matched against **car_charging_now_response**), or a charging power sensor in W or kW, where 500W or more counts as charging - useful for chargers such as Wallbox that have no "charging" sensor:

```yaml
  car_charging_now:
    - sensor.wallbox_portal_charging_power
```

A status sensor works too, as long as its state while charging is one of the **car_charging_now_response** values. For example a myenergi Zappi's plug status, from the Home Assistant myenergi integration, reads `Charging`, which the default list accepts:

```yaml
  car_charging_now:
    - sensor.myenergi_zappi_XXXXXXXX_plug_status
```

If you set **car_charging_now_response** yourself, keep `charging` in it, and the values your other cars' sensors use: the one list covers every car.
With `myenergi_automatic`, Predbat already points **car_charging_now** at the Zappi's charging power, so leave it unset.

If the sensor's state never matches, Predbat never sees the car charging, so it cancels every dispatch the car is in, even while the car charges.

Without **car_charging_now**, if your car is inside the CT clamp (**switch.predbat_car_energy_reported_load** On), Predbat uses the house load instead - slower and less certain, as other appliances also move it.
With neither, nothing is checked.

**How Predbat decides**

Octopus schedules dispatches to the minute, and Predbat checks them against their real start and end times. Back-to-back dispatch slots count as one dispatch.

| Evidence | A "not charging" reading counts... | Slots cancelled, at the earliest |
|---|---|---|
| **car_charging_now** | from 3 minutes into the dispatch, while the car and charger wake up, and it must last 2 minutes | 5 minutes after the dispatch starts |
| House load | only for a 5-minute load reading taken entirely inside the dispatch, and two in a row must be too low for a car to be charging | 10 minutes after the dispatch starts |

The house load is too low for a car to be charging when it is under 85% of **car_charging_threshold** (5.1kW with the default of 6kW).
Where **load_power** is set in `apps.yaml`, the live load has to be under that figure as well as the 5-minute reading: the 5-minute reading lags a car that is still ramping up,
and an inverter whose data arrives late, so on its own it can read low while the car is charging at full power.
A low 5-minute reading with a live load that is not low, or is unavailable, is ignored - it neither cancels the slots nor brings them back.

A reading that shows the car charging counts straight away, and an "unknown" or "unavailable" sensor is ignored rather than taken as not charging.
With more than one car, any car's **car_charging_now** showing charging counts for all of them. Octopus links a dispatch to one car, but Predbat cannot tell which charger that car is plugged into: with two Zappis, `myenergi_automatic` numbers them by serial, not by which one Octopus controls.
With **car_charging_now**, Predbat checks the sensor every 15 seconds between plan updates, so it reacts within seconds of these times.

**Very short dispatches**

Octopus sometimes issues dispatches only a minute or two long, which the car is unlikely to charge in.
A dispatch shorter than 5 minutes is never treated as cheap for the house, and does not use up any of the day's low-rate allowance (**octopus_slot_max**), unless Predbat sees the car charging during the half hour it falls in. Then that whole half hour is cheap.
A **car_charging_now** reading in the first 2 minutes of a half hour normally does not count, because the sensor can still show a car that stopped just before the boundary. The exception is a charge Predbat saw start since the half hour began: **car_charging_now** read not charging, then charging, with the not charging reading taken since the half hour began or no more than a minute before the charging one. That counts at once, so a dispatch only a minute or two long at the start of a half hour can still be confirmed. Predbat reads the sensor every 15 seconds and on each plan update, which usually includes one at the start of the half hour. With several cars, any car seen starting counts, although between plan updates only a car with its own **car_charging_now** is checked. Otherwise the 2 minutes apply: just after a restart, when the last not charging reading was before the half hour and more than a minute before the charging one, or when Predbat first read charging before the half hour began. A plan update that runs past the end of a very short dispatch can also mean the start is not seen in time.
That check needs **switch.predbat_octopus_intelligent_dynamic** On. It also needs a **car_charging_now** sensor, because the house-load check needs a whole 5 minutes inside the dispatch.
Without one, very short dispatches always stay at the normal rate.
The car's own plan still includes them, priced at the normal rate.
This does not apply when **intelligent_dispatch_billing** is `window`, where the supplier bills every dispatch half hour cheap whether or not the car charges.
This only covers the dispatches Predbat prices itself. If your import rates come from the Octopus Energy integration and the integration has already lowered the rate for a short dispatch, Predbat leaves that rate as it is.

**What happens when the car is not charging**

- That dispatch slot and every later one for the car are cancelled: Predbat no longer holds the battery for the car ("Hold for car"), no longer predicts the car's load, and no longer uses the dispatch's cheap rate for the house battery. The overnight 23:30-05:30 rate stays cheap, as that is part of the tariff.
- If the car was seen charging earlier in the same half hour (for example it finished its planned kWh early), the house keeps the cheap rate until the end of that half hour: once a dispatch has started, Octopus bills the whole half hour off-peak. Later half hours of the dispatch lose it as above. A **car_charging_now** reading only counts for this from 2 minutes into the half hour, as the sensor can still show charging for a car that stopped just before it. The exception is a charge Predbat saw start since the half hour began (see **Very short dispatches** above). Without **car_charging_now**, this needs car load over the last 5 minutes. With **car_charging_energy** set, only that counts, at 500W or more as for a **car_charging_now** power sensor, so a cooker, hot tub or a heat pump in **load_exclude_energy** never does. Without it, the house load stands in: it must reach **car_charging_threshold** after any [load_exclude_energy](apps-yaml.md#excluding-other-loads) loads are taken off. **car_charging_energy** is summed over all its chargers, so with several cars any car charging confirms the half hour, as the house load did.
- This is remembered across a Predbat restart, as is which cars are currently cancelled, so restarting part-way through a dispatch does not lose the kept half hour or briefly trust a slot the car has stopped charging in.
- The slots come back as soon as the car starts charging again, or the dispatch ends.
- Cancelled slots are still shown in the car column of the plan with a question mark after the kWh (e.g. **3.5?**), so you can see the car's schedule even though the plan is not counting on it.
- The log shows `Octopus Intelligent: car 0 is in a dispatch but not charging, cancelling its slots`, and later `Octopus Intelligent: car 0 slots resumed`.

For example, Octopus dispatches the car from 15:55 to 16:01 but the charger reports 0W throughout:

| Time | What Predbat does |
|---|---|
| 15:55 | The dispatch starts. Too early to judge - the car may still be waking up. |
| 15:58 | Still 0W, 3 minutes in: Predbat starts timing. |
| 16:00 | Still 0W after 2 more minutes: the slots are cancelled, the battery hold is released, and the dispatch's cheap rate is dropped. |
| 16:01 | The dispatch ends, and the car's next dispatch is trusted again as normal. |

**Only trusting slots once the car charges**

**switch.predbat_octopus_intelligent_trust_slots** (*expert mode*, On by default) reverses this check when turned Off: Intelligent slots are assumed *not* to happen until the car is seen charging inside one, see below.

**If nothing is ever cancelled**

- Check **switch.predbat_octopus_intelligent_dynamic** is On (you need expert mode to see it).
- Check **car_charging_now** names a real sensor, e.g. `sensor.wallbox_portal_charging_power`, not a fixed value like `off` - or that your car is inside the CT clamp.
- Check **switch.predbat_octopus_intelligent_charging** is On, so Predbat builds the car plan from the Octopus dispatches.
- Look in the log for `Octopus Intelligent: car` lines. If there are none while the car sits idle in a dispatch, the check is not running. Note that the `Dynamic load last period ...` line is written every cycle whatever these settings are, so it does not show the check is running.

**If a dispatch is cancelled while the car is charging**

The log shows `car 0 is in a dispatch but not charging, cancelling its slots` although the car is charging. Predbat is not reading **car_charging_now** as charging:

- Look at the sensor's history in Home Assistant while the car charges. If it shows a status such as `Charging`, check that value is in **car_charging_now_response**. A `car_charging_now_response` list you set in `apps.yaml` replaces the default, so it must include `charging` itself.
- The log's `Cars ... charging_now [False]` line shows what Predbat made of the sensor each cycle.
- A charging power sensor (500W or more counts as charging) avoids matching status text altogether.

**Charging the battery while the car is charging**

A dispatch is only cheap while the car really charges in it, and the car could be unplugged at any time, so the half hour it is charging in now is the one certain part of the dispatch.

While your car is in a dispatch that has not been cancelled (the same check that marks cancelled slots with a **?**), and topping up the battery in the dispatch would cost the same as waiting for your fixed off-peak window, Predbat now prefers the dispatch, earliest half hours first. With **switch.predbat_octopus_intelligent_trust_slots** Off this only starts once the car has been seen charging. For example, with a dispatch from 19:00 and off-peak from 23:30, the battery charges at 19:00 rather than waiting, so the house is covered if the car is unplugged at 20:00.

- This only breaks ties: it never changes the predicted cost, and a cheaper slot later on still wins.
- It does not apply to a dispatch inside your fixed off-peak window, which carries no such risk.
- While the car charges, the pessimistic PV10% scenario charges only 5 minutes of each later half hour of the dispatch at the peak rate, instead of assuming it all goes away. Where the battery would otherwise power the house through the dispatch and refill after 23:30, Predbat may instead keep it full and let the house use the dispatch rate, which saves the battery's charge and discharge losses. When the fixed off-peak window can fill the battery anyway, waiting for it still costs slightly less, so Predbat still waits.
- The log shows `Octopus Intelligent: car charging in its dispatch, preferring battery charge in the run to ...`, and Predbat replans straight away when this starts.

#### Reading the dispatch timeline in the logs

When Octopus Intelligent charging is active Predbat writes a diagnostic line to the log each cycle
showing how your dispatch slots have changed over time. It is purely informational - nothing in the
plan depends on it - but it is the quickest way to see whether Octopus has moved or withdrawn a slot
Predbat was relying on:

```text
Octopus: Dispatch timeline car 0 @ 09-13 18:00:00 [-4h..+24h]: -----P--|....p.......................... soc 12.4/40.0kWh plugged
```

Each character covers 30 minutes, running from 4 hours in the past to 24 hours ahead, and the `|`
marks now - so everything left of it has already happened. The characters are:

| Symbol | Meaning |
|--------|---------|
| `.` | Nothing scheduled, at a normal (expensive) import rate |
| `-` | Nothing scheduled, but this is a cheap slot - normally the overnight off-peak session |
| `?` | The import rate for that block is not known yet (rates are still being fetched) |
| `p` | A planned (provisional) dispatch slot |
| `s` | A slot Octopus has started |
| `c` | A completed slot |
| `P` `S` `C` | UPPERCASE means Predbat's own plan is charging in that slot too |
| `I` | Predbat plans to import here on a cheap rate, with no dispatch slot |
| `X` | Predbat plans to import here at a normal rate, with no dispatch slot |

The case distinction is the useful one. A lowercase `p` that vanishes costs nothing because Predbat
was not relying on it, whereas an uppercase `P` that disappears before reaching the `|` column is a
charge Predbat had committed to and will now not get - so the slots worth worrying about are the
ones that shout.

`X` is the one to watch for. Every block where Predbat plans to import shows as exactly one of
`P`/`S`/`C` (inside a dispatch slot), `I` (cheap rate, no slot) or `X` (normal rate, no slot). When
Octopus withdraws a slot Predbat had committed to, the dispatch letter disappears but the import
does not - so the stripe turns from `P` into `I` or `X` instead of vanishing, and an `X` trail
means Predbat is planning to import at full price where it expected a dispatch.

The end of the line shows the car's current SoC and target, and whether the car is plugged in
(`plugged` / `unplugged`, from the **car_charging_planned** sensor in `apps.yaml`). An unplugged car
with planned slots is normal - Octopus still publishes the schedule - but an unplugged car is also
the usual explanation for a plan that never charges.

Lines are written every 30 minutes, plus immediately whenever the timeline changes - a change-driven
line is marked with a trailing `*`. Because every line is the same width and aligned to the same
30-minute grid, stacking them in a monospace viewer shows each dispatch drifting one column left per
line, so a withdrawn slot appears as a stripe that stops before it reaches `|`.

### Predbat-led charging

Here Predbat plans and can initiate the car charging based upon the upcoming low import rate slots

- Ensure **car_charging_limit**, **car_charging_soc** and **car_charging_planned** are set correctly in `apps.yaml` to point to the appropriate sensors from your EV (see [Car charging config in apps.yaml](#configure-appsyaml-for-your-car-charging))

- Check (and if necessary add) the sensor response value from the sensor configured in **car_charging_planned** that is returned when the car is 'plugged in and ready to charge' is in the list of **car_charging_planned_response** values
configured in `apps.yaml`

- If your car does not have a state of charge (SoC) sensor (**car_charging_soc** is not set in `apps.yaml` for that car) but its charger has an energy sensor (**car_charging_energy**)
and a plugged-in sensor (**car_charging_plugged** - **car_charging_planned** is not enough), Predbat tracks the car's SoC in kWh in **input_number.predbat_car_charging_manual_soc_kwh** (for car 0) itself.
Without both sensors the car is planned from empty each time, as Predbat would have no way to tell when the car stops charging or is unplugged.<BR>
To track the SoC in any other case - a car with no sensors at all, or one whose SoC sensor you would rather not use - turn on **switch.predbat_car_charging_manual_soc** (for car 0).
If you do have a car SoC sensor and leave the switch off, Predbat shows its reading (in kWh) in **input_number.predbat_car_charging_manual_soc_kwh** and changing it there has no effect;
turning the switch on then starts the manual SoC from the sensor's last reading.<BR>
For multiple cars, use **switch.predbat_car_charging_manual_soc_1/2/3** and **input_number.predbat_car_charging_manual_soc_kwh_1/2/3** for cars 1, 2, and 3 respectively.<BR>
Set the value to the car's current charge level before charging. Predbat then keeps it up to date:
    - If **car_charging_energy** is set for the car in `apps.yaml` Predbat adds the energy the charger's history shows (less **input_number.predbat_car_charging_loss**),
    but no more than the car could have taken at **car_charging_rate** (plus 10%), so a glitch in the charger's energy counter cannot fill the car.
    With more than one car, **car_charging_energy** must be a list with the cars' chargers first, in car order. A single sensor is used for car 0 only.
    - Otherwise Predbat adds the charge it planned for the car during each charging slot - unless **car_charging_now** is set and reports that the car is not charging.
    - The plan never uses more than the car's battery size or less than zero, whatever value is entered. The value itself is kept as entered or counted, as the battery size Octopus Intelligent reports can be larger than the configured one.
    - If **car_charging_plugged** is set to a sensor for the car in `apps.yaml` the value is reset to 0 when the sensor goes from plugged in to unplugged
    and stays unplugged for 10 minutes, ready to be set again when the car is next plugged in. The wait means a charger that briefly reads unplugged while it reconnects does not reset it. A sensor that becomes unavailable does not reset it, and a value you enter while the car is unplugged is kept.
    **car_charging_planned** never resets it, as many chargers turn it off when a charge finishes with the car still plugged in.
    - Without **car_charging_plugged** the value is reset to 0 once the car has been idle for 12 hours - no value entered, no charge counted or planned, and **car_charging_now** (if set) not reporting charging.
    - A value you enter is the new starting point: energy is counted from when you entered it.
    - Predbat publishes where it has got to as **sensor.predbat_car_manual_soc_tracked** (`_1`, `_2`... for further cars): the tracked kWh, with the time energy is counted from (`since`), the kWh already added since then (`counted`), the last plugged-in reading (`plugged`), when a pending unplug was first seen (`unplugged_since`) and when the car was last active (`active`) as attributes.
    It reads this back when it restarts, so charging or unplugging while Predbat is restarting is still counted.<BR>
NB: **input_number.predbat_car_charging_manual_soc_kwh** must be set to the current kWh value of your car battery NOT a percentage SoC figure
otherwise, Predbat won't know how much energy there currently is in the battery.<BR>
NB2: If you have **car_charging_soc** set and working for your car SoC sensor in `apps.yaml`, leave **switch.predbat_car_charging_manual_soc** Off as otherwise the car SoC sensor will be ignored

- Ensure **switch.predbat_octopus_intelligent_charging** in Home Assistant is set to Off

- Set **input_number.predbat_car_charging_rate** to the car's charging rate in kW (e.g. 7.5 for 7.5kW)

- If you have more than one car then **input_number.predbat_car_charging_rate_1** will be the second car etc.
To set the starting values in `apps.yaml` instead, use either a key per car (`car_charging_rate: 11.0` and `car_charging_rate_1: 7.4`) or one list with an entry per car (`car_charging_rate: [11.0, 7.4]`).
As with any Predbat setting these are only the initial values, once the input_number exists in Home Assistant its value is what Predbat uses.

- Set **select.predbat_car_charging_plan_time** to the time you want the car charging to be completed by

- **switch.predbat_car_charging_plan_smart** (On by default) makes Predbat use the cheapest slots before the charge-by time.
When disabled (turned Off) all low-rate slots will be used in time order, so the car starts charging in the first low-rate slot after it is plugged in, even when cheaper slots come later.
Low-rate slots are time periods where the import rate is below the threshold determined by **input_number.predbat_rate_low_threshold** (*expert mode*).
By default this threshold is calculated automatically based upon future import rates - see [Battery margins and metrics options](customisation.md#battery-margins-and-metrics-options) for details of configuring this threshold.

- You can set **input_number.predbat_car_charging_plan_max_price** if you want to set a maximum price in pence per kWh to charge your car (e.g. 10p).
If you set this to zero, this feature is disabled, and all low-rate slots will be used.
This may mean you need to use expert mode and change your low-rate threshold (**input_number.predbat_rate_low_threshold**) to configure which slots should be considered if you have a tariff with more than 2 import rates (e.g. Flux)

- You can set **car_charging_now** in `apps.yaml` to a sensor that reports the car charging, so Predbat holds the house battery while it charges - including a charge you start by hand.
It never adds a charging slot, so it cannot keep **binary_sensor.predbat_car_charging_slot** (and your automation) on.

- Predbat will set **binary_sensor.predbat_car_charging_slot** when it determines the car can be charged; you will need to write a Home Assistant automation based upon this sensor to control when your car charges.

A sample automation to start/stop car charging using a Zappi car charger and the [MyEnergi Zappi integration](https://github.com/CJNE/ha-myenergi) is as follows,
this should be adapted for your charger type and how it controls starting/stopping car charging:

```yaml
alias: Car charging
description: "Start/stop car charging based upon Predbat determined slots"
triggers:
  - trigger: state
    entity_id:
      - binary_sensor.predbat_car_charging_slot
actions:
  - choose:
      - conditions:
          - condition: state
            entity_id: binary_sensor.predbat_car_charging_slot
            state: "on"
        sequence:
          # commands to turn on your car charger, e.g.
          - action: select.select_option
            data:
              option: Fast
            target:
              entity_id: select.myenergi_zappi_charge_mode
      - conditions:
          - condition: state
            entity_id: binary_sensor.predbat_car_charging_slot
            state: "off"
        sequence:
          # commands to turn off your car charger, e.g.
          - action: select.select_option
            data:
              option: Stopped
            target:
              entity_id: select.myenergi_zappi_charge_mode
mode: single
```

Note: [Multiple cars](car-charging.md#multiple-electric-cars) can be planned with Predbat.

## Opportunistic solar (sun-following) charging

If you charge your car opportunistically from solar surplus using an **external charger or app** (for example [EVCC](https://evcc.io/) or another solar diverter),
Predbat does not control the car - the external app does. In that situation you do not want Predbat to plan grid/low-rate charging slots for the car,
but you *do* want Predbat's forecast to reflect that the daytime solar surplus is going into the car instead of into the home battery or to export.
Without this, Predbat's home battery forecast is too optimistic on exactly the sunny days when the most solar is diverted to the car.

The `car_charging_solar` mode models this behaviour. It is **modelling only**: Predbat reflects the diverted energy in its forecast but never commands the car.
It generalises the iBoost solar diversion logic to the car loadpoint, without the iBoost power cap, so it works at the full charge power of a 3-phase charger.

This works with **any** charger that follows the surplus itself - a Zappi in ECO+, a Wallbox in Eco-Smart, an Easee, a go-e, EVCC, or a Home Assistant automation
of your own. It does not need the [evcc component](components-chargers.md#evcc-ev-charger-evcc): the settings below are ordinary `apps.yaml` keys, and evcc simply fills
them in for you when you use it. Set them by hand and the model behaves identically.

When enabled for a car:

- Predbat plans **no** grid/low-rate slots for that car while `car_charging_planned` is off. With your own sensor that usually means
  while the car is away: a plugged-in car is planned as normal, to `car_charging_limit` by its ready time. With the
  [evcc component](components-chargers.md#evcc-ev-charger-evcc) `car_charging_planned` is on only while evcc has a charging plan, so a car without one takes the solar surplus alone.
- In the forecast, the car takes the PV surplus that is left **after the house load is served** (it does not steal PV from the house), so the home battery SoC and
  export are lower on sunny days, and the modelled car SoC rises towards its limit.
- The diversion is bounded by the available PV surplus, the configured power band, the remaining car capacity up to its solar limit, and a home battery SoC threshold.

Configuration (all per-car, set in `apps.yaml` unless noted):

- **switch.predbat_car_charging_solar** - one switch per car in Home Assistant (`_1`, `_2`, … for further cars), default off. Turns on the solar diversion model, and drops that car's grid slots while `car_charging_planned` is off (see above). It is a switch rather than an apps.yaml key so the model can be turned off without editing YAML and restarting.
- **car_charging_plugged** - optional sensor per car indicating the car is plugged in across the forecast horizon. If not supplied it falls back to **car_charging_now**.
  This is needed because "charging now" says nothing about future daylight slots.
- **car_charging_solar_max_power** - maximum diversion power in kW. Defaults to the configured **car_charging_rate** and is uncapped (3-phase chargers can exceed the rate slider limit).
- **car_charging_solar_min_power** - minimum power in kW before the charger will start diverting (e.g. 3-phase 6A is about 4.1kW). Below this surplus, no solar is diverted.
- **car_charging_solar_power_step** - optional discrete charge-power step in kW (default 0 = continuous). Real chargers only switch in whole current steps
  (1A on a 3-phase charger is about 0.69kW), so they charge at the largest discrete level at or below the surplus and leave a small remainder to the home battery/export.
  Set this to model that quantisation; leave at 0 to let the car follow the surplus exactly.
- **car_charging_solar_limit** - the SoC (%) the opportunistic solar charging fills the car to, **independent of the grid plan target** (`car_charging_limit`).
  Defaults to `car_charging_limit` when not set. With EVCC this is the loadpoint's limit SoC (its PV cap), while `car_charging_limit` is the departure plan target -
  capped by that same limit, since EVCC stops there whether the charge came from the sun or the grid.
- **input_number.predbat_car_charging_solar_min_soc** - home battery SoC threshold (%) in Home Assistant. The car only takes solar once the home battery is above this level,
  so the home battery is charged first. Default 0%. It applies to both the forecast and the decision Predbat publishes, so a charger following
  **sensor.predbat_car_charging_mode** stops diverting below it as well - see the `home_battery_low` reason above. This is yours to set for any charger - with the [evcc component](components-chargers.md#evcc-ev-charger-evcc) and
  `evcc_automatic` on it is taken from evcc's own `prioritySoc` instead, which means the same thing, so the two cannot drift apart. Even then it is only written when
  the value in evcc changes, so adjusting it in Home Assistant is not undone on the next poll.

### Setting it up by hand

A worked example for a 3-phase 6-16A charger that diverts surplus on its own, charging one car to 80% from the sun while a plan still guarantees the departure target:

Turn on **switch.predbat_car_charging_solar** in Home Assistant first, then describe the charger in apps.yaml:

```yaml
  # Needed to know about future daylight hours - "charging now" says nothing about this afternoon
  car_charging_plugged:
    - 're:binary_sensor.myenergi_zappi_[0-9a-z]+_plug_status'
  car_charging_solar_max_power:
    - 11.0    # 3-phase 16A
  car_charging_solar_min_power:
    - 4.1     # 3-phase 6A - below this the charger will not start
  car_charging_solar_power_step:
    - 0.69    # 1A on 3 phases
  car_charging_solar_limit:
    - 80      # the PV cap, independent of the car_charging_limit departure target
```

Three of those numbers decide how closely the model tracks reality, so it is worth getting them from the charger's own settings rather than estimating:

- **car_charging_solar_min_power** too low models a diversion that never happens; too high and real diversions are missed.
- **car_charging_solar_power_step** left at 0 makes the model follow the surplus exactly, which slightly over-estimates on a day of moving cloud - a real charger
  switches in whole current steps and leaves the remainder to the battery or export.
- **input_number.predbat_car_charging_solar_min_soc** should match whatever "home battery priority" setting the charger has, or model and reality diverge
  exactly around midday.

What the model does *not* capture is hysteresis: it follows the surplus every 5 minute step, while a real charger usually waits a few minutes before starting and
stopping so it does not flip back and forth under moving cloud. On a settled sunny day that makes no difference; on a showery one the model diverts a little more
than the charger actually does.

The cheapest way to calibrate is to let it run for a couple of sunny days and compare the green car column on the plan against what `car_charging_energy` actually
recorded. If the model sits high, `car_charging_solar_min_power` or `car_charging_solar_power_step` is usually set too low.

On the [Predbat plan](predbat-plan-card.md), the car column is **green** for every slot where the charger is free to divert
solar - the car is plugged in, there is PV, it has room below its solar limit and the export is not worth more - as opposed
to yellow for planned grid charging. The figure is what Predbat expects the car to take, and a green slot showing `0` is
meaningful: the charger may divert, but the surplus is too small to start it (see **car_charging_solar_min_power**). That is
deliberately distinct from a slot with no sun at all, which stays blank.

### Selling the surplus instead of putting it in the car

Diverting PV to the car is not free: its opportunity cost is the export income you give up. Per kWh delivered to the
car battery the solar route costs `export_rate / car_charging_loss` and the grid route costs `import_rate / car_charging_loss`,
so the charging loss cancels and the comparison is simply **the export rate now against the cheapest import available
before the car has to be ready**. When exporting pays better, the surplus should be sold and the car charged from the
cheap slot instead. Which way round that falls changes with the season: in summer a cheap night rate rarely beats the
export price, while in autumn and winter it often does.

- **switch.predbat_car_charging_solar_export_smart** (default Off) makes Predbat work this out every cycle. When On,
  solar is only diverted while the export rate is at or below the cheapest import rate between now and
  **select.predbat_car_charging_plan_time**. A fixed threshold would have to be re-tuned every time rates move; this
  does not.

The decision is published per car as **binary_sensor.predbat_car_charging_solar_slot** (`_1`, `_2`, … for further cars),
with the current export rate, the threshold and a `reason` as attributes. It is On when the surplus should go to the car
and Off when it should be sold.

### The charging mode

Rather than leaving you to combine that sensor with **binary_sensor.predbat_car_charging_slot**, Predbat publishes the
decision itself as **sensor.predbat_car_charging_mode** (`_1`, `_2`, … for further cars), with a `reason` attribute
saying why. This is what an external charger should follow - a Home Assistant automation driving any charger can read
this sensor and get the full behaviour. The [evcc component](components-chargers.md#evcc-ev-charger-evcc) acts only on the two
rows marked below: evcc already does the rest itself, and Predbat leaves those to it rather than overwriting a mode you
chose.

| Mode | `reason` | Meaning |
|---|---|---|
| `now` | `grid_slot` | Predbat has planned a grid slot to hit your target - charge at full rate (evcc: borrowed as `now`) |
| `solar` | `solar` | Take the surplus, it is worth less exported than the charge it displaces |
| `solar` | `idle` | Nothing planned and the car is not plugged in - keep following the sun |
| `off` | `export_better` | Sell the surplus instead; the car is charged from the planned cheap slots (evcc: borrowed as `off`) |
| `off` | `home_battery_low` | The home battery is below **car_charging_solar_min_soc** and nothing else is enforcing it, so Predbat does |
| `off` | `solar_disabled` | This car does not do solar charging (`car_charging_solar` is off) |

Solar is the **resting** state rather than off. Off is a decision - "do not charge from the surplus" - so it is
published only when it is meant: the export pays better, the home battery is below the priority level, or the car does no
solar charging at all. Not being plugged in is an absence, not a decision, and leaves the charger following the sun. The
reason to rest in solar is what happens when Predbat is *not* publishing - a charger left following the sun still
charges, where one left off would sit idle. A charger that keeps its own departure plan, evcc included, keeps it either
way: off stops it acting on the plan, it does not delete it.

`home_battery_low` keeps the published decision and the forecast in step. The forecast only diverts to the car once the
home battery is above **car_charging_solar_min_soc**, so below it the charger must not be told to follow the sun either -
otherwise it charges out of a battery the house still needs, from energy the plan has already spent elsewhere. Unlike
`export_better` this needs no departure plan behind it: below the priority level the surplus belongs in the home battery,
which is what the setting means, and the diversion resumes on its own once the battery climbs back above it.

It is only published where Predbat is what enforces the number. With evcc the value comes from evcc's own `prioritySoc`,
which evcc applies itself, so the charger has already stopped diverting and repeating the decision here would win nothing
while costing a needless loadpoint shutdown - Predbat leaves it alone. Set the number by hand for a plain charger, or a
Home Assistant automation reading the sensor, and Predbat enforces it. This is per car: with one car on evcc and a second
on a plain charger, Predbat still enforces the number for the second.

Safeguards, so the switch can never leave the car short:

- It only applies when there **is** a departure plan to fall back on (**car_charging_planned** is true). Without
  one there is no cheap charge planned, so refusing the solar would simply waste it and the diversion is left alone.
- The grid plan still guarantees **car_charging_limit** by the ready time, and because solar is applied before the
  planned grid charging in each step, any solar that *is* taken reduces what has to be bought.
- It is Off by default, so nothing changes unless you turn it on.

**Pairing with a departure plan:** if you also set a departure plan for the car (i.e. `car_charging_planned` is active), Predbat's normal planner still runs to guarantee the
departure target, *and* the solar diversion is modelled on top. The two SoC targets are independent: solar fills the car up to `car_charging_solar_limit` (the PV cap), while
the grid plan tops the car up to `car_charging_limit` (the departure target). So you can, for example, let solar charge to 60% opportunistically while a plan still guarantees
80% by departure, or let solar charge to 80% while the plan only guarantees 60% from grid - both are modelled correctly. Solar is always applied **before** the planned grid
charging in each step, so free solar is used first and the grid only covers the remainder, matching how EVCC keeps a plan while still soaking up any remaining solar.

### Cancelling a car slot for an export

Some exports are worth far more than charging the car at the same time, an Octopus saving session being the usual example.
With **switch.predbat_car_charging_from_battery** Off, Predbat never plans an export over a car charging slot.
Turn on **switch.predbat_car_charging_cancel_for_export** (default Off) to let the plan export over a car slot instead; the car then does not charge in that slot.

By default the cost of cancelling is high, so only an exceptional export, such as a saving session, wins.
If you would rather give up a car slot whenever the export rate is high, set **input_number.predbat_car_charging_cancel_export_rate** to the lowest export rate you want to cancel for, see [Cancelling for a high export rate](#cancelling-for-a-high-export-rate).

What a cancellation costs, with **car_charging_cancel_export_rate** at 0 (the default):

- The plan values the car energy given up as if it had to be bought back at 1.1 times the highest base import rate in the forecast, which leaves out saving sessions, free sessions, Intelligent dispatches and rate overrides.
A cancelled 10kWh slot with a 30p peak rate adds 10 x 33p = 330p to the plan's metric. The car no longer buying its 10kWh at the slot rate comes off the cost, so the export has to earn more than the difference.
With a 7p slot and a 30p peak that is about 26p for each kWh the car gives up, so a saving session wins and a normal export rate does not.
- Each cancelled slot is charged as if the car had charged at its full **car_charging_rate** for the whole slot, even when it was planned to take less: a 30-minute slot planned at 0.4kWh on a 7.4kW charger is charged as 3.7kWh.
- The extra 10% and this minimum stop a slot from being cancelled for nothing. Without them, a slot already at the peak rate, or one planned to take very little, cost almost nothing to give up, and the plan could cancel it with an export of almost nothing just to stop the battery holding for the car for the whole slot.
- Only the energy the car still has room for is counted: cancelling a slot in which a nearly full car would take 1kWh costs 1kWh at the buy-back rate.
- The charge is part of the plan's metric only. It never shows in the predicted cost.
- An Intelligent Octopus dispatch that is cancelled outside 23:30-05:30 is costed at the peak rate rather than the dispatch rate, see [Intelligent dispatches cancelled for an export](energy-rates.md#intelligent-dispatches-cancelled-for-an-export).

Which slots can be cancelled:

- Every car's slots, whoever plans them. A Predbat-led car's charger follows Predbat's own car plan, so leaving the slot out is enough.
For an Octopus Intelligent car something has to hold the charger off: Predbat does for the chargers it can, and for any other your own automation must; see [Holding the charger off](#holding-the-charger-off).
- A car on a charger whose integration has guest charging switched on is never cancelled, as it is someone else's car.
- A car that is already charged to its limit is never cancelled, as giving up its slot would cost the plan nothing and any export would do it. A charger already holding it off still holds it until the hold ends.
- An export that overlaps any part of a slot cancels the whole slot. Only a full export cancels: freeze export and idle windows never do.
- The optimiser's levels pass and freeze export never cancel a slot; the detailed passes that follow can. Freeze export is never planned over a car slot, as it would hold the battery without cancelling the slot.
- A slot added because **car_charging_now** reports the car charging with no slot planned is never cancelled, nor is a slot with no energy in it. Only the first 64 cancellable slots in the forecast can be cancelled.
- The decision is made afresh every time the plan is calculated, so a cancellation that stops being worth it falls away by itself. The exception is a car a charger is already holding off: the hold is kept until the end of its slot, and the plan treats every slot of that car ending by then as cancelled meanwhile.
A slot that runs on past the hold's end, for example a dispatch Octopus extends during the hold, is judged afresh like any other: the hold carries on into it only if the plan still exports over it, and otherwise ends on time so the car can charge.

What a cancellation looks like:

- **binary_sensor.predbat_car_charging_slot** (and **binary_sensor.predbat_car_charging_slot_1** etc. for further cars) leaves a cancelled slot out of its `planned` attribute and its `kwh` and `cost` totals, and lists it in a `cancelled_for_export` attribute instead, as a `start` and `end` in the same format as `planned`.
The sensor stays off during a cancelled slot, so a Predbat-led charger does not start, and a charger that can hold the car off reads the attribute to do so.
- **binary_sensor.predbat_car_charging_cancelled** (and **binary_sensor.predbat_car_charging_cancelled_1** etc. for further cars) is on from 5 minutes before one of the car's cancelled slots until its end, when Predbat's own holds start.
Its `cancelled_for_export` attribute lists the same windows, and `next_start` and `next_end` give the cancelled slot under way, or else the next one. It is the sensor to automate a charger Predbat does not control with.
- The sensor is also refreshed when new data is fetched, just before the plan is calculated. That refresh only keeps cancellations the plan has already made: a slot whose times have changed since, such as a dispatch Octopus has re-cut or extended, is listed in `planned` until the plan has looked at it again.
- The plan table shows the slot's car kWh as cancelled, with a "?".
- Predbat does not hold the house battery for the car during a cancelled slot, as the car is not charging.

#### Holding the charger off

Cancelling only helps if the car really does not charge. For a Predbat-led car that follows from the plan.
An Octopus Intelligent car is charged by Octopus, so the charger has to be held off for the cancelled slot.

| Charger | Predbat-led car | Octopus Intelligent car | Tested on real hardware |
| ------- | --------------- | ----------------------- | ----------------------- |
| Wallbox | the slot is left out of the plan | switched off OCPP, then paused; switched back at the end | Yes, with Octopus Intelligent |
| Ohme | the slot is left out of the plan, and the charger is held off as for an Octopus car | paused; resumed at the end only if Predbat paused it | No |
| Hypervolt | the slot is left out of the plan, and the charger is held off as for an Octopus car | stopped; let charge again at the end only if Predbat stopped it | No |
| myenergi Zappi | the slot is left out of the plan, and the charger is held off as for an Octopus car | set to Stopped; put back in its own mode at the end (Eco+ in place of Fast) | No |
| GivEnergy EV charger | the slot is left out of the plan | not used with Octopus Intelligent | n/a |
| Any other charger | your automation on **binary_sensor.predbat_car_charging_slot** | your automation on **binary_sensor.predbat_car_charging_cancelled** | n/a |

- Predbat holds a charger from 5 minutes before the cancelled slot until its end, whether or not Predbat-led control (`<charger>_control`) is on.
- Each charger needs its automatic configuration on, which is what ties the charger to its car: `ohme_automatic`, `hypervolt_automatic`, or `myenergi_automatic` with the Zappi (and myenergi also needs `myenergi_enable_controls`). Without it Predbat cannot hold that charger, but the car's slots are still cancelled, so treat it as a charger Predbat does not control and add the automation below.
- **Untested:** only the Wallbox has been tried with Octopus Intelligent on real hardware. For the Ohme, Hypervolt and Zappi it is not known whether Octopus overrides the stop during a dispatch, or whether it starts the charge again after the hand-back. Watch the first few cancellations, and please report how it went.
- **A charger Predbat does not control:** Predbat does nothing to it. With **car_charging_cancel_for_export** on, the plan still cancels the car's slots, so you must hold the charger off yourself, or the car charges anyway while the battery exports and the cancellation saves nothing. If you upgraded with the switch on and an Octopus Intelligent car on such a charger, add the automation or turn the switch off.

An automation for a charger Predbat does not control, pausing it during a cancelled slot:

```yaml
alias: Hold the car off for a Predbat export
triggers:
  - trigger: state
    entity_id: binary_sensor.predbat_car_charging_cancelled
actions:
  - if:
      - condition: state
        entity_id: binary_sensor.predbat_car_charging_cancelled
        state: "on"
    then:
      - action: switch.turn_off
        target:
          entity_id: switch.my_charger_charging
    else:
      - action: switch.turn_on
        target:
          entity_id: switch.my_charger_charging
mode: single
```

Replace `switch.my_charger_charging` with whatever pauses and resumes your charger. The sensor is updated each time the plan runs, every 5 minutes, and turns on 5 minutes before the cancelled slot so the charger is stopped before Octopus starts it.
While a slot is cancelled, Predbat does not take the car not charging as the Intelligent dispatch failing, so the car's later slots, and their cheap rate, are kept.

#### Cancelling for a high export rate

**input_number.predbat_car_charging_cancel_export_rate** (default 0) sets the lowest export rate, in pence per kWh, at which a car slot may be given up.
At 0 cancellation works as described above. Set above 0:

- A slot can be cancelled only if the export rate reaches the setting at some point from now to the end of the slot. A slot whose export rate stays below the setting is not cancelled, and no export is planned over it.
- A slot a charger is already holding off stays held until the hold ends, whatever the rate.
- The car's energy is counted as bought back later at the price of the dearest car slot that could be cancelled, plus 10%, or at your tariff's cheapest import rate if that is higher (never less than 0), rather than at 1.1 times the peak rate.
On a tariff where every car slot is at the cheap rate, cancelling a slot then costs the plan only that 10%: the car pays the cheap rate later instead of now.
- No slot is cheaper to cancel than to keep. The extra 10% also stops the plan cancelling a slot just to let the battery run the house during it. When car slots have different prices, the cheaper ones cost a little more to cancel.
- The plan still decides. A cancellation happens only when exporting the battery at that rate is worth more than keeping the charge, for example to cover the house through the evening peak.

For example, on Intelligent Octopus Go (7p) with the setting at 20p, a car slot under a 20p or higher export rate may be given up when the battery has charge to spare.
The car's energy is counted at 7.7p, and the car is then expected to charge in a later cheap slot.
A slot under a 15p export is not cancelled.

The setting stops at 0 because 0 turns it off, leaving the buy-back at 1.1 times the peak rate.
A small setting such as 1p lets any export that pays cancel a slot.

Bear in mind the plan assumes the car can always charge again later at the cheap rate. With the setting above 0 the car may miss charge it needs before it leaves, so it suits cars that are usually plugged in overnight.

## Charging from solar surplus

<a id="check-these-before-driving-a-load-from-it"></a>
<a id="example-automation"></a>
<a id="which-sensor-to-use"></a>

These sections have moved to their own page, [Charging from solar surplus](car-charging-solar.md):

- [Charging from solar surplus](car-charging-solar.md#charging-from-solar-surplus)

## Additional Car charging configurations

- **switch.predbat_car_charging_from_battery** - When set to On the car can drain the home battery, Predbat will manage the correct level of battery accordingly.
When set to Off home battery discharge will be prevented when your car charges, and all load from the car and home will be from the grid.
This is achieved by setting the battery discharge rate to 0 during car charging and to the maximum otherwise.
On inverters without a timed pause, the car hold does not set the discharge rate to 0 while the home battery is itself charging in a charge window, as a charging battery cannot feed the car.
The home battery can still charge from the grid/solar in either case. Only use this if Predbat knows your car charging plan,
e.g. you are using Intelligent Octopus or you use the car slots in Predbat to control your car charging.

  *Note:* If **switch.predbat_car_energy_reported_load** is set to Off (car outside the CT clamp), this setting has no effect as the battery cannot supply the car directly. Predbat will automatically treat the car as being supplied from the grid/export.

- **switch.predbat_car_charging_cancel_for_export** (default Off) - lets the plan export over a car charging slot, which cancels the slot, when the export is worth more than buying the car's energy back at the peak rate - see [Cancelling a car slot for an export](#cancelling-a-car-slot-for-an-export). For an Octopus Intelligent car on a charger Predbat does not control, automate the charger with **binary_sensor.predbat_car_charging_cancelled** - see [Holding the charger off](#holding-the-charger-off).
- **input_number.predbat_car_charging_cancel_export_rate** (default 0) - the lowest export rate, in pence per kWh, at which a car slot may be cancelled. Above 0, the car's energy is counted as bought back at about the car slots' own price - see [Cancelling for a high export rate](#cancelling-for-a-high-export-rate).

- **input_number.predbat_car_charging_loss** gives the percentage amount of energy lost when charging the car (load in the home vs energy added to the battery).
A good setting is 0.08 which is 8%.

- **switch.predbat_octopus_intelligent_dynamic** (default `true`) - cancels an Octopus Intelligent car's slots, and the dispatch's cheap rate, while the car is inside a dispatch but not actually charging, which releases the battery hold set by **switch.predbat_car_charging_from_battery** - see [Checking Intelligent dispatches against the car](#checking-intelligent-dispatches-against-the-car) above.
**switch.predbat_metric_dynamic_load_adjust** only adjusts the near-term load prediction from your current load; it does not affect car slots.

- See [Car charging filtering](#filtering-car-charging-energy-from-house-load) and [Planned car charging](#planned-car-charging)
for further car charging setup details.

## Car charging examples

<a id="example-ev-and-charger-setup"></a>
<a id="example-separating-car-charging-costs-for-multiple-cars"></a>

These sections have moved to their own page, [Car charging examples](car-charging-examples.md):

- [Example EV and charger setup](car-charging-examples.md#example-ev-and-charger-setup)
- [Example: Separating car charging costs for multiple cars](car-charging-examples.md#example-separating-car-charging-costs-for-multiple-cars)
