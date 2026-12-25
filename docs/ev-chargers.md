# EV chargers

Setting up the EV chargers Predbat connects to directly, and how Predbat starts and stops a charger. For the car charging settings that apply whatever your charger, see [Car charging](car-charging.md).

## Ohme car charger direct integration

Predbat can talk directly to the Ohme charger by configuring your Ohme account details in `apps.yaml`.

```yaml
  ohme_login: !secret ohme_login
  ohme_password: !secret ohme_password
  ohme_automatic: true
```

Keep your Ohme login and password in `secrets.yaml` rather than in `apps.yaml` - see [Storing secrets](apps-yaml.md#storing-secrets).

There are two separate automatic settings, so you can have Predbat plan for the car without involving Octopus Intelligent at all:

**ohme_automatic** registers the Ohme charger with Predbat as a car. Predbat wires `num_cars`, `car_charging_planned` (from `binary_sensor.predbat_ohme_connected`, on whenever a car is
plugged in and still wants charge), `car_charging_plugged` (from `binary_sensor.predbat_ohme_plugged`, on whenever a car is plugged in, including after its charge has finished), `car_charging_now` (from `sensor.predbat_ohme_power_watts`, so the car counts as charging from 500W), `car_charging_soc` (from
`sensor.predbat_ohme_battery_percent`) and `car_charging_energy` (see [Ohme charge energy](#ohme-charge-energy) below).
If you have already set `car_charging_now` in `apps.yaml` - to your car's own charging sensor, say - Predbat keeps yours, unless the [GivEnergy Gateway](#givenergy-gateway-ocpp-ev-charger) sets up a charger too, as that replaces it.
The same goes for `car_charging_soc`: Ohme only knows the state of charge of a car it has an API link to, and reports 0 otherwise, so if your car's own integration has a SoC sensor,
set `car_charging_soc` to it in `apps.yaml` and Predbat keeps it (the log says *keeping your apps.yaml setting*). A template's example regex that matches nothing does not count, and nor does a sensor from the
Home Assistant Ohme integration: Ohme's own sensor is used for those. Any other `car_charging_soc` you have in `apps.yaml` now takes priority over Ohme's reading, so if Ohme can read your car's SoC,
remove the line to use it.
The car's battery size and target charge level are left to your existing `car_charging_battery_size` and `car_charging_limit` settings, as Ohme cannot report them.

The Ohme can be used alongside Predbat's other charger integrations. It is always car 0, and their chargers follow it, so one that was car 0 before the Ohme was added becomes car 1; see [Predbat starting and stopping your charger](#predbat-starting-and-stopping-your-charger). Ohme sets `car_charging_soc` for car 0 only. If car 1 has a charge level sensor of its own, set `car_charging_soc` in `apps.yaml` to a list of two: `sensor.predbat_ohme_battery_percent` or car 0's own sensor, then car 1's.

When a charger moves to another car number, its car's battery size, charge limit, charge rate and manual charge level stay with the old number, so enter them again for the new one. The charge rate of a [GivEnergy Gateway](#givenergy-gateway-ocpp-ev-charger) charger is the exception, as Predbat sets it itself.

If Octopus Intelligent drives the other charger, leave that charger's own control setting (`ge_cloud_evc_control`, say) off or unset. Predbat matches Octopus's dispatches to car 0, the Ohme, so it would not know to leave the other charger to Octopus and could pause it during a dispatch; see [Octopus Intelligent and charger control](#octopus-intelligent-and-charger-control).

**ohme_automatic_octopus_intelligent** takes the planned Octopus Intelligent car charging slots, the ready time and the charge limit from Ohme rather than from Octopus Intelligent
directly, by pointing `octopus_intelligent_planned_slot`, `octopus_ready_time` and `octopus_charge_limit` at the Ohme entities. Left unset it is auto-detected: if `ohme_automatic` is on, the Octopus component reports an Intelligent tariff and
there is no Intelligent device on the account for Octopus to report dispatches for, Predbat uses the Ohme slots. Set it explicitly to override that either way - `true` forces it on (needed if you have no
Octopus component for Predbat to detect from), `false` forces it off so the slots come from Octopus directly.

Which device Octopus Intelligent controls matters, because that is the device Octopus schedules the charge through:

- **Your Ohme charger, your car** (a BMW, Mini or Volkswagen linked to Octopus directly, say) **or another make of charger** - Octopus schedules the charge through that device, and the Octopus component
  reports its dispatches. Predbat leaves the car slots, ready time and charge limit with the Octopus component, and does not use Ohme's schedule at all. Ohme's slots are only a copy
  of the same dispatches, passed on a few minutes later, and do not say which kind of dispatch each one is - a boost started from the Ohme app would look like a cheap slot.
  The Ohme is still registered as the charger, so its power and energy readings are used.
  `ohme_control` is ignored here too, as Octopus is already scheduling the charge - unless the car is the Octopus device and you turn on
  **switch.predbat_octopus_intelligent_charger_follows_car**, which lets `ohme_control` drive the Ohme to the car's dispatches (see [Octopus Intelligent and charger control](#octopus-intelligent-and-charger-control)).
  Where the Ohme itself is the Octopus device, Predbat never drives it.
- **Smart charging suspended** on every device in the Octopus app - Octopus is not scheduling anything, so there are no dispatches. Predbat uses Ohme's own schedule at your normal
  tariff rates, as described in [Which car charging plan Predbat shows](#which-car-charging-plan-predbat-shows) below.
- **No Intelligent device on the account at all** - Predbat takes the slots from Ohme, as Octopus has nothing of its own to offer.
  See [Completed slots on Octopus Intelligent](#completed-slots-on-octopus-intelligent) below for where the slots already used come from.

Predbat checks this every two minutes, so linking a different device to Octopus Intelligent is picked up without a restart.

```yaml
  ohme_login: !secret ohme_login
  ohme_password: !secret ohme_password
  ohme_automatic: true
  ohme_automatic_octopus_intelligent: true
```

If you run the Octopus component as well, only one of them can own the ready time and charge limit wiring. Whichever source is in use, Predbat records the owner so the other
component stops re-wiring those settings - previously both could write them and the wiring would alternate as Octopus re-detected your tariff or devices.

### Completed slots on Octopus Intelligent

Ohme only reports the slots of the charging session in progress. Once the car is unplugged that session is over, and Ohme no longer says which slots the car charged in.
If Predbat relied on Ohme alone, the off-peak rate for the slots already used would disappear from the plan history and from today's cost as soon as you unplugged.

So where Octopus has its own record of the dispatches, Predbat keeps `octopus_intelligent_slot` on that sensor for the completed slots and takes only the planned ones from Ohme:

| `octopus_intelligent_slot` is | Completed slots come from | Planned slots come from |
| ----------------------------- | ------------------------- | ----------------------- |
| Wired by the Octopus component to its dispatch sensor, or set in `apps.yaml` to the Octopus Energy integration's 'intelligent dispatching' sensor | That Octopus sensor | Ohme |
| Not set, a pattern that matches no sensor, or an Ohme sensor | Ohme, until the car is unplugged | Ohme |

In the first case a slot that has just finished is still taken from Ohme until Octopus lists it as completed, so there is no gap in between.
In the second case there is no Octopus record to use, so the slots still lose their off-peak rate in the history once the car is unplugged.
To avoid that, run the Octopus component, or leave `octopus_intelligent_slot` on the Octopus Energy integration's sensor rather than replacing it with an Ohme one.

Predbat re-checks this every two minutes and logs which source it is using.

Setting only **ohme_automatic_octopus_intelligent** (with no `ohme_automatic`) still behaves as it did before: the Intelligent slots are wired, and nothing else is.

### Which car charging plan Predbat shows

With `ohme_automatic` on, the car charging plan in Predbat comes from whoever is starting and stopping the charger:

| Setup | Who schedules the car | The car plan in Predbat |
| ----- | --------------------- | ----------------------- |
| Octopus Intelligent tariff with the Ohme as the Intelligent device | Octopus, through Ohme | Octopus's own dispatches, from the Octopus component |
| Octopus Intelligent tariff with no Intelligent device on the account - or any setup with `ohme_automatic_octopus_intelligent: true` | Octopus, through Ohme | Ohme's planned slots and Octopus's completed ones where there is an Octopus sensor, priced at the Intelligent off-peak rate |
| Octopus Intelligent tariff with your car (or another charger) as the Intelligent device | Octopus, through that device | Octopus's own dispatches, from the Octopus component |
| `ohme_control: true` | Predbat | Predbat's own plan, which it carries out on the charger |
| Neither of the above | Ohme | Ohme's own schedule, priced at your normal tariff rates |

In the last case Predbat reads the slots of Ohme's current charge session and uses them as the car plan, so the plan matches what the charger is actually going to do. The slots add the
car's load to the plan and nothing else: your import rates are not changed, and the car is costed at whatever your tariff charges at that time. If Ohme has no slots scheduled, Predbat
plans no car charging. Predbat does not work out a plan of its own here, as nothing would carry it out - turn on `ohme_control` if you want Predbat to decide when the car charges.

Predbat re-checks which row applies every two minutes, so if you move on or off an Octopus Intelligent tariff it switches over by itself, without a restart. The tariff is read from
the Octopus component, which refreshes your account details every 30 minutes. If you set `ohme_automatic_octopus_intelligent` to `true` or `false` yourself, that is kept whatever the tariff.

A few things to know about this mode:

- `car_charging_battery_size`, `car_charging_limit` and the Ohme battery percentage are not used to size the charge - Ohme's schedule is trusted as it stands.
- The energy in each slot is the charge rate Ohme reports for the slot multiplied by its length. Ohme can charge below that rate, so the planned energy can be higher than the car takes.
- If the car is inside an Ohme slot but is not drawing power, Predbat drops the slots from the plan until it sees the car charging again
  (**switch.predbat_octopus_intelligent_dynamic**, see [Checking Intelligent dispatches against the car](car-charging.md#checking-intelligent-dispatches-against-the-car)).
- It relies on **switch.predbat_octopus_intelligent_charging** being on (the default), as the slots reach the plan the same way Octopus Intelligent slots do.
- If `octopus_intelligent_slot` is already set to another sensor, in `apps.yaml` or by the Octopus component, Predbat leaves it alone and the Ohme schedule is not used.
  That is what happens on an Intelligent tariff with `ohme_automatic_octopus_intelligent: false`: the Octopus component supplies the slots and their off-peak rate, not Ohme.

### Predbat-led Ohme charging

**ohme_control** lets Predbat start and stop the charger itself, according to its own car charging plan. Like the other chargers' control settings, it is only on when you set it to `true` (see [Predbat starting and stopping your charger](#predbat-starting-and-stopping-your-charger)); otherwise the Ohme keeps to its own schedule, which becomes Predbat's car plan. Set `car_charging_battery_size` and `car_charging_limit` too, as Predbat sets the charger to max charge, which overrides the target in the Ohme app:

```yaml
  ohme_login: !secret ohme_login
  ohme_password: !secret ohme_password
  ohme_automatic: true
  ohme_control: true
```

It requires `ohme_automatic` (there is no plan to enforce until the car is registered) and stands aside when the Intelligent slots come from Ohme, as Octopus drives the charger in that case.

You must still set `car_charging_battery_size` and `car_charging_limit` yourself - Ohme cannot report either, and Predbat needs them to work out how much charge to add. Getting these
right matters more than usual here: setting the charger to max charge overrides its own target percentage, so **the length of Predbat's planned window is the only thing limiting the
charge** - the target you have set in the Ohme app will not stop it. Predbat restores that target when it releases the charger, so your normal Ohme charging is unaffected once Predbat
is no longer in control.

Predbat sets the charger to max charge while a planned window is running, and pauses it the rest of the time. It re-reads the plan every minute rather than following the
`binary_sensor.predbat_car_charging_slot` state directly, so window boundaries are acted on promptly instead of waiting for Predbat's next full update. If you change the charger in the
Ohme app while Predbat is in control, Predbat notices at its next poll and puts it back.

**While Ohme control is on, Predbat owns the charger.** Outside a planned window it holds the charger paused, including when nothing is planned at all. Switching Predbat to
[read only mode](customisation.md#predbat-mode) is what releases it - Predbat then hands the charger back to Ohme's own smart schedule, and picks it up again when you turn read only
off. A component restart deliberately does *not* release the charger, so restarting Predbat will not interrupt a charge in progress. If Predbat stops unexpectedly while the charger is
paused, it stays paused until you turn read only on, set `ohme_control: false`, or resume the charge in the Ohme app.

### Ohme charge energy

Predbat publishes `sensor.predbat_ohme_energy_today` - the energy the charger has delivered to the car so far today, in kWh, resetting at midnight.

Ohme's API does not report delivered energy directly; the figure it does report is the car's own battery level, which reads zero for cars that don't report their state of charge
and jumps by the whole battery content for those that do. Predbat therefore builds the sensor itself by summing the charger's power reading over time, the same approach the
Home Assistant Ohme integration recommends now that its own `energy` sensor has been [removed](devices.md#ohme-ha-in-built-integration). The charge session is polled every two
minutes, so expect an error of up to a couple of hundred Wh per charging session - fine for filtering car charging out of your house load, but not a revenue-grade meter reading.

When **ohme_automatic** is set to `true`, Predbat points [car_charging_energy](apps-yaml.md#car-charging-integration) at this sensor automatically so that
[car charging hold](car-charging.md#filtering-car-charging-energy-from-house-load) can subtract your car charging precisely rather than falling back to the `car_charging_threshold` heuristic. If you have already
set it to a sensor of your own in `apps.yaml` and the Ohme is the only charger Predbat sets up, Predbat leaves your setting alone and logs that it has done so. With another of Predbat's charger integrations as well,
it is replaced by a list of every charger's own energy sensor.

## Wallbox car charger direct integration

Predbat can talk directly to your Wallbox charger by configuring your Wallbox account details in `apps.yaml`:

```yaml
  wallbox_username: !secret wallbox_username
  wallbox_password: !secret wallbox_password
  # Let Predbat pause and resume the charger from its own car charging plan
  #wallbox_control: True
```

Predbat then registers each charger on the account as a car and sets **car_charging_energy**, **car_charging_planned**, **car_charging_power** and **car_charging_now** for you. A Wallbox charger cannot report the car's state of charge, so set **car_charging_soc** from your car's own integration if you want Predbat to plan to a target.

See [Wallbox Charger](components-chargers.md#wallbox-charger-wallbox) for the entities it publishes and how Predbat-led charging behaves.

Predbat can also hold a Wallbox off while a car charging slot is cancelled for an export (**car_charging_cancel_for_export**), even when Octopus Intelligent is the one charging the car. A charger run by an OCPP backend is switched off OCPP with `switch.predbat_wallbox_<id>_ocpp` and then paused, and switched back on at the end of the hold; see [Holding a charger off for an export](components-chargers.md#holding-a-charger-off-for-an-export-wallbox). Every Wallbox can be held this way, and an Ohme, Hypervolt or Zappi can be too; see [Holding the charger off](car-charging.md#holding-the-charger-off).

If you would rather use the Home Assistant Wallbox integration, see [Wallbox Pulsar](devices.md#wallbox-pulsar).

## Hypervolt car charger direct integration

Predbat can talk directly to your Hypervolt charger by configuring your Hypervolt account details in `apps.yaml`:

```yaml
  hypervolt_username: !secret hypervolt_username
  hypervolt_password: !secret hypervolt_password
  # Let Predbat stop and start the charger from its own car charging plan
  #hypervolt_control: True
```

Predbat then registers each charger on the account as a car and sets **car_charging_energy**, **car_charging_planned**, **car_charging_plugged**, **car_charging_power** and **car_charging_now** for you. A Hypervolt cannot report the car's state of charge, so set **car_charging_soc** from your car's own integration if you want Predbat to plan to a target.

For Predbat-led charging (`hypervolt_control: True`), set the charger to `boost` mode and turn off any schedule in the Hypervolt app: a schedule holds the charger to its own times, and the Eco modes only charge from spare solar.

A Hypervolt 2.0 on older firmware cannot report a car that is plugged in but not charging, so Predbat only sees the car as plugged in while it charges, and logs a note naming any such charger. With Predbat-led charging, leave the charger in plug and charge: the car starts charging when it is plugged in, Predbat sees it, and from then on treats a charger it has stopped as still connected so the car keeps its plan. Without Predbat-led charging, if you want Predbat to plan for the car before it starts charging, set `hypervolt_automatic: False` and configure the car charging settings yourself, with **car_charging_planned** pointing at a helper you switch, as in [Example EV and charger setup](car-charging-examples.md#example-ev-and-charger-setup) on the Car charging examples page. The same limit means such a charger's plugged-in sensor never reads on or off, so **car_charging_plugged** cannot reset the manually tracked car SoC when the car is unplugged; if you rely on that, set `hypervolt_automatic: False` and set **car_charging_plugged** yourself, as automatic configuration would otherwise replace it. Newer firmware and Hypervolt 3 chargers report the cable and need none of this.

See [Hypervolt Charger](components-chargers.md#hypervolt-charger-hypervolt) for the entities it publishes and how Predbat-led charging behaves.

If you would rather use the Home Assistant Hypervolt integration, see [Hypervolt](devices.md#hypervolt).

## myenergi Zappi direct integration

Predbat can talk directly to your Zappi through your myenergi account. For the hub serial and API key connection, add to `apps.yaml`:

```yaml
  myenergi_hub_serial: '12345678'
  myenergi_api_key: !secret myenergi_api_key
  # Let Predbat switch the Zappi between Fast and Stopped from its own car charging plan
  #myenergi_zappi_control: True
```

Predbat then adds every online Zappi to **car_charging_energy**, **car_charging_planned**, **car_charging_plugged** and **car_charging_power** for you, your Zappis in serial number order. It sets **car_charging_now** too, unless you have already set it in `apps.yaml`.
It also raises **num_cars** to the number of chargers, even where your template sets it to 0. A value in `apps.yaml` is a minimum. If you do not want Predbat to plan a car for your Zappi, set `myenergi_automatic_zappi` to `false`.
A Zappi cannot report the car's state of charge. If you have no **car_charging_soc** sensor from your car's own integration, Predbat tracks the car's charge itself from the Zappi's energy and plug sensors (see [Predbat-led charging](car-charging.md#predbat-led-charging)).

Charger control is off by default; see [Predbat starting and stopping your charger](#predbat-starting-and-stopping-your-charger).

See [myenergi](components-chargers.md#myenergi-myenergi) for how to get the API key, the entities it publishes, how an Eddi is handled and the full list of options.
If you would rather use the Home Assistant myenergi integration, see [Zappi](devices.md#zappi); use one or the other, not both.

## GivEnergy EV charger direct integration

Predbat can read and control a GivEnergy EV charger through GivEnergy Cloud. If Predbat already uses GE Cloud Direct for your inverter, add the EV charger settings to it; if your inverter is controlled some other way, use `ge_cloud_evc_direct` so only the charger is served:

```yaml
  ge_cloud_evc_direct: true
  ge_cloud_key: !secret ge_cloud_key
  ge_cloud_automatic_evc: true
  # Let Predbat start and stop the charger from its own car charging plan
  #ge_cloud_evc_control: true
```

With **ge_cloud_automatic_evc** set to `true` (it is off by default), Predbat adds every GivEnergy EV charger to **car_charging_energy**, **car_charging_planned**, **car_charging_plugged** and **car_charging_power** for you, your chargers in serial number order, and raises **num_cars** to the number of chargers. It sets **car_charging_now** too, unless you have already set it in `apps.yaml`.
**car_charging_battery_size** and **car_charging_limit** still come from your `apps.yaml`. Without a **car_charging_soc** sensor, Predbat tracks the car's charge itself from the charger's energy and plug sensors (see [Predbat-led charging](car-charging.md#predbat-led-charging)).

Charger control is off by default and needs **ge_cloud_automatic_evc**; see [Predbat starting and stopping your charger](#predbat-starting-and-stopping-your-charger).

See [EV chargers](components-inverters.md#ev-chargers-gecloud) and [Charger control](components-inverters.md#charger-control-gecloud) for the entities it publishes and how control behaves.

## Octopus Charge

The Octopus Charge is Octopus Energy's own home charger. It has no local connection and no OCPP: it is reached only through Octopus's cloud, so Predbat cannot start or stop it.

On Intelligent Octopus Go, the charger is the device Octopus dispatches. With Predbat's [Octopus Direct connection](components-energy.md#octopus-energy-direct-octopus) (`octopus_api_key` and `octopus_api_account`) and **octopus_automatic** on, Predbat reads the Intelligent devices on your account. If Octopus lists the charger there, as it does for other Intelligent chargers, Predbat sets up **octopus_intelligent_slot**, **octopus_intelligent_smart_control**, **octopus_ready_time** and **octopus_charge_limit** for it (see [Multiple cars with Octopus Intelligent Go](car-charging.md#multiple-cars-with-octopus-intelligent-go-iog)). Nothing else about the charger needs setting up for the dispatches themselves.

Predbat does not get a charging or plugged-in sensor from the charger, so set those yourself. The community [Octopus Charge integration](https://github.com/lgladdy/ha-octopus-charge) for Home Assistant (not part of Predbat) provides both. It needs Home Assistant 2026.9 or later and installs from the Marketplace on 2026.11 or later, or through HACS before that. It reads Octopus's cloud about once a minute.

- **car_charging_now**: a power meter on the charger's supply, such as a Shelly or a CT clamp, is the best source, because it is read locally and at once, which the [dispatch checks](car-charging.md#checking-intelligent-dispatches-against-the-car) need. A power sensor in W or kW counts as charging from 500W. The integration's `sensor.octopus_charge_live_power` can stand in, but it reads 0 for up to a minute after a charge starts, which is too late for the checks on very short dispatches, and if Octopus's cloud goes down mid-charge it keeps showing the last reading, so Predbat goes on seeing the car charging.
- **car_charging_planned** and **car_charging_plugged**: the integration's `sensor.octopus_charge_operational_state`, which reads `CHARGING`, `BOOST_CHARGING`, `NOT_CHARGING`, `SMART_CONTROL_SCHEDULED`, `UNPLUGGED` or `ONBOARDING`.

Check the entity IDs on your system, then set:

```yaml
  car_charging_now:
    - sensor.ev_charger_power
  car_charging_planned:
    - sensor.octopus_charge_operational_state
  car_charging_plugged:
    - sensor.octopus_charge_operational_state
```

Here `sensor.ev_charger_power` stands for your power meter. Then add these four values to **car_charging_planned_response**. The list is shared by every car's plug sensors, so keep the values already in it; if your `apps.yaml` has no such list, start from Predbat's defaults, `yes`, `on`, `enable` and `true`, as below. Predbat matches them without regard to case.

```yaml
  car_charging_planned_response:
    # keep the values already in your list, or these defaults if you had none
    - 'yes'
    - 'on'
    - 'enable'
    - 'true'
    # added for the Octopus Charge
    - 'charging'
    - 'boost_charging'
    - 'not_charging'
    - 'smart_control_scheduled'
```

If you have more than one Intelligent device, the charger may not be car 0: see [how Predbat picks which car goes in which slot](car-charging.md#how-predbat-picks-which-car-goes-in-which-slot-octopus_automatic), and put these sensors at the charger's place in each list. Using the Octopus Charge beside a charger set up by `gateway_evc_automatic`, `ge_cloud_automatic_evc`, `hypervolt_automatic`, `myenergi_automatic`, `ohme_automatic` or `wallbox_automatic` does not work properly yet: both that charger and the Octopus Charge's Intelligent slots take car 0, so the slots are matched to the wrong charger.

If Octopus's cloud is unreachable for more than about 15 minutes, `sensor.octopus_charge_operational_state` becomes unavailable and Predbat treats the car as not plugged in. With **switch.predbat_octopus_intelligent_ignore_unplugged** on, that drops the car's dispatches from the plan until the sensor comes back, unless **car_charging_now** shows the car charging.

Off Intelligent Octopus Go, Predbat has no way to drive the charger itself. You can use [Predbat-led charging](car-charging.md#predbat-led-charging) with an automation that starts a boost when **binary_sensor.predbat_car_charging_slot** turns on and stops it when it turns off. The integration's boost switch starts a one-hour boost, and turning it off stops the boost. For a longer slot, call its `octopus_charge.boost_charge_point` action on the boost switch with `hours` and `minutes`. A boost can last up to 12 hours 45 minutes from the action editor in Home Assistant, which only offers minutes in steps of 15, or 12 hours 59 minutes if you call the action from a script or YAML. The charger's own schedule, set in the Octopus app, may also start charges Predbat has not planned, so turn it off. None of this has been tested with Predbat.

Built-in support for reading and controlling the charger is tracked in [#6371](https://github.com/springfall2008/batpred/issues/6371).

## GivEnergy Gateway OCPP EV charger

When Predbat is connected to a GivEnergy Gateway that has an OCPP EV charger attached, the charger's live state is reported to Predbat over the gateway's MQTT telemetry and exposed as Home Assistant entities.

Entities are named after the charger, using the last 6 characters of its OCPP charge point id (lower-cased) — for example a charge point id ending `3XB749` gives `sensor.predbat_gateway_ev_3xb749_power`.
The id is used whether one charger or several are attached, so a charger keeps the same entity ids for its whole life. Below, `<id>` stands for that suffix; a charger that has not yet reported an id falls back to a bare `ev`.

- `binary_sensor.predbat_gateway_ev_<id>_connected` - a car is connected to the charge point (off while the charger is offline)
- `binary_sensor.predbat_gateway_ev_<id>_plugged` - a car is plugged in; unavailable while the charger is offline, as the charger cannot then say
- `sensor.predbat_gateway_ev_<id>_status` - OCPP status (e.g. `Available`, `Charging`)
- `sensor.predbat_gateway_ev_<id>_power` - live charge power (W)
- `sensor.predbat_gateway_ev_<id>_session_energy` - energy delivered this session (kWh)
- `sensor.predbat_gateway_ev_<id>_soc` - EV battery SoC % (reported directly by the car, or estimated from session energy / configured battery size when the car does not report it)
- `sensor.predbat_gateway_ev_<id>_current_limit` / `sensor.predbat_gateway_ev_<id>_max_current` - present and configured charge current (A)
- `sensor.predbat_gateway_ev_<id>_voltage` - supply voltage (V)
- `sensor.predbat_gateway_ev_<id>_eco_mode` - the charger's current EcoMode setting
- `sensor.predbat_gateway_ev_<id>_charge_rate` - charge-rate capability (kW), derived from the reported current/voltage (falls back to 7.4 kW when the charger does not report its capability)

To have Predbat plan for the gateway charger as a car, enable it in `apps.yaml`:

```yaml
  gateway_evc_automatic: true
```

When enabled, Predbat registers the charger as a car and maps the EV entities above onto the standard `car_charging_*` settings, so the normal [Predbat-led car charging](car-charging.md#predbat-led-charging) planning applies.
These replace any `car_charging_*` sensors of your own for that car. **num_cars** is raised to count the charger: a value in `apps.yaml` is a minimum. With several chargers on the gateway, one is registered: the first that is online. It keeps its car while the gateway cannot see it, so one you have removed for good keeps its car until Predbat restarts, unless a new charger is added to the gateway. Restarting only the gateway component is not enough.
The charger is added alongside any other chargers Predbat adds, and the log says which car it is: beside another make it may not be car 0.

Once the charger's car has a plan, Predbat sets that car's charge rate, **input_number.predbat_car_charging_rate** for car 0 or **input_number.predbat_car_charging_rate_1** for car 1 and so on, to the charger's charge-rate capability.
It is set again after a restart, or if the car number or the registered charger changes. If the car number changes while Predbat is running, the old car's charge rate goes back to what it was before Predbat set it, unless you have changed it since. The car's battery size and target charge level are taken from your existing `car_charging_battery_size` and `car_charging_limit` settings (the charger cannot report them).
`car_charging_soc` is not mapped: a charger rarely knows the car's SoC, and when it does only during a session. Instead the car's SoC is tracked in **input_number.predbat_car_charging_manual_soc_kwh** from the session energy and the plugged-in sensor (`car_charging_plugged`)
(see [manual car SoC](car-charging.md#predbat-led-charging)), so you can set it to the car's real level when you plug in. If you map `car_charging_soc` to `sensor.predbat_gateway_ev_<id>_soc` yourself, it holds the last SoC the charger reported between sessions;
until the charger has reported one it is an estimate from the session energy. `sensor.predbat_gateway_ev_<id>_session_energy` reads unavailable while the charger is offline.

To also have Predbat send the plan to the charger (so the EVC charges according to Predbat's schedule), add a second flag:

```yaml
  gateway_evc_automatic: true
  gateway_evc_control: true
```

When `gateway_evc_control` is enabled, Predbat compares the charger's reported state with the planned car-charging windows of the charger's car (from `binary_sensor.predbat_car_charging_slot`, or `binary_sensor.predbat_car_charging_slot_1` for car 1 and so on) once per minute and sends OCPP commands through the hub to bring the two into line:

After a restart, or when the charger is given another car number, nothing is started or stopped until Predbat has made a new plan.

Read-only mode blocks all of these automatic EV commands, including a live override from another component. Charging already in progress is left alone until read-only mode ends.

For a car left plugged in across several windows, use Hub firmware containing [predbat-gateway #501](https://github.com/Predictive-Cloud-Ltd/predbat-gateway/pull/501). That fix preserves the car's plugged-in status after a stop and ignores connector-0 status for the plug. Older firmware can falsely report `Available`, which clears the car's future charging plan on the next fetch. Predbat does not assume a car is present merely because the charger is online.

- **Inside a window**, with no charging session, it sends `SetChargingProfile` (at the charger's max current) followed by `RemoteStartTransaction`, unless the charger reports `Unavailable`, `Faulted` or `Offline`. It does not additionally require a plugged-in status at command time. The car must still have a plan from the last fetch cycle.
- **Outside every window**, with a charging session active, it sends `RemoteStopTransaction`. The charger does not report who started a session, so this stops **any** session outside the plan — including one started from the charger's app, a button or its own schedule — for as long as `gateway_evc_control` is on. Turn it off to charge outside Predbat's plan.

Because Predbat works from what the charger reports rather than from what it last sent, a restart, a lost connection or a command the charger ignored is corrected on a later minute. Each start or stop is tried at most three times, at least two minutes apart. After the third attempt Predbat logs a warning and gives up until a planned window next starts or ends, even if the charger's state changes in the meantime. A start that does not take is normal when no car is plugged in. A session that will not stop is flagged as an error in `predbat.status` and needs stopping by hand. If the charger is offline or the hub has sent no charger data for two minutes, Predbat cannot see its state, so it sends nothing and logs a warning. Only one charger is controlled: the one `gateway_evc_automatic` registered as the car, whose plan is the one being enforced.

If the same charger is also on your GivEnergy Cloud account with **ge_cloud_automatic_evc** on, and its OCPP charge point id is its serial number, Predbat adds it once, through the gateway. `gateway_evc_control` is then the setting that lets Predbat start and stop it, and `ge_cloud_evc_control` has no effect on it. If GivEnergy Cloud control had stopped the charger, Predbat starts it again once as it hands it over. If you remove the charger from the gateway for good, GivEnergy Cloud's copy only gets a car once Predbat restarts, as above.

If the log gives that one charger two car numbers, one as `gateway` and one as `gecloud`, its charge point id is not its serial number and Predbat takes it for two chargers. Turn off **ge_cloud_automatic_evc**, so that it is counted once.

`car_charging_now` is wired to the charger's charging sensor, which is on while the car is drawing power (OCPP status `Charging`), so Predbat holds the house battery for the car while it charges. A car that stays connected once it is full or paused (`SuspendedEV`) does not hold the battery. It never adds a charging slot, so it cannot hold a session open against the window boundaries `gateway_evc_control` enforces.

## Price-triggered Boost for Intelligent Octopus Go

Use this option with one vehicle controlled by Octopus, one compatible charger and the Octopus API integration. Leave permanent Predbat charger control off. Choose **one** of the following configurations under your existing Predbat entry in `apps.yaml`. Omit the price setting to turn this feature off.

For a single-phase Hub charger that reports current limits and whole-home import, clear any recurring charger schedule first. To charge at **4p/kWh or less**, use:

```yaml
  gateway_evc_automatic: true
  gateway_evc_control: false
  gateway_price_boost_pence: 4
```

For a direct charger integration, enable its automatic configuration and write access. For example, for a Zappi:

```yaml
  car_price_boost_charger: myenergi
  car_price_boost_pence: 4
```

Use unquoted prices in p/kWh. Zero includes free and negative prices. A smart dispatch discount alone does not qualify. Predbat checks the supplier tariff on each control poll and aims to finish ahead of the price rise.

When Octopus reports the registered vehicle ready, Predbat requests a temporary Octopus Boost. When Octopus explicitly reports that vehicle unavailable and the charger reports a car plugged in, Predbat can control the charger directly. **Any connected car can charge, including a guest's car.** A failed Octopus lookup never authorises a start. Predbat leaves existing charges drawing power alone. The vehicle can still refuse power because of its own schedule or charge limit.

The Hub starts a transaction from Preparing. If a transaction is paused at zero watts, it can attempt one stop and restart. For direct integrations, these are the supported options:

| `car_price_boost_charger` | Action when the registered vehicle is unavailable | At the end |
| --- | --- | --- |
| `myenergi` | Set a connected Zappi to Fast | Restore the previous mode |
| `ohme` | Enable Max Charge | Disable Max Charge and restore the target and any pause |
| `wallbox` | Resume a paused Wallbox | Pause it if still charging |
| `hypervolt` | Allow a stopped Hypervolt to charge | Restore the stop |
| `gecloud` | Start a waiting GivEnergy Cloud charger | Stop the transaction |

Each joined Weekend Happy Hour counts as 0p/kWh. Predbat targets 15.5 kWh of whole-home grid import within each 16 kWh allowance. The Hub adjusts current. Direct integrations use the cumulative `import_today` sensor or list of sensors in kWh. They stop early to reserve the energy that 24 kW of household import could use over the next poll and 30 seconds of command latency. Missing, stale or reset meter readings can prevent charging for the hour.

The target cannot guarantee the billed amount. Household demand, meter differences and delays can cause extra charges. If connectivity drops, Predbat stops running or you switch to read-only mode during a charge, check the charger and Octopus app. You may need to stop the charge manually and restore the previous settings.

## Predbat starting and stopping your charger

Predbat can start and stop a GivEnergy EV charger, an Ohme charger, a myenergi Zappi, a Wallbox or a Hypervolt itself, following its own car charging plan. Each charger follows its own car. Ohme, GivEnergy Gateway, GivEnergy Cloud, Hypervolt, myenergi and Wallbox chargers are all added together, however many of each you have (one from the Ohme and one from the GivEnergy Gateway), numbered the Ohme first, then the GivEnergy Gateway's, GivEnergy Cloud, Hypervolt, myenergi and Wallbox, and the log says which car each charger is. AlphaESS and Sigenergy chargers are not cars to Predbat, as neither says whether a car is plugged in: only their energy is added, after the cars'. A car from Octopus Intelligent or Kraken takes the first number, so with two chargers it may be matched to the wrong one.

Each has a control setting, off unless you set it to `true` in `apps.yaml`. Control also needs the automatic setup that maps the charger to its car:

| Charger | Setting | Also needs |
|---------|---------|------------|
| GivEnergy EV charger | `ge_cloud_evc_control` | `ge_cloud_automatic_evc` set to `true` |
| Ohme | `ohme_control` | `ohme_automatic` set to `true` |
| myenergi Zappi | `myenergi_zappi_control` | `myenergi_automatic`, `myenergi_automatic_zappi` and `myenergi_enable_controls` (all on by default) |
| Wallbox | `wallbox_control` | `wallbox_automatic` (on by default) |
| Hypervolt | `hypervolt_control` | `hypervolt_automatic` (on by default) |

If something it needs is missing, Predbat logs a warning saying which and leaves the charger alone.

Without `ohme_control`, Predbat already follows the Ohme: the charger's own schedule is taken as the car charging plan. Predbat control sets it to max charge, which overrides the target in the Ohme app, so with `ohme_control: true` also set the car's battery size and charge limit - left at their defaults (100 kWh, 100%) the car would be charged to full.

A Zappi Predbat controls is Stopped outside a planned window, so it no longer diverts surplus solar to the car - leave `myenergi_zappi_control` off if you would rather keep solar diversion.

The GivEnergy Gateway's `gateway_evc_control` (above) works the same way: off unless you set it.

### Octopus Intelligent and charger control

On Octopus Intelligent (or E.ON/EDF SmartFlex through the Kraken component), what Predbat does depends on which device Octopus drives for that car. Predbat reads this from the car's own dispatch sensor in `octopus_intelligent_slot`:

- **Octopus drives the charger** - your charger is the Intelligent device, or that car's Intelligent slots come from the Ohme. Predbat leaves the charger alone, and hands it back if it was holding it, so the two do not fight - as long as that charger is car 0, see below. Handing back never starts a charge: a charger Predbat had stopped is left for Octopus to start, an Ohme has max charge turned off, and a Zappi goes back to its own mode (Eco+ in place of Fast). The exception is a Hypervolt, which is let charge again: it is not known whether Octopus can undo a Hypervolt stop, and a stop it could not undo would leave the car unable to charge.
- **Octopus drives the car** - the car itself is the Intelligent device, so the car starts and stops its own charge. By default Predbat leaves the charger alone, and hands back a charger it was holding as usual, so one it had stopped is started again rather than left stopped. Turn on **switch.predbat_octopus_intelligent_charger_follows_car** (*expert mode*) to have Predbat drive the charger instead: on while a dispatch is running, off otherwise, so the car cannot charge outside the dispatches on its own timers. It follows both its plan and the dispatch times on the car's dispatch sensor, so a new dispatch starts the charger within a few minutes of Octopus announcing it rather than waiting for the next plan, and the charger stops when the dispatch ends.
- **Predbat cannot tell** - for example the dispatch sensor comes from the Octopus Energy integration, which does not say, or Predbat's Octopus component has not discovered your devices yet. Setting the charger's control setting to `true` tells Predbat your charger is not the Octopus device, so Predbat drives the charger to its plan. If your charger is the Octopus device, leave its control setting off.

When Octopus drives a charger that is not car 0, that charger's own control setting must be left off or unset. With one Intelligent device, Predbat matches Octopus's dispatches to car 0, so it cannot tell that Octopus drives the other charger: with the setting at `true` it would follow its own plan and could pause the charger during a dispatch. This is so for any other charger beside an Ohme, which is always car 0. The log says which car each charger is.

Wherever Predbat drives the charger with **switch.predbat_octopus_intelligent_charging** on, it also follows the dispatch times on the car's dispatch sensor, as above. While **octopus_intelligent_smart_control** is `off` it does not follow the planned ones, bump/boost charges included, which Octopus will not carry out.

**switch.predbat_octopus_intelligent_charging** only changes Predbat's own planning. With it off, a charger Octopus drives is still left to Octopus - Octopus goes on switching it either way - and a charger for a car Octopus drives follows Predbat's own plan, whether or not **switch.predbat_octopus_intelligent_charger_follows_car** is on.

### Restarts and charger control

For the GivEnergy, myenergi, Ohme, Wallbox and Hypervolt chargers, Predbat saves which chargers it has stopped, alongside the control switch. After a restart it still knows, so turning on read only mode, turning the control switch off, turning on guest charging or turning the charger's control setting off in `apps.yaml` lets them charge again. If Octopus Intelligent now drives that charger, Predbat hands it to Octopus instead of starting it. A restart on its own releases nothing, so it does not interrupt a charge. A stop is saved before it is sent, so one whose reply was lost is released like any other. With `myenergi_enable_controls` off Predbat never writes to a Zappi, so it is not released either.

### Guest charging

While Predbat drives a charger it holds it off outside the planned windows, so a visitor's car would not charge. Turn on the charger's guest charging switch - `switch.predbat_gecloud_guest_charging`, `switch.predbat_myenergi_guest_charging`, `switch.predbat_ohme_guest_charging` or `switch.predbat_hypervolt_guest_charging` or `switch.predbat_wallbox_guest_charging` - and Predbat hands the charger back, as it does for read only mode. Choose how the guest charges (boost, solar only and so on) on the charger itself.

Guest charging turns itself off when a car plugged in after you switched it on is unplugged, or after 12 hours. Unplugging a car that was already on the charger - your own, making way for the guest - does not end it, so if the guest plugged in before you switched it on, it runs until the 12 hours are up or you switch it off. It is not remembered across a restart, which puts Predbat back in charge.

While it is on, the guest's charging is counted as your car's charging - Predbat has no way to tell the two apart.
