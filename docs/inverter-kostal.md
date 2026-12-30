# Kostal Plenticore

For the inverters Predbat supports and the steps every set-up shares, see [Inverter setup](inverter-setup.md).

Thanks to the work of @mbuhansen for this Predbat configuration for Kostal Plenticore inverters.  It should work with both the G1/G2 and G3 inverters.

- Copy the Kostal template over the top of your `apps.yaml`, and edit for your system.

- Create four new input_boolean and six input_number helpers using the HA UI:

```yaml
input_boolean.charge_start_service

input_boolean.discharge_start_service

input_boolean.charge_freeze_service

input_boolean.discharge_freeze_service

input_number.plenticore_max_charge    # this is how fast inverter has to charge in %, is set to -100 when charge from grid
Min value: -100
Max value: 0

input_number.plenticore_max_discharge  # this is how fast inverter has to charge in %, is set to 100 when discharge to grid
Min value: 0
Max value: 100

input_number.predbat_charge_limit      # this is the limit % Predbat is charging the battery to, can be used if charge limit is set to true
Min value: 0
Max value: 100

input_number.predbat_reserve           # this is used to set Min_soc in inverter, the minimum level to discharge the battery to
Min value: 0
Max value: 100

input_number.predbat_charge_rate       # This is the rate Predbat is charging the battery at, can be used if low power charge mode is Enabled, remember to switch from "write -100 charging" to "write power rate charging" in automation
Min value: 0
Max value: (Inverter Battery max charge in watt)

input_number.predbat_discharge_rate     # this is used to set battery discharge to zero
Min value: 0
Max value: (Inverter Battery max discharge in watt)
```

- To control the Kostal inverter you need to use a modbus/tcp connection, this is not a part of the Kostal integration. Add the following modbus configuration to your `configuration.yaml`:

```yaml
modbus:
    - name: kostalplenticore              # name on modbus connection
      type: tcp                           # Use TCP
      host: 192.168.xxx.xxx               # Modbus device IP-address
      port: 1502                          # Port to Modbus-server
```

- Next, create the automation that sends the modbus commands to the Kostal inverter integration, when each input_boolean is activated from Predbat.
Inside a charge slot it chooses between charging and holding from the `run_state` attribute of `predbat.status`, which starts with `Charging` only while Predbat is actually charging the battery.
Do not use `binary_sensor.predbat_charging` for this: it is on for the whole charge slot, including `Hold charging` and `Freeze charging`, so the automation would keep charging through a planned hold.
`run_state` needs Predbat v9.4.3 or later:

```yaml
alias: Predbat Charge / Discharge Control
description: ""
triggers:
  - trigger: state
    entity_id:
      - input_boolean.charge_start_service
    to:
      - "on"
    id: charge
    for:
      hours: 0
      minutes: 0
      seconds: 5
  - trigger: state
    entity_id:
      - input_boolean.discharge_start_service
    to: "on"
    id: Discharge
  - trigger: state
    entity_id:
      - input_boolean.charge_freeze_service
    to: "on"
    id: Charge freeze
  - trigger: state
    entity_id:
      - input_boolean.discharge_freeze_service
    to: "on"
    id: Discharge freeze
conditions: []
actions:
    - choose:
      - conditions:
          - condition: trigger
            id:
              - charge
        sequence:
          - repeat:
              sequence:
                - if:
                    - condition: template
                      value_template: >-
                        {{ (state_attr('predbat.status', 'run_state') or '').startswith('Charging') }}
                      enabled: true
                  then:
                    - delay:
                        hours: 0
                        minutes: 0
                        seconds: 45
                        milliseconds: 0
                    - repeat:
                        sequence:
                          - alias: Write -100 charging
                            action: modbus.write_register
                            metadata: {}
                            data:
                              slave: 71
                              address: 1028
                              hub: kostalplenticore
                              value: >
                                [ {{ '0x%x' %
                                unpack(pack(states('input_number.plenticore_max_charge')
                                |float(0),
                                    ">f"), ">H", offset=2) | abs }}, {{ '0x%04x' %
                                    unpack(pack(states('input_number.plenticore_max_charge')|float(0), ">f"), ">H")|abs }}
                                    ]
                            enabled: true
                          - alias: Write power rate charging
                            action: modbus.write_register
                            metadata: {}
                            data:
                              slave: 71
                              address: 1034
                              hub: kostalplenticore
                              value: |-
                                [
                                  {{ '0x%x' % unpack(pack((states('input_number.predbat_charge_rate')|float(0)) * -1, ">f"), ">H", offset=2) | abs }},
                                  {{ '0x%04x' % unpack(pack((states('input_number.predbat_charge_rate')|float(0)) * -1, ">f"), ">H") | abs }}
                                ]
                            enabled: false
                          - delay:
                              hours: 0
                              minutes: 0
                              seconds: 15
                              milliseconds: 0
                        while:
                          - condition: state
                            entity_id: input_boolean.charge_start_service
                            state: "on"
                          - condition: template
                            value_template: >-
                              {{ (state_attr('predbat.status', 'run_state') or '').startswith('Charging') }}
                            enabled: true
                      enabled: true
                  else:
                    - delay:
                        hours: 0
                        minutes: 0
                        seconds: 45
                        milliseconds: 0
                    - repeat:
                        sequence:
                          - alias: Write discharge rate zero
                            action: modbus.write_register
                            metadata: {}
                            data:
                              hub: kostalplenticore
                              address: 1040
                              slave: 71
                              value: >
                                [ {{ '0x%x' %
                                unpack(pack(states('input_number.predbat_discharge_rate')
                                |float(0),
                                    ">f"), ">H", offset=2) | abs }}, {{ '0x%04x' %    unpack(pack(states('input_number.predbat_discharge_rate') |float(0), ">f"), ">H")|abs }}
                                    ]
                            enabled: false
                          - alias: Write min SOC
                            action: modbus.write_register
                            metadata: {}
                            data:
                              hub: kostalplenticore
                              address: 1042
                              slave: 71
                              value: >
                                [ {{ '0x%x' %
                                unpack(pack((states('input_number.predbat_reserve')
                                |float(0) - 1),
                                    ">f"), ">H", offset=2) | abs }}, {{ '0x%04x' %    unpack(pack((states('input_number.predbat_reserve') |float(0) - 1), ">f"), ">H")|abs }}
                                    ]
                            enabled: true
                          - delay:
                              hours: 0
                              minutes: 0
                              seconds: 15
                              milliseconds: 0
                        while:
                          - condition: template
                            value_template: >-
                              {{ states('sensor.scb_battery_soc') | float <=
                              (states('predbat.best_charge_limit') | float +
                              1.0) }}
                          - condition: template
                            value_template: >-
                              {{ not (state_attr('predbat.status', 'run_state') or '').startswith('Charging') }}
                            enabled: true
                      enabled: true
              while:
                - condition: state
                  entity_id: input_boolean.charge_start_service
                  state: "on"
      - conditions:
          - condition: trigger
            id:
              - Discharge
        sequence:
          - delay:
              hours: 0
              minutes: 0
              seconds: 40
              milliseconds: 0
            enabled: true
          - repeat:
              sequence:
                - action: modbus.write_register
                  metadata: {}
                  data:
                    slave: 71
                    address: 1028
                    hub: kostalplenticore
                    value: >
                      [ {{ '0x%x' %
                      unpack(pack(states('input_number.plenticore_max_discharge')
                      |float(0),
                          ">f"), ">H", offset=2) | abs }}, {{ '0x%04x' %
                          unpack(pack(states('input_number.plenticore_max_discharge')|float(0), ">f"), ">H")|abs }}
                          ]
                  alias: Write 100 Discharge
                - delay:
                    hours: 0
                    minutes: 0
                    seconds: 15
                    milliseconds: 0
              while:
                - condition: state
                  entity_id: input_boolean.discharge_start_service
                  state: "on"
      - conditions:
          - condition: trigger
            id:
              - Charge freeze
          - condition: template
            value_template: |2-
                    {% set rate = states('sensor.predbat_rates') | float(0) %}
                    {% set high_rate = states('sensor.predbat_high_rate_export_cost_2') | float(0) %}
                    {{ rate < high_rate }}
            enabled: false
        sequence:
          - delay:
              hours: 0
              minutes: 0
              seconds: 45
              milliseconds: 0
          - repeat:
              sequence:
                - action: modbus.write_register
                  data:
                    address: 1040
                    hub: kostalplenticore
                    slave: 71
                    value: >
                      [{{ '0x%04x' %
                      unpack(pack(states('input_number.predbat_discharge_rate')
                      |float(0),
                          ">f"), ">H", offset=2) | abs }}, {{ '0x%04x' %
                          unpack(pack(states('input_number.predbat_discharge_rate')|float(0), ">f"), ">H")|abs }}]
                  metadata: {}
                  alias: Write discharge rate
                  enabled: false
                - alias: Write min. SOC
                  action: modbus.write_register
                  data:
                    address: 1042
                    hub: kostalplenticore
                    slave: 71
                    value: >
                      [ {{ '0x%x' %
                      unpack(pack((states('input_number.predbat_reserve')
                      |float(0) - 1),
                          ">f"), ">H", offset=2) | abs }}, {{ '0x%04x' %
                          unpack(pack((states('input_number.predbat_reserve')|float(0) - 1), ">f"), ">H")|abs }}
                          ]
                  metadata: {}
                  enabled: true
                - delay:
                    hours: 0
                    minutes: 0
                    seconds: 15
                    milliseconds: 0
              while:
                - condition: state
                  entity_id: input_boolean.charge_freeze_service
                  state: "on"
      - conditions:
          - condition: trigger
            id:
              - Discharge freeze
        sequence:
          - delay:
              hours: 0
              minutes: 0
              seconds: 45
              milliseconds: 0
          - repeat:
              sequence:
                - action: modbus.write_register
                  data:
                    address: 1038
                    hub: kostalplenticore
                    slave: 71
                    value: >
                      [{{ '0x%04x' %
                      unpack(pack(states('input_number.predbat_charge_rate')
                      |float(0),
                          ">f"), ">H", offset=2) | abs }}, {{ '0x%04x' %
                          unpack(pack(states('input_number.predbat_charge_rate')|float(0), ">f"), ">H")|abs }}]
                  metadata: {}
                  alias: Write charge rate
                - delay:
                    hours: 0
                    minutes: 0
                    seconds: 15
                    milliseconds: 0
              while:
                - condition: state
                  entity_id: input_boolean.discharge_freeze_service
                  state: "on"
mode: queued
max: 10
```
