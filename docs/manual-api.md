# Manual API

**CAUTION** This is an expert feature only, you can break Predbat if you set the wrong things here.

While for most people Predbat will do what you want without any adjustments there are some special cases where users wish to write some more complex automations which override Predbat settings.

For settings inside Home Assistant e.g. switch.predbat_*, select.predbat_* and input_number.predbat_* you can already use an automation to change these values.

For settings in `apps.yaml` it's very difficult or impossible to update them via an automation.

For this reason, there is a selector called **select.predbat_manual_api** which works a bit like the manual override ones but this can have new values added using the select API in Home Assistant.
The only function the selector itself serves is to store override commands, you can clear from the selector but you have to set them using a service call.

Certain settings in `apps.yaml` may be overridden using this method.

Each override is in a string format and works a bit like a web URL, setting the command and the values.

## Data retention

The data for overrides is kept inside the Home Assistant selector itself and so will survive a reboot. There is likely a limit to the size of this data so be sure to remove
old overrides when you are done with them. Keep in mind it's easy to lose all of the overrides with the 'off' option so do not keep important data here only use it for short-term automations.

## Supported command formats

The supported formats are:

```text
off
<command>=<value>
<command>(index)=<value>
<command>?<name>=<value>
<command>(index)?<name>=<value>
<command>?<name>=<value>&<name2>=<value2>
<command>(index)?<name>=<value>&<name2>=<value2>
```

Commands are disabled again by putting them in square brackets e.g:

```text
[<command>?<name>=<value>&<name2>=<value2>]
````

Below is an example of setting a rate override, you can clear all overrides by calling 'off' or this specific one only by calling the same thing again but in square brackets []

For the rates you can use **rates_export_override** or **rates_import_override** with all the [same rate override options as apps.yaml](energy-rates.md#manually-over-riding-energy-rates), but in a URL type format:

```text
rates_export_override?start=17:00:00&end=19:00:00&rate=0
```

See below for an [example of using the API to over-ride predicted house load]

If you override a single value item in a list with something like:

```text
inverter_limit(0)=4000
```

To disable this override again:

```text
[inverter_limit(0)=4000]
```

If you omit the index then all entries in the list will be overridden, except for list settings that hold several simultaneous time windows (**rates_export_override** and **rates_import_override**). For those, each no-index command you send is kept as a separate window rather than replacing the previous one, so you can stack multiple overrides at once, e.g:

```text
rates_export_override?start=17:00:00&end=19:00:00&rate=0
rates_export_override?start=22:00:00&end=23:00:00&rate=5
```

Sending the exact same command again removes it (equivalent to putting it in square brackets), rather than adding a duplicate.

To disable all overrides

```text
off
```

### Supported overrides

The following `apps.yaml` settings can be overridden using predbat_manual_api:

- rates_export_override
- rates_import_override
- inverter_limit
- export_limit
- days_previous
- days_previous_weight
- inverter_battery_rate_min
- inverter_reserve_max
- battery_rate_max
- car_charging_soc
- car_charging_limit
- car_charging_battery_size
- battery_scaling
- forecast_hours
- import_export_scaling
- inverter_limit_charge
- inverter_limit_charge_dc
- inverter_limit_discharge
- inverter_limit_export

### Stopping the battery charging or discharging with inverter_limit_charge and inverter_limit_discharge

You can set **inverter_limit_charge** or **inverter_limit_discharge** to 0 to stop the battery charging or discharging, for example:

```text
inverter_limit_charge(0)=0
```

Many inverters will still trickle charge or discharge at around 150-200W when the rate is set to 0.
If your inverter has a pause mode (for example GivEnergy), Predbat therefore also sets the inverter's pause mode to match the limits:

| `inverter_limit_charge` | `inverter_limit_discharge` | Pause mode |
| --- | --- | --- |
| 0 | 0 | Pause both |
| 0 | above 0 | Pause charge |
| above 0 | 0 | Pause discharge |
| above 0 | above 0 | Disabled (unless Predbat itself needs a pause) |

- This only applies to inverters that have a pause mode. Other inverters continue to rely on the rate alone.
- It only applies when Predbat is controlling the charge and export windows (**Control charge** and **Control charge & discharge** modes).
In **Monitor** and **Control SoC only** modes Predbat does not change the inverter's pause mode because of these limits.
- If Predbat already needs a pause, for example for [Freeze Export during Demand](customisation.md#freeze-export-during-demand), the two are combined,
so a pause of charge plus a discharge limit of 0 gives Pause both.
- Predbat's inverter balancing also sets the charge or discharge rate of an inverter to 0. In **Control charge** and **Control charge & discharge** modes it also sets the pause mode in the same way. In **Monitor** and **Control SoC only** modes it does not change the pause mode.
- When the limit is set back above 0, or balancing releases the inverter, the pause mode is set back to Disabled.

## Example solution to over-ride predicted house load

Prior to the addition of **select.predbat_manual_load_adjust** a common feedback was that Predbat did not have a mechanism to alter the predicted house load,
for example ignoring the effects of extra washing load in the past, or to take account of planned extra load such as cooking a big Sunday dinner.

The Predbat manual API provides a mechanism to meet this need by setting an export (or import) rates override, not changing the actual rate, but scaling the predicted load through an adjustment percentage factor.

Now that you can use the manual load adjust selector to add a positive or negative adjustment to the predicted load, this example solution is retained just as a worked example of how you can use the manual API to overwrite `apps.yaml` settings.

1. Control variables

Create a date/time helper called predbat_override_date of type date, another called predbat_override_start_time of type time, and a third called predbat_override_end_time also of type time.

Create an input number helper called predbat_override_load_percent. I made it an input field and with a maximum value of 5.

These will hold the date, start time, end time and load adjustment percentage.

2. Create an automation script to send the event details to Predbat:

```yaml
alias: Send Load Adjustment details to Predbat manual API
sequence:
  - action: select.select_option
    data:
      option: >-
        rates_export_override?date={{
        states('input_datetime.predbat_override_date')| as_timestamp |
        timestamp_custom('%Y-%m-%d') }}&start={{
        states('input_datetime.predbat_override_start_time')
        }}&end={{
        states('input_datetime.predbat_override_end_time')
        }}&load_scaling={{
        states('input_number.predbat_override_load_percent')|float }}
    target:
      entity_id: select.predbat_manual_api
mode: single
description: ""
```

The script collects the above input variables, and sends these to Predbat as an export rate override.

3. Dashboard:

On an existing Home Assistant dashboard, or on a new one, create a control of type 'entities' and paste the following in:

```yaml
type: entities
entities:
  - entity: input_datetime.predbat_override_session_date
  - entity: input_datetime.predbat_override_start_time
  - entity: input_datetime.predbat_override_end_time
  - entity: input_number.predbat_override_load_percent
  - type: button
    name: Send Load Adjustment details to Predbat
    icon: mdi:script-text-play-outline
    action_name: Execute
    tap_action:
      action: perform-action
      perform_action: script.send_load_adjustment_details_to_predbat_manual_api
```

You simply enter the date, start time, end time and load percentage adjustment (e.g. 0.5=50%), then click the 'Execute' button.
The load adjustment details will be sent to the Predbat manual API and you will see the load change and a small +/- symbol against the export rate in the Predbat plan.

## Updating additional house load forecasts

Named entries configured with [house_load_additional_forecast](apps-yaml-forecasts.md#additional-house-load-forecast) can be updated from a Home Assistant automation using **select.predbat_load_forecast_delta_api**. This uses Home Assistant's standard **select.select_option** action, so it is visible in Developer Tools and automations.

For example, to schedule a dishwasher load:

```yaml
action: select.select_option
target:
  entity_id: select.predbat_load_forecast_delta_api
data:
  option: "dishwasher?start_time=20:00&duration=2.0&energy=1.2"
```

The **energy** value is the total kWh across the full duration. Predbat divides it across the generated plan slots.

Forecasts created through **select.predbat_load_forecast_delta_api** are one-shot dynamic loads. Predbat publishes a delete button for each of these forecasts, for example **button.predbat_load_forecast_delta_dishwasher_delete**. A fixed request is removed at the end of its fixed window; a flexible request is removed at the end of its first selected run. If you want the same forecast again, send the select command again.

When a one-shot forecast is received, Predbat stores its requested window in the selector option, so it survives Home Assistant or Predbat restarts and does not move at midnight. For a fixed request that is also its run window. For a flexible request it is the window in which Predbat chooses the first suggested run.
An omitted **start_time** means the current Predbat plan slot when the API request is received. Sending an active command again preserves that frozen request time; delete the forecast first if you need a fresh window.

A **start_time** of just a time, such as `13:00`, means the next 13:00 window that has not finished, which is today if it is still to come. To schedule a load on a later day, put the day in front of the time in the same format as the manual override selectors, for example `dishwasher?start_time=Mon 13:00&duration=2&energy=1.2`. Use the three-letter day names Mon, Tue, Wed, Thu, Fri, Sat and Sun. Predbat uses that day's window if it has not finished yet, which includes one running now. If the window has already finished, it uses the same day next week.

Predbat only plans as far ahead as [forecast_hours](apps-yaml.md#forecast_hours), which defaults to 48 hours. A load that starts further ahead is kept, and is planned once it comes within range. A day can only be given in the **start_time** of an API command. Give **end_time** as a time only, or use **duration**. A daily `house_load_additional_forecast` entry in `apps.yaml` with a day in its **start_time** is rejected.

Predbat publishes each named load as a binary sensor, for example **binary_sensor.predbat_load_forecast_delta_dishwasher**. Common attributes include **target_times**, **total_energy**, **requested_start**, **requested_end**, and **expires_at**; flexible forecasts also publish **suggested_start**, **suggested_end**, **selection_reason**, **candidate_count**, **selected_metric**, **baseline_metric**, and **selection_locked**.
Fixed forecasts describe future demand at a supplied time; flexible forecasts additionally choose a suggested start time. Predbat never starts the appliance itself - use **suggested_start** in your automation.

While a one-shot forecast is active, Predbat preserves hidden request and selected-window metadata in the stored selector option so the schedule survives Home Assistant or Predbat restarts. Sending the same command again while it is still active does not reset the frozen request time or move a locked/running forecast. Sending a flexible request with a different deadline, duration or energy before its run starts keeps the frozen request time, but works out the deadline and suggested start again. To force a fresh schedule, press the forecast delete button first and then send the request again.

If the appliance can run at any time before a deadline, send `mode=flexible`. For flexible loads, `start_time` is the earliest allowed start and `end_time` means done by. Predbat chooses the best block using the full prediction metric, so the selection considers solar, battery state, import/export rates, losses, and the current plan rather than just the import rate:

```yaml
action: select.select_option
target:
  entity_id: select.predbat_load_forecast_delta_api
data:
  option: "dishwasher?enabled=true&mode=flexible&start_time=22:00&end_time=07:00&duration=2.0&energy=1.2"
```

To allow the dishwasher to start any time from now but be done by 07:00, omit `start_time`:

```yaml
action: select.select_option
target:
  entity_id: select.predbat_load_forecast_delta_api
data:
  option: "dishwasher?enabled=true&mode=flexible&end_time=07:00&duration=2.0&energy=1.2"
```

For one-shot forecasts created through **select.predbat_load_forecast_delta_api**, an omitted `start_time` is frozen to the current Predbat plan slot when the command is received. This prevents the published `requested_start` moving forward on later replans. If the forecast is still active, sending the same command again preserves that frozen request time and any selected or locked window. A request whose duration does not fit between `start_time` and `end_time` is refused, with a warning in the log. Delete the active forecast first if you need a fresh request time. An omitted `end_time` uses the forecast horizon at receipt, without dropping an explicit earliest `start_time` or extending the deadline on later updates. An unselected static YAML load with no `start_time` instead uses the current plan slot. Its selected window is retained across updates while Predbat keeps running, but unlike one-shot API metadata it is not restored after a Predbat restart.

For a one-shot flexible API request, the deadline bounds the **first** suggested run; it is not an automatic retry period. When `suggested_start` is reached, Predbat locks and consumes the request, assumes the automation started the appliance, and removes the request at that selected run's end. If the appliance fails to start, press its delete button and send the request again. Automatic retries would need an explicit appliance-start confirmation so a successful run is not modelled or triggered twice.

A typical dishwasher automation can therefore send a one-shot flexible request when the dishwasher is ready:

```yaml
action: select.select_option
target:
  entity_id: select.predbat_load_forecast_delta_api
data:
  option: "dishwasher?enabled=true&mode=flexible&end_time=07:00&duration=5&energy=0.7"
```

Use **suggested_start** from **binary_sensor.predbat_load_forecast_delta_dishwasher** to trigger the appliance start automation. Use **button.predbat_load_forecast_delta_dishwasher_delete** if you need to cancel the one-shot request before it expires.

### Example dishwasher scheduling automations

The following example uses two Home Assistant automations:

- Request a Predbat flexible load schedule when the dishwasher is ready.
- Start the dishwasher when Predbat reaches the published **suggested_start**.

Replace the switch, sensor, device ID, program, and option names with the entities and values for your dishwasher.

```yaml
alias: Dishwasher - Request Predbat Schedule
description: Request cheapest dishwasher run window from Predbat
triggers:
  - trigger: state
    entity_id: switch.dishwasher_power
    to: "on"
conditions: []
actions:
  - delay:
      seconds: 300
  - condition: state
    entity_id: sensor.dishwasher_operation_state
    state: ready
  - wait_template: |
      {{ is_state('sensor.dishwasher_door', 'closed') }}
    timeout: "00:01:00"
    continue_on_timeout: false
  - action: select.select_option
    target:
      entity_id: select.predbat_load_forecast_delta_api
    data:
      option: >-
        dishwasher?enabled=true&mode=flexible&end_time=07:00&duration=5&energy=0.7
mode: single
```

The next automation checks every 5 minutes and starts the dishwasher once the current time reaches Predbat's **suggested_start**.

```yaml
alias: Dishwasher - Start On Predbat Schedule
description: Start dishwasher at Predbat suggested start time
triggers:
  - trigger: time_pattern
    minutes: /5
conditions:
  - condition: template
    value_template: |
      {{
        state_attr(
          'binary_sensor.predbat_load_forecast_delta_dishwasher',
          'suggested_start'
        ) is not none
      }}
  - condition: template
    value_template: |
      {% set start = state_attr(
        'binary_sensor.predbat_load_forecast_delta_dishwasher',
        'suggested_start'
      ) %}
      {% if start %}
        {{ now().timestamp() >= as_timestamp(start) }}
      {% else %}
        false
      {% endif %}
actions:
  - if:
      - condition: state
        entity_id: switch.dishwasher_power
        state: "off"
    then:
      - action: switch.turn_on
        target:
          entity_id: switch.dishwasher_power
        data: {}
      - delay:
          seconds: 20
  - condition: state
    entity_id: sensor.dishwasher_operation_state
    state: ready
  - condition: state
    entity_id: sensor.dishwasher_door
    state: closed
  - choose:
      - conditions:
          - condition: time
            after: "22:00:00"
            before: "06:00:00"
        sequence:
          - action: home_connect.set_program_and_options
            data:
              device_id: YOUR_DISHWASHER_DEVICE_ID
              affects_to: active_program
              program: dishcare_dishwasher_program_eco_50
              dishcare_dishwasher_option_silence_on_demand: true
    default:
      - action: home_connect.set_program_and_options
        data:
          device_id: YOUR_DISHWASHER_DEVICE_ID
          affects_to: active_program
          program: dishcare_dishwasher_program_eco_50
mode: single
```

You can add appliance-specific options, such as quiet or night mode, inside the Home Connect action if your appliance supports them.

Use `enabled: false` in `apps.yaml` to keep static load injection profiles visible but inactive. An automation turns one on by sending an API forecast with the same name that includes `enabled=true` (for example `heating?enabled=true`); a command without it keeps the profile disabled. Sending `mode=fixed` for a flexible profile runs it for its `duration` from `start_time`; the profile's done-by `end_time` is not used.

A command removed with square brackets, for example `[heating?start_time=17:00&duration=2&energy=2]`, is matched by name, so it does not need to repeat the arguments exactly.

For advanced cases, you can use **slot_energy** instead when you want to set kWh per Predbat plan slot directly. With the default 30-minute plan interval, `slot_energy: 0.5` adds 0.5kWh to each slot for two hours.

You can also include **weighting** to model a higher load at the start of a cycle:

```yaml
action: select.select_option
target:
  entity_id: select.predbat_load_forecast_delta_api
data:
  option: "dishwasher?start_time=20:00&duration=2.0&energy=1.2&weighting=2|2|*"
```

With **energy**, weighting redistributes the total energy without changing the total. With **slot_energy**, weighting multiplies the per-slot energy. Use `|` as the weighting separator when sending commands through **select.predbat_load_forecast_delta_api**, because Home Assistant select options are stored as comma-separated values internally.

## Manual API Sample Script

The following script is one example of how the manual API can be wrapped behind a friendly script interface in home assistant. The script provides the ability to schedule an additional house forecast load. It optionally also allows overriding the start time and day of week, along with the duration in half-hour increments.

It can be added into home assistant by creating a new script and choosing edit in YAML from the toast menu and pasting the contents below.

The script has an example set of named loads. You should change these to suit your setup. Modify the selector options for `load_type` near the bottom of the script to include the case-insensitive names of loads you defined in `apps.yaml`.

```yaml
sequence:
  - variables:
      option: >-
        {% set mode = (load_type if load_type is defined else '???') | lower %}
        {% set start = start_time if start_time is defined else '???' %}
        {% set duration = (run_duration | float ) if run_duration is defined else '???' %}
        {% set dow = "" if day_of_week is not defined or day_of_week == "Default" else ("%s " | format(day_of_week[:3])) %}
        {% if mode == '???' or start == '???' %}
          {{ "???" }}
        {% else %}
          {% set time = ':'.join((start_time).split(':')[:2]) %}
          {% if duration != '???' %}
            {{ "%s?enabled=true&start_time=%s%s&duration=%.2f" | format(mode, dow, time, duration) }}
          {% else %}
            {{ "%s?enabled=true&start_time=%s%s" | format(mode, dow, time) }}
          {% endif %}
        {% endif %}
  - if:
      - condition: template
        value_template: '{{ option != "???" }}'
    then:
      - action: select.select_option
        metadata: {}
        target:
          entity_id: select.predbat_load_forecast_delta_api
        data:
          option: '{{ option }}'
    else:
      - stop: Missing or invalid script parameter.
        error: true
fields:
  load_type:
    selector:
      select:
        options:
          - Dishwasher
          - Washing
          - Drying
          - Oven
    default: Washing
    required: true
    name: Load Type
  start_time:
    selector:
      time: {}
    name: Start Time
    default: '13:00:00'
    required: true
  day_of_week:
    selector:
      select:
        options:
          - Default
          - Monday
          - Tuesday
          - Wednesday
          - Thursday
          - Friday
          - Saturday
          - Sunday
    name: Day of Week
    default: Default
    required: false
  run_duration:
    selector:
      number:
        min: 0.5
        max: 5
        step: 0.5
        unit_of_measurement: h
    name: Run Duration
    required: false
alias: Schedule Load
description: ''
icon: mdi:lightning-bolt
```

The template file `example_named_loads.yaml` provides an example lovelace card which will list the currently queued named loads along with providing the option to unschedule them. Finally the card also includes a button to show the script to allow scheduling a load - it assumes the script is called `script.schedule_load`.

![IMAGE](images/example_named_loads.png)
