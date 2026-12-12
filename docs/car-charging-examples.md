# Car charging examples

Worked examples of car charging set-ups. The settings they use are described in [Car charging](car-charging.md).

## Example EV and charger setup

Sample setup and Predbat automation to use the cheapest charging slots with no/limited Home Assistant Integration.

MG4 EV Vehicle with a Hypervolt Car Charger. There is no 3rd party integration with the MG (so no idea of the car's current SoC), and the Hypervolt car charger doesn't understand when an EV is plugged in.

Yet it can be stopped and started with a 3rd party integration.

In Home Assistant, create a helper entity (Settings / Devices & Services / Helpers) of type 'Number', check minimum value is set to 0, maximum value to 100, and under Advanced Settings, set 'Unit of Measurement' to '%':

- Car Max Charge - input_number.car_max_charge

Create a 'Dropdown' helper entity that has two options 'true' and 'false' (in lowercase):

- Car Charger Plugged in - input_select.car_charger_plugged_in

Within the `apps.yaml` configuration file specify the following configuration settings:

Find the line for **car_charger_battery_size** and enter the Car Battery Size in kWh:

**Example**

```yaml
  car_charging_battery_size:
    - 61.7
```

Specify the Car Charging Limit to use the Car Max Charge helper entity created earlier:

```yaml
  car_charging_limit:
    - 'input_number.car_max_charge'
```

Find **car_charging_planned** and replace the template Wallbox and Zappi regular expression with your new dropdown helper entity:

```yaml
  car_charging_planned:
    - 'input_select.car_charger_plugged_in'
```

Find **car_charging_planned_response** and add **'true'** to the list:

```yaml
  car_charging_planned_response:
    - 'yes'
    - 'on'
    - 'true'
```

If possible, add an entity keeping track of the kWh used for car charging to **car_charging_energy**.

If your charging device doesn't keep track of kWh you can measure the power sent to the car charger
(e.g. from the EV charger integration or an energy monitor/smart plug for the EV charger) then you can create another helper entity to convert kW power into kWh:

Create a helper entity (Settings / Devices & Services / Helpers) of type 'Integration - Riemann Sum integral':

- Name : car_energy_used
- Input sensor : *sensor that measures power consumed by the car charger*
- Integration method : Right Riemann sum
- Metric prefix : k (kilo)

Please look into [Integration - Riemann sum integral](https://www.home-assistant.io/integrations/integration/) to convert kW into kWh.

And add your custom car charging energy sensor in `apps.yaml` in place of the template Wallbox and Zappi regular expression:

**Example**

```yaml
  car_charging_energy: 'sensor.car_energy_used'
```

**car_charging_now** is optional: point it at a sensor that reports the car charging for Predbat to hold the house battery while it does, or leave it commented out (hashed out) in `apps.yaml`:

```yaml
  #car_charging_now:
  #  - off
```

Save the `apps.yaml` file and exit.

In Home Assistant, turn **on** the following Predbat control switches:

- **switch.predbat_car_charging_hold**
- **switch.predbat_car_charging_manual_soc** (for car 0, or **switch.predbat_car_charging_manual_soc_1/2/3** for additional cars)
- **switch.predbat_car_charging_plan_smart**

And turn **off** the Predbat control switch:

- **switch.predbat_octopus_intelligent_charging**

**HA Charging Slot Automation**

In Home Assistant (Settings / Automation & Scenes), create an automation to monitor the Predbat car charging slot sensor and turn the charger on and off according to the Predbat plan
(replace **switch.your_car_charger** below with the switch that turns your car charger on and off):

```yaml
alias: Car Charging Slot
description: ""
triggers:
  - trigger: state
    entity_id:
      - binary_sensor.predbat_car_charging_slot
actions:
  - if:
      - condition: state
        entity_id: binary_sensor.predbat_car_charging_slot
        state: "off"
    then:
      - action: switch.turn_off
        target:
          entity_id: switch.your_car_charger
  - if:
      - condition: state
        entity_id: binary_sensor.predbat_car_charging_slot
        state: "on"
    then:
      - action: switch.turn_on
        target:
          entity_id: switch.your_car_charger
mode: single
```

Finally, for simplicity, add the below entities to your HA Dashboard so you can set them when needed:

- Car Max Charge - input_number.car_max_charge
- Car Manual SoC - input_number.predbat_car_charging_manual_soc_kwh (for car 0)
- For multiple cars, add input_number.predbat_car_charging_manual_soc_kwh_1/2/3 for cars 1/2/3
- Car Charger Plugged in - input_select.car_charger_plugged_in

Annoyingly, you have to calculate the kWh your vehicle has in total by taking the Percentage left in the car / 100 * Total Car Battery capacity.<BR>
For example:

```text
65/100*61.7=40.1
```

Enter '40.1' into 'Car Manual SoC' and '80%' into 'Car Max charge'.

Once the charger is switched to **true** and your Car Max charge (target SoC) % is higher than the kWh currently in the car,
Predbat will plan and charge the car with the kW that are needed to reach the target SoC.

## Example: Separating car charging costs for multiple cars

Predbat provides **predbat.cost_today_car** and **predbat.cost_total_car** which give the cost today and total accumulated cost for all car charging.

If you have multiple cars with a single EV charger then it's not possible to segregate the cost per car.

The following solution will accumulate individual charging costs for each car.

- Create two helper entities of type number to collect the cost per car:

```yaml
input_number.car_car1_cost_today
input_number.car_car2_cost_today
Min = 0
Max = 10000
Step = 0.01
```

  Predbat accumulates cost in currency minor unit (pence/cents, etc) so the Max value should be big enough to hold the maximum car charging cost per day (e.g. £10/$10/€10).

- Create an automation that triggers when **predbat.cost_today_car** changes value. Then, based upon which car is connected (sensor.car1_connected or sensor.car2_connected in this case), delta of predbat_cost to the appropriate car cost today sensor:

```yaml
alias: Allocate EV Charging Cost
description: ""
triggers:
  - trigger: state
    entity_id:
      - predbat.cost_today_car
actions:
  - variables:
      new_cost: "{{ trigger.to_state.state | float(0) }}"
      old_cost: "{{ trigger.from_state.state | float(0) }}"
      delta: "{{ new_cost - old_cost }}"
  - condition: template
    value_template: "{{ delta > 0 }}"
  - choose:
      - conditions:
          - condition: template
            value_template: "{{ is_state('sensor.car1_connected', 'on') }}"
        sequence:
          - action: input_number.set_value
            target:
              entity_id: input_number.car_car1_cost_today
            data:
              value: "{{ (states('input_number.car_car1_cost_today') | float(0)) + delta }}"
      - conditions:
          - condition: template
            value_template: "{{ is_state('sensor.car2_connected', 'on') }}"
        sequence:
          - action: input_number.set_value
            target:
              entity_id: input_number.car_car2_cost_today
            data:
              value: "{{ (states('input_number.car_car2_cost_today') | float(0)) + delta }}"
mode: single
```

- Finally, create an automation that will reset the cost to 0 at midnight every day:

```yaml
alias: Reset Daily EV Car Costs
description: ""
triggers:
  - trigger: time
    at: "00:00:00"
actions:
  - action: input_number.set_value
    target:
      entity_id:
        - input_number.car_car1_cost_today
        - input_number.car_car2_cost_today
    data:
      value: 0
mode: single
```
