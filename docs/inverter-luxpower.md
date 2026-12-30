# LuxPower

For the inverters Predbat supports and the steps every set-up shares, see [Inverter setup](inverter-setup.md).

This requires the LuxPython component which integrates with your Lux Power inverter

- Copy the template `luxpower.yaml` from templates over the top of your `apps.yaml`, and edit inverter and battery settings as required

- Predbat should have access to the full usable capacity of your battery system. In the LuxPowerTek web portal (not the app), ensure that:

    - **System Charge SOC Limit (%)** is set to 100% (default).
    - **On-Grid Cut-Off SOC (%)** is set to 100% minus battery depth of discharge(%). Depending on your battery, this is typically between 20% and 0%.

- Make sure Predbat's minimum reserve is at least 1% above the inverter's **Start AC Charge SOC (%)**.
  The inverter rejects an AC charge SOC limit at or below Start AC Charge SOC. When Predbat turns charging off, for
  example outside a charge window or around an export, it writes its minimum reserve to that limit. That minimum is the
  higher of **input_number.predbat_set_reserve_min** (4% by default) and `battery_min_soc` (in the template, the
  inverter's On-Grid Cut-Off SOC). If it is too low, the write fails on every run with a warning like
  `Trying to write 4 to charge_limit didn't complete` and the status shows errors.
  Start AC Charge SOC is only shown in the LuxPowerTek app, not in the web portal, although some Home Assistant
  integrations (such as the LuxPower cloud integration) expose it as an `ac_charge_start_soc` number. Either:

    - raise `input_number.predbat_set_reserve_min` (and `predbat_set_reserve_min_1`, `_2`... for each further
      inverter) to at least Start AC Charge SOC + 1% - for example 6% if Start AC Charge SOC is 5%. Predbat then also
      plans never to use the battery below that level; or
    - lower Start AC Charge SOC in the LuxPowerTek app to below Predbat's minimum reserve.

- If you want to use Predbat in **Control charge** mode, go to the LuxPowerTek app or web portal and set all start and end time slots for AC Charge to `00:00`.
  For **Control charge and discharge** mode, set all AC Charge and Forced Discharge slots to `00:00`.
  Predbat only uses the first time slots and will set these automatically.

- LuxPower does not have a SoC max entity in kWh and the SoC percentage entity never reports the battery reaching 100%, so create the following template helper sensors:

```yaml
name: Lux SoC Max kWh
template:
  {{ (states("sensor.lux_battery_capacity_ah") |float) *
     (states("sensor.lux_battery_voltage_live") | float) / 1000}}
unit of measurement: kWh
device class: Energy
state class: Total
```

```yaml
name: Lux Battery SoC Corrected
template:
  {% set soc = states('sensor.lux_battery')|int %}
  {% set charging_stopped = states('sensor.lux_bms_limit_charge_live')|float == 0 %}
  {% if charging_stopped and soc > 97 %}
    100
  {% else %}
    {{ soc }}
  {% endif %}
unit of measurement: %
device class: Battery
state class: Measurement
```

- Create the following number helper. The maximum value (in Watts) can be found in your inverter data sheet.
  A more accurate figure can be obtained by observing the flow chart in the Monitor section of the LuxPower app/portal
  or by inspecting `sensor.lux_battery_flow_live` when the battery is force charging or discharging.

```yaml
name: Battery Rate Max
entity_id: input_number.battery_rate_max
minimum value: 0
maximum value: YOUR_INVERTER_MAXIMUM_CHARGE/DISCHARGE_RATE
unit of measurement: W
```

Thanks to the work of **@brickatius**, the following automations and configurations enable LuxPower inverters to provide **Freeze Charging** and **Freeze Exporting** functionality when Predbat is operating in **Control charge and discharge** mode.

---

**Important:**
The Freeze Charging and Freeze Exporting setup described below relies on a set of carefully designed helpers and automations that work together.
Each component has a specific role in safely entering, maintaining, and exiting Freeze Charging mode.
Removing or skipping any part can lead to missed triggers, stuck AC charging, or incomplete cleanup.
For reliable operation, make sure all helpers and automations in this section are created exactly as described before using Freeze Charging or Freeze Exporting modes.
All of the automations apart from LuxPower HA Startup Reset remain disabled when Predbat is not Freeze Charging.

---

## Freeze Charging

**Note:**
Although LuxPower inverters have the *Charge first / Charge priority* feature, Predbat achieves a similar outcome by directly manipulating AC charge settings. This is why the following implementation is required.

---

 Set up your LuxPower Integration as follows:

- If you have not already done so, set up the blueprint for changing the refresh interval as described in the LuxPython_DEV README.
- In the LUX Refresh Interval automation set the refresh interval to **20 seconds**. Freeze Charging relies on frequent state updates; intervals above 30 seconds may result in delayed or missed AC arbitration.

- In your `apps.yaml` file:

    - Look for `support_charge_freeze` in the inverter section and change `False` to `True`.

    - Uncomment the three lines of the `charge_freeze_service` section so that Predbat turns on `automation.luxpower_freeze_charge` when Freeze Charging starts.

    - Ensure the indentation and alignment match the other service entries.

---

**Helpers**

- Create the following **Freeze Charge Guard** toggle helper and **Solar compare Home** binary sensor helper using the HA user interface.

**Toggle helper**

```yaml
name: Freeze Charge Guard
entity_id: input_boolean.freeze_charge_guard
```

The `freeze_charge_guard` helper acts as a lifecycle gate. It is enabled only when Predbat explicitly requests Freeze Charging and is cleared on exit, watchdog abort, or Home Assistant restart.
All Freeze Charging automations check this guard to prevent unintended operation.

**Binary sensor template helper**¹

```yaml
name: Solar compare Home
entity_id: binary_sensor.solar_compare_home
template options:
  state: >
    {{ 'on' if states('sensor.lux_solar_output_live') | float(0)
         <= states('sensor.lux_home_consumption_live') | float(0)
       else 'off' }}
```

---

**Automations**

- Create the following **Freeze Charge**² and **Freeze Charge Predbat Override** automations.
  These are enabled when Predbat enters Freeze Charging mode and disabled when it exits.

**Note:** The Freeze Charge automation uses `sensor.lux_battery_soc_corrected` as described above.

```yaml
alias: LuxPower Freeze Charge
description: >
  Controls AC charging during Predbat freeze charge mode. Arms and triggers
  freeze subsystems and watchdog via freeze guard.
triggers:
  - entity_id: automation.luxpower_freeze_charge
    from: "off"
    to: "on"
    id: freeze_enabled
    trigger: state
  - entity_id: binary_sensor.solar_compare_home
    to: "on"
    for: "00:00:10"
    id: solar_on
    trigger: state
  - entity_id: binary_sensor.solar_compare_home
    to: "off"
    for: "00:00:10"
    id: solar_off
    trigger: state
conditions:
  - condition: state
    entity_id: input_boolean.predbat_ready
    state: "on"
actions:
    - choose:
      - conditions:
          - condition: trigger
            id: freeze_enabled
        sequence:
          - alias: "FreezeEntry: Enable exit & override automations"
            action: automation.turn_on
            target:
              entity_id:
                - automation.luxpower_freeze_charge_exit
                - automation.luxpower_freeze_charge_predbat_override
          - alias: "FreezeEntry: Arm watchdog"
            action: automation.turn_on
            target:
              entity_id: automation.luxpower_freeze_charge_watchdog
          - alias: "FreezeEntry: Set freeze guard ON (triggers watchdog)"
            action: input_boolean.turn_on
            target:
              entity_id: input_boolean.freeze_charge_guard
          - alias: "FreezeEntry: Set initial SOC charge level"
            action: number.set_value
            target:
              entity_id: number.lux_ac_battery_charge_level
            data:
              value: "{{ states('sensor.lux_battery_soc_corrected') | float(0) }}"
          - alias: "FreezeEntry: Initial AC arbitration"
            choose:
              - conditions:
                  - condition: state
                    entity_id: binary_sensor.solar_compare_home
                    state: "on"
                  - condition: state
                    entity_id: switch.lux_ac_charge_enable
                    state: "off"
                sequence:
                  - action: switch.turn_on
                    target:
                      entity_id: switch.lux_ac_charge_enable
              - conditions:
                  - condition: state
                    entity_id: binary_sensor.solar_compare_home
                    state: "off"
                  - condition: state
                    entity_id: switch.lux_ac_charge_enable
                    state: "on"
                sequence:
                  - action: switch.turn_off
                    target:
                      entity_id: switch.lux_ac_charge_enable
      - conditions:
          - condition: trigger
            id:
              - solar_on
              - solar_off
          - condition: state
            entity_id: input_boolean.freeze_charge_guard
            state: "on"
        sequence:
          - alias: "FreezeSolar: AC arbitration"
            choose:
              - conditions:
                  - condition: state
                    entity_id: binary_sensor.solar_compare_home
                    state: "on"
                  - condition: state
                    entity_id: switch.lux_ac_charge_enable
                    state: "off"
                sequence:
                  - action: switch.turn_on
                    target:
                      entity_id: switch.lux_ac_charge_enable
              - conditions:
                  - condition: state
                    entity_id: binary_sensor.solar_compare_home
                    state: "off"
                  - condition: state
                    entity_id: switch.lux_ac_charge_enable
                    state: "on"
                sequence:
                  - action: switch.turn_off
                    target:
                      entity_id: switch.lux_ac_charge_enable
mode: single
```

```yaml
alias: LuxPower Freeze Charge Predbat Override
description: >
  Handles Predbat forcing AC ON during Freeze Charge. Uses template trigger to
  avoid repeated retriggers every few seconds.
triggers:
    - value_template: |
      {{ is_state('switch.lux_ac_charge_enable', 'on')
         and is_state('binary_sensor.solar_compare_home', 'off')
         and is_state('input_boolean.freeze_charge_guard', 'on')
         and is_state('input_boolean.predbat_ready', 'on') }}
    trigger: template
conditions: []
actions:
    - delay: "00:00:10"
    - alias: "Predbat Override: Turn AC OFF due to Solar > Home"
    action: switch.turn_off
    target:
      entity_id: switch.lux_ac_charge_enable
    - alias: "Predbat Override: Log AC override"
    action: system_log.write
    data:
      level: debug
      message: >
        FreezeCharge: Predbat forced AC ON → overridden OFF (Solar=OFF,
        FreezeGuard=ON, PredbatReady=ON)
mode: single
```

---

- Create the **Freeze Charge Exit** automation to cleanly restore inverter state when Freeze Charging ends.

```yaml
alias: LuxPower Freeze Charge Exit
description: Cleanup when Predbat leaves Freeze charging.
triggers:
- entity_id: predbat.status
  trigger: state
conditions:
- condition: state
  entity_id: input_boolean.freeze_charge_guard
  state: "on"
- condition: template
  value_template: |
    {% set new = trigger.to_state.state | default('') %} {{
      new not in ['unknown','unavailable'] and
      not new.startswith('Warn:') and
      not new.startswith('Error:') and
      'Freeze charging' not in new
    }}
actions:
- action: automation.turn_off
  target:
    entity_id:
      - automation.luxpower_freeze_charge
      - automation.luxpower_freeze_charge_predbat_override
      - automation.luxpower_freeze_charge_watchdog

- action: input_boolean.turn_off
  target:
    entity_id: input_boolean.freeze_charge_guard

- choose:
  - conditions:
      - condition: template
        value_template: |
          {{ trigger.to_state.state.startswith('Charging')
             or trigger.to_state.state == 'Hold charging' }}
    sequence:
      - action: switch.turn_on
        target:
          entity_id: switch.lux_ac_charge_enable

  default:
    - action: switch.turn_off
      target:
        entity_id: switch.lux_ac_charge_enable

- choose:
  - conditions:
    - condition: template
      value_template: |
        {{ trigger.to_state.state.startswith('Charging') }}
    sequence:
      - action: number.set_value
        target:
          entity_id: number.lux_ac_battery_charge_level
        data:
          value: "{{ states('number.lux_system_charge_soc_limit') | int(0) }}"

  - conditions:
      - condition: template
        value_template: |
          {{ trigger.to_state.state == 'Hold charging' }}
    sequence:
      - action: number.set_value
        target:
          entity_id: number.lux_ac_battery_charge_level
        data:
          value: >-
            {{ states('number.lux_on_grid_discharge_cut_off_soc') | int(0)
            }}

      - action: automation.turn_off
        target:
          entity_id: automation.luxpower_freeze_charge_exit

mode: single
```

Occasionally, when a Manual Freeze Charge is requested, Predbat may immediately decide that **Hold Charging** is the more appropriate state based on current conditions.
In this case, Freeze Charging automations may remain enabled even though Predbat reports Hold Charging.
The watchdog safely exits Freeze Charging after a short grace period.

- Create the **Freeze Charge Watchdog** automation to handle cases where Manual Freeze Charging immediately transitions to **Hold Charging**.

```yaml
alias: LuxPower Freeze Charge Watchdog
description: >
  Cancels freeze charge if Predbat does not commit to Freeze charging. Triggered
  by freeze guard Boolean; self-disarms after execution.
triggers:
  - entity_id: input_boolean.freeze_charge_guard
    from: 'off'
    to: 'on'
    trigger: state
conditions: []
actions:
  - alias: 'Watchdog: Grace period'
    delay: '00:00:30'
  - alias: 'Watchdog: Abort if no Freeze charging'
    if:
      - condition: template
        value_template: |
          {{ not states('predbat.status').startswith('Freeze charging') }}
    then:
      - alias: 'Watchdog: Trace cancellation'
        action: system_log.write
        data:
          level: warning
          message: >
            Predbat never entered Freeze charging (status="{{
            states('predbat.status') }}") → cancelling freeze
      - alias: 'Watchdog: Disable freeze automations'
        action: automation.turn_off
        target:
          entity_id:
            - automation.luxpower_freeze_charge
            - automation.luxpower_freeze_charge_predbat_override
            - automation.luxpower_freeze_charge_exit
      - alias: 'Watchdog: Reset guard Boolean'
        action: input_boolean.turn_off
        target:
          entity_id: input_boolean.freeze_charge_guard
      - alias: 'Watchdog: AC handling'
        choose:
          - conditions:
              - condition: template
                value_template: |
                  {{ states('predbat.status').startswith('Charging')
                     or states('predbat.status') == 'Hold charging' }}
            sequence:
              - if:
                  - condition: state
                    entity_id: switch.lux_ac_charge_enable
                    state: 'off'
                then:
                  - action: switch.turn_on
                    target:
                      entity_id: switch.lux_ac_charge_enable
        default:
          - if:
            - condition: state
              entity_id: switch.lux_ac_charge_enable
              state: "on"
            then:
              - action: switch.turn_off
                target:
                  entity_id: switch.lux_ac_charge_enable
      - alias: 'Watchdog: Restore SOC limits'
        choose:
          - conditions:
              - condition: template
                value_template: |
                  {{ states('predbat.status').startswith('Charging') }}
            sequence:
              - action: number.set_value
                target:
                  entity_id: number.lux_ac_battery_charge_level
                data:
                  value: '{{ states(''number.lux_system_charge_soc_limit'') | int(0) }}'
          - conditions:
              - condition: template
                value_template: |
                  {{ states('predbat.status') == 'Hold charging' }}
            sequence:
              - action: number.set_value
                target:
                  entity_id: number.lux_ac_battery_charge_level
                data:
                  value: >-
                    {{ states('number.lux_on_grid_discharge_cut_off_soc') |
                    int(0) }}
      - alias: 'Watchdog: Disarm self'
        action: automation.turn_off
        target:
          entity_id: automation.luxpower_freeze_charge_watchdog
mode: single
```

**Enable Freeze Charging**

- Ensure **`switch.predbat_set_charge_freeze`** is turned On. Note that as this is an expert mode option, Predbat's [Expert Mode](customisation.md#expert-mode) must be turned on first.

After Predbat recomputes, you may see some light grey **FrzChrg** slots in the state column of the plan.
To disable Freeze Charging simply turn the switch Off. Predbat will no longer schedule any FrzChrg slots.

---

## Freeze Exporting

If you have a LuxPower inverter with the **Charge Last** feature, enable the Predbat `discharge_freeze_service`.

**Note**
Freeze Exporting requires fewer supporting automations than Freeze Charging, as it relies primarily on inverter-side behaviour. No additional watchdog or guard logic is required.

In your `apps.yaml` file:

- Look for `support_discharge_freeze` in the inverter section and change `False` to `True`
    - Uncomment the last two lines of the `discharge_stop_service` section so Predbat turns `switch.lux_charge_last` off when Freeze exporting stops.
    - Uncomment the three lines of the `discharge_freeze_service` section so that Predbat turns on the LuxPower Charge Last switch.
    - Ensure the indentation and alignment match the other service entries.

**Enable Freeze Exporting**

- Ensure **`switch.predbat_set_export_freeze`** is turned On.

After Predbat recomputes, you may see some dark grey **FrzExp** slots in the state column of the plan. To disable Freeze Exporting simply turn the switch Off. Predbat will no longer schedule any FrzExp slots.

---

## Home Assistant restart recovery

- Create the following toggle helper and automation to ensure the inverter and Predbat return to a known safe state after a Home Assistant restart.
  This automation should be created even if you only set up one of the 'Freeze' services above. It must always be enabled.

```yaml
name: Predbat Ready
entity_id: input_boolean.predbat_ready
```

The `predbat_ready` helper prevents automation actions until LuxPower entities are fully available after startup. Ensure it is On after it has been created.

```yaml
alias: LuxPower HA Startup Reset
description: >
  On Home Assistant restart, wait for LuxPower entities to be available, then
  safely disable freeze charge, override, watchdog, guard boolean, AC/charge and
  charge last switches, and reset discharge current limit. Marks Predbat ready
  only after HA and Lux are stable.
triggers:
  - event: start
    trigger: homeassistant
actions:
  - alias: "StartupReset: Mark Predbat NOT ready"
    target:
      entity_id: input_boolean.predbat_ready
    action: input_boolean.turn_off
  - alias: "StartupReset: Wait for Lux entities"
    wait_template: |
      {{ states('switch.lux_ac_charge_enable') not in ['unknown','unavailable']
         and states('switch.lux_charge_last') not in ['unknown','unavailable']
         and states('switch.lux_force_discharge_enable') not in ['unknown','unavailable']
         and states('number.lux_discharge_current_limit') not in ['unknown','unavailable'] }}
    timeout: "00:02:00"
    continue_on_timeout: true
  - alias: "StartupReset: Disable freeze/override/watchdog"
    target:
      entity_id:
        - automation.luxpower_freeze_charge
        - automation.luxpower_freeze_charge_predbat_override
        - automation.luxpower_freeze_charge_exit
        - automation.luxpower_freeze_charge_watchdog
    action: automation.turn_off
  - alias: "StartupReset: Reset guard boolean"
    target:
      entity_id: input_boolean.freeze_charge_guard
    action: input_boolean.turn_off
  - alias: "StartupReset: Wait for battery voltage to be > 0"
    wait_template: "{{ states('sensor.lux_battery_voltage_live') | float(0) > 0 }}"
    timeout: "00:01:00"
    continue_on_timeout: true
  - alias: "StartupReset: Set discharge current limit from battery_rate_max"
    target:
      entity_id: number.lux_discharge_current_limit
    data:
      value: |
        {{ (states('input_number.battery_rate_max') | float
            / states('sensor.lux_battery_voltage_live') | float(1))
            | round(0) }}
    action: number.set_value
  - alias: "StartupReset: Turn off AC if on"
    if:
      - condition: state
        entity_id: switch.lux_ac_charge_enable
        state: "on"
    then:
      - target:
          entity_id: switch.lux_ac_charge_enable
        action: switch.turn_off
  - alias: "StartupReset: Turn off charge last if on"
    if:
      - condition: state
        entity_id: switch.lux_charge_last
        state: "on"
    then:
      - target:
          entity_id: switch.lux_charge_last
        action: switch.turn_off
  - alias: "StartupReset: Turn off force discharge if on"
    if:
      - condition: state
        entity_id: switch.lux_force_discharge_enable
        state: "on"
    then:
      - target:
          entity_id: switch.lux_force_discharge_enable
        action: switch.turn_off
  - alias: "StartupReset: Final settle delay"
    delay: "00:01:30"
  - alias: "StartupReset: Mark Predbat ready"
    target:
      entity_id: input_boolean.predbat_ready
    action: input_boolean.turn_on
  - alias: "StartupReset: Log completion"
    data:
      level: debug
      message: "StartupReset: cleanup complete, watchdog and guard OFF, Predbat ready"
    action: system_log.write
mode: single
```

---

## Notes

If you do not need to record the binary sensor, you can exclude it from the HA recorder by adding the following to your `configuration.yaml` file: *(HA restart required)*

```yaml
recorder:
  exclude:
    entities:
      - binary_sensor.solar_compare_home
```

While LuxPower inverters cannot exactly replicate Predbat’s native Freeze Charging behaviour, these automations achieve an equivalent outcome.
Any small differences are corrected the next time Predbat recalculates its plan.

## Troubleshooting

If you see recurring Predbat log warnings mentioning `scheduled_charge_enable` every few minutes, and Predbat switches to `Warn` during Freeze Charging when solar generation exceeds house load,
increase the delay in the LuxPower Freeze Predbat Override automation.

- Open the automation and locate the `delay: "00:00:10" entry`
- Increase the delay by a few additional seconds.
- Save the updated automation.
- Confirm that the warnings stop appearing when Freeze Charging is active and solar generation exceeds house load.
