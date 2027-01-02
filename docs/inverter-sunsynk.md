# Sunsynk inverters

Setting up a Sunsynk inverter, through Sunsynk's cloud or locally. For the inverters Predbat supports and the steps every set-up shares, see [Inverter setup](inverter-setup.md).

## Sunsynk Cloud

**Experimental**

Predbat has a built-in Sunsynk Cloud integration for Sunsynk (DEYE-family) hybrid inverters via the Sunsynk Connect cloud API, providing monitoring and, once confirmed on your own hardware, battery control - no local Modbus/RS485 Home Assistant integration is required. This is a different integration from the [local Modbus SunSynk integration](#sunsynk) described below - use Sunsynk Cloud if you don't have, or don't want to run, local dongle/Modbus access.

Nobody on the Predbat project has a Sunsynk account, so this integration's wire format is inferred from two third-party open-source clients rather than documented. A standalone diagnostics CLI is included specifically so you can verify it against your own inverter before trusting Predbat with control.

### Sunsynk Connect account and region

You need a Sunsynk Connect account e-mail and password - the same login used by the Sunsynk phone app. Add them to `apps.yaml`:

```yaml
  sunsynk_username: !secret sunsynk_username
  sunsynk_password: !secret sunsynk_password
  sunsynk_region: 'sunsynk'
  sunsynk_automatic: true
  sunsynk_control_enable: true
```

Keep your Sunsynk login in `secrets.yaml` rather than in `apps.yaml` - see [Storing secrets](apps-yaml.md#storing-secrets).

Set `sunsynk_region` to `'inteless'` instead of `'sunsynk'` if your account logs in via the `pv.inteless.com` host rather than `api.sunsynk.net` - check with your installer, or try the [diagnostics CLI](#verifying-with-the-sunsynk-diagnostics-cli) below with each region if you are not sure.

### Sunsynk Cloud on Predbat.com (SaaS)

None of the above credentials are needed - connect your Sunsynk Connect account through Predbat.com and the token is injected and refreshed by the platform (`sunsynk_auth_method: 'oauth'`).

### Verifying with the Sunsynk diagnostics CLI

Before turning on control, run the standalone CLI from the `apps/predbat` directory to confirm the account logs in and that the readings match the Sunsynk app:

```bash
cd apps/predbat
python3 sunsynk.py --username you@example.com --password your-password
```

If login fails, retry with the pre-2025 plaintext login:

```bash
python3 sunsynk.py --username you@example.com --password your-password --auth-method password_legacy
```

Useful flags:

- `--region sunsynk|inteless` - select the API region (default `sunsynk`)
- `--serial <sn>` - restrict to one inverter instead of every inverter on the account
- `--dump-settings` - print the full settings object, useful for confirming the current work mode and slot layout against the app
- `--automatic` - run `automatic_config()` on the first cycle and print every Predbat setting it binds, to check the bindings against your own account (writes nothing to the inverter)
- `--write-test` - build a harmless self-use-at-floor schedule, show it, and offer to send it after confirmation - use this to verify a write actually reaches the inverter, and how long the dongle takes to apply it

Check the dumped `soc`, `battery_power`, `grid_power`, `load_power` and `pv_power` readings against the Sunsynk app, and in particular note whether `battery_power` is positive while charging or while discharging - this sign convention has not been confirmed on real hardware and getting it wrong would invert Predbat's whole model of the battery. Please report your findings via a GitHub issue so the assumption can be confirmed or corrected.

### Sunsynk Cloud automatic configuration

Set `sunsynk_automatic: true` to have Predbat discover every inverter on your Sunsynk Connect account and wire up all the sensor and schedule control entities automatically - no manual `apps.yaml` sensor configuration is required.

On a site with a grid CT (or limiter) fitted, the published `export_today` is worked out by Predbat from the CT reading (`limiterTotalPower`) at each poll, not taken from the inverter's own export counter (`etodayTo`): the inverter counts at its grid port, so it also counts any house load wired on the grid side of the inverter as export. A site with no CT keeps the inverter's counter. Bear in mind:

- `import_today` still comes from the inverter's import counter (`etodayFrom`).
- The total is an estimate built from readings taken at the poll interval, so an export shorter than one poll can be missed.
- It starts from zero, so on the day you upgrade the published export total drops part-way through the day: only exports after the upgrade are counted that day.
- If the CT reading stops arriving, the total stops increasing and a warning is logged; it does not fall back to the inverter's counter.

### Sunsynk Cloud inverter control

`sunsynk_control_enable` defaults to `true`, so Predbat drives the inverter as soon as the component is configured. Set it to `false` for monitoring only.

Because the write format is inferred from third-party clients rather than documented by Sunsynk, it is worth running the diagnostics CLI against your own inverter before relying on control, and switching it off if anything looks wrong. Three behaviours to be aware of either way:

- There is a single whole-object settings endpoint. Predbat reads the settings immediately before every write and writes the whole object back, so using the Sunsynk phone app at the same time can overwrite Predbat's change, and vice versa - the last writer wins
- A write reaching the cloud does not mean the inverter has applied it. The dongle picks up new settings on its next poll, typically one to five minutes later. Predbat re-reads the settings every 15 minutes, and if they differ from what it sent on two reads in a row it logs a warning and sends them again
- Predbat sends its settings once a minute at most, so a change to the plan can take up to a minute to be sent, and several changes within that minute go as a single write. The same applies when you turn on read-only mode: a charge or export already running can carry on for up to a minute before Predbat sends the reset that stops it, plus the time the dongle takes to collect it. If that write fails, Predbat tries again every minute until it succeeds

See the components documentation for details: [Components - Sunsynk Cloud API](components-inverters.md#sunsynk-cloud-api-sunsynk)

## Sunsynk

Predbat can control Sunsynk inverters directly through a single timer slot.

### Setup

Install [kellerza' Sunsynk HA Modbus app/addon](https://github.com/kellerza/sunsynk) and confirm that it is connected to your inverter.

Configure the Sunsynk or Deye Inverter add-on `SENSORS` to be the following:

```yaml
SENSORS:
  - energy_management
  - power_flow_card
  - pv1
  - pv2
  - battery
  - diagnostics
  - Battery charge limit current
  - Battery discharge limit current
```

Configure all the timers to start at 00:00.

| Timer | Time  |
| ----- | ----- |
| 1     | 00:00 |
| 2     | 00:00 |
| 3     | 00:00 |
| 4     | 00:00 |
| 5     | 00:00 |
| 6     | 00:00 |

> **Note**: By default you can only set a timer with a 5 minute off-set from the Kellerza addon, so set Timer 1 to 00:00, allow it to save then change Timer 2 to 00:00, allow it to save again before repeating for the other timers. This is a limitation of the Sunsynk HA Modbus app. Alternatively, you can set the timers directly on the Sunsynk inverter.

Predbat is going to control the last timer slot (Timer 6), using charge_start_service/charge_stop_service & discharge_start_service/discharge_stop_service.
It will configure the "Load Limit" to either Zero Export to Allow Export, depending on charge/export states.
The other timers are not used and must be left at 00:00.

*Why one slot?*
Sunsynk timer slots are sequential intervals — each runs until the next slot's start time — and Sunsynk requires them to be set chronologically.
When Predbat manages all six slots, charge windows that cross midnight can create overlapping or duplicate start times, leading to unreliable timer behaviour. Using one dedicated slot avoids this.

The [sunsynk.yaml](https://raw.githubusercontent.com/springfall2008/batpred/main/templates/sunsynk.yaml) requires the following Home Assistant entities to be configured:

> **Note**: Make sure the prefix matches your Sunsynk MQTT

Update your configuration.yaml with the following template sensors and input numbers. The input numbers are used to configure the Sunsynk inverter's battery capacity, inverter size, charge/discharge rates and timed charge/discharge limits. Make sure you update the values to match your inverter and battery.

```yaml
input_number:
  ss_battery_capacity:
    name: Sunsynk Battery Capacity
    initial: 15.36
    min: 0
    max: 30.72
    step: 0.01
  ss_inverter_size:
    name: Sunsynk Inverter Size
    initial: 7000
    min: 0
    max: 10000
    step: 100
  ss_charge_rate:
    name: Sunsynk Charge Rate
    initial: 7000
    min: 0
    max: 10000
    step: 100
  ss_discharge_rate:
    name: Sunsynk Discharge Rate
    initial: 4500
    min: 0
    max: 10000
    step: 100
  ss_timed_charge_limit_amps:
    name: Sunsynk Timed Charge Limit (amps)
    initial: 135
    min: 0
    max: 200
    step: 0.1
  ss_timed_discharge_limit_amps:
    name: Sunsynk Timed Discharge Limit (amps)
    initial: 135
    min: 0
    max: 200
    step: 0.1
template:
  - sensor:
    - name: "ss_battery_soc_kwh"
      unit_of_measurement: "kWh"
      state_class: measurement
      device_class: energy
      state: >
        {{ ((states('sensor.ss_battery_soc') | float(0) / 100) * (states('input_number.ss_battery_capacity') | float(0))) | round(2) }}
    - name: "ss_inverter_limit_charge"
      unit_of_measurement: "W"
      state_class: measurement
      state: >
        {% set w = states('input_number.ss_charge_rate') | float(0) %}
        {% set v = states('sensor.ss_battery_voltage') | float(0) %}
        {% set max_a = (w / v) if v > 0 else 0 %}
        {{ [states('input_number.ss_inverter_size')|int, [max_a, states('sensor.ss_battery_charge_limit_current')|int]|min * states('sensor.ss_battery_voltage')|float]|min|int }}
    - name: "ss_inverter_limit_discharge"
      unit_of_measurement: "W"
      state_class: measurement
      state: >
        {% set w = states('input_number.ss_discharge_rate') | float(0) %}
        {% set v = states('sensor.ss_battery_voltage') | float(0) %}
        {% set max_a = (w / v) if v > 0 else 0 %}
        {{ [states('input_number.ss_discharge_rate')|int, [max_a, states('sensor.ss_battery_discharge_limit_current')|int]|min * states('sensor.ss_battery_voltage')|float]|min|int }}
```

### Control prog6_power using Predbat's charge/discharge charge limits

Sunsynk has a single power per timer, which is in W (`number.ss_prog6_power`), but PredBat timed charge/discharge limits are in amps.
The following automation will apply Predbat's requested current during charge/export, clamped to safe limits, and restore the normal Sunsynk limits when inactive.

```yml
alias: Predbat | Apply Sunsynk power limits during a charge/export
description: >
  Applies Predbat's requested current during charge/export to the prog6_power,
  clamped to safe limits, and restores the normal Sunsynk limits when inactive.
triggers:
  - entity_id:
      - binary_sensor.predbat_charging
      - binary_sensor.predbat_exporting
      - input_number.ss_timed_charge_limit_amps
      - input_number.ss_timed_discharge_limit_amps
    trigger: state
actions:
  - delay:
      hours: 0
      minutes: 0
      seconds: 10
      milliseconds: 0
    note: To allow existing Modbus writes to be completed before issuing any updates
  - choose:
      - conditions:
          - condition: state
            entity_id: binary_sensor.predbat_charging
            state: 'on'
        sequence:
          - target:
              entity_id: number.ss_battery_max_charge_current
            data:
              value: >
                {% set charge_rate_w = states('input_number.ss_charge_rate') | float(0) %}
                {% set a = states('input_number.ss_timed_charge_limit_amps') | float(0) %}
                {% set v = states('sensor.ss_battery_voltage') | float(0) %}
                {# With no battery voltage reading, apply Predbat's requested current alone #}
                {% set max_a = (charge_rate_w / v) if v > 0 else a %}
                {{ [a, max_a] | min | round(0) }}
            action: number.set_value
      - conditions:
          - condition: state
            entity_id: binary_sensor.predbat_exporting
            state: 'on'
        sequence:
          - target:
              entity_id:
                - number.ss_prog6_power
            data:
              value: >
                {% set discharge_rate_w = states('input_number.ss_discharge_rate') | float(0) %}
                {% set a = states('input_number.ss_timed_discharge_limit_amps') | float(0) %}
                {% set v = states('sensor.ss_battery_voltage') | float(0) %}
                {% set w = a * v %}
                {{ [w, discharge_rate_w] | min | round(0) }}
            action: number.set_value
    default:
      - target:
          entity_id:
            - number.ss_prog6_power
        data:
          value: |
            {{ states("input_number.ss_charge_rate") | float(0) }}
        action: number.set_value
      - delay:
          hours: 0
          minutes: 0
          seconds: 10
          milliseconds: 0
        note: To allow existing Modbus writes to be completed before issuing any updates
      - target:
          entity_id: number.ss_battery_max_charge_current
        data:
          value: >
            {% set charge_rate_w = states('input_number.ss_charge_rate') | float(0) %}
            {% set v = states('sensor.ss_battery_voltage') | float(0) %}
            {# With no battery voltage reading, keep the current limit rather than write 0 A, which would stop charging #}
            {% set max_a = (charge_rate_w / v) if v > 0 else states('number.ss_battery_max_charge_current') | float(0) %}
            {{ max_a | round(0) }}
        action: number.set_value
mode: restart
```
