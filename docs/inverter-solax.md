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
      entity_id: select.solax_remotecontrol_timeout_next_motion_mode_1_9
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
    - select.solax_remotecontrol_timeout_next_motion_mode_1_9
    - select.solax_remotecontrol_power_control_mode
    - button.solax_powercontrolmode8_trigger
    - sensor.solax_house_load_alt

- If you have a second energy meter, also ensure the following entity is enabled:

    - sensor.solax_meter_2_measured_power

- Starting with version 2026.10.01 of the Solax Modbus integration, House Load Alt (`sensor.solax_house_load_alt`) is a required input to the Mode 8 trigger: unless it's enabled, Predbat's commands sent to the inverter will be ignored. The Home Assistant log then shows `SolaX: stopping powercontrolmode8_trigger because a required control input is invalid: ['house_load_alt']` (see [issue #6059](https://github.com/springfall2008/batpred/issues/6059)). If you have a second power meter, the 'Meter 2 Measured Power' sensor (`sensor.solax_meter_2_measured_power`) is also required, as this is one of the inputs House Load Alt is calculated from if you have multiple power meters.
  As with the other entities, the prefix may differ on your system (e.g. `sensor.solax_inverter_house_load_alt`). Please note some of these entities may have very different names if the integration was first added on newer versions of Home Assistant due to changes in the way HA generates entity IDs.

- From version 2026.12.1 of the Solax Modbus integration, all of the remote control entities used by the Mode 1 and Mode 8 scripts are in a child device called 'Remote Control Auto', which makes the entity IDs easier to find.
Make sure all the entities in this child device are enabled. The entity IDs are unchanged, so an existing setup doesn't need changing.
If you can't see the child device on 2026.12.1 or newer it may have been disabled: check that the 'Remote Control Functionality (VPP)' option is enabled in the Solax integration's device configuration.

- Predbat needs a 'Todays House Load' sensor.
The Solax integration version 2026.01.2 and newer can provide this for you by enabling the "Enable Dashboard Virtual Device" option in the Home Assistant device configuration. This will provide a sensor called "Home Consumption Energy" (`sensor.solax_energy_dashboard_solax_home_consumption_energy`, a running total in kWh) which can be used for this purpose.
Don't use "Home Consumption Power" (`..._home_consumption_power`), which is the live load in watts. As with the other entities, check the entity ID on your system as the prefix may differ.

  Or you can create your own:

    - Create a helper entity of type 'Integral', set the Name to 'Todays House Load Integral', Metric Prefix to 'k (kilo)', Time unit to 'Hours', Input sensor to 'House Load', Integration method to 'Trapezoidal', Precision to '2'
    and Max sub-interval to '0:05:00'
    - Create a helper entity of type 'Utility Meter', set the Name to 'Todays House Load', Input sensor to 'Todays House Load Integral' (that you just created) and Meter Reset Cycle to 'Daily'

- If you are using the inverter in Backup mode then you will need to set **input_number.predbat_set_reserve_min** to no lower than 15% minimum SoC, other modes allow a lower minimum SoC of 10%. This is a Solax limitation.

- It has been reported by one Solax user that his inverter did not respond to commands from either the mode 1 or mode 8 scripts.
The fix was to enable the hidden HA entity 'VPP Exit Idle Enable' and then change the entity value from Disabled to Enabled. Once this was Enabled the inverter responded correctly to Predbat commands.

- When you first start Predbat, check the [Predbat log](output-data.md#predbat-logfile) to confirm that the correct sensor names are identified by the regular expressions in `apps.yaml`. Any non-matching expressions should be investigated and resolved.
- You may well get a warning message in the logs that Predbat [cannot learn the battery rate grids](faq.md#warn-cannot-find-battery-charge-rate-grid). Either configure [battery charge and discharge rates](apps-yaml-advanced.md#battery-chargedischarge-curves) in `apps.yaml` using appropriate inverter sensors (if available) or create a dummy default curve based on manufacturers information.

**Two Gen4+ inverters:**

Predbat can control two Gen4+ inverters with one copy of the Mode 1 remote control script, by telling the script which inverter each call is for.
Thanks @C-G-White, who has run this on two Gen4 inverters; the example below is adapted from his, so check what both inverters do for the first few charges and exports.

- This needs Predbat v10.1.0 or later, which keeps a separate record of the last service call for each inverter ([PR 6835](https://github.com/springfall2008/batpred/pull/6835)). Don't add **repeat** to the services
- Set `num_inverters: 2` and give **inverter_type** an entry for each inverter. Both are the same type, so the template's single **inverter** definition applies to both. Give every other per-inverter list in the template a second entry, with the entity names of your second inverter. Replace the regular expression in each first entry with your first inverter's entity name too, as the template's patterns can match either inverter
- Add an **inverter** setting to each service, with one entry per inverter. A setting that is a list sends each inverter its own entry, so the script knows which inverter to control:

```yaml
  num_inverters: 2
  inverter_type:
    - SOLAX
    - SOLAX

  charge_start_service:
    - service: script.solax_remote_control
      power: "{power}"
      operation: "Force Charge"
      inverter:
        - inverter_1
        - inverter_2
  discharge_start_service:
    - service: script.solax_remote_control
      power: "{power}"
      operation: "Force Discharge"
      inverter:
        - inverter_1
        - inverter_2
  charge_stop_service:
    - service: script.solax_remote_control
      operation: "Disabled"
      inverter:
        - inverter_1
        - inverter_2
  charge_freeze_service:
    - service: script.solax_remote_control
      operation: "Freeze Charge"
      inverter:
        - inverter_1
        - inverter_2
  discharge_freeze_service:
    - service: script.solax_remote_control
      operation: "Freeze Discharge"
      inverter:
        - inverter_1
        - inverter_2
```

- Use this version of the Mode 1 script instead of the one above. It works in the same way, with an **inverter** field that picks which set of entities to write.
  Set the entity IDs under `entities` to those of your own inverters: they can differ between the two, for example if one inverter was added on a newer version of the Solax Modbus integration with the 'Remote Control Auto' names.
  Keep `mode: queued`, as Predbat calls the script for both inverters in quick succession:

```yaml
alias: SolaX Remote Control
description: ""
fields:
  inverter:
    selector:
      select:
        options:
          - inverter_1
          - inverter_2
    default: inverter_1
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
      entities:
        inverter_1:
          power: number.solax_remotecontrol_active_power
          duration: number.solax_remotecontrol_duration
          autorepeat: number.solax_remotecontrol_autorepeat_duration
          mode: select.solax_remotecontrol_power_control
          trigger: button.solax_remotecontrol_trigger
        inverter_2:
          power: number.solax_2_remotecontrol_active_power
          duration: number.solax_2_remotecontrol_duration
          autorepeat: number.solax_2_remotecontrol_autorepeat_duration
          mode: select.solax_2_remotecontrol_power_control
          trigger: button.solax_2_remotecontrol_trigger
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
  - variables:
      entity_name: "{{ entities[inverter | default('inverter_1')] }}"
  - action: number.set_value
    data:
      value: "{{ activeP }}"
    target:
      entity_id: "{{ entity_name.power }}"
  - action: number.set_value
    data:
      value: "60"
    target:
      entity_id: "{{ entity_name.duration }}"
  - action: number.set_value
    data:
      value: "{{ duration if duration is defined else 28800 }}"
    target:
      entity_id: "{{ entity_name.autorepeat }}"
  - action: select.select_option
    data:
      option: "{{ mode if mode is defined else Disabled }}"
    target:
      entity_id: "{{ entity_name.mode }}"
  - action: button.press
    data: {}
    target:
      entity_id: "{{ entity_name.trigger }}"
mode: queued
max: 10
```

- C-G-White also sets the autorepeat to 0 when the operation is Disabled, as he found that otherwise the stop kept being re-sent. To do the same, change the autorepeat step's value to `"{{ 0 if mode == 'Disabled' else (duration if duration is defined else 28800) }}"`
- If the first inverter's grid meter (CT) measures the whole site, set the second inverter's **grid_power** and **load_power** entries to `0`, or Predbat counts the house load twice
- Leave inverter balancing off (**switch.predbat_balance_inverters_enable** is off by default). Predbat can only send a Gen4+ inverter a rate when it starts a charge or export, so in Demand mode it can't hold one inverter's battery to balance the two
- The same approach should work with the Mode 8 script, by adding the **inverter** field and a set of entities for each inverter, but this hasn't been tested

Please see this ticket in Github for ongoing discussion: <https://github.com/springfall2008/batpred/issues/259>

## Solax Gen2 Inverters

SolaX Gen2 hybrid inverters (e.g. the SK-SU5000e) are read and controlled through the same [Solax Modbus integration](https://github.com/wills106/homeassistant-solax-modbus) as the Gen4+ inverters, but they cannot use the Gen4+ template.
Gen2 has no remote control (Mode 8) and no Manual Mode / Force Charge select. It is a timed charge inverter instead, similar to GivEnergy:

| | Gen2 (e.g. SK-SU5000e) | Gen4+ |
| :--- | :--- | :--- |
| Control | Charger Use Mode "Force Time Use" plus charge/discharge slot 1 times | Remote control (Mode 1 or Mode 8) |
| Charge/discharge rate | Battery current in Amps (0-50 A) | Power in Watts |
| Charger Use Mode options | Self Use Mode, Force Time Use, Back Up Mode | adds Manual Mode, Peak Shaving, Smart Schedule |
| Reserve | Battery Minimum Capacity (10-99%) | Self Use discharge min SoC |

The inverter's charge and discharge slot 1 are set once to cover the whole day (00:00-23:59), and Predbat starts and stops charging and discharging by switching the inverter's Charger Use Mode instead of rewriting the slot times.
Predbat turns two `input_boolean` helpers per inverter on and off, and a Home Assistant automation follows them, switching Charger Use Mode to "Force Time Use" while either is on and back to "Self Use Mode" when both are off.
Predbat also writes the battery charge and discharge current, and the reserve. This avoids a slow Modbus write and read-back of four time registers on every change.
Thanks @MJP-76 for this configuration.

- Copy the template [solax_gen2.yaml](https://raw.githubusercontent.com/springfall2008/batpred/main/templates/solax_gen2.yaml) over your `apps.yaml`
- Install and configure the Solax Modbus integration and confirm that it is connected to your inverter. The template assumes the integration's default `solax` entity prefix; if yours is different (e.g. `solax_inverter_`), change the entity names in `apps.yaml` and in the automation below
- On the inverter, set charge slot 1 (`time.solax_charge_start_1` / `time.solax_charge_end_1`) and discharge slot 1 (`time.solax_discharge_start_1` / `time.solax_discharge_end_1`) to 00:00-23:59. Predbat doesn't write these, so you only do this once
- Turn **switch.predbat_inverter_set_charge_before** off (it is only shown in [expert mode](customisation.md#expert-mode), and is on by default). With the slots always open, Predbat must only turn the helpers on when a charge or export actually starts, not up to a plan interval before it as it normally does
- Create two helpers (Settings / Devices & services / Helpers / Create helper / Toggle) per inverter: `input_boolean.predbat_solax_charge_enable` and `input_boolean.predbat_solax_discharge_enable`.
  Keep them as two separate helpers: Predbat turns the discharge helper off while it is charging, and vice-versa
- Create the following automation, which keeps the inverter's Charger Use Mode in step with the helpers:

```yaml
alias: Predbat SolaX Gen2 Charger Use Mode
description: Force Time Use while Predbat has a charge or discharge enabled, Self Use otherwise
mode: queued
triggers:
  - trigger: state
    entity_id:
      - input_boolean.predbat_solax_charge_enable
      - input_boolean.predbat_solax_discharge_enable
  - trigger: homeassistant
    event: start
variables:
  wanted: >-
    {{ 'Force Time Use'
       if is_state('input_boolean.predbat_solax_charge_enable', 'on')
       or is_state('input_boolean.predbat_solax_discharge_enable', 'on')
       else 'Self Use Mode' }}
conditions:
  - condition: template
    value_template: "{{ states('select.solax_charger_use_mode') != wanted }}"
actions:
  - action: select.select_option
    target:
      entity_id: select.solax_charger_use_mode
    data:
      option: "{{ wanted }}"
```

- In `apps.yaml`:
    - Set **soc_max** to your battery size in kWh
    - Set **battery_voltage** to the nominal *maximum* voltage of your battery (e.g. 52 for a Pylontech US3000 stack). Predbat uses it to convert the charge and discharge power it wants into Amps
    - Keep **battery_rate_max** at about 2200-2400 W per inverter on a 48 V battery. Gen2's battery current register is limited to 50 A, and 2600 W on a 48 V battery would need 54 A. The template uses 2200 W to leave some margin
    - Set **inverter_limit** to the AC rating of your inverter (5000 for the SK-SU5000e)
    - Check the sign of **grid_power**: the template assumes `sensor.solax_measured_power` is positive while exporting. If it reads positive while importing, set **grid_power_invert** to true
    - Gen2 has no house load energy sensor, so create a **load_today** sensor as described in [Data from Home Assistant](apps-yaml.md#data-from-home-assistant). Include battery charge and discharge in it, not just solar, import and export
- Delete the `template: True` line and restart Predbat

**Two Gen2 inverters:**

- Set `num_inverters: 2`, and uncomment the second entry in each list in the template, changing the entity names to those of your second inverter. Create a second pair of helpers and a second copy of the automation for the second inverter
- Set **soc_max** for each inverter separately: the batteries don't have to be the same size
- **load_power** and **grid_power** need one entry per inverter, but if you use one whole-house sensor for them (e.g. a separate energy meter such as an IAMMETER), set the second inverter's entry to `0`. Pointing both entries at the same sensor makes Predbat count the house load twice. **pv_power** and **pv_today** stay per inverter
- Users have found charge balancing works poorly on Gen2, as it drops the charge rate of the fuller inverter to 0 during a charge. If you have two Gen2 inverters and want to balance them, turn on **switch.predbat_balance_inverters_enable** (off by default), which shows the balancing switches, then turn **switch.predbat_balance_inverters_charge** and **switch.predbat_balance_inverters_crosscharge** off and **switch.predbat_balance_inverters_discharge** on

**A Gen2 inverter alongside a Gen4+ inverter:**

Predbat can control a Gen4+ inverter through the remote control script and a Gen2 (timed charge) inverter through the helpers at the same time, but the two templates need merging by hand.
This has only been tried by one user so far, with an X1 Gen3 as the timed charge inverter, so watch what both inverters do for the first few charges and exports. Thanks @C-G-White for the testing.
In this example inverter 0 is the Gen4+ and inverter 1 is the Gen2:

- Give **inverter_type** and **inverter** one entry per inverter. A single **inverter** definition is applied to both inverters, whatever their type. Copy all of the settings for each one from its own template:

```yaml
  num_inverters: 2
  inverter_type:
    - "SOLAX"
    - "SX2"
  inverter:
    - name: "Solax Gen4+ (Modbus Power Control)"
      # ... the rest of the inverter: settings from solax_sx4.yaml
    - name: "SolaX Gen2 Hybrid"
      # ... the rest of the inverter: settings from solax_gen2.yaml
```

- The Gen4+ inverter has no charge or discharge enable control, but still needs an entry in these lists. Use the placeholder entities that Predbat creates for it (the first time you start Predbat it may warn that they have no value, as it has not created them yet), and leave its entry in the current lists empty:

```yaml
  scheduled_charge_enable:
    - sensor.predbat_solax_0_scheduled_charge_enable
    - input_boolean.predbat_solax_charge_enable
  scheduled_discharge_enable:
    - sensor.predbat_solax_0_scheduled_discharge_enable
    - input_boolean.predbat_solax_discharge_enable
  timed_charge_current:
    - null
    - number.solax_2_battery_charge_max_current
  timed_discharge_current:
    - null
    - number.solax_2_battery_discharge_max_current
```

- Predbat calls the charge, discharge and freeze services for every inverter, including the Gen2 one, so without a change the Gen2 inverter's power and stop commands are sent to the Gen4+ inverter as well.
  Any setting of a service can be a list with one value per inverter, so send a different **operation** for the Gen2 inverter. Change all of the services in the same way:

```yaml
  charge_start_service:
    - service: script.solax_remote_control
      power: "{power}"
      operation:
        - "Force Charge"
        - "Ignore"

  charge_stop_service: # used also as discharge_stop_service
    - service: script.solax_remote_control
      operation:
        - "Disabled"
        - "Ignore"
```

  Then make the remote control script do nothing for the Gen2 inverter, by adding this as the first step of its `sequence:`

```yaml
  - condition: template
    value_template: "{{ operation | default('Disabled') != 'Ignore' }}"
```

  This needs Predbat v10.1.0 or later. Earlier releases keep one record of the last service call, shared by all the inverters ([issue 5627](https://github.com/springfall2008/batpred/issues/5627), fixed by [PR 6835](https://github.com/springfall2008/batpred/pull/6835)), so if the Gen2 inverter stops charging first, the stop for the Gen4+ inverter is skipped and it carries on charging.
  Don't add **repeat** to these services, and remove it if you have it: it can stop a charge straight after it starts. Thanks @C-G-White for finding this

- Leave inverter balancing off: **switch.predbat_balance_inverters_enable** is off by default, and if you have turned it on, turn it off again. Predbat can only send the Gen4+ inverter a rate when it starts a charge or export, so in Demand mode it can't hold that inverter's battery to balance the two
- Predbat may log a warning that **charge_rate** and **discharge_rate** element None is not a valid entity_id. Only the Gen2 inverter needs these, so you can ignore it

**Meter placement with two SolaX inverters:** check that neither inverter's AC supply goes through the other inverter's grid meter.
If it does, the inverter with that meter sees the other one charging as house load and discharges its battery to cover it, moving energy from one battery to the other.

Notes:

- **Forced export needs the inverter's grid export setting enabled.** In "Force Time Use" the discharge slot only discharges the battery to cover the house load unless grid export is also enabled on the inverter. If it isn't, Predbat in "Control charge & discharge" mode will only ever discharge to the house, never export
- If you have your own helper or automation that writes to Battery Minimum Capacity (`number.solax_battery_minimum_capacity`), remove it or it will overwrite the reserve Predbat sets whenever the helper changes
- Predbat turns a helper off at the first cycle after a charge or export ends, so it can run on for up to one plan interval (5 minutes by default) past the end of the slot
- The Gen2 battery current registers have a scale of 0.01 (Gen3 and later use 0.1). If the current Predbat writes reads back ten times too big or too small, check that the Solax Modbus integration has detected your inverter as Gen2
