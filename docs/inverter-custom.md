# Custom inverter definitions

For advanced users: describing an inverter Predbat does not support yet, and the options an inverter definition can set. For the inverters Predbat supports and the steps every set-up shares, see [Inverter setup](inverter-setup.md).

## I want to add an unsupported inverter to Predbat

- First copy one of the template configurations that is close to your system and try to configure it to match the sensors you have
- Create a GitHub ticket for support and add what you know to the ticket
- Then find out how to control your inverter inside Home Assistant, ideally share any automation you have to control the inverter
- You can create a new inverter type in `apps.yaml` and change the options as to which controls it has.
  A new type starts as a copy of the GivEnergy (`GE`) definition, so most options you leave out take the GivEnergy value (**rate_step_percent_of_capacity** is the exception: it defaults to 0) - set every option in the template below rather than only the ones you want to change
- You **must** set [inverter_type in apps.yaml](apps-yaml-inverter.md#inverter_type) with a custom name ('MINE' in the example below) - if you do not do this then Predbat stops with an error, as
  inverter_type has no default unless a component configures the inverter automatically
- Configure Predbat with the appropriate Home Assistant services to start charges and discharges, etc.
- If your inverter doesn't expose a sensor for its power limits, set them as **literal watt values** in `apps.yaml` (e.g. `inverter_limit: 5000` not `inverter_limit: 5`). Predbat's unit auto-conversion only fires for sensor references — literal values are taken as watts regardless. See [Inverter control configurations](apps-yaml-inverter.md#inverter-control-configurations) for the full list of affected keys.

The following template can be used as a starting point:

```yaml
  inverter_type: MINE
  inverter:
    name: "MINE"
    has_mqtt_api: False
    output_charge_control: "power"
    charge_control_immediate: False
    current_dp: 1
    charge_discharge_with_rate: False
    has_charge_enable_time: False
    has_discharge_enable_time: False
    has_target_soc: False
    target_soc_used_for_discharge: True
    has_reserve_soc: False
    has_timed_pause: False
    time_button_press: False
    support_charge_freeze: False
    support_discharge_freeze: False
    has_ge_inverter_mode: False
    has_idle_time: False
    has_time_window: False
    charge_time_format: "S"
    charge_time_entity_is_option: False
    can_span_midnight: False
    clock_time_format: "%Y-%m-%d %H:%M:%S"
    num_load_entities: 1
    soc_units: "%"
    write_and_poll_sleep: 2

  # Services to control charging/discharging
  charge_start_service:
    service: select.select_option
    entity_id: "select.solaredge_i1_storage_command_mode"
    option: "Charge from Solar Power and Grid"
  charge_stop_service:
    service: select.select_option
    entity_id: "select.solaredge_i1_storage_command_mode"
    option: "Charge from Solar Power"
  discharge_start_service:
    service: select.select_option
    entity_id: "select.solaredge_i1_storage_command_mode"
    option: "Maximize Self Consumption"
```

## Inverter control options

The following options are supported per inverter. A custom inverter type starts as a copy of the GivEnergy (`GE`) definition, so an option you do not set takes the GivEnergy value, except **rate_step_percent_of_capacity**, which defaults to 0.

### has_mqtt_api

When True the Home Assistant MQTT API will be used to issue control messages for the inverter

The MQTT/publish service is used with the topic as defined by **mqtt_topic** in `apps.yaml`

Messages will be sent through these controls:

Values that are updated:

- **topic**/set/reserve - payload=reserve
- **topic**/set/charge_rate - payload=new_rate
- **topic**/set/discharge_rate - payload=new_rate
- **topic**/set/target_soc - payload=target_soc

These three messages change between battery charge/discharge and auto (demand) mode:

- **topic**/set/charge - payload=charge_rate
- **topic**/set/discharge - payload=discharge_rate
- **topic**/set/auto - payload=true

### Service API

Predbat calls a Home Assistant service to control the inverter whenever that service is defined in `apps.yaml`; there is no option to turn this on. Some templates still set `has_service_api` and `has_rest_api`; Predbat ignores both.

For each service you wish to use it must be defined in `apps.yaml`.

There are two ways to define a service, the basic mode:

```yaml
  charge_start_service: my_service_name_charge
```

Will call `my_service_name_charge` for the charge start service.

Or the custom method where you can define all the parameter values passed to the service and use the default values from the template, or define your own:

```yaml
  charge_start_service:
    - service: my_charge_start_service
      device_id: "{device_id}"
      power: "{power}"
      soc: "{target_soc}"
      charge_start_time: "{charge_start_time}"
      charge_end_time: "{charge_end_time}"
```
Service parameters that resolve to `None` (for example, an unresolved placeholder) are omitted. All other resolved values, including `false`, `0` and empty strings, are passed to the service.

You can also call more than one service e.g:

```yaml
  charge_start_service:
    - service: my_charge_start_service
      device_id: "{device_id}"
      power: "{power}"
      soc: "{target_soc}"
    - service: switch.turn_off
      entity_id: switch.tsunami_charger
```

If you need to address the entity using Home Assistant's `target` syntax (e.g. copying an example from an
automation) rather than a flat `entity_id`, that's supported too:

```yaml
  charge_start_service:
    - service: input_boolean.turn_on
      target:
        entity_id: input_boolean.predbat_charge_start
```

`target` is the only key handled specially: it is pulled out and sent to Home Assistant as its own top-level
field. Every other key (`entity_id`, `device_id`, `option`, etc.) continues to be sent as part of the service
data, as before.

Note: By default the service will only be called once until things change, e.g. **charge_start_service** will be called once and then won't be called again until **charge_stop_service** stops the charge.
If however, you want the service to be called on each Predbat run then you should set **repeat** to True for the given service e.g:

```yaml
  charge_start_service:
    - service: my_charge_start_service
      device_id: "{device_id}"
      power: "{power}"
      soc: "{target_soc}"
      repeat: True
```

With more than one inverter, each inverter keeps its own record of what it last called, so a service is called once per inverter, even when the calls are identical (e.g. a stop for each inverter).
If one script controls every inverter, give it a per-inverter value so it only changes the inverter that is calling it.
Otherwise each inverter's call is applied to all of them, and because an inverter only calls again when its own call changes, whichever inverter changed most recently sets the mode of every inverter.
Unlike the list of services above, which calls several services in turn, a list value for a key such as `inverter_id` or `entity_id` is resolved per inverter (the first entry for inverter 0, the second for inverter 1), e.g.

```yaml
  charge_stop_service:
    - service: script.my_charge_stop
      inverter_id:
        - "0"
        - "1"
```

#### charge_start_service

Called to start a charge

The default options passed in are:

- device_id - as defined in `apps.yaml` by **device_id**
- target_soc - The SoC to charge to
- power - The charge power Predbat has set for this cycle, in watts, including a low power charge: read back from **charge_rate_percent** or a **charge_rate** entity. With `output_charge_control: "power"` and neither set (a plain number in **charge_rate** does not count), it is the rate Predbat last set, provided **charge_start_service** or **charge_freeze_service** sends `{power}` (the maximum, after any inverter limit, until Predbat sets one after a restart)
- charge_start_time - Start time for the charge
- charge_end_time - End time for the charge

#### charge_freeze_service

If defined will be called for freeze charge, otherwise, charge_start_service is used for freeze charge also.

Predbat also calls it to hold the battery once a charge reaches its target SoC, except at a 100% target. There it keeps calling charge_start_service and leaves the battery to stop accepting charge when full, because the SoC Predbat reads is rounded and would show 100% while the battery is still topping up.

Note that **switch.predbat_set_charge_freeze** must be turned on for Predbat to plan Freeze Charge activity, and as this is an expert mode option, Predbat's [Expert Mode](customisation.md#expert-mode) must be turned on first.

#### charge_stop_service

Called to stop a charge

- device_id - as defined in `apps.yaml` by **device_id**

#### discharge_start_service

Called to start a discharge

The default options passed in are:

- device_id - as defined in `apps.yaml` by **device_id**
- target_soc - The SoC to discharge to
- power - The discharge power Predbat has set for this cycle, in watts: read back from **discharge_rate_percent** or a **discharge_rate** entity. With `output_charge_control: "power"` and neither set (a plain number in **discharge_rate** does not count), it is the rate Predbat last set, provided **discharge_start_service** or **discharge_freeze_service** sends `{power}` (the maximum, after any inverter limit, until Predbat sets one after a restart)

When Predbat changes the start or end time of the export window it waits 30 seconds before calling **discharge_start_service**.
If your services do their own sequencing you can shorten or remove this wait with [discharge_window_service_write_delay](#discharge_window_service_write_delay).

#### discharge_freeze_service

If defined will be called for Discharge freeze, otherwise, discharge_start_service is used for freeze discharge also.

#### discharge_stop_service

Called to stop a discharge, if not set then **charge_stop_service** will be used instead

- device_id - as defined in `apps.yaml` by **device_id**

### output_charge_control

Controls what charge control units are to be used when starting charging. Set to "power", "current" or "none".

When set to "power", Predbat will use the inverter sensors configured as **charge_rate** and **discharge_rate** in `apps.yaml` to set the inverter charge/discharge power levels. These inverter sensors must be in watts.

When set to "current", Predbat will use the inverter sensors configured as  **timed_charge_current** and **timed_discharge_current** in `apps.yaml` to set the inverter charge/discharge current levels. These inverter sensors must be in amps.<BR>
Additionally if you are using "current" control for your inverter you must set **battery_voltage** in `apps.yaml` to your nominal maximum battery voltage (NB: not the current battery voltage)
as Predbat will use this to convert its output commands from watts to amps for the inverter.

### charge_control_immediate

When True, the inverter uses **timed_charge_current** and **timed_discharge_current** in `apps.yaml` to control charging and discharging by setting current levels directly, instead of following a time-based plan.

### current_dp

Sets the number of decimal places to be used when setting the current in Amps, which should be 0 or 1.

### charge_discharge_with_rate

When True, the inverter requires that when charging the discharge rate must set be 0; and vice-versa, when discharging the charge rate must be set to 0.

When False, the charge/discharge rate does not have to change.

### has_charge_enable_time

When True, Predbat uses the **scheduled_charge_enable** switch configured in `apps.yaml` to enable/disable timed charging on the inverter.

### has_discharge_enable_time

When True, Predbat uses the **scheduled_discharge_enable** switch configured in `apps.yaml` to enable/disable timed discharging on the inverter.

### has_target_soc

When True, Predbat uses the **charge_limit** sensor configured in `apps.yaml` to set the target charge SoC % setting for the inverter. The charge limit is the limit that the inverter will charge the battery up to.
When False, charging will be turned on and off by Predbat rather than the inverter doing it based on the target SoC %.

### target_soc_used_for_discharge

When True, Predbat will use the **charge_limit** sensor configured in `apps.yaml` to control the target discharge SoC% for the inverter.

When False, Predbat will not adjust the **charge_limit** sensor when discharging.

### has_reserve_soc

When True, Predbat uses the **reserve** sensor configured in `apps.yaml` to set the discharge reserve SoC % for the inverter. The reserve SoC is the target % to discharge the battery down to.
When False, discharging will be turned on and off by Predbat rather than the inverter doing it based on discharge SoC %.

### has_timed_pause

When True, Predbat uses the **pause_mode** and optional **pause_start_time** and **pause_end_time**  settings in `apps.yaml` to pause the inverter from charging and discharging the battery. This setting is for GivEnergy systems only right now.

### time_button_press

When True, the inverter requires a button press to update the inverter registers from the Home Assistant values.

The `apps.yaml` setting **charge_discharge_update_button** is the entity name of the button that Predbat will "push" to update the inverter registers.

### support_charge_freeze

When True, the inverter supports charge freeze modes.

### support_discharge_freeze

When True, the inverter supports discharge freeze modes.

### support_feedin_first

When True, the inverter's Freeze Export is a genuine "Feed-in First" mode - it prioritises house load,
then grid export, and only puts what is left into the battery. Predbat then models solar above your
export limit as charging the battery rather than being clipped and lost.

Optional and defaults to False, because most inverters implement Freeze Export by simply disabling
charging, so that surplus really is clipped - modelling recapture on those would credit the battery
with energy it never receives. Only set it True for hardware where Freeze Export selects an
export-first work mode: FoxESS and FoxCloud, Solis FB00 local Modbus (`GS_fb00`), and the SolisCloud ("Feed-in priority"), SolaxCloud
("Feed-in"), SunsynkCloud and DeyeCloud ("Selling First") integrations.

Recapture is additionally gated on the `apps.yaml` setting
[inverter_can_charge_during_export](apps-yaml-inverter.md#inverter_can_charge_during_export), so setting that
to `false` disables it regardless.

### has_ge_inverter_mode

When True, the inverter supports the GivEnergy inverter modes (ECO, Timed Export etc).

### has_ge_eco_toggle

Optional, defaults to False. When True, the inverter has a GivEnergy-style Eco on/off switch instead of a mode selector: **inverter_mode** in `apps.yaml` must be a switch (or an input_boolean), which Predbat turns off to export and on otherwise.

### has_idle_time

When True, the inverter has an idle time register which must be set to the start and end times for Eco mode.  **idle_start_time** and **idle_end_time** must be configured in `apps.yaml` to the appropriate inverter controls. No built-in inverter type uses it: a GivEnergy EMS used to, through its discharge slot 1, but that slot must stay 00:00-23:59. If you name that slot as **idle_start_time** and **idle_end_time** on an inverter of type `GEE`, Predbat keeps it at 00:00-23:59 while it is in control and not read only.

### has_time_window

Not currently used by Predbat: setting it to True or False makes no difference to which entities Predbat writes, and
in particular it does not stop Predbat writing the charge and discharge start and end times.

**set_charge_window** and **set_discharge_window** are not `apps.yaml` options either. If you add them to `apps.yaml`
they are ignored, even when set to `false`. Whether Predbat writes the charge and discharge windows is decided by the
[Predbat mode](customisation.md#predbat-mode) alone: Control charge writes the charge window, Control charge & discharge
writes both, and Monitor and Control SoC only write neither (except to reset them when the Predbat mode or the read-only switch is changed).

On an inverter with **has_discharge_enable_time** set to False, a discharge window that is turned off is written as
00:00:00 - 00:00:00, and likewise a charge window that is turned off when **has_charge_enable_time** is False. See the warning in the [apps.yaml schedule settings](apps-yaml-inverter.md#schedule) on why you should not map the
window times to your inverter's real time entities when it is controlled through services or a script.

### charge_time_format

This setting is used to control what format of charge and discharge times the inverter requires.

When set to "HH:MM:SS", Predbat will control the inverter charge/discharge start and end times by setting the entities defined by **charge_start_time**, **charge_end_time**, **discharge_start_time** and **discharge_end_time** in `apps.yaml`.

The format of these entities depends on **charge_time_entity_is_option** as defined below.

When set to "H M", Predbat will control the inverter charge/discharge start and end times by setting the entities defined by **charge_start_hour**, **charge_start_minute**, **charge_end_hour**, **charge_end_minute**,
**discharge_start_hour**,  **discharge_start_minute**, **discharge_end_hour** and **discharge_end_minute** in `apps.yaml`.

These entities are used to set the start and end hours and minutes of charges and discharges.

When set to "H:M-H:M", Predbat will control the inverter charge/discharge start and end times by setting the entities defined by **charge_time** and **discharge_time** in `apps.yaml`.
The entities take a single time range value in the format "*start hour*:*start minute*-*end hour*:*end minute*"

Any other value (the built-in service-controlled types use "S") means the inverter has no charge or discharge time entities of its own.
With any format other than "HH:MM:SS", Predbat creates its own **charge_start_time**, **charge_end_time**, **discharge_start_time** and **discharge_end_time** entities to keep track of its windows if they are not set in `apps.yaml`; on a service-controlled inverter, leave them unset (see the warning above).

### charge_time_entity_is_option

When True, **charge_start_time** **charge_end_time** **discharge_start_time** and **discharge_end_time** are all option selectors for time in the format HH:MM:SS (e.g. 12:23:00) where seconds are always 00.

When False, these entities are all number values.

### can_span_midnight

When True, start and end times for charge and discharge can span midnight e.g. 23:00:00 - 01:00:00 is a 2-hour slot.

When False, start and end times can't span midnight and Predbat will control the inverter with separate charges/discharges up to and then after midnight if required by the plan.

An individual inverter can also be restricted by giving its **charge_start_time** entity a `can_span_midnight` attribute set to `false`. This applies to that inverter only, so one device can be same-day while others of the same type still span midnight. The attribute can only restrict: setting it to `true` does not override an inverter type that cannot span midnight.

### clock_time_format

Defines the time format of the inverter clock setting **inverter_time** in `apps.yaml`

### num_load_entities

Enables you to define additional house load power sensors in `apps.yaml` in addition to the default **load_power** sensor.  e.g. if set to 2 then Predbat will additionally use **load_power_1** and **load_power_2** settings in `apps.yaml`.
This setting might be required for 3-phase inverters.

### soc_units

Defines the units of the SoC setting (currently not used), it defaults to "%".

### write_and_poll_sleep

Sets the number of seconds between polls of inverter settings.

### discharge_window_service_write_delay

Optional, defaults to 30. The number of seconds Predbat waits after it has rewritten the start or end time of the export (discharge) window, before it changes the inverter mode
and calls **discharge_start_service**. The wait gives GivTCP time to apply the new window, and you will see `Sleeping (workaround) 30 seconds as start/end of discharge window was just adjusted` in the log while it happens.

If you control the inverter through the [Service API](#service-api) with your own scripts, which do their own sequencing and settling, you can set this lower, or to 0 to skip the wait, so that
**discharge_start_service** is called as soon as the window has been written. Add it to the `inverter:` block in `apps.yaml`, alongside the other options there:

```yaml
  inverter:
    discharge_window_service_write_delay: 0
```

Leave it at the default for GivEnergy inverters controlled through GivTCP.

### rate_step_percent_of_capacity

Optional, defaults to 0. Set it when the inverter stores its charge and discharge rates in steps of this percentage of nominal battery capacity (the built-in GivEnergy `GE` type uses 1).
Predbat then accepts a rate read-back up to one step *below* the rate it wrote, rather than re-writing it every cycle.
A capped forced export (the rate Predbat lowers as the battery nears its export target) is written as a whole step at or below the cap, and any read-back up to the cap itself is accepted, so it works whether the inverter rounds its rates down or to the nearest step.
Any other rate read-back above the rate written still has to be within 5% of the rate ceiling. An inverter that rounds to the nearest step can read back up to half a step over, so if its rate ceiling is below about 10% of its battery capacity in watts, Predbat may re-write those rates every cycle.

### reserve_above_soc_charges_from_grid

Optional, defaults to False. Set it True when setting the reserve above the battery's current SoC makes the inverter charge from the grid to reach it (a Tesla Powerwall does this, even with grid charging disallowed).
Predbat then holds the battery with a reserve no higher than the current SoC, rather than one percent above the target, so a hold does not turn into a grid import.

### reserve_full_only_above_80

Optional, defaults to False, and only has an effect together with **reserve_above_soc_charges_from_grid**. Set it True when the inverter honours no reserve between 80% and 100% (a Tesla Powerwall). Above 80%, a hold that must not discharge at all (for example while a car is charging) then asks for a 100% reserve, accepting a top-up from the grid.

### reserve_via_discharge_rate

Optional, defaults to False. For an inverter with no reserve setting (**has_reserve_soc** False) on which a discharge rate of zero stops the battery discharging but still lets solar charge it (Sigenergy).
When True, Predbat holds the battery at the reserve by setting the discharge rate to zero as the SoC nears it, instead of letting the inverter discharge down to its own cut-off.

### min_export_minutes

Optional, defaults to 5. The shortest export window, in minutes, that the inverter can act on. Predbat never plans an export window shorter than this, and with several inverters the largest value applies. The built-in Tesla Powerwall `TESLA` type uses 10, because a Powerwall takes a couple of minutes to start exporting (#6434).

### charge_time_snap and discharge_time_snap

Optional, both default to 1, which writes window times to the minute as before. Set them to the minute step your inverter accepts charge (**charge_time_snap**) and export (**discharge_time_snap**) window times on, when that is coarser than the 5 minutes Predbat plans in.
For example, a Solar Assistant time select that offers only `:00`, `:15`, `:30` and `:45` rejects a 20:55 start, and Predbat would retry the same time on every cycle (#4947).

The value must be a number of minutes that divides an hour evenly: 1, 2, 3, 4, 5, 6, 10, 12, 15, 20, 30 or 60. Anything else is reported as an apps.yaml validation error and ignored, so the times are written unsnapped.

Predbat rounds the start of a window up and its end down onto that step, so the inverter never charges or exports outside the planned window: an export planned for 20:55 - 21:31 is written as 21:00 - 21:30. The planned target SoC is not changed.
A window that does not contain a whole step starting on that grid is written with the same start and end time and with scheduled charge or export turned off, so it does not run although the plan still shows it.
For such an export Predbat also does not start an immediate export (for example a **discharge_start_service**): the inverter stays in Demand mode until the next window it can write.
Length alone does not decide this: with a 30-minute step a 45-minute charge planned for 02:05 - 02:50 holds no whole 30-minute step from :00 or :30, so it is written as 02:30 - 02:30. With a 15-minute step the 5 and 10 minute export windows Predbat often plans never run.
To stop Predbat planning those short exports in the first place, set **min_export_minutes** (above) in the same `inverter` block, for example to 15. That does not prevent every collapse: a 20-minute export from 20:50 to 21:10 still holds no whole 15-minute step from :00, :15, :30 or :45.
Predbat logs a warning, once per window, when this happens. The step is applied only when the times are written, so the plan itself does not know about it.
An end time of 23:59, which Predbat uses for midnight on an inverter that cannot span midnight, is also rounded down, to 23:45 with a 15-minute step.

You can set these for a built-in inverter type without redefining it, by giving just these keys in an `inverter` block:

```yaml
  inverter_type: SA
  inverter:
    charge_time_snap: 15
    discharge_time_snap: 15
```

With several inverters, give `inverter` as a list with one block per inverter. Inverters of the same type share one definition, so give them the same values.

<!-- markdownlint-enable MD046 -->
