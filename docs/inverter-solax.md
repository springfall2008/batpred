# SolaX

Setting up a SolaX inverter, through SolaX's cloud or locally. For the inverters Predbat supports and the steps every set-up shares, see [Inverter setup](inverter-setup.md).

## Solax Cloud

**Experimental**

- Predbat now has a built-in Solax cloud integration.

See the components documentation for details [Components - Solax cloud](components-inverters.md#solax-cloud-api-solax)

## Solax Gen4+ Inverters

The Predbat Solax configuration can either either use the Mode1 remote control or the newer Mode8 option. Both should work with the SolaX Gen 4, 5 or 6 inverters.  Thanks @TCWORLD for this configuration.

- Please copy the template <https://github.com/springfall2008/batpred/blob/main/templates/solax_sx4.yaml> over the top of your `apps.yaml`, and modify it for your system and the work mode that your inverter is set to
- Install and configure the Solax Modbus integration in Home Assistant and confirm that it is connected to your inverter
- The regular expressions in the custom SX4+ `apps.yaml` should auto-match to the entity names provided by your Solax Modbus integration, but do double-check that they do
- To use Mode 1 remote control, create and save the following automation script (Settings/Automations/Scripts) which will act as the interface between Predbat and the Solax Modbus integration.<BR>
  You can change the limits for the power field if you have a larger inverter, it doesn't matter if this limit is larger than the inverter can handle as the value gets clipped to the inverter limits by the Solax Modbus integration.<BR>
  You may need to amend the 'solax_' prefixes on the entity names that this script sets if your Modbus integration has slightly different entity names (e.g. 'solaxmodbus_' or 'solax_inverter_'):

```yaml
alias: SolaX Remote Control
description: ""
fields:
  power:
    selector:
      number:
        min: 0
        max: 6600
    default: 0
  operation:
    selector:
      select:
        multiple: false
        options:
          - Disabled
          - Force Charge
          - Force Discharge
          - Freeze Charge
          - Freeze Discharge
    default: Disabled
    required: false
  duration:
    selector:
      number:
        min: 300
        max: 86400
    default: 28800
    required: false
sequence:
  - variables:
      defaultPower: "{{ 200 }}"
      mode: |-
        {% set map = {
           'Disabled': 'Disabled',
           'Force Charge': 'Enabled Battery Control',
           'Force Discharge': 'Enabled Battery Control',
           'Freeze Charge': 'Enabled No Discharge',
           'Freeze Discharge': 'Enabled Feedin Priority'} %}
        {{ map.get( operation, 'Disabled' ) }}
      activeP: >-
        {% set chargePower = (power | int(defaultPower)) if power is defined else
        defaultPower %}

        {% set dischargePower = (0 - chargePower) %}

        {% set map = {
           'Disabled': 0,
           'Force Charge': chargePower,
           'Force Discharge': dischargePower,
           'Freeze Charge': 0,
           'Freeze Discharge': 0} %}
        {{ map.get( operation, 0 ) }}
  - action: number.set_value
    data:
      value: "{{ activeP }}"
    target:
      entity_id: number.solax_remotecontrol_active_power
  - action: number.set_value
    data:
      value: "60"
    target:
      entity_id: number.solax_remotecontrol_duration
  - action: number.set_value
    data:
      value: "{{ duration if duration is defined else 28800 }}"
    target:
      entity_id: number.solax_remotecontrol_autorepeat_duration
  - action: select.select_option
    data:
      option: "{{ mode if mode is defined else Disabled }}"
    target:
      entity_id: select.solax_remotecontrol_power_control
  - action: button.press
    data: {}
    target:
      entity_id: button.solax_remotecontrol_trigger
mode: queued
max: 10
```

- To use Mode 1 remote control, ensure the following entities are enabled:

    - number.solax_remotecontrol_active_power
    - number.solax_remotecontrol_duration
    - number.solax_remotecontrol_autorepeat_duration
    - select.solax_remotecontrol_power_control
    - button.solax_remotecontrol_trigger

- To use Mode 8 power control API (Gen 4 or newer inverter) which has direct control over the battery charge/discharge rate, and can directly set the battery (dis)charge rate without limiting any PV generation,
  create and save the following automation script (Settings/Automations/Scripts) which will act as the interface between Predbat and the Solax Modbus integration.<BR>
  In the script, change 'maxPvPower: "{{ 12000 }}"' to a value larger than your PV array size so the script doesn't limit PV generation.<BR>
  Change 'max: 6600' - to a value larger than the maximum charge/discharge power for your battery (doesn't matter if higher).<BR>
  Note: Mode8 requires version 2025.10.7 or newer of the SolaX Modbus integration as there are some necessary Mode 8 improvements added:

```yaml
alias: SolaX Remote Control (Mode 8)
description: ""
fields:
  power:
    selector:
      number:
        min: 0
        max: 6600
    default: 0
  operation:
    selector:
      select:
        multiple: false
        options:
          - Disabled
          - Force Charge
          - Force Discharge
          - Freeze Charge
          - Freeze Discharge
    default: Disabled
    required: false
  duration:
    selector:
      number:
        min: 60
        max: 86400
    default: 28800
sequence:
  - variables:
      maxPvPower: "{{ 12000 }}"
      defaultPower: "{{ 200 }}"
      mode: |-
        {% set map = {
           'Disabled': 'Disabled',
           'Force Charge': 'Mode 8 - PV and BAT control - Duration',
           'Force Discharge': 'Mode 8 - PV and BAT control - Duration',
           'Freeze Charge': 'Enabled No Discharge',
           'Freeze Discharge': 'Export-First Battery Limit'} %}
        {{ map.get( operation, 'Disabled' ) }}
      activeP: >-
        {% set dischargePower = (power | int(defaultPower)) if power is defined
        else defaultPower %} {% set chargePower = (0 - dischargePower) %} {% set map
        = {
           'Disabled': 0,
           'Force Charge': chargePower,
           'Force Discharge': dischargePower,
           'Freeze Charge': 0,
           'Freeze Discharge': 0} %}
        {{ map.get( operation, 0 ) }}
  - action: number.set_value
    data:
      value: "{{ activeP }}"
    target:
      entity_id: number.solax_remotecontrol_push_mode_power_8_9
  - action: number.set_value
    data:
      value: "{{ maxPvPower }}"
    target:
      entity_id: number.solax_remotecontrol_pv_power_limit
  - action: number.set_value
    data:
      value: "30"
    target:
      entity_id: number.solax_remotecontrol_duration
  - action: number.set_value
    data:
      value: "300"
    target:
      entity_id: number.solax_remotecontrol_timeout
  - action: number.set_value
    data:
      value: "{{ duration if duration is defined else 28800 }}"
    target:
      entity_id: number.solax_remotecontrol_autorepeat_duration
  - action: select.select_option
    data:
      option: VPP Off
    target:
      entity_id: select.solax_inverter_remotecontrol_timeout_next_motion_mode_1_9
  - action: select.select_option
    data:
      option: "{{ mode if mode is defined else Disabled }}"
    target:
      entity_id: select.solax_remotecontrol_power_control_mode
  - action: button.press
    data: {}
    enabled: true
    target:
      entity_id: button.solax_powercontrolmode8_trigger
mode: queued
max: 10
```

- To use Mode 8 power control, ensure the following entities are enabled:

    - number.solax_remotecontrol_push_mode_power_8_9
    - number.solax_remotecontrol_pv_power_limit
    - number.solax_remotecontrol_duration
    - number.solax_remotecontrol_timeout
    - number.solax_remotecontrol_autorepeat_duration
    - select.solax_inverter_remotecontrol_timeout_next_motion_mode_1_9
    - select.solax_remotecontrol_power_control_mode
    - button.solax_powercontrolmode8_trigger
    - sensor.solax_house_load_alt
    - sensor.solax_meter_2_measured_power

- Mode 8 control also needs the 'House Load Alt' sensor (`sensor.solax_house_load_alt`) and the 'Meter 2 Measured Power' sensor (`sensor.solax_meter_2_measured_power`), one of the inputs House Load Alt is calculated from, to stay enabled.
  As with the other entities, the prefix may differ on your system (e.g. `sensor.solax_inverter_house_load_alt`).
  Recent versions of the Solax Modbus integration treat House Load Alt as a required input to the Mode 8 trigger: if it is disabled or unavailable the integration stops the trigger and sets the inverter's power control mode back to 'Disabled' straight after Predbat sends each command,
  so the inverter ignores Predbat. House Load Alt is disabled by default, and both sensors have been found disabled after a Solax Modbus update, so re-check them after updating the integration.
  The Home Assistant log then shows `SolaX: stopping powercontrolmode8_trigger because a required control input is invalid: ['house_load_alt']` (see [issue #6059](https://github.com/springfall2008/batpred/issues/6059)).

- Predbat needs a 'Todays House Load' sensor, this can be created from inverter-supplied information by creating two custom helper entities:

    - Create a helper entity of type 'Integral', set the Name to 'Todays House Load Integral', Metric Prefix to 'k (kilo)', Time unit to 'Hours', Input sensor to 'House Load', Integration method to 'Trapezoidal', Precision to '2'
    and Max sub-interval to '0:05:00'
    - Create a helper entity of type 'Utility Meter', set the Name to 'Todays House Load', Input sensor to 'Todays House Load Integral' (that you just created) and Meter Reset Cycle to 'Daily'

- On versions of the Solax integration 2026.12.1 and newer, all of the remote control entities are located in a child device called "Remote Control Auto". This makes it easier to find the appropriate entity IDs to use in the above scripts. Make sure all the entities in this child device are enabled.<BR>
If this child device is not visible when using 2026.12.1 or newer, it is possible the device was disabled. Make sure that the "Remote Control Functionality (VPP)" option in the Solax integration device configuration is enabled.

- If you are using the inverter in Backup mode then you will need to set **input_number.predbat_set_reserve_min** to no lower than 15% minimum SoC, other modes allow a lower minimum SoC of 10%. This is a Solax limitation.

- It has been reported by one Solax user that his inverter did not respond to commands from either the mode 1 or mode 8 scripts.
The fix was to enable the hidden HA entity 'VPP Exit Idle Enable' and then change the entity value from Disabled to Enabled. Once this was Enabled the inverter responded correctly to Predbat commands.

- If Predbat reports `Warn: Inverter 0 write to reserve failed` (for example while holding the battery for the car), check the inverter's lock state, **select.solax_inverter_lock_state**.
While the inverter is locked it rejects the write, and the Solax Modbus integration retries it on every poll. Unlocking the inverter lets the reserve write go through.

- When you first start Predbat, check the [Predbat log](output-data.md#predbat-logfile) to confirm that the correct sensor names are identified by the regular expressions in `apps.yaml`. Any non-matching expressions should be investigated and resolved.
- You may well get a warning message in the logs that Predbat [cannot learn the battery rate grids](faq.md#warn-cannot-find-battery-charge-rate-grid). Either configure [battery charge and discharge rates](apps-yaml-advanced.md#battery-chargedischarge-curves) in `apps.yaml` using appropriate inverter sensors (if available) or create a dummy default curve based on manufacturers information.

Please see this ticket in Github for ongoing discussion: <https://github.com/springfall2008/batpred/issues/259>
