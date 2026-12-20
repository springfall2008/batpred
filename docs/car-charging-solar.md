# Charging from solar surplus

Predbat plans car charging from energy rates. It will not start your car because the sun came out.
Two sensors let you do that yourself in a Home Assistant automation, or switch a charger into its own solar mode:

| Entity | Meaning |
| --- | --- |
| **predbat.solar_surplus_power** | kW a load could take right now without importing or draining the battery, totalled over all inverters. Nothing about it is car-specific. An immersion heater or any other load you can divert to can use it |
| **binary_sensor.predbat_force_export_slot** | 'on' when the plan has a force export slot running, so the solar is worth more sold than put in the car |

The surplus is:

```text
min(max(0, grid_power + car_charging_power - max(0, battery_power)), max(0, pv_power))
```

**car_charging_power** is added back because a charger inside the CT clamp sits behind the grid meter, so export collapses to zero as soon as the car starts.
Without the add-back the sensor would drop to nothing the moment you acted on it.
The add-back only applies when **switch.predbat_car_energy_reported_load** is On.
With it Off the charger is outside the clamp, the grid reading never saw the car, and adding it would invent a surplus equal to the whole charger draw.
The **car_charging_power_included** attribute tells you which applies.

Battery discharge is subtracted, so battery power is never reported as solar.
When cloud arrives mid-charge the sensor falls to the real surplus and your automation turns the car down instead of emptying the battery.

Battery *charging* power is not added back, so a charging battery takes the solar first and the sensor reads what is left.
On a sunny morning with the battery filling, that is often 0.0.
The sensor itself is capped at **pv_power**. Nothing can be spare that was never generated.
With correct sign conventions the arithmetic already comes to PV minus house load, so the cap never clips a real surplus.

To give the car priority over the battery instead, work the figure out again from the attributes.
Don't add the battery's charging power to the sensor's state: the state has already clamped any grid import to 0, so a battery charging from the grid would be counted as solar.
That would report a 3kW surplus at night during a 3kW cheap-rate battery charge.
**battery_power** is negative while charging, so subtracting it gives the battery's charging power to the car, and the PV cap still applies:

```text
{% set s = 'predbat.solar_surplus_power' %}
{% set car = state_attr(s, 'car_charging_power') | float(0) if state_attr(s, 'car_charging_power_included') else 0 %}
{{ [[state_attr(s, 'grid_power') | float(0) + car - state_attr(s, 'battery_power') | float(0), 0] | max,
    [state_attr(s, 'pv_power') | float(0), 0] | max] | min }}
```

This comes to PV minus house load, whether the battery is charging or discharging.

The sensor is always published. With no **car_charging_power** configured it is the grid export clamped at zero, and **car_charging_power_configured** is False.
Set **car_charging_power** in `apps.yaml` to keep the reading up while the car charges. See [configure apps.yaml for your car charging](car-charging.md#configure-appsyaml-for-your-car-charging).
It must measure the charger at your house. A vehicle-side sensor from the car maker's cloud also reports charging away from home.

Attributes carry the inputs: **grid_power**, **battery_power**, **pv_power**, **car_charging_power**, **car_charging_power_configured** and **car_charging_power_included**.
To divert to something other than the car, take the car's share back off, but only when it was added.
While the car is taking the surplus this goes to 0, never below it:

```text
{{ [states('predbat.solar_surplus_power') | float(0)
    - (state_attr('predbat.solar_surplus_power', 'car_charging_power') | float(0)
       if state_attr('predbat.solar_surplus_power', 'car_charging_power_included') else 0), 0] | max }}
```

## Check these before driving a load from it

A wrong reading here spends money rather than showing a wrong number.

- **Grid sensor sign.** Watch **predbat.grid_power** while importing. It must go negative. If it goes positive, set **grid_power_invert** in `apps.yaml`. See the [FAQ](faq.md). The PV cap bounds the error and forces 0 after dark, but cannot fix the sign in daylight: importing 3kW under 6kW of sun still reads a 3kW surplus.
- **PV inventory.** The cap is only as high as the PV Predbat can see. An AC-coupled battery inverter reporting no PV, or a GivEnergy Cloud setup with a separate solar inverter, holds the sensor at 0.0 despite real export. **ge_cloud_automatic_split_pv** is off by default and excludes standalone PV. Add the missing inverters or sensors to **pv_power**.
- **One CT-clamp setting covers every charger.** **switch.predbat_car_energy_reported_load** is a single switch, so one charger inside the clamp and one outside cannot both be described. Set it Off if any charger is outside.
- **Freshness.** If Predbat stops updating, Home Assistant serves the last value forever and your charger keeps acting on it. Gate the automation on the entity age.

```yaml
  - condition: template
    value_template: "{{ (now() - states.predbat.solar_surplus_power.last_updated).total_seconds() < 600 }}"
```

## Example automation

Start the car when there has been a sustained surplus above 1.4kW (6A at 230V, the minimum most chargers will take) and Predbat is not force exporting, or when Predbat has planned a cheap rate charging slot:

```yaml
alias: Car charging on solar surplus
triggers:
  - trigger: numeric_state
    entity_id: predbat.solar_surplus_power
    above: 1.4
    for: "00:05:00"
  - trigger: numeric_state
    entity_id: predbat.solar_surplus_power
    below: 1.2
    for: "00:05:00"
  - trigger: state
    entity_id: binary_sensor.predbat_car_charging_slot
    to: "on"
  - trigger: state
    entity_id: binary_sensor.predbat_car_charging_slot
    to: "off"
  - trigger: state
    entity_id: binary_sensor.predbat_force_export_slot
    to: "on"
  - trigger: state
    entity_id: binary_sensor.predbat_force_export_slot
    to: "off"
actions:
  - choose:
      - conditions:
          - condition: or
            conditions:
              # Predbat planned this slot, so charge regardless of the sun
              - condition: state
                entity_id: binary_sensor.predbat_car_charging_slot
                state: "on"
              - condition: and
                conditions:
                  - condition: numeric_state
                    entity_id: predbat.solar_surplus_power
                    above: 1.2
                  - condition: state
                    entity_id: binary_sensor.predbat_force_export_slot
                    state: "off"
        sequence:
          <commands to turn on your car charger>
    default:
      <commands to turn off your car charger>
mode: single
```

Every trigger is paired with a `to:` state and every condition reads the entity rather than the trigger that fired.
A bare `state` trigger fires when a slot *ends* as well as when it starts, and a trigger-id condition would then match and turn the charger on at the end of the cheap slot.
Triggering on both edges of `force_export_slot` is what lets charging resume when an export slot finishes: a `numeric_state` trigger only fires when the value *crosses* its threshold, so a surplus that sat above 1.4kW throughout the export slot would never re-fire on its own.

The 1.4kW trigger and 1.2kW condition give the charger something to sit in, so passing cloud does not switch it on and off repeatedly.
Use the `for:` duration to suit how fast your inverter reports - five minutes is a reasonable start.

If your charger can vary its current, set the amps from the surplus rather than switching it on and off.
Below the 6A minimum there is no current to set, so the charger still has to be turned off, and the export slot still has to be respected:

```yaml
  - choose:
      - conditions:
          - condition: numeric_state
            entity_id: predbat.solar_surplus_power
            above: 1.4          # 6A at 230V
          - condition: state
            entity_id: binary_sensor.predbat_force_export_slot
            state: "off"
        sequence:
          - action: number.set_value
            target:
              entity_id: number.my_charger_current
            data:
              value: >
                {{ [[(states('predbat.solar_surplus_power') | float(0) * 1000 / 230)
                     | int, 6] | max, 32] | min }}
    default:
      <commands to turn off your car charger>
```

The amps are rounded down, so the charger never draws more than the surplus.
This assumes a single-phase charger at 230V.
For a three-phase charger, divide by 690 (3 x 230V) instead of 230, set the minimum to 4.1kW (6A on each phase), and use your charger's own maximum current.

A charger with its own solar mode (Zappi Eco+, Hypervolt Super Eco, Ohme) does not need any of this - use the sensors to switch the charger into and out of that mode, and leave the current modulation to the charger.

## Which sensor to use

Four entities look similar and are easy to mix up:

| Entity | What it tells you |
| --- | --- |
| **predbat.solar_surplus_power** | Spare solar *right now*, updated about every minute (`INVERTER_QUICK_UPDATE_SECONDS`), and longer while a plan is being calculated |
| **binary_sensor.predbat_export_trigger_NAME** | Export *predicted* in the plan for a future slot - see [Triggers in apps.yaml](apps-yaml-advanced.md#triggers) |
| **binary_sensor.predbat_force_export_slot** | A force export slot in the plan is running now, including freeze export slots where only the solar is being sold |
| **binary_sensor.predbat_exporting** | Predbat is *commanding* the inverter to export at this moment. Off in read-only mode and while exporting is being held, so it is not a reliable way to tell that a slot is running |
