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

Because the write format is inferred from third-party clients rather than documented by Sunsynk, it is worth running the diagnostics CLI against your own inverter before relying on control, and switching it off if anything looks wrong. Two behaviours to be aware of either way:

- There is a single whole-object settings endpoint. Predbat reads the settings immediately before every write and writes the whole object back, so using the Sunsynk phone app at the same time can overwrite Predbat's change, and vice versa - the last writer wins
- A write reaching the cloud does not mean the inverter has applied it. The dongle picks up new settings on its next poll, typically one to five minutes later

See the components documentation for details: [Components - Sunsynk Cloud API](components-inverters.md#sunsynk-cloud-api-sunsynk)

## Sunsynk

- Copy the Sunsynk template over the top of your `apps.yaml`, and edit for your system.
- Create the following Home Assistant automations:

```yaml
alias: Predbat Charge / Discharge Control
description: "Turn SunSynk charge/discharge on/off to mirror Predbat"
trigger:
  - platform: state
    entity_id:
      - binary_sensor.predbat_charging
    to: "on"
    id: predbat_charge_on
  - platform: state
    entity_id:
      - binary_sensor.predbat_charging
    to: "off"
    id: predbat_charge_off
  - platform: state
    entity_id:
      - binary_sensor.predbat_exporting
    to: "on"
    id: predbat_discharge_on
  - platform: state
    entity_id:
      - binary_sensor.predbat_exporting
    to: "off"
    id: predbat_discharge_off
condition: []
action:
    - choose:
      - conditions:
          - condition: trigger
            id:
              - predbat_charge_on
        sequence:
          - service: switch.turn_on
            data: {}
            target:
              entity_id: switch.sunsynk_grid_charge_timezone1
      - conditions:
          - condition: trigger
            id:
              - predbat_charge_off
        sequence:
          - service: switch.turn_off
            target:
              entity_id:
                - switch.sunsynk_grid_charge_timezone1
            data: {}
      - conditions:
          - condition: trigger
            id:
              - predbat_discharge_on
        sequence:
          - service: switch.turn_on
            data: {}
            target:
              entity_id: switch.sunsynk_solar_sell
      - conditions:
          - condition: trigger
            id:
              - predbat_discharge_off
        sequence:
          - service: switch.turn_off
            target:
              entity_id:
                - switch.sunsynk_solar_sell
            data: {}
mode: single
```

- This automation switches grid charge from `binary_sensor.predbat_charging`, which stays on for the whole charge slot, including `Hold charging` and `Freeze charging` (see the [Kostal Plenticore](inverter-kostal.md#kostal-plenticore) section).
  Grid charge therefore stays enabled through a planned hold.
  That is expected to be harmless here, because the template binds `charge_limit` to `number.sunsynk_set_soc_timezone1`, so the inverter stops grid charging at the target SoC Predbat wrote for the slot.
  This has not been confirmed on Sunsynk hardware.
  If your battery keeps charging past the planned level during a hold, switch grid charge from whether the `run_state` attribute of `predbat.status` starts with `Charging` instead (Predbat v9.4.3 or later), as the Kostal automation does.
- Optional: create the following automation to prevent export when the current export price is negative.
    - On negative price, it sets Sunsynk to `Zero export to CT` and turns off `switch.sunsynk_solar_sell`
    - On positive price, it only turns `switch.sunsynk_solar_sell` back on (it does not restore work mode)
    - `grid_export_now` is an attribute of `sensor.predbat_marginal_energy_costs`

```yaml
alias: "Sunsynk - Negative Export Price Safety"
description: "Set Zero export to CT on negative export price and re-enable solar_sell when price recovers"
trigger:
  - platform: template
    value_template: >
      {{ (state_attr('sensor.predbat_marginal_energy_costs', 'grid_export_now') | float(9999)) < 0 }}
    for: "00:02:00"
    id: negative_price

  - platform: template
    value_template: >
      {{ (state_attr('sensor.predbat_marginal_energy_costs', 'grid_export_now') | float(-9999)) > 1 }}
    for: "00:02:00"
    id: positive_price

condition: []
action:
  - choose:
      - conditions:
          - condition: trigger
            id: negative_price
        sequence:
          - service: select.select_option
            target:
              entity_id: select.sunsynk_work_mode
            data:
              option: "Zero export to CT"
          - service: switch.turn_off
            target:
              entity_id: switch.sunsynk_solar_sell

      - conditions:
          - condition: trigger
            id: positive_price
        sequence:
          - service: switch.turn_on
            target:
              entity_id: switch.sunsynk_solar_sell
mode: single
```

```yaml
alias: PredBat - Copy Charge Limit
description: Copy Battery SoC to all timezone (time) slots
trigger:
  - platform: state
    entity_id:
      - number.sunsynk_set_soc_timezone1
    to: null
condition: []
action:
  - service: number.set_value
    data_template:
      entity_id:
        - number.sunsynk_set_soc_timezone2
        - number.sunsynk_set_soc_timezone3
        - number.sunsynk_set_soc_timezone4
        - number.sunsynk_set_soc_timezone5
        - number.sunsynk_set_soc_timezone6
      value: "{{ states('number.sunsynk_set_soc_timezone1')|int(20) }}"
mode: single
```

- Create the following templates sensors in your `configuration.yaml`:

```yaml
template:
  sensor:
    - name: "sunsynk_max_battery_charge_rate"
      unit_of_measurement: "w"
      state_class: measurement
      state: >
        {{ [8000,[states('input_number.sunsynk_battery_max_charge_current_limit')|int,states('sensor.sunsynk_battery_charge_limit_current')|int]|min
        * states('sensor.sunsynk_battery_voltage')|float]|min }}

    - name: "sunsynk_max_battery_discharge_rate"
      unit_of_measurement: "w"
      state_class: measurement
      state: >
        {{ [8000,[states('input_number.sunsynk_battery_max_discharge_current_limit')|int,states('sensor.sunsynk_battery_discharge_limit_current')|int]|min
        * states('sensor.sunsynk_battery_voltage')|float]|min }}

    - name: "sunsynk_charge_rate_calc"
      unit_of_measurement: "w"
      state_class: measurement
      state: >
        {{ [8000,[states('input_number.test_sunsynk_battery_max_charge_current')|int,states('sensor.sunsynk_battery_charge_limit_current')|int]|min
        * states('sensor.sunsynk_battery_voltage')|float]|min }}

    - name: "sunsynk_discharge_rate_calc"
      unit_of_measurement: "w"
      state_class: measurement
      state: >
        {{ [8000,[states('input_number.test_sunsynk_battery_max_discharge_current')|int,states('sensor.sunsynk_battery_discharge_limit_current')|int]|min
         * states('sensor.sunsynk_battery_voltage')|float]|min }}
```
