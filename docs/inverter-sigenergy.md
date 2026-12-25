# Sigenergy

Setting up a Sigenergy Sigenstor, locally or through Sigenergy's cloud. For the inverters Predbat supports and the steps every set-up shares, see [Inverter setup](inverter-setup.md).

## SigEnergy Sigenstor

To integrate your Sigenergy Sigenstor inverter with Predbat, you will need to follow the steps below:

- make sure the inverter is already integrated into Home Assistant. The Predbat configuration has been developed with the [SigEnergy local modbus](https://github.com/TypQxQ/Sigenergy-Local-Modbus) integration (the Python version of the Sigenergy HA integration).
- Copy the template [sigenergy_sigenstor.yaml](https://raw.githubusercontent.com/springfall2008/batpred/main/templates/sigenergy_sigenstor.yaml) template over your `apps.yaml`, and edit for your system.

- All the Sigenergy entities referenced in `apps.yaml` and in the automations below need to be enabled for Predbat to use them. The following are disabled by default and will need enabling:

    - sensor.sigen_plant_daily_load_consumption
    - number.sigen_plant_ess_backup_state_of_charge
    - number.sigen_plant_ess_charge_cut_off_state_of_charge
    - number.sigen_plant_ess_discharge_cut_off_state_of_charge
    - number.sigen_plant_ess_max_charging_limit
    - number.sigen_plant_ess_max_discharging_limit
    - sensor.sigen_plant_available_max_active_power
    - select.sigen_plant_remote_ems_control_mode ("Remote EMS Control Mode")
    - number.sigen_plant_grid_import_limitation ("Grid Import Limitation")

    Without **select.sigen_plant_remote_ems_control_mode** the mode automation below can't set the plant's mode.
    With Remote EMS on, the plant is left in a remote mode Predbat never asked for, which can leave the battery charging from solar while the grid supplies the house
    (see [batpred#6357](https://github.com/springfall2008/batpred/issues/6357)). The select is only available while Remote EMS is on, so it shows as unavailable while Remote EMS is off.

    Enabling an entity doesn't re-run the automations below, so after enabling these, turn Remote EMS off and on again (or restart Home Assistant).
    Then check that **select.sigen_plant_remote_ems_control_mode** reads "Maximum Self Consumption" while Predbat is in Demand.

- Turn on **switch.sigen_plant_remote_ems_controlled_by_home_assistant** ("Remote EMS (Controlled by Home Assistant)"). While it is off the plant ignores **select.sigen_plant_remote_ems_control_mode** entirely and runs its own logic,
so none of the mode changes made by the automations below take effect. The cut-off and limit numbers are still obeyed without it, which can make a setup look partly working.

- The following additions are needed to facilitate integration with Predbat and need to be put into Home Assistant's `configuration.yaml` or configured via the HA user interface.
They deliberately have no `initial:` value, so Home Assistant restores their last state on a restart. With `initial:` they are reset on every restart without a state change,
so the automations below don't fire and the plant can be left in a mode, or at a rate limit, that no longer matches what Predbat sees.
Without `initial:`, a new **input_number.charge_rate** / **input_number.discharge_rate** starts at 0 W, which Predbat reads as the battery being held, and which the rate automations below write to the plant on a restart.
On a new install, set each once to your plant's rated charging / discharging power in W.

```yaml
input_select:
  predbat_requested_mode:
    name: "Predbat Requested Mode"
    options:
      - "Demand"
      - "Charging"
      - "Freeze Charging"
      - "Discharging"
      - "Freeze Discharging"
    icon: mdi:battery-unknown

input_number:
  charge_rate:
    name: Battery charge rate
    min: 0
    max: 20000
    step: 1
    mode: box
    unit_of_measurement: W

  discharge_rate:
    name: Battery discharge rate
    min: 0
    max: 20000
    step: 1
    mode: box
    unit_of_measurement: W

  # The discharge cut-off last set for Freeze Charging, so a re-check can tell whether it reached the plant
  predbat_freeze_cut_off:
    name: Predbat freeze cut-off
    min: 0
    max: 100
    step: 0.01
    mode: box
    unit_of_measurement: "%"
```

Add the following automations to `automations.yaml` (or configure via the UI):

```yaml
- id: predbat_requested_mode_action
  alias: "Predbat Requested Mode Action"
  description: "Acts as a mapper for the input_select.predbat_requested_mode to the select.sigen_plant_remote_ems_control_mode"
  mode: restart
  triggers:
    - trigger: state
      entity_id:
        - input_select.predbat_requested_mode
    # Re-apply the mode after a Home Assistant restart, and when Remote EMS is switched back on (by you,
    # or after another service turned it off), as the plant may be in a different mode by then.
    # Without the restart trigger, a restart at the end of a force export can leave the plant on
    # "Command Discharging" if Predbat already wants "Demand": Predbat sees nothing to change, writes
    # nothing, and the battery keeps exporting past its target.
    - trigger: homeassistant
      event: start
    - trigger: state
      entity_id:
        - switch.sigen_plant_remote_ems_controlled_by_home_assistant
      from: "off"
      to: "on"
    # Re-check every 5 minutes, in case a write never reached the plant (see the note below)
    - trigger: time_pattern
      minutes: /5
      id: recheck
  variables:
    # The plant mode for each request, used by both the re-check and the select_option action below.
    # A single Jinja expression (not a folded if/elif block) so there's no embedded literal
    # newline/whitespace in the result - select.select_option requires an exact match against
    # the target entity's options list.
    mode_option: >-
      {{ "Command Charging (PV First)" if is_state('input_select.predbat_requested_mode', "Charging")
         else "Command Discharging (PV First)" if is_state('input_select.predbat_requested_mode', "Discharging")
         else "Maximum Self Consumption" }}
    # True when a cut-off write was lost. Up to 5% is allowed as the plant may not accept a cut-off of 0.
    # Freeze Charging compares the discharge cut-off with the one saved when it was set.
    cut_off_wrong: >-
      {% set mode = states('input_select.predbat_requested_mode') %}
      {% set charge = states('number.sigen_plant_ess_charge_cut_off_state_of_charge') %}
      {% set discharge = states('number.sigen_plant_ess_discharge_cut_off_state_of_charge') %}
      {% set saved = states('input_number.predbat_freeze_cut_off') | float(0) %}
      {% set lowest = saved - 0.5 if mode == "Freeze Charging" else 0 %}
      {% set highest = [saved + 0.5, 5] | max if mode == "Freeze Charging" and saved > 0 else 100 if mode == "Freeze Charging" else 5 %}
      {{ (charge | is_number and (charge | float(0) - (0 if mode == "Freeze Discharging" else 100)) | abs > 5)
         or (discharge | is_number and not lowest <= discharge | float(0) <= highest) }}
  conditions:
    # The re-check only acts when the plant's mode or cut-offs aren't what Predbat asked for, so it normally writes nothing
    - condition: template
      value_template: >-
        {{ trigger.id != 'recheck'
           or (is_state('switch.sigen_plant_remote_ems_controlled_by_home_assistant', 'on')
               and not is_state('switch.predbat_set_read_only', 'on') and 'Read-Only' not in states('predbat.status')
               and states('select.predbat_mode') not in ['Monitor', 'Control SOC only']
               and states('sensor.sigen_plant_battery_state_of_charge') | is_number
               and (states('select.sigen_plant_remote_ems_control_mode') not in ['unknown', 'unavailable', mode_option]
                    or cut_off_wrong)) }}
  actions:
    # After a restart, give the Sigenergy integration time to load before writing to it
    - wait_template: >-
        {{ states('select.sigen_plant_remote_ems_control_mode') not in ['unknown', 'unavailable']
           and states('sensor.sigen_plant_battery_state_of_charge') | is_number }}
      timeout: "00:05:00"
      continue_on_timeout: true
    # continue_on_error: if the select can't be written (for example it is unavailable because
    # Remote EMS is off), still reset the cut-offs and the import limit below.
    - action: select.select_option
      continue_on_error: true
      metadata: {}
      target:
        entity_id: select.sigen_plant_remote_ems_control_mode
      data:
        option: "{{ mode_option }}"
    - choose:
        # Freeze Charging
        # Docs:
        #  Freeze charging - The battery is charging but the current battery level (SoC) is frozen (held). Think of it
        #  as a charge to the current battery level. The grid or solar covers any house load. If there is a shortfall of
        #  Solar power to meet house load, the excess house load is met from grid import, but if there is excess Solar
        #  power above the house load, the excess solar will be used to charge the battery
        # In Sigenergy, this is effectively "self consumption" mode with discharging prohibited
        #
        # discharge_cut_off_state_of_charge is pinned once here (a re-check keeps a pin that is holding), to current SoC minus a small
        # margin, not a hardcoded value and not continuously re-pinned. Sigenergy has confirmed a
        # firmware bug: if this is set above current SoC, the inverter actively imports from grid
        # to reach it - even if grid_import_limitation is set to 0 - so the target must never sit
        # above SoC. Setting it once, fixed, is what actually implements "frozen": any real deficit
        # against that fixed point (house load, or even the inverter's own standby losses) gets
        # corrected by grid import back up to the target, rather than the target chasing SoC
        # downward and never enforcing anything. The small margin exists only to stop ordinary
        # sensor-reading noise around the target from triggering a real (if tiny) grid import to
        # "correct" a fluctuation that was never a real deficit - see the note after this
        # automation for the full reasoning.
        - conditions:
            - condition: state
              entity_id: input_select.predbat_requested_mode
              state: "Freeze Charging"
          sequence:
            - action: number.set_value
              target:
                entity_id: number.sigen_plant_ess_charge_cut_off_state_of_charge
              data:
                value: 100
            - variables:
                # A re-check keeps the saved cut-off, so the target never chases SoC down. But if the write was lost the
                # battery may have dropped below it since, and re-sending it would trigger the forced-import bug described
                # above, so then take a new one. The 0.5 is for sensor noise around a cut-off that did reach the plant.
                # If SoC can't be read this falls back to 0 (no discharge block) - never to a high value.
                freeze_cut_off: >-
                  {% set soc = states('sensor.sigen_plant_battery_state_of_charge') | float(0) %}
                  {% set saved = states('input_number.predbat_freeze_cut_off') | float(0) %}
                  {% set plant = states('number.sigen_plant_ess_discharge_cut_off_state_of_charge') | float(0) %}
                  {% set noise = 0.5 if (plant - saved) | abs <= 0.5 else 0 %}
                  {{ saved if trigger.id == 'recheck' and 0 < saved <= soc + noise else [soc - 0.25, 0] | max }}
            - action: input_number.set_value
              target:
                entity_id: input_number.predbat_freeze_cut_off
              data:
                value: "{{ freeze_cut_off }}"
            - action: number.set_value
              target:
                entity_id: number.sigen_plant_ess_discharge_cut_off_state_of_charge
              data:
                value: "{{ freeze_cut_off }}"
        # grid_import_limitation is deliberately not set to 0 in either freeze mode - see the note
        # after these automations.
        # Freeze Discharging
        # Docs:
        #  Freeze exporting (mapped to Freeze Discharging in sigenergy_sigenstor.yaml) - The battery is in demand mode,
        #  but with charging disabled. The battery or solar covers the house load. As charging is disabled, if there is
        #  excess solar generated, the current SoC level will be held and the excess solar will be exported. If there is
        #  a shortfall of generated solar power to meet the house load, the battery will discharge to meet the extra load.
        # In Sigenergy, this is effectively "self consumption" mode with charging prohibited
        #
        # charge_cut_off_state_of_charge is left as a simple hardcoded 0 here, unlike the
        # discharge cut-off above. A mirrored bug (SoC above charge_cut_off forcing extra
        # discharge/export) was considered - 0 is always below current SoC by the same
        # structural shape as the confirmed discharge-side bug - but it was never
        # vendor-confirmed, and 0 has been in real use across the wider community template
        # for months without anyone reporting the kind of dramatic, easily-noticed symptom
        # a real mirrored bug would produce. Kept simple rather than adding unproven complexity.
        - conditions:
            - condition: state
              entity_id: input_select.predbat_requested_mode
              state: "Freeze Discharging"
          sequence:
            - action: number.set_value
              target:
                entity_id: number.sigen_plant_ess_charge_cut_off_state_of_charge
              data:
                value: 0
            - action: number.set_value
              target:
                entity_id: number.sigen_plant_ess_discharge_cut_off_state_of_charge
              data:
                value: 0
        # Any other mode: clear the freeze cut-offs and restore the import limit
        - conditions:
          - condition: not
            conditions:
              - condition: state
                entity_id: input_select.predbat_requested_mode
                state: "Freeze Charging"
              - condition: state
                entity_id: input_select.predbat_requested_mode
                state: "Freeze Discharging"
          sequence:
            - action: number.set_value
              target:
                entity_id: number.sigen_plant_ess_charge_cut_off_state_of_charge
              data:
                value: 100
            - action: number.set_value
              target:
                entity_id: number.sigen_plant_ess_discharge_cut_off_state_of_charge
              data:
                value: 0
            - action: number.set_value
              target:
                entity_id: number.sigen_plant_grid_import_limitation
              data:
                value: 100

- id: automation_sigen_ess_max_charging_limit_input_number_action
  alias: Predbat max charging limit action
  description: Mapper from input_number.charge_rate to number sigen_plant_ess_max_charging_limit
  triggers:
  - trigger: state
    entity_id: input_number.charge_rate
  # Re-apply the limit after a Home Assistant restart, and when Remote EMS is switched back on, as for
  # the mode automation above. Otherwise a write lost to a restart, or a limit another service changed
  # while Remote EMS was off, is never corrected, because Predbat sees the input number already at
  # the value it wants
  - trigger: homeassistant
    event: start
  - trigger: state
    entity_id: switch.sigen_plant_remote_ems_controlled_by_home_assistant
    from: "off"
    to: "on"
  # Re-check every 5 minutes, in case a write never reached the plant (see the note below)
  - trigger: time_pattern
    minutes: /5
    id: recheck
  conditions:
  # Skip quietly, rather than fail with a template error, while the input number is briefly
  # unavailable. A real 0 W rate (Predbat holding the battery) is re-applied like any other
  - condition: template
    value_template: "{{ states('input_number.charge_rate') | is_number }}"
  # The re-check only acts when the plant's limit differs from the request by more than it can round to, so it
  # normally writes nothing. Without the rated power the plant's own cap would look like a lost write, so it waits
  - condition: template
    value_template: >-
      {% set want = [(states('input_number.charge_rate') | float(0) / 1000) | round(2),
                     states('sensor.sigen_plant_ess_rated_charging_power') | float(99)] | min %}
      {% set actual = states('number.sigen_plant_ess_max_charging_limit') %}
      {% set step = state_attr('number.sigen_plant_ess_max_charging_limit', 'step') | float(0) %}
      {{ trigger.id != 'recheck'
         or (is_state('switch.sigen_plant_remote_ems_controlled_by_home_assistant', 'on')
             and not is_state('switch.predbat_set_read_only', 'on') and 'Read-Only' not in states('predbat.status')
             and states('select.predbat_mode') not in ['Monitor', 'Control SOC only']
             and states('sensor.sigen_plant_ess_rated_charging_power') | is_number
             and actual | is_number and (actual | float(0) - want) | abs > [0.05, step] | max) }}
  actions:
  # After a restart, give the Sigenergy integration time to load; give up rather than write to an unavailable entity
  - wait_template: "{{ states('number.sigen_plant_ess_max_charging_limit') not in ['unknown', 'unavailable'] }}"
    timeout: "00:05:00"
    continue_on_timeout: false
  - action: number.set_value
    target:
      entity_id: number.sigen_plant_ess_max_charging_limit
    data:
      # The plant-level rated power caps the request; if that sensor is briefly unavailable the
      # 99 fallback means no cap, rather than a template error and no write at all
      value: '{{ [(states(''input_number.charge_rate'') | float / 1000) | round(2),
        states(''sensor.sigen_plant_ess_rated_charging_power'') | float(99)] | min}}'
  # restart, so a rate change that arrives during the wait replaces the one waiting
  mode: restart

- id: automation_sigen_ess_max_discharging_limit_input_number_action
  alias: Predbat max discharging limit action
  description: Mapper from input_number.discharge_rate to number.sigen_plant_ess_max_discharging_limit
  triggers:
  - trigger: state
    entity_id: input_number.discharge_rate
  - trigger: homeassistant
    event: start
  - trigger: state
    entity_id: switch.sigen_plant_remote_ems_controlled_by_home_assistant
    from: "off"
    to: "on"
  # Re-check every 5 minutes, in case a write never reached the plant (see the note below)
  - trigger: time_pattern
    minutes: /5
    id: recheck
  conditions:
  - condition: template
    value_template: "{{ states('input_number.discharge_rate') | is_number }}"
  # The re-check only acts when the plant's limit differs from the request by more than it can round to, so it
  # normally writes nothing. Without the rated power the plant's own cap would look like a lost write, so it waits
  - condition: template
    value_template: >-
      {% set want = [(states('input_number.discharge_rate') | float(0) / 1000) | round(2),
                     states('sensor.sigen_plant_ess_rated_discharging_power') | float(99)] | min %}
      {% set actual = states('number.sigen_plant_ess_max_discharging_limit') %}
      {% set step = state_attr('number.sigen_plant_ess_max_discharging_limit', 'step') | float(0) %}
      {{ trigger.id != 'recheck'
         or (is_state('switch.sigen_plant_remote_ems_controlled_by_home_assistant', 'on')
             and not is_state('switch.predbat_set_read_only', 'on') and 'Read-Only' not in states('predbat.status')
             and states('select.predbat_mode') not in ['Monitor', 'Control SOC only']
             and states('sensor.sigen_plant_ess_rated_discharging_power') | is_number
             and actual | is_number and (actual | float(0) - want) | abs > [0.05, step] | max) }}
  actions:
  - wait_template: "{{ states('number.sigen_plant_ess_max_discharging_limit') not in ['unknown', 'unavailable'] }}"
    timeout: "00:05:00"
    continue_on_timeout: false
  - action: number.set_value
    target:
      entity_id: number.sigen_plant_ess_max_discharging_limit
    data:
      value: '{{ [(states(''input_number.discharge_rate'') | float / 1000) | round(2),
        states(''sensor.sigen_plant_ess_rated_discharging_power'') | float(99)] | min}}'
  mode: restart
```

*Note:* The rate automations cap the requested rate at the **plant**-level rated power, **sensor.sigen_plant_ess_rated_charging_power** and **sensor.sigen_plant_ess_rated_discharging_power**,
which match the plant-level limits being written (the template's `battery_rate_max` uses the same plant-level discharging sensor). Per-inverter versions, where your integration creates them, are named without the "-ing"
(e.g. sensor.sigen_inverter_ess_rated_charge_power); earlier versions of this page mixed the two spellings, giving entity names that don't exist.
Make sure both are enabled: if one is missing or disabled the automation runs without a cap. If you don't have sensor.sigen_plant_daily_load_consumption,
look for sensor.sigen_plant_daily_consumed_energy (the name earlier versions of this page used) and use that in `apps.yaml` instead.

*Note:* Each automation re-checks the plant every 5 minutes and writes again only if it doesn't match what Predbat asked for. Predbat can't see whether the plant took a command: it only sees the helper it wrote, and once that holds
the right value nothing triggers the automation again. Without the re-check, one lost write lasts until Predbat next wants something different. That has happened after a Modbus error (see [batpred#6314](https://github.com/springfall2008/batpred/issues/6314)),
and when Predbat restarted during a charge and set the helper to "Demand" and then back to "Charging" 0.1 seconds later: the plant stayed in "Maximum Self Consumption" for the rest of the cheap rate.
The re-check stands down while Predbat is read-only, so that it doesn't undo changes you make by hand, or take control back from Axle during an event with **axle_control** on.
It also stands down when **select.predbat_mode** is *Monitor* or *Control SOC only*, as Predbat doesn't control the charge and export windows then and the helpers keep their old values. Change "predbat" in those entity names if you use a different prefix.
The mode automation re-checks the control mode and both cut-offs, and needs **input_number.predbat_freeze_cut_off** to know what the Freeze Charging cut-off should be. If you raise a cut-off by hand, turn on read-only first or the re-check will put it back. It doesn't re-check **number.sigen_plant_grid_import_limitation**, which some plants don't report a value for.
Predbat does notice when the battery isn't following the plan, and counts it in **predbat.control_failures_total**. To be told about it, add this automation
(on a new install the first failure creates that entity, so notifications start from the second):

```yaml
- id: predbat_control_failure_notify
  alias: "Predbat Control Failure"
  description: "Notify when Predbat finds that the battery isn't doing what it asked"
  triggers:
    - trigger: state
      entity_id: predbat.control_failures_total
  conditions:
    - condition: template
      value_template: >-
        {{ trigger.from_state is not none and trigger.to_state is not none
           and trigger.from_state.state | is_number and trigger.to_state.state | is_number
           and trigger.to_state.state | int > trigger.from_state.state | int }}
  actions:
    - action: persistent_notification.create # or your own notify service
      data:
        title: Predbat control failure
        message: "The battery is not doing what Predbat asked, see predbat.control_failures"
```

*Note:* If you rename **input_number.charge_rate** / **input_number.discharge_rate**, change them in `apps.yaml` **and** in the triggers and templates of the rate automations.
If the two disagree the automations never fire, and nothing reports it: the plant simply stays at whatever limit it last had, so Predbat's rate changes (including setting a rate of 0 to hold the battery) never reach the inverter.

*Note:* Predbat has no reserve it can set on a Sigenergy, so it holds **set_reserve_min** with the discharge rate instead: whenever it is not charging or force exporting and the battery is within 1% of the reserve,
Predbat sets **input_number.discharge_rate** to 0 and the house is supplied from the grid. Solar can still charge the battery (except during Freeze Exporting, which stops charging), and the discharge rate goes back to maximum once the SoC is more than 2% above the reserve.
The SoC is only checked every 5 minutes, so with a large house load the battery can still go a little below the reserve before the hold starts.
Predbat only does this while it controls the charge or export windows, not in Monitor or Control SOC only mode. It relies on the discharge rate automation above. Without it the plant's own self-consumption carries on running the house from the battery down to **number.sigen_plant_ess_discharge_cut_off_state_of_charge** (see [batpred#5358](https://github.com/springfall2008/batpred/issues/5358)).

*Important:* Depending upon your electricity supply, you may need to change where **number.sigen_plant_grid_import_limitation** is set to 100 in the first automation to any lower import limit that your electricity supplier may have imposed,
e.g. 18kW roughly corresponds to an 80A supply.

*Important:* Earlier versions of this page set **grid_import_limitation** to 0 in both freeze modes. That is no longer recommended (see [batpred#4911](https://github.com/springfall2008/batpred/issues/4911)): the freeze is
enforced by the charge and discharge cut-offs, not by the import limit, and a 0kW import limit contradicts Freeze Charging's own definition (house load beyond solar is met from the grid).
It also stalls a Sigenergy EV charger (EVAC/EVDC) behind the plant's CT clamp, which the plant throttles to the import limit - and one of the times Predbat uses Freeze Charging is to hold the battery while the car charges.
If you are updating from the older automation, set **number.sigen_plant_grid_import_limitation** back to your supply limit once, as a freeze mode may have left it at 0.

*Important:* Sigenergy have confirmed this is a known firmware bug on their side (not a Predbat or integration issue): even if **grid_import_limitation** is set to 0kW, the inverter will still import from the grid to charge the battery if the current SoC is below **discharge_cut_off_state_of_charge**. In practice this has been observed importing several kW, not just a trickle, when the gap between SoC and the cut-off is large - continuing unattended until the target is reached. **grid_import_limitation** is therefore not a reliable backstop against this: the fix is keeping **discharge_cut_off_state_of_charge** pinned so it's never above current SoC, as the automation above does.

The pin is set once, when Freeze Charging starts, rather than continuously updated as SoC changes - and this matters, not just as a simplification. "Frozen" means holding a fixed point; if the target itself kept moving to track live SoC, any downward drift (from real losses or otherwise) would just relocate the target to wherever the battery ended up, with nothing ever correcting it back. A fixed target is what makes the correction mechanism (the same import behaviour that caused the original bug) actually useful: it holds the line against any real deficit, including the inverter's own standby losses, not just customer load. The small margin (0.25 percentage points) below the pinned value exists to cover possible imprecision in that one reading - not ongoing noise tolerance, since the pin is fixed rather than re-sampled, so only the single initial reading matters. (The pin is also re-taken if the automation re-runs during Freeze Charging - after a Home Assistant restart, when Remote EMS is switched back on, or when a re-check finds the battery already below a cut-off that was lost - which is a rare, one-off reset rather than continuous tracking.) It still matters because the underlying mechanism only ever corrects one way: a reading that's a hair low at the moment of pinning would cost a real, if tiny, import to "correct" a gap that was never really there, while a reading that's a hair high costs nothing - so even a one-off imprecise read isn't self-cancelling without some margin.

The margin is clamped at 0 (`[value, 0] | max`) rather than allowed to go negative. This isn't just tidiness: `discharge_cut_off_state_of_charge` is an unsigned 16-bit Modbus register on the wire, and the integration's own write encoding has no guard against a negative value - it would silently wrap around into a huge, nonsensical raw value rather than being rejected. At very low SoC (below the margin) an unclamped template could produce exactly that.

See [batpred#4375](https://github.com/springfall2008/batpred/issues/4375) and the wider [Sigenergy setup discussion](https://github.com/springfall2008/batpred/issues/2077) for the full investigation, including a more advanced (currently experimental, untested) variant that ratchets the target up in response to confirmed solar surplus over each period rather than using a fixed one-off value.

*Optional:* other services that control the plant can turn **switch.sigen_plant_remote_ems_controlled_by_home_assistant** off and not turn it back on. On one user's system this happened after an Axle VPP event,
and again after connecting a cloud service to the Sigenergy account, with nothing in Home Assistant recording why. While it is off the plant ignores Predbat's mode changes (on that occasion for 7 hours,
running the battery empty overnight). This watchdog notifies you and turns it back on, and the mode and rate automations above then re-apply Predbat's current mode and limits.
Note that it will also undo a deliberate switch-off - disable the watchdog first if you want Remote EMS off for a while.

```yaml
- id: predbat_sigenergy_remote_ems_watchdog
  alias: "Predbat Sigenergy Remote EMS Watchdog"
  description: "Turn Remote EMS back on if something else has turned it off"
  mode: single
  triggers:
    - trigger: time_pattern
      minutes: /30
  conditions:
    - condition: state
      entity_id: switch.sigen_plant_remote_ems_controlled_by_home_assistant
      state: "off"
    # If you take part in Axle VPP events through Predbat's Axle integration, uncomment this so the
    # watchdog doesn't take control back from Axle in the middle of an event. The entity exists only
    # when that integration is enabled (change "predbat" if you use a different prefix); with it
    # missing, the condition never passes and the watchdog never runs:
    # - condition: state
    #   entity_id: binary_sensor.predbat_axle_event
    #   state: "off"
  actions:
    - action: persistent_notification.create
      data:
        notification_id: sigenergy_remote_ems_watchdog
        title: Sigenergy not in Remote EMS mode
        message: "Remote EMS was off at {{ now().strftime('%H:%M') }} - turning it back on."
    - action: switch.turn_on
      target:
        entity_id: switch.sigen_plant_remote_ems_controlled_by_home_assistant
```

## Sigenergy Cloud

**Experimental**

Predbat has a built-in Sigenergy Cloud integration that connects directly to the Sigenergy OpenAPI and MQTT broker — no local Home Assistant integration is required.
It publishes all necessary sensor entities itself and can automatically configure Predbat to use them.

See the [Components - Sigenergy Cloud](components-inverters.md#sigenergy-cloud-api-sigenergy) documentation for full configuration options.

*Note:* the reserve hold described for local Sigenergy setups above does not apply to Sigenergy Cloud. On Sigenergy Cloud, a zero discharge rate stops the battery charging as well, so a hold at the reserve would also stop solar from topping the battery up.
With Sigenergy Cloud, Predbat's **set_reserve_min** is only a floor in the plan, and in Demand the plant can still run the battery down to its own discharge cut-off (see [batpred#5358](https://github.com/springfall2008/batpred/issues/5358)).

### Obtaining Sigenergy Cloud API credentials

1. Log in to the [Sigenergy Developer Portal](https://developer.sigencloud.com).

2. Create a new application (if you do not already have one):
   - Give it a descriptive name, e.g. *PredBat home battery prediction*
   - Make sure you tick **VPP Mode** — this is required for Predbat to send charge and discharge commands

3. Submit the application for approval. Approval may take a few days.

4. Once approved, go to **Dashboard → (your application) → Settings**.

5. Copy the **App Key** shown on the settings page.

6. Click **Reset** next to App Secret and copy the secret that is displayed.
   **Save it immediately** — it will not be shown again.

7. Go to **Data Subscription → MQTT Certificates** (expand the section).

8. Download all three certificate files:
   - **CA Certificate** (`.pem`)
   - **Client Certificate** (`.pem`)
   - **Client Key** (`.key` or `.pem`)

### Storing credentials in secrets.yaml

The certificate files contain multi-line PEM text. YAML supports multi-line strings with the `|` (literal block scalar) syntax — each line of the certificate must be indented consistently below the key name.

Add the following to your `secrets.yaml`:

```yaml
sigenergy_app_key: "your-app-key-here"
sigenergy_app_secret: "your-app-secret-here"

sigenergy_ca_pem: |
  -----BEGIN CERTIFICATE-----
  ... note entire key must be indented 2 spaces
  -----END CERTIFICATE-----

sigenergy_client_pem: |
  -----BEGIN CERTIFICATE-----
  ... note entire key must be indented 2 spaces
  -----END CERTIFICATE-----

sigenergy_client_key: |
  -----BEGIN RSA PRIVATE KEY-----
  ... note entire key must be indented 2 spaces
  -----END RSA PRIVATE KEY-----
```

### Configuring apps.yaml

Copy the template [sigenergy_cloud.yaml](https://raw.githubusercontent.com/springfall2008/batpred/main/templates/sigenergy_cloud.yaml) over your `apps.yaml` and configure the Sigenergy Cloud component section:

```yaml
  sigenergy_app_key: !secret sigenergy_app_key
  sigenergy_app_secret: !secret sigenergy_app_secret
  sigenergy_ca_pem: !secret sigenergy_ca_pem
  sigenergy_client_pem: !secret sigenergy_client_pem
  sigenergy_client_key: !secret sigenergy_client_key
  sigenergy_automatic: true
  sigenergy_system_id:
    - "YOUR_SYSTEM_ID"
```

You must set at least one system ID as it is required to onboard your system.
The System ID can be found in the **SigEnergy app** under **Settings → System Settings → About → System ID**. Tap the System ID to copy it to the clipboard.

With `sigenergy_automatic: true`, Predbat will wire all sensor and control entities automatically — no manual `apps.yaml` sensor configuration is needed.

### First run — onboarding approval

The first time Predbat starts with the Sigenergy Cloud integration enabled, Sigenergy sends an **onboarding approval email** to the account holder.
You must click the approval link in that email before Predbat can subscribe to live data from the MQTT broker.
Once approved, the authorisation persists and no further action is required.

Until the request is approved, `sensor.predbat_sigenergy_<slug>_onboard_status` reads `pending_approval`; it reads `active` once Predbat controls the system.
If the system is ever offboarded, for example with the offboard switch below or by removing and re-adding the Sigenergy connection, Sigenergy removes Predbat's access.
Predbat then requests access again on its next start, the sensor reads `pending_approval`, and the account holder must approve the new request before Predbat can read or control the system.

### Temporarily returning control to the Sigenergy app

While your system is in VPP mode, the native Sigenergy app cannot send its own schedule or mode commands.
To temporarily hand control back, turn on the Predbat **Read-only** switch:

```text
switch.predbat_set_read_only
```

When read-only mode is enabled, Predbat switches the inverter back to **Maximise Self-Consumption** (self-use) mode, which restores full control in the Sigenergy app.
Turn read-only mode back **off** and Predbat will automatically switch the inverter back to VPP mode on the next cycle.

### Offboarding — leaving Predbat VPP entirely

If you want to stop using Predbat's cloud integration altogether, flip the per-system **Offboard** toggle in Home Assistant:

```text
switch.predbat_sigenergy_<slug>_offboard
```

Turning this switch **on** calls the Sigenergy offboard API, which removes the system from VPP and exits VPP mode automatically.
Predbat will not attempt to re-onboard or re-enter VPP mode while this switch remains on.

**Note:** If you later want Predbat to resume control, turn the offboard switch back **off** — but be aware that re-onboarding will require a new approval from Sigenergy (another approval email to the account holder).
